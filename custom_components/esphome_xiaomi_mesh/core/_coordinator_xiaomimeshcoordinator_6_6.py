from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.coordinator', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _XiaomiMeshCoordinatorSplitMixin6:
    __slots__ = ()

    def _try_bind_mac_from_seen(self, dev: MeshDevice) -> bool:
        """If a MAC-only device already transmitted a 0x2A frame, bind its unicast `src` now."""
        if dev.pri_address > 0 or not dev.mac:
            return dev.pri_address > 0
        target_mac = dev.mac.strip().upper()
        matched_srcs: list[int] = []
        for src, (_ttl, seen_mac, _ts) in list(self._src_best_ttl.items()):
            if seen_mac.strip().upper() == target_mac and 1 <= src <= 0x7FFF:
                occ = self.mesh.addr_to_dev.get(src)
                if occ is None or occ[0].did == dev.did:
                    matched_srcs.append(src)
        for src in self.pool.find_srcs_for_mac(target_mac):
            occ = self.mesh.addr_to_dev.get(src)
            if occ is None or occ[0].did == dev.did:
                matched_srcs.append(src)
        if not matched_srcs:
            return False
        dev.pri_address = min(matched_srcs)
        self.mesh.register_device(dev)
        self._sync_rust_runtime()
        self._runtime_dirty = True
        self._schedule_runtime_save()
        return True
    def _cancel_device_verifies(self, did: str) -> None:
        self._cmd_verifier.cancel(did)
    async def _exec_set_property_detailed(
        self, did: str, siid: int, piid: int, value: object
    ) -> tuple[bool, str]:
        dev = self.mesh.devices_by_did.get(did)
        if dev is None:
            return False, f"device {did} not registered"
        if dev.factory_reset_pending and did not in self._restoring_dids:
            return False, f"{dev.name or did} is pending factory-reset recovery"
        is_grp = dev.is_group
        key = (did, siid, piid)
        self._cmd_verifier.cancel(did, siid, piid)
        pending: PendingCommandVerify | None = None
        if self.command_verify and not is_grp and self._running:
            pending = self._cmd_verifier.prepare(
                did,
                siid,
                piid,
                category=dev.category,
                target=value,
                max_retries=self.command_retries,
            )
        pdus = self.mesh.build_set_property_pdus(
            did, siid, piid, value, ack=not is_grp, dual_fallback=True
        )
        ok, detail = await self._send_any_mesh_pdus_targeted(
            pdus,
            prefer_mac="" if is_grp else dev.mac,
            target_did="" if is_grp else dev.did,
            allow_on_demand=True,
        )
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug(
                "Mesh TX %s (%s) %d:%d=%r -> ok=%s (%s, %d pdus)",
                dev.name or did,
                did,
                siid,
                piid,
                value,
                ok,
                detail,
                len(pdus),
            )
        if not ok:
            self._cmd_verifier.discard(pending)
            return False, detail
        if pending is not None and pending.matched:
            self._cmd_verifier.discard(pending)
            self._cmd_verifier.stats["confirmed"] += 1
            return True, detail
        dev.last_values[(siid, piid)] = value
        self._notify_listeners(did=did, discover=False)
        if is_grp and dev.member_dids:
            now_grp = time.monotonic()
            for mdid in dev.member_dids:
                mdev = self.mesh.devices_by_did.get(mdid)
                if mdev is not None and not mdev.is_group:
                    mdev.last_values[(siid, piid)] = value
                    mdev.last_seen = now_grp
                    self._notify_listeners(did=mdid, discover=False)
        elif not is_grp and siid == 2 and piid == 1:
            self._sync_group_state_from_member(did, time.monotonic())
        if pending is not None and self._running:
            async def _send_retry(entry: PendingCommandVerify, attempt: int) -> bool | None:
                lock = self._write_locks.setdefault(entry.did, asyncio.Lock())
                async with lock:
                    if (
                        not self._running
                        or entry.key in self._coalesced_writes
                        or entry.cancelled
                        or self._cmd_verifier.pending.get(entry.key) is not entry
                        or entry.matched
                    ):
                        return None
                    d = self.mesh.devices_by_did.get(entry.did)
                    if d is None or d.pri_address <= 0 or d.is_group:
                        return None
                    r_pdus = self.mesh.build_set_property_pdus(
                        entry.did,
                        entry.siid,
                        entry.piid,
                        entry.target,
                        ack=True,
                        dual_fallback=True,
                        force_dual=True,
                    )
                    if not r_pdus:
                        return None
                    retry_bearer = ""
                    if attempt % 2 == 1:
                        prev_meta = self._last_tx_meta.get(entry.did)
                        prev_b = prev_meta[1] if prev_meta is not None else ""
                        if prev_b in ("ha_gatt_proxy", "gatt_proxy") and self.has_adv_tx_ready:
                            retry_bearer = "adv_0x2a"
                        elif prev_b in ("adv_0x2a", "ha_esphome_adv_0x2a") and self._has_any_gatt():
                            retry_bearer = "gatt"
                    r_ok, r_detail = await self._send_any_mesh_pdus_targeted(
                        r_pdus,
                        prefer_mac=d.mac,
                        target_did=d.did,
                        allow_on_demand=True,
                        prefer_bearer=retry_bearer,
                        retry_attempt=attempt,
                    )
                    if r_ok:
                        _LOGGER.debug(
                            "Mesh command verify retry %d/%d for %s (%d:%d=%r) via %s",
                            attempt,
                            entry.max_retries,
                            d.name or entry.did,
                            entry.siid,
                            entry.piid,
                            entry.target,
                            r_detail,
                        )
                    return r_ok

            async def _send_get(entry: PendingCommandVerify) -> bool:
                lock = self._write_locks.setdefault(entry.did, asyncio.Lock())
                async with lock:
                    if (
                        not self._running
                        or entry.key in self._coalesced_writes
                        or entry.cancelled
                        or self._cmd_verifier.pending.get(entry.key) is not entry
                        or entry.matched
                    ):
                        return False
                    rec_cur = self._health_tracker.get(entry.did)
                    if self._health_monitor_enabled and rec_cur is not None and rec_cur.probe_inflight:
                        return False
                    d = self.mesh.devices_by_did.get(entry.did)
                    if d is None or d.pri_address <= 0 or d.is_group:
                        return False
                    g_pdus = self.mesh.build_get_property_pdus(
                        entry.did, entry.siid, entry.piid, dual_fallback=True, force_dual=True
                    )
                    if not g_pdus:
                        return False
                    q_ok, _ = await self._send_any_mesh_pdus_targeted(
                        g_pdus, prefer_mac=d.mac, target_did=d.did, allow_on_demand=False
                    )
                    return q_ok

            def _on_mismatch(entry: PendingCommandVerify) -> None:
                d = self.mesh.devices_by_did.get(entry.did)
                if d is not None:
                    d.last_values[(entry.siid, entry.piid)] = entry.last_reported
                    self._notify_listeners(did=entry.did, discover=False)
                _LOGGER.warning(
                    "Mesh command %s (%d:%d=%r) unconfirmed after %d retries; device reported %r",
                    d.name if d is not None else entry.did,
                    entry.siid,
                    entry.piid,
                    entry.target,
                    entry.max_retries,
                    entry.last_reported,
                )

            def _on_unacked(entry: PendingCommandVerify) -> None:
                d = self.mesh.devices_by_did.get(entry.did)
                if (
                    d is not None
                    and d.pri_address > 0
                    and not d.is_group
                    and not is_sleepy_mesh_device(d.model, d.category, d.urn)
                ):
                    if self._health_monitor_enabled:
                        self._register_health_device(d)
                        if self._health_tracker.submit_suspect_evidence(
                            entry.did, reason="verify_unacked"
                        ):
                            self._probe_scheduler.wake()
                    else:
                        self._unreachable_dids.add(entry.did)
                _LOGGER.warning(
                    "Mesh command %s (%d:%d=%r) received no ACK or GET reply",
                    d.name if d is not None else entry.did,
                    entry.siid,
                    entry.piid,
                    entry.target,
                )
                self._notify_hub_listeners()

            self._cmd_verifier.activate(
                pending,
                create_task=lambda coro: self._spawn_bg_task(
                    coro, name=f"esphome_xiaomi_mesh_verify_{did}_{siid}_{piid}"
                ),
                ack_timeout_s=self._cmd_verify_wait_s,
                get_wait_s=self._cmd_verify_get_wait_s,
                send_retry=_send_retry,
                send_get=_send_get,
                is_device_active=lambda: (
                    self._running
                    and key not in self._coalesced_writes
                    and (d := self.mesh.devices_by_did.get(did)) is not None
                    and d.pri_address > 0
                    and not d.is_group
                ),
                on_mismatch=_on_mismatch,
                on_unacked=_on_unacked,
            )
        elif pending is not None:
            self._cmd_verifier.discard(pending)
        return True, detail
    async def async_set_property_detailed(
        self, did: str, siid: int, piid: int, value: object
    ) -> tuple[bool, str]:
        """Send an encrypted Mesh property write with per-device serialization & write coalescing."""
        if not self.mesh.keys_ready:
            return False, "Mesh NetKey/AppKey not configured"
        dev = self.mesh.devices_by_did.get(did)
        if dev is None:
            return False, f"device {did} not registered"
        if dev.factory_reset_pending and did not in self._restoring_dids:
            return False, f"{dev.name or did} is pending factory-reset recovery"
        if dev.pri_address <= 0 and not self._try_bind_mac_from_seen(dev):
            return (
                False,
                f"{dev.name or did} has no Mesh unicast address yet — press the physical switch once to auto-bind or set Primary Unicast Address in Configure",
            )

        lock = self._write_locks.setdefault(did, asyncio.Lock())
        # Fast uncontended path: execute immediately with zero extra task overhead
        if not lock.locked():
            async with lock:
                self._active_health_controls += 1
                try:
                    return await self._exec_set_property_detailed(did, siid, piid, value)
                finally:
                    self._active_health_controls -= 1

        # Contended path: coalesce rapid slider/control writes per (did, siid, piid) to latest value
        key = (did, siid, piid)
        fut: asyncio.Future[tuple[bool, str]] = self.hass.loop.create_future()
        pending = self._coalesced_writes.get(key)
        if pending is not None:
            pending[0] = value
            pending[1].append(fut)
            return await fut

        pending = [value, [fut]]
        self._coalesced_writes[key] = pending

        async def _flush_coalesced() -> None:
            try:
                async with lock:
                    cur = self._coalesced_writes.pop(key, None)
                    if cur is None:
                        return
                    val_to_send, waiters = cur
                    if all(w.cancelled() for w in waiters):
                        return
                    self._active_health_controls += 1
                    try:
                        res = await self._exec_set_property_detailed(did, siid, piid, val_to_send)
                    finally:
                        self._active_health_controls -= 1
                    for w in waiters:
                        if not w.done():
                            w.set_result(res)
            except BaseException as exc:
                cur = self._coalesced_writes.pop(key, None)
                waiters = cur[1] if cur is not None else pending[1]
                for w in waiters:
                    if not w.done():
                        w.set_exception(exc)

        self._spawn_bg_task(_flush_coalesced(), name=f"esphome_xiaomi_mesh_tx_{did}_{siid}_{piid}")
        return await fut
    async def async_send_miot_set(
        self, did: str, siid: int, piid: int, value: object
    ) -> tuple[bool, str]:
        """Alias for `async_set_property_detailed` supporting both unicast and group Mesh devices."""
        return await self.async_set_property_detailed(did, siid, piid, value)
    async def async_send_group_command_detailed(
        self,
        group_addr: int,
        *,
        siid: int = 2,
        piid: int = 1,
        value: Any = True,
        props: list[tuple[int, int, Any]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_color: tuple[int, int, int] | Sequence[int] | None = None,
    ) -> tuple[bool, str]:
        """Send unacknowledged AppKey-encrypted Mesh group multicast PDUs (`0xC000..0xFEFF`)."""
        if not self.mesh.keys_ready:
            return False, "Mesh NetKey/AppKey not configured"
        try:
            addr = int(group_addr)
        except (TypeError, ValueError):
            return False, f"invalid Mesh group address: {group_addr!r}"
        if not is_group_address(addr):
            return False, f"invalid Mesh group address: 0x{addr:04X} (expected 0xC000..0xFEFF)"
        rgb_u32: int | None = None
        if rgb_color is not None:
            if isinstance(rgb_color, (str, bytes)) or len(rgb_color) != 3:
                return False, f"invalid rgb_color: {rgb_color!r}"
            try:
                r, g, b = (max(0, min(255, int(c))) for c in rgb_color)
            except (TypeError, ValueError):
                return False, f"invalid rgb_color: {rgb_color!r}"
            rgb_u32 = (r << 16) | (g << 8) | b
        sig_hsl = bool(
            rgb_u32 is not None
            and any(
                d.pri_address == addr and d.category == "rgb_light" and d.proto != "miot"
                for d in self.mesh.devices_by_did.values()
            )
        )
        pdus = self.mesh.build_group_command_pdus(
            addr,
            siid=siid,
            piid=piid,
            value=value,
            props=props,
            onoff=onoff,
            brightness_pct=brightness_pct,
            color_temp_k=color_temp_k,
            rgb_u32=rgb_u32,
            sig_hsl=sig_hsl,
        )
        if not pdus:
            return False, f"unable to build Mesh group command for 0x{addr:04X}"
        ok, detail = await self._send_any_mesh_pdus(pdus, allow_on_demand=True)
        if ok:
            now = time.monotonic()
            member_dids: set[str] = set()
            for dev in self.mesh.devices_by_did.values():
                if dev.pri_address == addr and dev.is_group and dev.member_dids:
                    member_dids.update(dev.member_dids)
            for dev in list(self.mesh.devices_by_did.values()):
                if dev.pri_address != addr and dev.did not in member_dids:
                    continue
                self.mesh.apply_group_command_state(
                    dev,
                    now=now,
                    siid=siid,
                    piid=piid,
                    value=value,
                    props=props,
                    onoff=onoff,
                    brightness_pct=brightness_pct,
                    color_temp_k=color_temp_k,
                    rgb_u32=rgb_u32,
                )
                self._notify_listeners(did=dev.did, discover=False)
        return ok, detail
    async def async_send_group_command(
        self,
        group_addr: int,
        *,
        siid: int = 2,
        piid: int = 1,
        value: Any = True,
        props: list[tuple[int, int, Any]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_color: tuple[int, int, int] | Sequence[int] | None = None,
    ) -> bool:
        """Send unacknowledged Mesh group multicast command (`0xC000..0xFEFF`); returns True on TX success."""
        ok, _detail = await self.async_send_group_command_detailed(
            group_addr,
            siid=siid,
            piid=piid,
            value=value,
            props=props,
            onoff=onoff,
            brightness_pct=brightness_pct,
            color_temp_k=color_temp_k,
            rgb_color=rgb_color,
        )
        return ok
    async def async_query_device_state(self, did: str) -> bool:
        """Send `GET` queries for a device's primary properties, aborting early if GATT drops."""
        dev = self.mesh.devices_by_did.get(did)
        if (
            dev is None
            or not self.mesh.keys_ready
            or dev.pri_address <= 0
            or dev.is_group
            or is_sleepy_mesh_device(dev.model, dev.category, dev.urn)
        ):
            return False
        props = query_props_for_device(dev)
        sent_any = False
        for siid, piid in props:
            if not self._running:
                break
            pdus = self.mesh.build_get_property_pdus(did, siid, piid, dual_fallback=True)
            ok, _detail = await self._send_any_mesh_pdus_targeted(
                pdus, prefer_mac=dev.mac, target_did=dev.did, allow_on_demand=False
            )
            if ok:
                sent_any = True
            elif not self._has_any_gatt():
                break
        return sent_any
