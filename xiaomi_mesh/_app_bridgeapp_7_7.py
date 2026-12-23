from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.app', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _BridgeAppSplitMixin7:
    __slots__ = ()

    def _observe_known_device_reset(
        self,
        mac: str,
        *,
        kind: str,
        pb_gatt: bool,
        proxy_key: str = "",
    ) -> None:
        if self.mesh.has_fresh_registered(mac):
            return
        self.mesh.note_unprovisioned_seen(mac)
        dev, newly_marked = self.mesh.mark_device_factory_reset(mac)
        if dev is None:
            return
        if newly_marked:
            self.self_healer.reset_mac_backoff(dev.mac)
        snap_prefs = update_device_restore_prefs(
            dev.spec,
            dev.last_values,
            model=dev.model,
            prev_prefs=dev.restore_prefs,
            frozen=False,
        )
        if snap_prefs:
            dev.restore_prefs = snap_prefs
        self.self_healer.freeze_device_prefs(dev.did, snap_prefs)
        if newly_marked:
            self._log_event(
                "heal",
                f"检测到已保存设备疑似误重置：{dev.name} ({dev.mac}, {kind}) via {proxy_key or 'ble'}",
            )
            self._save_mesh_state(fsync=False)
            self.bump_rev()
        self._ensure_self_heal_watchdog()
        if bool(self.store.config["mesh"].get("auto_self_heal", True)):
            self._schedule_self_heal(target_mac=dev.mac, pb_gatt=pb_gatt, delay_s=1.5)
    def _schedule_self_heal(self, *, target_mac: str = "", pb_gatt: bool = False, delay_s: float = 1.5) -> None:
        if self._loop is None or not self._loop.is_running():
            return
        if self._self_heal_task is not None and not self._self_heal_task.done():
            return

        async def _debounced() -> None:
            try:
                await asyncio.sleep(max(0.05, float(delay_s)))
                await self.async_run_self_heal(target_mac=target_mac, pb_gatt=pb_gatt, force=False)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOGGER.debug("debounced self-heal failed: %s", exc)
            finally:
                self._self_heal_task = None

        self._self_heal_task = self._loop.create_task(_debounced(), name="mesh-self-heal")
    def _schedule_restore_switch_settings(self, did: str, *, delay_s: float = 0.8) -> None:
        if self._loop is None or not self._loop.is_running() or not did:
            return

        async def _runner() -> None:
            try:
                if delay_s > 0:
                    await asyncio.sleep(float(delay_s))
                await self._restore_switch_settings(did)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOGGER.debug("restore switch settings failed for %s: %s", did, exc)

        task = self._loop.create_task(_runner(), name=f"mesh-heal-restore-{did}")
        self._restore_tasks.add(task)
        task.add_done_callback(self._restore_tasks.discard)
    async def _restore_switch_settings(self, did: str) -> dict[str, Any]:
        """Restore saved Flex Mode (`凌动开关`) and `default-power-on-state` onto *did*."""
        dev = self.mesh.devices_by_did.get(did)
        if dev is None or not dev.saved or dev.is_group:
            self.self_healer.pop_frozen_prefs(did)
            return {"ok": False, "writes": 0}
        prefs = self.self_healer.peek_frozen_prefs(did) or dict(dev.restore_prefs)
        if dev.spec is None and (dev.model or dev.urn):
            sp = self.spec_registry.get_cached_spec(model=dev.model, urn=dev.urn)
            if sp is None:
                with contextlib.suppress(Exception):
                    sp = await asyncio.to_thread(
                        self.spec_registry.fetch_spec,
                        model=dev.model,
                        urn=dev.urn,
                        timeout=6.0,
                    )
            if sp is not None:
                dev.spec = sp
        writes = build_restore_writes(prefs, dev.spec, dev.model)
        if not writes:
            self.self_healer.pop_frozen_prefs(did)
            self._save_mesh_state(fsync=False)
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
                    res = await self.send_mesh_property_detailed(did, siid, piid, val)
                    if res.get("sent"):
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
            self._save_mesh_state(fsync=False)
        if prefs:
            dev.restore_prefs = dict(prefs)
            with contextlib.suppress(Exception):
                self.store.upsert_mesh_device(
                    {
                        "did": dev.did,
                        "name": dev.name,
                        "mac": dev.mac,
                        "pri_address": dev.pri_address,
                        "restore_prefs": dev.restore_prefs,
                    },
                    fsync=False,
                )
        for item in reversed(self.self_healer.history):
            if item.get("did") == did:
                item["restored_flex"] = bool(item.get("restored_flex") or restored_flex)
                item["restored_power_on"] = bool(item.get("restored_power_on") or restored_pon)
                break
        if restored_flex or restored_pon:
            parts = []
            if restored_flex:
                parts.append("凌动开关")
            if restored_pon:
                parts.append("上电状态")
            self._log_event("heal", f"已自动恢复 {dev.name} 的{'与'.join(parts)}设置")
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
        """Execute dual-path BLE Mesh self-healing (`0x1827` PB-GATT + LAN gateway `miIO` UDP)."""
        async with self._self_heal_run_lock:
            norm_target = normalize_mac(target_mac) if target_mac else ""
            pb_healed: list[dict[str, Any]] = []

            # Path 1: Standard SIG 0x1827 PB-GATT in-place re-provisioning (zero Xiaomi gateway required)
            nearby_sig = list(self.pool.get_nearby_unprov_sig().values())
            if self.local_ble is not None:
                nearby_sig = _merge_nearby_lists(nearby_sig, self.local_ble.get_nearby_unprovisioned())
            sig_by_mac = {
                normalize_mac(str(u.get("mac") or "")): u
                for u in nearby_sig
                if isinstance(u, dict) and u.get("mac")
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
                    prov_res = await self.provision_sig_device(
                        dev.mac,
                        name=dev.name,
                        pri_address=dev.pri_address if dev.pri_address > 0 else None,
                        category=dev.category,
                        config_wait_s=8.0,
                    )
                    live_dev = self.mesh.devices_by_did.get(dev.did)
                    self.self_healer.reset_mac_backoff(dev.mac)
                    new_pri = int(prov_res.get("device", {}).get("pri_address") or dev.pri_address)
                    self.self_healer.record_recovery(
                        did=dev.did,
                        mac=dev.mac,
                        name=dev.name,
                        path="pb_gatt",
                        gateway="esphome_pb_gatt",
                        old_pri=old_pri,
                        new_pri=new_pri,
                    )
                    self._log_event("heal", f"PB-GATT 自动自愈完成：{dev.name} ({dev.mac} -> 0x{new_pri:04X})")
                    await self._restore_switch_settings(live_dev.did if live_dev is not None else dev.did)
                    pb_healed.append({"did": dev.did, "mac": dev.mac, "pri_address": new_pri})
                except Exception as exc:
                    _LOGGER.debug("PB-GATT self-heal failed for %s: %s", dev.mac, exc)

            # Path 2: LAN Xiaomi BLE Mesh Gateway miIO UDP :54321 re-bind (0xFE95 / Mesh 2.0)
            gateways = self.store.config.get("mesh_gateways", [])
            gw_res: dict[str, Any] = {"ok": True, "scanned_gateways": 0, "matched_macs": [], "bound": []}
            if gateways:
                known_by_mac: dict[str, MeshDevice] = {}
                for dev in self.mesh.devices_by_did.values():
                    if not dev.saved or dev.is_group or not dev.mac:
                        continue
                    if norm_target and dev.mac != norm_target:
                        continue
                    if force or dev.factory_reset_pending or self.store.config["mesh"].get("auto_self_heal", True):
                        known_by_mac[dev.mac] = dev
                if known_by_mac:
                    gw_res = await self.self_healer.async_scan_and_bind(
                        gateways,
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
                            self._log_event(
                                "heal",
                                f"已通过局域网小米网关「{b.get('gateway_name') or b.get('gateway_ip')}」重绑误重置开关 {bdev.name} ({bmac})，等待新单播地址上线",
                            )
            self.bump_rev()
            return {
                "ok": True,
                "pb_gatt_healed": pb_healed,
                "gateway_bound": gw_res.get("bound", []),
                "scanned_gateways": int(gw_res.get("scanned_gateways", 0)),
                "history": list(self.self_healer.history),
            }
    def upsert_mesh_gateway(
        self,
        ip: str,
        token: str = "",
        *,
        name: str = "",
        did: str = "",
        model: str = "",
        enabled: bool = True,
    ) -> dict[str, Any]:
        """Add or update a LAN Xiaomi BLE Mesh gateway and start watchdog if needed."""
        entry = self.store.upsert_mesh_gateway(ip, token, name=name, did=did, model=model, enabled=enabled)
        self._ensure_self_heal_watchdog()
        self.bump_rev()
        return entry
    def remove_mesh_gateway(self, ip_or_did: str) -> bool:
        """Remove a LAN Xiaomi BLE Mesh gateway by IP or DID."""
        ok = self.store.remove_mesh_gateway(ip_or_did)
        if ok:
            self.bump_rev()
        return ok
    def _has_pending_reset_devices(self) -> bool:
        return any(
            d.saved and not d.is_group and d.mac and d.factory_reset_pending
            for d in self.mesh.devices_by_did.values()
        )
    def _ensure_self_heal_watchdog(self) -> None:
        if (
            self._loop is None
            or not self._loop.is_running()
            or not bool(self.store.config["mesh"].get("auto_self_heal", True))
            or (not self.store.config.get("mesh_gateways") and not self._has_pending_reset_devices())
        ):
            return
        if self._self_heal_watchdog_task is None or self._self_heal_watchdog_task.done():
            self._self_heal_watchdog_task = self._loop.create_task(
                self._self_heal_watchdog_loop(),
                name="mesh-self-heal-watchdog",
            )
    async def _self_heal_watchdog_loop(self) -> None:
        try:
            while True:
                interval = PENDING_WATCHDOG_INTERVAL_S if self._has_pending_reset_devices() else WATCHDOG_INTERVAL_S
                await asyncio.sleep(interval)
                if not bool(self.store.config["mesh"].get("auto_self_heal", True)):
                    continue
                if not self.store.config.get("mesh_gateways") and not self._has_pending_reset_devices():
                    continue
                if not any(d.saved and not d.is_group and d.mac for d in self.mesh.devices_by_did.values()):
                    continue
                if (
                    not self._has_pending_reset_devices()
                    and not self.pool.get_nearby_unprov_xiaomi()
                    and not self.pool.get_nearby_unprov_sig()
                    and not self._unreachable_dids
                    and not (self.local_ble is not None and self.local_ble.get_nearby_unprovisioned())
                ):
                    continue
                with contextlib.suppress(Exception):
                    await self.async_run_self_heal(force=False)
        except asyncio.CancelledError:
            return
    def _local_ble_status_dict(self) -> dict[str, object]:
        cfg = self.store.config.get("local_ble", {})
        err = self.local_ble_error or (self.local_ble.last_error if self.local_ble is not None else "")
        return {
            "enabled": bool(cfg.get("enabled", True)),
            "adapter": str(cfg.get("adapter") or ""),
            "active": self.local_ble is not None,
            "connected": bool(self.local_ble is not None and self.local_ble.connected),
            "ble_mac": self.local_ble.connected_mac if self.local_ble is not None else "",
            "error": err,
        }
    async def apply_local_ble_config(
        self,
        *,
        enabled: bool,
        adapter: str = "",
        persist: bool = True,
    ) -> dict[str, object]:
        """Apply and optionally persist host Bluetooth adapter settings cleanly without failing headless hosts."""
        clean_adapter = "".join(ch for ch in str(adapter or "").strip() if ch.isalnum() or ch in "-_:.")[:32]
        if persist:
            self.store.set_local_ble(enabled=bool(enabled), adapter=clean_adapter)
        else:
            self.store.config["local_ble"] = {"enabled": bool(enabled), "adapter": clean_adapter}

        prev = self.local_ble
        if prev is not None:
            self.local_ble = None
            with contextlib.suppress(Exception):
                await prev.stop()

        if not enabled:
            self.local_ble_error = ""
            self.bump_rev()
            return self._local_ble_status_dict()

        if not has_bleak():
            self.local_ble_error = "未安装 bleak（独立版请使用 :ble 蓝牙镜像或 pip install '.[ble]'）"
            _LOGGER.info("Local BLE skipped (bleak not installed); continuing with ESPHome proxies")
            self.bump_rev()
            return self._local_ble_status_dict()

        ble = LocalBleakBackend(
            self.mesh,
            adapter=clean_adapter,
            on_mesh_event=self._on_mesh_event,
            on_mibeacon_adv=self._on_mibeacon_adv,
            on_gatt_connected=lambda mac, mtu: self._on_gatt_connected(
                SimpleNamespace(ble_mac=mac, proxy_key="local_ble", mtu=mtu)  # type: ignore[arg-type]
            ),
            has_external_gatt=lambda: self.pool.has_active_gatt,
        )
        try:
            if await ble.start():
                self.local_ble = ble
                self.local_ble_error = ""
            else:
                self.local_ble = None
                self.local_ble_error = "未安装 bleak（独立版请使用 :ble 蓝牙镜像或 pip install '.[ble]'）"
                _LOGGER.info("Local BLE skipped (bleak unavailable); continuing with ESPHome proxies")
        except Exception as exc:
            self.local_ble = None
            self.local_ble_error = f"本机蓝牙不可用: {exc}"
            _LOGGER.info("Local BLE adapter unavailable (%s); continuing with ESPHome proxies", exc)
        self.bump_rev()
        return self._local_ble_status_dict()
    async def start(self, *, enable_web: bool = True, enable_local_ble: bool | None = None) -> None:
        self._loop = asyncio.get_running_loop()
        await self.reload_proxies()
        await self.pool.start()

        local_cfg = self.store.config.get("local_ble", {})
        want_local_ble = bool(local_cfg.get("enabled", True)) if enable_local_ble is None else bool(enable_local_ble)
        in_test_harness = enable_local_ble is None and (
            "unittest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
        )
        if want_local_ble and not in_test_harness:
            await self.apply_local_ble_config(
                enabled=True,
                adapter=str(local_cfg.get("adapter") or ""),
                persist=False,
            )

        self.mqtt.start()
        if any(d.spec is None and (d.model or d.urn) for d in self.mesh.devices_by_did.values()):
            self._spec_task = self._loop.create_task(self.sync_missing_specs(), name="miot-spec-sync")
        in_test_env = "unittest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
        if not in_test_env:
            self._ensure_self_heal_watchdog()
        if self._trim_handle is not None:
            self._trim_handle.cancel()
        self._trim_handle = self._loop.call_later(45.0, self._on_trim_idle_caches)

        if enable_web:
            web_cfg = self.store.config.get("web", {})
            whost = str(web_cfg.get("host") or "127.0.0.1")
            wport = int(web_cfg.get("port") or 18090)
            self._web_server = create_web_server(self, self._loop, whost, wport)
            start_web_thread(self._web_server)
            _LOGGER.info("Web UI listening on http://%s:%d", whost, wport)
            tok_path = getattr(self._web_server, "auth_token_path", None)
            if tok_path is not None:
                _LOGGER.info(
                    "Web UI auth token file: %s (mode 0600; enter token in login prompt or Bearer header)",
                    tok_path,
                )
            trusted = getattr(self._web_server, "trusted_proxies", ())
            if not getattr(self._web_server, "allow_lan", True):
                _LOGGER.info(
                    "Web UI LAN access disabled: only loopback and trusted proxies (%s) are accepted",
                    ", ".join(str(n) for n in trusted) or "none",
                )
            elif trusted:
                _LOGGER.info(
                    "Web UI trusting HA Ingress requests from proxy networks: %s",
                    ", ".join(str(n) for n in trusted),
                )
    def _on_trim_idle_caches(self) -> None:
        self._trim_handle = None
        with contextlib.suppress(Exception):
            self.spec_registry.trim_idle_caches()
    async def stop(self) -> None:
        self._stopping = True
        try:
            if self._trim_handle is not None:
                self._trim_handle.cancel()
                self._trim_handle = None
            if self._web_server is not None:
                evt = getattr(self._web_server, "_sse_shutdown_evt", None)
                if evt is not None:
                    evt.set()
            with self._sse_lock:
                sse_subs = list(self._sse_subs)
                self._sse_subs.clear()
            for q in sse_subs:
                with contextlib.suppress(Exception):
                    with q.mutex:
                        q.queue.clear()
                    q.put_nowait(None)
            verify_tasks = list(self._cmd_verifier.tasks)
            self._cmd_verifier.clear()
            if verify_tasks:
                await asyncio.gather(*verify_tasks, return_exceptions=True)
            for task_attr in ("_spec_task", "_sync_task", "_self_heal_task", "_self_heal_watchdog_task"):
                task = getattr(self, task_attr, None)
                if task is not None:
                    setattr(self, task_attr, None)
                    if not task.done():
                        task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
            for rtask in list(self._restore_tasks):
                if not rtask.done():
                    rtask.cancel()
            if self._restore_tasks:
                await asyncio.gather(*list(self._restore_tasks), return_exceptions=True)
            self._restore_tasks.clear()
            if self._web_server is not None:
                srv = self._web_server
                self._web_server = None
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.to_thread(srv.shutdown), timeout=3.0)
                with contextlib.suppress(Exception):
                    srv.server_close()
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self.mqtt.stop)
            if self.local_ble is not None:
                ble = self.local_ble
                self.local_ble = None
                with contextlib.suppress(Exception):
                    await ble.stop()
            with contextlib.suppress(Exception):
                if self._cloud_qr is not None:
                    self._cloud_qr.clear()
                await self.pool.stop()
        finally:
            self._maybe_persist_mesh_state(force=True)
