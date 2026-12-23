from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('._coord_provisioning', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _CoordinatorProvisioningSelfHealMixinSplitMixin1:
    __slots__ = ()

    async def async_remove_device_identifiers(self, identifiers: set[str]) -> None:
        """Remove Mesh (`did`) or MiBeacon (`ble_<mac>`) devices from runtime, Store, and ConfigEntry."""
        mesh_dids = {ident for ident in identifiers if ident and not ident.startswith("ble_")}
        mibeacon_ids = {ident.lower() for ident in identifiers if ident.startswith("ble_")}
        candidate_macs: set[str] = set()

        for did in mesh_dids:
            dev_obj = self.mesh.devices_by_did.get(did)
            dev_mac = dev_obj.mac if dev_obj is not None else ""
            if dev_mac:
                candidate_macs.add(dev_mac)
            self._cancel_device_verifies(did)
            self.self_healer.forget_device(did=did, mac=dev_mac)
            self._unreachable_dids.discard(did)
            self.mesh.remove_device(did)
            self.suppressed_dids.add(did)
            self._entry_pri_map.pop(did, None)
            self._last_tx_meta.pop(did, None)
            lk = self._write_locks.get(did)
            if lk is not None and not lk.locked():
                self._write_locks.pop(did, None)
            self._did_listeners.pop(did, None)

        removed_macs = [
            mac
            for mac in list(self._mibeacon_keys.keys())
            if f"ble_{mac.replace(':', '').lower()}" in mibeacon_ids
        ]
        for ident_low in mibeacon_ids:
            hex12 = ident_low.removeprefix("ble_")
            if len(hex12) == 12:
                norm_ident = normalize_mac(hex12)
                if norm_ident:
                    candidate_macs.add(norm_ident)
                    self.suppressed_mibeacon_macs.add(norm_ident)
                    self._auto_mibeacon_macs.discard(norm_ident)
            self._last_tx_meta.pop(ident_low, None)
        for mac in removed_macs:
            candidate_macs.add(mac)
            self.suppressed_mibeacon_macs.add(mac)
            self._auto_mibeacon_macs.discard(mac)
            self._mibeacon_keys.pop(mac, None)
            self._mibeacon_key_bytes.pop(mac, None)
            self._mibeacon_placeholder_macs.discard(mac)
            self._mibeacon_counters.discard(mac)
            self.mibeacon_states.pop(mac, None)
            self.mibeacon_seen_keys.pop(mac, None)
            self._mibeacon_last_cnt.pop(mac, None)
            self._mac_listeners.pop(mac, None)
            self._mibeacon_action_listeners.pop(mac, None)

        for mac in candidate_macs:
            if mac not in self._mibeacon_keys and mac not in self.mesh.devices_by_mac:
                unsub = self._adv_mac_unsubs.pop(mac, None)
                if unsub is not None:
                    with contextlib.suppress(Exception):
                        unsub()
                self._last_watched_info.pop(mac, None)

        self._sync_rust_runtime()

        new_data = strip_device_identifiers_from_config(dict(self.entry.data), mesh_dids, mibeacon_ids)
        new_options = strip_device_identifiers_from_config(dict(self.entry.options), mesh_dids, mibeacon_ids)

        self._suppress_reload = True
        try:
            update_config_entry_data(self.hass, self.entry, new_data, new_options)
        finally:
            self._suppress_reload = False

        if mibeacon_ids:
            self._runtime_dirty = True
        if self.mesh.keys_ready or removed_macs or mibeacon_ids:
            await self.async_save_runtime_state()
        self._notify_listeners()
    async def async_update_mesh_device(self, did: str, updates: Mapping[str, Any]) -> bool:
        """Update an existing Mesh device's metadata/address in runtime state and ConfigEntry."""
        dev = self.mesh.devices_by_did.get(did)
        if dev is None or not isinstance(updates, Mapping):
            return False

        valid_cats = VALID_CATEGORIES
        valid_protos = {"auto", "sig", "miot"}

        new_name = str(updates.get("name", dev.name)).strip() or dev.name
        new_cat = str(updates.get("category", dev.category)).strip().lower()
        if "category" in updates and new_cat not in valid_cats:
            return False
        new_proto = str(updates.get("proto", dev.proto)).strip().lower()
        if "proto" in updates and new_proto not in valid_protos:
            return False

        new_pri = dev.pri_address
        if "pri_address" in updates:
            raw_pri = updates["pri_address"]
            if raw_pri in ("", None, 0):
                new_pri = 0
            else:
                parsed_pri = parse_mesh_address(raw_pri, allow_group=True)
                if parsed_pri == 0:
                    return False
                new_pri = parsed_pri

        raw_ele = updates.get("ele_num", updates.get("channels", dev.ele_num))
        try:
            new_ele = max(1, min(16, int(raw_ele)))
        except (TypeError, ValueError):
            return False
        if is_group_address(new_pri):
            new_ele = 1

        new_mac = dev.mac
        if "mac" in updates:
            raw_mac = str(updates["mac"] or "").strip()
            if raw_mac:
                norm = normalize_mac(raw_mac)
                if not norm:
                    return False
                new_mac = norm
            else:
                new_mac = ""

        if new_pri == 0 and not new_mac:
            return False

        if new_pri != 0 and not is_group_address(new_pri):
            if (
                validate_device_unicast_span(
                    new_pri,
                    new_ele,
                    controller_addr=self.mesh.unicast_address,
                )
                is not None
            ):
                return False
            for off in range(new_ele):
                addr = new_pri + off
                occ = self.mesh.addr_to_dev.get(addr)
                if occ is not None and occ[0].did != dev.did:
                    return False

        new_model = str(updates.get("model", dev.model)).strip()[:64]
        new_urn = str(updates.get("urn", dev.urn)).strip()[:128]
        new_room = str(updates.get("room", dev.room) or "").strip()[:64]
        model_changed = new_model != dev.model or new_urn != dev.urn

        dev.name = new_name[:64]
        dev.category = new_cat if new_cat in valid_cats else dev.category
        dev.proto = new_proto if new_proto in valid_protos else dev.proto
        dev.pri_address = new_pri
        dev.ele_num = new_ele
        dev.mac = new_mac
        dev.model = new_model
        dev.urn = new_urn
        dev.room = new_room
        dev.saved = True
        self.suppressed_dids.discard(did)
        self.mesh.register_device(dev)
        self._sync_rust_runtime()
        if model_changed:
            dev.spec = None
            self._attach_cached_spec(dev)
        if dev.mac:
            self._watch_raw_adv_mac(dev.mac)

        if "split_names" in updates:
            s_names = _norm_split_names(updates.get("split_names"))
            if s_names:
                self._device_split_names[did] = s_names
            else:
                self._device_split_names.pop(did, None)

        new_data = dict(self.entry.data)
        new_options = dict(self.entry.options)
        target_cfg = new_options if isinstance(new_options.get(CONF_DEVICES), list) else new_data
        existing_list = [dict(d) for d in (target_cfg.get(CONF_DEVICES) or []) if isinstance(d, dict)]
        updated_item = {
            "did": dev.did,
            "name": dev.name,
            "mac": dev.mac,
            "pdid": dev.pdid,
            "model": dev.model,
            "urn": dev.urn,
            "pri_address": dev.pri_address,
            "category": dev.category,
            "ele_num": dev.ele_num,
            "mesh_type": dev.mesh_type,
            "proto": dev.proto,
            "dev_key": dev.dev_key,
            "room": dev.room,
        }
        if did in self._device_split_names:
            updated_item["split_names"] = dict(self._device_split_names[did])
        replaced = False
        for idx, item in enumerate(existing_list):
            if str(item.get("did") or "") == did:
                existing_list[idx] = {**item, **updated_item}
                replaced = True
                break
        if not replaced:
            existing_list.append(updated_item)
        if target_cfg is new_data and not isinstance(new_data.get(CONF_DEVICES), list):
            new_options[CONF_DEVICES] = existing_list
        else:
            target_cfg[CONF_DEVICES] = existing_list

        self._suppress_reload = True
        try:
            update_config_entry_data(self.hass, self.entry, new_data, new_options)
        finally:
            self._suppress_reload = False

        if self.mesh.keys_ready:
            await self.async_save_runtime_state()
        self._schedule_room_assignment(delay_s=0.5)
        self._notify_listeners(did=did)
        return True
    async def async_learn_mesh_switch(self, *, window_s: float = 45.0) -> list[dict[str, Any]]:
        """Refresh HA Bluetooth cache and return recent press-detected Mesh switch candidates."""
        self._refresh_bt_discovered(include_raw=True)
        now = time.monotonic()
        cands = self.mesh.recent_onboarding_candidates(now, window_s=window_s)
        if cands:
            return cands
        # Fall back to unsaved auto-discovered devices seen inside the window
        fallback: list[dict[str, Any]] = []
        win = max(1.0, float(window_s))
        for dev in self.discovered_unsaved_devices:
            if dev.pri_address <= 0 or dev.is_group:
                continue
            if dev.last_seen > 0.0 and (now - dev.last_seen) > win:
                continue
            fallback.append(
                {
                    "did": dev.did,
                    "pri_address": dev.pri_address,
                    "pri_address_hex": f"0x{dev.pri_address:04X}",
                    "ele_num": max(1, dev.ele_num),
                    "mac": dev.mac,
                    "category": dev.category,
                    "proto": dev.learned_proto or dev.proto or "auto",
                    "channels_seen": [f"0x{dev.pri_address:04X}"],
                    "last_seen": dev.last_seen,
                    "age_s": round(max(0.0, now - dev.last_seen), 1) if dev.last_seen > 0 else 0.0,
                    "rssi": dev.last_rssi,
                    "bearer": dev.last_bearer,
                    "proxy": dev.last_proxy,
                    "summary": dev.last_event or "",
                }
            )
        return fallback
    async def async_batch_add_mibeacon(
        self,
        entries: Sequence[Mapping[str, Any]],
        *,
        update_entry: bool = True,
    ) -> list[dict[str, Any]]:
        """Validate and add or update multiple passive BLE / MiBeacon sensors at once."""
        cur = self._merged_entry_config()
        existing_list = [dict(d) for d in cur.get(CONF_MIBEACON_DEVICES, []) if isinstance(d, dict) and d.get("mac")]
        by_mac: dict[str, dict[str, Any]] = {str(d["mac"]).strip().upper(): d for d in existing_list}

        for raw in entries:
            if not isinstance(raw, Mapping):
                continue
            mac = normalize_mac(str(raw.get("mac") or ""))
            if not mac:
                raise ValueError("invalid mac")
            prev = by_mac.get(mac)
            raw_bkey = str(raw.get("beaconkey") or "").strip().lower()
            if raw_bkey and not HEX24_OR_32_RE.fullmatch(raw_bkey):
                raise ValueError("invalid beaconkey")
            if is_placeholder_beaconkey(raw_bkey):
                raise ValueError("placeholder beaconkey")
            bkey = raw_bkey
            if not bkey and prev is not None:
                prev_bk = str(prev.get("beaconkey") or "").strip().lower()
                if prev_bk and not is_placeholder_beaconkey(prev_bk):
                    bkey = prev_bk

            nearby_meta = self.all_nearby_mibeacon.get(mac, {})
            name = (
                str(raw.get("device_name") or raw.get("name") or "").strip()
                or (str(prev.get("name") or "") if prev else "")
                or str(nearby_meta.get("local_name") or "").strip()
                or f"MiBeacon {mac[-5:]}"
            )[:64]
            model = (
                str(raw.get("model") or "").strip()
                or (str(prev.get("model") or "") if prev else "")
                or str(nearby_meta.get("brand") or "").strip()
            )[:64]
            room = (
                str(raw.get("room") or "").strip()
                or (str(prev.get("room") or "").strip() if prev else "")
            )[:64]
            if not room and self.auto_assign_room:
                pred_mb = self.predict_nearest_room(did=f"ble_{mac.replace(':', '').lower()}", mac=mac)
                if pred_mb is not None:
                    room = pred_mb[0][:64]

            item: dict[str, Any] = {
                "mac": mac,
                "did": f"ble_{mac.replace(':', '').lower()}",
                "name": name,
                "beaconkey": bkey,
            }
            if model:
                item["model"] = model
            if room:
                item["room"] = room
            by_mac[mac] = item

            self.suppressed_mibeacon_macs.discard(mac)
            self._auto_mibeacon_macs.discard(mac)
            self._mibeacon_keys[mac] = item
            if bkey:
                with contextlib.suppress(ValueError):
                    self._mibeacon_key_bytes[mac] = bytes.fromhex(bkey)
                self._mibeacon_placeholder_macs.discard(mac)
            else:
                self._mibeacon_key_bytes.pop(mac, None)
            self._watch_raw_adv_mac(mac)

        result = list(by_mac.values())
        self._sync_rust_runtime()
        if update_entry:
            new_data = dict(self.entry.data)
            new_options = dict(self.entry.options)
            target_cfg = new_options if isinstance(new_options.get(CONF_MIBEACON_DEVICES), list) else new_data
            if target_cfg is new_data and not isinstance(new_data.get(CONF_MIBEACON_DEVICES), list):
                new_options[CONF_MIBEACON_DEVICES] = result
            else:
                target_cfg[CONF_MIBEACON_DEVICES] = result
            self._suppress_reload = True
            try:
                update_config_entry_data(self.hass, self.entry, new_data, new_options)
            finally:
                self._suppress_reload = False
            self._runtime_dirty = True
            await self.async_save_runtime_state()
            self._schedule_room_assignment(delay_s=0.5)
            self._notify_listeners()
        return result
    @callback
    def _persist_provisioned_device_to_entry(
        self,
        dev: MeshDevice,
        *,
        dev_key_hex: str,
        provisioning_pending: bool,
    ) -> None:
        """Atomically persist (create or update) a provisioned Mesh device and DeviceKey onto `ConfigEntry`."""
        self._entry_pri_map[dev.did] = dev.pri_address
        new_data = dict(self.entry.data)
        new_options = dict(self.entry.options)
        target = new_options if isinstance(new_options.get(CONF_DEVICES), list) else new_data
        raw_devs = target.get(CONF_DEVICES)
        updated_devs: list[Any] = list(raw_devs) if isinstance(raw_devs, list) else []
        matched = False
        for idx, item in enumerate(updated_devs):
            if not isinstance(item, dict):
                continue
            item_did = str(item.get("did") or "")
            item_mac = normalize_mac(str(item.get("mac") or ""))
            if item_did == dev.did or (dev.mac and item_mac == dev.mac):
                copy_d = dict(item)
                copy_d["did"] = dev.did
                if dev.name:
                    copy_d["name"] = dev.name
                if dev.mac:
                    copy_d["mac"] = dev.mac
                copy_d["pri_address"] = dev.pri_address
                copy_d["ele_num"] = dev.ele_num
                copy_d["category"] = dev.category
                copy_d["dev_key"] = dev_key_hex
                if provisioning_pending:
                    copy_d["provisioning_pending"] = True
                else:
                    copy_d.pop("provisioning_pending", None)
                updated_devs[idx] = copy_d
                matched = True
                break
        if not matched:
            rec: dict[str, Any] = {
                "did": dev.did,
                "name": dev.name or f"SIG Mesh 0x{dev.pri_address:04X}",
                "mac": dev.mac,
                "pri_address": dev.pri_address,
                "ele_num": dev.ele_num,
                "category": dev.category,
                "proto": dev.proto or "auto",
                "dev_key": dev_key_hex,
            }
            if provisioning_pending:
                rec["provisioning_pending"] = True
            updated_devs.append(rec)
        target[CONF_DEVICES] = updated_devs
        self._suppress_reload = True
        try:
            update_config_entry_data(self.hass, self.entry, new_data, new_options)
        finally:
            self._suppress_reload = False
    def _persist_rebound_device_to_entry(self, dev: MeshDevice, *, dev_key_hex: str = "") -> None:
        """Persist updated `pri_address` / `restore_prefs` onto matching `ConfigEntry` device without changing `did`."""
        self._entry_pri_map[dev.did] = dev.pri_address
        new_data = dict(self.entry.data)
        new_options = dict(self.entry.options)
        target = new_options if isinstance(new_options.get(CONF_DEVICES), list) else new_data
        raw_devs = target.get(CONF_DEVICES)
        if not isinstance(raw_devs, list):
            return
        changed = False
        updated_devs: list[Any] = []
        for item in raw_devs:
            if not isinstance(item, dict):
                updated_devs.append(item)
                continue
            item_did = str(item.get("did") or "")
            item_mac = normalize_mac(str(item.get("mac") or ""))
            if item_did == dev.did or (dev.mac and item_mac == dev.mac):
                copy_d = dict(item)
                if dev.pri_address > 0 and int(copy_d.get("pri_address") or 0) != dev.pri_address:
                    copy_d["pri_address"] = dev.pri_address
                    changed = True
                if dev_key_hex and copy_d.get("dev_key") != dev_key_hex:
                    copy_d["dev_key"] = dev_key_hex
                    changed = True
                if dev.restore_prefs and copy_d.get("restore_prefs") != dev.restore_prefs:
                    copy_d["restore_prefs"] = dict(dev.restore_prefs)
                    changed = True
                updated_devs.append(copy_d)
            else:
                updated_devs.append(item)
        if not changed:
            return
        target[CONF_DEVICES] = updated_devs
        self._suppress_reload = True
        try:
            update_config_entry_data(self.hass, self.entry, new_data, new_options)
        finally:
            self._suppress_reload = False
    @callback
    def _finalize_healed_device(
        self,
        dev: MeshDevice,
        *,
        old_pri: int = 0,
        path: str = "mesh_rebind",
        gateway: str = "",
        removed_orphans: Sequence[str] = (),
    ) -> None:
        if removed_orphans:
            self._cleanup_stale_device_registry(tuple(removed_orphans))
        self._persist_rebound_device_to_entry(dev)
        self._sync_rust_runtime()
        self._runtime_dirty = True
        self._schedule_runtime_save()
        self._recheck_node_identity_matches()
        self.self_healer.reset_mac_backoff(dev.mac)
        if self.auto_assign_room and not dev.room and not dev.is_group:
            self._schedule_room_assignment()
        self.self_healer.record_recovery(
            did=dev.did,
            mac=dev.mac,
            name=dev.name,
            path=path,
            gateway=gateway,
            old_pri=old_pri,
            new_pri=dev.pri_address,
        )
        _LOGGER.info(
            "BLE Mesh switch %s (%s) recovered after factory reset (0x%04X -> 0x%04X, path=%s)",
            dev.name or dev.did,
            dev.mac or dev.did,
            old_pri,
            dev.pri_address,
            path,
        )
        self._notify_listeners(did=dev.did, discover=True)
        self._schedule_restore_switch_settings(dev.did, delay_s=0.8)
    @callback
    def _observe_known_device_reset(
        self,
        mac: str,
        *,
        kind: str,
        pb_gatt: bool,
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
            _LOGGER.warning(
                "Detected factory-reset beacon from saved Mesh device %s (%s, kind=%s)",
                dev.name or dev.did,
                dev.mac,
                kind,
            )
            self._runtime_dirty = True
            self._schedule_runtime_save()
            self._notify_listeners(did=dev.did, discover=True)
            self._notify_hub_listeners()
        self._ensure_self_heal_watchdog()
        if self.auto_self_heal and self._running:
            self._schedule_self_heal(target_mac=dev.mac, pb_gatt=pb_gatt, delay_s=1.5)
    @callback
    def _schedule_self_heal(self, *, target_mac: str = "", pb_gatt: bool = False, delay_s: float = 1.5) -> None:
        if not self._running:
            return
        if self._self_heal_task is not None and not self._self_heal_task.done():
            return

        async def _debounced() -> None:
            try:
                await asyncio.sleep(max(0.05, float(delay_s)))
                if self._running:
                    await self.async_run_self_heal(target_mac=target_mac, pb_gatt=pb_gatt, force=False)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOGGER.debug("HA self-heal failed: %s", exc)
            finally:
                self._self_heal_task = None

        self._self_heal_task = self.hass.async_create_background_task(
            _debounced(),
            name=f"esphome_xiaomi_mesh_self_heal_{self.entry.entry_id}",
        )
    @callback
    def _schedule_restore_switch_settings(self, did: str, *, delay_s: float = 0.8) -> None:
        if not self._running or not did:
            return

        async def _runner() -> None:
            try:
                if delay_s > 0:
                    await asyncio.sleep(float(delay_s))
                if self._running:
                    await self._async_restore_healed_switch(did)
            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOGGER.debug("HA restore healed switch failed for %s: %s", did, exc)

        def _reap_restore_task(t: asyncio.Task[Any]) -> None:
            self._restore_tasks.discard(t)
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    _ = t.exception()

        task = self.hass.async_create_background_task(
            _runner(),
            name=f"esphome_xiaomi_mesh_restore_{did}",
        )
        self._restore_tasks.add(task)
        task.add_done_callback(_reap_restore_task)
