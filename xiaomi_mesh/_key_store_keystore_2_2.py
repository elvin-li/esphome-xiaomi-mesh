from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.key_store', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _KeyStoreSplitMixin2:
    __slots__ = ()

    def find_address_conflict(
        self,
        pri_address: int,
        ele_num: int = 1,
        *,
        exclude_did: str = "",
        exclude_dids: set[str] | None = None,
        allow_group: bool = True,
    ) -> str | None:
        """Check whether `[pri_address, pri_address + ele_num - 1]` overlaps gateway or another saved device."""
        with self._lock:
            skip = set(exclude_dids or ())
            if exclude_did:
                skip.add(exclude_did)
            if is_group_address(pri_address):
                if not allow_group:
                    return f"单播地址 0x{pri_address:04X} 超出有效单播范围 (0x0001..0x7FFF)"
                for d in self.config["mesh"].get("devices", []):
                    if not isinstance(d, dict) or (skip and d.get("did") in skip):
                        continue
                    p = int(d.get("pri_address") or 0)
                    if p == pri_address:
                        other_name = str(d.get("name") or d.get("did") or f"0x{p:04X}")
                        return f"组控地址 0x{pri_address:04X} 已被已有设备「{other_name}」占用"
                return None

            n = max(1, min(16, int(ele_num)))
            lo = pri_address
            hi = pri_address + n - 1
            gw_addr = int(self.config["mesh"].get("unicast_address") or 1)
            span_err = validate_device_unicast_span(pri_address, n, controller_addr=gw_addr)
            if span_err:
                if lo < 0x0002 or hi > 0x7FFF:
                    if allow_group:
                        return f"地址 0x{lo:04X} 超出有效范围（设备单播 0x0002..0x7EFF 或组控 0xC000..0xFEFF）"
                    return f"单播地址范围 0x{lo:04X}..0x{hi:04X} 超出有效设备范围 (0x0002..0x7EFF)"
                if hi >= 0x7F00:
                    return f"单播地址范围 0x{lo:04X}..0x{hi:04X} 与预留地址段 0x7F00..0x7FFF 冲突"
                return f"单播地址 0x{lo:04X} 与网关自身地址 0x{gw_addr:04X} 冲突"
            for d in self.config["mesh"].get("devices", []):
                if not isinstance(d, dict) or (skip and d.get("did") in skip):
                    continue
                p = int(d.get("pri_address") or 0)
                dn = max(1, min(16, int(d.get("ele_num") or 1)))
                if not (1 <= p <= 0x7FFF):
                    continue
                d_hi = p + dn - 1
                if not (hi < p or lo > d_hi):
                    other_name = str(d.get("name") or d.get("did") or f"0x{p:04X}")
                    span = f"0x{p:04X}" if dn == 1 else f"0x{p:04X}..0x{d_hi:04X}"
                    return f"单播地址与已有设备「{other_name}」({span}) 冲突"
            return None
    def upsert_mesh_device(self, dev: dict, *, fsync: bool = True) -> dict:
        with self._lock:
            raw_mac = str(dev.get("mac") or "").strip()
            mac = normalize_mac(raw_mac)
            if raw_mac and not mac:
                raise ValueError("MAC 地址格式无效（应为 AA:BB:CC:DD:EE:FF）")
            pri_raw = dev.get("pri_address")
            if isinstance(pri_raw, bool):
                raise ValueError("pri_address must be in 0x0001..0x7FFF or 0xC000..0xFEFF")
            if (
                pri_raw is None
                or (isinstance(pri_raw, str) and not pri_raw.strip())
                or pri_raw == 0
                or (isinstance(pri_raw, str) and pri_raw.strip().lower() in _ZERO_ADDR_STRS)
            ):
                pri = 0
            else:
                pri = parse_address(pri_raw)
                if pri == 0:
                    raise ValueError("pri_address must be in 0x0001..0x7FFF or 0xC000..0xFEFF")
            if pri == 0 and not mac:
                raise ValueError("请填写设备 MAC 地址（或展开高级选项填写单播 / 组控地址）")

            explicit_did = str(dev.get("did") or "").strip()
            existing = _find_mesh_dev(
                self.config["mesh"].get("devices", []),
                did=explicit_did,
                mac=mac,
                pri=pri,
            )

            # Keep existing pri_address when editing a MAC-first device without changing address
            if pri == 0 and existing is not None and int(existing.get("pri_address") or 0) > 0:
                pri = int(existing["pri_address"])

            is_grp = is_group_address(pri)
            ele_num = 1 if is_grp else _clamp_ele_num(dev.get("ele_num"), int((existing.get("ele_num") if existing else 1) or 1))

            if explicit_did:
                did = explicit_did
            elif existing is not None and existing.get("did"):
                did = str(existing["did"])
            elif pri > 0:
                did = f"mesh_{pri:04x}"
            else:
                did = f"mesh_{mac.replace(':', '').lower()}"

            remove_dids = {did}
            if existing is not None and existing.get("did"):
                remove_dids.add(str(existing["did"]))

            if pri > 0:
                conflict = self.find_address_conflict(pri, ele_num, exclude_dids=remove_dids, allow_group=True)
                if conflict:
                    raise ValueError(conflict)

            cat = _norm_category(dev.get("category"), str((existing.get("category") if existing else "switch") or "switch"))
            proto = _norm_proto(dev.get("proto"), str((existing.get("proto") if existing else "auto") or "auto"))
            dkey = str(dev.get("dev_key") or dev.get("device_key") or "").strip().lower()
            if dkey and not _HEX32_RE.fullmatch(dkey):
                raise ValueError("dev_key must be 32 hex characters")
            if not dkey and existing is not None:
                dkey = str(existing.get("dev_key") or "").strip().lower()
            default_name = f"Mesh {mac[-5:]}" if mac else (f"Group 0x{pri:04X}" if is_grp else f"Mesh 0x{pri:04X}")
            rec: dict[str, Any] = {
                "did": did,
                "name": str(dev.get("name") or (existing.get("name") if existing else "") or default_name).strip()[:64],
                "mac": mac or (normalize_mac(str(existing.get("mac") or "")) if existing else ""),
                "pdid": _safe_nonneg_int(dev.get("pdid"), int(existing.get("pdid") or 0) if existing else 0),
                "model": str(dev.get("model") or (existing.get("model") if existing else "") or "").strip()[:64],
                "urn": str(dev.get("urn") or dev.get("spec_type") or (existing.get("urn") if existing else "") or "").strip()[:128],
                "pri_address": pri,
                "ele_num": ele_num,
                "mesh_type": _safe_nonneg_int(dev.get("mesh_type"), int(existing.get("mesh_type") or 0) if existing else 0),
                "category": cat,
                "proto": proto,
                "dev_key": dkey,
            }
            if "room" in dev:
                clean_room = str(dev.get("room") or "").strip()[:64]
                if clean_room:
                    rec["room"] = clean_room
            elif existing is not None and existing.get("room"):
                rec["room"] = str(existing["room"]).strip()[:64]
            if "split_names" in dev:
                s_names = _norm_split_names(dev.get("split_names"))
            elif existing is not None:
                s_names = _norm_split_names(existing.get("split_names"))
            else:
                s_names = {}
            if s_names:
                rec["split_names"] = s_names
            r_prefs = _norm_restore_prefs(
                dev.get("restore_prefs") if "restore_prefs" in dev else (existing.get("restore_prefs") if existing else None)
            )
            if r_prefs:
                rec["restore_prefs"] = r_prefs
            if is_grp:
                m_raw = (
                    dev.get("members")
                    if dev.get("members") is not None
                    else (
                        dev.get("member_dids")
                        if dev.get("member_dids") is not None
                        else (existing.get("members") if existing else None)
                    )
                )
                members = _norm_member_dids(m_raw)
                if members:
                    rec["members"] = members
            if existing is not None:
                rec = _merge_mesh_device_fields(existing, rec, explicit_user_edit=True)
            devs = [
                d
                for d in self.config["mesh"].get("devices", [])
                if isinstance(d, dict) and d.get("did") not in remove_dids
            ]
            devs.append(rec)
            self.config["mesh"]["devices"] = devs
        self.save(fsync=fsync)
        return rec
    def remove_mesh_device(self, did: str) -> bool:
        with self._lock:
            before = len(self.config["mesh"].get("devices", []))
            self.config["mesh"]["devices"] = [
                d for d in self.config["mesh"].get("devices", []) if not (isinstance(d, dict) and d.get("did") == did)
            ]
            changed = len(self.config["mesh"]["devices"]) != before
        if changed:
            self.save()
        return changed
    def remove_mibeacon_device(self, mac: str) -> bool:
        with self._lock:
            norm = normalize_mac(mac)
            if not norm:
                return False
            before = len(self.config["mibeacon"].get("devices", []))
            self.config["mibeacon"]["devices"] = [
                d
                for d in self.config["mibeacon"].get("devices", [])
                if not (isinstance(d, dict) and normalize_mac(d.get("mac", "")) == norm)
            ]
            changed = len(self.config["mibeacon"]["devices"]) != before
            if changed:
                self._mb_cache = None
        if changed:
            self.save()
        return changed
    def export_bundle(self, *, include_secrets: bool = False) -> dict:
        """Export a portable JSON bundle compatible with HACS `import_json`, backups & nRF Mesh."""
        with self._lock:
            m = self.config["mesh"]
            mesh_devs = []
            for d in m.get("devices", []):
                if not isinstance(d, dict):
                    continue
                item: dict[str, Any] = {
                    "did": d.get("did", ""),
                    "name": d.get("name", ""),
                    "mac": d.get("mac", ""),
                    "pdid": int(d.get("pdid") or 0),
                    "model": d.get("model", ""),
                    "urn": d.get("urn", ""),
                    "pri_address": int(d.get("pri_address") or 0),
                    "ele_num": int(d.get("ele_num") or 1),
                    "mesh_type": int(d.get("mesh_type") or 0),
                    "category": d.get("category", "switch"),
                    "proto": str(d.get("proto") or "auto"),
                }
                if d.get("room"):
                    item["room"] = str(d["room"]).strip()[:64]
                s_names = _norm_split_names(d.get("split_names"))
                if s_names:
                    item["split_names"] = s_names
                r_prefs = _norm_restore_prefs(d.get("restore_prefs"))
                if r_prefs:
                    item["restore_prefs"] = r_prefs
                if is_group_address(int(d.get("pri_address") or 0)):
                    members = _norm_member_dids(d.get("members") or d.get("member_dids"))
                    if members:
                        item["members"] = members
                if include_secrets and d.get("dev_key"):
                    item["dev_key"] = d["dev_key"]
                mesh_devs.append(item)

            mesh_out: dict = {
                "iv_index": int(m.get("iv_index", 0)),
                "unicast_address": int(m.get("unicast_address", 1)),
                "devices": mesh_devs,
            }
            if include_secrets:
                mesh_out["net_key"] = str(m.get("net_key") or "")
                mesh_out["app_key"] = str(m.get("app_key") or "")

            mb_devs = []
            for d in self.config["mibeacon"].get("devices", []):
                if not isinstance(d, dict):
                    continue
                mb_item = {
                    "mac": d.get("mac", ""),
                    "did": d.get("did", ""),
                    "name": d.get("name", ""),
                    "model": d.get("model", ""),
                }
                if d.get("room"):
                    mb_item["room"] = str(d["room"]).strip()[:64]
                if include_secrets and d.get("beaconkey") and not is_placeholder_beaconkey(d.get("beaconkey")):
                    mb_item["beaconkey"] = d["beaconkey"]
                mb_devs.append(mb_item)

            out_bundle: dict[str, Any] = {"mesh": mesh_out, "mibeacon": {"devices": mb_devs}}
            gws = self.config.get("mesh_gateways", [])
            if gws:
                out_bundle["mesh_gateways"] = (
                    normalize_gateway_list(gws) if include_secrets else redact_gateway_list(gws)
                )
            return out_bundle
    def upsert_mibeacon_device(
        self,
        mac: str,
        *,
        name: str = "",
        beaconkey: str = "",
        model: str = "",
        room: str | None = None,
    ) -> dict:
        with self._lock:
            norm = normalize_mac(mac)
            if not norm:
                raise ValueError("invalid MAC address")
            key = beaconkey.strip().lower()
            if key and not _HEX24_OR_32_RE.fullmatch(key):
                raise ValueError("beaconkey must be 24 or 32 hex chars")
            if is_placeholder_beaconkey(key):
                raise ValueError("beaconkey cannot be a placeholder (all 0s or all Fs)")
            devs = [d for d in self.config["mibeacon"].get("devices", []) if isinstance(d, dict)]
            existing = next((d for d in devs if normalize_mac(d.get("mac", "")) == norm), None)
            if existing is not None:
                if name.strip():
                    existing["name"] = name.strip()[:64]
                if key:
                    existing["beaconkey"] = key
                elif is_placeholder_beaconkey(existing.get("beaconkey")):
                    existing["beaconkey"] = ""
                if model.strip():
                    existing["model"] = model.strip()[:64]
                if room is not None:
                    clean_r = str(room).strip()[:64]
                    if clean_r:
                        existing["room"] = clean_r
                    else:
                        existing.pop("room", None)
                rec = existing
            else:
                rec = {
                    "mac": norm,
                    "did": f"ble_{norm.replace(':', '').lower()}",
                    "name": name.strip()[:64] or f"MiBeacon {norm[-5:]}",
                    "beaconkey": key,
                    "model": model.strip()[:64],
                }
                if room is not None and str(room).strip():
                    rec["room"] = str(room).strip()[:64]
                devs.append(rec)
            self.config["mibeacon"]["devices"] = devs
            supp = self.config["mibeacon"].get("suppressed_macs")
            if isinstance(supp, list):
                filtered_supp = [m for m in supp if normalize_mac(str(m)) != norm]
                if len(filtered_supp) != len(supp):
                    self.config["mibeacon"]["suppressed_macs"] = filtered_supp
            self._suppressed_macs_cache = None
            self._mb_cache = None
        self.save()
        return rec
    def mesh_devices(self) -> list[MeshDevice]:
        with self._lock:
            out: list[MeshDevice] = []
            for d in self.config["mesh"].get("devices", []):
                if not isinstance(d, dict) or not d.get("did"):
                    continue
                out.append(
                    MeshDevice(
                        did=str(d["did"]),
                        name=str(d.get("name") or d["did"]),
                        mac=normalize_mac(str(d.get("mac") or "")),
                        pdid=int(d.get("pdid") or 0),
                        model=str(d.get("model") or ""),
                        urn=str(d.get("urn") or ""),
                        pri_address=int(d.get("pri_address") or 0),
                        ele_num=int(d.get("ele_num") or 1),
                        mesh_type=int(d.get("mesh_type") or 0),
                        category=str(d.get("category") or "switch"),
                        proto=str(d.get("proto") or "auto"),
                        dev_key=str(d.get("dev_key") or "").strip().lower(),
                        room=str(d.get("room") or "").strip()[:64],
                        restore_prefs=_norm_restore_prefs(d.get("restore_prefs")),
                        member_dids=tuple(_norm_member_dids(d.get("members") or d.get("member_dids"))),
                        saved=True,
                    )
                )
            return out
    def _ensure_mb_cache_locked(self) -> dict[str, tuple[dict, bytes]]:
        if self._mb_cache is not None:
            return self._mb_cache
        cache: dict[str, tuple[dict, bytes]] = {}
        for d in self.config["mibeacon"].get("devices", []):
            if not isinstance(d, dict):
                continue
            mac = normalize_mac(str(d.get("mac") or ""))
            if not mac:
                continue
            bkey = b""
            raw_key = str(d.get("beaconkey") or "").strip()
            if raw_key and not is_placeholder_beaconkey(raw_key):
                with contextlib.suppress(ValueError):
                    bkey = bytes.fromhex(raw_key)
            cache[mac] = (dict(d), bkey)
        self._mb_cache = cache
        return cache
    def mibeacon_entry_for_mac(self, mac: str) -> tuple[dict, bytes] | None:
        """Fast cached lookup returning `(device_dict, decoded_beaconkey_bytes)` for normalized MAC."""
        cache = self._mb_cache
        if cache is not None:
            return cache.get(mac)
        with self._lock:
            return self._ensure_mb_cache_locked().get(mac)
    def mibeacon_keys_by_mac(self) -> dict[str, dict]:
        with self._lock:
            return {mac: dict(meta) for mac, (meta, _bkey) in self._ensure_mb_cache_locked().items()}
    def redacted_config(
        self,
        *,
        include_devices: bool = True,
        include_mibeacon_devices: bool | None = None,
    ) -> dict:
        """Return safe UI/API view of config with all cryptographic secrets redacted."""
        with self._lock:
            cfg = self.config
            mesh = cfg["mesh"]
            mqtt = cfg["mqtt"]
            mesh_out: dict[str, Any] = {
                "has_net_key": bool(mesh.get("net_key")),
                "has_app_key": bool(mesh.get("app_key")),
                "iv_index": int(mesh.get("iv_index", 0)),
                "unicast_address": int(mesh.get("unicast_address", 1)),
                "auto_assign_room": bool(mesh.get("auto_assign_room", True)),
                "auto_self_heal": bool(mesh.get("auto_self_heal", True)),
            }
            if include_devices:
                mesh_out["devices"] = [
                    {
                        **{k: v for k, v in d.items() if k != "dev_key"},
                        "has_dev_key": bool(d.get("dev_key")),
                        "is_group": is_group_address(int(d.get("pri_address") or 0)),
                    }
                    for d in mesh.get("devices", [])
                    if isinstance(d, dict)
                ]
            mb_out: dict[str, Any] = {
                "auto_discover_ble": bool(cfg.get("mibeacon", {}).get("auto_discover_ble", False)),
            }
            if include_devices if include_mibeacon_devices is None else include_mibeacon_devices:
                mb_out["devices"] = [
                    {
                        "mac": d.get("mac", ""),
                        "did": d.get("did", ""),
                        "name": d.get("name", ""),
                        "model": d.get("model", ""),
                        "room": d.get("room", ""),
                        "has_beaconkey": bool(d.get("beaconkey")) and not is_placeholder_beaconkey(d.get("beaconkey")),
                        "placeholder_beaconkey": is_placeholder_beaconkey(d.get("beaconkey")),
                    }
                    for d in cfg["mibeacon"].get("devices", [])
                    if isinstance(d, dict)
                ]
            return {
                "proxies": [
                    {
                        "host": p.get("host", ""),
                        "port": int(p.get("port", 6053)),
                        "name": p.get("name", ""),
                        "room": p.get("room", ""),
                        "enabled": bool(p.get("enabled", True)),
                        "has_noise_psk": bool(p.get("noise_psk")),
                    }
                    for p in cfg.get("proxies", [])
                    if isinstance(p, dict)
                ],
                "local_ble": dict(cfg.get("local_ble", {})),
                "mesh": mesh_out,
                "mibeacon": mb_out,
                "mqtt": {
                    "enabled": bool(mqtt.get("enabled", False)),
                    "host": mqtt.get("host", ""),
                    "port": int(mqtt.get("port", 1883)),
                    "tls": bool(mqtt.get("tls", False)),
                    "username": mqtt.get("username", ""),
                    "has_password": bool(mqtt.get("password")),
                    "discovery_prefix": mqtt.get("discovery_prefix", "homeassistant"),
                    "topic_prefix": mqtt.get("topic_prefix", "esphome_xiaomi_mesh"),
                },
                "web": {
                    "host": str(cfg.get("web", {}).get("host", "127.0.0.1")),
                    "port": int(cfg.get("web", {}).get("port", 18090)),
                    "has_auth_token": bool(cfg.get("web", {}).get("auth_token")),
                },
                "mesh_gateways": redact_gateway_list(cfg.get("mesh_gateways", [])),
            }
    def suppressed_mibeacon_macs(self) -> frozenset[str]:
        """Return cached normalized frozenset of user-suppressed MiBeacon MACs."""
        cached = self._suppressed_macs_cache
        if cached is not None:
            return cached
        with self._lock:
            supp = self.config["mibeacon"].get("suppressed_macs")
            out = frozenset(
                n for x in supp if (n := normalize_mac(str(x)))
            ) if isinstance(supp, list) else frozenset()
            self._suppressed_macs_cache = out
            return out
    def set_local_ble(self, *, enabled: bool, adapter: str = "") -> dict[str, Any]:
        """Update and persist local host Bluetooth configuration."""
        clean_adapter = "".join(ch for ch in str(adapter or "").strip() if ch.isalnum() or ch in "-_:.")[:32]
        with self._lock:
            self.config["local_ble"] = {
                "enabled": bool(enabled),
                "adapter": clean_adapter,
            }
            res = dict(self.config["local_ble"])
        self.save()
        return res
    def suppress_mibeacon_mac(self, mac: str) -> None:
        """Remember a deleted passive BLE MAC so optional auto-discovery does not re-add it."""
        norm = normalize_mac(mac)
        if not norm:
            return
        with self._lock:
            supp = self.config["mibeacon"].get("suppressed_macs")
            items = [normalize_mac(str(x)) for x in supp if normalize_mac(str(x))] if isinstance(supp, list) else []
            if norm not in items:
                items.append(norm)
            self.config["mibeacon"]["suppressed_macs"] = items[-128:]
            self._suppressed_macs_cache = None
        self.save()
    def set_discovery_options(
        self,
        *,
        auto_assign_room: bool | None = None,
        auto_discover_ble: bool | None = None,
        auto_self_heal: bool | None = None,
    ) -> dict[str, bool]:
        """Update and persist nearest-room assignment, BLE auto-join, and self-heal flags."""
        with self._lock:
            if auto_assign_room is not None:
                self.config["mesh"]["auto_assign_room"] = bool(auto_assign_room)
            if auto_discover_ble is not None:
                self.config["mibeacon"]["auto_discover_ble"] = bool(auto_discover_ble)
            if auto_self_heal is not None:
                self.config["mesh"]["auto_self_heal"] = bool(auto_self_heal)
            res = {
                "auto_assign_room": bool(self.config["mesh"].get("auto_assign_room", True)),
                "auto_discover_ble": bool(self.config["mibeacon"].get("auto_discover_ble", False)),
            }
            if auto_self_heal is not None:
                res["auto_self_heal"] = bool(self.config["mesh"].get("auto_self_heal", True))
        self.save()
        return res
    def upsert_mesh_gateway(
        self,
        ip: str,
        token: str = "",
        *,
        name: str = "",
        did: str = "",
        model: str = "",
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Add or update a LAN Xiaomi BLE Mesh gateway (`IP` + 32-hex `token`)."""
        clean_ip = str(ip or "").strip()
        if not is_valid_gateway_ip(clean_ip):
            raise ValueError("网关 IP 格式无效（需为局域网 IPv4 地址）")
        clean_tok = str(token or "").strip().lower()
        if clean_tok and not is_valid_miio_token(clean_tok):
            raise ValueError("网关 Token 必须为 32 位有效十六进制字符")
        with self._lock:
            existing_list = [dict(x) for x in self.config.get("mesh_gateways", []) if isinstance(x, dict)]
            cur = next((x for x in existing_list if str(x.get("ip") or "").strip() == clean_ip), None)
            if not clean_tok and cur is not None:
                clean_tok = str(cur.get("token") or "").strip().lower()
            if not is_valid_miio_token(clean_tok):
                raise ValueError("首次添加局域网小米网关需要填写 32 位 Token")
            entry = {
                "did": str(did or (cur.get("did") if cur else "") or "").strip()[:64],
                "name": str(name or (cur.get("name") if cur else "") or model or clean_ip).strip()[:64],
                "model": str(model or (cur.get("model") if cur else "") or "").strip()[:64],
                "ip": clean_ip,
                "token": clean_tok,
                "enabled": bool(enabled),
            }
            self.config["mesh_gateways"] = merge_gateway_lists(existing_list, [entry])
        self.save()
        return redact_gateway_list([entry])[0]
    def remove_mesh_gateway(self, ip_or_did: str) -> bool:
        """Remove a saved LAN Xiaomi gateway by IP or DID."""
        key = str(ip_or_did or "").strip()
        if not key:
            return False
        with self._lock:
            cur = [x for x in self.config.get("mesh_gateways", []) if isinstance(x, dict)]
            kept = [x for x in cur if str(x.get("ip") or "").strip() != key and str(x.get("did") or "").strip() != key]
            changed = len(kept) != len(cur)
            if changed:
                self.config["mesh_gateways"] = kept
        if changed:
            self.save()
        return changed
