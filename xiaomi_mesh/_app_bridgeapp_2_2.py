from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.app', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _BridgeAppSplitMixin2:
    __slots__ = ()

    def _on_mesh_event(self, evt: dict) -> None:
        kind = str(evt.get("kind") or "")
        bearer = str(evt.get("bearer") or "mesh")
        proxy = str(evt.get("proxy") or evt.get("proxy_key") or "")
        if not proxy and bearer == "gatt_proxy":
            sess = self.pool.active_session
            if sess is not None:
                proxy = sess.proxy_key
        if proxy and not evt.get("proxy"):
            evt["proxy"] = proxy
        if proxy == "local_ble":
            waiters = getattr(self.pool, "_event_waiters", None)
            if waiters:
                w_src_val = evt.get("src")
                for waiter in list(waiters):
                    w_kind, w_src, fut = waiter
                    if fut.done():
                        waiters.discard(waiter)
                    elif (not w_kind or w_kind == kind) and (w_src == 0 or w_src == w_src_val):
                        fut.set_result(evt)
                        waiters.discard(waiter)
        if kind in ("mesh_beacon", "proxy_filter_status"):
            self._maybe_persist_mesh_state()
            self._log_event("mesh", f"{kind} via {proxy}: {evt}")
            return
        if kind.startswith("cfg_"):
            self._log_event("cfg", f"{kind} src=0x{int(evt.get('src', 0)):04X} status={evt.get('status', '')}")
            return
        if kind == "unprov_sig":
            rmac = str(evt.get("mac") or "").strip().upper()
            if rmac:
                has_pb = bool(evt.get("pb_gatt", False))
                self._observe_known_device_reset(
                    rmac,
                    kind="sig_1827" if has_pb else "sig_2b",
                    pb_gatt=has_pb,
                    proxy_key=proxy,
                )
            return
        if kind == "self_heal_rebind":
            reb_dev = self.mesh.devices_by_did.get(str(evt.get("did") or ""))
            if reb_dev is not None and reb_dev.saved:
                self._finalize_healed_device(
                    reb_dev,
                    old_pri=int(evt.get("old_pri") or 0),
                    path="node_identity",
                    proxy=proxy,
                    removed_orphans=evt.get("removed_orphans") or (),
                )
            return
        now = time.monotonic()
        src = evt.get("src")
        adv_mac = str(evt.get("adv_mac") or "").strip().upper()
        existed = src in self.mesh.addr_to_dev
        pending_mac_dev = self.mesh.devices_by_mac.get(adv_mac) if adv_mac else None
        was_addr_dev = self.mesh.addr_to_dev[src][0] if (isinstance(src, int) and src in self.mesh.addr_to_dev) else None
        was_pending_mac = bool(pending_mac_dev is not None and pending_mac_dev.pri_address == 0)
        was_reset_pending = bool(
            (pending_mac_dev is not None and pending_mac_dev.factory_reset_pending)
            or (was_addr_dev is not None and was_addr_dev.factory_reset_pending)
        )
        prev_mac_pri = pending_mac_dev.pri_address if pending_mac_dev is not None else 0
        prev_mac_ele = pending_mac_dev.ele_num if pending_mac_dev is not None else 0

        dev, props, ev_out, meta_changed, removed_orphans = self.mesh.resolve_decoded_event_with_meta(evt, now)
        if dev is None:
            return
        if dev.did in self._unreachable_dids:
            self._unreachable_dids.discard(dev.did)
            self.bump_rev()
        rebinds = self.mesh.pop_pending_rebinds()

        # Persist automatic MAC -> pri_address binding OR multi-gang lower-bound alignment for saved devices
        addr_aligned = bool(
            pending_mac_dev is dev
            and dev.saved
            and dev.pri_address > 0
            and (dev.pri_address != prev_mac_pri or dev.ele_num != prev_mac_ele)
        )
        if dev.saved and (rebinds or (was_reset_pending and not dev.factory_reset_pending)):
            reb_old_pri = int(rebinds[-1]["old_pri"]) if rebinds else prev_mac_pri
            self._finalize_healed_device(
                dev,
                old_pri=reb_old_pri,
                path="mesh_rebind" if rebinds else "mesh_rejoin",
                proxy=proxy,
                removed_orphans=removed_orphans,
            )
        elif (was_pending_mac or addr_aligned) and dev.saved and dev.pri_address > 0:
            try:
                self.store.upsert_mesh_device(
                    {
                        "did": dev.did,
                        "name": dev.name,
                        "mac": dev.mac,
                        "pri_address": dev.pri_address,
                        "ele_num": dev.ele_num,
                        "category": dev.category,
                        "proto": dev.proto,
                        "room": dev.room,
                    },
                    fsync=False,
                )
                self.mqtt.register_mesh_device(dev)
                if was_pending_mac:
                    self._log_event("bind", f"已自动将 MAC {dev.mac} 绑定到设备地址 0x{dev.pri_address:04X}")
                else:
                    self._log_event(
                        "bind",
                        f"已自动对齐多键开关地址：{dev.name} -> 0x{dev.pri_address:04X} ({dev.ele_num} 路)",
                    )
            except Exception as exc:
                _LOGGER.debug("auto-bind persist failed: %s", exc)
            self.pool.recheck_node_identity_matches()
        elif meta_changed and dev.saved:
            self.mqtt.register_mesh_device(dev, force=True)
        elif not existed:
            mac_txt = f" MAC={dev.mac}" if dev.mac else ""
            proto_txt = f", {dev.learned_proto.upper()}" if dev.learned_proto else ""
            self._log_event(
                "discover",
                f"自动发现同网设备{mac_txt} (0x{dev.pri_address:04X}, {dev.category}{proto_txt}) via {proxy} — 可一键保存",
            )
            self.pool.recheck_node_identity_matches()

        # Record hit when interactive Learn Mode is active
        if now < self._learn_until and isinstance(src, int):
            if kind == "light_hsl_status":
                inferred_cat = "rgb_light"
            elif kind in ("ctl_status", "ctl_temp_status"):
                inferred_cat = "cct_light"
            elif kind == "lightness_status":
                inferred_cat = "light"
            else:
                inferred_cat = dev.category or "switch"
            prop_txt = ", ".join(f"{p['siid']}:{p['piid']}={p['value']}" for p in props) if props else kind
            hit_siids = [int(p["siid"]) for p in props if int(p.get("piid", 0)) == 1]
            self._learn_hits.append(
                {
                    "ts": datetime.now().strftime("%H:%M:%S"),
                    "src": src,
                    "src_hex": f"0x{src:04X}",
                    "mac": adv_mac or dev.mac,
                    "kind": kind,
                    "category": inferred_cat,
                    "siids": hit_siids,
                    "summary": prop_txt,
                    "bearer": bearer,
                }
            )
            # If user explicitly clicked "按键绑定" for a specific MAC-only device, bind safely without hijacking!
            if self._learn_target_did:
                target = self.mesh.devices_by_did.get(self._learn_target_did)
                sug = self.learn_snapshot().get("suggested")
                hit_mac = adv_mac or dev.mac
                mac_compatible = bool(
                    target is not None
                    and (not target.mac or not hit_mac or target.mac == hit_mac)
                )
                if target is not None and sug is not None and mac_compatible:
                    try:
                        self.store.upsert_mesh_device(
                            {
                                "did": target.did,
                                "name": target.name,
                                "mac": target.mac or str(sug.get("mac") or ""),
                                "pri_address": int(sug["pri_address"]),
                                "ele_num": max(target.ele_num, int(sug["ele_num"])),
                                "category": target.category,
                                "proto": target.proto,
                            }
                        )
                        self.reload_mesh_config(force_mqtt=True)
                        self._log_event(
                            "bind",
                            f"按键绑定成功：{target.name} ({target.mac or target.did}) -> 0x{int(sug['pri_address']):04X}",
                        )
                        self._learn_target_did = ""
                    except Exception as exc:
                        _LOGGER.debug("learn target bind failed: %s", exc)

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
                self.pool.record_device_ack(
                    dev.did,
                    (time.monotonic() - tx_ts) * 1000.0,
                    proxy_key=tx_proxy,
                    bearer=tx_bearer,
                )
        else:
            self._cmd_verifier.observe_properties(dev.did, props)
        prop_parts: list[str] = []
        for prop in props:
            p_siid = int(prop["siid"])
            p_piid = int(prop["piid"])
            p_val = prop["value"]
            if dev.saved:
                self.mqtt.publish_mesh_state(dev, p_siid, p_piid, p_val)
            prop_parts.append(f"{p_siid}:{p_piid}={p_val}")
        if prop_parts:
            if dev.saved and maybe_update_restore_prefs(dev, self.self_healer):
                with contextlib.suppress(Exception):
                    self.store.upsert_mesh_device(
                        {
                            "did": dev.did,
                            "name": dev.name,
                            "mac": dev.mac,
                            "pri_address": dev.pri_address,
                            "restore_prefs": dev.restore_prefs,
                        },
                        fsync=False,
                    )
            if not dev.is_group and any(int(p.get("siid", 0)) == 2 and int(p.get("piid", 0)) == 1 for p in props):
                self._sync_group_state_from_member(dev.did, now)
            self._log_event(
                bearer,
                f"{dev.name} ({dev.mac or f'0x{dev.pri_address:04X}'}) {', '.join(prop_parts)} via {proxy}",
            )
        if ev_out is not None:
            ev_siid = int(ev_out["siid"])
            ev_eiid = int(ev_out["eiid"])
            ev_slug = str(ev_out.get("event_slug") or "")
            ev_label = str(ev_out.get("event_name") or "")
            ev_data_hex = str(ev_out.get("data_hex") or "")
            if dev.saved:
                self.mqtt.publish_mesh_event(
                    dev,
                    ev_siid,
                    ev_eiid,
                    ev_data_hex,
                    label=ev_label,
                    event_slug=ev_slug,
                )
            ev_desc = ev_label or f"{ev_siid}:{ev_eiid}"
            self._log_event(
                bearer,
                f"{dev.name} event {ev_desc}"
                + (f" ({ev_data_hex})" if ev_data_hex else "")
                + f" via {proxy}",
            )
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
                if grp.saved:
                    self.mqtt.publish_mesh_state(grp, 2, 1, any_on)
    def _evict_passive_lru_if_needed(self, exclude_mac: str) -> None:
        if len(self._mb_meta) <= 512 and len(self._mb_readings) <= 512:
            return
        for store_map in (self._mb_meta, self._mb_readings):
            if len(store_map) <= 512:
                continue
            for cand_mac in list(store_map.keys()):
                if len(store_map) <= 512:
                    break
                if cand_mac != exclude_mac and self.store.mibeacon_entry_for_mac(cand_mac) is None:
                    self._mb_meta.pop(cand_mac, None)
                    self._mb_readings.pop(cand_mac, None)
            while len(store_map) > 512:
                ev_mac, _ = store_map.popitem(last=False)
                self._mb_meta.pop(ev_mac, None)
                self._mb_readings.pop(ev_mac, None)
    def discard_mibeacon_state(self, mac: str) -> None:
        self._mb_readings.pop(mac, None)
        self._mb_meta.pop(mac, None)
        self._mb_counter.discard(mac)
    def _update_mb_meta(
        self,
        mac: str,
        *,
        did: str = "",
        name: str = "",
        model: str = "",
        brand: str = "",
        protocol: str = "",
        encrypted: bool | None = None,
        local_name: str = "",
        rssi: int | None = None,
        proxy: str = "",
        now: float = 0.0,
    ) -> dict[str, Any]:
        meta_rec = self._mb_meta.get(mac)
        if meta_rec is None:
            meta_rec = {}
            self._mb_meta[mac] = meta_rec
        self._mb_meta.move_to_end(mac)
        self._evict_passive_lru_if_needed(mac)
        if did:
            meta_rec["did"] = did
        if name:
            meta_rec["name"] = name
        if model:
            meta_rec["model"] = model
        if brand:
            meta_rec["brand"] = brand
        if protocol:
            meta_rec["protocol"] = protocol
        if encrypted is not None:
            meta_rec["encrypted"] = bool(encrypted)
        if local_name:
            meta_rec["local_name"] = local_name
        if isinstance(rssi, int):
            meta_rec["rssi"] = rssi
        if proxy:
            meta_rec["proxy"] = proxy
        if now > 0.0:
            meta_rec["last_seen"] = now
        return meta_rec
    def _build_room_context(
        self,
        pool_snap: dict | None = None,
    ) -> tuple[dict[str, str], dict[str, dict[str, float]], list[PeerRoomSample], list[str]]:
        """Collect proxy->room map, per-device proxy RSSI map, labeled peer samples, and known rooms."""
        snap = pool_snap if pool_snap is not None else self.pool.snapshot()
        proxies_list = snap.get("proxies") or []
        proxy_rooms: dict[str, str] = {}
        known_rooms: list[str] = []
        for p in self.store.config.get("proxies", []):
            if not isinstance(p, dict):
                continue
            r = str(p.get("room") or "").strip()
            if r:
                known_rooms.append(r)
                host = str(p.get("host") or "").strip()
                port = int(p.get("port") or 6053)
                if host:
                    proxy_rooms[f"{host}:{port}"] = r
        for p in proxies_list:
            if not isinstance(p, dict):
                continue
            pkey = str(p.get("key") or "")
            pr = str(p.get("room") or "").strip()
            if pkey and pr:
                proxy_rooms[pkey] = pr
                known_rooms.append(pr)

        raw_rssi = snap.get("device_rssi")
        dev_rssi: dict[str, dict[str, float]] = {}
        if isinstance(raw_rssi, dict):
            for k, pmap in raw_rssi.items():
                if not isinstance(pmap, dict):
                    continue
                scores: dict[str, float] = {}
                for pkey, sample in pmap.items():
                    if not isinstance(sample, dict):
                        continue
                    rv = sample.get("ema_rssi")
                    if not isinstance(rv, (int, float)):
                        rv = sample.get("last_rssi")
                    if isinstance(rv, (int, float)):
                        scores[str(pkey)] = float(rv)
                if scores:
                    dev_rssi[str(k)] = scores

        peers: list[PeerRoomSample] = []
        for dev in self.mesh.devices_by_did.values():
            if not dev.room:
                continue
            known_rooms.append(dev.room)
            combined: dict[str, float] = {}
            if dev.mac and dev.mac in dev_rssi:
                combined.update(dev_rssi[dev.mac])
            if dev.did in dev_rssi:
                combined.update(dev_rssi[dev.did])
            if dev.last_proxy and isinstance(dev.last_rssi, (int, float)):
                combined.setdefault(str(dev.last_proxy), float(dev.last_rssi))
            if combined:
                peers.append(PeerRoomSample(key=dev.mac or dev.did, room=dev.room, proxy_rssi=combined))

        for mb in self.store.config.get("mibeacon", {}).get("devices", []):
            if not isinstance(mb, dict):
                continue
            r = str(mb.get("room") or "").strip()
            if not r:
                continue
            known_rooms.append(r)
            mac = normalize_mac(str(mb.get("mac") or ""))
            did = str(mb.get("did") or (f"ble_{mac.replace(':', '').lower()}" if mac else ""))
            combined_mb: dict[str, float] = {}
            if mac and mac in dev_rssi:
                combined_mb.update(dev_rssi[mac])
            if did and did in dev_rssi:
                combined_mb.update(dev_rssi[did])
            meta_info = self._mb_meta.get(mac) or {}
            if meta_info.get("proxy") and isinstance(meta_info.get("rssi"), (int, float)):
                combined_mb.setdefault(str(meta_info["proxy"]), float(meta_info["rssi"]))
            if combined_mb:
                peers.append(PeerRoomSample(key=mac or did, room=r, proxy_rssi=combined_mb))

        for p in proxies_list:
            if not isinstance(p, dict):
                continue
            pkey = str(p.get("key") or "")
            if not pkey or pkey in proxy_rooms:
                continue
            aliases = [pkey, str(p.get("name") or ""), str(p.get("host") or "")]
            inferred_p = infer_proxy_room_from_peers(aliases, peers, known_rooms=known_rooms)
            if inferred_p is not None:
                proxy_rooms[pkey] = inferred_p[0]
                known_rooms.append(inferred_p[0])

        return proxy_rooms, dev_rssi, peers, known_rooms
    def _predict_room_with_ctx(
        self,
        ctx: tuple[dict[str, str], dict[str, dict[str, float]], list[PeerRoomSample], list[str]],
        *,
        did: str = "",
        mac: str = "",
        proxy_key: str = "",
        rssi: int | float | None = None,
    ) -> tuple[str, str] | None:
        proxy_rooms, dev_rssi, peers, known_rooms = ctx
        norm_mac = normalize_mac(mac) if mac else ""
        scores: dict[str, float] = {}
        if norm_mac and norm_mac in dev_rssi:
            scores.update(dev_rssi[norm_mac])
        if did and did in dev_rssi:
            scores.update(dev_rssi[did])
        if did and did in self.mesh.devices_by_did:
            dev = self.mesh.devices_by_did[did]
            if dev.mac and dev.mac in dev_rssi:
                scores.update(dev_rssi[dev.mac])
            if not scores and dev.last_proxy and isinstance(dev.last_rssi, (int, float)) and not isinstance(dev.last_rssi, bool):
                scores[str(dev.last_proxy)] = float(dev.last_rssi)
        if not scores and norm_mac and norm_mac in self._mb_meta:
            mrec = self._mb_meta[norm_mac]
            if mrec.get("proxy") and isinstance(mrec.get("rssi"), (int, float)) and not isinstance(mrec.get("rssi"), bool):
                scores[str(mrec["proxy"])] = float(mrec["rssi"])
        if proxy_key and isinstance(rssi, (int, float)) and not isinstance(rssi, bool):
            scores.setdefault(str(proxy_key), float(rssi))
        if not scores:
            return None
        return infer_nearest_room(
            target_key=norm_mac or did,
            proxy_scores=scores,
            proxy_rooms=proxy_rooms,
            peers=peers,
            known_rooms=known_rooms,
        )
    def predict_room_for(
        self,
        *,
        did: str = "",
        mac: str = "",
        proxy_key: str = "",
        rssi: int | float | None = None,
    ) -> tuple[str, str] | None:
        """Predict the nearest room `(room, reason)` for a device from ESPHome proxy RSSI & peers."""
        return self._predict_room_with_ctx(
            self._build_room_context(),
            did=did,
            mac=mac,
            proxy_key=proxy_key,
            rssi=rssi,
        )
    def auto_assign_rooms(self) -> int:
        """Infer and persist nearest rooms for saved Mesh & passive BLE devices lacking a room."""
        ctx = self._build_room_context()
        _, _, _, known_rooms = ctx
        assigned = 0
        mesh_updates: dict[str, str] = {}
        mb_updates: dict[str, str] = {}

        for dev in list(self.mesh.devices_by_did.values()):
            if not dev.saved or dev.room or dev.is_group or is_group_address(dev.pri_address):
                continue
            pred = self._predict_room_with_ctx(ctx, did=dev.did, mac=dev.mac)
            if pred is not None:
                room_name = canonicalize_room_name(pred[0], known_rooms) or pred[0]
                if room_name:
                    mesh_updates[dev.did] = room_name

        for mb in self.store.config.get("mibeacon", {}).get("devices", []):
            if not isinstance(mb, dict) or str(mb.get("room") or "").strip():
                continue
            nmac = normalize_mac(str(mb.get("mac") or ""))
            did = str(mb.get("did") or (f"ble_{nmac.replace(':', '').lower()}" if nmac else ""))
            pred = self._predict_room_with_ctx(ctx, did=did, mac=nmac)
            if pred is not None and nmac:
                room_name = canonicalize_room_name(pred[0], known_rooms) or pred[0]
                if room_name:
                    mb_updates[nmac] = room_name

        if not mesh_updates and not mb_updates:
            return 0

        with self.store._lock:
            for d in self.store.config.get("mesh", {}).get("devices", []):
                if not isinstance(d, dict):
                    continue
                did = str(d.get("did") or "")
                if did in mesh_updates and not str(d.get("room") or "").strip():
                    d["room"] = mesh_updates[did]
                    assigned += 1
            for d in self.store.config.get("mibeacon", {}).get("devices", []):
                if not isinstance(d, dict):
                    continue
                nmac = normalize_mac(str(d.get("mac") or ""))
                if nmac in mb_updates and not str(d.get("room") or "").strip():
                    d["room"] = mb_updates[nmac]
                    assigned += 1
            if assigned > 0:
                self.store._mb_cache = None
                self.store.save(fsync=True)

        if assigned > 0:
            for did, rname in mesh_updates.items():
                dev = self.mesh.devices_by_did.get(did)
                if dev is not None:
                    dev.room = rname
                    self.mqtt.register_mesh_device(dev, force=True)
            if mb_updates:
                self._republish_all_mqtt()
            self._log_event("discover", f"已为 {assigned} 台未分配房间设备自动匹配最近房间")
            self.bump_rev()
        return assigned
    def _maybe_auto_discover_ble(
        self,
        *,
        mac: str,
        did: str,
        name: str,
        model: str,
        encrypted: bool,
        has_items: bool,
        rssi: int,
        proxy_key: str,
    ) -> str:
        """Auto-save an unencrypted passive BLE sensor when `auto_discover_ble` is enabled."""
        if encrypted or not has_items or rssi < -75:
            return ""
        mb_cfg = self.store.config.get("mibeacon", {})
        if not bool(mb_cfg.get("auto_discover_ble", False)):
            return ""
        nmac = normalize_mac(mac)
        if not nmac:
            return ""
        if nmac in self.store.suppressed_mibeacon_macs() or self.store.mibeacon_entry_for_mac(nmac) is not None:
            return ""
        pred_room = ""
        if bool(self.store.config.get("mesh", {}).get("auto_assign_room", True)):
            pred = self.predict_room_for(did=did, mac=nmac, proxy_key=proxy_key, rssi=rssi)
            if pred is not None:
                pred_room = pred[0]
        self.store.upsert_mibeacon_device(
            nmac,
            name=name[:64],
            model=model[:64],
            room=pred_room,
        )
        room_note = f" -> 房间 {pred_room}" if pred_room else ""
        self._log_event("discover", f"自动免密发现并加入 BLE 传感器: {name} ({nmac}) via {proxy_key}{room_note}")
        self.bump_rev()
        return pred_room
