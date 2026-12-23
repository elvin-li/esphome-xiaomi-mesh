from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.ble_bleak', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _LocalBleakBackendSplitMixin2:
    __slots__ = ()

    async def provision_pb_gatt(
        self,
        mac: str,
        *,
        net_key: bytes,
        iv_index: int,
        flags: int = 0,
        pri_address: int,
        resolve_address: Callable[[int, int], int] | None = None,
    ) -> ProvisioningResult:
        """Provision a nearby `0x1827` PB-GATT device directly via local host Bluetooth (`bleak`)."""
        from bleak import BleakClient

        norm_mac = normalize_mac(mac)
        if not norm_mac:
            raise ProvisioningError(f"invalid MAC address: {mac!r}")
        connect_addr = self._mac_to_connect_addr.get(norm_mac, norm_mac)
        kwargs = {"adapter": self.adapter} if self.adapter else {}
        loop = asyncio.get_running_loop()

        async with self._prov_lock:
            q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)

            def _on_disc(_cl: Any) -> None:
                def _sig() -> None:
                    with contextlib.suppress(asyncio.QueueFull):
                        q.put_nowait(b"")

                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(_sig)

            client = None
            try:
                client = BleakClient(connect_addr, disconnected_callback=_on_disc, **kwargs)
                await client.connect(timeout=8.0)
                asm = make_prov_sar_assembler()

                def _on_notify(_sender: Any, data: bytearray) -> None:
                    assembled = asm.feed(bytes(data))
                    if assembled is not None and assembled[0] == PROXY_MSG_PROV:
                        def _put(item: bytes = assembled[1]) -> None:
                            with contextlib.suppress(asyncio.QueueFull):
                                q.put_nowait(item)

                        with contextlib.suppress(RuntimeError):
                            loop.call_soon_threadsafe(_put)

                await asyncio.wait_for(
                    client.start_notify(GATT_PROV_DATA_OUT_UUID, _on_notify),
                    timeout=_GATT_WRITE_TIMEOUT_S,
                )
                mtu = int(getattr(client, "mtu_size", 23) or 23)

                async def _write_pdu(pdu: bytes) -> None:
                    prov_chunks = frame_prov_pdu(pdu, mtu=mtu)
                    for idx, chunk in enumerate(prov_chunks):
                        if idx > 0:
                            await asyncio.sleep(0.012)
                        await asyncio.wait_for(
                            client.write_gatt_char(GATT_PROV_DATA_IN_UUID, chunk, response=False),
                            timeout=_GATT_WRITE_TIMEOUT_S,
                        )

                async def _recv_pdu(tmo: float) -> bytes:
                    try:
                        data = await asyncio.wait_for(q.get(), timeout=tmo)
                    except TimeoutError as exc:
                        raise ProvisioningError(f"PB-GATT timeout ({tmo:.0f}s)") from exc
                    if not data:
                        raise ProvisioningError("PB-GATT disconnected during provisioning")
                    return data

                prov = PbGattProvisioner(
                    net_key=net_key,
                    iv_index=iv_index,
                    pri_address=pri_address,
                    flags=flags,
                    resolve_address=resolve_address,
                )
                return await prov.run(_write_pdu, _recv_pdu)
            finally:
                if client is not None:
                    with contextlib.suppress(BaseException):
                        await finish_cleanup(self._safe_disconnect(client), grace=3.0)
    async def stop(self) -> None:
        self._running = False
        self._wake_loop()
        tasks: list[asyncio.Task] = []
        if self._task is not None:
            self._task.cancel()
            tasks.append(self._task)
            self._task = None
        if self._pending_disc_tasks:
            disc_list = [t for t in self._pending_disc_tasks if not t.done()]
            if disc_list:
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(asyncio.gather(*disc_list, return_exceptions=True), timeout=2.0)
        for bg in list(self._bg_tasks) + list(self._pending_disc_tasks):
            if not bg.done():
                bg.cancel()
            tasks.append(bg)
        self._bg_tasks.clear()
        self._pending_disc_tasks.clear()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._client is not None:
            client = self._client
            self._client = None
            self._connected_mac = ""
            await self._safe_disconnect(client)
        if self._scanner is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._scanner.stop(), timeout=_DISCONNECT_TIMEOUT_S)
            self._scanner = None
