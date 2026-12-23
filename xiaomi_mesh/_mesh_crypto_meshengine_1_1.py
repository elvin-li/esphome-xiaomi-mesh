from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.mesh_crypto', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _MeshEngineSplitMixin1:
    __slots__ = ()

    def clear(self) -> None:
        self.keys_ready: bool = False
        self.net_key: bytes = b""
        self.app_key: bytes = b""
        self.nid: int = 0
        self.enc_key: bytes = b""
        self.priv_key: bytes = b""
        self.network_id: bytes = b""
        self.identity_key: bytes = b""
        self.beacon_key: bytes = b""
        self.aid: int = 0
        self._priv_enc: Any = None
        self._id_enc: Any = None
        self._priv_in: bytearray = bytearray(16)
        self._priv_out: bytearray = bytearray(32)
        self._id_in: bytearray = bytearray(16)
        self._id_out: bytearray = bytearray(32)
        self._enc_ccm4: Any = None
        self._enc_ccm8: Any = None
        self._app_ccm4: Any = None
        self._app_ccm8: Any = None
        self.iv_index: int = 0
        self.iv_update_in_progress: bool = False
        self.unicast_address: int = 0x0001
        self.seq: int = 1
        self._tid: int = 1
        self.rx_pdus: int = 0
        self.rx_adv_pdus: int = 0
        self.rx_adv_unmatched: int = 0
        self.rx_adv_foreign_nid: int = 0
        self.rx_adv_mic_failed: int = 0
        self.rx_adv_app_failed: int = 0
        self.rx_adv_decrypted: int = 0
        self.detected_iv_index: int | None = None
        self.suggested_iv_index: int | None = None
        self._last_iv_probe_ts: float = 0.0
        self._last_beacon22: bytes = b""
        self.tx_pdus: int = 0
        self.last_error: str = ""
        self.last_adv_dedup_hit: tuple[int, int] | None = None
        self._sar = ProxySarAssembler()
        self._segs: collections.OrderedDict[tuple[int, int], _SegBuffer] = collections.OrderedDict()
        self._tx_segs: collections.OrderedDict[tuple[int, int], _TxSegSession] = collections.OrderedDict()
        self._pending_rebinds: collections.deque[dict[str, Any]] = collections.deque(maxlen=32)
        self._pending_seg_acks: collections.deque[bytes] = collections.deque(maxlen=64)
        self._net_dedup: collections.OrderedDict[tuple[int, int, int, bytes], None] = collections.OrderedDict()
        self._node_id_probe_ts: collections.OrderedDict[str, float] = collections.OrderedDict()
        self._node_id_miss_cache: collections.OrderedDict[bytes, None] = collections.OrderedDict()
        self._raw_adv_dedup: collections.OrderedDict[bytes, tuple[int, int]] = collections.OrderedDict()
        self._sig_lightness_u16_seen: set[tuple[str, int, int]] = set()
        self._sig_lightness_pct_seen: set[tuple[str, int, int]] = set()
        self._sig_lightness_u16_tx_ts: dict[tuple[str, int, int], tuple[float, int, bool]] = {}
        self._registered_seen_ts: collections.OrderedDict[str, float] = collections.OrderedDict()
        self._unprov_seen_ts: collections.OrderedDict[str, float] = collections.OrderedDict()
        self._replay: collections.OrderedDict[int, tuple[int, int]] = collections.OrderedDict()  # src -> (iv_index, max_seq_auth)
        self._registered_spans: dict[str, tuple[int, int, str]] = {}  # did -> (pri_address, ele_num, mac)
        self.topology_version: int = 0
        self.recent_unknown_sources: collections.OrderedDict[int, dict[str, Any]] = collections.OrderedDict()
        self.devices_by_did: dict[str, MeshDevice] = {}
        self.devices_by_mac: dict[str, MeshDevice] = {}
        self.addr_to_dev: dict[int, tuple[MeshDevice, int]] = {}
        self.dev_keys_by_addr: dict[int, bytes] = {}
        self.rules_by_pdid: dict[int, dict[tuple[int, int], MeshSpecRule]] = {}
        self.rules_by_notify: dict[tuple[int, int, str], MeshSpecRule] = {}
        self._derived_rule_cache: dict[tuple, MeshSpecRule] = {}
    @property
    def controller_addr(self) -> int:
        """Controller unicast address (`0x0001..0x7FFF`)."""
        return self.unicast_address
    @property
    def tx_iv_index(self) -> int:
        """Effective IV Index for outbound TX (SIG Mesh 3.10.5.1: IV-1 while IV Update in Progress)."""
        if self.iv_update_in_progress and self.iv_index > 0:
            return self.iv_index - 1
        return self.iv_index
    def configure(
        self,
        *,
        net_key_hex: str,
        app_key_hex: str,
        iv_index: int = 0,
        unicast_address: int = 0x0001,
        seq: int = 1,
    ) -> bool:
        """Load 16-byte `NetKey` & `AppKey` and derive all SIG Mesh subkeys."""
        if not has_crypto():
            self.last_error = "cryptography package unavailable"
            return False
        try:
            nk = bytes.fromhex(net_key_hex.strip())
            ak = bytes.fromhex(app_key_hex.strip())
        except ValueError:
            self.last_error = "malformed hex key"
            return False
        if len(nk) != 16 or len(ak) != 16:
            self.last_error = "NetKey and AppKey must each be 16 bytes (32 hex chars)"
            return False
        if not (1 <= unicast_address <= 0x7FFF):
            self.last_error = "unicast_address must be in 0x0001..0x7FFF"
            return False

        new_uni = int(unicast_address) & 0x7FFF
        new_iv = int(iv_index) & 0xFFFFFFFF
        new_seq = max(1, int(seq) & 0xFFFFFF)
        identity_changed = (not self.keys_ready) or (nk != self.net_key) or (new_uni != self.unicast_address)
        keys_changed = (not self.keys_ready) or (nk != self.net_key) or (ak != self.app_key)

        nid, enc_k, priv_k = k2(nk, b"\x00")
        self.net_key = nk
        self.app_key = ak
        self.nid = nid
        self.enc_key = enc_k
        self.priv_key = priv_k
        self.network_id = k3(nk)
        self.identity_key = derive_identity_key(nk)
        self.beacon_key = derive_beacon_key(nk)
        self.aid = k4(ak)
        if keys_changed:
            self.rx_adv_foreign_nid = 0
            self.rx_adv_mic_failed = 0
            self.rx_adv_app_failed = 0
            self.rx_adv_decrypted = 0
            self.detected_iv_index = None
            self.suggested_iv_index = None
            self._last_iv_probe_ts = 0.0
            self.recent_unknown_sources.clear()
        elif new_iv != self.iv_index:
            self.detected_iv_index = None
            self.suggested_iv_index = None
            self._last_iv_probe_ts = 0.0
        self._last_beacon22 = b""
        self.iv_index = new_iv
        self.iv_update_in_progress = False
        self.unicast_address = new_uni
        if identity_changed or new_seq > self.seq:
            self.seq = new_seq
        self._replay.clear()
        self._net_dedup.clear()
        self._node_id_miss_cache.clear()
        self._raw_adv_dedup.clear()
        self.last_adv_dedup_hit = None
        self._segs.clear()
        self._tx_segs.clear()
        self._pending_rebinds.clear()
        self._pending_seg_acks.clear()
        self._sar.reset()
        self._derived_rule_cache.clear()
        self.keys_ready = True
        self.last_error = ""
        return True
    def next_seq(self, count: int = 1) -> int:
        """Reserve `count` contiguous 24-bit SEQ numbers without reusing spent SEQ on the same IV."""
        n = max(1, int(count))
        val = self.seq & 0xFFFFFF
        if val == 0:
            val = 1
        if val + n > 0xFFFFFF:
            raise RuntimeError("SIG Mesh SEQ exhausted on current IV Index; trigger IV Update")
        self.seq = val + n
        return val
    def next_tid(self) -> int:
        val = self._tid & 0xFF
        self._tid = (val + 1) & 0xFF
        if self._tid == 0:
            self._tid = 1
        return val
    def set_device_key(self, pri_address: int, dev_key: bytes | str) -> None:
        """Register a node's 16-byte `DeviceKey` for Foundation Configuration messages."""
        if not (1 <= pri_address <= 0x7FFF):
            return
        raw = bytes.fromhex(dev_key.strip()) if isinstance(dev_key, str) else bytes(dev_key)
        if len(raw) == 16:
            self.dev_keys_by_addr[pri_address] = raw
            self.purge_replay_cache_for_addrs((pri_address,))
    def purge_replay_cache_for_addrs(self, addrs: Iterable[int]) -> None:
        """Clear replay/dedup/SAR state for *addrs* so reset or re-provisioned `seq=1` frames pass."""
        addr_set = {int(a) for a in addrs if 1 <= int(a) <= 0x7FFF}
        if not addr_set:
            return
        for addr in addr_set:
            self._replay.pop(addr, None)
        for key in [k for k in self._net_dedup if k[2] in addr_set]:
            self._net_dedup.pop(key, None)
        for skey in [k for k in self._segs if k[0] in addr_set]:
            self._segs.pop(skey, None)
        self._raw_adv_dedup.clear()
    def mark_device_factory_reset(
        self,
        mac_or_did: str,
        now: float | None = None,
    ) -> tuple[MeshDevice | None, bool]:
        """Flag a saved non-group device as reset-pending and clear its replay window."""
        key = str(mac_or_did or "").strip()
        if not key:
            return None, False
        norm = normalize_mac(key)
        dev = self.devices_by_mac.get(norm) if norm else None
        if dev is None:
            dev = self.devices_by_did.get(key)
        if dev is None or not dev.saved or dev.is_group:
            return None, False
        newly_marked = not dev.factory_reset_pending
        dev.factory_reset_pending = True
        dev.factory_reset_at = time.monotonic() if now is None else float(now)
        if newly_marked:
            self.topology_version += 1
        if 1 <= dev.pri_address <= 0x7FFF:
            self.purge_replay_cache_for_addrs(range(dev.pri_address, dev.pri_address + max(1, dev.ele_num)))
        return dev, newly_marked
    def clear_device_factory_reset(self, dev: MeshDevice) -> bool:
        """Clear *dev*'s factory-reset flag and purge its replay window."""
        was_pending = bool(dev.factory_reset_pending)
        dev.factory_reset_pending = False
        if was_pending:
            self.topology_version += 1
        if 1 <= dev.pri_address <= 0x7FFF:
            self.purge_replay_cache_for_addrs(range(dev.pri_address, dev.pri_address + max(1, dev.ele_num)))
        return was_pending
    def rebind_device_unicast_in_place(
        self,
        dev: MeshDevice,
        new_pri: int,
    ) -> tuple[bool, tuple[str, ...]]:
        """Re-assign a reset saved device to *new_pri* in-place while preserving `did`, name & room."""
        n_ele = max(1, min(16, int(dev.ele_num or 1)))
        if (
            not (1 <= new_pri <= 0x7FFF)
            or new_pri + n_ele - 1 > 0x7FFF
            or self.is_provisioner_address(new_pri)
            or (new_pri <= self.unicast_address <= new_pri + n_ele - 1)
        ):
            return False, ()
        for addr in range(new_pri, new_pri + n_ele):
            occ = self.addr_to_dev.get(addr)
            if occ is not None and occ[0] is not dev and occ[0].saved:
                return False, ()
        removed_orphans: list[str] = []
        for addr in range(new_pri, new_pri + n_ele):
            occ = self.addr_to_dev.get(addr)
            if occ is not None and occ[0] is not dev and not occ[0].saved:
                orphan_did = occ[0].did
                if self.remove_device(orphan_did):
                    removed_orphans.append(orphan_did)
        old_pri = int(dev.pri_address or 0)
        old_span = self._registered_spans.get(dev.did)
        self._unlink_device_indexes(dev, old_span)
        purge_addrs: list[int] = list(range(new_pri, new_pri + n_ele))
        if 1 <= old_pri <= 0x7FFF:
            purge_addrs.extend(range(old_pri, old_pri + n_ele))
        self.purge_replay_cache_for_addrs(purge_addrs)
        dev.pri_address = new_pri
        dev.seen_addrs = {new_pri}
        dev.factory_reset_pending = False
        self.register_device(dev)
        self._pending_rebinds.append(
            {
                "did": dev.did,
                "mac": dev.mac,
                "old_pri": old_pri,
                "new_pri": new_pri,
                "removed_orphans": tuple(removed_orphans),
            }
        )
        return True, tuple(removed_orphans)
    def pop_pending_rebinds(self) -> list[dict[str, Any]]:
        """Drain and return metadata for devices recently rebound after reset."""
        if not self._pending_rebinds:
            return []
        items = list(self._pending_rebinds)
        self._pending_rebinds.clear()
        return items
    def suggest_next_unicast_address(self, start: int = 0x0010, ele_num: int = 1) -> int:
        """Find the lowest unused contiguous unicast block of `ele_num` addresses."""
        need = max(1, min(16, int(ele_num)))
        addr_map = self.addr_to_dev
        cand = max(2, min(RESERVED_UNICAST_START - 1, int(start)))
        while cand + need - 1 < RESERVED_UNICAST_START:
            if all(
                (cand + off) not in addr_map and not self.is_provisioner_address(cand + off)
                for off in range(need)
            ):
                return cand
            cand += 1
        return 0x0010
    def is_provisioner_address(self, addr: int) -> bool:
        """Return True for gateway provisioner `0x0001`, own controller unicast, or `0x7F00..0x7FFF`."""
        return addr == 0x0001 or addr == self.unicast_address or 0x7F00 <= addr <= 0x7FFF
    def _unlink_device_indexes(self, dev: MeshDevice, span: tuple[int, int, str] | None) -> None:
        old_pri, old_ele, old_mac = span if span is not None else (dev.pri_address, dev.ele_num, dev.mac.upper())
        if 1 <= old_pri <= 0x7FFF:
            for off in range(max(1, min(16, old_ele))):
                addr = old_pri + off
                occ = self.addr_to_dev.get(addr)
                if occ is not None and occ[0] is dev:
                    self.addr_to_dev.pop(addr, None)
            if not any(d is not dev and d.pri_address == old_pri for d in self.devices_by_did.values()):
                self.dev_keys_by_addr.pop(old_pri, None)
        if old_mac and self.devices_by_mac.get(old_mac) is dev:
            self.devices_by_mac.pop(old_mac, None)
        cur_mac = normalize_mac(dev.mac) or dev.mac.strip().upper()
        if cur_mac and cur_mac != old_mac and self.devices_by_mac.get(cur_mac) is dev:
            self.devices_by_mac.pop(cur_mac, None)
    def register_device(self, dev: MeshDevice) -> MeshDevice:
        """Register or update a Mesh device in all lookup tables (safe across in-place address shifts)."""
        eff_ele = max(1, min(16, dev.ele_num))
        if dev.saved and dev.pri_address != 0 and not is_group_address(dev.pri_address):
            span_err = validate_device_unicast_span(
                dev.pri_address,
                eff_ele,
                controller_addr=self.unicast_address,
            )
            if span_err:
                raise ValueError(f"Saved device {dev.did!r}: {span_err}")
            for off in range(eff_ele):
                addr = dev.pri_address + off
                existing = self.addr_to_dev.get(addr)
                if existing is not None and existing[0].did != dev.did and existing[0].saved:
                    raise ValueError(
                        f"Unicast address 0x{addr:04X} conflicts between saved devices "
                        f"{existing[0].did!r} and {dev.did!r}"
                    )
        prev = self.devices_by_did.get(dev.did)
        prev_span = self._registered_spans.pop(dev.did, None)
        preserved_dev_key = b""
        if prev is not None:
            if not dev.dev_key and prev_span is not None and prev_span[0] == dev.pri_address:
                preserved_dev_key = self.dev_keys_by_addr.get(prev_span[0], b"")
            self._unlink_device_indexes(prev, prev_span)
        norm_mac = normalize_mac(dev.mac)
        dev.mac = norm_mac if norm_mac else dev.mac.strip().upper()
        self.devices_by_did[dev.did] = dev
        if norm_mac:
            if dev.saved:
                for other in list(self.devices_by_did.values()):
                    if not other.saved and other.did != dev.did and other.mac and normalize_mac(other.mac) == norm_mac:
                        if self.is_provisioner_address(other.pri_address):
                            self.remove_device(other.did)
                        else:
                            other.mac = ""
                            self._registered_spans[other.did] = (
                                other.pri_address,
                                max(1, min(16, other.ele_num)),
                                "",
                            )
            existing_mac = self.devices_by_mac.get(norm_mac)
            if existing_mac is None or existing_mac.did == dev.did or dev.saved or not existing_mac.saved:
                self.devices_by_mac[norm_mac] = dev
        if 1 <= dev.pri_address <= 0x7FFF:
            for off in range(eff_ele):
                addr = dev.pri_address + off
                if addr <= 0x7FFF:
                    self.addr_to_dev[addr] = (dev, off)
            if dev.dev_key:
                with contextlib.suppress(ValueError):
                    self.set_device_key(dev.pri_address, dev.dev_key)
            elif preserved_dev_key:
                self.dev_keys_by_addr[dev.pri_address] = preserved_dev_key
        self._registered_spans[dev.did] = (dev.pri_address, eff_ele, dev.mac)
        self._node_id_miss_cache.clear()
        self.topology_version += 1
        if dev.saved and 1 <= dev.pri_address <= 0x7FFF:
            for off in range(eff_ele):
                self.recent_unknown_sources.pop(dev.pri_address + off, None)
        normalize_single_light_sig_rules(dev)
        return dev
    def remove_device(self, did: str) -> bool:
        old = self.devices_by_did.pop(did, None)
        span = self._registered_spans.pop(did, None)
        if old is None:
            return False
        self._unlink_device_indexes(old, span)
        self.topology_version += 1
        return True
    def add_rule(self, pdid: int, rule: MeshSpecRule) -> None:
        bucket = self.rules_by_pdid.setdefault(pdid, {})
        bucket[(rule.siid, rule.piid)] = rule
        if rule.notify != "C5":
            self.rules_by_notify[(pdid, rule.index, rule.notify)] = rule
    def get_rule(self, dev: MeshDevice, siid: int, piid: int) -> MeshSpecRule | None:
        return _resolve_device_rule(
            dev,
            siid,
            piid,
            rules_by_pdid=self.rules_by_pdid,
            derived_cache=self._derived_rule_cache,
        )
    def _uses_pct_sig_lightness(
        self,
        dev: MeshDevice,
        siid: int = 2,
        piid: int = 2,
        _seen: set[str] | None = None,
    ) -> bool:
        """Return True if `dev` encodes/reports SIG 0x824C/0x824E lightness on a 0..100 scale."""
        if dev.is_group:
            if not dev.member_dids:
                return False
            seen = set() if _seen is None else _seen
            if dev.did in seen:
                return False
            seen.add(dev.did)
            members = [m for mdid in dev.member_dids if (m := self.devices_by_did.get(mdid)) is not None]
            return len(members) == len(dev.member_dids) and all(
                self._uses_pct_sig_lightness(m, siid, piid, seen) for m in members
            )
        if _is_pct_sig_lightness_model(dev.model) or dev.sig_lightness_scale == "pct":
            return True
        return (dev.did, siid, piid) in self._sig_lightness_pct_seen
    def _group_uses_pct_sig_lightness(self, group_addr: int) -> bool:
        groups = [
            dev
            for dev in self.devices_by_did.values()
            if dev.pri_address == group_addr and dev.is_group and dev.member_dids
        ]
        return bool(groups) and all(self._uses_pct_sig_lightness(g, 2, 2) for g in groups)
    def effective_brightness_range(
        self,
        dev: MeshDevice,
        siid: int = 2,
        piid: int | None = 2,
        spec_range: tuple[int, int] = (1, 100),
    ) -> tuple[int, int]:
        """Return `(min, max)` brightness scale matching the engine rule for `(dev, siid, piid)`."""
        if piid is None:
            return spec_range
        return effective_brightness_range_for_device(
            dev,
            siid,
            piid,
            spec_range,
            rule=self.get_rule(dev, siid, piid),
        )
    def bind_node_identity_mac(self, matched_addr: int | None, mac: str) -> bool:
        """Bind `mac` to the registered device owning `matched_addr` when its MAC is empty."""
        if matched_addr is None or not mac:
            return False
        norm = normalize_mac(mac)
        if not norm or norm in self.devices_by_mac:
            return False
        entry = self.addr_to_dev.get(matched_addr)
        if entry is not None and not entry[0].mac:
            dev = entry[0]
            dev.mac = norm
            self.devices_by_mac[norm] = dev
            self._registered_spans[dev.did] = (
                dev.pri_address,
                max(1, min(16, dev.ele_num)),
                norm,
            )
            self.topology_version += 1
            return True
        return False
    def note_registered_seen(self, mac: str, *, now: float | None = None) -> None:
        norm = normalize_mac(mac)
        if not norm:
            return
        ts = time.monotonic() if now is None else float(now)
        self._unprov_seen_ts.pop(norm, None)
        self._registered_seen_ts[norm] = ts
        self._registered_seen_ts.move_to_end(norm)
        while len(self._registered_seen_ts) > 512:
            self._registered_seen_ts.popitem(last=False)
    def note_unprovisioned_seen(self, mac: str, *, now: float | None = None) -> None:
        norm = normalize_mac(mac)
        if not norm:
            return
        ts = time.monotonic() if now is None else float(now)
        self._unprov_seen_ts[norm] = ts
        self._unprov_seen_ts.move_to_end(norm)
        while len(self._unprov_seen_ts) > 512:
            self._unprov_seen_ts.popitem(last=False)
    def has_fresh_registered(self, mac: str, *, max_age_s: float = 120.0, now: float | None = None) -> bool:
        """Return True if *mac* emitted a registered `0xFE95`/`0x1828` beacon more recently than unprov."""
        norm = normalize_mac(mac)
        if not norm:
            return False
        reg_ts = self._registered_seen_ts.get(norm)
        if reg_ts is None:
            return False
        cur = time.monotonic() if now is None else float(now)
        if (cur - reg_ts) > max_age_s:
            return False
        unprov_ts = self._unprov_seen_ts.get(norm)
        return unprov_ts is None or reg_ts >= unprov_ts
    def match_proxy_adv(
        self,
        service_data: bytes,
        *,
        adv_mac: str = "",
    ) -> tuple[bool, int | None]:
        """Return `(True, addr)` if `0x1828` Service Data belongs to our Mesh network."""
        if not self.keys_ready or not service_data:
            return False, None
        id_type = service_data[0]
        if id_type == 0x00:
            return (len(service_data) >= 9 and service_data[1:9] == self.network_id), None
        if id_type == 0x01 and len(service_data) >= 17:
            norm_adv = normalize_mac(adv_mac) if adv_mac else ""
            mac_dev = self.devices_by_mac.get(norm_adv) if norm_adv else None
            probe_needed = bool(
                mac_dev is not None
                and mac_dev.saved
                and not mac_dev.is_group
                and (mac_dev.factory_reset_pending or mac_dev.pri_address == 0)
            )
            nid_key = bytes(service_data[1:17])
            if not probe_needed and nid_key in self._node_id_miss_cache:
                self._node_id_miss_cache.move_to_end(nid_key)
                return False, None

            # Check advertiser's own primary unicast address first (O(1) single AES block).
            pri_addrs: list[int] = []
            seen_addrs: set[int] = set()
            if mac_dev is not None and 1 <= mac_dev.pri_address <= 0x7FFF:
                pri_addrs.append(mac_dev.pri_address)
                seen_addrs.add(mac_dev.pri_address)
            for d in self.devices_by_did.values():
                pa = d.pri_address
                if 1 <= pa <= 0x7FFF and pa not in seen_addrs:
                    seen_addrs.add(pa)
                    pri_addrs.append(pa)
            if pri_addrs:
                matched, found_addr = match_proxy_service_data(
                    service_data,
                    self.network_id,
                    identity_key=self.identity_key,
                    known_addresses=pri_addrs,
                    id_enc=self._id_enc,
                    scratch_in=self._id_in,
                    scratch_out=self._id_out,
                )
                if matched:
                    return True, found_addr
            if probe_needed and mac_dev is not None:
                now = time.monotonic()
                last_probe = self._node_id_probe_ts.get(norm_adv)
                if last_probe is not None and (now - last_probe) < 3.0:
                    return False, None
                self._node_id_probe_ts[norm_adv] = now
                self._node_id_probe_ts.move_to_end(norm_adv)
                while len(self._node_id_probe_ts) > 128:
                    self._node_id_probe_ts.popitem(last=False)
                # Probe bounded typical range [2..0x0202) plus known-address neighborhood (<=1024 ops).
                known_max = max(seen_addrs, default=0x0020)
                probe_addrs: list[int] = list(range(2, 0x0202))
                if known_max >= 0x0180:
                    lo = max(0x0202, known_max - 128)
                    hi = min(0x7F00, known_max + 256)
                    if lo < hi:
                        probe_addrs.extend(range(lo, hi))
                matched, found_addr = match_proxy_service_data(
                    service_data,
                    self.network_id,
                    identity_key=self.identity_key,
                    known_addresses=probe_addrs,
                    id_enc=self._id_enc,
                    scratch_in=self._id_in,
                    scratch_out=self._id_out,
                )
                if matched and found_addr is not None:
                    self.rebind_device_unicast_in_place(mac_dev, found_addr)
                    return True, found_addr
            else:
                self._node_id_miss_cache[nid_key] = None
                self._node_id_miss_cache.move_to_end(nid_key)
                while len(self._node_id_miss_cache) > 256:
                    self._node_id_miss_cache.popitem(last=False)
        return False, None
    def _build_proxy_set_filter_net_pdu(self, filter_type: int = PROXY_FILTER_BLACKLIST) -> bytes:
        """Build an encrypted Proxy Configuration Set Filter Type PDU using Proxy Nonce (`0x03`)."""
        if not self.keys_ready:
            return b""
        cfg_pdu = bytes((PROXY_CFG_SET_FILTER_TYPE, filter_type & 0xFF))
        net_pdu = encrypt_network_pdu(
            nid=self.nid,
            enc_key=self.enc_key,
            priv_key=self.priv_key,
            iv_index=self.tx_iv_index,
            ctl=True,
            ttl=0,
            seq=self.next_seq(),
            src=self.unicast_address,
            dst=0x0000,
            transport_pdu=cfg_pdu,
            is_proxy_config=True,
            enc_ccm=self._enc_ccm8,
            priv_enc=self._priv_enc,
            scratch_in=self._priv_in,
            scratch_out=self._priv_out,
        )
        self.tx_pdus += 1
        return net_pdu
    def build_proxy_set_filter_type_pdu(self, filter_type: int = PROXY_FILTER_BLACKLIST) -> bytes:
        """Build a complete GATT Proxy SAR Type `0x02` Proxy Configuration Set Filter Type PDU."""
        net_pdu = self._build_proxy_set_filter_net_pdu(filter_type)
        if not net_pdu:
            return b""
        return bytes(((0b00 << 6) | PROXY_MSG_CONFIG,)) + net_pdu
    def build_proxy_set_filter_blacklist(self, mtu: int = 23) -> list[bytes]:
        """Build GATT Proxy Config PDU setting filter to Blacklist (receive all traffic)."""
        net_pdu = self._build_proxy_set_filter_net_pdu(PROXY_FILTER_BLACKLIST)
        if not net_pdu:
            return []
        return sar_encode(PROXY_MSG_CONFIG, net_pdu, mtu=mtu)
