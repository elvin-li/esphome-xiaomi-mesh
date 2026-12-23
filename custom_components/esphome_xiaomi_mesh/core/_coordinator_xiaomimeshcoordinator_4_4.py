from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.coordinator', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _XiaomiMeshCoordinatorSplitMixin4:
    __slots__ = ()

    def _handle_mibeacon(
        self,
        mac: str,
        rssi: int,
        raw: bytes,
        now: float,
        *,
        update_nearby: bool = True,
        local_name: str = "",
        source: str = "",
    ) -> None:
        frame = parse_mibeacon(raw, rssi=rssi, fallback_mac=mac)
        if frame is None:
            return
        if frame.is_mesh and frame.is_registered:
            self.mesh.note_registered_seen(frame.mac, now=now)
        if frame.is_mesh and frame.is_unprov:
            self._observe_known_device_reset(frame.mac, kind="xiaomi_fe95", pb_gatt=False)
        if update_nearby:
            if frame.is_mesh and frame.is_unprov:
                prev_ux = self.nearby_unprov_xiaomi.get(frame.mac)
                if prev_ux is not None:
                    prev_ux["pdid"] = frame.pdid
                    prev_ux["rssi"] = rssi
                    prev_ux["mesh_ver"] = frame.mesh_ver
                    prev_ux["pb_type"] = frame.pb_type
                    if local_name:
                        prev_ux["local_name"] = local_name
                    prev_ux["last_seen"] = now
                    self.nearby_unprov_xiaomi.move_to_end(frame.mac)
                else:
                    put_lru(
                        self.nearby_unprov_xiaomi,
                        frame.mac,
                        {
                            "mac": frame.mac,
                            "pdid": frame.pdid,
                            "rssi": rssi,
                            "mesh_ver": frame.mesh_ver,
                            "pb_type": frame.pb_type,
                            "local_name": local_name,
                            "last_seen": now,
                        },
                        64,
                    )
            elif not frame.is_mesh:
                mb_sig = zlib.crc32(raw) & 0xFFFFFFFF
                prev_mb = self.nearby_mibeacon.get(frame.mac)
                if prev_mb is not None:
                    prev_mb["pdid"] = frame.pdid
                    prev_mb["rssi"] = rssi
                    prev_mb["encrypted"] = frame.is_encrypted
                    prev_mb["protocol"] = "mibeacon"
                    prev_mb["brand"] = prev_mb.get("brand") or "Xiaomi"
                    if local_name:
                        prev_mb["local_name"] = local_name
                    prev_mb["passive_sig"] = mb_sig
                    prev_mb["last_seen"] = now
                    self.nearby_mibeacon.move_to_end(frame.mac)
                else:
                    put_lru(
                        self.nearby_mibeacon,
                        frame.mac,
                        {
                            "mac": frame.mac,
                            "pdid": frame.pdid,
                            "rssi": rssi,
                            "encrypted": frame.is_encrypted,
                            "protocol": "mibeacon",
                            "brand": "Xiaomi",
                            "local_name": local_name,
                            "passive_sig": mb_sig,
                            "last_seen": now,
                        },
                        64,
                    )
        if not frame.has_object:
            return
        if frame.mac not in self._mibeacon_keys:
            if (
                not self.auto_discover_ble
                or frame.is_encrypted
                or rssi < -75
                or frame.mac in self.suppressed_mibeacon_macs
            ):
                return
            pre_cnt_auto = extract_mibeacon_frame_counter(frame)
            if pre_cnt_auto is None or not self._mibeacon_counters.should_decrypt(
                frame.mac, pre_cnt_auto, now, strict_v4=False
            ):
                return
            dec_auto = decrypt_mibeacon(frame, b"")
            if dec_auto is None:
                return
            plaintext_auto, full_cnt_auto = dec_auto
            if not self._mibeacon_counters.commit(frame.mac, full_cnt_auto, now, strict_v4=False):
                return
            items_auto: list[tuple[str, Any]] = []
            for obj in parse_mibeacon_objects(plaintext_auto):
                decoded = decode_mibeacon_eid(obj.eid, obj.edata)
                if decoded:
                    for key, val, _comp, _m in decoded:
                        items_auto.append((key, val))
            if not items_auto:
                return
            disp_name = local_name or f"MiBeacon {frame.mac[-5:]}"
            if self._auto_register_passive_ble(
                frame.mac,
                name=disp_name,
                model=f"pdid_{frame.pdid}" if frame.pdid else "",
                rssi=rssi,
            ):
                put_lru(self._mibeacon_last_cnt, frame.mac, full_cnt_auto, 512)
                self._record_passive_items(frame.mac, items_auto)
            return

        bkey = self._mibeacon_key_bytes.get(frame.mac, b"")
        if frame.is_encrypted and not bkey:
            return
        # Devices with a configured bindkey emit encrypted frames; reject matching plaintext spoofs
        if not frame.is_encrypted and bkey:
            return
        rt_muts: Any = ()
        rt_status = 0
        proxy_src = source or self.active_proxy_source or "ha_bluetooth"
        with contextlib.suppress(Exception):
            rt_status, rt_muts = self.runtime.ingest_ble_adv_with_status(
                proxy_src,
                frame.mac,
                int(rssi),
                0xFE95,
                bytes(raw),
                int(now * 1000.0),
            )
        if rt_muts:
            pre_cnt_rt = extract_mibeacon_frame_counter(frame)
            if pre_cnt_rt is not None:
                put_lru(self._mibeacon_last_cnt, frame.mac, pre_cnt_rt, 512)
            items_rt = [(str(m["key"]), m["value"]) for m in rt_muts]
            if items_rt:
                self._record_passive_items(frame.mac, items_rt)
            return
        if rt_status in (1, 2) or (rt_status == 3 and frame.mac in self._mibeacon_unhandled_eids):
            if rt_status in (2, 3):
                pre_cnt_rt = extract_mibeacon_frame_counter(frame)
                if pre_cnt_rt is not None:
                    put_lru(self._mibeacon_last_cnt, frame.mac, pre_cnt_rt, 512)
            return

        strict_v4 = frame.is_encrypted and frame.version >= 4
        pre_cnt = extract_mibeacon_frame_counter(frame)
        if pre_cnt is None or not self._mibeacon_counters.should_decrypt(
            frame.mac, pre_cnt, now, strict_v4=strict_v4
        ):
            return

        dec = decrypt_mibeacon(frame, bkey)
        if dec is None:
            return
        plaintext, full_cnt = dec
        if not self._mibeacon_counters.commit(frame.mac, full_cnt, now, strict_v4=strict_v4):
            return
        put_lru(self._mibeacon_last_cnt, frame.mac, full_cnt, 512)

        dev_model = str((self._mibeacon_keys.get(frame.mac) or {}).get("model") or "")
        items: list[tuple[str, Any]] = []
        for obj in parse_mibeacon_objects(plaintext):
            decoded = decode_mibeacon_eid(obj.eid, obj.edata, model=dev_model)
            if not decoded:
                eid_hex = f"0x{obj.eid:04X}"
                unhandled = self._mibeacon_unhandled_eids.get(frame.mac)
                if unhandled is None:
                    unhandled = {}
                put_lru(self._mibeacon_unhandled_eids, frame.mac, unhandled, 256)
                first_for_mac = eid_hex not in unhandled
                if eid_hex in unhandled or len(unhandled) < 16:
                    unhandled[eid_hex] = obj.edata[:8].hex()
                if first_for_mac:
                    _LOGGER.debug(
                        "Unhandled MiBeacon EID %s (len=%d) from ...%s",
                        eid_hex,
                        len(obj.edata),
                        frame.mac[-5:],
                    )
                continue
            for key, val, _comp, _m in decoded:
                items.append((key, val))
        if items:
            self._record_passive_items(frame.mac, items)
    def _record_passive_items(self, mac: str, items: Sequence[tuple[Any, ...]]) -> None:
        """Persist decoded passive BLE key-value items and notify listeners."""
        bucket = self.mibeacon_states.get(mac)
        if bucket is None:
            bucket = {}
        put_lru(self.mibeacon_states, mac, bucket, 512)

        prev_bucket_keys = set(bucket.keys())
        prev_seen = self.mibeacon_seen_keys.get(mac)
        changed = False
        actions: list[str] = []
        new_keys: set[str] = set()
        for entry in items:
            key, val = entry[0], entry[1]
            bucket[key] = val
            changed = True
            if key not in prev_bucket_keys or not prev_seen or key not in prev_seen:
                new_keys.add(key)
            if key == "action" and isinstance(val, str) and val:
                actions.append(val)
        if changed:
            if new_keys and mac in self._mibeacon_keys:
                mac_seen = self.mibeacon_seen_keys.setdefault(mac, set())
                before_len = len(mac_seen)
                mac_seen.update(new_keys)
                if len(mac_seen) != before_len:
                    self._runtime_dirty = True
                    self._schedule_runtime_save()
            self._notify_listeners(mac=mac, discover=bool(new_keys))
            if actions:
                for cb in list(self._mibeacon_action_listeners.get(mac, ())):
                    for act in actions:
                        try:
                            cb(act)
                        except Exception:
                            _LOGGER.exception("Error notifying MiBeacon button listener")
    @staticmethod
    def _passive_ble_sig(adv: ParsedBleAdv) -> int:
        crc = 0
        for uid16, payload in sorted(adv.service_data_16.items()):
            if uid16 == 0xFE95:
                continue
            crc = zlib.crc32(uid16.to_bytes(2, "little"), crc)
            crc = zlib.crc32(payload, crc)
        for cid, payload in sorted(adv.manufacturer_data.items()):
            crc = zlib.crc32(cid.to_bytes(2, "little"), crc)
            crc = zlib.crc32(payload, crc)
        return crc & 0xFFFFFFFF
    def _upsert_nearby_passive_ble(
        self,
        mac: str,
        *,
        rssi: int,
        now: float,
        local_name: str,
        brand: str,
        protocol: str,
        pdid: int,
        encrypted: bool,
        passive_sig: int,
    ) -> None:
        prev_mb = self.nearby_mibeacon.get(mac)
        if prev_mb is not None:
            prev_mb["pdid"] = pdid
            prev_mb["rssi"] = rssi
            prev_mb["encrypted"] = encrypted
            prev_mb["protocol"] = protocol
            prev_mb["brand"] = brand
            if local_name:
                prev_mb["local_name"] = local_name
            prev_mb["passive_sig"] = passive_sig
            prev_mb["last_seen"] = now
            self.nearby_mibeacon.move_to_end(mac)
            return
        put_lru(
            self.nearby_mibeacon,
            mac,
            {
                "mac": mac,
                "pdid": pdid,
                "rssi": rssi,
                "encrypted": encrypted,
                "protocol": protocol,
                "brand": brand,
                "local_name": local_name,
                "passive_sig": passive_sig,
                "last_seen": now,
            },
            64,
        )
    def _handle_passive_ble_adv(
        self,
        adv: ParsedBleAdv,
        now: float,
        *,
        update_nearby: bool = True,
    ) -> None:
        mac = adv.mac.upper()
        if not mac:
            return
        passive_sig = self._passive_ble_sig(adv)
        passive_raw = adv.passive_ble_raw
        proto_id = passive_raw[0] if passive_raw is not None else 0

        if mac not in self._mibeacon_keys:
            can_auto = (
                self.auto_discover_ble
                and adv.rssi >= -75
                and mac not in self.suppressed_mibeacon_macs
            )
            if not update_nearby and not can_auto:
                return
            prev_mb = self.nearby_mibeacon.get(mac)
            if not can_auto and prev_mb is not None and prev_mb.get("passive_sig") == passive_sig:
                prev_mb["rssi"] = adv.rssi
                if adv.local_name:
                    prev_mb["local_name"] = adv.local_name
                prev_mb["last_seen"] = now
                self.nearby_mibeacon.move_to_end(mac)
                return
            meta_res = decode_multi_brand_passive_adv(
                adv,
                bindkey=b"",
                counter_tracker=self._mibeacon_counters if can_auto else None,
                now=now,
            )
            if meta_res is None:
                return
            if update_nearby:
                self._upsert_nearby_passive_ble(
                    mac,
                    rssi=adv.rssi,
                    now=now,
                    local_name=adv.local_name,
                    brand=meta_res.brand,
                    protocol=meta_res.protocol,
                    pdid=proto_id,
                    encrypted=meta_res.encrypted,
                    passive_sig=passive_sig,
                )
            if can_auto and not meta_res.encrypted and meta_res.items:
                disp_name = adv.local_name or f"{meta_res.brand} {mac[-5:]}"
                if self._auto_register_passive_ble(
                    mac,
                    name=disp_name,
                    model=meta_res.model or meta_res.brand,
                    rssi=adv.rssi,
                ):
                    self._record_passive_items(meta_res.mac, meta_res.items)
            return

        bkey = self._mibeacon_key_bytes.get(mac, b"")
        res = decode_multi_brand_passive_adv(
            adv,
            bindkey=bkey,
            counter_tracker=self._mibeacon_counters,
            now=now,
        )
        if res is None:
            return
        if update_nearby:
            self._upsert_nearby_passive_ble(
                mac,
                rssi=adv.rssi,
                now=now,
                local_name=adv.local_name,
                brand=res.brand,
                protocol=res.protocol,
                pdid=proto_id,
                encrypted=res.encrypted,
                passive_sig=passive_sig,
            )
        if res.items:
            self._record_passive_items(res.mac, res.items)
    # ------------------------------------------------------------------
    # Direct ESPHome :6053 Pool Callbacks
    # ------------------------------------------------------------------

    @callback
    def _handle_pool_mesh_event(self, evt: dict) -> None:
        if not self._running:
            return
        self._dispatch_waiters(evt)
        self._schedule_pending_segment_acks()
        self._sync_repair_issues()
        kind = str(evt.get("kind") or "")
        if kind == "mesh_beacon":
            if self.mesh.iv_index != self._persisted_iv:
                self._sync_rust_runtime()
                self._schedule_runtime_save(force=True)
            return
        if kind == "unprov_sig":
            rmac = str(evt.get("mac") or "").strip().upper()
            if rmac:
                has_pb = bool(evt.get("pb_gatt", False))
                self._observe_known_device_reset(
                    rmac,
                    kind="sig_1827" if has_pb else "sig_2b",
                    pb_gatt=has_pb,
                )
            return
        if kind == "self_heal_rebind":
            reb_dev = self.mesh.devices_by_did.get(str(evt.get("did") or ""))
            if reb_dev is not None and reb_dev.saved:
                self._finalize_healed_device(
                    reb_dev,
                    old_pri=int(evt.get("old_pri") or 0),
                    path="node_identity",
                    removed_orphans=evt.get("removed_orphans") or (),
                )
            return
        ok, did, need_disc = self._apply_resolved_event_did_info(evt, time.monotonic())
        if ok and did:
            self._notify_listeners(did=did, discover=need_disc)
    @callback
    def _handle_pool_mibeacon(self, proxy_key: str, adv: Any) -> None:
        if not self._running:
            return
        self._sync_repair_issues()
        now = time.monotonic()
        if getattr(adv, "mibeacon_raw", None):
            self._handle_mibeacon(
                adv.mac,
                adv.rssi,
                bytes(adv.mibeacon_raw),
                now,
                update_nearby=False,
                local_name=getattr(adv, "local_name", "") or "",
                source=proxy_key,
            )
        if isinstance(adv, ParsedBleAdv):
            if adv.is_sig_unprovisioned and adv.mac:
                has_pb_gatt = (0x1827 in adv.service_data_16) or (0x1827 in adv.service_uuids_16)
                self._observe_known_device_reset(
                    adv.mac,
                    kind="sig_1827" if has_pb_gatt else "sig_2b",
                    pb_gatt=has_pb_gatt,
                )
            if adv.passive_ble_raw is not None:
                self._handle_passive_ble_adv(adv, now, update_nearby=False)
    @callback
    def _handle_pool_gatt_connected(self, sess: ActiveGattSession) -> None:
        if not self._running:
            return
        self._sync_repair_issues()
        if not self._has_ha_bleak_gatt():
            self.active_proxy_mac = sess.ble_mac
            self.active_proxy_source = "esphome_pool"
            pkey = str(sess.proxy_key)
            self._rust_gatt_proxies.add(pkey)
            with contextlib.suppress(Exception):
                self.runtime.set_proxy_gatt_state(pkey, True, False)
            self.last_gatt_error = ""
            self._schedule_runtime_save()
            self._notify_hub_listeners()
            if self._sync_task is None or self._sync_task.done():
                self._sync_task = self.hass.async_create_background_task(
                    self._async_initial_sync(),
                    name=f"esphome_xiaomi_mesh_sync_{self.entry.entry_id}",
                )
    @callback
    def _handle_pool_gatt_disconnected(self) -> None:
        if not self._running:
            return
        self._sync_repair_issues()
        cur_proxies = {str(p) for p in self.pool.connected_proxy_keys}
        if self.active_proxy_source == "ha_bluetooth" and self.active_proxy_mac:
            cur_proxies.add(self.active_proxy_mac)
        for pkey in list(self._rust_gatt_proxies - cur_proxies):
            with contextlib.suppress(Exception):
                self.runtime.set_proxy_gatt_state(pkey, False, False)
        self._rust_gatt_proxies = cur_proxies
        if self.active_proxy_source == "esphome_pool" and not self._has_ha_bleak_gatt():
            self.active_proxy_mac = ""
            self.active_proxy_source = ""
            self._wake_gatt_loop()
            self._notify_hub_listeners()
    # ------------------------------------------------------------------
    # GATT Proxy Management (HA Bleak + Pool)
    # ------------------------------------------------------------------

    def _select_ha_candidates(
        self,
        *,
        prefer_mac: str = "",
        ignore_backoff: bool = False,
    ) -> list[tuple[str, object, int]]:
        now = time.monotonic()
        self._prune_proxy_caches(now)
        fresh: list[tuple[str, object, int]] = []
        pref = prefer_mac.strip().upper()
        for mac, (dev, rssi, _ts) in list(self._proxy_candidates.items()):
            bo = self._cand_backoff.get(mac)
            if not ignore_backoff and bo is not None and bo[1] > now:
                continue
            fresh.append((mac, dev, rssi))
        fresh.sort(key=lambda item: (1 if (pref and item[0] == pref) else 0, item[2]), reverse=True)
        return fresh
    async def _restart_initial_sync(self) -> None:
        prev = self._sync_task
        if prev is not None and not prev.done():
            prev.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await prev
        self._sync_task = self.hass.async_create_background_task(
            self._async_initial_sync(),
            name=f"esphome_xiaomi_mesh_sync_{self.entry.entry_id}",
        )
