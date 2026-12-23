from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.coordinator', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _XiaomiMeshCoordinatorSplitMixin1:
    __slots__ = ()

    @property
    def mibeacon_keys(self) -> dict[str, dict]:
        return self._mibeacon_keys
    def get_device_split_names(self, did: str) -> dict[str, str]:
        """Return per-channel custom gang names synced from Mi Home for `did`."""
        return self._device_split_names.get(did, {})
    def _merged_entry_config(self) -> dict[str, Any]:
        # Omit CONF_SEQ from entry.options so runtime SEQ is governed by HA Store
        opts = {k: v for k, v in self.entry.options.items() if k != CONF_SEQ}
        return {**self.entry.data, **opts}
    def _compute_scope_fingerprint(self, nk: str, uni: int) -> str:
        return hashlib.sha256(f"{nk.lower()}:{uni}".encode("ascii")).hexdigest()[:16]
    def _load_config(self) -> None:
        data = self._merged_entry_config()
        self.auto_discover = bool(data.get(CONF_AUTO_DISCOVER, True))
        self.auto_assign_room = bool(data.get(CONF_AUTO_ASSIGN_ROOM, True))
        self.auto_discover_ble = bool(data.get(CONF_AUTO_DISCOVER_BLE, False))
        self.auto_self_heal = bool(data.get(CONF_AUTO_SELF_HEAL, True))
        self._mesh_gateways = normalize_gateway_list(data.get(CONF_MESH_GATEWAYS, []))
        self.command_verify = bool(data.get(CONF_COMMAND_VERIFY, True))
        try:
            self.command_retries = max(0, min(3, int(data.get(CONF_COMMAND_RETRIES, 2))))
        except (ValueError, TypeError):
            self.command_retries = 2
        self._proxy_configs = _parse_proxy_configs(data.get(CONF_PROXIES))
        for p_cfg in self._proxy_configs:
            if not p_cfg.noise_psk:
                inherited_psk = resolve_ha_esphome_noise_psk(self.hass, p_cfg.host, p_cfg.name)
                if inherited_psk:
                    p_cfg.noise_psk = inherited_psk
        if self._proxy_configs:
            self.pool.set_proxies(self._proxy_configs)

        nk = str(data.get(CONF_NET_KEY) or "").strip()
        ak = str(data.get(CONF_APP_KEY) or "").strip()
        iv = max(0, int(data.get(CONF_IV_INDEX, 0)))
        uni = max(1, min(0x7FFF, int(data.get(CONF_UNICAST_ADDRESS, 1))))
        seq = max(1, int(data.get(CONF_SEQ, 1)))
        self._scope_fingerprint = self._compute_scope_fingerprint(nk, uni) if nk else ""
        if nk and ak:
            self.mesh.configure(
                net_key_hex=nk,
                app_key_hex=ak,
                iv_index=iv,
                unicast_address=uni,
                seq=seq,
            )
            self._persisted_seq = self.mesh.seq
            self._persisted_iv = self.mesh.iv_index
        raw_devices, sanitized_notes = sanitize_legacy_provisioner_devices(data.get(CONF_DEVICES, []))
        if sanitized_notes:
            _LOGGER.warning(
                "Sanitized legacy Mesh provisioner/gateway device records (%d): %s",
                len(sanitized_notes),
                "; ".join(sanitized_notes),
            )
        conflicts = find_device_routing_conflicts(raw_devices, controller_addr=uni)
        if conflicts:
            summary = "; ".join(conflicts)
            if ir is not None:
                with contextlib.suppress(Exception):
                    ir.async_create_issue(
                        self.hass,
                        DOMAIN,
                        f"routing_conflict_{self.entry.entry_id}",
                        is_fixable=False,
                        severity=ir.IssueSeverity.ERROR,
                        translation_key="routing_conflict",
                        translation_placeholders={"details": summary},
                    )
            raise ConfigEntryError(f"Mesh device routing conflict: {summary}")
        if ir is not None:
            with contextlib.suppress(Exception):
                ir.async_delete_issue(self.hass, DOMAIN, f"routing_conflict_{self.entry.entry_id}")
        for item in raw_devices:
            pri = int(item.get("pri_address") or 0)
            mac_s = str(item.get("mac") or "").strip().upper()
            if pri <= 0 and not mac_s:
                continue
            did = str(
                item.get("did")
                or (f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac_s.replace(':', '').lower()}")
            )
            self.suppressed_dids.discard(did)
            model_s = str(item.get("model") or "").strip()
            urn_s = str(item.get("urn") or item.get("spec_type") or "").strip()
            self._entry_pri_map[did] = pri
            dev_obj = MeshDevice(
                did=did,
                name=str(
                    item.get("name")
                    or (f"Mesh {mac_s[-5:]}" if mac_s else f"Xiaomi Mesh 0x{pri:04X}")
                ),
                mac=mac_s,
                pdid=int(item.get("pdid") or 0),
                model=model_s,
                urn=urn_s,
                pri_address=pri,
                ele_num=max(1, min(16, int(item.get("ele_num") or 1))),
                mesh_type=int(item.get("mesh_type") or 0),
                category=str(item.get("category") or "switch"),
                proto=str(item.get("proto") or "auto"),
                dev_key=str(item.get("dev_key") or "").strip().lower(),
                room=str(item.get("room") or "").strip()[:64],
                restore_prefs=(
                    dict(item.get("restore_prefs"))
                    if isinstance(item.get("restore_prefs"), dict)
                    else {}
                ),
                member_dids=tuple(
                    str(x).strip()
                    for x in (item.get("members") or item.get("member_dids") or ())
                    if str(x or "").strip()
                ),
                saved=True,
            )
            self.mesh.register_device(dev_obj)
            s_names = _norm_split_names(item.get("split_names"))
            if s_names:
                self._device_split_names[did] = s_names
        self._mibeacon_placeholder_macs.clear()
        for mb in data.get(CONF_MIBEACON_DEVICES, []):
            if isinstance(mb, dict) and mb.get("mac"):
                mac = str(mb["mac"]).strip().upper()
                self.suppressed_mibeacon_macs.discard(mac)
                self._mibeacon_keys[mac] = dict(mb)
                raw_bk = str(mb.get("beaconkey") or "").strip()
                if is_placeholder_beaconkey(raw_bk):
                    self._mibeacon_placeholder_macs.add(mac)
                    _LOGGER.warning(
                        "MiBeacon device %s (%s, %s) has placeholder beaconkey (%s); "
                        "ignoring placeholder key — enter the real 32-hex key in Options to decrypt encrypted frames",
                        str(mb.get("name") or mac),
                        str(mb.get("model") or "unknown"),
                        f"...{mac[-5:]}",
                        f"{raw_bk[:4]}...{raw_bk[-4:]}",
                    )
                elif raw_bk:
                    with contextlib.suppress(ValueError):
                        self._mibeacon_key_bytes[mac] = bytes.fromhex(raw_bk)
        self._sync_rust_runtime()
    def _sync_rust_runtime(self) -> None:
        """Incrementally mirror keys, devices, bindkeys, and GATT proxy state into Rust `MeshRuntime`."""
        rt = getattr(self, "runtime", None)
        if rt is None:
            return
        synced_mesh_devs = getattr(self, "_rust_synced_mesh_devs", None)
        if synced_mesh_devs is None:
            synced_mesh_devs = {}
            self._rust_synced_mesh_devs = synced_mesh_devs
        synced_mb_keys = getattr(self, "_rust_synced_mb_keys", None)
        if synced_mb_keys is None:
            synced_mb_keys = {}
            self._rust_synced_mb_keys = synced_mb_keys
        synced_proxies = getattr(self, "_rust_gatt_proxies", None)
        if synced_proxies is None:
            synced_proxies = set()
            self._rust_gatt_proxies = synced_proxies

        with contextlib.suppress(Exception):
            if self.mesh.keys_ready:
                nk_bytes = bytes(self.mesh.net_key)
                ak_bytes = bytes(self.mesh.app_key)
                iv_idx = int(self.mesh.iv_index)
                uni_addr = int(self.mesh.unicast_address)
                mesh_seq = int(self.mesh.seq)
                seq_ceiling = max(
                    mesh_seq,
                    int(getattr(self.mesh, "seq_ceiling", mesh_seq)),
                )
                net_cfg = (nk_bytes, ak_bytes, iv_idx, uni_addr)
                prev_net_cfg = getattr(self, "_rust_synced_net_cfg", None)
                prev_ceiling = int(getattr(self, "_rust_synced_seq_ceiling", 0) or 0)
                if net_cfg != prev_net_cfg or seq_ceiling > prev_ceiling:
                    rt.configure(
                        nk_bytes,
                        ak_bytes,
                        iv_index=iv_idx,
                        unicast_address=uni_addr,
                        seq=mesh_seq,
                        committed_watermark=seq_ceiling,
                    )
                    if prev_net_cfg is not None and (
                        prev_net_cfg[0] != nk_bytes
                        or prev_net_cfg[2] != iv_idx
                        or prev_net_cfg[3] != uni_addr
                    ):
                        synced_mesh_devs.clear()
                    self._rust_synced_net_cfg = net_cfg
                    self._rust_synced_seq_ceiling = seq_ceiling

            cur_mesh_devs: dict[str, tuple[Any, ...]] = {}
            for dev in self.mesh.devices_by_did.values():
                if not (1 <= dev.pri_address <= 0xFFFF):
                    continue
                dk: bytes | None = None
                if len(dev.dev_key) == 32:
                    with contextlib.suppress(ValueError):
                        dk = bytes.fromhex(dev.dev_key)
                rules = tuple(sorted((r.siid, r.piid, r.fmt, r.notify) for r in dev.learned_rules.values()))
                cur_mesh_devs[dev.did] = (
                    int(dev.pri_address),
                    dev.mac or "",
                    dev.model or "",
                    dev.category or "switch",
                    dk,
                    rules,
                )
            for removed_did in list(synced_mesh_devs.keys() - cur_mesh_devs.keys()):
                rt.unregister_mesh_device(removed_did)
                synced_mesh_devs.pop(removed_did, None)
            for did, spec in cur_mesh_devs.items():
                if synced_mesh_devs.get(did) == spec:
                    continue
                pri_addr, mac_s, model_s, cat_s, dk, rules = spec
                rt.register_mesh_device(
                    did,
                    pri_addr,
                    mac=mac_s,
                    model=model_s,
                    category=cat_s,
                    dev_key=dk,
                    rules=list(rules),
                )
                synced_mesh_devs[did] = spec

            cur_mb_keys: dict[str, tuple[bytes, str]] = {}
            for mac, bk_bytes in self._mibeacon_key_bytes.items():
                meta = self._mibeacon_keys.get(mac) or {}
                model_s = str(meta.get("model") or "") if isinstance(meta, Mapping) else ""
                cur_mb_keys[mac] = (bytes(bk_bytes), model_s)
            for removed_mac in list(synced_mb_keys.keys() - cur_mb_keys.keys()):
                rt.unregister_mibeacon_key(removed_mac)
                synced_mb_keys.pop(removed_mac, None)
            for mac, mb_spec in cur_mb_keys.items():
                if synced_mb_keys.get(mac) == mb_spec:
                    continue
                bk_bytes, model_s = mb_spec
                with contextlib.suppress(Exception):
                    rt.register_mibeacon_key(mac, bk_bytes, model=model_s)
                    synced_mb_keys[mac] = mb_spec

            cur_proxies = {str(p) for p in self.pool.connected_proxy_keys}
            if self.active_proxy_source == "ha_bluetooth" and self.active_proxy_mac:
                cur_proxies.add(self.active_proxy_mac)
            for pkey in synced_proxies - cur_proxies:
                rt.set_proxy_gatt_state(pkey, False, False)
            for pkey in cur_proxies - synced_proxies:
                rt.set_proxy_gatt_state(pkey, True, False)
            self._rust_gatt_proxies = cur_proxies
    def _mark_rust_proxy_disconnected(self, proxy_key: str) -> None:
        if not proxy_key:
            return
        self._rust_gatt_proxies.discard(proxy_key)
        rt = getattr(self, "runtime", None)
        if rt is not None:
            with contextlib.suppress(Exception):
                rt.set_proxy_gatt_state(proxy_key, False, False)
    def is_device_exposed(self, dev: MeshDevice) -> bool:
        """Whether `dev` should currently create Home Assistant entities."""
        if dev.did in self.suppressed_dids:
            return False
        return bool(dev.saved or self.auto_discover)
    @property
    def all_nearby_unprov_sig(self) -> dict[str, dict]:
        merged = dict(self.nearby_unprov_sig)
        for mac, rec in self.pool.get_nearby_unprov_sig().items():
            if mac not in merged:
                merged[mac] = rec
        return merged
    @property
    def all_nearby_unprov_xiaomi(self) -> dict[str, dict]:
        merged = dict(self.nearby_unprov_xiaomi)
        for mac, rec in self.pool.get_nearby_unprov_xiaomi().items():
            if mac not in merged:
                merged[mac] = rec
        return merged
    @property
    def all_nearby_mibeacon(self) -> dict[str, dict]:
        merged = dict(self.nearby_mibeacon)
        for mac, rec in self.pool.get_nearby_mibeacon().items():
            if mac not in merged:
                merged[mac] = rec
        return merged
    @property
    def all_mismatched_network_ids(self) -> set[str]:
        return set(self.nearby_mismatched_network_ids) | self.pool.get_mismatched_network_ids()
    def mismatched_network_details(self) -> tuple[list[str], list[str], list[str]]:
        """Return `(all_mismatched_nids, own_device_mismatched_nids, own_device_labels)`."""
        own_nid = self.mesh.network_id.hex() if self.mesh.keys_ready else ""
        all_nids = set(self.all_mismatched_network_ids)
        own_dev_nids: set[str] = set()
        own_dev_labels: list[str] = []
        seen_mac_nid: set[tuple[str, str]] = set()

        def _check_entry(mac: str, nid_hex: str, matches_net: bool) -> None:
            if not nid_hex or matches_net or nid_hex == own_nid:
                return
            all_nids.add(nid_hex)
            norm_mac = mac.strip().upper()
            dev = self.mesh.devices_by_mac.get(norm_mac) if norm_mac else None
            if dev is not None and dev.saved:
                own_dev_nids.add(nid_hex)
                pair = (norm_mac, nid_hex)
                if pair not in seen_mac_nid:
                    seen_mac_nid.add(pair)
                    own_dev_labels.append(f"{dev.name or norm_mac} ({nid_hex})")

        for mac, (proxy_bytes, _rssi, _ts, _dev_obj, _conn) in list(self._nearby_proxies.items()):
            if isinstance(proxy_bytes, (bytes, bytearray)) and len(proxy_bytes) >= 9 and proxy_bytes[0] == 0x00:
                nid_hex = bytes(proxy_bytes[1:9]).hex()
                matched = bool(self.mesh.keys_ready and nid_hex == own_nid)
                _check_entry(mac, nid_hex, matched)

        for mac, rec in list(self.pool._nearby_proxies.items()):
            if isinstance(rec, dict):
                _check_entry(
                    str(rec.get("mac") or mac),
                    str(rec.get("network_id") or ""),
                    bool(rec.get("matches_network")),
                )

        return sorted(all_nids), sorted(own_dev_nids), own_dev_labels
    @property
    def direct_proxies_online(self) -> list[str]:
        return self.pool.connected_proxy_keys
    def get_diagnostics_snapshot(
        self,
        *,
        device_did: str | None = None,
        mibeacon_mac: str | None = None,
    ) -> dict[str, Any]:
        """Return a secret-free runtime snapshot for HA Diagnostics & System Health."""
        mesh = self.mesh
        all_devs = list(mesh.devices_by_did.values())
        exposed_count = sum(1 for d in all_devs if self.is_device_exposed(d))
        unsaved_count = sum(1 for d in all_devs if not d.saved and d.did not in self.suppressed_dids)
        mismatched, own_mismatched, own_labels = self.mismatched_network_details()
        snapshot: dict[str, Any] = {
            "keys_ready": mesh.keys_ready,
            "network_id": mesh.network_id.hex() if mesh.keys_ready else "",
            "iv_index": mesh.iv_index,
            "iv_update_in_progress": mesh.iv_update_in_progress,
            "detected_iv_index": mesh.detected_iv_index,
            "suggested_iv_index": mesh.suggested_iv_index,
            "seq": mesh.seq,
            "unicast_address": f"0x{mesh.unicast_address:04X}",
            "active_proxy_mac": self.active_proxy_mac,
            "active_proxy_source": self.active_proxy_source or "none",
            "has_adv_tx": self.has_adv_tx_ready,
            "avg_ack_ms": round(self.avg_ack_ms, 1) if self.avg_ack_ms is not None else None,
            "cluster": self.cluster_summary,
            "last_gatt_error": self.last_gatt_error or self.pool.last_gatt_error,
            "auto_discover": self.auto_discover,
            "auto_discover_ble": self.auto_discover_ble,
            "auto_assign_room": self.auto_assign_room,
            "auto_self_heal": self.auto_self_heal,
            "mesh_gateways": redact_gateway_list(self._mesh_gateways),
            "self_heal_history": list(self.self_healer.history),
            "unreachable_dids": sorted(self._unreachable_dids),
            "health": self.health_diagnostics(),
            "ha_bluetooth": {
                "scanner_count": self._bt_scanner_count(),
                "candidate_count": len(self._proxy_candidates),
                "watched_adv_macs": len(self._adv_mac_unsubs),
                "gatt_connected": self._has_ha_bleak_gatt(),
            },
            "direct_pool": {
                "running": self.pool.running,
                "connected_proxies": self.pool.connected_proxy_keys,
                "gatt_connected": self.pool.has_active_gatt,
                "subscription_conflicts": self.pool.subscription_conflicts,
                "snapshot": (pool_snap := self.pool.snapshot()),
            },
            "device_rssi": pool_snap.get("device_rssi", {}),
            "subscription_conflicts": self.pool.subscription_conflicts,
            "mesh_stats": {
                "rx_pdus": mesh.rx_pdus,
                "rx_adv_pdus": mesh.rx_adv_pdus,
                "rx_adv_decrypted": mesh.rx_adv_decrypted,
                "rx_adv_unmatched": mesh.rx_adv_unmatched,
                "rx_adv_foreign_nid": mesh.rx_adv_foreign_nid,
                "rx_adv_mic_failed": mesh.rx_adv_mic_failed,
                "detected_iv_index": mesh.detected_iv_index,
                "suggested_iv_index": mesh.suggested_iv_index,
                "tx_pdus": mesh.tx_pdus,
                "device_count": len(all_devs),
                "exposed_device_count": exposed_count,
                "unsaved_device_count": unsaved_count,
                "suppressed_dids_count": len(self.suppressed_dids),
                "mibeacon_count": len(self._mibeacon_keys),
                "placeholder_beaconkey_count": len(self._mibeacon_placeholder_macs),
                "spec_cache_size": len(getattr(self.spec_registry, "_cached_compact", ())),
                "catalog_loaded": bool(getattr(self.spec_registry, "_catalog_loaded", False)),
                "command_verify": self.command_verify,
                "command_retries": self.command_retries,
                "command_verify_stats": dict(self._cmd_verify_stats),
            },
            "mismatched_network_ids": mismatched,
            "own_device_mismatched_network_ids": own_mismatched,
            "own_device_mismatched_labels": own_labels,
            "rust_runtime": self.runtime.diagnostics_snapshot(),
            "native_build": load_native().native_build_info(),
        }
        if device_did is not None:
            dev = mesh.devices_by_did.get(device_did)
            if dev is not None:
                dev_rssi_map = pool_snap.get("device_rssi", {})
                tx_hist = getattr(self.pool, "_tx_diag_history", None) or getattr(self.pool, "_last_tx_proxy", {})
                tx_rec = tx_hist.get(dev.did) if isinstance(tx_hist, dict) else None
                snapshot["device"] = {
                    **dev.to_dict(),
                    "exposed": self.is_device_exposed(dev),
                    "learned_rules": _serialize_learned_rules(dev),
                    "last_tx_proxy": str(tx_rec[0] or "") if isinstance(tx_rec, tuple) and len(tx_rec) >= 2 else "",
                    "last_tx_bearer": str(tx_rec[1] or "") if isinstance(tx_rec, tuple) and len(tx_rec) >= 2 else "",
                    "device_rssi": dev_rssi_map.get(dev.did) or dev_rssi_map.get(dev.mac) or {},
                }
        elif mibeacon_mac is not None:
            norm = mibeacon_mac.strip().upper()
            meta = self._mibeacon_keys.get(norm)
            dev_rssi_map = pool_snap.get("device_rssi", {})
            ble_ident = f"ble_{norm.replace(':', '').lower()}"
            snapshot["mibeacon_device"] = {
                "mac": norm,
                "name": str(meta.get("name") or "") if isinstance(meta, dict) else "",
                "model": str(meta.get("model") or "") if isinstance(meta, dict) else "",
                "has_beaconkey": norm in self._mibeacon_key_bytes,
                "placeholder_beaconkey": norm in self._mibeacon_placeholder_macs,
                "last_cnt": self._mibeacon_last_cnt.get(norm),
                "state": dict(self.mibeacon_states.get(norm, {})),
                "seen_keys": sorted(self.mibeacon_seen_keys.get(norm, ())),
                "device_rssi": dev_rssi_map.get(ble_ident) or dev_rssi_map.get(norm) or {},
                "unhandled_eids": dict(self._mibeacon_unhandled_eids.get(norm, {})),
            }
        else:
            snapshot["devices"] = [
                {
                    "did": d.did,
                    "name": d.name,
                    "mac": d.mac,
                    "model": d.model,
                    "pri_address": f"0x{d.pri_address:04X}" if d.pri_address else "unbound",
                    "is_group": d.is_group,
                    "ele_num": d.ele_num,
                    "category": d.category,
                    "proto": d.proto,
                    "learned_proto": d.learned_proto,
                    "saved": d.saved,
                    "exposed": self.is_device_exposed(d),
                    "factory_reset_pending": d.factory_reset_pending,
                    "room": d.room,
                    "has_spec": d.spec is not None,
                    "values_count": len(d.last_values),
                }
                for d in all_devs
            ]
            snapshot["mibeacon_devices"] = [
                {
                    "mac": mac,
                    "name": str(meta.get("name") or "") if isinstance(meta, dict) else "",
                    "model": str(meta.get("model") or "") if isinstance(meta, dict) else "",
                    "has_beaconkey": mac in self._mibeacon_key_bytes,
                    "placeholder_beaconkey": mac in self._mibeacon_placeholder_macs,
                    "state_keys": sorted(self.mibeacon_states.get(mac, {}).keys()),
                    "seen_keys": sorted(self.mibeacon_seen_keys.get(mac, ())),
                    "unhandled_eids": sorted(self._mibeacon_unhandled_eids.get(mac, {}).keys()),
                }
                for mac, meta in sorted(self._mibeacon_keys.items())
            ]
        return snapshot
    def _attach_cached_spec(self, dev: MeshDevice) -> bool:
        if dev.spec is not None or not (dev.model or dev.urn):
            return dev.spec is not None
        spec = self.spec_registry.get_cached_spec(model=dev.model, urn=dev.urn)
        if spec is None:
            return False
        dev.spec = spec
        if normalize_single_light_sig_rules(dev):
            self._runtime_dirty = True
        if not dev.urn and spec.urn:
            dev.urn = spec.urn
        return True
    async def _async_fetch_missing_specs(self) -> None:
        targets = [
            dev
            for dev in list(self.mesh.devices_by_did.values())
            if dev.spec is None and (dev.model or dev.urn)
        ]
        if not targets:
            return
        updated = False
        for dev in targets:
            if not self._running:
                return
            try:
                spec = await self.hass.async_add_executor_job(
                    lambda m=dev.model, u=dev.urn: self.spec_registry.fetch_spec(model=m, urn=u, timeout=8.0)
                )
            except asyncio.CancelledError:
                return
            except Exception:
                spec = None
            if spec is not None:
                dev.spec = spec
                normalize_single_light_sig_rules(dev)
                if not dev.urn and spec.urn:
                    dev.urn = spec.urn
                updated = True
        if updated and self._running:
            self._runtime_dirty = True
            self._schedule_runtime_save()
            self._notify_listeners()
    def mibeacon_has_key(self, mac: str, key: str) -> bool:
        """Whether MiBeacon entity `key` has live or persisted observations for `mac`."""
        mb_state = self.mibeacon_states.get(mac)
        if mb_state is not None and mb_state.get(key) is not None:
            return True
        return key in self.mibeacon_seen_keys.get(mac, ())
    @property
    def discovered_unsaved_devices(self) -> list[MeshDevice]:
        return sorted(
            (
                d
                for d in self.mesh.devices_by_did.values()
                if not d.saved and d.did not in self.suppressed_dids
            ),
            key=lambda d: (-float(d.last_seen or 0.0), d.pri_address),
        )
    def suggest_next_unicast_address(self, start: int = 0x0010, ele_num: int = 1) -> int:
        return self.mesh.suggest_next_unicast_address(start=start, ele_num=ele_num)
    @callback
    def async_add_discovery_listener(
        self,
        update_callback: Callable[[], None],
    ) -> Callable[[], None]:
        """Register a hub/platform discovery callback invoked only on structural/proxy/discovery changes."""
        self._discovery_listeners.append(update_callback)

        def _remove_discovery() -> None:
            if update_callback in self._discovery_listeners:
                self._discovery_listeners.remove(update_callback)

        return _remove_discovery
    @callback
    def async_add_event_listener(
        self,
        event_callback: Callable[[str, int, int, dict], None],
        *,
        did: str | None = None,
    ) -> Callable[[], None]:
        bucket_key = did or ""
        bucket = self._event_listeners.setdefault(bucket_key, [])
        bucket.append(event_callback)

        def _remove() -> None:
            lst = self._event_listeners.get(bucket_key)
            if lst is not None and event_callback in lst:
                lst.remove(event_callback)
                if not lst:
                    self._event_listeners.pop(bucket_key, None)

        return _remove
    @callback
    def async_add_mibeacon_action_listener(
        self,
        mac: str,
        listener: Callable[[str], None],
    ) -> Callable[[], None]:
        """Register a per-MAC callback fired whenever a MiBeacon button `action` arrives."""
        norm = mac.strip().upper()
        self._mibeacon_action_listeners.setdefault(norm, []).append(listener)

        def _remove() -> None:
            bucket = self._mibeacon_action_listeners.get(norm)
            if bucket and listener in bucket:
                bucket.remove(listener)
                if not bucket:
                    self._mibeacon_action_listeners.pop(norm, None)

        return _remove
