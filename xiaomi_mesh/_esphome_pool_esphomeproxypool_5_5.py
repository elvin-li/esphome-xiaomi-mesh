from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeProxyPoolSplitMixin5:
    __slots__ = ()

    def resolve_device_proxy_assignment(
        self,
        *,
        target_did: str = "",
        target_mac: str = "",
        require_adv_tx: bool = False,
        now: float | None = None,
    ) -> tuple[str, str]:
        """Compute Xiaomi Central-style `(owner_proxy, backup_proxy)` with 6 dB hysteresis."""
        akey = target_did.strip() or target_mac.strip().upper()
        dev_rssi_map = self._resolve_device_rssi_map(target_did=target_did, target_mac=target_mac)
        if not akey or not dev_rssi_map:
            return ("", "")

        t = time.monotonic() if now is None else now
        assign_counts: dict[str, int] = {}
        for dkey, prev_aff in self._device_affinity.items():
            if dkey != akey and prev_aff.owner_proxy:
                assign_counts[prev_aff.owner_proxy] = assign_counts.get(prev_aff.owner_proxy, 0) + 1
        scored: list[tuple[int, float, float, str]] = []
        by_proxy: dict[str, tuple[int, float, float]] = {}
        for k, cl in self._clients.items():
            if not getattr(cl, "connected", False):
                continue
            if require_adv_tx and not getattr(cl, "supports_adv_tx", False):
                continue
            sample = dev_rssi_map.get(k)
            if sample is None or (t - sample.last_seen) > _AFFINITY_STALE_S:
                continue
            br = self._breakers.get(k)
            br_tier = 2 if (br is None or br.healthy) else (1 if br.state is BreakerState.HALF_OPEN else 0)
            health = self._proxy_health.get(k)
            sr = health.success_rate if health is not None else 0.75
            rtt = self._effective_rtt(k, cl)
            rtt_pen = min(float(rtt), 200.0) * 0.05 if isinstance(rtt, (int, float)) else 0.0
            ack_ms = health.ema_ack_ms if health is not None else None
            ack_pen = min(float(ack_ms), 2500.0) * 0.004 if isinstance(ack_ms, (int, float)) else 0.0
            extra_assigned = max(0, assign_counts.get(k, 0) - _LOAD_BALANCE_SOFT_CAP)
            load_pen = min(_LOAD_BALANCE_MAX_PENALTY_DB, extra_assigned * _LOAD_BALANCE_PENALTY_DB)
            comp = float(sample.ema_rssi) + (sr - 0.5) * 10.0 - rtt_pen - ack_pen - load_pen
            scored.append((br_tier, comp, float(sample.ema_rssi), k))
            by_proxy[k] = (br_tier, comp, float(sample.ema_rssi))

        if not scored:
            return ("", "")
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        top_tier, top_comp, top_rssi, top_pk = scored[0]

        prev = self._device_affinity.get(akey)
        owner = top_pk
        owner_rssi = top_rssi
        assigned_at = t
        if prev is not None and prev.owner_proxy in by_proxy:
            o_tier, o_comp, o_rssi = by_proxy[prev.owner_proxy]
            if (
                prev.owner_proxy == top_pk
                or (
                    o_tier >= top_tier
                    and o_tier >= 2
                    and (
                        (t - prev.assigned_at) < _AFFINITY_COOLDOWN_S
                        or top_comp < (o_comp + _AFFINITY_HYSTERESIS_DB)
                    )
                )
            ):
                owner = prev.owner_proxy
                owner_rssi = o_rssi
                assigned_at = prev.assigned_at

        backup = next((pk for _tier, _c, _r, pk in scored if pk != owner), "")
        if require_adv_tx and prev is not None and prev.owner_proxy != owner:
            prev_cl = self._clients.get(prev.owner_proxy)
            if prev_cl is not None and prev_cl.connected and not getattr(prev_cl, "supports_adv_tx", False):
                # Do not clobber healthy GATT affinity during ADV-only TX fallback lookups
                return (owner, backup)
        if prev is not None and prev.owner_proxy == owner:
            prev.backup_proxy = backup
            prev.owner_rssi = owner_rssi
            prev.assigned_at = assigned_at
            self._device_affinity.move_to_end(akey)
        else:
            put_lru(
                self._device_affinity,
                akey,
                DeviceProxyAffinity(
                    owner_proxy=owner,
                    backup_proxy=backup,
                    owner_rssi=owner_rssi,
                    assigned_at=assigned_at,
                    preferred_bearer=prev.preferred_bearer if prev is not None else "",
                    ema_ack_ms=prev.ema_ack_ms if prev is not None else None,
                ),
                limit=_MAX_AFFINITY_ENTRIES,
            )
        return (owner, backup)
    def record_device_ack(
        self,
        target_did: str,
        latency_ms: float,
        *,
        proxy_key: str = "",
        bearer: str = "",
    ) -> None:
        """Record real end-to-end command ACK RTT onto proxy and device affinity."""
        if not math.isfinite(latency_ms):
            return
        val = max(1.0, min(10000.0, float(latency_ms)))
        akey = target_did.strip()
        pk = proxy_key.strip()
        eff_bearer = bearer
        if not pk and akey:
            last_tx = self._last_tx_proxy.pop(akey, None)
            if last_tx is not None:
                pk = last_tx[0]
                if not eff_bearer:
                    eff_bearer = last_tx[1]
        if pk and pk not in self._configs and pk not in self._clients:
            matched_pk = ""
            for ck, cl in self._clients.items():
                if getattr(cl, "name", None) == pk:
                    matched_pk = ck
                    break
            if not matched_pk:
                pk_upper = pk.upper()
                for s in self.active_sessions:
                    if s.ble_mac.upper() == pk_upper:
                        matched_pk = s.proxy_key
                        break
            if not matched_pk and akey:
                existing_aff = self._device_affinity.get(akey)
                if existing_aff is not None and existing_aff.owner_proxy:
                    matched_pk = existing_aff.owner_proxy
            pk = matched_pk
        if pk and (pk in self._configs or pk in self._clients):
            self._health_for(pk).record_ack_latency(val)
        if not akey:
            return
        aff = self._device_affinity.get(akey)
        if aff is None:
            if not pk:
                return
            aff = DeviceProxyAffinity(owner_proxy=pk, assigned_at=time.monotonic())
            put_lru(self._device_affinity, akey, aff, limit=_MAX_AFFINITY_ENTRIES)
        else:
            self._device_affinity.move_to_end(akey)
        aff.ema_ack_ms = val if aff.ema_ack_ms is None else (1.0 - _RSSI_EWMA_ALPHA) * aff.ema_ack_ms + _RSSI_EWMA_ALPHA * val
        aff.last_ack_at = time.monotonic()
        if eff_bearer:
            aff.preferred_bearer = eff_bearer
    def device_assignments_snapshot(self, now: float | None = None) -> dict[str, dict[str, Any]]:
        t = time.monotonic() if now is None else now
        out: dict[str, dict[str, Any]] = {}
        for akey, aff in self._device_affinity.items():
            out[akey] = {
                "owner_proxy": aff.owner_proxy,
                "backup_proxy": aff.backup_proxy,
                "owner_rssi": round(aff.owner_rssi, 1),
                "preferred_bearer": aff.preferred_bearer,
                "ema_ack_ms": round(aff.ema_ack_ms, 1) if aff.ema_ack_ms is not None else None,
                "age_s": round(max(0.0, t - aff.assigned_at), 1) if aff.assigned_at > 0 else None,
            }
        return out
    def _select_ordered_gatt_sessions(
        self, *, target_did: str = "", target_mac: str = ""
    ) -> list[tuple[ActiveGattSession, EspHomeProxyClient]]:
        """Rank all live GATT sessions by direct MAC hit, assigned owner proxy, and per-device RSSI."""
        sessions = self.active_sessions
        if not sessions:
            return []
        norm_mac = target_mac.strip().upper()
        if not norm_mac and target_did:
            dev = self.mesh.devices_by_did.get(target_did.strip())
            if dev is not None and dev.mac:
                norm_mac = dev.mac.strip().upper()
        owner_proxy, _backup = self.resolve_device_proxy_assignment(target_did=target_did, target_mac=norm_mac)
        dev_rssi_map = self._resolve_device_rssi_map(target_did=target_did, target_mac=norm_mac)
        now = time.monotonic()
        ranked: list[tuple[int, int, float, ActiveGattSession, EspHomeProxyClient]] = []
        for sess in sessions:
            cl = self._clients.get(sess.proxy_key)
            if cl is None or not cl.connected:
                continue
            direct_hit = 1 if (norm_mac and sess.ble_mac == norm_mac) else 0
            owner_hit = 1 if (owner_proxy and sess.proxy_key == owner_proxy) else 0
            health = self._proxy_health.get(sess.proxy_key)
            sr = health.success_rate if health is not None else 0.75
            rtt = self._effective_rtt(sess.proxy_key, cl)
            rtt_pen = min(float(rtt), 200.0) * 0.05 if isinstance(rtt, (int, float)) else 0.0
            ack_ms = health.ema_ack_ms if health is not None else None
            ack_pen = min(float(ack_ms), 2500.0) * 0.004 if isinstance(ack_ms, (int, float)) else 0.0
            target_rssi = float(sess.ema_rssi)
            if dev_rssi_map is not None:
                sample = dev_rssi_map.get(sess.proxy_key)
                if sample is not None and (now - sample.last_seen) <= _DEVICE_RSSI_TTL_S:
                    target_rssi = float(sample.ema_rssi)
            score = target_rssi + (sr - 0.5) * 16.0 - rtt_pen - ack_pen
            ranked.append((direct_hit, owner_hit, score, sess, cl))
        ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        return [(s, cl) for _d, _o, _sc, s, cl in ranked]
    def _select_adv_tx_clients(
        self, *, target_did: str = "", target_mac: str = "", retry_attempt: int = 0
    ) -> list[tuple[str, EspHomeProxyClient]]:
        """Select up to `_MAX_CONCURRENT_ADV_PROXIES` healthiest ADV-capable connected proxies."""
        now = time.monotonic()
        cluster_pri, cluster_sec = self.elect_cluster_roles(now=now)
        dev_rssi_map = self._resolve_device_rssi_map(target_did=target_did, target_mac=target_mac)
        owner_proxy, backup_proxy = self.resolve_device_proxy_assignment(
            target_did=target_did, target_mac=target_mac, require_adv_tx=True, now=now
        )
        untargeted = (not target_did and not target_mac) or dev_rssi_map is None
        ranked: list[tuple[int, float, str, EspHomeProxyClient]] = []
        for k, cl in list(self._clients.items()):
            if not (cl.connected and getattr(cl, "supports_adv_tx", False)):
                continue
            br = self._breakers.get(k)
            br_tier = 2 if (br is None or br.healthy) else (1 if br.state is BreakerState.HALF_OPEN else 0)
            health = self._proxy_health.get(k)
            sr = health.success_rate if health is not None else 0.75
            rtt = self._effective_rtt(k, cl)
            rtt_pen = min(float(rtt), 200.0) * 0.05 if isinstance(rtt, (int, float)) else 0.0
            ack_ms = health.ema_ack_ms if health is not None else None
            ack_pen = min(float(ack_ms), 2500.0) * 0.004 if isinstance(ack_ms, (int, float)) else 0.0
            score = sr * 20.0 - rtt_pen - ack_pen
            if dev_rssi_map is not None:
                sample = dev_rssi_map.get(k)
                target_rssi = (
                    sample.ema_rssi
                    if (sample is not None and (now - sample.last_seen) <= _DEVICE_RSSI_TTL_S)
                    else -105.0
                )
                score += target_rssi
            if untargeted:
                if k == cluster_pri:
                    score += 14.0 if retry_attempt == 0 else 4.0
                elif k == cluster_sec:
                    score += 14.0 if retry_attempt > 0 else 10.0
            elif retry_attempt == 0 and owner_proxy and k == owner_proxy:
                score += 4.0
            elif retry_attempt > 0 and backup_proxy and k == backup_proxy:
                score += 10.0
            ranked.append((br_tier, score, k, cl))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [(k, cl) for _, _, k, cl in ranked[:_MAX_CONCURRENT_ADV_PROXIES]]
    def _fail_gatt_tx(
        self,
        sess: ActiveGattSession,
        client: EspHomeProxyClient,
        label: str,
        exc: Exception,
        *,
        record_health: bool,
    ) -> None:
        is_current = self._sessions.get(sess.proxy_key) is sess or self._session is sess
        self.last_gatt_error = f"{label}: {exc}"
        if is_current:
            self._clear_session(proxy_key=sess.proxy_key, notify=True)
        self._record_cand_failure(sess.proxy_key, sess.ble_mac)
        if record_health:
            self._health_for(sess.proxy_key).record_gatt_tx(False)
            self._breaker_for(sess.proxy_key).record_failure()
        if is_current and hasattr(client, "ble_disconnect"):
            self._spawn_bg(client.ble_disconnect(sess.ble_addr_int), name=f"ble-disc-{sess.ble_mac}")
    async def _dispatch_adv_tx(
        self,
        net_pdus: list[bytes],
        *,
        target_did: str = "",
        target_mac: str = "",
        retry_attempt: int = 0,
    ) -> str | None:
        adv_targets = self._select_adv_tx_clients(
            target_did=target_did, target_mac=target_mac, retry_attempt=retry_attempt
        )
        if not adv_targets:
            return None

        async def _send_one_adv(pk: str, cl: EspHomeProxyClient, delay_s: float = 0.0) -> tuple[str, str] | None:
            try:
                if delay_s > 0.0:
                    await asyncio.sleep(delay_s)
                ok_any = False
                if len(net_pdus) == 1:
                    ok_any = bool(await asyncio.wait_for(cl.send_adv_mesh_pdu(net_pdus[0]), timeout=4.0))
                elif isinstance(cl, EspHomeProxyClient):
                    ok_any = bool(await asyncio.wait_for(cl.send_adv_mesh_pdu(net_pdus), timeout=4.0))
                else:
                    for net_pdu in net_pdus:
                        if await asyncio.wait_for(cl.send_adv_mesh_pdu(net_pdu), timeout=4.0):
                            ok_any = True
                if ok_any:
                    self._health_for(pk).record_adv_tx(True)
                    return (pk, cl.name)
                self._health_for(pk).record_adv_tx(False)
                return None
            except Exception as exc:
                self._health_for(pk).record_adv_tx(False)
                self._breaker_for(pk).record_failure()
                _LOGGER.warning("ESPHome ADV TX failed on %s: %s", cl.name, exc)
                return None

        tdid = target_did.strip()
        if len(adv_targets) == 1:
            hit = await _send_one_adv(*adv_targets[0])
            if hit is not None:
                hit_pk, hit_name = hit
                if tdid:
                    put_lru(self._last_tx_proxy, tdid, (hit_pk, "adv_0x2a"), 512)
                    put_lru(self._tx_diag_history, tdid, (hit_pk, "adv_0x2a"), 512)
                self.mesh_tx_total += len(net_pdus)
                return f"adv_0x2a({hit_name})"
            return None

        tasks = [
            asyncio.create_task(_send_one_adv(k, c, idx * _CO_TX_STAGGER_S))
            for idx, (k, c) in enumerate(adv_targets)
        ]
        pending: set[asyncio.Task[tuple[str, str] | None]] = set(tasks)
        adv_pairs: list[tuple[str, str]] = []
        try:
            while pending:
                tmo = _ADV_CO_TX_GRACE_S if adv_pairs else None
                done, pending = await asyncio.wait(pending, timeout=tmo, return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    break
                for t in done:
                    with contextlib.suppress(BaseException):
                        res = t.result()
                        if res is not None:
                            adv_pairs.append(res)
        except asyncio.CancelledError:
            for t in pending:
                t.cancel()
            if pending:
                with contextlib.suppress(BaseException):
                    await asyncio.gather(*pending, return_exceptions=True)
            raise
        if pending:
            async def _drain_stragglers(rem: set[asyncio.Task[tuple[str, str] | None]]) -> None:
                await asyncio.gather(*rem, return_exceptions=True)

            self._spawn_bg(_drain_stragglers(pending), name="adv-tx-straggler")
        if adv_pairs:
            if tdid:
                put_lru(self._last_tx_proxy, tdid, (adv_pairs[0][0], "adv_0x2a"), 512)
                put_lru(self._tx_diag_history, tdid, (adv_pairs[0][0], "adv_0x2a"), 512)
            self.mesh_tx_total += len(net_pdus)
            return f"adv_0x2a({','.join(name for _, name in adv_pairs)})"
        return None
    async def send_mesh_pdus_detailed(
        self,
        net_pdus: list[bytes],
        *,
        prefer_adv_fallback: bool = True,
        target_did: str = "",
        target_mac: str = "",
        prefer_bearer: str = "",
        retry_attempt: int = 0,
    ) -> tuple[bool, str, str]:
        """Transmit encrypted Mesh Network PDUs; returns `(sent, bearer, detail)`."""
        if not net_pdus:
            return False, "none", "无法构造加密 Mesh 指令包（请检查密钥与设备地址）"

        sent_via: list[str] = []

        async def _try_gatt_tx() -> None:
            failed_cand: tuple[str, str] | None = None
            failed_list: list[tuple[ActiveGattSession, EspHomeProxyClient, Exception]] = []
            for sess, client in self._select_ordered_gatt_sessions(target_did=target_did, target_mac=target_mac):
                try:
                    async with self._proxy_tx_lock(sess.proxy_key):
                        if self._sessions.get(sess.proxy_key) is not sess and self._session is not sess:
                            continue
                        await self._write_gatt_pdus_locked(sess, client, net_pdus)
                        self.mesh_tx_total += len(net_pdus)
                        self._health_for(sess.proxy_key).record_gatt_tx(True)
                        if target_did:
                            put_lru(self._last_tx_proxy, target_did.strip(), (sess.proxy_key, "gatt_proxy"), 512)
                            put_lru(self._tx_diag_history, target_did.strip(), (sess.proxy_key, "gatt_proxy"), 512)
                        sent_via.append(f"gatt_proxy({sess.ble_mac})")
                        break
                except Exception as exc:
                    _LOGGER.warning("GATT Proxy write failed: %s", exc)
                    failed_cand = (sess.proxy_key, sess.ble_mac)
                    failed_list.append((sess, client, exc))
            for f_sess, f_client, f_exc in failed_list:
                self._fail_gatt_tx(f_sess, f_client, "GATT 写入失败", f_exc, record_health=True)
            if not sent_via:
                for sess in self.active_sessions:
                    cl = self._clients.get(sess.proxy_key)
                    if cl is None or not cl.connected:
                        self._clear_session(proxy_key=sess.proxy_key, notify=True)

            if not sent_via and failed_cand is not None:
                if prefer_adv_fallback and self.has_adv_tx:
                    self._wake_gatt_manager()
                    return
                alt = self.select_best_candidate(ignore_backoff=False, exclude=failed_cand)
                if alt is not None and await self.connect_gatt_candidate(alt, timeout=4.0):
                    for sess2, cl2 in self._select_ordered_gatt_sessions(target_did=target_did, target_mac=target_mac):
                        try:
                            async with self._proxy_tx_lock(sess2.proxy_key):
                                if self._sessions.get(sess2.proxy_key) is not sess2 and self._session is not sess2:
                                    continue
                                await self._write_gatt_pdus_locked(sess2, cl2, net_pdus)
                                self.mesh_tx_total += len(net_pdus)
                                self._health_for(sess2.proxy_key).record_gatt_tx(True)
                                if target_did:
                                    put_lru(self._last_tx_proxy, target_did.strip(), (sess2.proxy_key, "gatt_proxy"), 512)
                                    put_lru(self._tx_diag_history, target_did.strip(), (sess2.proxy_key, "gatt_proxy"), 512)
                                sent_via.append(f"gatt_proxy({sess2.ble_mac})")
                                return
                        except Exception as exc:
                            self._fail_gatt_tx(sess2, cl2, "GATT 切换写入失败", exc, record_health=False)

        eff_prefer_bearer = prefer_bearer
        if not eff_prefer_bearer and retry_attempt == 0 and target_did:
            aff = self._device_affinity.get(target_did.strip())
            if (
                aff is not None
                and aff.preferred_bearer == "adv_0x2a"
                and prefer_adv_fallback
                and self.has_adv_tx
                and (time.monotonic() - max(aff.assigned_at, aff.last_ack_at)) <= _AFFINITY_STALE_S
            ):
                eff_prefer_bearer = "adv_0x2a"

        if eff_prefer_bearer == "adv_0x2a" and prefer_adv_fallback and self.has_adv_tx:
            adv_detail = await self._dispatch_adv_tx(
                net_pdus, target_did=target_did, target_mac=target_mac, retry_attempt=retry_attempt
            )
            if adv_detail:
                sent_via.append(adv_detail)
            else:
                await _try_gatt_tx()
        else:
            await _try_gatt_tx()
            if not sent_via and prefer_adv_fallback:
                adv_detail = await self._dispatch_adv_tx(
                    net_pdus, target_did=target_did, target_mac=target_mac, retry_attempt=retry_attempt
                )
                if adv_detail:
                    sent_via.append(adv_detail)

        if sent_via:
            bearer = "gatt_proxy" if sent_via[0].startswith("gatt_proxy") else "adv_0x2a"
            return True, bearer, " + ".join(sent_via)
        return (
            False,
            "none",
            "当前无可用下行通道：未连上 0x1828 GATT Proxy 节点，且 ESP32 未启用 xiaomi_mesh_adv (0x2A TX)",
        )
    async def send_mesh_pdus(
        self,
        net_pdus: list[bytes],
        *,
        prefer_adv_fallback: bool = True,
        target_did: str = "",
        target_mac: str = "",
        prefer_bearer: str = "",
        retry_attempt: int = 0,
    ) -> bool:
        """Transmit encrypted Mesh Network PDUs via GATT Proxy `0x2ADD` or optional `0x2A` ADV TX."""
        ok, _bearer, _detail = await self.send_mesh_pdus_detailed(
            net_pdus,
            prefer_adv_fallback=prefer_adv_fallback,
            target_did=target_did,
            target_mac=target_mac,
            prefer_bearer=prefer_bearer,
            retry_attempt=retry_attempt,
        )
        return ok
