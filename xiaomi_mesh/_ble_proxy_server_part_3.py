from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.ble_proxy_server', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class LinuxRawHciMeshTransport:
    """Best-effort Linux HCI raw socket for `0x2A`/`0x2B` Mesh ADV RX & non-connectable `0x2A` TX."""

    def __init__(self, *, adapter: str = "", tx_duration_ms: int = 120) -> None:
        self.hci_index = _parse_hci_index(adapter)
        self.tx_duration_ms = max(20, min(500, int(tx_duration_ms)))
        self._sock: socket.socket | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._on_raw_adv: Callable[[int, int, int, bytes], None] | None = None
        self._tx_lock = asyncio.Lock()
        self._use_ext_adv: bool = False
        self._adv_mode_probed: bool = False
        self._ext_adv_handle: int = _DEFAULT_EXT_ADV_HANDLE
        self._cmd_status_waiter: tuple[int, asyncio.Future[int]] | None = None
        self.available: bool = False

    def start(self, loop: asyncio.AbstractEventLoop, on_raw_adv: Callable[[int, int, int, bytes], None]) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        if not hasattr(socket, "AF_BLUETOOTH"):
            return False
        try:
            sock = socket.socket(_AF_BLUETOOTH, socket.SOCK_RAW, _BTPROTO_HCI)
        except Exception as exc:
            _LOGGER.info(
                "Raw HCI Mesh socket on hci%d unavailable (%s); continuing with standard Bleak proxy (GATT/MiBeacon). "
                "Add CAP_NET_RAW/CAP_NET_ADMIN for direct 0x2A RX/TX.",
                self.hci_index,
                exc,
            )
            return False
        try:
            sock.bind((self.hci_index,))
            type_mask = 1 << _HCI_PKT_EVENT
            ev_lo = 1 << _EVT_CMD_COMPLETE
            ev_hi = 1 << (_EVT_LE_META_EVENT - 32)
            flt = build_hci_filter(type_mask, ev_lo, ev_hi, 0)
            sock.setsockopt(_SOL_HCI, _HCI_FILTER_OPT, flt)
            sock.setblocking(False)
        except Exception as exc:
            with contextlib.suppress(OSError):
                sock.close()
            _LOGGER.info(
                "Raw HCI Mesh socket on hci%d unavailable (%s); continuing with standard Bleak proxy (GATT/MiBeacon). "
                "Add CAP_NET_RAW/CAP_NET_ADMIN for direct 0x2A RX/TX.",
                self.hci_index,
                exc,
            )
            return False

        self._sock = sock
        self._loop = loop
        self._on_raw_adv = on_raw_adv
        loop.add_reader(sock.fileno(), self._on_readable)
        self.available = True
        _LOGGER.info("Linux raw HCI Mesh transport active on hci%d (0x2A RX + ADV TX enabled)", self.hci_index)
        return True

    def _on_readable(self) -> None:
        sock = self._sock
        cb = self._on_raw_adv
        if sock is None or cb is None:
            return
        for _ in range(16):
            try:
                pkt = sock.recv(512)
            except BlockingIOError:
                break
            except OSError as exc:
                _LOGGER.warning("Raw HCI socket on hci%d closed/errored (%s); stopping reader", self.hci_index, exc)
                self.stop()
                return
            if not pkt:
                _LOGGER.warning("Raw HCI socket on hci%d returned EOF; stopping reader", self.hci_index)
                self.stop()
                return
            mv = memoryview(pkt)
            if len(mv) < 5 or mv[0] != _HCI_PKT_EVENT:
                continue
            if mv[1] == _EVT_CMD_COMPLETE:
                if len(mv) >= 7:
                    opcode = _ST_U16_LE.unpack_from(mv, 4)[0]
                    status = mv[6]
                    if (
                        opcode == _OP_LE_SET_ADV_PARAM
                        and status == _HCI_STATUS_COMMAND_DISALLOWED
                        and not self._use_ext_adv
                    ):
                        self._use_ext_adv = True
                        self._adv_mode_probed = True
                    waiter = self._cmd_status_waiter
                    if waiter is not None and waiter[0] == opcode and not waiter[1].done():
                        waiter[1].set_result(status)
                continue
            if mv[1] != _EVT_LE_META_EVENT:
                continue
            for mac_mv, addr_type, rssi, raw_ad_mv in _iter_hci_le_adv_reports(mv):
                if not raw_ad_has_mesh_ad(raw_ad_mv):
                    continue
                addr_int = int.from_bytes(mac_mv, "little")
                cb(addr_int, addr_type, rssi, bytes(raw_ad_mv))

    async def send_mesh_pdu(
        self,
        net_pdu: bytes,
        *,
        duration_ms: int | None = None,
        repeats: int = 1,
    ) -> bool:
        if not self.available or self._sock is None or self._loop is None:
            return False
        eff_ms = self.tx_duration_ms if duration_ms is None else max(20, min(500, int(duration_ms)))
        eff_rep = max(1, min(5, int(repeats or 1)))
        async with self._tx_lock:
            sock = self._sock
            loop = self._loop
            if sock is None or loop is None:
                return False
            for _ in range(eff_rep):
                use_ext = self._use_ext_adv
                cmds = (
                    build_hci_le_ext_adv_commands(net_pdu, handle=self._ext_adv_handle)
                    if use_ext
                    else build_hci_le_adv_commands(net_pdu)
                )
                adv_enabled = False
                try:
                    if not use_ext and not self._adv_mode_probed and self._on_raw_adv is not None:
                        running_loop = asyncio.get_running_loop()
                        waiter_fut: asyncio.Future[int] = running_loop.create_future()
                        self._cmd_status_waiter = (_OP_LE_SET_ADV_PARAM, waiter_fut)
                        try:
                            await loop.sock_sendall(sock, cmds[0])
                            status = await asyncio.wait_for(waiter_fut, timeout=0.05)
                        except asyncio.TimeoutError:
                            status = -1
                        finally:
                            if self._cmd_status_waiter is not None and self._cmd_status_waiter[1] is waiter_fut:
                                self._cmd_status_waiter = None
                        self._adv_mode_probed = True
                        if status == _HCI_STATUS_COMMAND_DISALLOWED:
                            self._use_ext_adv = True
                            _LOGGER.info(
                                "Raw HCI hci%d rejected legacy LE_SET_ADV_PARAM (0x0C); "
                                "switching to BLE 5.x Extended Advertising (20ms legacy-PDU TX)",
                                self.hci_index,
                            )
                            cmds = build_hci_le_ext_adv_commands(net_pdu, handle=self._ext_adv_handle)
                            await loop.sock_sendall(sock, cmds[0])
                    else:
                        await loop.sock_sendall(sock, cmds[0])
                    await loop.sock_sendall(sock, cmds[1])
                    await loop.sock_sendall(sock, cmds[2])
                    adv_enabled = True
                    await asyncio.sleep(eff_ms / 1000.0)
                except Exception as exc:
                    _LOGGER.debug("Raw HCI 0x2A send failed on hci%d: %s", self.hci_index, exc)
                    return False
                finally:
                    if adv_enabled:
                        try:
                            await finish_cleanup(loop.sock_sendall(sock, cmds[3]), grace=1.5)
                        except BaseException:
                            with contextlib.suppress(OSError):
                                sock.send(cmds[3])
            return True

    def stop(self) -> None:
        self.available = False
        sock = self._sock
        loop = self._loop
        use_ext = self._use_ext_adv
        handle = self._ext_adv_handle
        waiter = self._cmd_status_waiter
        self._cmd_status_waiter = None
        if waiter is not None and not waiter[1].done():
            waiter[1].set_result(-1)
        self._sock = None
        self._loop = None
        if sock is not None:
            if use_ext:
                with contextlib.suppress(OSError):
                    sock.send(_hci_cmd(_HCI_OGF_LE, _HCI_OCF_LE_REMOVE_ADV_SET, bytes((handle & 0xFF,))))
            if loop is not None:
                with contextlib.suppress(Exception):
                    loop.remove_reader(sock.fileno())
            with contextlib.suppress(OSError):
                sock.close()
class BleakProxyBackend:
    """BlueZ / CoreBluetooth BLE Proxy backend built on `bleak` + optional `LinuxRawHciMeshTransport`."""

    def __init__(
        self,
        *,
        adapter: str = "",
        max_connections: int = 3,
        raw_hci_mode: str = "auto",
        tx_duration_ms: int = 120,
    ) -> None:
        self.adapter = adapter.strip()
        self._max_connections = max(1, min(8, int(max_connections)))
        self._raw_hci_mode = str(raw_hci_mode or "auto").strip().lower()
        self._tx_duration_ms = max(20, min(500, int(tx_duration_ms)))
        self._adapter_mac = resolve_adapter_mac(self.adapter)

        self._scanner = None
        self._ble_devices: collections.OrderedDict[int, object] = collections.OrderedDict()
        self._clients: dict[int, object] = {}
        self._connecting_addrs: set[int] = set()
        self._connect_locks: dict[int, asyncio.Lock] = {}
        self._char_uuids: dict[tuple[int, int], str] = {}
        self._desc_uuids: dict[tuple[int, int], str] = {}
        self._cccd_handles: set[tuple[int, int]] = set()
        self._raw_hci: LinuxRawHciMeshTransport | None = None
        self._trim_task: asyncio.Task | None = None
        self._running = False

        self._on_raw_adv: Callable[[int, int, int, bytes], None] | None = None
        self._on_gatt_notify: Callable[[int, int, bytes], None] | None = None
        self._on_peripheral_disconnect: Callable[[int, int], None] | None = None
        self._has_adv_subscribers: Callable[[], bool] | None = None

    def set_adv_subscriber_check(self, check: Callable[[], bool] | None) -> None:
        self._has_adv_subscribers = check

    @property
    def adapter_mac(self) -> str:
        return self._adapter_mac

    @property
    def connections_limit(self) -> int:
        return self._max_connections

    @property
    def allocated_addresses(self) -> list[int]:
        return list(self._clients.keys())

    @property
    def supports_adv_tx(self) -> bool:
        return bool(self._raw_hci is not None and self._raw_hci.available)

    async def start(
        self,
        *,
        on_raw_adv: Callable[[int, int, int, bytes], None],
        on_gatt_notify: Callable[[int, int, bytes], None],
        on_peripheral_disconnect: Callable[[int, int], None],
    ) -> None:
        from bleak import BleakScanner

        self._on_raw_adv = on_raw_adv
        self._on_gatt_notify = on_gatt_notify
        self._on_peripheral_disconnect = on_peripheral_disconnect
        self._running = True
        loop = asyncio.get_running_loop()
        _install_macos_autorelease_loop(loop)

        if self._raw_hci_mode != "false":
            raw_hci = LinuxRawHciMeshTransport(adapter=self.adapter, tx_duration_ms=self._tx_duration_ms)
            if raw_hci.start(loop, on_raw_adv):
                self._raw_hci = raw_hci

        def _on_scan(device, adv_data) -> None:
            mac = str(getattr(device, "address", "") or "").upper()
            if not mac:
                return
            with contextlib.suppress(ValueError):
                addr_int = mac_str_to_int(mac)
                self._ble_devices[addr_int] = device
                self._ble_devices.move_to_end(addr_int)
                while len(self._ble_devices) > 512:
                    self._ble_devices.popitem(last=False)
                if self._has_adv_subscribers is not None and not self._has_adv_subscribers():
                    return
                raw_ad = build_raw_ad_from_bleak(adv_data)
                if raw_ad:
                    raw_rssi = getattr(adv_data, "rssi", None)
                    rssi = -75 if raw_rssi is None else int(raw_rssi)
                    addr_type = 0
                    details = getattr(device, "details", None)
                    if isinstance(details, dict):
                        props = details.get("props")
                        if isinstance(props, dict) and str(props.get("AddressType", "")).lower() == "random":
                            addr_type = 1
                    on_raw_adv(addr_int, addr_type, rssi, raw_ad)

        kwargs = {"adapter": self.adapter} if self.adapter else {}
        scanner = None
        for scan_kw in ({"scanning_mode": "passive", **kwargs}, dict(kwargs)):
            try:
                scanner = BleakScanner(detection_callback=_on_scan, **scan_kw)
                await scanner.start()
                break
            except Exception as exc:
                if scanner is not None:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(scanner.stop(), timeout=1.5)
                    _trim_seen_devices(scanner)
                    scanner = None
                if "scanning_mode" in scan_kw:
                    _LOGGER.debug("Passive BleakScanner unavailable (%s); falling back", exc)
                    continue
                if self._raw_hci is not None:
                    self._raw_hci.stop()
                    self._raw_hci = None
                self._running = False
                raise
        self._scanner = scanner
        self._trim_task = loop.create_task(self._maintenance_loop(), name="ble-proxy-maint")

    async def _maintenance_loop(self) -> None:
        try:
            while self._running:
                await asyncio.sleep(60.0)
                if self._scanner is not None:
                    _trim_seen_devices(self._scanner)
        except asyncio.CancelledError:
            return

    async def set_scanner_mode(self, mode: int) -> None:
        del mode

    async def stop(self) -> None:
        self._running = False
        if self._trim_task is not None:
            self._trim_task.cancel()
            with contextlib.suppress(BaseException):
                await self._trim_task
            self._trim_task = None
        if self._raw_hci is not None:
            self._raw_hci.stop()
            self._raw_hci = None
        for addr in list(self._clients.keys()):
            await self.disconnect(addr)
        for addr, lk in list(self._connect_locks.items()):
            if not lk.locked():
                self._connect_locks.pop(addr, None)
        if self._scanner is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._scanner.stop(), timeout=4.0)
            self._scanner = None

    def _clear_addr_state(self, address: int) -> None:
        for mapping in (self._char_uuids, self._desc_uuids):
            for k in [key for key in mapping if key[0] == address]:
                mapping.pop(k, None)
        for k in [key for key in self._cccd_handles if key[0] == address]:
            self._cccd_handles.discard(k)
        lk = self._connect_locks.get(address)
        if lk is not None and not lk.locked():
            self._connect_locks.pop(address, None)

    async def connect(self, address: int, *, address_type: int = 0, use_cache: bool = False) -> int:
        del use_cache
        from bleak import BleakClient

        lock = self._connect_locks.get(address)
        if lock is None:
            lock = asyncio.Lock()
            self._connect_locks[address] = lock
        async with lock:
            if address in self._clients:
                cl = self._clients[address]
                if getattr(cl, "is_connected", False):
                    return int(getattr(cl, "mtu_size", 23) or 23)
                await self.disconnect(address)

            if len(self._clients) + len(self._connecting_addrs) >= self._max_connections:
                raise BleProxyError("No free BLE connection slots", error_code=13)
            self._connecting_addrs.add(address)

            target = self._ble_devices.get(address) or mac_int_to_str(address)
            kwargs: dict[str, object] = {"adapter": self.adapter} if self.adapter else {}
            if address_type == 1 and sys.platform.startswith("linux"):
                kwargs["address_type"] = "random"

            client = None

            def _on_disc(cl) -> None:
                if self._clients.get(address) is cl:
                    self._clients.pop(address, None)
                    self._clear_addr_state(address)
                    if self._on_peripheral_disconnect is not None:
                        self._on_peripheral_disconnect(address, 0)

            try:
                client = BleakClient(target, disconnected_callback=_on_disc, **kwargs)
                await client.connect(timeout=10.0)
            except asyncio.CancelledError:
                if client is not None:
                    with contextlib.suppress(BaseException):
                        await finish_cleanup(client.disconnect(), grace=3.0)
                raise
            except Exception as exc:
                if client is not None:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(client.disconnect(), timeout=3.0)
                raise BleProxyError(str(exc), error_code=0x3E) from exc
            finally:
                self._connecting_addrs.discard(address)

            self._clients[address] = client
            return int(getattr(client, "mtu_size", 23) or 23)

    async def disconnect(self, address: int) -> None:
        client = self._clients.pop(address, None)
        self._clear_addr_state(address)
        if client is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.disconnect(), timeout=4.0)

    async def clear_cache(self, address: int) -> bool:
        return True

    async def get_services(self, address: int) -> list[ProxyGattService]:
        client = self._clients.get(address)
        if client is None or not getattr(client, "is_connected", False):
            raise BleProxyError("Not connected", error_code=22)

        raw_svcs = getattr(client, "services", None)
        if raw_svcs is None:
            raise BleProxyError("No GATT services available", error_code=22)

        self._char_uuids = {k: v for k, v in self._char_uuids.items() if k[0] != address}
        self._desc_uuids = {k: v for k, v in self._desc_uuids.items() if k[0] != address}
        self._cccd_handles = {k for k in self._cccd_handles if k[0] != address}

        next_handle = 1
        out: list[ProxyGattService] = []
        for svc in raw_svcs:
            s_handle = int(getattr(svc, "handle", 0) or next_handle)
            next_handle = max(next_handle + 1, s_handle + 1)
            chars: list[ProxyGattCharacteristic] = []
            for ch in getattr(svc, "characteristics", ()) or ():
                c_handle = int(getattr(ch, "handle", 0) or next_handle)
                next_handle = max(next_handle + 1, c_handle + 1)
                c_uuid = str(getattr(ch, "uuid", "")).lower()
                self._char_uuids[(address, c_handle)] = c_uuid
                descs: list[ProxyGattDescriptor] = []
                for desc in getattr(ch, "descriptors", ()) or ():
                    d_handle = int(getattr(desc, "handle", 0) or next_handle)
                    next_handle = max(next_handle + 1, d_handle + 1)
                    d_uuid = str(getattr(desc, "uuid", "")).lower()
                    self._desc_uuids[(address, d_handle)] = d_uuid
                    if d_uuid.startswith("00002902-"):
                        self._cccd_handles.add((address, d_handle))
                    descs.append(ProxyGattDescriptor(uuid=d_uuid, handle=d_handle))
                chars.append(
                    ProxyGattCharacteristic(
                        uuid=c_uuid,
                        handle=c_handle,
                        properties=encode_gatt_properties(getattr(ch, "properties", 0)),
                        descriptors=descs,
                    )
                )
            out.append(ProxyGattService(uuid=str(getattr(svc, "uuid", "")).lower(), handle=s_handle, characteristics=chars))
        return out

    async def read_gatt(self, address: int, handle: int) -> bytes:
        client = self._clients.get(address)
        target = self._char_uuids.get((address, handle))
        if client is None or target is None:
            raise BleProxyError("Characteristic handle not found", error_code=1)
        return bytes(await client.read_gatt_char(target))

    async def write_gatt(self, address: int, handle: int, data: bytes, *, response: bool = False) -> None:
        client = self._clients.get(address)
        target = self._char_uuids.get((address, handle))
        if client is None or target is None:
            raise BleProxyError("Characteristic handle not found", error_code=1)
        await client.write_gatt_char(target, data, response=response)

    async def read_descriptor(self, address: int, handle: int) -> bytes:
        client = self._clients.get(address)
        if client is None or (address, handle) not in self._desc_uuids:
            raise BleProxyError("Descriptor handle not found", error_code=1)
        return bytes(await client.read_gatt_descriptor(handle))

    async def write_descriptor(self, address: int, handle: int, data: bytes) -> None:
        client = self._clients.get(address)
        if client is None:
            raise BleProxyError("Not connected", error_code=22)
        if (address, handle) in self._cccd_handles:
            # BlueZ forbids raw CCCD descriptor writes; start_notify/stop_notify manages 0x2902
            return
        if (address, handle) not in self._desc_uuids:
            raise BleProxyError("Descriptor handle not found", error_code=1)
        await client.write_gatt_descriptor(handle, data)

    async def set_notify(self, address: int, handle: int, *, enable: bool = True) -> None:
        client = self._clients.get(address)
        target = self._char_uuids.get((address, handle))
        if client is None or target is None:
            raise BleProxyError("Characteristic handle not found", error_code=1)
        if enable:
            def _on_notify(_sender, data: bytearray) -> None:
                if self._on_gatt_notify is not None:
                    self._on_gatt_notify(address, handle, bytes(data))

            await client.start_notify(target, _on_notify)
        else:
            await client.stop_notify(target)

    async def send_mesh_pdu(
        self,
        net_pdu: bytes,
        *,
        duration_ms: int | None = None,
        repeats: int = 1,
    ) -> bool:
        if self._raw_hci is None:
            return False
        return await self._raw_hci.send_mesh_pdu(net_pdu, duration_ms=duration_ms, repeats=repeats)
def _dns_encode_name(name: str) -> bytes:
    parts = [p.encode("utf-8") for p in name.strip(".").split(".") if p]
    out = bytearray()
    for part in parts:
        out.append(len(part) & 0x3F)
        out.extend(part)
    out.append(0)
    return bytes(out)
def _dns_decode_name(pkt: bytes, pos: int) -> tuple[str, int]:
    labels: list[str] = []
    jumped = False
    orig_pos = pos
    seen_offsets: set[int] = set()
    n = len(pkt)
    while 0 <= pos < n and len(seen_offsets) < 32:
        if pos in seen_offsets:
            break
        seen_offsets.add(pos)
        ln = pkt[pos]
        if ln == 0:
            pos += 1
            if not jumped:
                orig_pos = pos
            break
        if (ln & 0xC0) == 0xC0:
            if pos + 1 >= n:
                if not jumped:
                    orig_pos = n
                break
            ptr = ((ln & 0x3F) << 8) | pkt[pos + 1]
            if not jumped:
                orig_pos = pos + 2
                jumped = True
            if ptr >= n:
                break
            pos = ptr
            continue
        if (ln & 0xC0) != 0:
            break
        pos += 1
        if pos + ln > n:
            if not jumped:
                orig_pos = n
            break
        labels.append(pkt[pos : pos + ln].decode("utf-8", errors="replace"))
        pos += ln
        if not jumped:
            orig_pos = pos
    return ".".join(labels), orig_pos
def _detect_local_ipv4() -> str:
    with contextlib.suppress(OSError):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            s.close()
    return "127.0.0.1"
