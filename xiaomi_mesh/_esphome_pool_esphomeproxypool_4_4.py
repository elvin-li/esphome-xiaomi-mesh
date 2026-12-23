from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_pool', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeProxyPoolSplitMixin4:
    __slots__ = ()

    async def wait_for_gatt_ready(
        self,
        timeout: float = 12.0,
        *,
        prefer_mac: str = "",
        fail_fast_if_empty: bool = False,
    ) -> bool:
        """Wait for (or actively establish) a `0x1828` GATT Proxy session within `timeout`."""
        deadline = time.monotonic() + max(0.25, float(timeout))
        pref = prefer_mac.strip().upper()
        tried_fallback = False
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                break
            if self.has_active_gatt:
                return True
            if self._session is not None:
                self._clear_session(proxy_key=self._session.proxy_key, notify=True)
            now = time.monotonic()
            cand = self.select_best_candidate(now=now, ignore_backoff=False, prefer_mac=pref)
            if cand is None and not tried_fallback:
                cand = self.select_best_candidate(now=now, ignore_backoff=True, prefer_mac=pref)
                tried_fallback = cand is not None
            if cand is None and fail_fast_if_empty:
                return False
            if cand is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.15:
                    break
                try:
                    ok = await asyncio.wait_for(self.connect_gatt_candidate(cand, timeout=rem), timeout=rem)
                except TimeoutError:
                    ok = False
                if ok:
                    return True
            sleep_s = min(0.35, max(0.0, deadline - time.monotonic()))
            if sleep_s <= 0.0:
                break
            wake = self._gatt_wake
            if wake is not None and not wake.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(wake.wait(), timeout=sleep_s)
            else:
                await asyncio.sleep(min(sleep_s, 0.05))
        return self.has_active_gatt
    @staticmethod
    def _find_cccd_handle(ch: Any) -> int:
        cccd = int(getattr(ch, "cccd_handle", 0) or 0)
        if cccd > 0:
            return cccd
        for d in getattr(ch, "descriptors", ()) or ():
            du = str(getattr(d, "uuid", "") or "").lower()
            if du.startswith("00002902-") or du in ("2902", "0x2902"):
                return int(getattr(d, "handle", 0) or 0)
        return 0
    @classmethod
    def _resolve_gatt_handles(
        cls, services: list[Any], svc_uuid: str, in_uuid: str, out_uuid: str
    ) -> tuple[int, int, int]:
        h_in = 0
        h_out = 0
        cccd_out = 0
        for svc in services:
            if svc.uuid.lower() == svc_uuid:
                for ch in svc.characteristics:
                    u = ch.uuid.lower()
                    if u == in_uuid:
                        h_in = ch.handle
                    elif u == out_uuid:
                        h_out = ch.handle
                        cccd_out = cls._find_cccd_handle(ch)
        return h_in, h_out, cccd_out
    @staticmethod
    async def _enable_gatt_notify(
        client: EspHomeProxyClient,
        addr_int: int,
        h_out: int,
        cccd_out: int,
        *,
        mac: str,
        label: str,
        notify_timeout: float,
        cccd_timeout: float,
    ) -> None:
        await client.ble_start_notify(addr_int, h_out, enable=True, timeout=notify_timeout)
        # ESPHome v3 REMOTE_CACHING proxies require client-side CCCD 0x2902 write;
        # tolerate missing CCCD or rejected writes after ble_start_notify succeeds.
        if cccd_out and getattr(client, "supports_remote_caching", True):
            try:
                await client.ble_write_descriptor(addr_int, cccd_out, b"\x01\x00", timeout=cccd_timeout)
            except Exception as exc:
                ble_addrs = getattr(client, "ble_connected_addrs", None)
                if ble_addrs is not None and addr_int not in ble_addrs:
                    raise
                _LOGGER.debug(
                    "Ignoring %s CCCD 0x2902 write error on %s handle %d: %s",
                    label,
                    mac,
                    cccd_out,
                    exc,
                )
        elif not cccd_out:
            _LOGGER.debug("%s notify char on %s has no CCCD 0x2902 descriptor; continuing", label, mac)
    async def provision_pb_gatt(
        self,
        ble_mac: str,
        *,
        pri_address: int,
        proxy_key: str = "",
        address_type: int | None = None,
        step_timeout: float = 10.0,
        resolve_address: Callable[[int, int], int] | None = None,
    ) -> ProvisioningResult:
        """Provision a standard SIG Mesh `0x1827` PB-GATT device via an online ESPHome proxy."""
        if not self.mesh.keys_ready:
            raise ProvisioningError("Mesh NetKey / AppKey 未就绪，请先生成本地离线密钥或导入密钥")
        mac = ble_mac.strip().upper()
        if not mac:
            raise ProvisioningError("BLE MAC 不能为空")
        addr_int = mac_str_to_int(mac)

        async with self._prov_lock:
            self._provisioning = True
            try:
                seen = self._nearby_unprov_sig.get(mac)
                chosen_key = proxy_key.strip() or (str(seen.get("proxy") or "") if seen else "")
                atype = int(address_type) if address_type is not None else (int(seen.get("address_type", 0)) if seen else 0)

                candidates: list[tuple[str, EspHomeProxyClient]] = []
                seen_pks: set[str] = set()
                if chosen_key:
                    cl0 = self._clients.get(chosen_key)
                    if cl0 is not None and cl0.connected and self._client_slot_tier(cl0) > 0:
                        candidates.append((chosen_key, cl0))
                        seen_pks.add(chosen_key)
                rssi_map = self._resolve_device_rssi_map(target_mac=mac)
                now_pb = time.monotonic()
                ranked = sorted(
                    (
                        (
                            self._client_slot_tier(cl),
                            (
                                float(rssi_map[k].ema_rssi)
                                if (rssi_map and k in rssi_map and (now_pb - rssi_map[k].last_seen) <= _DEVICE_RSSI_TTL_S)
                                else -95.0
                            ),
                            cl.connections_free,
                            k,
                            cl,
                        )
                        for k, cl in self._clients.items()
                        if k not in seen_pks and cl.connected and self._client_slot_tier(cl) > 0
                    ),
                    key=lambda x: (x[0], x[1], x[2]),
                    reverse=True,
                )
                for _t, _r, _f, k, cl in ranked[:3]:
                    candidates.append((k, cl))
                if not candidates:
                    raise ProvisioningError("当前没有在线且有空闲 BLE 连接槽的 ESPHome 蓝牙代理")

                sel_key = ""
                sel_client: EspHomeProxyClient | None = None
                mtu = 23
                h_in = 0
                h_out = 0
                cccd_out = 0
                q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)
                last_exc: Exception | None = None

                # Hold _connect_lock strictly for connect + GATT service discovery across top ranked proxies.
                for idx, (cand_key, cand_client) in enumerate(candidates[:3]):
                    async with self._connect_lock:
                        ble_ok = False
                        try:
                            mtu = await cand_client.ble_connect(addr_int, address_type=atype, timeout=15.0)
                            ble_ok = True
                            services = await cand_client.ble_get_services(addr_int, timeout=10.0)
                            h_in, h_out, cccd_out = self._resolve_gatt_handles(
                                services, GATT_PROV_SERVICE_UUID, GATT_PROV_DATA_IN_UUID, GATT_PROV_DATA_OUT_UUID
                            )
                            if not h_in or not h_out:
                                raise ProvisioningError(
                                    "该设备未暴露标准 SIG Mesh PB-GATT (0x1827 / 0x2ADB / 0x2ADC) 服务；"
                                    "如果是小米原厂 Mesh 设备，请先用米家 App / XiaomiHub 入网后再导入密钥"
                                )
                            sel_key, sel_client = cand_key, cand_client
                            break
                        except asyncio.CancelledError:
                            if ble_ok:
                                with contextlib.suppress(BaseException):
                                    await finish_cleanup(cand_client.ble_disconnect(addr_int), grace=2.0)
                            raise
                        except Exception as exc:
                            last_exc = exc
                            if ble_ok:
                                with contextlib.suppress(BaseException):
                                    await finish_cleanup(cand_client.ble_disconnect(addr_int), grace=2.0)
                            if isinstance(exc, ProvisioningError) and idx == len(candidates[:3]) - 1:
                                raise
                if sel_client is None:
                    assert last_exc is not None
                    if isinstance(last_exc, ProvisioningError):
                        raise last_exc
                    raise ProvisioningError(f"PB-GATT 连接失败: {last_exc}") from last_exc

                try:
                    self._prov_hook = (sel_key, addr_int, h_out, q, make_prov_sar_assembler())
                    await self._enable_gatt_notify(
                        sel_client,
                        addr_int,
                        h_out,
                        cccd_out,
                        mac=mac,
                        label="PB-GATT 0x2ADC",
                        notify_timeout=6.0,
                        cccd_timeout=4.0,
                    )
                    eff_mtu = max(23, int(mtu or 23))

                    async def _write_pdu(pdu: bytes) -> None:
                        chunks = frame_prov_pdu(pdu, mtu=eff_mtu)
                        for c_idx, chunk in enumerate(chunks):
                            if c_idx > 0 and chunks[c_idx - 1] and (chunks[c_idx - 1][0] >> 6) in (1, 2):
                                await asyncio.sleep(0.012)
                            await sel_client.ble_write_gatt(addr_int, h_in, chunk, response=False)

                    async def _recv_pdu(tmo: float) -> bytes:
                        try:
                            data = await asyncio.wait_for(q.get(), timeout=tmo)
                        except TimeoutError as exc:
                            raise ProvisioningError(f"等待设备 PB-GATT 响应超时 ({tmo:.0f}s)") from exc
                        if not data:
                            raise ProvisioningError("配网过程中蓝牙连接意外断开")
                        return data

                    prov = PbGattProvisioner(
                        net_key=self.mesh.net_key,
                        iv_index=self.mesh.iv_index,
                        pri_address=pri_address,
                        flags=0x02 if self.mesh.iv_update_in_progress else 0x00,
                        step_timeout=step_timeout,
                        resolve_address=resolve_address,
                    )
                    res = await prov.run(_write_pdu, _recv_pdu)
                    self._nearby_unprov_sig.pop(mac, None)
                    return res
                finally:
                    self._prov_hook = None
                    with contextlib.suppress(BaseException):
                        await finish_cleanup(sel_client.ble_disconnect(addr_int), grace=3.0)
            finally:
                self._provisioning = False
    async def _setup_gatt_session(
        self,
        client: EspHomeProxyClient,
        cand: ProxyCandidate,
        addr_int: int,
        *,
        use_cache: bool,
        cached_handles: tuple[int, int, int] | None,
        deadline: float,
    ) -> ActiveGattSession | None:
        """Connect, discover/reuse handles, enable notify, and apply Blacklist filter."""
        def _budget(cap: float) -> float:
            rem = deadline - time.monotonic()
            if rem <= 0.2:
                raise TimeoutError("GATT connect budget exhausted")
            return min(cap, rem)

        ble_connected = False
        try:
            mtu = await client.ble_connect(
                addr_int,
                address_type=cand.address_type,
                use_cache=use_cache,
                timeout=_budget(10.0),
            )
            ble_connected = True
            if use_cache and cached_handles is not None:
                h_in, h_out, cccd_out = cached_handles
            else:
                services = await client.ble_get_services(addr_int, timeout=_budget(8.0))
                h_in, h_out, cccd_out = self._resolve_gatt_handles(
                    services, GATT_PROXY_SERVICE_UUID, GATT_PROXY_DATA_IN_UUID, GATT_PROXY_DATA_OUT_UUID
                )
                if not h_in or not h_out:
                    self.last_gatt_error = f"{cand.ble_mac} 缺少 0x1828/0x2ADD/0x2ADE 特征"
                    await client.ble_disconnect(addr_int)
                    return None
                put_lru(self._gatt_handle_cache, cand.ble_mac, (h_in, h_out, cccd_out), limit=_MAX_GATT_HANDLE_CACHE)

            sess = ActiveGattSession(
                proxy_key=cand.proxy_key,
                ble_mac=cand.ble_mac,
                ble_addr_int=addr_int,
                mtu=max(23, mtu),
                handle_data_in=h_in,
                handle_data_out=h_out,
                connected_at=time.monotonic(),
            )
            await self._enable_gatt_notify(
                client,
                addr_int,
                h_out,
                cccd_out,
                mac=cand.ble_mac,
                label="GATT Proxy 0x2ADE",
                notify_timeout=_budget(5.0),
                cccd_timeout=_budget(4.0),
            )

            # Initialize Mesh Proxy Filter to Blacklist (accept all) on 0x2ADD (required for session readiness)
            filter_pdu = self.mesh.build_proxy_set_filter_type_pdu(PROXY_FILTER_BLACKLIST)
            if filter_pdu:
                async with self._proxy_tx_lock(cand.proxy_key):
                    await asyncio.wait_for(
                        client.ble_write_gatt(addr_int, h_in, filter_pdu, response=False),
                        timeout=_budget(4.0),
                    )
            return sess
        except asyncio.CancelledError:
            ble_addrs = getattr(client, "ble_connected_addrs", None)
            if ble_connected or (isinstance(ble_addrs, (set, frozenset)) and addr_int in ble_addrs):
                with contextlib.suppress(BaseException):
                    await finish_cleanup(client.ble_disconnect(addr_int), grace=2.0)
            raise
        except Exception:
            ble_addrs = getattr(client, "ble_connected_addrs", None)
            if ble_connected or (isinstance(ble_addrs, (set, frozenset)) and addr_int in ble_addrs):
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(client.ble_disconnect(addr_int), timeout=1.5)
            raise
    async def connect_gatt_candidate(
        self,
        cand: ProxyCandidate,
        *,
        timeout: float | None = None,
        as_secondary: bool = False,
        replace_primary: bool = False,
    ) -> bool:
        """Establish SIG Mesh GATT Proxy (`0x1828`) session through an ESPHome proxy."""
        budget = 18.0 if timeout is None else max(1.0, float(timeout))
        deadline = time.monotonic() + budget
        async with self._connect_lock:
            if as_secondary:
                existing = self._sessions.get(cand.proxy_key)
                if existing is not None:
                    ex_cl = self._clients.get(existing.proxy_key)
                    if ex_cl is not None and ex_cl.connected:
                        return True
                    self._clear_session(proxy_key=cand.proxy_key, notify=False)
                if len(self._sessions) >= self._max_gatt_sessions:
                    return False
                if any(s.ble_mac == cand.ble_mac for s in self.active_sessions):
                    return False
            elif self._session is not None and not replace_primary:
                cur_cl = self._clients.get(self._session.proxy_key)
                if cur_cl is not None and cur_cl.connected:
                    return True
                self._clear_session(proxy_key=self._session.proxy_key, notify=True)
            client = self._clients.get(cand.proxy_key)
            conn_gen = self._client_generations.get(cand.proxy_key)
            if client is None or not client.connected or self._client_slot_tier(client) <= 0:
                return False

            breaker = self._breaker_for(cand.proxy_key)
            health = self._health_for(cand.proxy_key)
            if not breaker.acquire():
                return False

            addr_int = mac_str_to_int(cand.ble_mac)
            cached = self._gatt_handle_cache.get(cand.ble_mac)
            can_use_cache = bool(
                cached is not None and cached[2] > 0 and getattr(client, "supports_remote_caching", False)
            )
            try:
                async def _attempt_setup(use_cache_flag: bool) -> ActiveGattSession | None:
                    return await self._setup_gatt_session(
                        client,
                        cand,
                        addr_int,
                        use_cache=use_cache_flag,
                        cached_handles=cached if use_cache_flag else None,
                        deadline=deadline,
                    )

                sess: ActiveGattSession | None = None
                try:
                    sess = await _attempt_setup(can_use_cache)
                except EspHomeApiError as exc:
                    if can_use_cache:
                        self._gatt_handle_cache.pop(cand.ble_mac, None)
                    stale = _is_stale_gatt_connect_error(exc, client) and (
                        (deadline - time.monotonic()) > (_STALE_GATT_RETRY_DELAY_S + 0.25)
                    )
                    if stale:
                        _LOGGER.debug(
                            "Stale GATT connect error on %s -> %s (%s); disconnecting and retrying once",
                            cand.proxy_key,
                            cand.ble_mac,
                            exc,
                        )
                        with contextlib.suppress(Exception):
                            await client.ble_disconnect(addr_int)
                        await asyncio.sleep(_STALE_GATT_RETRY_DELAY_S)
                    if can_use_cache or stale:
                        sess = await _attempt_setup(False)
                    else:
                        raise

                if sess is None:
                    self._record_cand_failure(cand.proxy_key, cand.ble_mac)
                    health.record_outcome(False)
                    breaker.record_failure()
                    return False

                ble_addrs = getattr(client, "ble_connected_addrs", None)
                if not client.connected or (ble_addrs is not None and addr_int not in ble_addrs):
                    if client.connected and hasattr(client, "ble_disconnect"):
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(client.ble_disconnect(addr_int), timeout=2.0)
                    self._record_cand_failure(cand.proxy_key, cand.ble_mac)
                    health.record_outcome(False)
                    breaker.record_failure()
                    return False

                if not self._owns_client(cand.proxy_key, client, conn_gen):
                    if client.connected and hasattr(client, "ble_disconnect"):
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(client.ble_disconnect(addr_int), timeout=2.0)
                    return False

                prev_primary = self._session if (replace_primary and self._session is not None and self._session.proxy_key != cand.proxy_key) else None
                prev_sess = self._sessions.get(cand.proxy_key)
                if prev_sess is not None and prev_sess.ble_addr_int != sess.ble_addr_int:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(client.ble_disconnect(prev_sess.ble_addr_int), timeout=2.0)
                sess.rssi = cand.rssi
                sess.ema_rssi = cand.ema_rssi if cand.ema_rssi is not None else float(cand.rssi)
                sess.generation = conn_gen or 0
                self._sessions[cand.proxy_key] = sess
                if conn_gen is not None:
                    self._session_generations[cand.proxy_key] = conn_gen
                else:
                    self._session_generations.pop(cand.proxy_key, None)
                became_primary = (self._session is None) or replace_primary
                if became_primary:
                    self._session = sess
                    self._primary_key = sess.proxy_key
                if prev_primary is not None:
                    self._sessions.pop(prev_primary.proxy_key, None)
                    prev_cl = self._clients.get(prev_primary.proxy_key)
                    if prev_cl is not None and prev_cl.connected and hasattr(prev_cl, "ble_disconnect"):
                        self._spawn_bg(
                            asyncio.wait_for(prev_cl.ble_disconnect(prev_primary.ble_addr_int), timeout=2.0),
                            name=f"gatt_roam_disc_{prev_primary.proxy_key}",
                        )
                self._clear_cand_failure(cand.proxy_key, cand.ble_mac)
                health.record_outcome(True)
                breaker.record_success()
                self.last_gatt_error = ""
                _LOGGER.info(
                    "Mesh GATT Proxy %s ready via %s -> %s (RSSI %d dBm, MTU %d)",
                    "secondary" if not became_primary else "primary",
                    cand.proxy_key,
                    cand.ble_mac,
                    cand.rssi,
                    sess.mtu,
                )
                if became_primary and self._on_gatt_connected is not None:
                    with contextlib.suppress(Exception):
                        self._on_gatt_connected(sess)
                return True
            except asyncio.CancelledError:
                ble_addrs = getattr(client, "ble_connected_addrs", None)
                if client.connected and isinstance(ble_addrs, (set, frozenset)) and addr_int in ble_addrs:
                    self._spawn_bg(
                        asyncio.wait_for(client.ble_disconnect(addr_int), timeout=1.5),
                        name=f"gatt_cancel_disc_{cand.proxy_key}",
                    )
                self._clear_session(proxy_key=cand.proxy_key, notify=False)
                breaker.release()
                raise
            except (TimeoutError, EspHomeApiError, Exception) as exc:
                ble_addrs = getattr(client, "ble_connected_addrs", None)
                if client.connected and isinstance(ble_addrs, (set, frozenset)) and addr_int in ble_addrs:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(client.ble_disconnect(addr_int), timeout=1.5)
                self.last_gatt_error = f"{cand.proxy_key} -> {cand.ble_mac}: {exc}"
                _LOGGER.warning("GATT Proxy connect failed (%s -> %s): %s", cand.proxy_key, cand.ble_mac, exc)
                self._clear_session(proxy_key=cand.proxy_key, notify=False)
                self._record_cand_failure(cand.proxy_key, cand.ble_mac)
                health.record_outcome(False)
                breaker.record_failure()
                return False
    async def _write_gatt_pdus_locked(self, sess: ActiveGattSession, client: EspHomeProxyClient, net_pdus: list[bytes]) -> None:
        first = True
        for net_pdu in net_pdus:
            for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=sess.mtu):
                if not first:
                    await asyncio.sleep(0.012)
                first = False
                await asyncio.wait_for(
                    client.ble_write_gatt(
                        sess.ble_addr_int,
                        sess.handle_data_in,
                        chunk,
                        response=False,
                    ),
                    timeout=5.0,
                )
        sess.last_tx_at = time.monotonic()
    def _resolve_device_rssi_map(
        self, *, target_did: str = "", target_mac: str = ""
    ) -> dict[str, ProxyRssiSample] | None:
        did = target_did.strip()
        mac = target_mac.strip().upper()
        if did and did in self._device_proxy_rssi:
            return self._device_proxy_rssi[did]
        if mac:
            if mac in self._device_proxy_rssi:
                return self._device_proxy_rssi[mac]
            dev = self.mesh.devices_by_mac.get(mac)
            if dev is not None and dev.did in self._device_proxy_rssi:
                return self._device_proxy_rssi[dev.did]
        if did:
            dev = self.mesh.devices_by_did.get(did)
            if dev is not None and dev.mac:
                dmac = dev.mac.strip().upper()
                if dmac in self._device_proxy_rssi:
                    return self._device_proxy_rssi[dmac]
        return None
