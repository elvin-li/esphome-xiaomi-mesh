from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.coordinator', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _XiaomiMeshCoordinatorSplitMixin2:
    __slots__ = ()

    @callback
    def _notify_event_listeners(self, dev: MeshDevice, ev_out: dict) -> None:
        siid = int(ev_out.get("siid") or 0)
        eiid = int(ev_out.get("eiid") or 0)
        targets: list[Callable[[str, int, int, dict], None]] = []
        did_cbs = self._event_listeners.get(dev.did)
        if did_cbs:
            targets.extend(did_cbs)
        global_cbs = self._event_listeners.get("")
        if global_cbs:
            targets.extend(global_cbs)
        for cb in targets:
            try:
                cb(dev.did, siid, eiid, ev_out)
            except Exception:
                _LOGGER.exception("Error notifying event entity listener")
        self.hass.bus.async_fire(
            f"{DOMAIN}_event",
            {
                "did": dev.did,
                "name": dev.name,
                "mac": dev.mac,
                "model": dev.model,
                "siid": siid,
                "eiid": eiid,
                "event": str(ev_out.get("event_slug") or f"{siid}:{eiid}"),
                "event_name": str(ev_out.get("event_name") or dev.last_event),
                "data_hex": str(ev_out.get("data_hex") or ""),
            },
        )
    @callback
    def _notify_hub_listeners(self) -> None:
        """Invoke global and hub/discovery listeners without waking per-device entity listeners."""
        targets: list[Callable[[], None]] = [*self._listeners, *self._discovery_listeners]
        for cb in targets:
            try:
                cb()
            except Exception:
                _LOGGER.exception("Error notifying hub listener")
    @callback
    def _notify_listeners(
        self,
        *,
        did: str | None = None,
        mac: str | None = None,
        discover: bool | None = None,
    ) -> None:
        """Invoke matching device/MAC listeners, global listeners, and discovery listeners when needed."""
        targets: list[Callable[[], None]] = list(self._listeners)
        if discover is True or discover is None or (did is None and mac is None):
            targets.extend(self._discovery_listeners)
        if did is not None:
            did_cbs = self._did_listeners.get(did)
            if did_cbs:
                targets.extend(did_cbs)
        elif mac is not None:
            mac_cbs = self._mac_listeners.get(mac.strip().upper())
            if mac_cbs:
                targets.extend(mac_cbs)
        else:
            for cbs in list(self._did_listeners.values()):
                targets.extend(cbs)
            for cbs in list(self._mac_listeners.values()):
                targets.extend(cbs)
        for cb in targets:
            try:
                cb()
            except Exception:
                _LOGGER.exception("Error notifying entity listener")
    # ------------------------------------------------------------------
    # Home Assistant 2026.9+ Bluetooth helpers
    # ------------------------------------------------------------------

    def _bt_scanner_count(self) -> int:
        if bluetooth is None:
            return 0
        try:
            passive = int(bluetooth.async_scanner_count(self.hass, connectable=False))
            conn = int(bluetooth.async_scanner_count(self.hass, connectable=True))
            return max(passive, conn)
        except Exception:
            return 0
    def _bt_ble_device_from_address(self, mac: str, *, connectable: bool = True) -> Any:
        if bluetooth is None:
            return None
        try:
            return bluetooth.async_ble_device_from_address(self.hass, mac, connectable=connectable)
        except Exception:
            return None
    @callback
    def _watch_raw_adv_mac(self, mac: str) -> None:
        if not self._running or bluetooth is None:
            return
        norm = mac.strip().upper()
        if not norm:
            return
        if norm in self._adv_mac_unsubs:
            self._adv_mac_unsubs.move_to_end(norm)
            return
        try:
            unsub = bluetooth.async_register_advertisement_callback(
                self.hass, self._handle_raw_bt_adv, norm
            )
        except Exception:
            return
        self._adv_mac_unsubs[norm] = unsub
        while len(self._adv_mac_unsubs) > _MAX_ADV_MAC_WATCHES:
            _old_mac, old_unsub = self._adv_mac_unsubs.popitem(last=False)
            with contextlib.suppress(Exception):
                old_unsub()
    @callback
    def _refresh_bt_discovered(self, *, include_raw: bool = False) -> None:
        if bluetooth is None:
            return
        now = time.monotonic()
        for conn_flag in (True, False):
            try:
                infos = bluetooth.async_discovered_service_info(self.hass, connectable=conn_flag)
            except Exception:
                continue
            for info in infos or ():
                if info is None:
                    continue
                mac = normalize_mac(getattr(info, "address", "")) or str(getattr(info, "address", "") or "").upper()
                if not mac or not self._is_relevant_ha_service_info(info, mac):
                    continue
                t_seen = getattr(info, "time", None)
                if isinstance(t_seen, (int, float)) and 0 < t_seen <= now and (now - float(t_seen)) > 120.0:
                    continue
                self._ingest_ha_service_info(
                    info,
                    include_raw=include_raw,
                    connectable_hint=conn_flag,
                )
    def _prune_proxy_caches(self, now: float) -> None:
        cutoff = now - _PROXY_CAND_TTL_S
        for mac in [m for m, (_d, _r, ts) in self._proxy_candidates.items() if ts < cutoff]:
            self._proxy_candidates.pop(mac, None)
            self._proxy_connectable.pop(mac, None)
        if len(self._proxy_candidates) > _MAX_PROXY_CANDIDATES:
            oldest = sorted(self._proxy_candidates.items(), key=lambda kv: kv[1][2])
            for mac, _ in oldest[: len(self._proxy_candidates) - _MAX_PROXY_CANDIDATES]:
                self._proxy_candidates.pop(mac, None)
                self._proxy_connectable.pop(mac, None)
        for mac in [m for m in self._proxy_connectable if m not in self._proxy_candidates]:
            self._proxy_connectable.pop(mac, None)
        if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
            for mac in [m for m, (_f, ra) in self._cand_backoff.items() if ra <= now]:
                self._cand_backoff.pop(mac, None)
            if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
                by_retry = sorted(self._cand_backoff.items(), key=lambda kv: kv[1][1])
                for mac, _ in by_retry[: len(self._cand_backoff) - _MAX_BACKOFF_ENTRIES]:
                    self._cand_backoff.pop(mac, None)
    @callback
    def _recheck_node_identity_matches(self) -> None:
        if not self.mesh.keys_ready:
            return
        now = time.monotonic()
        for mac, (raw_p, rssi, ts, dev_obj, conn) in list(self._nearby_proxies.items()):
            if now - ts > _PROXY_CAND_TTL_S:
                self._nearby_proxies.pop(mac, None)
                continue
            # Type 0x00 is matched on ingest; only re-evaluate Type 0x01 Node Identity entries
            if not raw_p or raw_p[0] != 0x01:
                continue
            prev_cand = self._proxy_candidates.get(mac)
            if prev_cand is not None and prev_cand[2] >= ts:
                continue
            matched, matched_addr = self.mesh.match_proxy_adv(raw_p, adv_mac=mac)
            if not matched:
                continue
            for reb in self.mesh.pop_pending_rebinds():
                reb_dev = self.mesh.devices_by_did.get(str(reb.get("did") or ""))
                if reb_dev is not None and reb_dev.saved:
                    self._finalize_healed_device(
                        reb_dev,
                        old_pri=int(reb.get("old_pri") or 0),
                        path="node_identity",
                        removed_orphans=reb.get("removed_orphans") or (),
                    )
            self._proxy_candidates[mac] = (dev_obj, rssi, ts)
            if conn:
                self._proxy_connectable[mac] = True
            if self.mesh.bind_node_identity_mac(matched_addr, mac):
                self._runtime_dirty = True
                self._schedule_runtime_save()
    def _wake_gatt_loop(self) -> None:
        if self._gatt_wake is not None:
            self._gatt_wake.set()
    def _spawn_bg_task(self, coro: Any, *, name: str) -> asyncio.Task:
        task = self.hass.async_create_background_task(coro, name=name)
        self._bg_tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._bg_tasks.discard(t)
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()

        task.add_done_callback(_done)
        return task
    def _check_duplicate_controller_entry(self) -> None:
        merged = self._merged_entry_config()
        nk = str(merged.get(CONF_NET_KEY) or "").strip()
        if not nk:
            return
        uni = max(1, min(0x7FFF, int(merged.get(CONF_UNICAST_ADDRESS, 1) or 1)))
        try:
            my_uid = compute_controller_unique_id(nk, uni)
        except ValueError:
            return
        cfg_entries = getattr(self.hass, "config_entries", None)
        async_entries = getattr(cfg_entries, "async_entries", None)
        if not callable(async_entries):
            return
        for other in async_entries(DOMAIN):
            if other.entry_id == self.entry.entry_id:
                continue
            other_merged = {**other.data, **other.options}
            other_nk = str(other_merged.get(CONF_NET_KEY) or "").strip()
            if not other_nk:
                continue
            other_uni = max(1, min(0x7FFF, int(other_merged.get(CONF_UNICAST_ADDRESS, 1) or 1)))
            try:
                other_uid = compute_controller_unique_id(other_nk, other_uni)
            except ValueError:
                continue
            if other_uid == my_uid or other.unique_id == my_uid:
                raise ConfigEntryError(
                    f"Duplicate Mesh controller {my_uid} conflicts with existing entry {other.entry_id}"
                )
    async def async_start(self) -> None:
        if self._running:
            return
        self._check_duplicate_controller_entry()
        self._running = True
        self._gatt_wake = asyncio.Event()
        try:
            # Offload gzipped MIoT catalog decompression to the executor thread pool
            await self.hass.async_add_executor_job(self.spec_registry.preload_catalog)
            await self._async_load_runtime_state()
            for dev in list(self.mesh.devices_by_did.values()):
                self._attach_cached_spec(dev)

            # Subscribe HA Bluetooth global passive callback
            if bluetooth is not None:
                try:
                    self._unsub_bt = bluetooth.async_register_callback(
                        self.hass,
                        self._handle_bt_adv,
                        bluetooth.BluetoothCallbackMatcher(connectable=False),
                        bluetooth.BluetoothScanningMode.PASSIVE,
                    )
                except Exception as exc:
                    _LOGGER.debug("HA Bluetooth callback unavailable (%s); direct ESPHome pool remains active", exc)
                    self._unsub_bt = None

            # Watch known Mesh & MiBeacon MACs for raw 0x2A packet delivery (bypasses dedup)
            for dev in list(self.mesh.devices_by_did.values()):
                if dev.mac:
                    self._watch_raw_adv_mac(dev.mac)
            for mac in list(self._mibeacon_keys.keys()):
                self._watch_raw_adv_mac(mac)

            # Pull currently cached HA Bluetooth devices once on startup
            self._refresh_bt_discovered(include_raw=True)

            # Start direct ESPHome :6053 pool if configured; otherwise probe mDNS when HA BT has 0 scanners
            if self._proxy_configs:
                self.pool.set_proxies(self._proxy_configs)
                await self.pool.start()
            elif self._bt_scanner_count() == 0:
                self._mdns_task = self.hass.async_create_background_task(
                    self._async_mdns_auto_connect(),
                    name=f"esphome_xiaomi_mesh_mdns_{self.entry.entry_id}",
                )

            if any(dev.spec is None and (dev.model or dev.urn) for dev in self.mesh.devices_by_did.values()):
                self._spec_task = self.hass.async_create_background_task(
                    self._async_fetch_missing_specs(),
                    name=f"esphome_xiaomi_mesh_spec_{self.entry.entry_id}",
                )

            self._gatt_task = self.hass.async_create_background_task(
                self._gatt_loop(),
                name=f"esphome_xiaomi_mesh_gatt_{self.entry.entry_id}",
            )
            self._trim_task = self.hass.async_create_background_task(
                self._async_trim_idle_caches(),
                name=f"esphome_xiaomi_mesh_trim_{self.entry.entry_id}",
            )
            self._schedule_room_assignment(delay_s=1.0)
            self._ensure_self_heal_watchdog()
            self._sync_repair_issues()
            if self._health_monitor_enabled:
                self._register_health_devices()
                self._probe_scheduler.start()
        except BaseException:
            with contextlib.suppress(BaseException):
                await self.async_stop()
            raise
    async def _async_trim_idle_caches(self) -> None:
        try:
            await asyncio.sleep(45.0)
        except asyncio.CancelledError:
            return
        if self._running:
            self.spec_registry.trim_idle_caches()
    @callback
    def _sync_repair_issues(self) -> None:
        if ir is None:
            return
        conflicts = set(getattr(self.pool, "subscription_conflicts", ()) or ()) if self._running else set()
        if not conflicts and not self._active_repair_issues:
            return
        desired = {f"subscription_conflict_{proxy_key}": str(proxy_key) for proxy_key in conflicts}
        for stale_id in list(self._active_repair_issues - set(desired)):
            with contextlib.suppress(Exception):
                ir.async_delete_issue(self.hass, DOMAIN, stale_id)
            self._active_repair_issues.discard(stale_id)
        for issue_id, proxy_key in desired.items():
            if issue_id not in self._active_repair_issues:
                with contextlib.suppress(Exception):
                    ir.async_create_issue(
                        self.hass,
                        DOMAIN,
                        issue_id,
                        is_fixable=False,
                        severity=ir.IssueSeverity.WARNING,
                        translation_key="proxy_subscription_conflict",
                        translation_placeholders={"proxy": proxy_key},
                    )
                self._active_repair_issues.add(issue_id)
    async def _async_mdns_auto_connect(self) -> None:
        try:
            discovered = await self.hass.async_add_executor_job(discover_esphome_mdns, 2.0)
            if not self._running or not discovered or self._proxy_configs:
                return
            cfgs = [
                ProxyConfig(
                    host=d.host,
                    port=d.port,
                    name=d.name,
                    noise_psk=resolve_ha_esphome_noise_psk(self.hass, d.host, d.name),
                )
                for d in discovered
            ]
            self.pool.set_proxies(cfgs)
            await self.pool.start()
            self._probe_scheduler.wake()
            self._notify_hub_listeners()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            _LOGGER.debug("Auto mDNS ESPHome proxy discovery failed: %s", exc)
    @staticmethod
    async def _safe_disconnect_client(client: Any) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.disconnect(), timeout=_DISCONNECT_TIMEOUT_S)
    async def async_stop(self) -> None:
        stop_lock = getattr(self, "_stop_lock", None)
        if stop_lock is None:
            stop_lock = asyncio.Lock()
            self._stop_lock = stop_lock
        async with stop_lock:
            event_waiters = getattr(self, "_event_waiters", None)
            if (
                not self._running
                and self._unsub_bt is None
                and not self._adv_mac_unsubs
                and self._client is None
                and not self.pool.running
                and not self._bg_tasks
                and not self._restore_tasks
                and not event_waiters
            ):
                return
            self._running = False
            probe_sched = getattr(self, "_probe_scheduler", None)
            if probe_sched is not None:
                await probe_sched.stop()
            self._wake_gatt_loop()
            if self._unsub_bt is not None:
                with contextlib.suppress(Exception):
                    self._unsub_bt()
                self._unsub_bt = None
            for unsub in list(self._adv_mac_unsubs.values()):
                with contextlib.suppress(Exception):
                    unsub()
            self._adv_mac_unsubs.clear()
            if event_waiters:
                for _w_kind, _w_src, fut in list(event_waiters):
                    if not fut.done():
                        fut.cancel()
                event_waiters.clear()

            async def _cancel_runtime_tasks(include_cmd_verifier: bool) -> None:
                to_cancel: list[asyncio.Task] = []
                if include_cmd_verifier:
                    to_cancel.extend(t for t in self._cmd_verifier.tasks if not t.done())
                    self._cmd_verifier.clear()
                for task_attr in (
                    "_trim_task",
                    "_spec_task",
                    "_mdns_task",
                    "_sync_task",
                    "_gatt_task",
                    "_room_assign_task",
                    "_self_heal_task",
                    "_self_heal_watchdog_task",
                ):
                    task = getattr(self, task_attr, None)
                    if task is not None:
                        setattr(self, task_attr, None)
                        if not task.done():
                            task.cancel()
                        to_cancel.append(task)
                for rtask in list(self._restore_tasks):
                    if not rtask.done():
                        rtask.cancel()
                    to_cancel.append(rtask)
                self._restore_tasks.clear()
                for bg in list(self._bg_tasks):
                    if not bg.done():
                        bg.cancel()
                    to_cancel.append(bg)
                self._bg_tasks.clear()
                if to_cancel:
                    await asyncio.gather(*to_cancel, return_exceptions=True)

            await _cancel_runtime_tasks(True)
            await self.pool.stop()
            pool_waiters = getattr(self.pool, "_event_waiters", None)
            if pool_waiters:
                for _w_kind, _w_src, fut in list(pool_waiters):
                    if not fut.done():
                        fut.cancel()
                pool_waiters.clear()
            pool_hooks = getattr(self.pool, "_adv_probe_hook", None)
            if pool_hooks:
                for _probe_pdu, (_pkey, fut) in list(pool_hooks.items()):
                    if not fut.done():
                        fut.cancel()
                pool_hooks.clear()
            await _cancel_runtime_tasks(False)

            for issue_id in list(self._active_repair_issues):
                if ir is not None:
                    with contextlib.suppress(Exception):
                        ir.async_delete_issue(self.hass, DOMAIN, issue_id)
                self._active_repair_issues.discard(issue_id)

            if self._client is not None:
                client = self._client
                disc_mac = self.active_proxy_mac if self.active_proxy_source == "ha_bluetooth" else ""
                self._client = None
                self.active_proxy_mac = ""
                self.active_proxy_source = ""
                self._mark_rust_proxy_disconnected(disc_mac)
                with contextlib.suppress(BaseException):
                    await finish_cleanup(self._safe_disconnect_client(client), grace=_DISCONNECT_TIMEOUT_S)

            self._write_locks.clear()
            self._coalesced_writes.clear()
            self._last_watched_info.clear()
            ha_adv_health = getattr(self, "_ha_adv_health", None)
            if ha_adv_health is not None:
                ha_adv_health.clear()
            self._gatt_wake = None

            self._cancel_pending_store_save()
            in_flight_save = getattr(self, "_runtime_save_task", None)
            if in_flight_save is not None:
                self._runtime_save_task = None
                if not in_flight_save.done():
                    in_flight_save.cancel()
                    with contextlib.suppress(BaseException):
                        await in_flight_save

            if (
                self.mesh.keys_ready
                or self._runtime_dirty
                or self._pending_store_flush
                or self.mibeacon_seen_keys
                or self._mibeacon_dynamic_migrated
            ):
                with contextlib.suppress(Exception):
                    await self.async_save_runtime_state(fsync=True)
            self._cancel_pending_store_save()
    def _record_cand_failure(self, mac: str) -> None:
        now = time.monotonic()
        fails, _ = self._cand_backoff.get(mac, (0, 0.0))
        fails += 1
        self._cand_backoff[mac] = (fails, now + ConnectionBackoff.cand_delay(fails))
        if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
            self._prune_proxy_caches(now)
    def _has_ha_bleak_gatt(self) -> bool:
        return bool(self._client is not None and getattr(self._client, "is_connected", False))
    def _ha_esphome_adv_services(self) -> list[str]:
        svcs = getattr(self.hass, "services", None)
        if svcs is None or not hasattr(svcs, "async_services_for_domain"):
            return []
        with contextlib.suppress(Exception):
            esphome_svcs = svcs.async_services_for_domain("esphome")
            if isinstance(esphome_svcs, Mapping):
                return [str(name) for name in esphome_svcs if str(name).endswith("_send_mesh_pdu")]
        return []
    @property
    def has_adv_tx_ready(self) -> bool:
        """Return True when either direct `:6053` pool or HA `esphome.*_send_mesh_pdu` is available."""
        if self.pool.running and self.pool.has_adv_tx:
            return True
        return bool(self._ha_esphome_adv_services())
    def _has_any_gatt(self) -> bool:
        return self._has_ha_bleak_gatt() or self.pool.has_active_gatt
    def _is_relevant_ha_service_info(self, service_info: Any, mac: str) -> bool:
        if (
            mac in self._adv_mac_unsubs
            or mac in self.mesh.devices_by_mac
            or mac in self._mibeacon_keys
        ):
            return True
        raw_sdata = getattr(service_info, "service_data", None)
        if raw_sdata:
            for k in raw_sdata:
                if isinstance(k, str) and k in _PASSIVE_BLE_EXACT_KEYS:
                    return True
                if str(k).strip().lower() in _PASSIVE_BLE_EXACT_KEYS:
                    return True
        raw_mfr = getattr(service_info, "manufacturer_data", None)
        if raw_mfr and 0x0969 in raw_mfr:
            return True
        raw_uuids = getattr(service_info, "service_uuids", None)
        if raw_uuids:
            for u in raw_uuids:
                if isinstance(u, str) and u in _MESH_PROV_SERVICE_UUIDS:
                    return True
                if str(u).strip().lower() in _MESH_PROV_SERVICE_UUIDS:
                    return True
        raw_adv = getattr(service_info, "raw", None)
        return bool(isinstance(raw_adv, (bytes, bytearray)) and raw_adv and _has_relevant_ble_ad(memoryview(raw_adv)))
    def _seen_watched_dispatch(self, mac: str, service_info: Any) -> bool:
        prev = self._last_watched_info.get(mac)
        if prev is not None and prev[1] is service_info:
            return True
        self._last_watched_info[mac] = (id(service_info), service_info)
        self._last_watched_info.move_to_end(mac)
        while len(self._last_watched_info) > _MAX_ADV_MAC_WATCHES:
            self._last_watched_info.popitem(last=False)
        return False
    @callback
    def _handle_bt_adv(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        _change: bluetooth.BluetoothChange,
    ) -> None:
        mac = str(getattr(service_info, "address", "") or "").upper()
        if not mac or not self._is_relevant_ha_service_info(service_info, mac):
            return
        if mac in self._adv_mac_unsubs and self._seen_watched_dispatch(mac, service_info):
            return
        self._ingest_ha_service_info(service_info, include_raw=True)
    @callback
    def _handle_raw_bt_adv(self, service_info: bluetooth.BluetoothServiceInfoBleak) -> None:
        mac = str(getattr(service_info, "address", "") or "").upper()
        if not mac:
            return
        if self._health_monitor_enabled:
            dev_hit = self.mesh.devices_by_mac.get(mac) if hasattr(self.mesh, "devices_by_mac") else None
            if dev_hit is None:
                norm_m = normalize_mac(mac)
                dev_hit = next(
                    (d for d in self.mesh.devices_by_did.values() if d.mac and normalize_mac(d.mac) == norm_m),
                    None,
                )
            if dev_hit is not None and not dev_hit.is_group:
                now = time.monotonic()
                self._lifeguard.record_rx(now)
                prev_adv = self._last_health_adv_ts.get(dev_hit.did)
                if prev_adv is None or (now - prev_adv) >= 5.0:
                    self._last_health_adv_ts[dev_hit.did] = now
                    self._register_health_device(dev_hit)
                    self._health_tracker.record_seen(
                        dev_hit.did, source=TrafficSource.PASSIVE_BEACON, now=now
                    )
                    rec_adv = self._health_tracker.get(dev_hit.did)
                    if rec_adv is not None and rec_adv.state.value == "suspect":
                        self._probe_scheduler.wake()
        if self._seen_watched_dispatch(mac, service_info):
            return
        self._ingest_ha_service_info(service_info, include_raw=True)
    def _record_ha_source_rssi(self, mac: str, source: object, rssi: int) -> None:
        ha_src = str(source or "").strip()
        if not ha_src or not mac:
            return
        src_map = self._ha_source_rssi.get(mac)
        if src_map is None:
            src_map = {}
        put_lru(self._ha_source_rssi, mac, src_map, 512)
        prev = src_map.get(ha_src)
        if prev is None and len(src_map) >= _MAX_PROXIES_PER_DEV:
            weakest = min(src_map, key=src_map.__getitem__)
            if float(rssi) <= src_map[weakest]:
                return
            src_map.pop(weakest, None)
        src_map[ha_src] = float(rssi) if prev is None else round(0.35 * float(rssi) + 0.65 * prev, 2)
