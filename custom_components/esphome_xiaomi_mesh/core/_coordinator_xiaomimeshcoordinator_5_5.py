from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.coordinator', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _XiaomiMeshCoordinatorSplitMixin5:
    __slots__ = ()

    async def _connect_ha_bleak_candidate(self, mac: str, fallback_dev: object, rssi: int) -> bool:
        async with self._gatt_conn_lock:
            if self._has_ha_bleak_gatt():
                return True
            fresh_dev = self._bt_ble_device_from_address(mac, connectable=True)
            if fresh_dev is None and self._proxy_connectable.get(mac):
                fresh_dev = fallback_dev
            if fresh_dev is None:
                self.last_gatt_error = (
                    f"{mac}: no connectable HA Bluetooth proxy "
                    "(enable bluetooth_proxy active: true or configure a direct :6053 proxy)"
                )
                return False

            client = None
            connected = False
            try:
                sar = ProxySarAssembler()
                loop = self.hass.loop
                setup_done = False
                aborted = False

                def _on_disc(cl) -> None:
                    nonlocal aborted
                    aborted = True

                    def _clear() -> None:
                        if self._client is cl:
                            disc_mac = self.active_proxy_mac if self.active_proxy_source == "ha_bluetooth" else ""
                            self._client = None
                            if self.active_proxy_source == "ha_bluetooth":
                                sess = self.pool.active_session
                                if sess is not None and self.pool.has_active_gatt:
                                    self.active_proxy_mac = sess.ble_mac
                                    self.active_proxy_source = "esphome_pool"
                                else:
                                    self.active_proxy_mac = ""
                                    self.active_proxy_source = ""
                            self._mark_rust_proxy_disconnected(disc_mac)
                            self._wake_gatt_loop()
                            self._notify_hub_listeners()

                    if not loop.is_closed():
                        with contextlib.suppress(RuntimeError):
                            loop.call_soon_threadsafe(_clear)

                client = await bleak_retry_connector.establish_connection(
                    _BleakClientCls,
                    fresh_dev,
                    f"xiaomi_mesh_{mac}",
                    disconnected_callback=_on_disc,
                )
                connected = True

                def _on_notify(_sender, data: bytearray) -> None:
                    if aborted or not self._running or loop.is_closed():
                        return
                    if setup_done and self._client is not client:
                        return
                    with contextlib.suppress(RuntimeError):
                        loop.call_soon_threadsafe(self._process_gatt_chunk, sar, bytes(data))

                await asyncio.wait_for(
                    client.start_notify(GATT_PROXY_DATA_OUT_UUID, _on_notify),
                    timeout=_GATT_WRITE_TIMEOUT_S,
                )

                # Explicit 0x2902 CCCD descriptor write for ESPHome/BlueZ interoperability
                services = getattr(client, "services", None)
                if services is not None:
                    for svc in services:
                        for ch in getattr(svc, "characteristics", ()) or ():
                            if str(getattr(ch, "uuid", "")).lower() == GATT_PROXY_DATA_OUT_UUID:
                                for desc in getattr(ch, "descriptors", ()) or ():
                                    if str(getattr(desc, "uuid", "")).lower().startswith("00002902"):
                                        with contextlib.suppress(Exception):
                                            await asyncio.wait_for(
                                                client.write_gatt_descriptor(desc.handle, b"\x01\x00"),
                                                timeout=4.0,
                                            )

                mtu = int(getattr(client, "mtu_size", 23) or 23)
                filter_pdu = self.mesh.build_proxy_set_filter_type_pdu(PROXY_FILTER_BLACKLIST)
                if filter_pdu:
                    async with self._tx_lock:
                        try:
                            await asyncio.wait_for(
                                client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, filter_pdu, response=False),
                                timeout=_GATT_WRITE_TIMEOUT_S,
                            )
                        except Exception as exc:
                            _LOGGER.debug(
                                "Proxy Config Blacklist filter write ignored on %s: %s",
                                mac,
                                exc,
                            )

                self._client = client
                setup_done = True
                self.active_proxy_mac = mac
                self.active_proxy_source = "ha_bluetooth"
                self._rust_gatt_proxies.add(mac)
                with contextlib.suppress(Exception):
                    self.runtime.set_proxy_gatt_state(mac, True, False)
                self._ha_gatt_connected_at = time.monotonic()
                self._ha_gatt_rssi = int(rssi)
                self._ha_gatt_last_tx_at = 0.0
                self.last_gatt_error = ""
                self._cand_backoff.pop(mac, None)
                self._schedule_runtime_save()
                _LOGGER.info(
                    "Connected to Xiaomi Mesh GATT Proxy %s via HA Bluetooth (RSSI %d dBm, MTU %d)",
                    mac,
                    rssi,
                    mtu,
                )
                self._notify_hub_listeners()
                await self._restart_initial_sync()
                return True
            except asyncio.CancelledError:
                aborted = True
                if connected and client is not None:
                    with contextlib.suppress(BaseException):
                        await finish_cleanup(self._safe_disconnect_client(client), grace=_DISCONNECT_TIMEOUT_S)
                raise
            except Exception as exc:
                aborted = True
                self.last_gatt_error = f"{mac}: {exc}"
                _LOGGER.debug("Xiaomi Mesh GATT Proxy connect to %s failed: %s", mac, exc)
                self._record_cand_failure(mac)
                if self._client is client:
                    self._client = None
                if connected and client is not None:
                    await self._safe_disconnect_client(client)
                return False
    async def _gatt_loop(self) -> None:
        wake = self._gatt_wake
        last_prune = time.monotonic()
        no_cands = False
        while self._running:
            try:
                is_connected = self._has_any_gatt()
                wait_s = 45.0 if is_connected else (18.0 if no_cands else 2.0)
                if wake is not None:
                    wake.clear()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(wake.wait(), timeout=wait_s)
                else:
                    await asyncio.sleep(wait_s)
            except asyncio.CancelledError:
                return
            if not self._running:
                return
            self._sync_repair_issues()
            if not self.mesh.keys_ready or self._provisioning:
                continue

            now = time.monotonic()
            if (now - last_prune) >= 30.0:
                self._prune_proxy_caches(now)
                last_prune = now

            # While GATT is connected, skip HA Bluetooth full discovery scans and ECB loops
            if self._has_ha_bleak_gatt():
                if (
                    not self._tx_lock.locked()
                    and (now - self._ha_gatt_connected_at) >= 45.0
                    and (self._ha_gatt_last_tx_at <= 0.0 or (now - self._ha_gatt_last_tx_at) >= 10.0)
                ):
                    self._refresh_bt_discovered(include_raw=False)
                    self._recheck_node_identity_matches()
                    roam_cands = self._select_ha_candidates(ignore_backoff=False)
                    if (
                        roam_cands
                        and roam_cands[0][0] != self.active_proxy_mac
                        and roam_cands[0][2] >= (self._ha_gatt_rssi + 8)
                    ):
                        old_client = self._client
                        old_mac = self.active_proxy_mac
                        self._client = None
                        self.active_proxy_mac = ""
                        self.active_proxy_source = ""
                        self._mark_rust_proxy_disconnected(old_mac)
                        if old_client is not None:
                            await self._safe_disconnect_client(old_client)
                        try:
                            await asyncio.wait_for(
                                self._connect_ha_bleak_candidate(*roam_cands[0]), timeout=15.0
                            )
                        except asyncio.CancelledError:
                            return
                        except TimeoutError:
                            self._record_cand_failure(roam_cands[0][0])
                no_cands = False
                continue
            if self.pool.has_active_gatt and self.pool.active_session is not None:
                self.active_proxy_mac = self.pool.active_session.ble_mac
                self.active_proxy_source = "esphome_pool"
                no_cands = False
                continue

            if self.active_proxy_source == "ha_bluetooth":
                self.active_proxy_mac = ""
                self.active_proxy_source = ""

            # Refresh HA Bluetooth candidates only while disconnected
            self._refresh_bt_discovered(include_raw=False)
            self._recheck_node_identity_matches()

            cands = self._select_ha_candidates(ignore_backoff=False)
            if not cands:
                no_cands = True
                continue
            no_cands = False
            mac, ble_dev, rssi = cands[0]
            try:
                ok = await asyncio.wait_for(self._connect_ha_bleak_candidate(mac, ble_dev, rssi), timeout=15.0)
            except asyncio.CancelledError:
                return
            except TimeoutError:
                self._record_cand_failure(mac)
                ok = False
            if not ok:
                await asyncio.sleep(1.5)
    async def async_ensure_gatt_connected(
        self,
        timeout: float = 8.0,
        *,
        prefer_mac: str = "",
        fail_fast_if_empty: bool = False,
    ) -> bool:
        """Establish an active `0x1828` GATT Proxy connection strictly bounded by `timeout`."""
        if not self.mesh.keys_ready:
            return False
        if self._has_any_gatt():
            return True

        deadline = time.monotonic() + max(1.0, float(timeout))
        self._refresh_bt_discovered(include_raw=False)
        self._recheck_node_identity_matches()

        cands = self._select_ha_candidates(prefer_mac=prefer_mac, ignore_backoff=False)
        if not cands:
            cands = self._select_ha_candidates(prefer_mac=prefer_mac, ignore_backoff=True)
        for mac, ble_dev, rssi in cands[:2]:
            rem = deadline - time.monotonic()
            if rem <= 0.25:
                break
            try:
                if await asyncio.wait_for(self._connect_ha_bleak_candidate(mac, ble_dev, rssi), timeout=rem):
                    return True
            except TimeoutError:
                self.last_gatt_error = f"{mac}: GATT connect timed out"
                self._record_cand_failure(mac)

        rem = deadline - time.monotonic()
        if self.pool.running and rem > 0.25:
            return await self.pool.wait_for_gatt_ready(
                timeout=rem, prefer_mac=prefer_mac, fail_fast_if_empty=fail_fast_if_empty
            )
        return self._has_any_gatt()
    async def _async_initial_sync(self) -> None:
        try:
            await asyncio.sleep(0.5)
            for did in list(self.mesh.devices_by_did.keys()):
                if not self._running or not self._has_any_gatt():
                    break
                dev = self.mesh.devices_by_did.get(did)
                if dev is None or not self.is_device_exposed(dev) or dev.pri_address <= 0 or dev.is_group:
                    continue
                await self.async_query_device_state(did)
                await asyncio.sleep(0.15)
        except asyncio.CancelledError:
            return
    def _dispatch_waiters(self, evt: dict) -> None:
        if not self._event_waiters:
            return
        kind = str(evt.get("kind") or "")
        src = evt.get("src")
        rem: list[tuple[str, int, asyncio.Future[dict]]] = []
        for w_kind, w_src, fut in self._event_waiters:
            if fut.done():
                continue
            if w_kind == kind and (w_src == 0 or w_src == src):
                fut.set_result(evt)
            else:
                rem.append((w_kind, w_src, fut))
        self._event_waiters = rem
    @callback
    def _schedule_pending_segment_acks(self) -> None:
        if not self._running or not self._has_any_gatt():
            return
        acks = self.mesh.pop_pending_segment_acks()
        if not acks:
            return
        self._spawn_bg_task(
            self._async_send_segment_acks(acks),
            name=f"esphome_xiaomi_mesh_seg_ack_{self.entry.entry_id}",
        )
    async def _async_send_segment_acks(self, ack_pdus: list[bytes]) -> None:
        if not ack_pdus:
            return
        if self._has_ha_bleak_gatt():
            async with self._tx_lock:
                client = self._client
                if client is not None and getattr(client, "is_connected", False):
                    try:
                        mtu = int(getattr(client, "mtu_size", 23) or 23)
                        chunks = [
                            chunk
                            for ack_pdu in ack_pdus
                            for chunk in sar_encode(PROXY_MSG_NETWORK, ack_pdu, mtu=mtu)
                        ]
                        for idx, chunk in enumerate(chunks):
                            if idx > 0:
                                await asyncio.sleep(0.012)
                            await asyncio.wait_for(
                                client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False),
                                timeout=_GATT_WRITE_TIMEOUT_S,
                            )
                        self._schedule_runtime_save()
                        return
                    except Exception as exc:
                        _LOGGER.debug("Best-effort HA Bleak Segment Ack TX failed: %s", exc)
                        return
        if self.pool.running and self.pool.has_active_gatt:
            with contextlib.suppress(Exception):
                await self.pool.send_mesh_pdus_detailed(ack_pdus, prefer_adv_fallback=False)
                self._schedule_runtime_save()
    @callback
    def _process_gatt_chunk(self, sar: ProxySarAssembler, data: bytes) -> None:
        if not self._running:
            return
        assembled = sar.feed(data)
        if assembled is None:
            return
        mtype, payload = assembled
        changed_dids: dict[str, bool] = {}
        now = time.monotonic()
        for evt in self.mesh.ingest_proxy_pdu(mtype, payload):
            kind = str(evt.get("kind") or "")
            self._dispatch_waiters(evt)
            if kind == "mesh_beacon":
                if self.mesh.iv_index != self._persisted_iv:
                    self._sync_rust_runtime()
                    self._schedule_runtime_save(force=True)
                continue
            evt.setdefault("bearer", "ha_gatt_proxy")
            evt.setdefault("proxy", self.active_proxy_mac or "ha_bluetooth")
            ok, did, need_disc = self._apply_resolved_event_did_info(evt, now)
            if ok and did:
                changed_dids[did] = changed_dids.get(did, False) or need_disc
        self._schedule_pending_segment_acks()
        for did, need_disc in changed_dids.items():
            self._notify_listeners(did=did, discover=need_disc)
    async def _wait_mesh_event(self, kind: str, src: int = 0, timeout: float = 4.0) -> dict | None:
        fut: asyncio.Future[dict] = self.hass.loop.create_future()
        waiter = (kind, int(src), fut)
        self._event_waiters.append(waiter)
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            return None
        finally:
            if waiter in self._event_waiters:
                self._event_waiters.remove(waiter)
    async def _send_raw_mesh_pdus(self, pdus: list[bytes]) -> bool:
        if not pdus or not self._has_ha_bleak_gatt():
            return False
        async with self._tx_lock:
            client = self._client
            if client is None or not getattr(client, "is_connected", False):
                return False
            try:
                self._ha_gatt_last_tx_at = time.monotonic()
                mtu = int(getattr(client, "mtu_size", 23) or 23)
                chunks = [
                    chunk
                    for net_pdu in pdus
                    for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=mtu)
                ]
                for idx, chunk in enumerate(chunks):
                    if idx > 0:
                        await asyncio.sleep(0.012)
                    await asyncio.wait_for(
                        client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False),
                        timeout=_GATT_WRITE_TIMEOUT_S,
                    )
                self._ha_gatt_last_tx_at = time.monotonic()
                self._schedule_runtime_save()
                return True
            except Exception as exc:
                self.last_gatt_error = f"GATT 写入失败: {exc}"
                _LOGGER.warning("Failed writing Mesh GATT Proxy command: %s", exc)
                if self._client is client:
                    mac = self.active_proxy_mac
                    self._client = None
                    if self.active_proxy_source == "ha_bluetooth":
                        self.active_proxy_mac = ""
                        self.active_proxy_source = ""
                    self._mark_rust_proxy_disconnected(mac)
                    if mac:
                        self._record_cand_failure(mac)
                    self._wake_gatt_loop()
                    self._notify_hub_listeners()
                await self._safe_disconnect_client(client)
                return False
    def _record_ack_latency(
        self,
        did: str,
        latency_ms: float,
        *,
        bearer: str = "",
        proxy_key: str = "",
    ) -> None:
        if not math.isfinite(latency_ms):
            return
        val = max(1.0, min(15000.0, float(latency_ms)))
        self.avg_ack_ms = val if self.avg_ack_ms is None else round(0.25 * val + 0.75 * self.avg_ack_ms, 1)
        if bearer == "ha_esphome_adv_0x2a" and proxy_key:
            st = self._ha_adv_health.setdefault(proxy_key, {"ok": 0.0, "err": 0.0})
            prev_ema = st.get("ema_ack_ms")
            st["ema_ack_ms"] = val if prev_ema is None else (0.25 * val + 0.75 * prev_ema)
        elif self.pool is not None:
            self.pool.record_device_ack(did, val, proxy_key=proxy_key, bearer=bearer)
    async def _send_any_mesh_pdus_targeted(
        self,
        pdus: list[bytes],
        *,
        prefer_mac: str = "",
        target_did: str = "",
        allow_on_demand: bool = True,
        prefer_bearer: str = "",
        retry_attempt: int = 0,
    ) -> tuple[bool, str]:
        if "_send_any_mesh_pdus" in self.__dict__:
            try:
                return await self._send_any_mesh_pdus(
                    pdus,
                    prefer_mac=prefer_mac,
                    allow_on_demand=allow_on_demand,
                    prefer_bearer=prefer_bearer,
                    retry_attempt=retry_attempt,
                )
            except TypeError:
                return await self._send_any_mesh_pdus(
                    pdus,
                    prefer_mac=prefer_mac,
                    allow_on_demand=allow_on_demand,
                )
        return await self._send_any_mesh_pdus_impl(
            pdus,
            prefer_mac=prefer_mac,
            target_did=target_did,
            allow_on_demand=allow_on_demand,
            prefer_bearer=prefer_bearer,
            retry_attempt=retry_attempt,
        )
    async def _send_any_mesh_pdus_impl(
        self,
        pdus: list[bytes],
        *,
        prefer_mac: str = "",
        target_did: str = "",
        allow_on_demand: bool = True,
        prefer_bearer: str = "",
        retry_attempt: int = 0,
    ) -> tuple[bool, str]:
        if not pdus:
            return False, "无法构造加密 Mesh 指令包（请检查 NetKey/AppKey 与设备地址）"

        def _record_tx_meta(bearer: str, proxy_key: str = "") -> None:
            if target_did:
                put_lru(self._last_tx_meta, target_did, (time.monotonic(), bearer, proxy_key), 256)

        exclude_ha_svc = ""
        if retry_attempt > 0 and target_did:
            prev_meta = self._last_tx_meta.get(target_did)
            if prev_meta is not None and prev_meta[1] == "ha_esphome_adv_0x2a":
                exclude_ha_svc = prev_meta[2]

        async def _try_adv_fast() -> tuple[bool, str] | None:
            if self.pool.running and self.pool.has_adv_tx:
                ok, _bearer, detail = await self.pool.send_mesh_pdus_detailed(
                    pdus,
                    prefer_adv_fallback=True,
                    target_did=target_did,
                    target_mac=prefer_mac,
                    prefer_bearer="adv_0x2a",
                    retry_attempt=retry_attempt,
                )
                if ok:
                    self._schedule_runtime_save()
                    _record_tx_meta("adv_0x2a", "")
                    return True, detail
            ok_ha, winner_svc = await self._send_via_ha_esphome_adv_service_detailed(
                pdus,
                target_did=target_did,
                target_mac=prefer_mac,
                exclude_svc=exclude_ha_svc,
            )
            if ok_ha:
                _record_tx_meta("ha_esphome_adv_0x2a", winner_svc)
                return True, f"ha_esphome_adv_0x2a({winner_svc})"
            return None

        # 1. Existing GATT Proxy sessions (unless retrying explicitly via 0x2A ADV-TX)
        if prefer_bearer != "adv_0x2a":
            if await self._send_raw_mesh_pdus(pdus):
                _record_tx_meta("ha_gatt_proxy", self.active_proxy_mac)
                return True, "ha_gatt_proxy"
            if self.pool.running and self.pool.has_active_gatt:
                ok, _bearer, detail = await self.pool.send_mesh_pdus_detailed(
                    pdus,
                    prefer_adv_fallback=False,
                    target_did=target_did,
                    target_mac=prefer_mac,
                    retry_attempt=retry_attempt,
                )
                if ok:
                    self._schedule_runtime_save()
                    _record_tx_meta("gatt_proxy", "")
                    return True, detail

        # 2. Zero-stall 0x2A fast path when no active GATT link exists (or explicit 0x2A retry)
        tried_adv = False
        if prefer_bearer == "adv_0x2a" or (not self._has_any_gatt() and self.has_adv_tx_ready):
            tried_adv = True
            adv_res = await _try_adv_fast()
            if adv_res is not None:
                return adv_res

        # 3. On-demand GATT Proxy connection (fail fast when neither HA nor pool has 0x1828 candidates)
        if allow_on_demand and await self.async_ensure_gatt_connected(
            timeout=8.0, prefer_mac=prefer_mac, fail_fast_if_empty=True
        ):
            if await self._send_raw_mesh_pdus(pdus):
                _record_tx_meta("ha_gatt_proxy", self.active_proxy_mac)
                return True, "ha_gatt_proxy"
            if self.pool.running:
                ok, _bearer, detail = await self.pool.send_mesh_pdus_detailed(
                    pdus,
                    prefer_adv_fallback=False,
                    target_did=target_did,
                    target_mac=prefer_mac,
                    retry_attempt=retry_attempt,
                )
                if ok:
                    self._schedule_runtime_save()
                    _record_tx_meta("gatt_proxy", "")
                    return True, detail

        # 4. Final 0x2A ADV-Bearer TX fallback (when active GATT dropped and wasn't retried yet)
        if not tried_adv:
            adv_res = await _try_adv_fast()
            if adv_res is not None:
                return adv_res

        # 5. Build clear diagnostic reason for UI notification
        reasons: list[str] = ["no active Mesh GATT Proxy connection"]
        if not self._proxy_candidates and self.pool.candidate_count == 0:
            own_nid = self.mesh.network_id.hex() if self.mesh.keys_ready else "unset"
            mismatched, own_mismatched, own_labels = self.mismatched_network_details()
            has_decrypted_adv = self.mesh.rx_adv_decrypted > 0 or (
                self.mesh.rx_adv_pdus > 0
                and self.mesh.rx_adv_unmatched == 0
                and self.mesh.rx_adv_foreign_nid == 0
                and self.mesh.rx_adv_mic_failed == 0
            )
            if own_mismatched:
                reasons.append(
                    f"own device 0x1828 NetworkID mismatch (device {', '.join(own_labels[:2])} vs configured {own_nid}) "
                    "— re-scan with the Mi Home owner account or import this home's real NetKey/AppKey"
                )
            elif mismatched and has_decrypted_adv:
                reasons.append(
                    f"configured NetKey (NetworkID {own_nid}) already decrypts 0x2A states, so nearby 0x1828 "
                    f"({', '.join(mismatched[:2])}) belongs to another/neighbor Mesh network; your own devices are not "
                    "advertising 0x1828 GATT Proxy — add a same-network 0x1828 constant-power Mesh node or flash "
                    "xiaomi_mesh_adv on an ESP32 for 0x2A TX"
                )
            elif mismatched:
                reasons.append(
                    f"nearby 0x1828 NetworkID ({', '.join(mismatched[:2])}) differs from configured NetKey "
                    f"(NetworkID {own_nid}) — verify whether that 0x1828 node is your own device (if so, re-scan "
                    "with the Mi Home owner account / import real NetKey) or a neighbor's device (if your switch does "
                    "not advertise 0x1828, add a same-network 0x1828 node or ESP32 xiaomi_mesh_adv)"
                )
            elif self._bt_scanner_count() == 0 and not self.direct_proxies_online:
                reasons.append("0 active HA Bluetooth scanners and 0 direct :6053 ESPHome proxies online")
            elif has_decrypted_adv:
                reasons.append(
                    f"receiving 0x2A states (NetworkID {own_nid}) but no matching 0x1828 GATT Proxy seen nearby "
                    "— add a same-network 0x1828 constant-power Mesh node or flash xiaomi_mesh_adv on an ESP32"
                )
            else:
                reasons.append(
                    f"no matching 0x1828 Mesh GATT Proxy advertisements seen nearby (configured NetworkID {own_nid})"
                )
        elif self.last_gatt_error or self.pool.last_gatt_error:
            reasons.append(self.last_gatt_error or self.pool.last_gatt_error)
        return False, "; ".join(reasons)
