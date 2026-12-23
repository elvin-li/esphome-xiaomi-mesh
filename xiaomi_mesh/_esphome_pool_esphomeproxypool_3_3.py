from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeProxyPoolSplitMixin3:
    __slots__ = ()

    def _handle_raw_adv(self, proxy_key: str, adv: ParsedBleAdv) -> None:
        now = time.monotonic()
        self.adv_total += 1
        self._health_for(proxy_key).observe_rssi(adv.rssi)

        if self._on_raw_adv is not None:
            with contextlib.suppress(Exception):
                self._on_raw_adv(proxy_key, adv)

        norm_adv_mac = adv.mac.strip().upper()
        dev_gap = self.mesh.devices_by_mac.get(norm_adv_mac) if norm_adv_mac else None
        if norm_adv_mac:
            if dev_gap is not None:
                self._observe_device_rssi(dev_gap.did, proxy_key, adv.rssi, now, "gap")
            elif adv.has_passive_ble or adv.mesh_proxy_data is not None or adv.is_sig_unprovisioned:
                self._observe_device_rssi(norm_adv_mac, proxy_key, adv.rssi, now, "ble")

        # 1. Passive AD Type 0x2B Secure Network Beacon -> track IV index
        if self.mesh.keys_ready and adv.mesh_beacons:
            for beacon in adv.mesh_beacons:
                prev_iv = self.mesh.iv_index
                info = self.mesh.ingest_adv_beacon(beacon)
                if info is not None and self.mesh.iv_index != prev_iv:
                    self._emit_mesh_event({"kind": "mesh_beacon", "iv_index": self.mesh.iv_index}, proxy_key)

        # 2. Passive AD Type 0x2A Mesh Message -> probe witness check + instant decryption across proxies
        if adv.mesh_pdus:
            if self._adv_probe_hook:
                for net_pdu in adv.mesh_pdus:
                    hook_entry = self._adv_probe_hook.get(net_pdu)
                    if hook_entry is not None:
                        _tx_pk, fut = hook_entry
                        if not fut.done():
                            fut.set_result((proxy_key, adv.rssi, norm_adv_mac))
            if self.mesh.keys_ready:
                for net_pdu in adv.mesh_pdus:
                    if self._adv_probe_hook and net_pdu in self._adv_probe_hook:
                        continue
                    events = self.mesh.ingest_adv_mesh_pdu(net_pdu)
                    if not events and self.mesh.last_adv_dedup_hit is not None:
                        hit_src, hit_ttl = self.mesh.last_adv_dedup_hit
                        entry_2a = self.mesh.addr_to_dev.get(hit_src)
                        if entry_2a is not None:
                            dev_2a = entry_2a[0]
                            dev_mac = dev_2a.mac.strip().upper() if dev_2a.mac else ""
                            prev_t = self._src_best_ttl.get(hit_src)
                            ttl_not_worse = prev_t is None or (now - prev_t[2] > _SRC_TTL_S) or hit_ttl >= prev_t[0]
                            if not (dev_mac and norm_adv_mac and dev_mac != norm_adv_mac and (hit_ttl < 5 or not ttl_not_worse)):
                                self._observe_device_rssi(dev_2a.did, proxy_key, adv.rssi, now, "mesh_0x2a")
                    for evt in events:
                        self.mesh_adv_total += 1
                        src = evt.get("src")
                        ttl = int(evt.get("ttl", 0))
                        if isinstance(src, int):
                            prev_t = self._src_best_ttl.get(src)
                            is_best_ttl = prev_t is None or (now - prev_t[2] > _SRC_TTL_S) or ttl >= prev_t[0]
                            if is_best_ttl:
                                put_lru(self._src_best_ttl, src, (ttl, norm_adv_mac, now), limit=512)
                                evt["adv_mac"] = adv.mac
                                evt["adv_rssi"] = adv.rssi
                            entry_2a = self.mesh.addr_to_dev.get(src)
                            if entry_2a is not None:
                                dev_2a = entry_2a[0]
                                dev_mac = dev_2a.mac.strip().upper() if dev_2a.mac else ""
                                if is_best_ttl or (dev_mac and dev_mac == norm_adv_mac):
                                    self._observe_device_rssi(dev_2a.did, proxy_key, adv.rssi, now, "mesh_0x2a")
                        self._emit_mesh_event(evt, proxy_key)
                self._schedule_pending_segment_acks()

        # 3. 0x1828 GATT Proxy Service Data (or Service UUID) -> record nearby proxies & match our NetworkID
        if adv.mesh_proxy_data or (0x1828 in adv.service_uuids_16):
            raw_svc = adv.mesh_proxy_data or b""
            prev = self._nearby_proxies.get(adv.mac)
            match_cache: tuple[bytes, bytes, int, bool, int | None] | None = None
            if raw_svc:
                if self.mesh.keys_ready:
                    own_nid = self.mesh.network_id
                    topo_ver = self.mesh.topology_version
                    bypass_cache = bool(
                        dev_gap is not None and (dev_gap.factory_reset_pending or dev_gap.pri_address == 0)
                    )
                    cached = None if bypass_cache else (prev.get("_match_cache") if prev is not None else None)
                    if (
                        isinstance(cached, tuple)
                        and len(cached) == 5
                        and cached[0] == raw_svc
                        and cached[1] == own_nid
                        and cached[2] == topo_ver
                    ):
                        matched, matched_addr = bool(cached[3]), cached[4]
                        match_cache = cached
                    else:
                        matched, matched_addr = self.mesh.match_proxy_adv(raw_svc, adv_mac=adv.mac)
                        match_cache = (raw_svc, own_nid, self.mesh.topology_version, bool(matched), matched_addr)
                else:
                    matched, matched_addr = False, None
            else:
                matched = bool(prev and prev.get("matches_network"))
                matched_addr = prev.get("matched_addr") if prev is not None else None
                if prev is not None:
                    match_cache = prev.get("_match_cache")
            if matched:
                if norm_adv_mac:
                    self.mesh.note_registered_seen(norm_adv_mac, now=now)
                for reb in self.mesh.pop_pending_rebinds():
                    self._emit_mesh_event({"kind": "self_heal_rebind", **reb}, proxy_key)
                self.mesh.bind_node_identity_mac(matched_addr, adv.mac)
                entry_1828 = self.mesh.addr_to_dev.get(matched_addr) if matched_addr is not None else None
                if entry_1828 is not None:
                    self._observe_device_rssi(entry_1828[0].did, proxy_key, adv.rssi, now, "gatt_0x1828")
                elif norm_adv_mac:
                    self._observe_device_rssi(norm_adv_mac, proxy_key, adv.rssi, now, "gatt_0x1828")
            fields: dict[str, Any] = {
                "address_type": adv.address_type,
                "matches_network": bool(matched),
                "matched_addr": matched_addr,
            }
            if match_cache is not None:
                fields["_match_cache"] = match_cache
            if raw_svc or prev is None:
                fields["_raw_svc"] = raw_svc
            if adv.mesh_proxy_id_type is not None or prev is None:
                fields["id_type"] = adv.mesh_proxy_id_type
            if adv.mesh_proxy_network_id or prev is None:
                fields["network_id"] = adv.mesh_proxy_network_id or ""
            self._upsert_nearby(
                self._nearby_proxies,
                adv.mac,
                proxy_key,
                adv.rssi,
                now,
                fields,
            )
            if matched:
                self._upsert_candidate(proxy_key, adv.mac, adv.address_type, adv.rssi, now, matched_addr)
                live_sess = self._sessions.get(proxy_key)
                if live_sess is not None and live_sess.ble_mac == norm_adv_mac:
                    live_sess.rssi = adv.rssi
                    live_sess.ema_rssi = (1.0 - _RSSI_EWMA_ALPHA) * live_sess.ema_rssi + _RSSI_EWMA_ALPHA * float(adv.rssi)
                elif (
                    self._session is not None
                    and self._session.proxy_key == proxy_key
                    and self._session.ble_mac == norm_adv_mac
                ):
                    self._session.rssi = adv.rssi
                    self._session.ema_rssi = (
                        (1.0 - _RSSI_EWMA_ALPHA) * self._session.ema_rssi + _RSSI_EWMA_ALPHA * float(adv.rssi)
                    )

        if 0x1828 in adv.service_uuids_16 and norm_adv_mac:
            self.mesh.note_registered_seen(norm_adv_mac, now=now)

        pre_frame = None
        fe95_prov = False
        if adv.mibeacon_raw is not None:
            raw_mb = adv.mibeacon_raw
            cache_mac = "" if (len(raw_mb) >= 5 and (raw_mb[0] & 0x10)) else adv.mac
            pre_frame = _parse_mibeacon_cached(raw_mb, cache_mac)
            if pre_frame is not None and (
                pre_frame.is_registered
                or pre_frame.is_encrypted
                or (pre_frame.is_mesh and pre_frame.version == 5 and not pre_frame.is_unprov and pre_frame.mesh_ver > 0)
            ):
                fe95_prov = True
                self.mesh.note_registered_seen(pre_frame.mac, now=now)

        # 4. 0x1827 PB-GATT / 0x2A Unprovisioned Standard SIG Mesh device
        if adv.is_sig_unprovisioned and not fe95_prov:
            prev_u = self._nearby_unprov_sig.get(adv.mac)
            sig_fields: dict[str, Any] = {"address_type": adv.address_type}
            if adv.mesh_prov_uuid or prev_u is None:
                sig_fields["uuid"] = adv.mesh_prov_uuid or ""
            self._upsert_nearby(
                self._nearby_unprov_sig,
                adv.mac,
                proxy_key,
                adv.rssi,
                now,
                sig_fields,
                local_name=adv.local_name or "",
            )
            if (
                norm_adv_mac
                and norm_adv_mac in self.mesh.devices_by_mac
                and not self.mesh.has_fresh_registered(norm_adv_mac, now=now)
            ):
                self._emit_mesh_event(
                    {
                        "kind": "unprov_sig",
                        "mac": norm_adv_mac,
                        "pb_gatt": bool((0x1827 in adv.service_data_16) or (0x1827 in adv.service_uuids_16)),
                    },
                    proxy_key,
                )

        # 5. Passive BLE telemetry (0xFE95 MiBeacon & Qingping/ATC/BTHome/SwitchBot) + unprov Xiaomi Mesh
        if adv.has_passive_ble:
            self.mibeacon_total += 1
            if adv.mibeacon_raw is not None:
                frame = pre_frame
                if frame is not None:
                    if not fe95_prov and frame.is_mesh and frame.is_unprov:
                        self.mesh.note_unprovisioned_seen(frame.mac, now=now)
                    dev_mb = self.mesh.devices_by_mac.get(frame.mac)
                    self._observe_device_rssi(
                        dev_mb.did if dev_mb is not None else frame.mac,
                        proxy_key,
                        adv.rssi,
                        now,
                        "mibeacon",
                    )
                    if frame.is_mesh and frame.is_unprov:
                        self._upsert_nearby(
                            self._nearby_unprov_xiaomi,
                            frame.mac,
                            proxy_key,
                            adv.rssi,
                            now,
                            {
                                "pdid": frame.pdid,
                                "mesh_ver": frame.mesh_ver,
                                "pb_type": frame.pb_type,
                            },
                            local_name=adv.local_name or "",
                        )
                    else:
                        self._upsert_nearby(
                            self._nearby_mibeacon,
                            frame.mac,
                            proxy_key,
                            adv.rssi,
                            now,
                            {
                                "pdid": frame.pdid,
                                "version": frame.version,
                                "encrypted": frame.is_encrypted,
                                "has_object": frame.has_object,
                            },
                            local_name=adv.local_name or "",
                        )
            else:
                passive = adv.passive_ble_raw
                proto_id = passive[0] if passive is not None else 0
                if norm_adv_mac:
                    dev_pb = self.mesh.devices_by_mac.get(norm_adv_mac)
                    self._observe_device_rssi(
                        dev_pb.did if dev_pb is not None else norm_adv_mac,
                        proxy_key,
                        adv.rssi,
                        now,
                        "ble_passive",
                    )
                self._upsert_nearby(
                    self._nearby_mibeacon,
                    adv.mac,
                    proxy_key,
                    adv.rssi,
                    now,
                    {
                        "pdid": proto_id,
                        "version": 0,
                        "encrypted": False,
                        "has_object": True,
                    },
                    local_name=adv.local_name or "",
                )
            if self._on_mibeacon_adv is not None:
                with contextlib.suppress(Exception):
                    self._on_mibeacon_adv(proxy_key, adv)
    def _handle_gatt_notify(self, proxy_key: str, addr: int, handle: int, data: bytes) -> None:
        # 1. Check active PB-GATT provisioning hook first
        hook = self._prov_hook
        if hook is not None and hook[0] == proxy_key and hook[1] == addr:
            _pk, _addr, h_out, q, asm = hook
            if handle == 0 and not data:
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(b"")
                return
            if handle == h_out and data:
                assembled = asm.feed(data)
                if assembled is not None and assembled[0] == PROXY_MSG_PROV:
                    with contextlib.suppress(asyncio.QueueFull):
                        q.put_nowait(assembled[1])
                return

        # 2. Active 0x1828 Mesh GATT Proxy session (supports primary + secondary zone sessions)
        sess = self._sessions.get(proxy_key)
        if sess is None or sess.ble_addr_int != addr:
            sess = self._session if (self._session is not None and self._session.proxy_key == proxy_key and self._session.ble_addr_int == addr) else None
        if sess is None:
            return
        if handle == 0 and not data:
            _LOGGER.info("Mesh GATT Proxy %s disconnected from %s", sess.ble_mac, proxy_key)
            self._clear_session(proxy_key=proxy_key, notify=True)
            return
        if handle != sess.handle_data_out or not data:
            return
        assembled = sess.sar.feed(data)
        if assembled is None:
            return
        mtype, payload = assembled
        events = self.mesh.ingest_proxy_pdu(mtype, payload)
        self._schedule_pending_segment_acks()
        for evt in events:
            self.mesh_gatt_rx_total += 1
            self._emit_mesh_event(evt, proxy_key)
    def _on_partial_ack_timer(self) -> None:
        self._partial_ack_handle = None
        if self._running:
            self._schedule_pending_segment_acks()
    def _schedule_pending_segment_acks(self) -> None:
        if not self.has_active_gatt and not self.has_adv_tx:
            return
        if self.mesh.has_pending_segment_acks():
            acks = self.mesh.pop_pending_segment_acks()
            if acks:
                self._spawn_bg(self._send_segment_acks(acks), name="mesh-seg-ack")
        delay_fn = getattr(self.mesh, "next_partial_ack_delay", None)
        delay = delay_fn() if callable(delay_fn) else None
        if delay is not None and self._running:
            if getattr(self, "_partial_ack_handle", None) is None:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    return
                self._partial_ack_handle = loop.call_later(
                    max(0.05, float(delay)),
                    self._on_partial_ack_timer,
                )
    async def _send_segment_acks(self, ack_pdus: list[bytes]) -> None:
        ordered = self._select_ordered_gatt_sessions()
        if ordered:
            sess, client = ordered[0]
            try:
                async with self._proxy_tx_lock(sess.proxy_key):
                    if self._sessions.get(sess.proxy_key) is sess or self._session is sess:
                        await self._write_gatt_pdus_locked(sess, client, ack_pdus)
                        self.mesh_tx_total += len(ack_pdus)
                        return
            except Exception as exc:
                _LOGGER.debug("Best-effort Segment Ack TX failed on %s: %s", sess.ble_mac, exc)
        if self.has_adv_tx:
            await self._dispatch_adv_tx(ack_pdus)
    def _emit_mesh_event(self, evt: dict, proxy_key: str) -> None:
        evt["proxy"] = proxy_key
        kind = str(evt.get("kind") or "")
        src = evt.get("src")
        if self._event_waiters:
            for waiter in list(self._event_waiters):
                w_kind, w_src, fut = waiter
                if fut.done():
                    self._event_waiters.discard(waiter)
                elif (not w_kind or w_kind == kind) and (w_src == 0 or w_src == src):
                    fut.set_result(evt)
                    self._event_waiters.discard(waiter)
        if self._on_mesh_event is not None:
            with contextlib.suppress(Exception):
                self._on_mesh_event(evt)
    async def wait_mesh_event(self, kind: str, src: int = 0, timeout: float = 4.0) -> dict | None:
        """Await the next decoded Mesh event matching `(kind, src)`."""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict] = loop.create_future()
        waiter = (kind, int(src), fut)
        self._event_waiters.add(waiter)
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            return None
        finally:
            self._event_waiters.discard(waiter)
    def _record_cand_failure(self, proxy_key: str, ble_mac: str) -> None:
        now = time.monotonic()
        key = (proxy_key, ble_mac)
        fails, _ = self._cand_backoff.get(key, (0, 0.0))
        fails += 1
        delay = ConnectionBackoff.cand_delay(fails)
        self._cand_backoff[key] = (fails, now + delay)
        if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
            for k in [bk for bk, (_f, ra) in self._cand_backoff.items() if ra <= now]:
                self._cand_backoff.pop(k, None)
            if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
                by_retry = sorted(self._cand_backoff.items(), key=lambda kv: kv[1][1])
                for bk, _ in by_retry[: len(self._cand_backoff) - _MAX_BACKOFF_ENTRIES]:
                    self._cand_backoff.pop(bk, None)
    def _clear_cand_failure(self, proxy_key: str, ble_mac: str) -> None:
        self._cand_backoff.pop((proxy_key, ble_mac), None)
    def _client_slot_tier(self, client: EspHomeProxyClient) -> int:
        """Return 2 for confirmed free slots, 1 for unreported active BLE, 0 for full/inactive."""
        free = int(getattr(client, "connections_free", 0) or 0)
        if free > 0:
            return 2
        reported = getattr(client, "connections_reported", True)
        if not reported and getattr(client, "supports_active_ble", False):
            return 1
        return 0
    def _candidate_score(self, cand: ProxyCandidate, client: EspHomeProxyClient) -> tuple[int, int, float]:
        """Composite ranking key: `(breaker_tier, slot_tier, score)` (higher is better)."""
        br = self._breakers.get(cand.proxy_key)
        if br is None:
            br_tier = 2
        else:
            st = br.state
            br_tier = 2 if st is BreakerState.CLOSED else (1 if st is BreakerState.HALF_OPEN else 0)
        slot_tier = self._client_slot_tier(client)
        eff_rssi = cand.ema_rssi if cand.ema_rssi is not None else float(cand.rssi)
        free = max(0, int(getattr(client, "connections_free", 0) or 0))
        health = self._proxy_health.get(cand.proxy_key)
        sr = health.success_rate if health is not None else 0.75
        rtt = self._effective_rtt(cand.proxy_key, client)
        rtt_penalty = min(float(rtt), 200.0) * 0.05 if isinstance(rtt, (int, float)) else 0.0
        score = eff_rssi + min(free, 3) * 4.0 + (sr - 0.5) * 16.0 - rtt_penalty
        return (br_tier, slot_tier, score)
    def select_best_candidate(
        self,
        now: float | None = None,
        *,
        ignore_backoff: bool = False,
        prefer_mac: str = "",
        exclude: tuple[str, str] | None = None,
    ) -> ProxyCandidate | None:
        """Select the best fresh `0x1828` candidate ranked by breaker health, free slots, RSSI, and RTT."""
        t = time.monotonic() if now is None else now
        cluster_pri, _ = self.elect_cluster_roles(now=t)
        cutoff = t - self._candidate_ttl_s
        pref = prefer_mac.strip().upper()
        ready: list[tuple[int, tuple[int, int, float], ProxyCandidate]] = []
        backed_off: list[tuple[int, float, tuple[int, int, float], ProxyCandidate]] = []
        saw_zero_slots = False

        for k, cand in list(self._candidates.items()):
            if cand.last_seen < cutoff:
                self._candidates.pop(k, None)
                continue
            if exclude is not None and k == exclude:
                continue
            client = self._clients.get(cand.proxy_key)
            if client is None or not client.connected:
                continue
            slot_tier = self._client_slot_tier(client)
            if slot_tier <= 0:
                saw_zero_slots = True
                continue
            rank = self._candidate_score(cand, client)
            if cluster_pri and cand.proxy_key == cluster_pri:
                rank = (rank[0], rank[1], rank[2] + 2.0)
            pref_hit = 1 if (pref and cand.ble_mac == pref) else 0
            bo = self._cand_backoff.get(k)
            is_open = rank[0] == 0
            if (bo is not None and bo[1] > t) or is_open:
                if ignore_backoff:
                    retry_at = bo[1] if bo is not None else t
                    backed_off.append((pref_hit, -retry_at, rank, cand))
                continue
            ready.append((pref_hit, rank, cand))

        if ready:
            ready.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return ready[0][2]
        if ignore_backoff and backed_off:
            backed_off.sort(key=lambda item: (item[0], item[2], item[1]), reverse=True)
            return backed_off[0][3]
        if saw_zero_slots and not self._session:
            self.last_gatt_error = "所有在线 ESPHome 代理均无空闲 BLE 连接槽 (connections_free=0)"
        return None
    def should_roam(self, sess: ActiveGattSession, best: ProxyCandidate, now: float | None = None) -> bool:
        """Return True when *best* significantly outperforms active `sess` without thrashing."""
        t = time.monotonic() if now is None else now
        if best.proxy_key == sess.proxy_key and best.ble_mac == sess.ble_mac:
            return False
        if (t - sess.connected_at) < _ROAM_COOLDOWN_S:
            return False
        if sess.last_tx_at > 0.0 and (t - sess.last_tx_at) < _ROAM_IDLE_TX_S:
            return False
        for other in self.active_sessions:
            if other is not sess and other.ble_mac == best.ble_mac:
                return False
        client = self._clients.get(best.proxy_key)
        if client is None or not client.connected or self._client_slot_tier(client) <= 0:
            return False
        br = self._breakers.get(best.proxy_key)
        if br is not None and not br.healthy:
            return False
        best_rssi = best.ema_rssi if best.ema_rssi is not None else float(best.rssi)
        return best_rssi >= float(sess.ema_rssi) + _ROAM_HYSTERESIS_DB
    def select_secondary_candidate(self, now: float | None = None) -> ProxyCandidate | None:
        """Select a distinct-proxy, distinct-node `0x1828` candidate with `>= 2` free BLE slots."""
        if len(self._sessions) >= self._max_gatt_sessions:
            return None
        t = time.monotonic() if now is None else now
        _pri, cluster_sec = self.elect_cluster_roles(now=t)
        cutoff = t - self._candidate_ttl_s
        used_proxies = {s.proxy_key for s in self.active_sessions}
        used_macs = {s.ble_mac for s in self.active_sessions}
        ready: list[tuple[tuple[int, int, float], ProxyCandidate]] = []
        for k, cand in list(self._candidates.items()):
            if cand.last_seen < cutoff:
                self._candidates.pop(k, None)
                continue
            if cand.proxy_key in used_proxies or cand.ble_mac in used_macs:
                continue
            client = self._clients.get(cand.proxy_key)
            if client is None or not client.connected:
                continue
            if int(getattr(client, "connections_free", 0) or 0) < _SECONDARY_GATT_MIN_FREE_SLOTS:
                continue
            br = self._breakers.get(cand.proxy_key)
            if br is not None and not br.healthy:
                continue
            bo = self._cand_backoff.get(k)
            if bo is not None and bo[1] > t:
                continue
            rank = self._candidate_score(cand, client)
            if cluster_sec and cand.proxy_key == cluster_sec:
                rank = (rank[0], rank[1], rank[2] + 6.0)
            ready.append((rank, cand))
        if not ready:
            return None
        ready.sort(key=lambda item: item[0], reverse=True)
        return ready[0][1]
    def _notify_gatt_disconnected(self) -> None:
        if self._on_gatt_disconnected is not None:
            with contextlib.suppress(Exception):
                self._on_gatt_disconnected()
    async def _gatt_manager_loop(self) -> None:
        wake = self._gatt_wake
        wait_s = 0.0
        while self._running:
            try:
                if wait_s > 0.0:
                    if wake is not None:
                        wake.clear()
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(wake.wait(), timeout=wait_s)
                    else:
                        await asyncio.sleep(wait_s)
                if not self._running:
                    return
                if not self.mesh.keys_ready or self._provisioning:
                    wait_s = 30.0
                    continue
                for pk in list(self._sessions):
                    cl = self._clients.get(pk)
                    if cl is None or not cl.connected:
                        self._clear_session(proxy_key=pk, notify=True)
                if self._session is not None:
                    client = self._clients.get(self._session.proxy_key)
                    if client is None or not client.connected:
                        self._clear_session(proxy_key=self._session.proxy_key, notify=True)
                if self._external_gatt_active is not None and self._external_gatt_active():
                    wait_s = 15.0
                    continue
                now = time.monotonic()
                self.elect_cluster_roles(now=now)
                if self._session is not None:
                    best = self.select_best_candidate(now=now)
                    if best is not None and self.should_roam(self._session, best, now=now):
                        prev_primary = self._session
                        if best.proxy_key != prev_primary.proxy_key and self._client_slot_tier(self._clients.get(best.proxy_key)) > 0:
                            # Make-before-break cross-proxy roaming: connect new proxy before tearing down old primary.
                            await self.connect_gatt_candidate(best, timeout=15.0, replace_primary=True)
                        else:
                            old = self._clear_session(proxy_key=prev_primary.proxy_key, notify=False, promote=False)
                            if old is not None:
                                old_cl = self._clients.get(old.proxy_key)
                                if old_cl is not None and old_cl.connected and hasattr(old_cl, "ble_disconnect"):
                                    with contextlib.suppress(Exception):
                                        await asyncio.wait_for(old_cl.ble_disconnect(old.ble_addr_int), timeout=2.0)
                            roamed = await self.connect_gatt_candidate(best, timeout=15.0)
                            if not roamed and self._session is None:
                                self._promote_primary_session()
                if self._session is None:
                    cand = self.select_best_candidate(now=now)
                    if cand is not None:
                        await self.connect_gatt_candidate(cand, timeout=15.0)
                if self._session is not None and len(self._sessions) < self._max_gatt_sessions:
                    sec = self.select_secondary_candidate(now=time.monotonic())
                    if sec is not None:
                        await self.connect_gatt_candidate(sec, timeout=12.0, as_secondary=True)
                if self._session is not None:
                    wait_s = 45.0
                else:
                    next_bo = [ra - now for _f, ra in self._cand_backoff.values() if ra > now]
                    wait_s = max(0.5, min(30.0, min(next_bo))) if next_bo else 30.0
            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOGGER.debug("GATT manager loop error: %s", exc)
                wait_s = 2.0
