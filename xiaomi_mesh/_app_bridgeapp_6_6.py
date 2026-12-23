from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.app', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _BridgeAppSplitMixin6:
    __slots__ = ()

    def status_snapshot(self) -> dict:
        pool_snap = self.pool.snapshot()
        proxies_list = pool_snap.get("proxies") or []
        if any(isinstance(p, dict) and "subscription_conflict" not in p for p in proxies_list):
            status_by_key: dict[str, dict] = {}
            proxy_status_fn = getattr(self.pool, "proxy_status", None)
            if callable(proxy_status_fn):
                raw_ps = proxy_status_fn()
                if isinstance(raw_ps, list):
                    for item in raw_ps:
                        if isinstance(item, dict) and item.get("key"):
                            status_by_key[str(item["key"])] = item
                elif isinstance(raw_ps, dict):
                    for k, item in raw_ps.items():
                        if isinstance(item, dict):
                            status_by_key[str(k)] = item
            for p in proxies_list:
                if not isinstance(p, dict) or "subscription_conflict" in p:
                    continue
                pkey = str(p.get("key") or "")
                ps_item = status_by_key.get(pkey)
                client = self.pool._clients.get(pkey)
                if ps_item is not None and "subscription_conflict" in ps_item:
                    p["subscription_conflict"] = bool(ps_item["subscription_conflict"])
                else:
                    p["subscription_conflict"] = bool(getattr(client, "subscription_conflict", False))

        if self.local_ble is not None:
            nearby = pool_snap.setdefault("nearby", {})
            nearby["mesh_proxies"] = _merge_nearby_lists(
                nearby.get("mesh_proxies") or [],
                self.local_ble.get_nearby_mesh_proxies(),
            )
            nearby["unprov_sig"] = _merge_nearby_lists(
                nearby.get("unprov_sig") or [],
                self.local_ble.get_nearby_unprovisioned(),
            )
            nearby["unprov_xiaomi"] = _merge_nearby_lists(
                nearby.get("unprov_xiaomi") or [],
                self.local_ble.get_nearby_unprovisioned_xiaomi(),
            )
            nearby["mibeacon"] = _merge_nearby_lists(
                nearby.get("mibeacon") or [],
                self.local_ble.get_nearby_mibeacon(),
            )
            pool_snap["candidates"] = int(pool_snap.get("candidates", 0)) + self.local_ble.candidate_count

        own_nid = self.mesh.network_id.hex() if self.mesh.keys_ready else ""
        merged_proxies = (pool_snap.get("nearby") or {}).get("mesh_proxies") or []
        mismatched_set = set(pool_snap.get("mismatched_network_ids") or [])
        for p in merged_proxies:
            if not isinstance(p, dict):
                continue
            mac = str(p.get("mac") or "").strip().upper()
            dev = self.mesh.devices_by_mac.get(mac) if mac else None
            p["is_saved_device"] = bool(dev is not None and dev.saved)
            p["saved_name"] = dev.name if (dev is not None and dev.saved) else ""
            nid_s = str(p.get("network_id") or "")
            if nid_s and not p.get("matches_network") and (not own_nid or nid_s != own_nid):
                mismatched_set.add(nid_s)
        pool_snap["mismatched_network_ids"] = sorted(mismatched_set)

        redacted = self.store.redacted_config(include_devices=False, include_mibeacon_devices=True)
        saved_mb = self.store.mibeacon_keys_by_mac()
        room_ctx = self._build_room_context(pool_snap)
        now_mono = time.monotonic()
        nearby_mb_list = pool_snap.get("nearby", {}).get("mibeacon", [])
        nearby_mb_by_mac: dict[str, dict] = {}
        for nb in nearby_mb_list:
            if not isinstance(nb, dict):
                continue
            mac = str(nb.get("mac") or "")
            if mac:
                nearby_mb_by_mac[mac] = nb
            meta = saved_mb.get(mac)
            meta_info = self._mb_meta.get(mac) or {}
            raw_bk = meta.get("beaconkey") if meta else ""
            nb["saved"] = meta is not None
            nb["has_beaconkey"] = bool(raw_bk) and not is_placeholder_beaconkey(raw_bk)
            nb["placeholder_beaconkey"] = is_placeholder_beaconkey(raw_bk)
            nb["saved_name"] = str(meta.get("name") or "") if meta else ""
            nb["room"] = str(meta.get("room") or "") if meta else ""
            if not nb["room"]:
                pred_mb = self._predict_room_with_ctx(
                    room_ctx,
                    did=str(nb.get("did") or meta_info.get("did") or ""),
                    mac=mac,
                    proxy_key=str(nb.get("proxy") or meta_info.get("proxy") or ""),
                    rssi=nb.get("rssi") if isinstance(nb.get("rssi"), (int, float)) else meta_info.get("rssi"),
                )
                nb["predicted_room"] = pred_mb[0] if pred_mb else ""
            else:
                nb["predicted_room"] = ""
            nb["readings"] = dict(self._mb_readings.get(mac, {}))
            nb["brand"] = str(nb.get("brand") or meta_info.get("brand") or "")
            nb["protocol"] = str(nb.get("protocol") or meta_info.get("protocol") or "")
            nb["encrypted"] = bool(nb.get("encrypted") or meta_info.get("encrypted", False))
            nb["local_name"] = str(nb.get("local_name") or meta_info.get("local_name") or "")
            if "rssi" not in nb and "rssi" in meta_info:
                nb["rssi"] = meta_info["rssi"]
            if "proxy" not in nb and "proxy" in meta_info:
                nb["proxy"] = meta_info["proxy"]
            if "age_s" not in nb and meta_info.get("last_seen"):
                nb["age_s"] = round(max(0.0, now_mono - float(meta_info["last_seen"])), 1)

        mb_cfg_devs = redacted.get("mibeacon", {}).get("devices", []) if isinstance(redacted.get("mibeacon"), dict) else []
        mb_list = []
        for d in mb_cfg_devs:
            item = dict(d)
            mac = str(item.get("mac") or "")
            nb_row = nearby_mb_by_mac.get(mac)
            meta_info = self._mb_meta.get(mac) or {}
            item["readings"] = dict(self._mb_readings.get(mac, {}))
            if nb_row is not None:
                item["rssi"] = nb_row.get("rssi")
                item["age_s"] = nb_row.get("age_s")
                item["proxy"] = str(nb_row.get("proxy") or "")
                item["local_name"] = str(nb_row.get("local_name") or meta_info.get("local_name") or "")
                item["encrypted"] = bool(nb_row.get("encrypted") or meta_info.get("encrypted", False))
            else:
                item["rssi"] = meta_info.get("rssi")
                item["age_s"] = (
                    round(max(0.0, now_mono - float(meta_info["last_seen"])), 1)
                    if meta_info.get("last_seen")
                    else None
                )
                item["proxy"] = str(meta_info.get("proxy") or "")
                item["local_name"] = str(meta_info.get("local_name") or "")
                item["encrypted"] = bool(meta_info.get("encrypted", bool(item.get("has_beaconkey"))))
            item["brand"] = str(meta_info.get("brand") or "")
            item["protocol"] = str(meta_info.get("protocol") or "")
            mb_list.append(item)

        # Omit duplicated device arrays from config while preserving mqtt and key-presence flags
        if isinstance(redacted.get("mesh"), dict):
            redacted["mesh"].pop("devices", None)
        if isinstance(redacted.get("mibeacon"), dict):
            redacted["mibeacon"].pop("devices", None)

        device_rssi_map = pool_snap.get("device_rssi") or {}
        adv_tx_proxies = {
            str(p["key"])
            for p in proxies_list
            if isinstance(p, dict) and p.get("connected") and p.get("supports_adv_tx")
        }

        mesh_devs_out = []
        for dev in sorted(
            self.mesh.devices_by_did.values(),
            key=lambda x: (not x.saved, x.pri_address == 0, x.pri_address),
        ):
            d_dict = dev.to_dict()
            d_dict.setdefault("is_group", dev.is_group)
            d_dict["unreachable"] = dev.did in self._unreachable_dids
            pmap: dict[str, dict[str, Any]] = {}
            if isinstance(device_rssi_map, dict):
                if dev.mac and isinstance(device_rssi_map.get(dev.mac), dict):
                    pmap.update({k: dict(v) for k, v in device_rssi_map[dev.mac].items() if isinstance(v, dict)})
                if isinstance(device_rssi_map.get(dev.did), dict):
                    pmap.update({k: dict(v) for k, v in device_rssi_map[dev.did].items() if isinstance(v, dict)})
            best_proxy = ""
            best_rssi = -999.0
            best_adv_tx_proxy = ""
            best_adv_tx_rssi = -999.0
            for pkey, sample in pmap.items():
                rv = sample.get("ema_rssi")
                if not isinstance(rv, (int, float)):
                    rv = sample.get("last_rssi")
                if not isinstance(rv, (int, float)):
                    continue
                f_rssi = float(rv)
                if f_rssi > best_rssi:
                    best_rssi = f_rssi
                    best_proxy = str(pkey)
                if str(pkey) in adv_tx_proxies and f_rssi > best_adv_tx_rssi:
                    best_adv_tx_rssi = f_rssi
                    best_adv_tx_proxy = str(pkey)
            d_dict["proxy_rssi"] = pmap
            d_dict["best_proxy"] = best_proxy
            d_dict["best_adv_tx_proxy"] = best_adv_tx_proxy
            if not d_dict.get("room") and not dev.is_group and not is_group_address(dev.pri_address):
                pred_mesh = self._predict_room_with_ctx(
                    room_ctx,
                    did=dev.did,
                    mac=dev.mac,
                    proxy_key=best_proxy or dev.last_proxy,
                    rssi=dev.last_rssi,
                )
                d_dict["predicted_room"] = pred_mesh[0] if pred_mesh else ""
            else:
                d_dict["predicted_room"] = ""

            spec_obj = d_dict.get("spec") if isinstance(d_dict.get("spec"), dict) else None
            if dev.category in ("light", "dimmer", "cct_light", "rgb_light"):
                ls_spec_items = light_specs_for_dev(dev)
                if spec_obj is None:
                    spec_obj = {}
                    d_dict["spec"] = spec_obj
                existing_lights = spec_obj.get("lights")
                src_lights = existing_lights if isinstance(existing_lights, list) and existing_lights else ls_spec_items
                eff_lights: list[dict[str, Any]] = []
                for idx, ls in enumerate(src_lights):
                    if not isinstance(ls, dict):
                        continue
                    ls_siid = int(ls.get("siid", 2))
                    bri_piid_raw = ls.get("brightness_piid")
                    bri_piid_int = int(bri_piid_raw) if bri_piid_raw is not None else None
                    raw_pair = ls.get("raw_brightness_range") or ls.get("brightness_range")
                    if (
                        isinstance(raw_pair, (list, tuple))
                        and len(raw_pair) >= 2
                        and int(raw_pair[1]) >= 1
                    ):
                        raw_bri_tuple = (max(0, int(raw_pair[0])), int(raw_pair[1]))
                    elif idx < len(ls_spec_items):
                        raw_bri_tuple = ls_spec_items[idx].get("raw_brightness_range", (1, 100))
                    else:
                        raw_bri_tuple = (1, 100)
                    eff_bri = list(
                        self.mesh.effective_brightness_range(dev, ls_siid, bri_piid_int, raw_bri_tuple)
                    )
                    effects_raw = ls.get("effects") or ()
                    effects_norm = [
                        eff if isinstance(eff, dict) else {"value": eff[0], "label": eff[1]}
                        for eff in effects_raw
                    ]
                    cr_raw = ls.get("color_temp_range")
                    ct_list = (
                        [int(cr_raw[0]), int(cr_raw[1])]
                        if isinstance(cr_raw, (list, tuple)) and len(cr_raw) >= 2
                        else [2700, 6500]
                    )
                    item = {
                        k: v
                        for k, v in ls.items()
                        if k not in ("raw_brightness_range", "effective_brightness_range")
                    }
                    item.update(
                        {
                            "siid": ls_siid,
                            "on_piid": ls.get("on_piid"),
                            "brightness_piid": bri_piid_raw,
                            "color_temp_piid": ls.get("color_temp_piid"),
                            "color_piid": ls.get("color_piid"),
                            "mode_piid": ls.get("mode_piid"),
                            "brightness_range": eff_bri,
                            "color_temp_range": ct_list,
                            "effects": effects_norm,
                        }
                    )
                    eff_lights.append(item)
                if eff_lights:
                    spec_obj["lights"] = eff_lights
                    spec_obj["brightness_range"] = list(eff_lights[0]["brightness_range"])
                    spec_obj.setdefault("color_temp_range", list(eff_lights[0]["color_temp_range"]))
                else:
                    bri_lo, bri_hi, ct_lo, ct_hi = light_ranges(dev)
                    spec_obj["brightness_range"] = list(
                        self.mesh.effective_brightness_range(dev, 2, 2, (bri_lo, bri_hi))
                    )
                    spec_obj.setdefault("color_temp_range", [ct_lo, ct_hi])
            if dev.category == "curtain":
                curtains_summary = curtain_specs_for_dev(dev)
                curtain_summary = curtains_summary[0] if curtains_summary else default_curtain_spec()
                if spec_obj is None:
                    spec_obj = {}
                    d_dict["spec"] = spec_obj
                spec_obj.setdefault("curtain", curtain_summary)
                spec_obj.setdefault("curtains", curtains_summary)
                d_dict.setdefault("curtain", curtain_summary)
            if dev.category == "climate":
                if spec_obj is None:
                    spec_obj = {}
                    d_dict["spec"] = spec_obj
                if "climates" not in spec_obj:
                    spec_obj["climates"] = [
                        {
                            "siid": cl["siid"],
                            "on_piid": cl["on_piid"],
                            "mode_piid": cl["mode_piid"],
                            "target_temp_piid": cl["target_temp_piid"],
                            "current_temp_siid": cl["current_temp_siid"],
                            "current_temp_piid": cl["current_temp_piid"],
                            "fan_siid": cl["fan_siid"],
                            "fan_piid": cl["fan_piid"],
                            "temp_range": list(cl["temp_range"]),
                            "hvac_modes": [{"value": v, "mode": lbl} for v, lbl in cl["hvac_modes"]],
                            "fan_modes": [{"value": v, "mode": lbl} for v, lbl in cl["fan_modes"]],
                        }
                        for cl in climate_specs_for_dev(dev)
                    ]
            mesh_devs_out.append(d_dict)

        next_addr = self.store.next_free_unicast_address(extra_used=set(self.mesh.addr_to_dev.keys()))
        learn_snap = self.learn_snapshot()
        for cand in learn_snap.get("candidates") or []:
            if isinstance(cand, dict) and not cand.get("room"):
                pred_c = self._predict_room_with_ctx(
                    room_ctx,
                    did=str(cand.get("did") or ""),
                    mac=str(cand.get("mac") or ""),
                    proxy_key=str(cand.get("proxy") or ""),
                    rssi=cand.get("rssi"),
                )
                cand["predicted_room"] = pred_c[0] if pred_c else ""
        return {
            "version": __version__,
            "rev": self._rev,
            "config": redacted,
            "pool": pool_snap,
            "diagnostics": self._build_diagnostics(pool_snap),
            "mesh": {
                "keys_ready": self.mesh.keys_ready,
                "network_id": self.mesh.network_id.hex() if self.mesh.keys_ready else "",
                "nid": self.mesh.nid,
                "aid": self.mesh.aid,
                "iv_index": self.mesh.iv_index,
                "unicast_address": self.mesh.unicast_address,
                "seq": self.mesh.seq,
                "next_free_address": next_addr,
                "next_free_address_hex": f"0x{next_addr:04X}",
                "rx_adv_foreign_nid": getattr(self.mesh, "rx_adv_foreign_nid", 0),
                "rx_adv_mic_failed": getattr(self.mesh, "rx_adv_mic_failed", 0),
                "rx_adv_app_failed": getattr(self.mesh, "rx_adv_app_failed", 0),
                "detected_iv_index": getattr(self.mesh, "detected_iv_index", None),
                "suggested_iv_index": getattr(self.mesh, "suggested_iv_index", None),
                "command_verify": self._cmd_verify_enabled,
                "command_retries": self._cmd_verify_retries,
                "command_verify_stats": dict(self._cmd_verify_stats),
                "unreachable_dids": sorted(self._unreachable_dids),
                "learn": learn_snap,
                "devices": mesh_devs_out,
            },
            "mibeacon": mb_list,
            "local_ble": self._local_ble_status_dict(),
            "mqtt": {
                "connected": self.mqtt.connected,
                "published": self.mqtt.published,
                "commands_rx": self.mqtt.commands_rx,
                "last_error": self.mqtt.last_error,
            },
            "miot_spec": {
                "catalog_models": self.spec_registry.catalog_model_count,
                "bundled_specs": self.spec_registry.bundled_spec_count,
            },
            "self_heal": {
                "enabled": bool(self.store.config["mesh"].get("auto_self_heal", True)),
                "gateway_count": len(self.store.config.get("mesh_gateways", [])),
                "gateways": redact_gateway_list(self.store.config.get("mesh_gateways", [])),
                "pending_dids": [
                    d.did for d in self.mesh.devices_by_did.values() if d.saved and d.factory_reset_pending
                ],
                "history": list(self.self_healer.history),
            },
            "recent_events": list(self._recent_events),
        }
    async def batch_save_discovered(
        self,
        *,
        mesh_dids: list[str] | None = None,
        mibeacon_macs: list[str] | None = None,
    ) -> dict[str, Any]:
        """Save selected or all unsaved auto-discovered Mesh & passive BLE devices in one atomic pass."""
        want_mesh_dids = {str(x).strip() for x in mesh_dids if str(x).strip()} if mesh_dids is not None else None
        mesh_candidates = [
            dev
            for dev in list(self.mesh.devices_by_did.values())
            if not dev.saved
            and dev.pri_address > 0
            and not self.mesh.is_provisioner_address(dev.pri_address)
            and (want_mesh_dids is None or dev.did in want_mesh_dids)
        ]

        pool_snap = self.pool.snapshot()
        nearby_mb_list = list((pool_snap.get("nearby") or {}).get("mibeacon") or [])
        if self.local_ble is not None:
            nearby_mb_list = _merge_nearby_lists(nearby_mb_list, self.local_ble.get_nearby_mibeacon())
        nearby_by_mac: dict[str, dict[str, Any]] = {}
        for nb in nearby_mb_list:
            if isinstance(nb, dict):
                nmac = normalize_mac(str(nb.get("mac") or ""))
                if nmac:
                    nearby_by_mac[nmac] = nb

        saved_mb = self.store.mibeacon_keys_by_mac()
        target_mb_macs: list[str] = []
        seen_target_macs: set[str] = set()
        if mibeacon_macs is None:
            cand_macs = sorted(set(nearby_by_mac) | set(self._mb_readings) | set(self._mb_meta))
            for nmac in cand_macs:
                if nmac in saved_mb or nmac in seen_target_macs:
                    continue
                nb_row = nearby_by_mac.get(nmac) or {}
                meta_rec = self._mb_meta.get(nmac) or {}
                if bool(meta_rec.get("encrypted", nb_row.get("encrypted", False))):
                    continue
                seen_target_macs.add(nmac)
                target_mb_macs.append(nmac)
        else:
            for raw_m in mibeacon_macs:
                nmac = normalize_mac(str(raw_m or ""))
                if not nmac or nmac in saved_mb or nmac in seen_target_macs:
                    continue
                seen_target_macs.add(nmac)
                target_mb_macs.append(nmac)

        saved_mesh = 0
        saved_mibeacon = 0
        auto_assign = bool(self.store.config.get("mesh", {}).get("auto_assign_room", True))
        room_ctx = self._build_room_context(pool_snap) if auto_assign else None

        with self.store._lock:
            mesh_devs = [dict(d) for d in self.store.config["mesh"].get("devices", []) if isinstance(d, dict)]
            mb_devs = [dict(d) for d in self.store.config["mibeacon"].get("devices", []) if isinstance(d, dict)]

            existing_dids = {str(d.get("did") or "") for d in mesh_devs}
            existing_mesh_macs = {
                normalize_mac(str(d.get("mac") or "")) for d in mesh_devs if normalize_mac(str(d.get("mac") or ""))
            }
            used_spans: list[tuple[int, int]] = []
            for d in mesh_devs:
                dp = int(d.get("pri_address") or 0)
                if 1 <= dp <= 0x7FFF:
                    dn = _clamp_ele_num(d.get("ele_num"), 1)
                    used_spans.append((dp, dp + dn - 1))

            for dev in mesh_candidates:
                pri = int(dev.pri_address)
                ele_num = 1 if is_group_address(pri) else _clamp_ele_num(dev.ele_num, 1)
                mac = normalize_mac(dev.mac)
                if dev.did in existing_dids or (mac and mac in existing_mesh_macs):
                    continue
                if 1 <= pri <= 0x7FFF:
                    span_hi = pri + ele_num - 1
                    if span_hi > 0x7FFF or any(not (span_hi < u_lo or pri > u_hi) for u_lo, u_hi in used_spans):
                        continue
                    used_spans.append((pri, span_hi))
                dev_room = str(dev.room or "").strip()
                if not dev_room and room_ctx is not None and not is_group_address(pri):
                    pred_m = self._predict_room_with_ctx(
                        room_ctx,
                        did=dev.did,
                        mac=mac,
                        proxy_key=dev.last_proxy,
                        rssi=dev.last_rssi,
                    )
                    if pred_m is not None:
                        dev_room = pred_m[0]
                rec: dict[str, Any] = {
                    "did": dev.did,
                    "name": (dev.name or (f"Mesh {mac[-5:]}" if mac else f"Mesh 0x{pri:04X}")).strip()[:64],
                    "mac": mac,
                    "pdid": max(0, int(dev.pdid or 0)),
                    "model": str(dev.model or "").strip()[:64],
                    "urn": str(dev.urn or "").strip()[:128],
                    "pri_address": pri,
                    "ele_num": ele_num,
                    "mesh_type": max(0, int(dev.mesh_type or 0)),
                    "category": _norm_category(dev.category, "switch"),
                    "proto": _norm_proto(dev.proto, "auto"),
                    "dev_key": "",
                    "room": dev_room,
                }
                mesh_devs.append(rec)
                existing_dids.add(dev.did)
                if mac:
                    existing_mesh_macs.add(mac)
                saved_mesh += 1

            existing_mb_macs = {
                normalize_mac(str(d.get("mac") or "")) for d in mb_devs if normalize_mac(str(d.get("mac") or ""))
            }
            for nmac in target_mb_macs:
                if nmac in existing_mb_macs:
                    continue
                nb_row = nearby_by_mac.get(nmac) or {}
                meta_rec = self._mb_meta.get(nmac) or {}
                brand = str(meta_rec.get("brand") or "").strip()
                raw_name = str(meta_rec.get("name") or nb_row.get("local_name") or "").strip()
                if not raw_name:
                    raw_name = f"{brand} {nmac[-5:]}" if brand else f"MiBeacon {nmac[-5:]}"
                raw_model = str(meta_rec.get("model") or "").strip()
                mb_room = ""
                if room_ctx is not None:
                    pred_b = self._predict_room_with_ctx(
                        room_ctx,
                        did=f"ble_{nmac.replace(':', '').lower()}",
                        mac=nmac,
                        proxy_key=str(nb_row.get("proxy") or meta_rec.get("proxy") or ""),
                        rssi=nb_row.get("rssi") if isinstance(nb_row.get("rssi"), (int, float)) else meta_rec.get("rssi"),
                    )
                    if pred_b is not None:
                        mb_room = pred_b[0]
                mb_devs.append(
                    {
                        "mac": nmac,
                        "did": f"ble_{nmac.replace(':', '').lower()}",
                        "name": raw_name[:64],
                        "beaconkey": "",
                        "model": raw_model[:64],
                        "room": mb_room,
                    }
                )
                existing_mb_macs.add(nmac)
                saved_mibeacon += 1

            if saved_mesh > 0 or saved_mibeacon > 0:
                self.store.config["mesh"]["devices"] = mesh_devs
                self.store.config["mibeacon"]["devices"] = mb_devs
                self.store._mb_cache = None

        if saved_mesh > 0 or saved_mibeacon > 0:
            self.store.save(fsync=True)
            if saved_mesh > 0:
                self.reload_mesh_config(force_mqtt=True)
                self.pool.recheck_node_identity_matches()
            if saved_mibeacon > 0:
                self._republish_all_mqtt()
            self._log_event(
                "discover",
                f"批量接入保存完成：Mesh {saved_mesh} 台、BLE/MiBeacon {saved_mibeacon} 台",
            )

        return {
            "ok": True,
            "saved_mesh": saved_mesh,
            "saved_mibeacon": saved_mibeacon,
            "total_saved": saved_mesh + saved_mibeacon,
            "mesh_saved": saved_mesh,
            "mibeacon_saved": saved_mibeacon,
        }
    async def run_proxy_tx_test(
        self,
        *,
        proxy_key: str = "",
        target_did: str = "",
        timeout: float = 2.5,
    ) -> dict[str, Any]:
        """Run a live proxy TX & RF loopback diagnostic test via the ESPHome pool."""
        res = await self.pool.run_tx_self_test(
            proxy_key=proxy_key,
            target_did=target_did,
            timeout=timeout,
        )
        self._maybe_persist_mesh_state()
        return res
    def _finalize_healed_device(
        self,
        dev: MeshDevice,
        *,
        old_pri: int = 0,
        path: str = "mesh_rebind",
        gateway: str = "",
        proxy: str = "",
        removed_orphans: Any = (),
    ) -> None:
        for odid in removed_orphans or ():
            self.mqtt.unregister_mesh_device(str(odid))
        save_rec: dict[str, Any] = {
            "did": dev.did,
            "name": dev.name,
            "mac": dev.mac,
            "pri_address": dev.pri_address,
            "ele_num": dev.ele_num,
            "category": dev.category,
            "proto": dev.proto,
            "room": dev.room,
        }
        if dev.restore_prefs:
            save_rec["restore_prefs"] = dev.restore_prefs
        with contextlib.suppress(Exception):
            self.store.upsert_mesh_device(save_rec, fsync=False)
        self.mqtt.register_mesh_device(dev, force=True)
        self.pool.recheck_node_identity_matches()
        self.self_healer.reset_mac_backoff(dev.mac)
        self.self_healer.record_recovery(
            did=dev.did,
            mac=dev.mac,
            name=dev.name,
            path=path,
            gateway=gateway or proxy,
            old_pri=old_pri,
            new_pri=dev.pri_address,
        )
        addr_note = f"0x{old_pri:04X} -> 0x{dev.pri_address:04X}" if old_pri > 0 else f"0x{dev.pri_address:04X}"
        self._log_event("heal", f"设备重置后已自动接回原实体：{dev.name} ({dev.mac or dev.did}, {addr_note})")
        self._schedule_restore_switch_settings(dev.did, delay_s=0.8)
