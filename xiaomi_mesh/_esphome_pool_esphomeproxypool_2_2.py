from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeProxyPoolSplitMixin2:
    __slots__ = ()

    async def stop(self) -> None:
        self._running = False
        ack_timer = getattr(self, "_partial_ack_handle", None)
        if ack_timer is not None:
            ack_timer.cancel()
            self._partial_ack_handle = None
        self._wake_gatt_manager()
        self._proxy_generations.clear()
        for _w_kind, _w_src, fut in list(self._event_waiters):
            if not fut.done():
                fut.cancel()
        self._event_waiters.clear()
        for _probe_pdu, (_pkey, fut) in list(self._adv_probe_hook.items()):
            if not fut.done():
                fut.cancel()
        self._adv_probe_hook.clear()
        old_sessions = self.active_sessions
        self._clear_session(notify=False)
        for sess in old_sessions:
            cl = self._clients.get(sess.proxy_key)
            if cl is not None and cl.connected and hasattr(cl, "ble_disconnect"):
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(cl.ble_disconnect(sess.ble_addr_int), timeout=2.0)
        tasks: list[asyncio.Task] = []
        if self._manager_task is not None:
            self._manager_task.cancel()
            tasks.append(self._manager_task)
            self._manager_task = None
        for key in list(self._tasks.keys()):
            t = self._tasks.pop(key, None)
            if t is not None and not t.done():
                t.cancel()
                tasks.append(t)
        for bg in list(self._bg_tasks):
            if not bg.done():
                bg.cancel()
            tasks.append(bg)
        self._bg_tasks.clear()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for k, cl in self._clients.items():
            self._snapshot_client_rtt(k, cl)
        clients = list(self._clients.values())
        self._clients.clear()
        self._client_generations.clear()
        self._session_generations.clear()
        if clients:
            await asyncio.gather(*(c.close() for c in clients), return_exceptions=True)
        self._gatt_wake = None
    @staticmethod
    async def _disconnect_and_close_client(client: EspHomeProxyClient, ble_addr_int: int | None) -> None:
        try:
            if ble_addr_int is not None and client.connected and hasattr(client, "ble_disconnect"):
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(client.ble_disconnect(ble_addr_int), timeout=1.5)
        finally:
            await client.close()
    def _stop_proxy_task(self, key: str) -> None:
        self._proxy_generations.pop(key, None)
        sess = self._clear_session(proxy_key=key, notify=True)
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()
        self._client_generations.pop(key, None)
        client = self._clients.pop(key, None)
        if client is not None:
            ble_addr = sess.ble_addr_int if sess is not None else None
            self._spawn_bg(self._disconnect_and_close_client(client, ble_addr), name=f"proxy-close-{key}")
    async def _proxy_runner(self, cfg: ProxyConfig, gen: int | None = None) -> None:
        if gen is None:
            gen = self._proxy_generations.get(cfg.key)
            if gen is None:
                gen = self._next_proxy_generation(cfg.key)
        backoff = ConnectionBackoff(min_s=1.5, max_s=30.0, factor=1.8, spread=0.2, stable_s=15.0, settle_s=1.0)
        breaker = self._breaker_for(cfg.key)
        while self._running and cfg.key in self._configs and self._owns_proxy_generation(cfg.key, gen):
            disc_ev = asyncio.Event()
            connected_at: float | None = None
            client = EspHomeProxyClient(
                cfg.host,
                cfg.port,
                noise_psk=cfg.noise_psk,
                name=cfg.name or cfg.key,
            )
            client._on_raw_adv = (
                lambda _pname, adv, k=cfg.key, cl=client, g=gen: self._on_client_raw_adv(k, cl, adv, g)
            )
            client._on_gatt_notify = (
                lambda _pname, addr, handle, data, k=cfg.key, cl=client, g=gen: self._on_client_gatt_notify(
                    k, cl, addr, handle, data, g
                )
            )
            client._on_disconnect = (
                lambda _pname, reason, k=cfg.key, ev=disc_ev, cl=client, g=gen: self._on_client_disconnect(
                    k, cl, reason, ev, g
                )
            )
            seed_rtt = self._health_seeds.get(cfg.key, {}).get("rtt_ms")
            if isinstance(seed_rtt, (int, float)):
                client.rtt_ms = float(seed_rtt)
            if not self._owns_proxy_generation(cfg.key, gen):
                with contextlib.suppress(Exception):
                    await client.close()
                return
            self._clients[cfg.key] = client
            self._client_generations[cfg.key] = gen
            auth_mismatch = False
            try:
                await client.connect(timeout=10.0)
                if not self._running or not self._owns_proxy_generation(cfg.key, gen):
                    return
                await client.subscribe_bluetooth()
                if not self._running or not self._owns_proxy_generation(cfg.key, gen):
                    return
                connected_at = time.monotonic()
                self._auth_warned_proxies.discard(cfg.key)
                breaker.record_success()
                self.elect_cluster_roles(now=connected_at)
                self._wake_gatt_manager()
                _LOGGER.info("Connected to ESPHome proxy %s (%s)", client.name, cfg.key)
                if self._running and client.connected and cfg.key in self._configs and self._owns_proxy_generation(cfg.key, gen):
                    await disc_ev.wait()
            except asyncio.CancelledError:
                return
            except Exception as exc:
                breaker.record_failure()
                if _is_esphome_auth_mismatch_error(exc):
                    auth_mismatch = True
                    breaker.force_open()
                    if cfg.key not in self._auth_warned_proxies:
                        self._auth_warned_proxies.add(cfg.key)
                        _LOGGER.warning(
                            "ESPHome proxy %s error: %s (configure noise_psk or add the node to Home Assistant's ESPHome integration to inherit it automatically; suppressing repeated warnings)",
                            cfg.key,
                            exc,
                        )
                    else:
                        _LOGGER.debug("ESPHome proxy %s auth error (suppressed): %s", cfg.key, exc)
                else:
                    _LOGGER.warning("ESPHome proxy %s error: %s", cfg.key, exc)
            finally:
                owns_gen = self._owns_proxy_generation(cfg.key, gen)
                owns_client = self._clients.get(cfg.key) is client
                if owns_client:
                    self._snapshot_client_rtt(cfg.key, client)
                    self._clients.pop(cfg.key, None)
                    if self._client_generations.get(cfg.key) == gen:
                        self._client_generations.pop(cfg.key, None)
                self._clear_session(proxy_key=cfg.key, notify=True, expected_gen=gen)
                if owns_gen or owns_client:
                    self.elect_cluster_roles()
                with contextlib.suppress(Exception):
                    await client.close()
            if not self._running or cfg.key not in self._configs or not self._owns_proxy_generation(cfg.key, gen):
                return
            if connected_at is not None:
                lasted = time.monotonic() - connected_at
                if lasted < backoff.stable_s:
                    breaker.force_open()
                delay = backoff.after_session(lasted)
            else:
                delay = backoff.next()
            if auth_mismatch:
                delay = max(delay, 120.0)
            await asyncio.sleep(delay)
    def _on_client_raw_adv(
        self, proxy_key: str, client: EspHomeProxyClient, adv: ParsedBleAdv, gen: int | None = None
    ) -> None:
        if not self._owns_client(proxy_key, client, gen):
            return
        self._handle_raw_adv(proxy_key, adv)
    def _on_client_gatt_notify(
        self,
        proxy_key: str,
        client: EspHomeProxyClient,
        addr: int,
        handle: int,
        data: bytes,
        gen: int | None = None,
    ) -> None:
        if not self._owns_client(proxy_key, client, gen):
            return
        self._handle_gatt_notify(proxy_key, addr, handle, data)
    def _on_client_disconnect(
        self,
        proxy_key: str,
        client: EspHomeProxyClient,
        reason: str,
        disc_ev: asyncio.Event | None = None,
        gen: int | None = None,
    ) -> None:
        if disc_ev is not None:
            disc_ev.set()
        if not self._owns_client(proxy_key, client, gen):
            return
        self._handle_proxy_disconnect(proxy_key, reason, disc_ev)
    def _handle_proxy_disconnect(
        self,
        proxy_key: str,
        _reason: str,
        disc_ev: asyncio.Event | None = None,
    ) -> None:
        if disc_ev is not None:
            disc_ev.set()
        self._breaker_for(proxy_key).force_open()
        self._clear_session(proxy_key=proxy_key, notify=True)
        self.elect_cluster_roles()
    def _prefer_stronger_proxy(
        self, prev: dict | None, proxy_key: str, rssi: int, now: float
    ) -> tuple[str, int]:
        if prev is not None and (now - float(prev.get("last_seen", 0.0)) < 15.0) and int(prev.get("rssi", -127)) > rssi:
            prev_pk = str(prev.get("proxy") or "")
            prev_cl = self._clients.get(prev_pk) if prev_pk else None
            if prev_cl is not None and prev_cl.connected:
                return prev_pk, int(prev.get("rssi", rssi))
        return proxy_key, rssi
    def _prune_candidates(self, now: float) -> None:
        if len(self._candidates) <= _MAX_CANDIDATES:
            return
        cutoff_c = now - self._candidate_ttl_s
        for ck in [k for k, v in self._candidates.items() if v.last_seen < cutoff_c]:
            self._candidates.pop(ck, None)
        while len(self._candidates) > _MAX_CANDIDATES:
            self._candidates.popitem(last=False)
    def _upsert_candidate(
        self,
        proxy_key: str,
        ble_mac: str,
        address_type: int,
        rssi: int,
        now: float,
        matched_addr: int | None,
    ) -> None:
        key = (proxy_key, ble_mac)
        prev = self._candidates.get(key)
        if prev is not None:
            prev_ema = prev.ema_rssi if prev.ema_rssi is not None else float(prev.rssi)
            ema = (1.0 - _RSSI_EWMA_ALPHA) * prev_ema + _RSSI_EWMA_ALPHA * float(rssi)
            prev.address_type = address_type
            prev.rssi = rssi
            prev.last_seen = now
            prev.matched_addr = matched_addr if matched_addr is not None else prev.matched_addr
            prev.ema_rssi = ema
            self._candidates.move_to_end(key)
        else:
            self._candidates[key] = ProxyCandidate(
                proxy_key=proxy_key,
                ble_mac=ble_mac,
                address_type=address_type,
                rssi=rssi,
                last_seen=now,
                matched_addr=matched_addr,
                ema_rssi=float(rssi),
            )
            self._prune_candidates(now)
            if self._session is None:
                self._wake_gatt_manager()
    def _promote_matched_proxy(self, mac: str, rec: dict, matched_addr: int | None, now: float) -> None:
        if now - float(rec.get("last_seen", 0.0)) <= self._candidate_ttl_s:
            pk = str(rec.get("proxy") or "")
            if pk:
                self._upsert_candidate(
                    pk,
                    mac,
                    int(rec.get("address_type", 0)),
                    int(rec.get("rssi", -75)),
                    float(rec.get("last_seen", now)),
                    matched_addr,
                )
    def recheck_nearby_network_matches(self) -> None:
        """Re-evaluate nearby `0x1828` nodes after NetKey/AppKey changes."""
        now = time.monotonic()
        self._candidates.clear()
        self._cand_backoff.clear()
        self._src_best_ttl.clear()
        old_sessions = self.active_sessions
        self._clear_session(notify=True)
        for old_sess in old_sessions:
            client = self._clients.get(old_sess.proxy_key)
            if client is not None and client.connected:
                self._spawn_bg(
                    client.ble_disconnect(old_sess.ble_addr_int),
                    name=f"ble-disc-{old_sess.ble_mac}",
                )
        topo_ver = self.mesh.topology_version
        for mac, rec in list(self._nearby_proxies.items()):
            rec.pop("_match_cache", None)
            raw_svc = rec.get("_raw_svc")
            if isinstance(raw_svc, bytes) and self.mesh.keys_ready:
                matched, matched_addr = self.mesh.match_proxy_adv(raw_svc, adv_mac=mac)
                rec["_match_cache"] = (raw_svc, self.mesh.network_id, topo_ver, matched, matched_addr)
            else:
                matched, matched_addr = False, None
            rec["matches_network"] = bool(matched)
            rec["matched_addr"] = matched_addr
            if matched:
                self._promote_matched_proxy(mac, rec, matched_addr, now)
                for reb in self.mesh.pop_pending_rebinds():
                    self._emit_mesh_event({"kind": "self_heal_rebind", **reb}, str(rec.get("proxy") or "esphome"))
    def recheck_node_identity_matches(self) -> int:
        """Re-check nearby `0x1828` Node Identity ads after new `src` addresses are discovered."""
        if not self.mesh.keys_ready:
            return 0
        now = time.monotonic()
        newly_matched = 0
        own_nid = self.mesh.network_id
        topo_ver = self.mesh.topology_version
        for mac, rec in list(self._nearby_proxies.items()):
            if rec.get("matches_network"):
                continue
            raw_svc = rec.get("_raw_svc")
            if not isinstance(raw_svc, bytes) or not raw_svc or raw_svc[0] != 0x01:
                continue
            matched, matched_addr = self.mesh.match_proxy_adv(raw_svc, adv_mac=mac)
            rec["_match_cache"] = (raw_svc, own_nid, topo_ver, matched, matched_addr)
            if matched:
                rec["matches_network"] = True
                rec["matched_addr"] = matched_addr
                newly_matched += 1
                self.mesh.bind_node_identity_mac(matched_addr, mac)
                self._promote_matched_proxy(mac, rec, matched_addr, now)
                for reb in self.mesh.pop_pending_rebinds():
                    self._emit_mesh_event({"kind": "self_heal_rebind", **reb}, str(rec.get("proxy") or "esphome"))
        return newly_matched
    def _upsert_nearby(
        self,
        store: collections.OrderedDict[str, dict],
        mac: str,
        proxy_key: str,
        rssi: int,
        now: float,
        fields: dict[str, Any],
        *,
        prefer_stronger: bool = True,
        local_name: str = "",
    ) -> None:
        prev = store.get(mac)
        if prefer_stronger:
            keep_proxy, keep_rssi = self._prefer_stronger_proxy(prev, proxy_key, rssi, now)
        else:
            keep_proxy, keep_rssi = proxy_key, rssi
        if prev is not None:
            prev.update(fields)
            prev["proxy"] = keep_proxy
            prev["rssi"] = keep_rssi
            prev["last_seen"] = now
            if local_name:
                prev["local_name"] = local_name
            store.move_to_end(mac)
        else:
            put_lru(
                store,
                mac,
                {
                    "mac": mac,
                    "proxy": keep_proxy,
                    "rssi": keep_rssi,
                    "last_seen": now,
                    "local_name": local_name,
                    **fields,
                },
            )
    def _observe_device_rssi(
        self,
        device_key: str,
        proxy_key: str,
        rssi: int,
        now: float,
        source: str,
    ) -> None:
        if not device_key or not proxy_key:
            return
        pmap = self._device_proxy_rssi.get(device_key)
        if pmap is None:
            pmap = {}
            put_lru(self._device_proxy_rssi, device_key, pmap, limit=_MAX_DEVICE_RSSI_ENTRIES)
        else:
            self._device_proxy_rssi.move_to_end(device_key)
        sample = pmap.get(proxy_key)
        if sample is None:
            if len(pmap) >= _MAX_PROXIES_PER_DEV:
                cutoff = now - _DEVICE_RSSI_TTL_S
                for pk_old, s_old in list(pmap.items()):
                    if s_old.last_seen < cutoff:
                        pmap.pop(pk_old, None)
                if len(pmap) >= _MAX_PROXIES_PER_DEV:
                    oldest_pk = min(pmap, key=lambda k: pmap[k].last_seen)
                    pmap.pop(oldest_pk, None)
            pmap[proxy_key] = ProxyRssiSample(rssi, now, source)
            self._invalidate_cluster_cache()
        else:
            sample.update(rssi, now, source)
