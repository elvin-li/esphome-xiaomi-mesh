from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.app', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _BridgeAppSplitMixin3:
    __slots__ = ()

    def _record_passive_items(
        self,
        *,
        did: str,
        name: str,
        mac: str,
        model: str,
        brand: str = "",
        room: str = "",
        proxy_key: str,
        protocol: str,
        encrypted: bool = False,
        local_name: str = "",
        rssi: int = -75,
        now: float = 0.0,
        items: list[tuple[str, object, str, dict]],
    ) -> None:
        bucket = self._mb_readings.get(mac)
        if bucket is None:
            bucket = {}
            self._mb_readings[mac] = bucket
        self._mb_readings.move_to_end(mac)
        self._evict_passive_lru_if_needed(mac)

        meta_rec = self._update_mb_meta(
            mac,
            did=did,
            name=name,
            model=model,
            brand=brand,
            protocol=protocol,
            encrypted=encrypted,
            local_name=local_name,
            rssi=rssi,
            proxy=proxy_key,
            now=now or time.monotonic(),
        )
        key_specs: dict[str, tuple[str, Any]] = meta_rec.setdefault("key_specs", {})

        changed_parts: list[str] = []
        for key, val, comp, meta in items:
            prev_val = bucket.get(key, _MISSING)
            unchanged = (
                key != "action"
                and prev_val is not _MISSING
                and type(prev_val) is type(val)
                and prev_val == val
            )
            bucket[key] = val
            key_specs[key] = (comp, meta)
            self.mqtt.publish_mibeacon_reading(did, name, key, val, comp, meta, model=model, room=room)
            if not unchanged:
                changed_parts.append(f"{key}={val}")
        if changed_parts:
            self._log_event("mibeacon", f"{name} ({mac}) {protocol} {' '.join(changed_parts)} via {proxy_key}")
    def _on_mibeacon_adv(self, proxy_key: str, adv: ParsedBleAdv) -> None:
        now = time.monotonic()
        has_proxy_1828 = (0x1828 in adv.service_data_16) or (0x1828 in adv.service_uuids_16)
        if has_proxy_1828 and adv.mac:
            self.mesh.note_registered_seen(adv.mac, now=now)
        frame = (
            parse_mibeacon(adv.mibeacon_raw, rssi=adv.rssi, fallback_mac=adv.mac)
            if adv.mibeacon_raw is not None
            else None
        )
        fe95_prov = False
        if frame is not None:
            if frame.is_registered or frame.is_encrypted or (frame.is_mesh and frame.version == 5 and not frame.is_unprov and frame.mesh_ver > 0):
                fe95_prov = True
                self.mesh.note_registered_seen(frame.mac, now=now)
        if adv.is_sig_unprovisioned and adv.mac and not has_proxy_1828 and not fe95_prov:
            has_pb_gatt = (0x1827 in adv.service_data_16) or (0x1827 in adv.service_uuids_16)
            self._observe_known_device_reset(
                adv.mac,
                kind="sig_1827" if has_pb_gatt else "sig_2b",
                pb_gatt=has_pb_gatt,
                proxy_key=proxy_key,
            )
        if not adv.has_passive_ble:
            return

        if adv.mibeacon_raw is not None:
            if frame is not None:
                if frame.is_mesh and frame.is_unprov and not has_proxy_1828:
                    self._observe_known_device_reset(
                        frame.mac,
                        kind="xiaomi_fe95",
                        pb_gatt=False,
                        proxy_key=proxy_key,
                    )
                entry = self.store.mibeacon_entry_for_mac(frame.mac)
                known = entry[0] if entry is not None else None
                bkey = entry[1] if entry is not None else b""
                name = str(known.get("name")) if known else f"MiBeacon {frame.mac[-5:]}"
                did = str(known.get("did")) if known else f"ble_{frame.mac.replace(':', '').lower()}"
                model = str(known.get("model", "")) if known else f"pdid_{frame.pdid}"
                self._update_mb_meta(
                    frame.mac,
                    did=did,
                    name=name,
                    model=model,
                    brand="Xiaomi",
                    protocol="mibeacon",
                    encrypted=bool(frame.is_encrypted),
                    local_name=adv.local_name,
                    rssi=adv.rssi,
                    proxy=proxy_key,
                    now=now,
                )
                if frame.has_object and not ((frame.is_encrypted and not bkey) or (not frame.is_encrypted and bkey)):
                    strict_v4 = bool(frame.is_encrypted and frame.version >= 4)
                    peek_cnt = extract_mibeacon_frame_counter(frame)
                    if peek_cnt is not None and self._mb_counter.should_decrypt(
                        frame.mac, peek_cnt, now, strict_v4=strict_v4
                    ):
                        dec = decrypt_mibeacon(frame, bkey)
                        if dec is not None:
                            plaintext, full_cnt = dec
                            if self._mb_counter.commit(frame.mac, full_cnt, now, strict_v4=strict_v4):
                                items = decode_mibeacon_payload(plaintext, model=model)
                                if not items and plaintext:
                                    for obj in parse_mibeacon_objects(plaintext):
                                        self._log_event(
                                            "mibeacon",
                                            f"{name} ({frame.mac}) raw eid=0x{obj.eid:04X} data={obj.edata.hex()} via {proxy_key}",
                                        )
                                if items:
                                        known_room = str(known.get("room") or "") if known is not None else self._maybe_auto_discover_ble(
                                            mac=frame.mac,
                                            did=did,
                                            name=name,
                                            model=model,
                                            encrypted=bool(frame.is_encrypted),
                                            has_items=True,
                                            rssi=adv.rssi,
                                            proxy_key=proxy_key,
                                        )
                                        self._record_passive_items(
                                            did=did,
                                            name=name,
                                            mac=frame.mac,
                                            model=model,
                                            brand="Xiaomi",
                                            room=known_room,
                                            proxy_key=proxy_key,
                                            protocol="mibeacon",
                                            encrypted=bool(frame.is_encrypted),
                                            local_name=adv.local_name,
                                            rssi=adv.rssi,
                                            now=now,
                                            items=items,
                                        )

        if adv.passive_ble_raw is not None:
            norm_mac = normalize_mac(adv.mac)
            entry = self.store.mibeacon_entry_for_mac(norm_mac) if norm_mac else None
            known = entry[0] if entry is not None else None
            bkey = entry[1] if entry is not None else b""
            res = decode_multi_brand_passive_adv(adv, bindkey=bkey, counter_tracker=self._mb_counter, now=now)
            if res is None:
                return
            name = str(known.get("name")) if known else f"{res.brand} {res.mac[-5:]}"
            did = str(known.get("did")) if known else f"ble_{res.mac.replace(':', '').lower()}"
            model = str(known.get("model", "")) if known else res.model
            self._update_mb_meta(
                res.mac,
                did=did,
                name=name,
                model=model,
                brand=res.brand,
                protocol=res.protocol,
                encrypted=bool(res.encrypted),
                local_name=adv.local_name,
                rssi=adv.rssi,
                proxy=proxy_key,
                now=now,
            )
            if res.items:
                known_room = str(known.get("room") or "") if known is not None else self._maybe_auto_discover_ble(
                    mac=res.mac,
                    did=did,
                    name=name,
                    model=model,
                    encrypted=bool(res.encrypted),
                    has_items=True,
                    rssi=adv.rssi,
                    proxy_key=proxy_key,
                )
                self._record_passive_items(
                    did=did,
                    name=name,
                    mac=res.mac,
                    model=model,
                    brand=res.brand,
                    room=known_room,
                    proxy_key=proxy_key,
                    protocol=res.protocol,
                    encrypted=bool(res.encrypted),
                    local_name=adv.local_name,
                    rssi=adv.rssi,
                    now=now,
                    items=res.items,
                )
    async def start_cloud_qr(
        self,
        region: str = "cn",
        *,
        account_base: str | None = None,
        api_base: str | None = None,
        home_id: str | None = None,
    ) -> dict:
        """Start a one-time Mi Home QR login flow (tokens stay in RAM only)."""
        known_bindkeys: dict[str, str] = {}
        for mac, meta in self.store.mibeacon_keys_by_mac().items():
            bk = str(meta.get("beaconkey") or "")
            if bk:
                known_bindkeys[mac] = bk
                if meta.get("did"):
                    known_bindkeys[str(meta["did"])] = bk
        sess = await asyncio.to_thread(
            self.cloud_qr.start_session,
            region,
            account_base=account_base,
            api_base=api_base,
            home_id=home_id,
            known_bindkeys=known_bindkeys or None,
        )
        return {
            "flow_id": sess.flow_id,
            "region": sess.region,
            "qr_image_url": sess.qr_image_url,
            "qr_data_uri": sess.qr_data_uri,
            "login_url": sess.login_url,
        }
    async def poll_cloud_qr(self, flow_id: str, *, poll_timeout: float = 3.0) -> dict:
        """Poll Mi Home QR flow and import extracted Mesh keys & devices on confirmation."""
        res = await asyncio.to_thread(self.cloud_qr.poll_and_extract, flow_id, poll_timeout=poll_timeout)
        state = str(res.get("state") or "")
        if state != "done":
            return res

        bundle = dict(res["bundle"])
        # Preserve already-rotated controller unicast address if not at default 1
        cur_uni = int(self.store.config["mesh"].get("unicast_address", 1) or 1)
        if cur_uni != 1 and isinstance(bundle.get("mesh"), dict):
            bundle["mesh"] = {**bundle["mesh"], "unicast_address": cur_uni}

        self.store.import_bundle(bundle)
        if int(self.store.config["mesh"].get("unicast_address", 1) or 1) == 1:
            with contextlib.suppress(ValueError):
                self.store.rotate_controller_address(None, extra_used=set(self.mesh.addr_to_dev.keys()))
        self.reload_mesh_config(force_mqtt=True)
        self._ensure_self_heal_watchdog()
        summary = dict(res.get("summary") or {})
        if self.mesh.keys_ready and not summary.get("network_id"):
            summary["network_id"] = self.mesh.network_id.hex()
        nid_note = f"（NetworkID: {summary['network_id']}）" if summary.get("network_id") else ""
        self._log_event(
            "cloud",
            f"已通过米家扫码（{summary.get('region', 'cn')} 区）提取配置：Mesh 设备 {summary.get('mesh_devices', 0)} 台、"
            f"MiBeacon {summary.get('mibeacon_devices', 0)} 台{nid_note}",
        )
        return {"state": "done", "summary": summary}
    def _on_mqtt_command(self, did: str, siid: int, piid: int, value: object) -> None:
        if self._loop is None or not self._loop.is_running():
            return
        asyncio.run_coroutine_threadsafe(self.send_mesh_property(did, siid, piid, value), self._loop)
    async def async_send_group_command(
        self,
        group_addr: int | str,
        *,
        siid: int = 2,
        piid: int = 1,
        value: object = True,
        props: list[tuple[int, int, object]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_color: tuple[int, int, int] | list[int] | None = None,
    ) -> dict:
        """Send an unacknowledged `AppKey` Mesh group multicast command (`0xC000..0xFEFF`)."""
        addr = parse_address(group_addr)
        if not is_group_address(addr):
            raise ValueError(f"group_addr must be in 0xC000..0xFEFF, got 0x{addr:04X}")
        rgb_u32: int | None = None
        if rgb_color is not None:
            if not isinstance(rgb_color, (tuple, list)) or len(rgb_color) != 3:
                raise ValueError("rgb_color must be a 3-element [r, g, b] sequence")
            r_c, g_c, b_c = (max(0, min(255, int(c))) for c in rgb_color)
            rgb_u32 = ((r_c & 0xFF) << 16) | ((g_c & 0xFF) << 8) | (b_c & 0xFF)
        if not self.mesh.keys_ready:
            return {
                "sent": False,
                "bearer": "none",
                "detail": "Mesh 密钥尚未就绪，请先配置 NetKey / AppKey",
                "dst": f"0x{addr:04X}",
                "group_address": addr,
                "pdu_count": 0,
            }
        pdus = self.mesh.build_group_command_pdus(
            addr,
            siid=siid,
            piid=piid,
            value=value,
            props=props,
            onoff=onoff,
            brightness_pct=brightness_pct,
            color_temp_k=color_temp_k,
            rgb_u32=rgb_u32,
        )
        if not pdus:
            return {
                "sent": False,
                "bearer": "none",
                "detail": f"无法编码组控指令 (0x{addr:04X})",
                "dst": f"0x{addr:04X}",
                "group_address": addr,
                "pdu_count": 0,
            }

        grp_dev = next((d for d in self.mesh.devices_by_did.values() if d.pri_address == addr), None)
        sent, bearer, detail = await self._dispatch_mesh_pdus(
            pdus,
            target_did=grp_dev.did if grp_dev is not None else "",
            target_mac=grp_dev.mac if grp_dev is not None else "",
        )

        last_seq = max(1, (self.mesh.seq - 1) & 0xFFFFFF)
        if sent:
            self._maybe_persist_mesh_state()
            now_mono = time.monotonic()
            member_dids: set[str] = set()
            for dev in self.mesh.devices_by_did.values():
                if dev.pri_address == addr and dev.is_group and dev.member_dids:
                    member_dids.update(dev.member_dids)
            for dev in list(self.mesh.devices_by_did.values()):
                if dev.pri_address != addr and dev.did not in member_dids:
                    continue
                color_piid: int | None = None
                if rgb_u32 is not None and dev.spec is not None:
                    lspecs = light_specs_for_dev(dev)
                    for ls in lspecs:
                        if ls["siid"] == siid and ls.get("color_piid") is not None:
                            color_piid = int(ls["color_piid"])
                            break
                    if color_piid is None and lspecs and lspecs[0].get("color_piid") is not None:
                        color_piid = int(lspecs[0]["color_piid"])
                updates = self.mesh.apply_group_command_state(
                    dev,
                    now=now_mono,
                    siid=siid,
                    piid=piid,
                    value=value,
                    props=props,
                    onoff=onoff,
                    brightness_pct=brightness_pct,
                    color_temp_k=color_temp_k,
                    rgb_u32=rgb_u32,
                    color_piid=color_piid,
                )
                if dev.saved:
                    for u_siid, u_piid, u_val in updates:
                        self.mqtt.publish_mesh_state(dev, u_siid, u_piid, u_val)
            self._log_event(
                "tx",
                f"group 0x{addr:04X} [GROUP-UNACK] via {bearer} "
                f"(src=0x{self.mesh.unicast_address:04X} seq={last_seq}, {len(pdus)} PDU)",
            )
        else:
            self._log_event("tx_err", f"组控下发失败 0x{addr:04X}: {detail}")

        return {
            "sent": bool(sent),
            "bearer": bearer,
            "detail": detail,
            "proto": "GROUP-UNACK",
            "src": f"0x{self.mesh.unicast_address:04X}",
            "dst": f"0x{addr:04X}",
            "group_address": addr,
            "seq": last_seq,
            "pdu_count": len(pdus),
        }
    async def _send_pdus_any_bearer(
        self,
        pdus: list[bytes],
        *,
        target_did: str = "",
        target_mac: str = "",
        prefer_bearer: str = "",
        retry_attempt: int = 0,
    ) -> tuple[bool, str, str]:
        sent, bearer, detail = await self.pool.send_mesh_pdus_detailed(
            pdus,
            target_did=target_did,
            target_mac=target_mac,
            prefer_bearer=prefer_bearer,
            retry_attempt=retry_attempt,
        )
        if not sent and self.local_ble is not None and await self.local_ble.send_mesh_pdus(pdus):
            sent, bearer, detail = True, "local_ble", "Local Bleak GATT Proxy"
        return sent, bearer, detail
    async def _dispatch_mesh_pdus(
        self,
        pdus: list[bytes],
        *,
        target_did: str = "",
        target_mac: str = "",
        prefer_bearer: str = "",
        retry_attempt: int = 0,
    ) -> tuple[bool, str, str]:
        if "_send_pdus_any_bearer" in self.__dict__:
            try:
                return await self._send_pdus_any_bearer(
                    pdus,
                    target_did=target_did,
                    target_mac=target_mac,
                    prefer_bearer=prefer_bearer,
                    retry_attempt=retry_attempt,
                )
            except TypeError:
                try:
                    return await self._send_pdus_any_bearer(pdus, target_did=target_did, target_mac=target_mac)
                except TypeError:
                    return await self._send_pdus_any_bearer(pdus)
        return await self._send_pdus_any_bearer(
            pdus,
            target_did=target_did,
            target_mac=target_mac,
            prefer_bearer=prefer_bearer,
            retry_attempt=retry_attempt,
        )
