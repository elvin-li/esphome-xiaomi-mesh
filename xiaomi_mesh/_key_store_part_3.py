from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.key_store', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_LOGGER = logging.getLogger(__name__)
_NATIVE_ATOMIC_WRITE = getattr(load_native(), "atomic_write_if_changed", None)
_MAX_CONFIG_BYTES = 256 * 1024
_MAX_SEQ_JOURNAL_BYTES = 4096
class SeqJournalCorruptError(OSError):
    """Raised when the dedicated `.seq.json` journal exists on disk but is corrupt or unreadable."""
def _read_seq_journal_strict(path: Path, max_bytes: int = _MAX_SEQ_JOURNAL_BYTES) -> tuple[str, dict[str, int] | None, str]:
    """Read and validate `.seq.json` fail-closed: distinguish missing vs corrupt."""
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return "missing", None, ""
    except OSError as exc:
        return "corrupt", None, f"open failed: {exc}"

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return "corrupt", None, "not a regular file"
        if st.st_size <= 0 or st.st_size > max_bytes:
            return "corrupt", None, f"invalid size {st.st_size}"
        chunks: list[bytes] = []
        total = 0
        while total <= max_bytes:
            chunk = os.read(fd, (max_bytes + 1) - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > max_bytes:
            return "corrupt", None, "exceeded size cap"
        raw = b"".join(chunks)
    except OSError as exc:
        return "corrupt", None, f"read failed: {exc}"
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)

    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return "corrupt", None, f"invalid JSON: {exc}"
    if not isinstance(parsed, dict):
        return "corrupt", None, "journal root must be a JSON object"
    s_iv = parsed.get("iv_index")
    s_seq = parsed.get("seq")
    if (
        isinstance(s_iv, bool)
        or not isinstance(s_iv, int)
        or isinstance(s_seq, bool)
        or not isinstance(s_seq, int)
        or not (0 <= s_iv <= 0xFFFFFFFF)
        or not (1 <= s_seq <= 0xFFFFFF)
    ):
        return "corrupt", None, "invalid seq/iv_index field"
    return "ok", {"seq": int(s_seq), "iv_index": int(s_iv)}, ""
_HEX8_RE = re.compile(r"^[0-9a-fA-F]{8}$")
_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_HEX24_OR_32_RE = re.compile(r"^[0-9a-fA-F]{24}$|^[0-9a-fA-F]{32}$")
VALID_CATEGORIES = frozenset(
    {"switch", "plug", "light", "dimmer", "cct_light", "rgb_light", "sensor", "curtain", "climate"}
)
_VALID_PROTOS = frozenset({"auto", "sig", "miot"})
_ZERO_ADDR_STRS = frozenset({"0", "0x0", "0x00", "0x000", "0x0000"})
def default_config() -> dict:
    return {
        "proxies": [],
        "local_ble": {
            "enabled": True,
            "adapter": "",
        },
        "mesh": {
            "net_key": "",
            "app_key": "",
            "iv_index": 0,
            "unicast_address": 1,
            "seq": 1,
            "auto_assign_room": True,
            "auto_self_heal": True,
            "devices": [],
        },
        "mesh_gateways": [],
        "mibeacon": {
            "auto_discover_ble": False,
            "suppressed_macs": [],
            "devices": [],
        },
        "mqtt": {
            "enabled": False,
            "host": "",
            "port": 1883,
            "tls": False,
            "username": "",
            "password": "",
            "discovery_prefix": "homeassistant",
            "topic_prefix": "esphome_xiaomi_mesh",
        },
        "web": {
            "host": "127.0.0.1",
            "port": 18090,
            "auth_token": "",
        },
    }
def _read_json_capped(path: Path, max_bytes: int = _MAX_CONFIG_BYTES) -> dict | None:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        chunks: list[bytes] = []
        total = 0
        limit = max_bytes + 1
        while total < limit:
            part = os.read(fd, limit - total)
            if not part:
                break
            chunks.append(part)
            total += len(part)
        raw = chunks[0] if len(chunks) == 1 else b"".join(chunks)
    except OSError:
        return None
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)
    if not raw or len(raw) > max_bytes:
        return None
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None
def _serialize_json_bytes(
    payload: Any,
    *,
    indent: int | None = 2,
    ensure_ascii: bool = False,
    sort_keys: bool = True,
    separators: tuple[str, str] | None = None,
) -> bytes:
    text = json.dumps(
        payload,
        indent=indent,
        ensure_ascii=ensure_ascii,
        sort_keys=sort_keys,
        separators=separators,
    )
    return (text + "\n").encode("utf-8")
def _matches_existing_nofollow(
    path: Path,
    raw: bytes,
    *,
    mode: int,
    fsync: bool,
) -> bool:
    """Return True if regular non-symlink `path` already has identical bytes (applying fchmod/fsync on open fd)."""
    expected_len = len(raw)
    if expected_len > 1024 * 1024:
        return False
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size != expected_len:
            return False
        if expected_len == 0:
            existing = b""
        else:
            chunks: list[bytes] = []
            rem = expected_len
            while rem > 0:
                part = os.read(fd, rem)
                if not part:
                    break
                chunks.append(part)
                rem -= len(part)
            if rem != 0:
                return False
            existing = chunks[0] if len(chunks) == 1 else b"".join(chunks)
        if os.read(fd, 1):
            return False
        if existing != raw:
            return False
        if (st.st_mode & 0o777) != (mode & 0o777):
            with contextlib.suppress(OSError, AttributeError):
                os.fchmod(fd, mode)
        if fsync:
            with contextlib.suppress(OSError):
                os.fsync(fd)
        return True
    except OSError:
        return False
    finally:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
def _atomic_write_bytes(
    path: str | os.PathLike[str],
    raw: bytes,
    *,
    mode: int = 0o600,
    fsync: bool = True,
) -> Path:
    target = Path(path)
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        st = None
    if st is not None and stat.S_ISLNK(st.st_mode):
        raise OSError(f"refusing to write symlink: {target.name}")
    if (
        _NATIVE_ATOMIC_WRITE is not None
        and getattr(os.fsync, "__module__", "") in ("posix", "nt")
        and getattr(os.replace, "__module__", "") in ("posix", "nt")
    ):
        _NATIVE_ATOMIC_WRITE(os.fspath(target), bytes(raw), int(mode), bool(fsync))
        return target
    if st is not None and stat.S_ISREG(st.st_mode) and st.st_size == len(raw):
        if _matches_existing_nofollow(target, raw, mode=mode, fsync=fsync):
            return target
    if st is None:
        target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}-", suffix=".tmp", dir=str(target.parent))
    fd_open = True
    try:
        with contextlib.suppress(OSError, AttributeError):
            os.fchmod(fd, mode)
        mv = memoryview(raw)
        try:
            written = 0
            total = len(raw)
            while written < total:
                n = os.write(fd, mv[written:])
                if n <= 0:
                    raise OSError(f"short write on {tmp}")
                written += n
        finally:
            mv.release()
        if fsync:
            os.fsync(fd)
        fd_open = False
        os.close(fd)
        os.replace(tmp, target)
    except BaseException:
        if fd_open:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    if fsync:
        with contextlib.suppress(OSError):
            dir_fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    return target
def atomic_write_json(
    path: str | os.PathLike[str],
    payload: Any,
    *,
    mode: int = 0o600,
    indent: int | None = 2,
    ensure_ascii: bool = False,
    sort_keys: bool = True,
    fsync: bool = True,
    separators: tuple[str, str] | None = None,
) -> Path:
    """Atomically write *payload* as UTF-8 JSON (`0o600` temp file + `fsync` + `os.replace`)."""
    raw = _serialize_json_bytes(
        payload,
        indent=indent,
        ensure_ascii=ensure_ascii,
        sort_keys=sort_keys,
        separators=separators,
    )
    return _atomic_write_bytes(path, raw, mode=mode, fsync=fsync)
def _clamp_ele_num(val: object, default: int = 1) -> int:
    if val is None or (isinstance(val, str) and not val.strip()):
        return max(1, min(16, default))
    return max(1, min(16, int(val)))  # type: ignore[arg-type]
def _safe_nonneg_int(val: object, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, int):
        return max(0, val)
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            return max(0, int(s))
    return default
def _norm_split_names(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k).strip()
        vs = str(v or "").strip()[:64]
        if ks.isdigit() and int(ks) >= 1 and vs:
            out[str(int(ks))] = vs
    return out
def _norm_restore_prefs(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    allowed = (
        "flex_siid",
        "flex_piid",
        "flex_enable_val",
        "flex_enabled",
        "power_on_siid",
        "power_on_piid",
        "power_on_val",
    )
    out: dict[str, Any] = {}
    for k in allowed:
        if k not in raw or raw[k] is None:
            continue
        v = raw[k]
        if isinstance(v, (bool, int, float, str)):
            out[k] = v
    return out
def _norm_member_dids(raw: object) -> list[str]:
    if not isinstance(raw, (list, tuple, set)):
        return []
    seen: list[str] = []
    seen_set: set[str] = set()
    for item in raw:
        s = str(item or "").strip()[:64]
        if s and s not in seen_set:
            seen_set.add(s)
            seen.append(s)
            if len(seen) >= 64:
                break
    return seen
def _parse_iv_index(raw: object) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"invalid iv_index: {raw!r}")
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            raise ValueError(f"invalid iv_index: {raw!r}")
        iv_val = int(s, 16) if (s.lower().startswith("0x") or _HEX8_RE.fullmatch(s)) else int(s, 10)
    elif isinstance(raw, int):
        iv_val = raw
    else:
        raise ValueError(f"invalid iv_index: {raw!r}")
    if not (0 <= iv_val <= 0xFFFFFFFF):
        raise ValueError("iv_index must be in 0..0xFFFFFFFF")
    return iv_val
_PLACEHOLDER_MESH_NAME_RE = re.compile(
    r"^(?:"
    r"(?:Mesh|BLE|Group)\s+(?:0x[0-9a-f]+|[0-9a-f]{2}:[0-9a-f]{2}|\d+|Device)"
    r"|miot\.(?:mesh|ble)(?:\.[0-9a-z_.-]+)?"
    r")$",
    re.IGNORECASE,
)
_PLACEHOLDER_MESH_MODEL_PREFIXES = ("miot.ble", "miot.mesh", "xiaomi.unknown")
def _is_placeholder_mesh_name(name: object, *, did: str = "") -> bool:
    s = str(name or "").strip()
    if not s or (did and s == did):
        return True
    return bool(_PLACEHOLDER_MESH_NAME_RE.fullmatch(s))
def _is_placeholder_mesh_model(model: object) -> bool:
    m = str(model or "").strip().lower()
    return not m or m.startswith(_PLACEHOLDER_MESH_MODEL_PREFIXES)
def _merge_mesh_device_fields(
    prev: dict[str, Any],
    incoming: dict[str, Any],
    *,
    explicit_user_edit: bool = False,
) -> dict[str, Any]:
    """Merge mesh device identity, capability, and control fields without destructive overwrites."""
    out = dict(incoming)
    eff_did = str(out.get("did") or prev.get("did") or "").strip()

    # Identity plane: never let empty or placeholder fields overwrite established identity
    in_name = str(out.get("name") or "").strip()
    prev_name = str(prev.get("name") or "").strip()
    if not in_name:
        if prev_name:
            out["name"] = prev_name[:64]
    elif (
        not explicit_user_edit
        and prev_name
        and not _is_placeholder_mesh_name(prev_name, did=eff_did)
        and _is_placeholder_mesh_name(in_name, did=eff_did)
    ):
        out["name"] = prev_name[:64]

    in_mac = normalize_mac(str(out.get("mac") or ""))
    prev_mac = normalize_mac(str(prev.get("mac") or ""))
    out["mac"] = in_mac or prev_mac

    in_model = str(out.get("model") or "").strip()
    prev_model = str(prev.get("model") or "").strip()
    if not in_model or (
        not _is_placeholder_mesh_model(prev_model) and _is_placeholder_mesh_model(in_model)
    ):
        if prev_model:
            out["model"] = prev_model[:64]

    if not out.get("urn") and prev.get("urn"):
        out["urn"] = str(prev["urn"]).strip()[:128]
    if int(out.get("pdid") or 0) <= 0 and int(prev.get("pdid") or 0) > 0:
        out["pdid"] = int(prev["pdid"])
    for loc_key in ("room", "area", "home_id"):
        if not str(out.get(loc_key) or "").strip() and str(prev.get(loc_key) or "").strip():
            out[loc_key] = str(prev[loc_key]).strip()[:64]

    # Control plane: preserve existing unicast/group address & secret dev_key when omitted
    if int(out.get("pri_address") or 0) == 0 and int(prev.get("pri_address") or 0) > 0:
        out["pri_address"] = int(prev["pri_address"])
    if not out.get("dev_key") and prev.get("dev_key"):
        out["dev_key"] = str(prev["dev_key"]).strip().lower()

    # Capability plane: preserve higher element count & learned protocol/category on non-explicit syncs
    if not explicit_user_edit:
        if int(out.get("ele_num") or 1) < int(prev.get("ele_num") or 1):
            out["ele_num"] = int(prev["ele_num"])
        in_cat = str(out.get("category") or "").strip().lower()
        prev_cat = str(prev.get("category") or "").strip().lower()
        if (not in_cat or in_cat == "switch") and prev_cat in VALID_CATEGORIES and prev_cat != "switch":
            out["category"] = prev_cat
    if int(out.get("mesh_type") or 0) == 0 and int(prev.get("mesh_type") or 0) != 0:
        out["mesh_type"] = int(prev["mesh_type"])
    in_proto = str(out.get("proto") or "auto").strip().lower()
    if in_proto in ("", "auto") and prev.get("proto") in ("miot", "sig"):
        out["proto"] = str(prev["proto"])

    if not explicit_user_edit:
        prev_sn = _norm_split_names(prev.get("split_names"))
        new_sn = _norm_split_names(out.get("split_names"))
        merged_sn = {**prev_sn, **new_sn}
        if merged_sn:
            out["split_names"] = merged_sn
        prev_rp = _norm_restore_prefs(prev.get("restore_prefs"))
        new_rp = _norm_restore_prefs(out.get("restore_prefs"))
        merged_rp = {**prev_rp, **new_rp}
        if merged_rp:
            out["restore_prefs"] = merged_rp
        if is_group_address(int(out.get("pri_address") or 0)):
            m_list = _norm_member_dids(out.get("members") or out.get("member_dids") or prev.get("members"))
            if m_list:
                out["members"] = m_list

    # Preserve non-conflicting auxiliary metadata keys from prev
    for k, v in prev.items():
        if k not in out and v not in (None, "", []):
            out[k] = v
    return out
def _norm_category(val: object, default: str = "switch") -> str:
    cat = str(val or default).strip().lower()
    return cat if cat in VALID_CATEGORIES else "switch"
def _norm_proto(val: object, default: str = "auto") -> str:
    if val is None or (isinstance(val, str) and not val.strip()):
        proto = default.strip().lower()
    else:
        proto = str(val).strip().lower()
    return proto if proto in _VALID_PROTOS else "auto"
def _find_mesh_dev(
    devices: Iterable[dict],
    *,
    did: str = "",
    mac: str = "",
    pri: int = 0,
) -> dict | None:
    items = [d for d in devices if isinstance(d, dict)]
    if did:
        hit = next((d for d in items if d.get("did") == did), None)
        if hit is not None:
            return hit
    if mac:
        hit = next((d for d in items if normalize_mac(d.get("mac", "")) == mac), None)
        if hit is not None:
            return hit
    if pri > 0:
        return next((d for d in items if int(d.get("pri_address") or 0) == pri), None)
    return None
def parse_address(val: object, *, allow_group: bool = True) -> int:
    """Parse hex or decimal SIG Mesh unicast (and optional group) address."""
    return parse_mesh_address(val, allow_group=allow_group)
def _extract_bundle_key(src: dict, obj_key: str, str_keys: tuple[str, ...], list_key: str) -> str:
    obj = src.get(obj_key)
    if isinstance(obj, dict):
        val = str(obj.get("key") or "").strip()
        if val:
            return val
    for key_name in str_keys:
        raw = src.get(key_name)
        if isinstance(raw, str):
            val = raw.strip()
            if val:
                return val
    lst = src.get(list_key)
    if isinstance(lst, list):
        for item in lst:
            if isinstance(item, dict):
                val = str(item.get("key") or "").strip()
                if val:
                    return val
            elif isinstance(item, str):
                val = item.strip()
                if val:
                    return val
    return ""
