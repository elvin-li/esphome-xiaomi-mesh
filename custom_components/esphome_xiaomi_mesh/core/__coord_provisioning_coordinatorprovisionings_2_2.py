from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('._coord_provisioning', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _CoordinatorProvisioningSelfHealMixinSplitMixin2:
    __slots__ = ()

    async def _async_restore_healed_switch(self, did: str) -> dict[str, Any]:
        """Restore saved Flex Mode (`凌动开关`) and `default-power-on-state` onto *did*."""
        dev = self.mesh.devices_by_did.get(did)
        if dev is None or not dev.saved or dev.is_group:
            self.self_healer.pop_frozen_prefs(did)
            return {"ok": False, "writes": 0}
        prefs = self.self_healer.peek_frozen_prefs(did) or dict(dev.restore_prefs)
        if dev.spec is None and (dev.model or dev.urn):
            self._attach_cached_spec(dev)
        if dev.spec is None and (dev.model or dev.urn):
            with contextlib.suppress(Exception):
                sp = await self.hass.async_add_executor_job(
                    lambda m=dev.model, u=dev.urn: self.spec_registry.fetch_spec(model=m, urn=u, timeout=6.0)
                )
                if sp is not None:
                    dev.spec = sp
        writes = build_restore_writes(prefs, dev.spec, dev.model)
        if not writes:
            self.self_healer.pop_frozen_prefs(did)
            self._runtime_dirty = True
            self._schedule_runtime_save()
            return {"ok": True, "writes": 0, "restored_flex": False, "restored_power_on": False}

        restored_flex = False
        restored_pon = False
        all_ok = True
        flex_siid = prefs.get("flex_siid")
        flex_piid = prefs.get("flex_piid")
        pon_siid = prefs.get("power_on_siid")
        pon_piid = prefs.get("power_on_piid")
        flex_prop = find_switch_flex_prop(dev.spec, dev.model)
        pon_prop = find_default_power_on_prop(dev.spec)
        eff_flex_key = (
            (int(flex_siid), int(flex_piid))
            if isinstance(flex_siid, int) and isinstance(flex_piid, int)
            else ((flex_prop[0], flex_prop[1]) if flex_prop is not None else None)
        )
        eff_pon_key = (
            (int(pon_siid), int(pon_piid))
            if isinstance(pon_siid, int) and isinstance(pon_piid, int)
            else pon_prop
        )
        self._restoring_dids.add(did)
        try:
            for siid, piid, val in writes:
                sent_ok = False
                for attempt in range(2):
                    ok_tx, _detail = await self.async_set_property_detailed(did, siid, piid, val)
                    if ok_tx:
                        sent_ok = True
                        break
                    if attempt == 0:
                        await asyncio.sleep(2.0)
                if sent_ok:
                    if eff_flex_key is not None and (siid, piid) == eff_flex_key:
                        restored_flex = True
                    elif eff_pon_key is not None and (siid, piid) == eff_pon_key:
                        restored_pon = True
                else:
                    all_ok = False
        finally:
            self._restoring_dids.discard(did)

        if all_ok:
            self.self_healer.pop_frozen_prefs(did)

        if prefs:
            dev.restore_prefs = dict(prefs)
            self._persist_rebound_device_to_entry(dev)
            self._runtime_dirty = True
            self._schedule_runtime_save()
        for item in reversed(self.self_healer.history):
            if item.get("did") == did:
                item["restored_flex"] = bool(item.get("restored_flex") or restored_flex)
                item["restored_power_on"] = bool(item.get("restored_power_on") or restored_pon)
                break
        if restored_flex or restored_pon:
            _LOGGER.info(
                "Restored post-reset settings for %s (flex=%s, power_on=%s)",
                dev.name or did,
                restored_flex,
                restored_pon,
            )
        return {
            "ok": True,
            "writes": len(writes),
            "restored_flex": restored_flex,
            "restored_power_on": restored_pon,
        }
    async def async_run_self_heal(
        self,
        *,
        target_mac: str = "",
        pb_gatt: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Run dual-path self-healing (`0x1827` PB-GATT and LAN Xiaomi gateway `miIO` UDP)."""
        async with self._self_heal_run_lock:
            norm_target = normalize_mac(target_mac) if target_mac else ""
            pb_healed: list[dict[str, Any]] = []
            sig_by_mac = {
                normalize_mac(k): v
                for k, v in self.all_nearby_unprov_sig.items()
                if normalize_mac(k)
            }
            pb_targets = [
                dev
                for dev in list(self.mesh.devices_by_did.values())
                if dev.saved
                and not dev.is_group
                and dev.mac
                and (dev.factory_reset_pending or (norm_target and dev.mac == norm_target and pb_gatt))
                and (not norm_target or dev.mac == norm_target)
                and dev.mac in sig_by_mac
                and not self.mesh.has_fresh_registered(dev.mac)
                and self.self_healer.can_attempt_mac(dev.mac, kind="pb", force=force)
            ]
            for dev in pb_targets:
                old_pri = dev.pri_address
                self.self_healer.record_mac_attempt(dev.mac, kind="pb")
                self.self_healer.freeze_device_prefs(
                    dev.did,
                    update_device_restore_prefs(
                        dev.spec,
                        dev.last_values,
                        model=dev.model,
                        prev_prefs=dev.restore_prefs,
                        frozen=False,
                    ),
                )
                try:
                    prov = await self.async_provision_sig_device(
                        dev.mac,
                        pri_address=dev.pri_address if dev.pri_address > 0 else self.suggest_next_unicast_address(),
                        category=dev.category,
                    )
                    live_dev = self.mesh.devices_by_did.get(dev.did) or dev
                    self.self_healer.reset_mac_backoff(live_dev.mac)
                    new_pri = int(prov.get("pri_address") or live_dev.pri_address)
                    self.self_healer.record_recovery(
                        did=live_dev.did,
                        mac=live_dev.mac,
                        name=live_dev.name,
                        path="pb_gatt",
                        gateway="ha_pb_gatt",
                        old_pri=old_pri,
                        new_pri=new_pri,
                    )
                    await self._async_restore_healed_switch(live_dev.did)
                    pb_healed.append({"did": live_dev.did, "mac": live_dev.mac, "pri_address": new_pri})
                except Exception as exc:
                    _LOGGER.debug("HA PB-GATT self-heal failed for %s: %s", dev.mac, exc)

            gw_res: dict[str, Any] = {"ok": True, "scanned_gateways": 0, "matched_macs": [], "bound": []}
            if self._mesh_gateways:
                known_by_mac: dict[str, MeshDevice] = {}
                for dev in self.mesh.devices_by_did.values():
                    if not dev.saved or dev.is_group or not dev.mac:
                        continue
                    if norm_target and dev.mac != norm_target:
                        continue
                    if force or dev.factory_reset_pending or self.auto_self_heal:
                        known_by_mac[dev.mac] = dev
                if known_by_mac:
                    gw_res = await self.self_healer.async_scan_and_bind(
                        self._mesh_gateways,
                        known_by_mac,
                        target_mac=norm_target,
                        force=force,
                    )
                    for b in gw_res.get("bound", []):
                        bmac = str(b.get("mac") or "")
                        bdev, _ = self.mesh.mark_device_factory_reset(bmac)
                        if bdev is not None:
                            snap_p = update_device_restore_prefs(
                                bdev.spec,
                                bdev.last_values,
                                model=bdev.model,
                                prev_prefs=bdev.restore_prefs,
                                frozen=False,
                            )
                            if snap_p:
                                bdev.restore_prefs = snap_p
                            self.self_healer.freeze_device_prefs(bdev.did, snap_p)
                            _LOGGER.info(
                                "Re-bound reset switch %s (%s) via LAN Xiaomi gateway %s",
                                bdev.name or bdev.did,
                                bmac,
                                b.get("gateway_name") or b.get("gateway_ip"),
                            )
            self._notify_hub_listeners()
            return {
                "ok": True,
                "pb_gatt_healed": pb_healed,
                "gateway_bound": gw_res.get("bound", []),
                "scanned_gateways": int(gw_res.get("scanned_gateways", 0)),
                "history": list(self.self_healer.history),
            }
    def _has_pending_reset_devices(self) -> bool:
        return any(
            d.saved and not d.is_group and d.mac and d.factory_reset_pending
            for d in self.mesh.devices_by_did.values()
        )
    def _ensure_self_heal_watchdog(self) -> None:
        if not self._running or not self.auto_self_heal:
            return
        if not self._mesh_gateways and not self._has_pending_reset_devices():
            return
        if self._self_heal_watchdog_task is None or self._self_heal_watchdog_task.done():
            self._self_heal_watchdog_task = self.hass.async_create_background_task(
                self._self_heal_watchdog_loop(),
                name=f"esphome_xiaomi_mesh_self_heal_wd_{self.entry.entry_id}",
            )
    async def _self_heal_watchdog_loop(self) -> None:
        try:
            while self._running:
                interval = PENDING_WATCHDOG_INTERVAL_S if self._has_pending_reset_devices() else WATCHDOG_INTERVAL_S
                await asyncio.sleep(interval)
                if not self._running or not self.auto_self_heal:
                    continue
                if not self._mesh_gateways and not self._has_pending_reset_devices():
                    continue
                if not any(d.saved and not d.is_group and d.mac for d in self.mesh.devices_by_did.values()):
                    continue
                if (
                    not self._has_pending_reset_devices()
                    and not self.all_nearby_unprov_xiaomi
                    and not self.all_nearby_unprov_sig
                    and not self._unreachable_dids
                ):
                    continue
                with contextlib.suppress(Exception):
                    await self.async_run_self_heal(force=False)
        except asyncio.CancelledError:
            return
    async def async_provision_sig_device(
        self,
        mac: str,
        *,
        pri_address: int,
        category: str = "switch",
        name: str = "",
    ) -> dict:
        """Provision a standard SIG Mesh `0x1827` PB-GATT device via HA Bluetooth or direct `:6053` proxies."""
        if not self.mesh.keys_ready:
            raise ProvisioningError("Mesh NetKey / AppKey not configured")
        norm_mac = mac.strip().upper()
        if norm_mac in self.all_nearby_unprov_xiaomi and norm_mac not in self.all_nearby_unprov_sig:
            raise ProvisioningError(
                f"{norm_mac} is broadcasting Xiaomi proprietary 0xFE95 unprovisioned Mesh, "
                "not standard SIG 0x1827 PB-GATT; pair once in Mi Home then import NetKey/AppKey"
            )
        ble_dev = self._bt_ble_device_from_address(norm_mac, connectable=True)
        if ble_dev is None and norm_mac in self.nearby_unprov_sig:
            ble_dev = self.nearby_unprov_sig[norm_mac].get("device")

        existing_dev = self.mesh.devices_by_mac.get(norm_mac)
        existing_saved = (
            existing_dev if (existing_dev is not None and existing_dev.saved and not existing_dev.is_group) else None
        )

        def _resolve_addr(requested: int, num_elements: int) -> int:
            def _slot_available(addr_val: int) -> bool:
                if self.mesh.is_provisioner_address(addr_val):
                    return False
                occ = self.mesh.addr_to_dev.get(addr_val)
                if occ is None:
                    return True
                return existing_saved is not None and occ[0] is existing_saved

            if (
                validate_device_unicast_span(
                    requested,
                    num_elements,
                    controller_addr=self.mesh.unicast_address,
                )
                is None
                and all(_slot_available(requested + off) for off in range(num_elements))
            ):
                return requested
            return self.mesh.suggest_next_unicast_address(start=requested, ele_num=num_elements)

        if ble_dev is None and self.pool.running:
            res = await self.pool.provision_pb_gatt(
                norm_mac,
                pri_address=pri_address,
                resolve_address=_resolve_addr,
            )
        elif ble_dev is None:
            raise ProvisioningError(
                f"BLE device {norm_mac} not currently visible via HA Bluetooth or direct ESPHome proxies"
            )
        else:
            async with self._prov_lock:
                self._provisioning = True
                try:
                    q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)

                    def _on_prov_disc(_cl) -> None:
                        def _sig() -> None:
                            with contextlib.suppress(asyncio.QueueFull):
                                q.put_nowait(b"")

                        self.hass.loop.call_soon_threadsafe(_sig)

                    client = await bleak_retry_connector.establish_connection(
                        _BleakClientCls,
                        ble_dev,
                        f"sig_prov_{norm_mac}",
                        disconnected_callback=_on_prov_disc,
                    )
                    try:
                        asm = make_prov_sar_assembler()

                        def _on_prov_notify(_sender, data: bytearray) -> None:
                            assembled = asm.feed(bytes(data))
                            if assembled is not None and assembled[0] == PROXY_MSG_PROV:
                                def _put(item: bytes = assembled[1]) -> None:
                                    with contextlib.suppress(asyncio.QueueFull):
                                        q.put_nowait(item)

                                self.hass.loop.call_soon_threadsafe(_put)

                        await asyncio.wait_for(
                            client.start_notify(GATT_PROV_DATA_OUT_UUID, _on_prov_notify),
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
                            net_key=self.mesh.net_key,
                            iv_index=self.mesh.iv_index,
                            pri_address=pri_address,
                            flags=0x02 if self.mesh.iv_update_in_progress else 0x00,
                            resolve_address=_resolve_addr,
                        )
                        res = await prov.run(_write_pdu, _recv_pdu)
                    finally:
                        with contextlib.suppress(BaseException):
                            await finish_cleanup(self._safe_disconnect_client(client), grace=_DISCONNECT_TIMEOUT_S)
                finally:
                    self._provisioning = False

        self.nearby_unprov_sig.pop(norm_mac, None)
        self.mesh.purge_replay_cache_for_addrs(range(res.pri_address, res.pri_address + res.ele_num))
        dev_key_hex = res.device_key.hex()
        if existing_saved is not None:
            if existing_saved.pri_address != res.pri_address:
                self.mesh.rebind_device_unicast_in_place(existing_saved, res.pri_address)
            self.mesh.clear_device_factory_reset(existing_saved)
            existing_saved.dev_key = dev_key_hex
            existing_saved.ele_num = res.ele_num
            if name:
                existing_saved.name = name
            prov_dev = existing_saved
        else:
            prov_did = f"mesh_{res.pri_address:04x}"
            prov_dev = MeshDevice(
                did=prov_did,
                name=name or f"SIG Mesh 0x{res.pri_address:04X}",
                mac=norm_mac,
                pri_address=res.pri_address,
                ele_num=res.ele_num,
                category=category,
                proto="auto",
                dev_key=dev_key_hex,
                saved=True,
            )
            self.mesh.register_device(prov_dev)
        self.mesh.set_device_key(res.pri_address, res.device_key)
        # Immediately persist provisional device record + DeviceKey + recovery marker BEFORE optional config
        self._persist_provisioned_device_to_entry(
            prov_dev,
            dev_key_hex=dev_key_hex,
            provisioning_pending=True,
        )
        self._runtime_dirty = True
        await self.async_save_runtime_state(fsync=True)
        self._sync_rust_runtime()

        inferred_cat = category
        ele_num = res.ele_num
        configured = False
        if await self.async_ensure_gatt_connected(timeout=10.0, prefer_mac=norm_mac):
            async def _cfg_send(pdus: list[bytes]) -> bool:
                ok, _ = await self._send_any_mesh_pdus(pdus, prefer_mac=norm_mac, allow_on_demand=False)
                return ok

            host_mod = sys.modules.get(self.__class__.__module__)
            cfg_fn = getattr(host_mod, "configure_provisioned_node", configure_provisioned_node)
            cfg = await cfg_fn(
                self.mesh,
                pri_address=res.pri_address,
                dev_key=res.device_key,
                ele_num=res.ele_num,
                category=category,
                send_pdus=_cfg_send,
                wait_event=self._wait_mesh_event,
            )
            self._schedule_runtime_save(force=True)
            configured = bool(cfg.get("configured"))
            inferred_cat = str(cfg.get("inferred_category") or category)
            ele_num = int(cfg.get("ele_num") or res.ele_num)

        if configured:
            prov_dev.category = inferred_cat
            prov_dev.ele_num = ele_num
            self._persist_provisioned_device_to_entry(
                prov_dev,
                dev_key_hex=dev_key_hex,
                provisioning_pending=False,
            )
            self._runtime_dirty = True
            await self.async_save_runtime_state(fsync=True)

        return {
            "did": prov_dev.did,
            "pri_address": res.pri_address,
            "ele_num": ele_num,
            "dev_key": dev_key_hex,
            "category": inferred_cat,
            "configured": configured,
        }
