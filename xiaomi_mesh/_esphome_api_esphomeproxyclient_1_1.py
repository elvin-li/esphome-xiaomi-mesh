from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_api', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeProxyClientSplitMixin1:
    __slots__ = ()

    def _reset_session_state(self) -> None:
        self._connected = False
        self._closing = False
        self._peer_disconnecting = False
        self._disconnect_fired = False
        self._ble_connected_addrs.clear()
        self._rx_queue.clear()
        self._codec = None
        self._reader_buf = None
        self.connections_free = 0
        self.connections_limit = 0
        self.connections_reported = False
        self.server_keepalive_interval = 0
        self.scanner_state = None
        self.scanner_mode = None
        self.scanner_configured_mode = None
        self.subscription_confirmed = False
        self.subscription_conflict = False
        self.last_ble_error = 0
    @property
    def connected(self) -> bool:
        return self._connected
    @property
    def ble_connected_addrs(self) -> frozenset[int]:
        return frozenset(self._ble_connected_addrs)
    @property
    def supports_active_ble(self) -> bool:
        """True if the node advertises active BLE proxy connections capability."""
        return bool(self.device_info.bluetooth_proxy_feature_flags & BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS)
    @property
    def supports_remote_caching(self) -> bool:
        """True if the node advertises v3 remote GATT service caching capability."""
        return bool(self.device_info.bluetooth_proxy_feature_flags & BLE_PROXY_FEATURE_REMOTE_CACHING)
    @property
    def supports_scanner_state(self) -> bool:
        """True if the node advertises Bluetooth scanner state and mode reporting (`FEATURE_STATE_AND_MODE`)."""
        return bool(self.device_info.bluetooth_proxy_feature_flags & FEATURE_STATE_AND_MODE)
    @property
    def supports_adv_tx(self) -> bool:
        """True if ESPHome node exposes `send_mesh_pdu` service (optional 0x2A ADV component)."""
        return "send_mesh_pdu" in self.services
    def _record_rtt(self, rtt_ms: float) -> None:
        sample = max(0.0, float(rtt_ms))
        if self.rtt_ms is None or (self.rtt_ms >= 35.0 and sample < 35.0):
            self.rtt_ms = sample
        else:
            self.rtt_ms = (1.0 - _RTT_EWMA_ALPHA) * self.rtt_ms + _RTT_EWMA_ALPHA * sample
    def _fire_disconnect(self, reason: str) -> None:
        if self._disconnect_fired or self._closing:
            return
        self._disconnect_fired = True
        if self._on_disconnect is not None:
            with contextlib.suppress(Exception):
                self._on_disconnect(self.name, reason)
    def _spawn_bg(self, coro: Awaitable[object], *, name: str = "") -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if asyncio.iscoroutine(coro):
                coro.close()
            return
        task = loop.create_task(coro, name=name or None)
        self._bg_tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._bg_tasks.discard(t)
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()

        task.add_done_callback(_done)
    async def _send_control_reply(self, msg_type: int, payload: bytes, *, close_after: bool = False) -> None:
        with contextlib.suppress(Exception):
            await self._write_and_drain([(msg_type, payload)], timeout=3.0, allow_closing=close_after)
        if close_after:
            self._connected = False
            self._fire_disconnect("peer requested disconnect")
            await self.close()
    async def connect(self, timeout: float = 10.0) -> EspHomeDeviceInfo:
        """Connect, perform optional Noise NNpsk0 handshake, Hello, DeviceInfo & service list."""
        self._reset_session_state()
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port),
                timeout=timeout,
            )
            rbuf = getattr(self._reader, "_buffer", None)
            self._reader_buf = rbuf if isinstance(rbuf, bytearray) else None
            configure_tcp_socket(self._writer)
            self._enc_cs = None
            self._dec_cs = None
            if _NATIVE_STREAM_CODEC is not None:
                self._codec = _NATIVE_STREAM_CODEC(bool(self.noise_psk))
            if self.noise_psk:
                await asyncio.wait_for(self._noise_handshake(), timeout=timeout)

            self._connected = True
            self._rx_task = asyncio.create_task(self._rx_loop(), name=f"esphome-rx-{self.name}")

            hello_pb = (
                pb_field_str(1, self.client_info)
                + pb_field_varint(2, 1)
                + pb_field_varint(3, 10)
            )
            t0 = time.monotonic()
            hello_resp = await self._request_one(MSG_HELLO_REQ, hello_pb, MSG_HELLO_RESP, timeout=timeout)
            self._record_rtt((time.monotonic() - t0) * 1000.0)
            api_maj, api_min, server_name = 1, 10, self.name
            for fnum, wtype, val in pb_iter_views(hello_resp):
                if fnum == 1 and wtype == 0:
                    api_maj = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    api_min = int(val)  # type: ignore[arg-type]
                elif fnum == 4 and wtype == 2:
                    server_name = _decode_utf8(val) or server_name  # type: ignore[arg-type]
                elif fnum == 5 and wtype == 0:
                    self.server_keepalive_interval = int(val)  # type: ignore[arg-type]

            if (api_maj, api_min) < (1, 10):
                with contextlib.suppress(TimeoutError):
                    await self._request_one(MSG_CONNECT_REQ, b"", MSG_CONNECT_RESP, timeout=3.0)

            t_info = time.monotonic()
            info_raw = await self._request_one(MSG_DEVICE_INFO_REQ, b"", MSG_DEVICE_INFO_RESP, timeout=timeout)
            self._record_rtt((time.monotonic() - t_info) * 1000.0)
            name, mac, ver, bt_flags, bt_mac = server_name, "", "", 0, ""
            for fnum, wtype, val in pb_iter_views(info_raw):
                if fnum == 2 and wtype == 2:
                    name = _decode_utf8(val) or name  # type: ignore[arg-type]
                elif fnum == 3 and wtype == 2:
                    mac = _decode_utf8(val)  # type: ignore[arg-type]
                elif fnum == 4 and wtype == 2:
                    ver = _decode_utf8(val)  # type: ignore[arg-type]
                elif fnum == 15 and wtype == 0:
                    bt_flags = int(val)  # type: ignore[arg-type]
                elif fnum == 18 and wtype == 2:
                    bt_mac = _decode_utf8(val)  # type: ignore[arg-type]

            self.name = name or self.name
            self.device_info = EspHomeDeviceInfo(
                name=self.name,
                mac_address=mac,
                esphome_version=ver,
                bluetooth_proxy_feature_flags=bt_flags,
                bluetooth_mac_address=bt_mac,
                api_version_major=api_maj,
                api_version_minor=api_min,
            )

            await self._discover_services(timeout=min(timeout, 5.0))
            self._ping_task = asyncio.create_task(self._ping_loop(), name=f"esphome-ping-{self.name}")
            self.last_error = ""
            return self.device_info
        except asyncio.CancelledError:
            await self.close()
            raise
        except Exception as exc:
            self.last_error = str(exc)
            await self.close()
            raise EspHomeApiError(f"{self.name}: {exc}") from exc
    async def _noise_handshake(self) -> None:
        assert self._reader is not None and self._writer is not None
        codec = self._codec
        if codec is not None:
            try:
                init_bytes = codec.start_handshake(self.noise_psk)  # type: ignore[attr-defined]
            except ValueError as exc:
                raise EspHomeApiError(str(exc)) from exc
            self._writer.write(init_bytes)
            await self._writer.drain()
            while True:
                chunk = await self._reader.read(4096)
                if not chunk:
                    raise EspHomeApiError("EOF during Noise handshake")
                try:
                    done = codec.complete_handshake(chunk)  # type: ignore[attr-defined]
                except ValueError as exc:
                    raise EspHomeApiError(str(exc)) from exc
                if done:
                    try:
                        trailing = codec.feed_bytes(b"")  # type: ignore[attr-defined]
                    except ValueError as exc:
                        raise EspHomeApiError(str(exc)) from exc
                    for mt, pl in trailing:
                        self._rx_queue.append((int(mt), pl))
                    return

        psk = decode_noise_psk(self.noise_psk)
        hs = NoiseNNpsk0Handshake(psk, initiator=True)
        msg1 = hs.write_message_1(b"")
        frame1_hdr = _ST_NOISE_FRAME_HDR.pack(0x01, len(msg1) + 1)
        self._writer.write(NOISE_CLIENT_HELLO + frame1_hdr + b"\x00" + msg1)
        await self._writer.drain()

        srv_hello = await self._read_noise_raw_frame()
        if not srv_hello or srv_hello[0] != 0x01:
            raise EspHomeApiError("invalid Noise ServerHello from ESPHome")

        srv_hs = await self._read_noise_raw_frame()
        if not srv_hs:
            raise EspHomeApiError("empty Noise handshake response")
        if srv_hs[0] != 0x00:
            raise EspHomeApiError(f"Noise handshake rejected: {_decode_utf8(srv_hs[1:])}")
        _, self._enc_cs, self._dec_cs = hs.read_message_2(memoryview(srv_hs)[1:])
    async def _read_noise_raw_frame(self) -> bytes:
        assert self._reader is not None
        hdr = await self._reader.readexactly(3)
        if hdr[0] == 0x00:
            raise EspHomeApiError("device uses plaintext API; clear noise_psk to connect")
        if hdr[0] != 0x01:
            raise EspHomeApiError(f"unexpected Noise indicator byte: 0x{hdr[0]:02x}")
        length = (hdr[1] << 8) | hdr[2]
        return await self._reader.readexactly(length)
    async def _finish_varint_stream(self, first_byte: int, second_byte: int | None = None) -> int:
        assert self._reader is not None
        result = first_byte & 0x7F
        shift = 7
        if (first_byte & 0x80) == 0:
            return result
        if second_byte is not None:
            result |= (second_byte & 0x7F) << shift
            if (second_byte & 0x80) == 0:
                return result
            shift += 7
        while shift <= 21:
            b = (await self._reader.readexactly(1))[0]
            result |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                return result
            shift += 7
        raise EspHomeApiError("plaintext varint overflow")
    async def _read_packet(self) -> tuple[int, bytes | memoryview]:
        assert self._reader is not None
        codec = self._codec
        if codec is not None:
            while not self._rx_queue:
                chunk = await self._reader.read(16384)
                if not chunk:
                    raise asyncio.IncompleteReadError(b"", 1)
                try:
                    frames = codec.feed_bytes(chunk)  # type: ignore[attr-defined]
                except ValueError as exc:
                    raise EspHomeApiError(str(exc)) from exc
                if len(chunk) > 4096 and self._reader_buf is not None:
                    shrink_drained_bytearray(self._reader_buf)
                for mt, pl in frames:
                    self._rx_queue.append((int(mt), pl))
            msg_type, payload = self._rx_queue.popleft()
            if len(payload) > 65535:
                raise EspHomeApiError(f"frame too large: {len(payload)}")
            return msg_type, payload

        if self._dec_cs is not None:
            ct = await self._read_noise_raw_frame()
            plain = self._dec_cs.decrypt_with_ad(b"", ct)
            if len(ct) > 4096 and self._reader_buf is not None:
                shrink_drained_bytearray(self._reader_buf)
            if len(plain) < 4:
                raise EspHomeApiError("decrypted Noise frame too short")
            msg_type, msg_len = _ST_NOISE_DATA_HDR.unpack_from(plain, 0)
            if 4 + msg_len > len(plain):
                raise EspHomeApiError(f"truncated Noise payload ({len(plain) - 4} < {msg_len})")
            return msg_type, memoryview(plain)[4 : 4 + msg_len]

        # Plaintext frames have >= 3 bytes: [0x00][varint_len][varint_type]
        try:
            hdr = await self._reader.readexactly(3)
        except asyncio.IncompleteReadError as exc:
            if exc.partial and exc.partial[0] == 0x01:
                raise EspHomeApiError("device requires Noise encryption key") from exc
            raise
        preamble, b1, b2 = hdr[0], hdr[1], hdr[2]
        if preamble == 0x01:
            raise EspHomeApiError("device requires Noise encryption key")
        if preamble != 0x00:
            raise EspHomeApiError(f"invalid plaintext preamble: 0x{preamble:02x}")
        if (b1 & 0x80) == 0 and (b2 & 0x80) == 0:
            msg_len = b1
            msg_type = b2
        elif (b1 & 0x80) == 0:
            msg_len = b1
            msg_type = await self._finish_varint_stream(b2)
        else:
            msg_len = await self._finish_varint_stream(b1, b2)
            msg_type = await self._finish_varint_stream((await self._reader.readexactly(1))[0])
        if msg_len > 65535:
            raise EspHomeApiError(f"frame too large: {msg_len}")
        payload = await self._reader.readexactly(msg_len) if msg_len else b""
        if msg_len > 4096 and self._reader_buf is not None:
            shrink_drained_bytearray(self._reader_buf)
        return msg_type, payload
    def _send_packet(self, msg_type: int, payload: bytes, *, allow_closing: bool = False) -> None:
        if (not self._connected and not allow_closing) or self._writer is None:
            raise EspHomeApiError("not connected")
        if len(payload) > 65500:
            raise EspHomeApiError(f"payload too large: {len(payload)}")
        codec = self._codec
        if codec is not None:
            try:
                wire = codec.encode_frame(int(msg_type), payload if isinstance(payload, bytes) else bytes(payload))  # type: ignore[attr-defined]
            except ValueError as exc:
                raise EspHomeApiError(str(exc)) from exc
            self._writer.write(wire)
            return
        if self._enc_cs is not None:
            data_hdr = _ST_NOISE_DATA_HDR.pack(msg_type & 0xFFFF, len(payload) & 0xFFFF)
            ct = self._enc_cs.encrypt_with_ad(b"", data_hdr if not payload else data_hdr + payload)
            self._writer.write(_ST_NOISE_FRAME_HDR.pack(0x01, len(ct)) + ct)
        else:
            hdr = b"\x00" + pb_encode_varint(len(payload)) + pb_encode_varint(msg_type)
            self._writer.write(hdr if not payload else hdr + payload)
    async def _write_and_drain(
        self,
        packets: list[tuple[int, bytes]],
        *,
        timeout: float = 10.0,
        allow_closing: bool = False,
    ) -> None:
        async with self._write_lock:
            if (not self._connected and not allow_closing) or self._writer is None:
                raise EspHomeApiError("not connected")
            for msg_type, payload in packets:
                self._send_packet(msg_type, payload, allow_closing=allow_closing)
            await asyncio.wait_for(self._writer.drain(), timeout=timeout)
    async def _request_one(self, req_type: int, payload: bytes, resp_type: int, timeout: float = 5.0) -> bytes:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bytes] = loop.create_future()
        self._pending_one.setdefault(resp_type, collections.deque()).append(fut)
        try:
            await self._write_and_drain([(req_type, payload)], timeout=timeout)
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            q = self._pending_one.get(resp_type)
            if q is not None:
                with contextlib.suppress(ValueError):
                    q.remove(fut)
                if not q:
                    self._pending_one.pop(resp_type, None)
    async def ping(self, timeout: float = 3.0) -> float:
        """Send one live PingRequest and return measured round-trip latency in ms."""
        t0 = time.monotonic()
        await self._request_one(MSG_PING_REQ, b"", MSG_PING_RESP, timeout=timeout)
        rtt_ms = (time.monotonic() - t0) * 1000.0
        self._record_rtt(rtt_ms)
        return rtt_ms
    async def _discover_services(self, timeout: float = 5.0) -> None:
        loop = asyncio.get_running_loop()
        self.services.clear()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending_list_services = fut
        try:
            await self._write_and_drain([(MSG_LIST_ENTITIES_REQ, b"")], timeout=timeout)
            await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            pass
        finally:
            if self._pending_list_services is fut:
                self._pending_list_services = None
    def _cancel_subscription_watchdog(self) -> None:
        task = self._sub_watchdog_task
        self._sub_watchdog_task = None
        if task is not None and not task.done():
            task.cancel()
    def _arm_subscription_watchdog(self) -> None:
        self._cancel_subscription_watchdog()
        if not self.supports_scanner_state or not self._connected or self._closing or self.subscription_confirmed:
            return
        task = asyncio.create_task(
            self._subscription_watchdog_loop(),
            name=f"esphome-adv-watchdog-{self.name}",
        )
        self._sub_watchdog_task = task

        def _done(t: asyncio.Task) -> None:
            if self._sub_watchdog_task is t:
                self._sub_watchdog_task = None
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()

        task.add_done_callback(_done)
    async def _subscription_watchdog_loop(self) -> None:
        """Retry BLE advertisement subscribe briefly after connect, then yield if HA holds the slot."""
        attempt = 0
        delays = self._sub_retry_delays or _SUBSCRIPTION_RETRY_DELAYS
        max_retries = max(1, int(self._sub_max_retries or 3))
        try:
            while self._connected and not self._closing and not self.subscription_confirmed and attempt < max_retries:
                delay = delays[min(attempt, len(delays) - 1)]
                await asyncio.sleep(delay)
                if not self._connected or self._closing or self.subscription_confirmed:
                    return
                self.subscription_conflict = True
                if attempt == 0:
                    _LOGGER.warning(
                        "%s: no BluetoothScannerStateResponse %.0fs after subscribing; "
                        "another client or stale session may hold the single BLE advertisement subscriber slot; resubscribing",
                        self.name,
                        delay,
                    )
                else:
                    _LOGGER.debug(
                        "%s: awaiting BluetoothScannerStateResponse (attempt %d); resubscribing",
                        self.name,
                        attempt + 1,
                    )
                try:
                    await self._write_and_drain(
                        [(MSG_BLE_SUB_ADV_REQ, pb_field_varint(1, BLE_ADV_FLAG_RAW))],
                        timeout=5.0,
                    )
                except EspHomeApiError as exc:
                    _LOGGER.debug("%s: advertisement resubscribe stopped: %s", self.name, exc)
                    return
                except Exception as exc:
                    _LOGGER.debug("%s: advertisement resubscribe failed (%s); retrying", self.name, exc)
                attempt += 1
            if self._connected and not self._closing and not self.subscription_confirmed:
                self.subscription_conflict = True
                _LOGGER.warning(
                    "%s: stopping BLE advertisement resubscribe after %d attempts to avoid "
                    "interrupting another active client (such as HA's ESPHome Bluetooth proxy pipeline); "
                    "use HA integration mode to share HA's Bluetooth stack without conflict",
                    self.name,
                    attempt,
                )
        except asyncio.CancelledError:
            return
    async def _subscribe_ble(self, *, include_conn_free: bool) -> None:
        self._cancel_subscription_watchdog()
        self.subscription_confirmed = False
        self.subscription_conflict = False
        pkts: list[tuple[int, bytes]] = []
        if include_conn_free:
            pkts.append((MSG_BLE_CONN_FREE_SUB_REQ, b""))
        pkts.append((MSG_BLE_SUB_ADV_REQ, pb_field_varint(1, BLE_ADV_FLAG_RAW)))
        await self._write_and_drain(pkts, timeout=10.0)
        self._arm_subscription_watchdog()
    async def subscribe_ble_adv(self) -> None:
        """Subscribe to raw BLE advertisements (`flags=1`) and arm stale-slot watchdog when supported."""
        await self._subscribe_ble(include_conn_free=False)
    async def subscribe_bluetooth(self) -> None:
        """Subscribe to raw BLE advertisements (`flags=1`) and connection slot counts."""
        await self._subscribe_ble(include_conn_free=True)
    async def ble_connect(
        self,
        address: int,
        *,
        address_type: int = 0,
        use_cache: bool = False,
        timeout: float = 15.0,
    ) -> int:
        """Connect to a BLE peripheral via this ESPHome proxy. Returns negotiated MTU."""
        loop = asyncio.get_running_loop()
        prev_conn = self._pending_conn.get(address)
        if prev_conn is not None and not prev_conn.done():
            prev_conn.set_exception(EspHomeApiError("Superseded by a newer BLE connect request"))
        fut: asyncio.Future[tuple[bool, int, int]] = loop.create_future()
        self._pending_conn[address] = fut
        self.last_ble_error = 0
        req_type = BLE_REQ_CONNECT_V3_WITH_CACHE if use_cache else BLE_REQ_CONNECT_V3_WITHOUT_CACHE
        payload = (
            pb_field_varint(1, address)
            + pb_field_varint(2, req_type)
            + pb_field_varint(3, 1)
            + pb_field_varint(4, address_type, force=True)
        )
        request_sent = False
        try:
            await self._write_and_drain([(MSG_BLE_DEVICE_REQ, payload)], timeout=min(timeout, 10.0))
            request_sent = True
            connected, mtu, err = await asyncio.wait_for(fut, timeout=timeout)
            if not connected or err != 0:
                self.last_ble_error = err
                raise EspHomeApiError(
                    f"BLE connect failed (connected={connected}, err={err}, hci=0x{err & 0xFF:02X})",
                    error_code=err,
                )
            self.last_ble_error = 0
            return mtu or 23
        except TimeoutError:
            if request_sent and self._connected:
                with contextlib.suppress(Exception):
                    await self.ble_disconnect(address)
            raise
        except asyncio.CancelledError:
            if request_sent and self._connected:
                with contextlib.suppress(BaseException):
                    await finish_cleanup(self.ble_disconnect(address), grace=3.0)
            raise
        finally:
            if self._pending_conn.get(address) is fut:
                self._pending_conn.pop(address, None)
    async def ble_disconnect(self, address: int) -> None:
        """Disconnect a BLE peripheral on this proxy."""
        if not self._connected:
            return
        payload = pb_field_varint(1, address) + pb_field_varint(2, BLE_REQ_DISCONNECT)
        with contextlib.suppress(Exception):
            await self._write_and_drain([(MSG_BLE_DEVICE_REQ, payload)], timeout=5.0)
    async def ble_get_services(self, address: int, timeout: float = 10.0) -> list[GattService]:
        """Fetch GATT services & characteristics for a connected BLE peripheral."""
        loop = asyncio.get_running_loop()
        prev_entry = self._pending_services.get(address)
        if prev_entry is not None and not prev_entry[1].done():
            prev_entry[1].set_exception(EspHomeApiError("Superseded by a newer GATT services request"))
        fut: asyncio.Future[list[GattService]] = loop.create_future()
        self._pending_services[address] = ([], fut)
        try:
            await self._write_and_drain([(MSG_BLE_GATT_SERVICES_REQ, pb_field_varint(1, address))], timeout=timeout)
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            entry = self._pending_services.get(address)
            if entry is not None and entry[1] is fut:
                self._pending_services.pop(address, None)
    async def _await_gatt_ack(
        self,
        pending: dict[tuple[int, int], asyncio.Future],
        key: tuple[int, int],
        msg_type: int,
        payload: bytes,
        timeout: float,
    ) -> None:
        prev = pending.get(key)
        if prev is not None and not prev.done():
            prev.set_exception(EspHomeApiError("Superseded by a newer GATT operation"))
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        pending[key] = fut
        try:
            await self._write_and_drain([(msg_type, payload)], timeout=timeout)
            await asyncio.wait_for(fut, timeout=timeout)
        finally:
            if pending.get(key) is fut:
                pending.pop(key, None)
    async def ble_start_notify(self, address: int, handle: int, *, enable: bool = True, timeout: float = 6.0) -> None:
        """Enable or disable GATT notifications on `handle`."""
        payload = (
            pb_field_varint(1, address)
            + pb_field_varint(2, handle)
            + pb_field_varint(3, 1 if enable else 0)
        )
        await self._await_gatt_ack(self._pending_notify, (address, handle), MSG_BLE_GATT_NOTIFY_REQ, payload, timeout)
    async def ble_write_gatt(
        self,
        address: int,
        handle: int,
        data: bytes,
        *,
        response: bool = False,
        timeout: float = 6.0,
    ) -> None:
        """Write bytes to a GATT characteristic handle."""
        payload = (
            pb_field_varint(1, address)
            + pb_field_varint(2, handle)
            + pb_field_varint(3, 1 if response else 0)
            + pb_field_bytes(4, data, force=True)
        )
        if not response:
            await self._write_and_drain([(MSG_BLE_GATT_WRITE_REQ, payload)], timeout=timeout)
            return
        await self._await_gatt_ack(self._pending_write, (address, handle), MSG_BLE_GATT_WRITE_REQ, payload, timeout)
    async def ble_write_descriptor(
        self,
        address: int,
        handle: int,
        data: bytes,
        *,
        timeout: float = 6.0,
    ) -> None:
        """Write bytes to a GATT descriptor handle (e.g. `0x2902` CCCD)."""
        payload = (
            pb_field_varint(1, address)
            + pb_field_varint(2, handle)
            + pb_field_bytes(3, data, force=True)
        )
        await self._await_gatt_ack(
            self._pending_write, (address, handle), MSG_BLE_GATT_WRITE_DESC_REQ, payload, timeout
        )
