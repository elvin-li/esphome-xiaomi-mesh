from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.esphome_api', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeProxyClientSplitMixin2:
    __slots__ = ()

    async def send_adv_mesh_pdu(
        self,
        net_pdu: bytes | Iterable[bytes],
        *,
        duration_ms: int | None = None,
        repeats: int | None = None,
    ) -> bool:
        """Invoke optional ESPHome `send_mesh_pdu` service to transmit raw `0x2A` Mesh ADV."""
        svc = self.services.get("send_mesh_pdu")
        if svc is None or not self._connected:
            return False
        if isinstance(net_pdu, (bytes, bytearray, memoryview)):
            pdu_hex = bytes(net_pdu).hex()
        else:
            pdu_hex = " ".join(bytes(p).hex() for p in net_pdu if p)
        if not pdu_hex:
            return False

        arg_chunks: list[bytes] = []
        if not svc.args:
            arg_chunks.append(pb_field_bytes(2, pb_field_str(4, pdu_hex, force=True)))
        else:
            eff_dur = 0 if duration_ms is None else max(20, min(500, int(duration_ms)))
            eff_rep = 1 if repeats is None else max(1, min(5, int(repeats)))
            hex_emitted = False
            for arg_name, arg_type in svc.args:
                lname = arg_name.strip().lower()
                if lname in ("pdu_hex", "raw_hex", "pdu", "hex") or (not hex_emitted and arg_type == 3):
                    arg_pb = pb_field_str(4, pdu_hex, force=True)
                    hex_emitted = True
                elif lname in ("duration_ms", "duration", "tx_duration_ms"):
                    arg_pb = pb_field_varint(2, eff_dur, force=True) + pb_field_sint32(5, eff_dur, force=True)
                elif lname in ("repeats", "repeat", "repeat_count"):
                    arg_pb = pb_field_varint(2, eff_rep, force=True) + pb_field_sint32(5, eff_rep, force=True)
                elif arg_type == 0:
                    arg_pb = pb_field_varint(1, 0, force=True)
                elif arg_type == 1:
                    arg_pb = pb_field_varint(2, 0, force=True) + pb_field_sint32(5, 0, force=True)
                elif arg_type == 2:
                    arg_pb = pb_field_fixed32(3, 0, force=True)
                else:
                    arg_pb = pb_field_str(4, "", force=True)
                arg_chunks.append(pb_field_bytes(2, arg_pb))

        req_pb = pb_field_fixed32(1, svc.key, force=True) + b"".join(arg_chunks)
        if not svc.supports_response:
            await self._write_and_drain([(MSG_EXECUTE_SERVICE_REQ, req_pb)], timeout=5.0)
            return True

        call_id = self._next_service_call_id
        self._next_service_call_id = (call_id + 1) & 0xFFFFFFFF or 1
        fut: asyncio.Future[tuple[bool, str]] = asyncio.get_running_loop().create_future()
        self._pending_service_calls[call_id] = fut
        req_pb += pb_field_varint(3, call_id, force=True) + pb_field_varint(4, 1, force=True)
        try:
            await self._write_and_drain([(MSG_EXECUTE_SERVICE_REQ, req_pb)], timeout=5.0)
            ok, err_msg = await asyncio.wait_for(fut, timeout=5.0)
            if not ok and err_msg:
                self.last_error = f"send_mesh_pdu failed: {err_msg}"
            return bool(ok)
        finally:
            if self._pending_service_calls.get(call_id) is fut:
                self._pending_service_calls.pop(call_id, None)
    def _effective_ping_timing(self) -> tuple[float, float]:
        """Return `(ping_interval_s, pong_timeout_s)` honoring `HelloResponse.keepalive_interval`."""
        if self.server_keepalive_interval > 0:
            ping_interval = max(15.0, float(self.server_keepalive_interval))
            pong_timeout = max(8.0, min(1.5 * ping_interval, 300.0))
            return ping_interval, pong_timeout
        return _PING_INTERVAL_S, _PING_TIMEOUT_S
    async def _ping_loop(self) -> None:
        try:
            while self._connected and not self._closing:
                ping_interval, pong_timeout = self._effective_ping_timing()
                await asyncio.sleep(ping_interval)
                if not self._connected or self._closing:
                    break
                t0 = time.monotonic()
                await self._request_one(MSG_PING_REQ, b"", MSG_PING_RESP, timeout=pong_timeout)
                sample_ms = (time.monotonic() - t0) * 1000.0
                self._record_rtt(sample_ms)
                if sample_ms >= 35.0 and self._connected and not self._closing:
                    t1 = time.monotonic()
                    await self._request_one(MSG_PING_REQ, b"", MSG_PING_RESP, timeout=pong_timeout)
                    self._record_rtt((time.monotonic() - t1) * 1000.0)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            reason = f"ping timeout: {exc}"
            self.last_error = reason
            self._connected = False
            self._fire_disconnect(reason)
            await self.close()
    async def _rx_loop(self) -> None:
        reason = "closed"
        try:
            while self._connected and not self._closing:
                msg_type, payload = await self._read_packet()
                self._dispatch_packet(msg_type, payload)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            self.last_error = reason
        finally:
            self._connected = False
            self._fail_pending(EspHomeApiError(f"disconnected: {reason}"))
            self._fire_disconnect(reason)
            # Clean up ping task, subscription watchdog, and writer promptly on unexpected socket exit
            self._cancel_subscription_watchdog()
            ping = self._ping_task
            if ping is not None and not ping.done():
                ping.cancel()
            writer = self._writer
            if writer is not None and not self._closing and not self._peer_disconnecting:
                self._writer = None
                with contextlib.suppress(BaseException):
                    writer.close()
                    await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
    def _dispatch_packet(self, msg_type: int, payload: bytes | memoryview) -> None:
        if msg_type == MSG_BLE_RAW_ADV_RESP:
            cb = self._on_raw_adv
            raw_bytes = payload if isinstance(payload, bytes) else bytes(payload)
            total_count, items = _DECODE_ESPHOME_RAW_ADVS(
                raw_bytes,
                relevant_only=True,
                collect_adv=(cb is not None),
            )
            if total_count:
                self.adv_count += total_count
            if cb is not None and items:
                for item in items:
                    addr_int = int(item["address"])
                    if not (0 <= addr_int <= 0xFFFFFFFFFFFF):
                        self.bad_adv_addr_dropped += 1
                        continue
                    adv = ParsedBleAdv(
                        mac=mac_int_to_str(addr_int),
                        rssi=int(item["rssi"]),
                        address_type=int(item["address_type"]),
                        address=addr_int,
                        local_name=str(item.get("local_name") or ""),
                        service_data_16=item.get("service_data_16") or _EMPTY_DICT,
                        mesh_pdus=item.get("mesh_message") or (),
                        mesh_beacons=item.get("mesh_beacon") or (),
                        service_uuids_16=tuple(item.get("uuids_16") or ()),
                        manufacturer_data=item.get("manufacturer_data") or _EMPTY_DICT,
                    )
                    with contextlib.suppress(Exception):
                        cb(self.name, adv)
            return

        if msg_type == MSG_BLE_ADV_RESP:
            cb = self._on_raw_adv
            has_addr, adv = _parse_legacy_adv_msg(payload, collect_adv=(cb is not None))
            if has_addr:
                self.adv_count += 1
                if adv is not None and cb is not None:
                    with contextlib.suppress(Exception):
                        cb(self.name, adv)
            return

        if msg_type == MSG_BLE_GATT_NOTIFY_DATA_RESP:
            addr, handle, data_mv = 0, 0, None
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    handle = int(val)  # type: ignore[arg-type]
                elif fnum == 3 and wtype == 2:
                    data_mv = val  # type: ignore[assignment]
            if self._on_gatt_notify is not None and addr and handle and data_mv is not None:
                with contextlib.suppress(Exception):
                    self._on_gatt_notify(self.name, addr, handle, bytes(data_mv))
            return

        if msg_type == MSG_PING_REQ:
            self._spawn_bg(self._send_control_reply(MSG_PING_RESP, b""), name=f"esphome-pong-{self.name}")
            return

        if msg_type == MSG_DISCONNECT_REQ:
            self._connected = False
            self._peer_disconnecting = True
            self._spawn_bg(
                self._send_control_reply(MSG_DISCONNECT_RESP, b"", close_after=True),
                name=f"esphome-disc-resp-{self.name}",
            )
            return

        if msg_type in self._pending_one:
            q = self._pending_one[msg_type]
            while q:
                fut = q.popleft()
                if not fut.done():
                    fut.set_result(payload if isinstance(payload, bytes) else bytes(payload))
                    break
            if not q:
                self._pending_one.pop(msg_type, None)
            return

        if msg_type == MSG_LIST_ENTITIES_SERVICE_RESP:
            sname, skey, supports_resp = "", 0, 0
            sargs: list[tuple[str, int]] = []
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 2:
                    sname = _decode_utf8(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 5:
                    skey = _ST_U32_LE.unpack_from(val, 0)[0]  # type: ignore[arg-type]
                elif fnum == 3 and wtype == 2:
                    aname, atype = "", 0
                    for af, aw, aval in pb_iter_views(val):  # type: ignore[arg-type]
                        if af == 1 and aw == 2:
                            aname = _decode_utf8(aval)  # type: ignore[arg-type]
                        elif af == 2 and aw == 0:
                            atype = int(aval)  # type: ignore[arg-type]
                    if aname:
                        sargs.append((aname, atype))
                elif fnum == 4 and wtype == 0:
                    supports_resp = int(val)  # type: ignore[arg-type]
            if sname:
                self.services[sname] = EspHomeServiceDef(
                    name=sname,
                    key=skey,
                    args=tuple(sargs),
                    supports_response=supports_resp,
                )
            return

        if msg_type == MSG_EXECUTE_SERVICE_RESP:
            call_id, success, err_msg = 0, True, ""
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    call_id = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    success = bool(val)
                elif fnum == 3 and wtype == 2:
                    err_msg = _decode_utf8(val)  # type: ignore[arg-type]
            fut = self._pending_service_calls.pop(call_id, None)
            if fut is not None and not fut.done():
                fut.set_result((success, err_msg))
            return

        if msg_type == MSG_LIST_ENTITIES_DONE:
            if self._pending_list_services is not None and not self._pending_list_services.done():
                self._pending_list_services.set_result(True)
            return

        if msg_type == MSG_BLE_SCANNER_STATE_RESP:
            state, mode, cfg_mode = 0, 0, 0
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    state = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    mode = int(val)  # type: ignore[arg-type]
                elif fnum == 3 and wtype == 0:
                    cfg_mode = int(val)  # type: ignore[arg-type]
            self.scanner_state = state
            self.scanner_mode = mode
            self.scanner_configured_mode = cfg_mode
            self.subscription_confirmed = True
            self.subscription_conflict = False
            self._cancel_subscription_watchdog()
            if self._on_scanner_state is not None:
                with contextlib.suppress(Exception):
                    self._on_scanner_state(self.name, state, mode, cfg_mode)
            return

        if msg_type == MSG_BLE_CONN_FREE_RESP:
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    self.connections_free = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    self.connections_limit = int(val)  # type: ignore[arg-type]
            self.connections_reported = True
            return

        if msg_type == MSG_BLE_DEVICE_CONN_RESP:
            addr, conn, mtu, err = 0, False, 23, 0
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    conn = bool(val)
                elif fnum == 3 and wtype == 0:
                    mtu = int(val)  # type: ignore[arg-type]
                elif fnum == 4 and wtype == 0:
                    err = pb_decode_int32(int(val))  # type: ignore[arg-type]
            self.last_ble_error = err
            if conn:
                self._ble_connected_addrs.add(addr)
            else:
                self._ble_connected_addrs.discard(addr)
            fut = self._pending_conn.pop(addr, None)
            if not conn:
                self._fail_pending_addr(
                    addr,
                    EspHomeApiError(f"BLE peripheral disconnected (err={err})", error_code=err),
                )
            if fut is not None and not fut.done():
                fut.set_result((conn, mtu, err))
            elif not conn and self._on_gatt_notify is not None:
                # Signal peripheral disconnect with empty handle=0 data=b""
                with contextlib.suppress(Exception):
                    self._on_gatt_notify(self.name, addr, 0, b"")
            return

        if msg_type == MSG_BLE_GATT_SERVICES_RESP:
            addr = 0
            svcs: list[GattService] = []
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 2:
                    svcs.append(_parse_gatt_service(val))  # type: ignore[arg-type]
            entry = self._pending_services.get(addr)
            if entry is not None:
                entry[0].extend(svcs)
            return

        if msg_type == MSG_BLE_GATT_SERVICES_DONE:
            addr = 0
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
            entry = self._pending_services.pop(addr, None)
            if entry is not None and not entry[1].done():
                entry[1].set_result(entry[0])
            return

        if msg_type in (MSG_BLE_GATT_WRITE_RESP, MSG_BLE_GATT_NOTIFY_RESP):
            addr, handle = 0, 0
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    handle = int(val)  # type: ignore[arg-type]
            mapping = self._pending_write if msg_type == MSG_BLE_GATT_WRITE_RESP else self._pending_notify
            fut = mapping.pop((addr, handle), None)
            if fut is not None and not fut.done():
                fut.set_result(None)
            return

        if msg_type == MSG_BLE_GATT_ERROR_RESP:
            addr, handle, err = 0, 0, 0
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    handle = int(val)  # type: ignore[arg-type]
                elif fnum == 3 and wtype == 0:
                    err = pb_decode_int32(int(val))  # type: ignore[arg-type]
            exc = EspHomeApiError(f"GATT error {err} on handle {handle}", error_code=err)
            for mapping in (self._pending_write, self._pending_notify):
                fut = mapping.pop((addr, handle), None)
                if fut is not None and not fut.done():
                    fut.set_exception(exc)
            svc_entry = self._pending_services.pop(addr, None)
            if svc_entry is not None and not svc_entry[1].done():
                svc_entry[1].set_exception(exc)
    def _fail_pending_addr(self, addr: int, exc: Exception) -> None:
        svc_entry = self._pending_services.pop(addr, None)
        if svc_entry is not None and not svc_entry[1].done():
            svc_entry[1].set_exception(exc)
        for mapping in (self._pending_write, self._pending_notify):
            for key in [k for k in mapping if k[0] == addr]:
                fut = mapping.pop(key, None)
                if fut is not None and not fut.done():
                    fut.set_exception(exc)
    def _fail_pending(self, exc: Exception) -> None:
        for q in list(self._pending_one.values()):
            for fut in q:
                if not fut.done():
                    fut.set_exception(exc)
        self._pending_one.clear()
        for d in (
            self._pending_conn,
            self._pending_write,
            self._pending_notify,
            self._pending_service_calls,
        ):
            for fut in list(d.values()):
                if not fut.done():
                    fut.set_exception(exc)
            d.clear()
        for _svcs, fut in list(self._pending_services.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending_services.clear()
        if self._pending_list_services is not None and not self._pending_list_services.done():
            self._pending_list_services.set_exception(exc)
    async def _close_impl(self, *, caller: asyncio.Task | None = None) -> None:
        self._closing = True
        self._connected = False
        self._ble_connected_addrs.clear()
        self._fail_pending(EspHomeApiError("connection closed"))
        me = asyncio.current_task()
        to_await: list[asyncio.Task] = []
        for task in (self._ping_task, self._rx_task, self._sub_watchdog_task, *list(self._bg_tasks)):
            if task is not None and task is not me and task is not caller:
                if not task.done():
                    task.cancel()
                to_await.append(task)
        self._ping_task = None
        self._rx_task = None
        self._sub_watchdog_task = None
        self._bg_tasks.clear()
        if self._writer is not None:
            writer = self._writer
            self._writer = None
            with contextlib.suppress(Exception):
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
        self._reader = None
        self._reader_buf = None
        if to_await:
            await asyncio.gather(*to_await, return_exceptions=True)
    async def close(self) -> None:
        caller = asyncio.current_task()
        await finish_cleanup(self._close_impl(caller=caller), grace=5.0)
