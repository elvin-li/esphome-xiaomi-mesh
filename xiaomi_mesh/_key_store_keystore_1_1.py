from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.key_store', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _KeyStoreSplitMixin1:
    __slots__ = ()

    def _backup_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.bak")
    def load(self) -> dict:
        with self._write_lock, self._lock:
            base = default_config()
            raw = _read_json_capped(self.path)
            if raw is not None:
                for section in ("local_ble", "mesh", "mibeacon", "mqtt", "web"):
                    if isinstance(raw.get(section), dict):
                        base[section].update(raw[section])
                if isinstance(raw.get("proxies"), list):
                    base["proxies"] = raw["proxies"]
                if isinstance(raw.get("mesh_gateways"), list):
                    base["mesh_gateways"] = normalize_gateway_list(raw["mesh_gateways"])
            elif self.path.exists() and not self.path.is_symlink():
                backup = self.path.with_name(f"{self.path.name}.corrupt.{int(time.time())}")
                try:
                    raw_corrupt = b""
                    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
                    bfd = os.open(self.path, flags)
                    try:
                        bst = os.fstat(bfd)
                        if stat.S_ISREG(bst.st_mode):
                            chunks_b: list[bytes] = []
                            tot_b = 0
                            while tot_b < _MAX_CONFIG_BYTES:
                                p_b = os.read(bfd, _MAX_CONFIG_BYTES - tot_b)
                                if not p_b:
                                    break
                                chunks_b.append(p_b)
                                tot_b += len(p_b)
                            raw_corrupt = b"".join(chunks_b)
                    finally:
                        with contextlib.suppress(OSError):
                            os.close(bfd)
                    if raw_corrupt:
                        _atomic_write_bytes(backup, raw_corrupt, mode=0o600, fsync=False)
                        _LOGGER.warning("Config file %s could not be parsed; backed up to %s", self.path, backup)
                except OSError as exc:
                    _LOGGER.warning("Config file %s could not be parsed and backup failed: %s", self.path, exc)
            seq_state, seq_raw, seq_err = _read_seq_journal_strict(self.seq_path)
            if seq_state == "corrupt":
                self.seq_journal_corrupt = True
                self.seq_journal_error = seq_err
                _LOGGER.error(
                    "SEQ journal %s is corrupt (%s); refusing silent fallback to stale config.json",
                    self.seq_path,
                    seq_err,
                )
                if not self._allow_corrupt_seq:
                    raise SeqJournalCorruptError(
                        f"SEQ journal {self.seq_path} is corrupt ({seq_err}); manual recovery required"
                    )
            else:
                self.seq_journal_corrupt = False
                self.seq_journal_error = ""
                if seq_state == "ok" and isinstance(seq_raw, dict):
                    s_iv_clamped = seq_raw["iv_index"]
                    s_seq_clamped = seq_raw["seq"]
                    cfg_iv = max(0, min(0xFFFFFFFF, int(base["mesh"].get("iv_index", 0) or 0)))
                    cfg_seq = max(1, min(0xFFFFFF, int(base["mesh"].get("seq", 1) or 1)))
                    if s_iv_clamped > cfg_iv or (s_iv_clamped == cfg_iv and s_seq_clamped > cfg_seq):
                        base["mesh"]["iv_index"] = s_iv_clamped
                        base["mesh"]["seq"] = s_seq_clamped
            self.config = base
            self._mb_cache = None
            self._suppressed_macs_cache = None
            self._last_saved_raw = None
            self._last_saved_fsynced = False
            self._persisted_seq_iv = (
                max(1, min(0xFFFFFF, int(base["mesh"].get("seq", 1) or 1))),
                max(0, min(0xFFFFFFFF, int(base["mesh"].get("iv_index", 0) or 0))),
            )
            self._seq_fsynced = False
            self._last_seq_raw = None
            return self.config
    def save(self, *, fsync: bool = True) -> None:
        with self._write_lock:
            with self._lock:
                raw_bytes = _serialize_json_bytes(self.config)
            if (
                self._last_saved_raw == raw_bytes
                and (not fsync or self._last_saved_fsynced)
                and self.path.exists()
            ):
                return
            _atomic_write_bytes(self.path, raw_bytes, mode=0o600, fsync=fsync)
            self._last_saved_raw = raw_bytes
            self._last_saved_fsynced = bool(fsync)
    def generate_offline_mesh(self, *, force: bool = False) -> dict:
        with self._write_lock:
            bak_bytes: bytes | None = None
            with self._lock:
                m = self.config["mesh"]
                cur_nk = str(m.get("net_key") or "").strip().lower()
                cur_ak = str(m.get("app_key") or "").strip().lower()
                has_dev_key = any(
                    isinstance(d, dict) and bool(str(d.get("dev_key") or "").strip())
                    for d in m.get("devices", [])
                )
                if (cur_nk or cur_ak or has_dev_key) and not force:
                    raise ValueError(
                        "已有 Mesh 密钥或已配网设备（含 dev_key），重新生成会覆盖当前网络；请确认后传入 force=True"
                    )
                if cur_nk and cur_ak:
                    bak_bytes = _serialize_json_bytes(self.config)
                keys = generate_local_mesh_keys()
                used = self._collect_used_unicast_locked(include_gateway=False)
                if 1 in used:
                    chosen = 0x7E88
                    if chosen in used:
                        chosen = next((cand for cand in range(0x7E00, 0x7EFF) if cand not in used), 0)
                    if chosen == 0:
                        chosen = next((cand for cand in range(2, 0x8000) if cand not in used), 0x7EFE)
                    keys["unicast_address"] = chosen
                m["net_key"] = keys["net_key"]
                m["app_key"] = keys["app_key"]
                m["iv_index"] = keys["iv_index"]
                m["unicast_address"] = keys["unicast_address"]
                m["seq"] = 1
                raw_bytes = _serialize_json_bytes(self.config)
            if bak_bytes is not None:
                _atomic_write_bytes(self._backup_path(), bak_bytes, mode=0o600, fsync=True)
            _atomic_write_bytes(self.path, raw_bytes, mode=0o600, fsync=True)
            self._last_saved_raw = raw_bytes
            self._last_saved_fsynced = True
            self.persist_seq_iv(1, keys["iv_index"], fsync=True, _allow_recovery=True)
            return keys
    def set_mesh_keys(
        self,
        net_key: str | None = None,
        app_key: str | None = None,
        *,
        iv_index: int | str | None = None,
        unicast_address: int | str | None = None,
        seq: int | None = None,
    ) -> dict[str, Any]:
        """Validate and persist explicit UI edits to Mesh keys, IV index, and controller unicast."""
        with self._write_lock:
            bak_bytes: bytes | None = None
            with self._lock:
                m = self.config["mesh"]
                cur_nk = str(m.get("net_key") or "").strip().lower()
                cur_ak = str(m.get("app_key") or "").strip().lower()
                nk = str(net_key).strip().lower() if (net_key is not None and str(net_key).strip()) else cur_nk
                ak = str(app_key).strip().lower() if (app_key is not None and str(app_key).strip()) else cur_ak
                if not nk or not ak:
                    raise ValueError("net_key 和 app_key 均不能为空")
                if not _HEX32_RE.fullmatch(nk):
                    raise ValueError("net_key must be 32 hex characters (16 bytes)")
                if not _HEX32_RE.fullmatch(ak):
                    raise ValueError("app_key must be 32 hex characters (16 bytes)")
                iv_val = _parse_iv_index(iv_index) if iv_index is not None else int(m.get("iv_index", 0))
                if unicast_address is not None:
                    uni_val = parse_address(unicast_address, allow_group=False)
                    if not (1 <= uni_val <= 0x7FFF):
                        raise ValueError("unicast_address must be in 0x0001..0x7FFF")
                    for d in m.get("devices", []):
                        if not isinstance(d, dict):
                            continue
                        p = int(d.get("pri_address") or 0)
                        if not (1 <= p <= 0x7FFF):
                            continue
                        n = max(1, min(16, int(d.get("ele_num") or 1)))
                        if p <= uni_val <= p + n - 1:
                            raise ValueError(
                                f"网关单播地址 0x{uni_val:04X} 与设备「{d.get('name') or d.get('did')}」(0x{p:04X}) 冲突"
                            )
                else:
                    uni_val = int(m.get("unicast_address") or 1)
                seq_val = max(1, min(0xFFFFFF, int(seq))) if seq is not None else max(1, int(m.get("seq") or 1))
                if cur_nk and cur_ak and (nk != cur_nk or ak != cur_ak):
                    bak_bytes = _serialize_json_bytes(self.config)
                m["net_key"] = nk
                m["app_key"] = ak
                m["iv_index"] = iv_val
                m["unicast_address"] = uni_val
                m["seq"] = seq_val
                raw_bytes = _serialize_json_bytes(self.config)
                result = {
                    "net_key": nk,
                    "app_key": ak,
                    "iv_index": iv_val,
                    "unicast_address": uni_val,
                    "seq": seq_val,
                }
            if bak_bytes is not None:
                _atomic_write_bytes(self._backup_path(), bak_bytes, mode=0o600, fsync=True)
            if self._last_saved_raw != raw_bytes or not self._last_saved_fsynced or not self.path.exists():
                _atomic_write_bytes(self.path, raw_bytes, mode=0o600, fsync=True)
                self._last_saved_raw = raw_bytes
                self._last_saved_fsynced = True
            self.persist_seq_iv(seq_val, iv_val, fsync=True, _allow_recovery=True)
            return result
    def persist_seq_iv(
        self,
        seq: int,
        iv_index: int,
        *,
        fsync: bool = False,
        _allow_recovery: bool = False,
    ) -> None:
        """Persist SEQ and IV index to dedicated tiny journal without rewriting full `config.json`."""
        s_val = max(1, min(0xFFFFFF, int(seq)))
        iv_val = max(0, min(0xFFFFFFFF, int(iv_index)))
        with self._seq_write_lock:
            if self.seq_journal_corrupt and not _allow_recovery:
                raise SeqJournalCorruptError(
                    f"Refusing to overwrite corrupt SEQ journal {self.seq_path}: {self.seq_journal_error}"
                )
            if (
                not _allow_recovery
                and self._persisted_seq_iv == (s_val, iv_val)
                and (not fsync or self._seq_fsynced)
                and self.seq_path.exists()
            ):
                with self._lock:
                    m = self.config["mesh"]
                    m["seq"] = s_val
                    m["iv_index"] = iv_val
                return
            seq_bytes = _serialize_json_bytes({"iv_index": iv_val, "seq": s_val})
            if (
                not _allow_recovery
                and self._last_seq_raw == seq_bytes
                and (not fsync or self._seq_fsynced)
                and self.seq_path.exists()
            ):
                self._persisted_seq_iv = (s_val, iv_val)
                with self._lock:
                    m = self.config["mesh"]
                    m["seq"] = s_val
                    m["iv_index"] = iv_val
                return
            _atomic_write_bytes(self.seq_path, seq_bytes, mode=0o600, fsync=fsync)
            with self._lock:
                m = self.config["mesh"]
                m["seq"] = s_val
                m["iv_index"] = iv_val
            self._last_seq_raw = seq_bytes
            self._seq_fsynced = bool(fsync)
            self._persisted_seq_iv = (s_val, iv_val)
            self.seq_journal_corrupt = False
            self.seq_journal_error = ""
    def recover_seq_journal(self, *, seq: int, iv_index: int) -> tuple[int, int]:
        """Explicitly replace a corrupt SEQ journal with operator-confirmed `(seq, iv_index)`."""
        s_val = max(1, min(0xFFFFFF, int(seq)))
        iv_val = max(0, min(0xFFFFFFFF, int(iv_index)))
        self.persist_seq_iv(s_val, iv_val, fsync=True, _allow_recovery=True)
        return s_val, iv_val
    def set_mqtt(self, cfg: dict[str, Any]) -> dict[str, Any]:
        """Validate, update, and persist MQTT bridge settings."""
        if not isinstance(cfg, dict):
            raise ValueError("mqtt config must be a JSON object")
        with self._lock:
            new_mq = dict(self.config["mqtt"])
            new_mq["enabled"] = bool(cfg.get("enabled", new_mq.get("enabled", False)))
            if "host" in cfg:
                new_mq["host"] = str(cfg["host"] or "").strip()
            if "port" in cfg:
                port_val = int(cfg["port"] or 1883)
                if not (1 <= port_val <= 65535):
                    raise ValueError("MQTT 端口必须在 1..65535 之间")
                new_mq["port"] = port_val
            if "tls" in cfg:
                new_mq["tls"] = bool(cfg["tls"])
            if "username" in cfg:
                new_mq["username"] = str(cfg["username"] or "").strip()
            if str(cfg.get("password") or ""):
                new_mq["password"] = str(cfg["password"])
            if "discovery_prefix" in cfg and str(cfg["discovery_prefix"]).strip():
                new_mq["discovery_prefix"] = str(cfg["discovery_prefix"]).strip()
            if "topic_prefix" in cfg and str(cfg["topic_prefix"]).strip():
                new_mq["topic_prefix"] = str(cfg["topic_prefix"]).strip()
            if new_mq["enabled"] and not new_mq.get("host"):
                raise ValueError("启用 MQTT 时必须填写 Broker 地址")
            self.config["mqtt"] = new_mq
            out = dict(new_mq)
        self.save()
        return out
    def import_bundle(self, payload: dict) -> dict:
        parsed = parse_import_bundle(payload)
        with self._write_lock:
            bak_bytes: bytes | None = None
            with self._lock:
                if "mesh" in parsed:
                    m = parsed["mesh"]
                    cur_mesh = self.config["mesh"]
                    cur_nk = str(cur_mesh.get("net_key") or "").strip().lower()
                    cur_ak = str(cur_mesh.get("app_key") or "").strip().lower()
                    cur_uni = int(cur_mesh.get("unicast_address") or 1)
                    keep_cur_uni = cur_uni != 1
                    new_uni = cur_uni if keep_cur_uni else int(m.get("unicast_address", cur_uni))

                    existing_list = [
                        d for d in cur_mesh.get("devices", []) if isinstance(d, dict) and d.get("did")
                    ]
                    by_did: dict[str, dict] = {}
                    did_by_mac: dict[str, str] = {}
                    did_by_pri: dict[int, str] = {}
                    for d in existing_list:
                        d_id = str(d["did"])
                        d_copy = dict(d)
                        by_did[d_id] = d_copy
                        d_mac = normalize_mac(str(d_copy.get("mac") or ""))
                        if d_mac:
                            did_by_mac.setdefault(d_mac, d_id)
                        d_pri = int(d_copy.get("pri_address") or 0)
                        if d_pri > 0:
                            did_by_pri.setdefault(d_pri, d_id)

                    if "devices" in m:
                        for dev in m["devices"]:
                            dev_copy = dict(dev)
                            prev_did = dev_copy["did"] if dev_copy["did"] in by_did else ""
                            if not prev_did and dev_copy.get("mac"):
                                prev_did = did_by_mac.get(dev_copy["mac"], "")
                            if not prev_did and int(dev_copy.get("pri_address") or 0) > 0:
                                prev_did = did_by_pri.get(int(dev_copy["pri_address"]), "")
                            prev = by_did.get(prev_did) if prev_did else None
                            if prev is not None:
                                dev_copy = _merge_mesh_device_fields(prev, dev_copy, explicit_user_edit=False)
                                old_mac = normalize_mac(str(prev.get("mac") or ""))
                                if old_mac and did_by_mac.get(old_mac) == prev["did"]:
                                    did_by_mac.pop(old_mac, None)
                                old_pri = int(prev.get("pri_address") or 0)
                                if old_pri > 0 and did_by_pri.get(old_pri) == prev["did"]:
                                    did_by_pri.pop(old_pri, None)
                                if prev["did"] != dev_copy["did"]:
                                    by_did.pop(prev["did"], None)
                            by_did[dev_copy["did"]] = dev_copy
                            new_mac = normalize_mac(str(dev_copy.get("mac") or ""))
                            if new_mac:
                                did_by_mac[new_mac] = dev_copy["did"]
                            new_pri = int(dev_copy.get("pri_address") or 0)
                            if new_pri > 0:
                                did_by_pri[new_pri] = dev_copy["did"]

                    if "unicast_address" in m and not keep_cur_uni:
                        for d in by_did.values():
                            p = int(d.get("pri_address") or 0)
                            if not (1 <= p <= 0x7FFF):
                                continue
                            n = max(1, min(16, int(d.get("ele_num") or 1)))
                            if p <= new_uni <= p + n - 1:
                                raise ValueError(
                                    f"网关单播地址 0x{new_uni:04X} 与设备「{d.get('name') or d.get('did')}」(0x{p:04X}) 冲突"
                                )

                    new_nk = str(m.get("net_key") or cur_nk).strip().lower()
                    new_ak = str(m.get("app_key") or cur_ak).strip().lower()
                    if cur_nk and cur_ak and (new_nk != cur_nk or new_ak != cur_ak):
                        bak_bytes = _serialize_json_bytes(self.config)

                    for k in ("net_key", "app_key", "iv_index"):
                        if k in m:
                            cur_mesh[k] = m[k]
                    if "unicast_address" in m and not keep_cur_uni:
                        cur_mesh["unicast_address"] = m["unicast_address"]
                    if "devices" in m:
                        cur_mesh["devices"] = list(by_did.values())
                if "mibeacon" in parsed:
                    by_mac = {
                        normalize_mac(d.get("mac", "")): dict(d)
                        for d in self.config["mibeacon"].get("devices", [])
                        if isinstance(d, dict) and normalize_mac(d.get("mac", ""))
                    }
                    for dev in parsed["mibeacon"]["devices"]:
                        dev_copy = dict(dev)
                        prev_mb = by_mac.get(dev_copy["mac"])
                        # Preserve existing non-placeholder beaconkey & model when re-importing
                        if prev_mb is not None:
                            prev_bk = str(prev_mb.get("beaconkey") or "").strip().lower()
                            if not dev_copy.get("beaconkey") and prev_bk and not is_placeholder_beaconkey(prev_bk):
                                dev_copy["beaconkey"] = prev_bk
                            if not dev_copy.get("model") and prev_mb.get("model"):
                                dev_copy["model"] = str(prev_mb["model"]).strip()[:64]
                            if not dev_copy.get("room") and prev_mb.get("room"):
                                dev_copy["room"] = str(prev_mb["room"]).strip()[:64]
                        by_mac[dev_copy["mac"]] = dev_copy
                    self.config["mibeacon"]["devices"] = list(by_mac.values())
                    self._mb_cache = None
                if "mesh_gateways" in parsed:
                    self.config["mesh_gateways"] = merge_gateway_lists(
                        self.config.get("mesh_gateways", []),
                        parsed["mesh_gateways"],
                    )
                raw_bytes = _serialize_json_bytes(self.config)
            if bak_bytes is not None:
                _atomic_write_bytes(self._backup_path(), bak_bytes, mode=0o600, fsync=True)
            if self._last_saved_raw != raw_bytes or not self._last_saved_fsynced or not self.path.exists():
                _atomic_write_bytes(self.path, raw_bytes, mode=0o600, fsync=True)
                self._last_saved_raw = raw_bytes
                self._last_saved_fsynced = True
            self.persist_seq_iv(
                max(1, int(self.config["mesh"].get("seq") or 1)),
                max(0, int(self.config["mesh"].get("iv_index") or 0)),
                fsync=True,
                _allow_recovery=True,
            )
            return parsed
    def upsert_proxy(
        self,
        host: str,
        port: int = 6053,
        *,
        noise_psk: str = "",
        name: str = "",
        enabled: bool = True,
        room: str | None = None,
    ) -> dict:
        with self._lock:
            h = host.strip()
            if not h:
                raise ValueError("proxy host cannot be empty")
            p = int(port)
            if not (1 <= p <= 65535):
                raise ValueError("proxy port must be 1..65535")
            proxies = [x for x in self.config.get("proxies", []) if isinstance(x, dict)]
            existing = next((x for x in proxies if x.get("host") == h and int(x.get("port", 6053)) == p), None)
            if existing is not None:
                existing["name"] = name.strip() or existing.get("name", "")
                existing["enabled"] = bool(enabled)
                if noise_psk.strip():
                    existing["noise_psk"] = noise_psk.strip()
                if room is not None:
                    clean_r = str(room).strip()[:64]
                    if clean_r:
                        existing["room"] = clean_r
                    else:
                        existing.pop("room", None)
                entry = existing
            else:
                entry = {
                    "host": h,
                    "port": p,
                    "noise_psk": noise_psk.strip(),
                    "name": name.strip() or f"{h}:{p}",
                    "enabled": bool(enabled),
                }
                if room is not None and str(room).strip():
                    entry["room"] = str(room).strip()[:64]
                proxies.append(entry)
            self.config["proxies"] = proxies
        self.save()
        return entry
    def remove_proxy(self, host: str, port: int = 6053) -> bool:
        with self._lock:
            before = len(self.config.get("proxies", []))
            self.config["proxies"] = [
                x
                for x in self.config.get("proxies", [])
                if not (isinstance(x, dict) and x.get("host") == host.strip() and int(x.get("port", 6053)) == int(port))
            ]
            changed = len(self.config["proxies"]) != before
        if changed:
            self.save()
        return changed
    def advance_seq_stride(self, stride: int = 64) -> int:
        """Advance persisted SEQ by a safety stride so unclean restarts never trigger replay drops."""
        with self._lock:
            if self.seq_journal_corrupt:
                raise SeqJournalCorruptError(
                    f"Refusing advance_seq_stride with corrupt SEQ journal {self.seq_path}"
                )
            m = self.config["mesh"]
            cur = max(1, int(m.get("seq") or 1))
            iv_val = max(0, min(0xFFFFFFFF, int(m.get("iv_index", 0) or 0)))
            changed = bool(m.get("net_key") and m.get("app_key"))
            if changed:
                bumped = min(0xFFFFFF, cur + max(1, int(stride)))
                res = bumped
            else:
                res = cur
        if changed:
            self.persist_seq_iv(res, iv_val, fsync=True)
        return res
    def _collect_used_unicast_locked(
        self,
        *,
        exclude_did: str = "",
        extra_used: set[int] | None = None,
        include_gateway: bool = False,
    ) -> set[int]:
        used: set[int] = {a for a in (extra_used or ()) if 1 <= a <= 0x7FFF}
        if include_gateway:
            used.add(int(self.config["mesh"].get("unicast_address") or 1))
        for d in self.config["mesh"].get("devices", []):
            if not isinstance(d, dict) or (exclude_did and d.get("did") == exclude_did):
                continue
            p = int(d.get("pri_address") or 0)
            n = max(1, min(16, int(d.get("ele_num") or 1)))
            if 1 <= p <= 0x7FFF:
                used.update(range(p, p + n))
        return used
    def rotate_controller_address(
        self,
        addr: int | None = None,
        *,
        extra_used: set[int] | None = None,
    ) -> int:
        """Switch controller unicast address to an unused high slot (`0x7E00..0x7EFE`) and reset SEQ=1.

        Avoids Replay Protection List (RPL) collisions when importing keys from an active
        Xiaomi gateway whose `uni_address=0x0001` already has a much higher SEQ counter.
        """
        with self._lock:
            used = self._collect_used_unicast_locked(extra_used=extra_used)
            cur_addr = int(self.config["mesh"].get("unicast_address") or 1)

            if addr is not None:
                chosen = parse_address(addr, allow_group=False)
                if not (1 <= chosen <= 0x7FFF):
                    raise ValueError("unicast_address must be in 0x0001..0x7FFF")
                if chosen in used:
                    raise ValueError(f"单播地址 0x{chosen:04X} 已被已有设备占用")
            else:
                avoid = used | {cur_addr}
                preferred = 0x7E88
                if preferred not in avoid:
                    chosen = preferred
                else:
                    chosen = 0
                    for _ in range(32):
                        cand = 0x7E00 + secrets.randbelow(0xEF)
                        if cand not in avoid:
                            chosen = cand
                            break
                    if chosen == 0:
                        for cand in range(0x7E00, 0x7EFF):
                            if cand not in avoid:
                                chosen = cand
                                break
                    if chosen == 0:
                        chosen = 0x7EFE

            self.config["mesh"]["unicast_address"] = chosen
            self.config["mesh"]["seq"] = 1
            cur_iv = max(0, min(0xFFFFFFFF, int(self.config["mesh"].get("iv_index", 0) or 0)))
        self.save()
        self.persist_seq_iv(1, cur_iv, fsync=True, _allow_recovery=True)
        return chosen
    def next_free_unicast_address(
        self,
        *,
        start: int = 0x0010,
        ele_num: int = 1,
        exclude_did: str = "",
        extra_used: set[int] | None = None,
    ) -> int:
        """Return the lowest free contiguous unicast range `[addr, addr + ele_num - 1]`."""
        with self._lock:
            need = max(1, min(16, int(ele_num)))
            used = self._collect_used_unicast_locked(
                exclude_did=exclude_did,
                extra_used=extra_used,
                include_gateway=True,
            )
            cand = max(2, min(0x7FFF, int(start)))
            while cand + need - 1 <= 0x7FFF:
                if all((cand + off) not in used for off in range(need)):
                    return cand
                cand += 1
            return 0x0010
