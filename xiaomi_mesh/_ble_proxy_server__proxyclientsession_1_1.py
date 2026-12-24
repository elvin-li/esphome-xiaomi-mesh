from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.ble_proxy_server', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class __ProxyClientSessionSplitMixin1:
    __slots__ = ()

    def _gatt_lock_for(self, addr: int) -> asyncio.Lock:
        lk = self._gatt_locks.get(addr)
        if lk is None:
            lk = asyncio.Lock()
            self._gatt_locks[addr] = lk
        return lk
    def _pop_idle_gatt_lock(self, addr: int) -> None:
        lk = self._gatt_locks.get(addr)
        if lk is not None and not lk.locked() and not getattr(lk, "_waiters", None):
            self._gatt_locks.pop(addr, None)
    def _spawn(self, coro: Awaitable[object]) -> bool:
        if self.closing or self._closed:
            if asyncio.iscoroutine(coro):
                coro.close()
            return False
        if len(self._tasks) >= _MAX_SESSION_TASKS:
            if asyncio.iscoroutine(coro):
                coro.close()
            _LOGGER.warning(
                "BLE proxy session task cap (%d) reached; dropping task",
                _MAX_SESSION_TASKS,
            )
            return False
        task = asyncio.create_task(coro)
        self._tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._tasks.discard(t)
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()

        task.add_done_callback(_done)
        return True
    def _cancel_flush_timer(self) -> None:
        if self._flush_task is not None:
            if not self._flush_task.done():
                self._flush_task.cancel()
            self._flush_task = None
    def enqueue_adv(self, adv_pb: bytes) -> None:
        if not self.sub_adv or self.closing:
            return
        self.adv_queue.append(adv_pb)
        if len(self.adv_queue) >= _MAX_ADV_BATCH:
            self._cancel_flush_timer()
            if not self._flushing:
                self._flushing = True
                if not self._spawn(self._drain_advs()):
                    self._flushing = False
        elif not self._flushing and (self._flush_task is None or self._flush_task.done()):
            self._flush_task = asyncio.create_task(self._delayed_flush())
    async def _delayed_flush(self) -> None:
        try:
            await asyncio.sleep(_ADV_FLUSH_INTERVAL_S)
            if not self._flushing:
                self._flushing = True
                await self._drain_advs()
        except asyncio.CancelledError:
            return
        except Exception:
            self._flushing = False
        finally:
            if self._flush_task is asyncio.current_task():
                self._flush_task = None
    async def _drain_advs(self) -> None:
        try:
            while self.adv_queue and not self.closing:
                chunks: list[bytes] = []
                while self.adv_queue and len(chunks) < _MAX_ADV_BATCH:
                    chunks.append(self.adv_queue.popleft())
                if chunks:
                    await self.send_packet(MSG_BLE_RAW_ADV_RESP, b"".join(chunks))
        finally:
            self._flushing = False
            if self.adv_queue and not self.closing and self.sub_adv:
                if len(self.adv_queue) >= _MAX_ADV_BATCH:
                    self._flushing = True
                    if not self._spawn(self._drain_advs()):
                        self._flushing = False
                elif self._flush_task is None or self._flush_task.done():
                    self._flush_task = asyncio.create_task(self._delayed_flush())
    async def flush_advs(self) -> None:
        if self.closing or not self.adv_queue or self._flushing:
            return
        self._flushing = True
        await self._drain_advs()
    async def send_packet(self, msg_type: int, payload: bytes) -> None:
        if self.closing:
            return
        async with self.write_lock:
            if self.closing:
                return
            try:
                if self.enc_cs is not None:
                    hdr4 = _ST_NOISE_HDR.pack(msg_type & 0xFFFF, len(payload) & 0xFFFF)
                    ct = self.enc_cs.encrypt_with_ad(b"", hdr4 + payload)
                    self.writer.write(bytes((0x01, (len(ct) >> 8) & 0xFF, len(ct) & 0xFF)) + ct)
                else:
                    hdr = b"\x00" + pb_encode_varint(len(payload)) + pb_encode_varint(msg_type)
                    self.writer.write(hdr if not payload else hdr + payload)
                await asyncio.wait_for(self.writer.drain(), timeout=5.0)
            except Exception:
                self.closing = True
                with contextlib.suppress(Exception):
                    self.writer.close()
    async def _handshake_if_needed(self) -> bool:
        psk = self.server._noise_psk_bytes
        if psk is None:
            return True
        hello = await self.reader.readexactly(3)
        if hello != b"\x01\x00\x00":
            return False
        srv_hello = b"\x01" + self.server.name.encode("utf-8") + b"\x00" + self.server.backend.adapter_mac.encode("utf-8") + b"\x00"
        self.writer.write(bytes((0x01, (len(srv_hello) >> 8) & 0xFF, len(srv_hello) & 0xFF)) + srv_hello)
        await self.writer.drain()

        hdr = await self.reader.readexactly(3)
        if hdr[0] != 0x01:
            return False
        flen = (hdr[1] << 8) | hdr[2]
        frame = await self.reader.readexactly(flen)
        if not frame or frame[0] != 0x00:
            return False
        hs = NoiseNNpsk0Handshake(psk, initiator=False)
        try:
            hs.read_message_1(frame[1:])
        except Exception:
            err_msg = b"\x01Handshake MAC failure"
            self.writer.write(bytes((0x01, (len(err_msg) >> 8) & 0xFF, len(err_msg) & 0xFF)) + err_msg)
            await self.writer.drain()
            return False
        msg2, enc_cs, dec_cs = hs.write_message_2(b"")
        resp = b"\x00" + msg2
        self.writer.write(bytes((0x01, (len(resp) >> 8) & 0xFF, len(resp) & 0xFF)) + resp)
        await self.writer.drain()
        self.enc_cs = enc_cs
        self.dec_cs = dec_cs
        return True
    async def _read_varint(self) -> int:
        res = 0
        shift = 0
        while True:
            b = (await self.reader.readexactly(1))[0]
            res |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                return res
            shift += 7
            if shift > 63:
                raise ValueError("varint overflow")
    async def _read_packet(self) -> tuple[int, bytes]:
        if self.dec_cs is not None:
            hdr = await self.reader.readexactly(3)
            if hdr[0] != 0x01:
                raise ValueError("invalid Noise frame header")
            flen = (hdr[1] << 8) | hdr[2]
            ct = await self.reader.readexactly(flen)
            plain = self.dec_cs.decrypt_with_ad(b"", ct)
            if len(plain) < 4:
                raise ValueError("short Noise payload")
            msg_type = (plain[0] << 8) | plain[1]
            msg_len = (plain[2] << 8) | plain[3]
            if 4 + msg_len > len(plain):
                raise ValueError("truncated Noise payload")
            return msg_type, plain[4 : 4 + msg_len]

        pre = (await self.reader.readexactly(1))[0]
        if pre != 0x00:
            raise ValueError(f"unexpected plaintext preamble 0x{pre:02x}")
        msg_len = await self._read_varint()
        if msg_len > 65535:
            raise ValueError(f"frame too large: {msg_len}")
        msg_type = await self._read_varint()
        payload = await self.reader.readexactly(msg_len) if msg_len else b""
        return msg_type, payload
    async def run(self) -> None:
        try:
            configure_tcp_socket(self.writer)
            if not await asyncio.wait_for(self._handshake_if_needed(), timeout=_HANDSHAKE_TIMEOUT_S):
                return
            while not self.closing:
                msg_type, payload = await asyncio.wait_for(self._read_packet(), timeout=_IDLE_READ_TIMEOUT_S)
                await self._handle_message(msg_type, payload)
        except (
            asyncio.IncompleteReadError,
            ConnectionResetError,
            BrokenPipeError,
            asyncio.CancelledError,
            TimeoutError,
            ValueError,
            OSError,
        ):
            pass
        except Exception:
            pass
        finally:
            await self.close()
    async def _handle_message(self, msg_type: int, payload: bytes) -> None:
        if msg_type == MSG_HELLO_REQ:
            resp = pb_field_varint(1, 1) + pb_field_varint(2, 10) + pb_field_str(3, f"esphome-xiaomi-mesh {__version__}") + pb_field_str(4, self.server.name)
            await self.send_packet(MSG_HELLO_RESP, resp)
            return

        if msg_type == MSG_CONNECT_REQ:
            await self.send_packet(MSG_CONNECT_RESP, b"")
            return

        if msg_type == MSG_PING_REQ:
            await self.send_packet(MSG_PING_RESP, b"")
            return

        if msg_type == MSG_DISCONNECT_REQ:
            await self.send_packet(MSG_DISCONNECT_RESP, b"")
            self.closing = True
            return

        if msg_type == MSG_DEVICE_INFO_REQ:
            mac = self.server.backend.adapter_mac
            resp = (
                pb_field_str(2, self.server.name)
                + pb_field_str(3, mac)
                + pb_field_str(4, __version__)
                + pb_field_str(6, "Linux BLE Proxy")
                + pb_field_str(12, "esphome-xiaomi-mesh")
                + pb_field_str(13, self.server.name)
                + pb_field_varint(15, DEFAULT_PROXY_FEATURE_FLAGS)
                + pb_field_str(18, mac)
                + pb_field_varint(19, 1)
            )
            await self.send_packet(MSG_DEVICE_INFO_RESP, resp)
            return

        if msg_type == MSG_LIST_ENTITIES_REQ:
            if self.server.backend.supports_adv_tx:
                arg = pb_field_str(1, "pdu_hex") + pb_field_varint(2, SERVICE_ARG_TYPE_STRING, force=True)
                svc = (
                    pb_field_str(1, "send_mesh_pdu")
                    + pb_field_fixed32(2, SEND_MESH_PDU_SERVICE_KEY, force=True)
                    + pb_field_bytes(3, arg)
                    + pb_field_str(5, "Transmit raw 0x2A Mesh ADV PDU")
                )
                await self.send_packet(MSG_LIST_ENTITIES_SERVICE_RESP, svc)
            await self.send_packet(MSG_LIST_ENTITIES_DONE, b"")
            return

        if msg_type == MSG_EXECUTE_SERVICE_REQ:
            _LOGGER.debug("BLE proxy execute_service request from session")
            self._spawn(self._handle_execute_service(payload))
            return

        if msg_type == MSG_BLE_SUB_ADV_REQ:
            self.sub_adv = True
            await self.send_packet(MSG_BLE_SCANNER_STATE_RESP, _encode_scanner_state(SCANNER_STATE_RUNNING, SCANNER_MODE_ACTIVE, SCANNER_MODE_ACTIVE))
            return

        if msg_type == MSG_BLE_UNSUB_ADV_REQ:
            self.sub_adv = False
            self._cancel_flush_timer()
            self.adv_queue.clear()
            return

        if msg_type == MSG_BLE_SCANNER_SET_MODE_REQ:
            mode = _first_varint_field(payload, 1, default=SCANNER_MODE_ACTIVE)
            await self.server.backend.set_scanner_mode(mode)
            await self.send_packet(MSG_BLE_SCANNER_STATE_RESP, _encode_scanner_state(SCANNER_STATE_RUNNING, mode, mode))
            return

        if msg_type == MSG_BLE_CONN_FREE_SUB_REQ:
            self.sub_conn_free = True
            await self.send_packet(MSG_BLE_CONN_FREE_RESP, self.server.encode_connections_free())
            return

        if msg_type == MSG_BLE_DEVICE_REQ:
            self._spawn(self._handle_ble_device_req(payload))
            return

        if msg_type == MSG_BLE_GATT_SERVICES_REQ:
            addr = _first_varint_field(payload, 1, default=0)
            self._spawn(self._handle_gatt_services(addr))
            return

        if msg_type == MSG_BLE_GATT_READ_REQ:
            addr, handle = _two_varint_fields(payload, 1, 2)
            self._spawn(self._handle_gatt_read(addr, handle, is_desc=False))
            return

        if msg_type == MSG_BLE_GATT_READ_DESC_REQ:
            addr, handle = _two_varint_fields(payload, 1, 2)
            self._spawn(self._handle_gatt_read(addr, handle, is_desc=True))
            return

        if msg_type == MSG_BLE_GATT_WRITE_REQ:
            self._spawn(self._handle_gatt_write(payload))
            return

        if msg_type == MSG_BLE_GATT_WRITE_DESC_REQ:
            self._spawn(self._handle_desc_write(payload))
            return

        if msg_type == MSG_BLE_GATT_NOTIFY_REQ:
            self._spawn(self._handle_gatt_notify(payload))
    async def _handle_execute_service(self, payload: bytes) -> None:
        skey = 0
        pdu_hex = ""
        int_args: list[int] = []
        for fnum, wtype, val in pb_iter_views(payload):
            if fnum == 1 and wtype == 5:
                skey = struct.unpack_from("<I", val, 0)[0]  # type: ignore[arg-type]
            elif fnum == 2 and wtype == 2:
                arg_str = ""
                arg_int: int | None = None
                for af, aw, aval in pb_iter_views(val):  # type: ignore[arg-type]
                    if af == 4 and aw == 2:
                        arg_str = bytes(aval).decode("utf-8", errors="ignore").strip()  # type: ignore[arg-type]
                    elif af in (5, 9) and aw == 0:
                        arg_int = pb_zigzag_decode(int(aval))  # type: ignore[arg-type]
                    elif af == 2 and aw == 0 and arg_int is None:
                        arg_int = int(aval)  # type: ignore[arg-type]
                if arg_str and not pdu_hex:
                    pdu_hex = arg_str
                elif arg_int is not None:
                    int_args.append(arg_int)
        if skey != SEND_MESH_PDU_SERVICE_KEY or not pdu_hex:
            return
        duration_ms = int_args[0] if len(int_args) >= 1 and int_args[0] > 0 else None
        repeats = int_args[1] if len(int_args) >= 2 and int_args[1] > 0 else 1
        sent_count = 0
        token_count = 0
        max_tokens = _MAX_TX_BATCH_PDUS * 2
        for tok in _PDU_BATCH_SPLIT_RE.split(pdu_hex):
            if not tok:
                continue
            token_count += 1
            if sent_count >= _MAX_TX_BATCH_PDUS or token_count > max_tokens:
                _LOGGER.warning(
                    "BLE proxy execute_service batch exceeded limit (%d PDUs); ignoring remainder",
                    _MAX_TX_BATCH_PDUS,
                )
                break
            with contextlib.suppress(ValueError):
                raw_pdu = bytes.fromhex(tok)
                if 14 <= len(raw_pdu) <= 29:
                    sent_count += 1
                    if duration_ms is None and repeats == 1:
                        await self.server.backend.send_mesh_pdu(raw_pdu)
                    else:
                        try:
                            await self.server.backend.send_mesh_pdu(
                                raw_pdu, duration_ms=duration_ms, repeats=repeats  # type: ignore[call-arg]
                            )
                        except TypeError:
                            await self.server.backend.send_mesh_pdu(raw_pdu)
    async def _handle_ble_device_req(self, payload: bytes) -> None:
        addr, rtype, addr_type = _parse_ble_device_req(payload)
        if rtype == BLE_REQ_CLEAR_CACHE:
            ok = await self.server.backend.clear_cache(addr)
            resp = pb_field_varint(1, addr) + pb_field_varint(2, 1 if ok else 0)
            await self.send_packet(MSG_BLE_CLEAR_CACHE_RESP, resp)
            return
        if rtype == BLE_REQ_DISCONNECT:
            if self.server.release_addr(self, addr):
                await self.server.backend.disconnect(addr)
            self._pop_idle_gatt_lock(addr)
            await self.send_packet(
                MSG_BLE_DEVICE_CONN_RESP,
                pb_field_varint(1, addr) + pb_field_varint(2, 0) + pb_field_varint(3, 23),
            )
            await self.server.broadcast_connections_free()
            return
        if rtype in (BLE_REQ_CONNECT, BLE_REQ_CONNECT_V3_WITH_CACHE, BLE_REQ_CONNECT_V3_WITHOUT_CACHE):
            use_cache = rtype == BLE_REQ_CONNECT_V3_WITH_CACHE
            reserved = False
            try:
                if not self.server.can_acquire_addr(self, addr):
                    raise BleProxyError("Address owned by another active session", error_code=11)
                self.server.acquire_addr(self, addr)
                reserved = True
                mtu = await self.server.backend.connect(addr, address_type=addr_type, use_cache=use_cache)
                await self.send_packet(
                    MSG_BLE_DEVICE_CONN_RESP,
                    pb_field_varint(1, addr) + pb_field_varint(2, 1) + pb_field_varint(3, mtu),
                )
            except asyncio.CancelledError:
                if reserved:
                    self.server.release_addr(self, addr)
                raise
            except BleProxyError as exc:
                if reserved:
                    self.server.release_addr(self, addr)
                await self.send_packet(
                    MSG_BLE_DEVICE_CONN_RESP,
                    pb_field_varint(1, addr) + pb_field_varint(2, 0) + pb_field_varint(3, 23) + pb_field_varint(4, exc.error_code),
                )
            except Exception:
                if reserved:
                    self.server.release_addr(self, addr)
                await self.send_packet(
                    MSG_BLE_DEVICE_CONN_RESP,
                    pb_field_varint(1, addr) + pb_field_varint(2, 0) + pb_field_varint(3, 23) + pb_field_varint(4, 0x3E),
                )
            await self.server.broadcast_connections_free()
    async def _send_gatt_error(self, addr: int, handle: int, exc: Exception) -> None:
        code = exc.error_code if isinstance(exc, BleProxyError) else -1
        await self.send_packet(
            MSG_BLE_GATT_ERROR_RESP,
            pb_field_varint(1, addr) + pb_field_varint(2, handle) + pb_field_varint(3, code),
        )
    async def _handle_gatt_services(self, addr: int) -> None:
        try:
            if addr not in self.owned_addrs:
                raise BleProxyError("Not connected", error_code=22)
            svcs = await self.server.backend.get_services(addr)
            for svc in svcs:
                svc_pb = _encode_gatt_service(svc)
                await self.send_packet(MSG_BLE_GATT_SERVICES_RESP, pb_field_varint(1, addr) + pb_field_bytes(2, svc_pb))
            await self.send_packet(MSG_BLE_GATT_SERVICES_DONE, pb_field_varint(1, addr))
        except Exception as exc:
            await self._send_gatt_error(addr, 0, exc)
    async def _handle_gatt_read(self, addr: int, handle: int, *, is_desc: bool) -> None:
        try:
            if addr not in self.owned_addrs:
                raise BleProxyError("Not connected", error_code=22)
            data = (
                await self.server.backend.read_descriptor(addr, handle)
                if is_desc
                else await self.server.backend.read_gatt(addr, handle)
            )
            await self.send_packet(
                MSG_BLE_GATT_READ_RESP,
                pb_field_varint(1, addr) + pb_field_varint(2, handle) + pb_field_bytes(3, data, force=True),
            )
        except Exception as exc:
            await self._send_gatt_error(addr, handle, exc)
    async def _handle_gatt_write(self, payload: bytes) -> None:
        addr, handle, resp_req, data = _parse_gatt_write_req(payload)
        try:
            if addr not in self.owned_addrs:
                self._pop_idle_gatt_lock(addr)
                raise BleProxyError("Not connected", error_code=22)
            async with self._gatt_lock_for(addr):
                if addr not in self.owned_addrs:
                    raise BleProxyError("Not connected", error_code=22)
                await self.server.backend.write_gatt(addr, handle, data, response=resp_req)
                if resp_req:
                    await self.send_packet(MSG_BLE_GATT_WRITE_RESP, pb_field_varint(1, addr) + pb_field_varint(2, handle))
            if addr not in self.owned_addrs:
                self._pop_idle_gatt_lock(addr)
        except Exception as exc:
            if addr not in self.owned_addrs:
                self._pop_idle_gatt_lock(addr)
            if resp_req:
                await self._send_gatt_error(addr, handle, exc)
    async def _handle_desc_write(self, payload: bytes) -> None:
        addr, handle, data = _parse_desc_write_req(payload)
        try:
            if addr not in self.owned_addrs:
                self._pop_idle_gatt_lock(addr)
                raise BleProxyError("Not connected", error_code=22)
            async with self._gatt_lock_for(addr):
                if addr not in self.owned_addrs:
                    raise BleProxyError("Not connected", error_code=22)
                await self.server.backend.write_descriptor(addr, handle, data)
                await self.send_packet(MSG_BLE_GATT_WRITE_RESP, pb_field_varint(1, addr) + pb_field_varint(2, handle))
            if addr not in self.owned_addrs:
                self._pop_idle_gatt_lock(addr)
        except Exception as exc:
            if addr not in self.owned_addrs:
                self._pop_idle_gatt_lock(addr)
            await self._send_gatt_error(addr, handle, exc)
    async def _handle_gatt_notify(self, payload: bytes) -> None:
        addr, handle, enable = _parse_gatt_notify_req(payload)
        try:
            if addr not in self.owned_addrs:
                self._pop_idle_gatt_lock(addr)
                raise BleProxyError("Not connected", error_code=22)
            async with self._gatt_lock_for(addr):
                if addr not in self.owned_addrs:
                    raise BleProxyError("Not connected", error_code=22)
                await self.server.backend.set_notify(addr, handle, enable=enable)
                await self.send_packet(MSG_BLE_GATT_NOTIFY_RESP, pb_field_varint(1, addr) + pb_field_varint(2, handle))
            if addr not in self.owned_addrs:
                self._pop_idle_gatt_lock(addr)
        except Exception as exc:
            if addr not in self.owned_addrs:
                self._pop_idle_gatt_lock(addr)
            await self._send_gatt_error(addr, handle, exc)
    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.closing = True
        self.sub_adv = False
        self.sub_conn_free = False
        self._cancel_flush_timer()
        self.adv_queue.clear()
        to_await = list(self._tasks)
        self._tasks.clear()
        for task in to_await:
            if not task.done():
                task.cancel()
        if to_await:
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(asyncio.gather(*to_await, return_exceptions=True), timeout=2.0)
        try:
            released_any = False
            for addr in list(self.owned_addrs):
                self._gatt_locks.pop(addr, None)
                released_any = True
                if self.server.release_addr(self, addr):
                    with contextlib.suppress(BaseException):
                        await finish_cleanup(self.server.backend.disconnect(addr), grace=3.0)
            if released_any:
                with contextlib.suppress(BaseException):
                    await self.server.broadcast_connections_free()
        finally:
            self._gatt_locks.clear()
            with contextlib.suppress(Exception):
                self.writer.close()
                await asyncio.wait_for(self.writer.wait_closed(), timeout=1.5)
