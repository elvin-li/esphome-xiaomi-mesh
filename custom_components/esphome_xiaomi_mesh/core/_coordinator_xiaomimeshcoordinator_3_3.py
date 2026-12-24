from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.coordinator', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _XiaomiMeshCoordinatorSplitMixin3:
    __slots__ = ()

    @callback
    def _ingest_ha_service_info(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        *,
        include_raw: bool = True,
        connectable_hint: bool | None = None,
    ) -> None:
        mac = str(getattr(service_info, "address", "") or "").upper()
        if not mac:
            return
        raw_rssi = getattr(service_info, "rssi", None)
        rssi = int(raw_rssi) if raw_rssi is not None else -75
        proxy_bytes = b""
        prov_bytes = b""
        mb_bytes = b""
        svc_16: dict[int, bytes] = {}
        raw_sdata = getattr(service_info, "service_data", None)
        if raw_sdata:
            for k, v in raw_sdata.items():
                if not v:
                    continue
                if isinstance(k, str) and k in _PASSIVE_BLE_EXACT_KEYS:
                    kl = k
                else:
                    kl = str(k).strip().lower()
                if kl == _UUID_1828 or kl == "1828":
                    proxy_bytes = v if type(v) is bytes else bytes(v)
                elif kl == _UUID_1827 or kl == "1827":
                    prov_bytes = v if type(v) is bytes else bytes(v)
                elif kl == _UUID_FE95 or kl == "fe95":
                    mb_bytes = v if type(v) is bytes else bytes(v)
                else:
                    uid16 = _PASSIVE_SVC_UUID_TO_UID16.get(kl)
                    if uid16 is not None:
                        svc_16[uid16] = v if type(v) is bytes else bytes(v)
        has_1827_uuid = False
        raw_uuids = getattr(service_info, "service_uuids", None)
        if raw_uuids:
            for u in raw_uuids:
                if u == _UUID_1827 or u == "1827":
                    has_1827_uuid = True
                    break
                if str(u).strip().lower() in (_UUID_1827, "1827"):
                    has_1827_uuid = True
                    break
        now = time.monotonic()
        conn_attr = getattr(service_info, "connectable", None)
        is_connectable = bool(conn_attr if conn_attr is not None else (True if connectable_hint is None else connectable_hint))
        ble_dev_obj = getattr(service_info, "device", None)
        self._record_ha_source_rssi(mac, getattr(service_info, "source", ""), rssi)

        should_watch = mac in self._mibeacon_keys or mac in self.mesh.devices_by_mac

        # 1. Check 0x1828 GATT Proxy Service Data
        if proxy_bytes:
            prev_proxy = self._nearby_proxies.get(mac)
            keep_dev = ble_dev_obj
            keep_conn = is_connectable
            if not is_connectable and prev_proxy is not None and prev_proxy[4]:
                keep_dev = prev_proxy[3]
                keep_conn = True
            put_lru(self._nearby_proxies, mac, (proxy_bytes, rssi, now, keep_dev, keep_conn), 128)

            if self.mesh.keys_ready:
                matched, matched_addr = self.mesh.match_proxy_adv(proxy_bytes, adv_mac=mac)
                if matched:
                    self.mesh.note_registered_seen(mac, now=now)
                    for reb in self.mesh.pop_pending_rebinds():
                        reb_dev = self.mesh.devices_by_did.get(str(reb.get("did") or ""))
                        if reb_dev is not None and reb_dev.saved:
                            self._finalize_healed_device(
                                reb_dev,
                                old_pri=int(reb.get("old_pri") or 0),
                                path="node_identity",
                                removed_orphans=reb.get("removed_orphans") or (),
                            )
                    should_watch = True
                    prev_c = self._proxy_candidates.get(mac)
                    if not is_connectable and prev_c is not None and self._proxy_connectable.get(mac):
                        self._proxy_candidates[mac] = (prev_c[0], rssi, now)
                    else:
                        self._proxy_candidates[mac] = (keep_dev, rssi, now)
                        if keep_conn:
                            self._proxy_connectable[mac] = True
                    if len(self._proxy_candidates) > _MAX_PROXY_CANDIDATES:
                        self._prune_proxy_caches(now)
                    if not self._has_any_gatt():
                        self._wake_gatt_loop()
                    if self.mesh.bind_node_identity_mac(matched_addr, mac):
                        self._runtime_dirty = True
                        self._schedule_runtime_save()
                elif len(proxy_bytes) >= 9 and proxy_bytes[0] == 0x00:
                    nid_hex = proxy_bytes[1:9].hex()
                    if (
                        nid_hex != self.mesh.network_id.hex()
                        and nid_hex not in self.nearby_mismatched_network_ids
                        and len(self.nearby_mismatched_network_ids) < 16
                    ):
                        self.nearby_mismatched_network_ids.add(nid_hex)
                        self._notify_hub_listeners()

        # 2. Check 0x1827 PB-GATT unprovisioned standard SIG Mesh devices
        if prov_bytes or has_1827_uuid:
            uuid_hex = prov_bytes[:16].hex() if len(prov_bytes) >= 16 else ""
            loc_name = str(getattr(service_info, "name", "") or "").strip()
            prev_sig = self.nearby_unprov_sig.get(mac)
            if prev_sig is not None:
                prev_sig["rssi"] = rssi
                if loc_name:
                    prev_sig["name"] = loc_name
                if uuid_hex:
                    prev_sig["uuid"] = uuid_hex
                if ble_dev_obj is not None:
                    prev_sig["device"] = ble_dev_obj
                prev_sig["last_seen"] = now
                self.nearby_unprov_sig.move_to_end(mac)
            else:
                put_lru(
                    self.nearby_unprov_sig,
                    mac,
                    {
                        "mac": mac,
                        "name": loc_name,
                        "rssi": rssi,
                        "uuid": uuid_hex,
                        "device": ble_dev_obj,
                        "last_seen": now,
                    },
                    64,
                )
            self._observe_known_device_reset(mac, kind="sig_1827", pb_gatt=True)

        # 3. Check 0xFE95 Xiaomi MiBeacon & multi-brand passive BLE service/manufacturer data (both may coexist)
        local_name = str(getattr(service_info, "name", "") or "").strip()
        ha_source = str(getattr(service_info, "source", "") or "ha_bluetooth")
        if mb_bytes:
            self._handle_mibeacon(
                mac,
                rssi,
                mb_bytes,
                now,
                local_name=local_name,
                source=ha_source,
            )
        raw_mfr = getattr(service_info, "manufacturer_data", None)
        mfr_val = raw_mfr.get(0x0969) if isinstance(raw_mfr, Mapping) else None
        mfr_16 = {0x0969: bytes(mfr_val)} if isinstance(mfr_val, (bytes, bytearray, memoryview)) and mfr_val else {}
        if svc_16 or mfr_16:
            self._handle_passive_ble_adv(
                ParsedBleAdv(
                    mac=mac,
                    rssi=rssi,
                    local_name=local_name,
                    service_data_16=svc_16,
                    manufacturer_data=mfr_16,
                ),
                now,
            )

        # 4. Passive raw AD Type 0x2A Mesh Message & 0x2B Beacons (unprovisioned or Secure Network)
        raw_adv = getattr(service_info, "raw", None) if include_raw else None
        if isinstance(raw_adv, (bytes, bytearray)) and raw_adv:
            mesh_pdus, mesh_beacons = parse_mesh_raw_ad(raw_adv)
            if mesh_beacons:
                for beacon in mesh_beacons:
                    if len(beacon) >= 17 and beacon[0] == 0x00:
                        uuid_b = beacon[1:17].hex()
                        loc_name_b = str(getattr(service_info, "name", "") or "").strip()
                        put_lru(
                            self.nearby_unprov_sig,
                            mac,
                            {
                                "mac": mac,
                                "name": loc_name_b,
                                "rssi": rssi,
                                "uuid": uuid_b,
                                "device": ble_dev_obj,
                                "last_seen": now,
                            },
                            64,
                        )
                        self._observe_known_device_reset(
                            mac,
                            kind="sig_2b",
                            pb_gatt=bool(prov_bytes or has_1827_uuid),
                        )
            if self.mesh.keys_ready:
                if mesh_beacons:
                    prev_iv = self.mesh.iv_index
                    for beacon in mesh_beacons:
                        if self.mesh.ingest_adv_beacon(beacon) is not None:
                            should_watch = True
                    if self.mesh.iv_index != prev_iv:
                        self._sync_rust_runtime()
                        self._schedule_runtime_save(force=True)
                if mesh_pdus:
                    changed_dids: dict[str, bool] = {}
                    for net_pdu in mesh_pdus:
                        rt_muts: Any = ()
                        rt_status = 0
                        with contextlib.suppress(Exception):
                            rt_status, rt_muts = self.runtime.ingest_ble_adv_with_status(
                                ha_source,
                                mac,
                                int(rssi),
                                0x002A,
                                bytes(net_pdu),
                                int(now * 1000.0),
                            )
                        # Rust `MeshRuntime` emits `SigLightExtra` (`src`, `dst`, `present_*`,
                        # `target_*`, `delta_uv`, `remaining_time`) on `MutationValue::SigLight`
                        # and resolves `target_onoff` for `gen_onoff_status`. Only fall back to
                        # `ingest_adv_mesh_pdu` when running against an older native binary that
                        # lacks those fields.
                        pdu_len = len(net_pdu)
                        defer_sig_to_mesh = bool(
                            rt_muts
                            and not any(m.get("kind") in ("mesh_seg_ack", "mesh_ind_ack") for m in rt_muts)
                            and any(
                                pdu_len >= min_len
                                and not (
                                    isinstance(m.get("value"), Mapping)
                                    and "src" in m["value"]
                                )
                                and not (
                                    m.get("kind") == "sig"
                                    and m.get("key") == "on"
                                    and isinstance(m.get("value"), bool)
                                )
                                for m in rt_muts
                                if (min_len := _SIG_FULL_DECODE_MIN_PDU_LEN.get(str(m.get("kind") or ""))) is not None
                            )
                        )
                        if rt_muts and not defer_sig_to_mesh and self._apply_runtime_mesh_mutations(rt_muts, now, changed_dids):
                            self.mesh.rx_adv_pdus += 1
                            self.mesh.rx_adv_decrypted += 1
                            should_watch = True
                            continue
                        if rt_status == 1:
                            self.mesh.rx_adv_pdus += 1
                            if (net_pdu[0] & 0x7F) != (self.mesh.nid & 0x7F):
                                self.mesh.rx_adv_foreign_nid += 1
                            continue
                        if rt_status == 5:
                            self.mesh.rx_adv_pdus += 1
                            should_watch = True
                            continue
                        decoded_evts = self.mesh.ingest_adv_mesh_pdu(net_pdu)
                        if decoded_evts:
                            should_watch = True
                        elif defer_sig_to_mesh and self.mesh.last_adv_dedup_hit is None:
                            if self._apply_runtime_mesh_mutations(rt_muts, now, changed_dids):
                                self.mesh.rx_adv_decrypted += 1
                                should_watch = True
                            continue
                        for evt in decoded_evts:
                            src = evt.get("src")
                            ttl = int(evt.get("ttl", 0))
                            if isinstance(src, int):
                                prev_t = self._src_best_ttl.get(src)
                                if prev_t is None or (now - prev_t[2] > 600.0) or ttl >= prev_t[0]:
                                    put_lru(self._src_best_ttl, src, (ttl, mac, now), 512)
                                    evt["adv_mac"] = mac
                                    evt["adv_rssi"] = rssi
                                    evt.setdefault("bearer", "ha_adv_0x2a")
                                    evt.setdefault("proxy", ha_source)
                            prev_vals: dict[tuple[int, int], Any] | None = None
                            if rt_status == 2 and not self._cmd_verifier.pending and isinstance(src, int):
                                pe = self.mesh.addr_to_dev.get(src)
                                if pe is not None:
                                    prev_vals = dict(pe[0].last_values)
                            ok_evt, did_evt, disc_evt = self._apply_resolved_event_did_info(evt, now)
                            if ok_evt and did_evt:
                                if prev_vals is not None and not disc_evt:
                                    cur_dev = self.mesh.devices_by_did.get(did_evt)
                                    if cur_dev is not None and cur_dev.last_values == prev_vals:
                                        continue
                                changed_dids[did_evt] = changed_dids.get(did_evt, False) or disc_evt
                    for changed_did, need_disc in changed_dids.items():
                        self._notify_listeners(did=changed_did, discover=need_disc)
                    self._schedule_pending_segment_acks()

        if should_watch:
            self._watch_raw_adv_mac(mac)
    def _apply_runtime_mesh_mutations(
        self,
        rt_muts: Sequence[Mapping[str, Any]],
        now: float,
        changed_dids: dict[str, bool],
    ) -> bool:
        """Apply pre-decoded Rust `MeshRuntime` mutations for known devices without Python re-decryption."""
        sig_light_kinds = (
            "gen_level_status",
            "lightness_status",
            "ctl_status",
            "ctl_temp_status",
            "light_hsl_status",
        )
        ack_muts: list[tuple[int, str, bytes]] = []
        resolved: list[tuple[MeshDevice, Mapping[str, Any]]] = []
        for m in rt_muts:
            kind = m.get("kind")
            did = str(m.get("did") or "")
            if kind in ("mesh_seg_ack", "mesh_ind_ack"):
                if did in self.suppressed_dids:
                    return False
                dev = self.mesh.devices_by_did.get(did)
                if dev is not None and dev.factory_reset_pending:
                    return False
                src_addr = dev.pri_address if dev is not None else 0
                if not src_addr:
                    with contextlib.suppress(ValueError, TypeError):
                        src_addr = int(str(m.get("key") or "0"), 0)
                raw_val = m.get("value")
                if isinstance(raw_val, (bytes, bytearray, memoryview)):
                    ack_bytes = bytes(raw_val)
                elif isinstance(raw_val, str) and raw_val:
                    try:
                        ack_bytes = bytes.fromhex(raw_val)
                    except ValueError:
                        return False
                else:
                    return False
                ack_muts.append((src_addr, str(kind), ack_bytes))
                continue
            if kind not in ("prop", "sig", "event") and not (
                kind in sig_light_kinds and isinstance(m.get("value"), Mapping)
            ):
                return False
            dev = self.mesh.devices_by_did.get(did)
            if dev is None or dev.factory_reset_pending or did in self.suppressed_dids:
                return False
            resolved.append((dev, m))

        for src_addr, ack_kind, ack_bytes in ack_muts:
            if not (1 <= src_addr <= 0x7FFF) or not ack_bytes:
                continue
            if ack_kind == "mesh_seg_ack":
                ack_pdus = self.mesh.build_control_network_pdus(src_addr, ack_bytes)
            else:
                ack_pdus = self.mesh.build_network_pdus_for_access(src_addr, ack_bytes)
            if ack_pdus:
                self.mesh._pending_seg_acks.extend(ack_pdus)
        if ack_muts:
            self._schedule_pending_segment_acks()

        for dev, m in resolved:
            kind = str(m["kind"])
            if kind in sig_light_kinds:
                val_map = m["value"]
                evt: dict[str, Any] = {
                    "kind": kind,
                    "src": int(val_map["src"]) if "src" in val_map else dev.pri_address,
                    "adv_mac": str(m.get("mac") or dev.mac or ""),
                    "adv_rssi": int(m.get("rssi") or 0),
                    "bearer": "ha_adv_0x2a",
                    "proxy": str(m.get("proxy_id") or "ha_bluetooth"),
                }
                if "dst" in val_map:
                    evt["dst"] = val_map["dst"]
                if "present_lightness" in val_map:
                    evt["present_lightness"] = val_map["present_lightness"]
                elif "lightness" in val_map:
                    evt["present_lightness"] = val_map["lightness"]
                if "present_temperature" in val_map:
                    evt["present_temperature"] = val_map["present_temperature"]
                elif "temp_k" in val_map:
                    evt["present_temperature"] = val_map["temp_k"]
                if "hue" in val_map:
                    evt["present_hue"] = val_map["hue"]
                if "sat" in val_map:
                    evt["present_saturation"] = val_map["sat"]
                if "rgb24" in val_map:
                    evt["rgb24"] = val_map["rgb24"]
                if "present_level" in val_map:
                    evt["present_level"] = val_map["present_level"]
                elif "level" in val_map:
                    evt["present_level"] = val_map["level"]
                if "present_onoff" in val_map:
                    evt["present_onoff"] = val_map["present_onoff"]
                elif "on" in val_map:
                    evt["present_onoff"] = 1 if val_map["on"] else 0
                for extra_key in (
                    "target_onoff",
                    "target_lightness",
                    "target_temperature",
                    "target_level",
                    "delta_uv",
                    "target_delta_uv",
                    "remaining_time",
                ):
                    if extra_key in val_map:
                        evt[extra_key] = val_map[extra_key]
                ok_evt, did_evt, disc_evt = self._apply_resolved_event_did_info(evt, now)
                if ok_evt and did_evt:
                    changed_dids[did_evt] = changed_dids.get(did_evt, False) or disc_evt
                continue
            dev.last_seen = now
            self._lifeguard.record_rx(now)
            self._register_health_device(dev)
            woke_health = self._health_tracker.record_seen(
                dev.did,
                source=TrafficSource.PASSIVE_PROP_EVENT,
                now=now,
                siid=int(m["siid"]) if kind in ("prop", "sig") and "siid" in m else None,
                piid=int(m["piid"]) if kind in ("prop", "sig") and "piid" in m else None,
            )
            if dev.mac:
                self._watch_raw_adv_mac(dev.mac)
            if dev.did in self._unreachable_dids or woke_health:
                self._unreachable_dids.discard(dev.did)
                self._notify_hub_listeners()
            if kind in ("prop", "sig"):
                siid = int(m["siid"])
                piid = int(m["piid"])
                val = m["value"]
                dev.last_values[(siid, piid)] = val
                props = [{"siid": siid, "piid": piid, "value": val}]
                tx_meta = self._last_tx_meta.get(dev.did)
                if tx_meta is not None:
                    prev_matched = {
                        k for k, p in self._cmd_verifier.pending.items() if k[0] == dev.did and p.matched
                    }
                    self._cmd_verifier.observe_properties(dev.did, props)
                    if any(
                        k not in prev_matched and p.matched
                        for k, p in self._cmd_verifier.pending.items()
                        if k[0] == dev.did
                    ):
                        self._last_tx_meta.pop(dev.did, None)
                        tx_ts, tx_bearer, tx_proxy = tx_meta
                        self._record_ack_latency(
                            dev.did, (now - tx_ts) * 1000.0, bearer=tx_bearer, proxy_key=tx_proxy
                        )
                else:
                    self._cmd_verifier.observe_properties(dev.did, props)
                if maybe_update_restore_prefs(dev, self.self_healer):
                    self._runtime_dirty = True
                    self._schedule_runtime_save()
                if not dev.is_group and siid == 2 and piid == 1:
                    self._sync_group_state_from_member(dev.did, now)
                changed_dids[dev.did] = changed_dids.get(dev.did, False)
            else:
                had_last_event = bool(dev.last_event)
                siid = int(m.get("siid") or 0)
                eiid = int(m.get("eiid") or 0)
                data_hex = str(m.get("value") or "")
                spec_ev = dev.spec.get_event(siid, eiid) if dev.spec is not None else None
                if spec_ev is not None:
                    summary = spec_ev.name + (f" ({data_hex})" if data_hex else "")
                else:
                    summary = f"{siid}:{eiid}" + (f"({data_hex})" if data_hex else "")
                dev.last_event = summary[:255]
                ev_out: dict[str, Any] = {
                    "did": dev.did,
                    "src": dev.pri_address,
                    "siid": siid,
                    "eiid": eiid,
                    "data_hex": data_hex,
                }
                if spec_ev is not None:
                    ev_out["event_slug"] = spec_ev.slug
                    ev_out["event_name"] = spec_ev.name
                    ev_out["service_type"] = spec_ev.service_type
                self._notify_event_listeners(dev, ev_out)
                changed_dids[dev.did] = changed_dids.get(dev.did, False) or (
                    not had_last_event and bool(dev.last_event)
                )
        return True
    def _cleanup_stale_device_registry(self, orphan_dids: tuple[str, ...]) -> None:
        if not orphan_dids:
            return
        try:
            dev_reg = dr.async_get(self.hass)
        except Exception:
            return
        for did in orphan_dids:
            with contextlib.suppress(Exception):
                dev_entry = dev_reg.async_get_device(identifiers={(DOMAIN, did)})
                if dev_entry is not None:
                    dev_reg.async_remove_device(dev_entry.id)
    def _apply_resolved_event_did_info(self, evt: dict, now: float) -> tuple[bool, str | None, bool]:
        src = evt.get("src")
        adv_mac = normalize_mac(str(evt.get("adv_mac") or ""))
        prev_entry = self.mesh.addr_to_dev.get(src) if isinstance(src, int) else None
        prev_dev = prev_entry[0] if prev_entry is not None else None
        pending_mac_dev = self.mesh.devices_by_mac.get(adv_mac) if adv_mac else None
        was_reset_pending = bool(
            (prev_dev is not None and prev_dev.factory_reset_pending)
            or (pending_mac_dev is not None and pending_mac_dev.factory_reset_pending)
        )
        prev_mac_pri = pending_mac_dev.pri_address if pending_mac_dev is not None else 0
        had_last_event = bool(prev_dev.last_event) if prev_dev is not None else False
        prev_val_cnt = len(prev_dev.last_values) if prev_dev is not None else 0

        dev, props, ev_out, meta_changed, removed_orphans = self.mesh.resolve_decoded_event_with_meta(evt, now)
        if dev is None:
            return False, None, False
        rebinds = self.mesh.pop_pending_rebinds()

        if removed_orphans:
            self._cleanup_stale_device_registry(removed_orphans)
            self._runtime_dirty = True

        if dev.mac:
            self._watch_raw_adv_mac(dev.mac)

        if dev.saved and (rebinds or (was_reset_pending and not dev.factory_reset_pending)):
            reb_old_pri = int(rebinds[-1]["old_pri"]) if rebinds else prev_mac_pri
            self._finalize_healed_device(
                dev,
                old_pri=reb_old_pri,
                path="mesh_rebind" if rebinds else "mesh_rejoin",
                removed_orphans=(),
            )
        elif meta_changed:
            self._sync_rust_runtime()
            self._runtime_dirty = True
            self._schedule_runtime_save()
            self._recheck_node_identity_matches()
            if self.auto_assign_room and not dev.room and not dev.is_group:
                self._schedule_room_assignment()

        if dev.did in self.suppressed_dids:
            return False, None, False
        self._lifeguard.record_rx(now)
        self._register_health_device(dev)
        _p0 = props[0] if props else None
        woke_health = self._health_tracker.record_seen(
            dev.did,
            source=TrafficSource.PASSIVE_PROP_EVENT,
            now=now,
            proxy=str(evt.get("proxy") or ""),
            siid=int(_p0["siid"]) if isinstance(_p0, dict) and "siid" in _p0 else None,
            piid=int(_p0["piid"]) if isinstance(_p0, dict) and "piid" in _p0 else None,
        )
        if dev.did in self._unreachable_dids or woke_health:
            self._unreachable_dids.discard(dev.did)
            self._notify_hub_listeners()
        tx_meta = self._last_tx_meta.get(dev.did)
        if tx_meta is not None and props:
            prev_matched = {
                k for k, p in self._cmd_verifier.pending.items() if k[0] == dev.did and p.matched
            }
            self._cmd_verifier.observe_properties(dev.did, props)
            now_matched = any(
                k not in prev_matched and p.matched
                for k, p in self._cmd_verifier.pending.items()
                if k[0] == dev.did
            )
            if now_matched:
                self._last_tx_meta.pop(dev.did, None)
                tx_ts, tx_bearer, tx_proxy = tx_meta
                self._record_ack_latency(dev.did, (now - tx_ts) * 1000.0, bearer=tx_bearer, proxy_key=tx_proxy)
        else:
            self._cmd_verifier.observe_properties(dev.did, props)
        if props and _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug(
                "Mesh RX %s (%s) src=0x%04X bearer=%s proxy=%s props=%s",
                dev.name or dev.did,
                dev.did,
                src if isinstance(src, int) else 0,
                evt.get("bearer", ""),
                evt.get("proxy", ""),
                [(p.get("siid"), p.get("piid"), p.get("value")) for p in props],
            )
        if maybe_update_restore_prefs(dev, self.self_healer):
            self._runtime_dirty = True
            self._schedule_runtime_save()
        if props and not dev.is_group and any(
            isinstance(p, Mapping) and p.get("siid") == 2 and p.get("piid") == 1 for p in props
        ):
            self._sync_group_state_from_member(dev.did, now)
        if ev_out is not None:
            self._notify_event_listeners(dev, ev_out)
        need_discover = (
            meta_changed
            or (prev_dev is not dev)
            or (not had_last_event and bool(dev.last_event))
            or (dev.category == "sensor" and len(dev.last_values) > prev_val_cnt)
        )
        return bool(props or ev_out is not None or self.is_device_exposed(dev)), dev.did, need_discover
    def _sync_group_state_from_member(self, member_did: str, now: float) -> None:
        if not member_did:
            return
        for grp in list(self.mesh.devices_by_did.values()):
            if not grp.is_group or not grp.member_dids or member_did not in grp.member_dids:
                continue
            any_on = any(
                bool(m.last_values.get((2, 1)))
                for mdid in grp.member_dids
                if (m := self.mesh.devices_by_did.get(mdid)) is not None
            )
            if grp.last_values.get((2, 1)) != any_on:
                grp.last_values[(2, 1)] = any_on
                grp.last_seen = now
                self._notify_listeners(did=grp.did, discover=False)
    def _apply_resolved_event(self, evt: dict, now: float) -> bool:
        ok, _did, _disc = self._apply_resolved_event_did_info(evt, now)
        return ok
