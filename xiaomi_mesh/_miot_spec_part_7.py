from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.miot_spec', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class MiotSpecRegistry:
    """Thread-safe MIoT-Spec catalog + live fetcher + persistent offline cache."""

    __slots__ = (
        "_base_url",
        "_bundled_urn_tpl",
        "_cached_compact",
        "_catalog_loaded",
        "_compiled",
        "_dirty",
        "_extra_models",
        "_lock",
        "_missing_models",
        "_models_to_urn",
        "_remote_fetch_lock",
        "_remote_instances_failed_at",
        "_remote_instances_loaded",
        "_template_lru",
    )

    def __init__(self, *, base_url: str = _DEFAULT_BASE_URL) -> None:
        self._base_url = base_url.rstrip("/")
        self._lock = threading.RLock()
        self._remote_fetch_lock = threading.Lock()
        self._catalog_loaded = False
        self._extra_models: dict[str, str] = {}
        self._models_to_urn = _CatalogModelMapping(extra=self._extra_models)
        self._template_lru: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._bundled_urn_tpl: Mapping[str, int] = _EMPTY_INT_MAP
        self._cached_compact: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()  # urn -> compact dict
        self._compiled: collections.OrderedDict[tuple[str, str], MiotDeviceSpec] = collections.OrderedDict()
        self._missing_models: set[str] = set()
        self._remote_instances_failed_at = 0.0
        self._remote_instances_loaded = False
        self._dirty = False

    def _ensure_catalog_loaded(self) -> None:
        if self._catalog_loaded:
            return
        self._catalog_loaded = True
        self._models_to_urn._bind_catalog()
        self._bundled_urn_tpl = _NativeBundledUrnMapping(bind=True)

    def _get_bundled_template(self, eff_urn: str) -> dict[str, Any] | None:
        cached = self._template_lru.get(eff_urn)
        if cached is not None:
            self._template_lru.move_to_end(eff_urn)
            return cached
        raw_tpl = _CATALOG_LOOKUP_TEMPLATE_BY_URN(eff_urn)
        if raw_tpl is None:
            return None
        comp = _json_loads(bytes(raw_tpl))
        if isinstance(comp, dict):
            self._template_lru[eff_urn] = comp
            self._template_lru.move_to_end(eff_urn)
            while len(self._template_lru) > _MAX_DECODED_TEMPLATES:
                self._template_lru.popitem(last=False)
            return comp
        return None

    def _get_compiled_bundled_spec(self, eff_urn: str, *, model: str) -> MiotDeviceSpec | None:
        with _CATALOG_LOCK:
            core = _POOLED_TEMPLATES.get(eff_urn)
        if core is None:
            comp = self._get_bundled_template(eff_urn)
            if comp is None:
                return None
            with _CATALOG_LOCK:
                core = _POOLED_TEMPLATES.get(eff_urn)
                if core is None:
                    core = _compile_spec_core(comp, vl_pool=_VL_POOL, vr_pool=_VR_POOL)
                    _POOLED_TEMPLATES[eff_urn] = core
        return MiotDeviceSpec(
            urn=eff_urn,
            model=model,
            switch_siids=core[0],
            properties=core[1],
            extended_properties=core[2],
            events=core[3],
            event_groups=core[4],
            queryable_extended_props=core[5],
        )

    def preload_catalog(self) -> None:
        """Bind the Rust `.rodata` offline MIoT catalog with zero disk I/O."""
        with self._lock:
            self._ensure_catalog_loaded()

    def trim_idle_caches(self) -> None:
        """Release transient template and compiled LRU caches to reclaim idle RAM."""
        with self._lock:
            self._template_lru.clear()
            self._compiled.clear()
        with _CATALOG_LOCK:
            while len(_POOLED_TEMPLATES) > _MAX_POOLED_TEMPLATES:
                _POOLED_TEMPLATES.pop(next(iter(_POOLED_TEMPLATES)))
            while len(_VL_POOL) > _MAX_VL_POOL:
                _VL_POOL.pop(next(iter(_VL_POOL)))
            while len(_VR_POOL) > _MAX_VR_POOL:
                _VR_POOL.pop(next(iter(_VR_POOL)))
        with contextlib.suppress(Exception):
            _CATALOG_CLEAR_CACHE()

    @property
    def catalog_model_count(self) -> int:
        with self._lock:
            self._ensure_catalog_loaded()
            return len(self._models_to_urn)

    @property
    def bundled_spec_count(self) -> int:
        with self._lock:
            self._ensure_catalog_loaded()
            return len(self._bundled_urn_tpl)

    @property
    def dirty(self) -> bool:
        with self._lock:
            return self._dirty

    def load_cache_dict(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        with self._lock:
            models = data.get("models")
            if isinstance(models, dict):
                for k, v in models.items():
                    if k and v:
                        mk = str(k).lower()
                        self._extra_models[mk] = str(v)
                        self._missing_models.discard(mk)
            specs = data.get("specs")
            if isinstance(specs, dict):
                for urn, comp in specs.items():
                    if urn and isinstance(comp, dict) and "s" in comp:
                        u_key = str(urn)
                        self._cached_compact[u_key] = comp
                        self._cached_compact.move_to_end(u_key)
                        while len(self._cached_compact) > 256:
                            self._cached_compact.popitem(last=False)

    def export_cache_dict(self, *, clear_dirty: bool = True) -> dict[str, Any]:
        with self._lock:
            if clear_dirty:
                self._dirty = False
            # Only persist dynamically fetched specs (not bundled ones) to keep cache tiny
            extra_models = {
                m: u for m, u in self._extra_models.items()
                if u in self._cached_compact
            }
            return {
                "models": extra_models,
                "specs": dict(self._cached_compact),
            }

    def load_cache_file(self, path: Path) -> None:
        flags = (
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        max_bytes = 2 * 1024 * 1024
        try:
            fd = os.open(path, flags)
        except OSError:
            return
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
                return
            chunks: list[bytes] = []
            total = 0
            while total < max_bytes + 1:
                part = os.read(fd, (max_bytes + 1) - total)
                if not part:
                    break
                chunks.append(part)
                total += len(part)
            raw = b"".join(chunks)
            if 0 < len(raw) <= max_bytes:
                self.load_cache_dict(_json_loads(raw))
        except Exception as exc:
            _LOGGER.debug("Failed loading MIoT cache %s: %s", path, exc)
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)

    def save_cache_file(self, path: Path) -> None:
        payload = self.export_cache_dict(clear_dirty=False)
        if not payload["specs"]:
            return
        try:
            data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            if _NATIVE_ATOMIC_WRITE is not None:
                _NATIVE_ATOMIC_WRITE(str(path), data, 0o600, True)
                with self._lock:
                    self._dirty = False
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
            fd_open = True
            try:
                with contextlib.suppress(OSError, AttributeError):
                    os.fchmod(fd, 0o600)
                mv = memoryview(data)
                try:
                    written = 0
                    total = len(data)
                    while written < total:
                        n = os.write(fd, mv[written:])
                        if n <= 0:
                            raise OSError(f"short write on {tmp}")
                        written += n
                finally:
                    mv.release()
                os.fsync(fd)
                fd_open = False
                os.close(fd)
                os.replace(tmp, path)
                with self._lock:
                    self._dirty = False
            except BaseException:
                if fd_open:
                    with contextlib.suppress(OSError):
                        os.close(fd)
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
        except OSError as exc:
            _LOGGER.debug("Failed saving MIoT cache %s: %s", path, exc)

    def resolve_urn(self, model: str = "", urn: str = "") -> str:
        u = str(urn or "").strip()
        if u:
            return u
        m = str(model or "").strip().lower()
        if not m:
            return ""
        with self._lock:
            self._ensure_catalog_loaded()
            return self._models_to_urn.get(m, "")

    def get_cached_spec(self, *, model: str = "", urn: str = "") -> MiotDeviceSpec | None:
        """Zero-network lookup against memory, bundled offline catalog, and persisted cache."""
        m_low = str(model or "").strip().lower()
        with self._lock:
            self._ensure_catalog_loaded()
            eff_urn = str(urn or "").strip() or self._models_to_urn.get(m_low, "")
            if not eff_urn:
                return None
            cache_key = (eff_urn, m_low)
            if cache_key in self._compiled:
                self._compiled.move_to_end(cache_key)
                return self._compiled[cache_key]
            comp = self._cached_compact.get(eff_urn)
            if comp is not None:
                spec = build_device_spec(comp, urn=eff_urn, model=model or m_low)
            else:
                spec = self._get_compiled_bundled_spec(eff_urn, model=model or m_low)
                if spec is None:
                    return None
            self._compiled[cache_key] = spec
            self._compiled.move_to_end(cache_key)
            while len(self._compiled) > _MAX_COMPILED_SPECS:
                self._compiled.popitem(last=False)
            return spec

    def _http_get_json(self, url: str, *, timeout: float = 10.0, max_bytes: int = _MAX_SPEC_BYTES) -> dict[str, Any]:
        import urllib.request

        req = urllib.request.Request(url, headers={"User-Agent": _user_agent()})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise RuntimeError("MIoT-Spec response exceeds size limit")
        obj = _json_loads(raw)
        if not isinstance(obj, dict):
            raise RuntimeError("unexpected MIoT-Spec JSON root")
        return obj

    def _ensure_remote_instances(self, *, timeout: float = 12.0) -> None:
        with self._remote_fetch_lock:
            now = time.monotonic()
            with self._lock:
                if self._remote_instances_loaded:
                    return
                if (
                    self._remote_instances_failed_at > 0.0
                    and (now - self._remote_instances_failed_at) < _REMOTE_INDEX_RETRY_BACKOFF_S
                ):
                    return
            try:
                data = self._http_get_json(
                    f"{self._base_url}/instances?status=released",
                    timeout=timeout,
                    max_bytes=_MAX_INSTANCES_BYTES,
                )
            except Exception:
                with self._lock:
                    self._remote_instances_failed_at = time.monotonic()
                raise
            insts = data.get("instances")
            if not isinstance(insts, list):
                return
            best: dict[str, tuple[int, str]] = {}
            for item in insts:
                if not isinstance(item, dict):
                    continue
                m = str(item.get("model") or "").strip().lower()
                u = str(item.get("type") or "").strip()
                if not m or not u:
                    continue
                parts = u.split(":")
                ver = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else 0
                if m not in best or ver >= best[m][0]:
                    best[m] = (ver, u)
            with self._lock:
                for m, (_, u) in best.items():
                    self._models_to_urn.setdefault(m, u)
                    self._missing_models.discard(m)
                self._remote_instances_failed_at = 0.0
                self._remote_instances_loaded = True

    def fetch_spec(
        self,
        *,
        model: str = "",
        urn: str = "",
        timeout: float = 10.0,
    ) -> MiotDeviceSpec | None:
        """Resolve a device spec from offline catalog/cache, falling back to `miot-spec.org`."""
        cached = self.get_cached_spec(model=model, urn=urn)
        if cached is not None:
            return cached

        m_low = str(model or "").strip().lower()
        if m_low and not urn:
            with self._lock:
                if m_low in self._missing_models:
                    return None

        eff_urn = self.resolve_urn(model=m_low, urn=urn)
        if not eff_urn and m_low:
            # Fast O(1) lookup via elvin-li/miot-catalog static shards before fetching full instances index.
            with contextlib.suppress(Exception):
                remote_entry = fetch_remote_model_entry(m_low, timeout=min(timeout, 6.0))
                if remote_entry and isinstance(remote_entry.get("urn"), str):
                    eff_urn = remote_entry["urn"]
                    with self._lock:
                        self._models_to_urn.setdefault(m_low, eff_urn)
        if not eff_urn and m_low:
            try:
                self._ensure_remote_instances(timeout=timeout)
            except Exception as exc:
                _LOGGER.debug("MIoT-Spec instances index fetch failed: %s", exc)
                return None
            eff_urn = self.resolve_urn(model=m_low)
        if not eff_urn:
            if m_low and self._remote_instances_loaded:
                with self._lock:
                    if len(self._missing_models) < _MAX_MISSING_MODELS:
                        self._missing_models.add(m_low)
            return None

        # Re-check cache in case URN resolved to a bundled spec
        cached = self.get_cached_spec(model=model, urn=eff_urn)
        if cached is not None:
            return cached

        try:
            import urllib.error
            import urllib.parse

            q = urllib.parse.urlencode({"type": eff_urn})
            raw = self._http_get_json(f"{self._base_url}/instance?{q}", timeout=timeout)
            comp = compact_raw_spec(raw)
        except Exception as exc:
            _LOGGER.debug("MIoT-Spec fetch failed for %s (%s): %s", model, eff_urn, exc)
            if m_low and getattr(exc, "code", None) == 404:
                with self._lock:
                    if len(self._missing_models) < _MAX_MISSING_MODELS:
                        self._missing_models.add(m_low)
            return None

        spec = build_device_spec(comp, urn=eff_urn, model=model or m_low)
        with self._lock:
            self._cached_compact[eff_urn] = comp
            self._cached_compact.move_to_end(eff_urn)
            while len(self._cached_compact) > 256:
                self._cached_compact.popitem(last=False)
            if m_low:
                self._extra_models[m_low] = eff_urn
                self._missing_models.discard(m_low)
            cache_key = (eff_urn, m_low)
            self._compiled[cache_key] = spec
            self._compiled.move_to_end(cache_key)
            while len(self._compiled) > _MAX_COMPILED_SPECS:
                self._compiled.popitem(last=False)
            self._dirty = True
        return spec
