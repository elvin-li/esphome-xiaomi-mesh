from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('..config_flow', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeXiaomiMeshOptionsFlowSplitMixin1:
    __slots__ = ()

    def _coordinator(self) -> XiaomiMeshCoordinator | None:
        return getattr(self.config_entry, "runtime_data", None)
    def _current(self) -> dict[str, Any]:
        entry = self.config_entry
        merged = {**entry.data, **entry.options}
        merged.pop(CONF_SEQ, None)
        return merged
    def _remove_device_registry_entry(self, ident: str) -> None:
        dev_reg = dr.async_get(self.hass)
        dev_entry = dev_reg.async_get_device(identifiers={(DOMAIN, ident)})
        if dev_entry is not None:
            dev_reg.async_remove_device(dev_entry.id)
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "cloud_qr_sync",
                "learn_mesh_switch",
                "add_mesh_device",
                "edit_mesh_device",
                "provision_sig_device",
                "remove_mesh_device",
                "manage_proxies",
                "generate_esphome_yaml",
                "add_mibeacon",
                "remove_mibeacon",
                "rotate_controller_address",
                "update_keys",
            ],
        )
    async def async_step_cloud_qr_sync(self, user_input: dict[str, Any] | None = None):
        cur = self._current()
        coord = self._coordinator()
        known_bindkeys = {
            k: bk
            for d in cur.get(CONF_MIBEACON_DEVICES, [])
            if isinstance(d, dict) and (bk := str(d.get("beaconkey") or d.get("bindkey") or ""))
            for k in (str(d.get("mac") or ""), str(d.get("did") or ""))
            if k
        }
        parsed, self._qr_flow_id, self._qr_region, sess, errors, detail, qr_summary = await _handle_qr_step(
            self.hass,
            flow_id=self._qr_flow_id,
            region=self._qr_region,
            user_input=user_input,
            allow_region_switch=True,
            log_prefix="Mi Cloud QR options sync",
            known_bindkeys=known_bindkeys,
        )
        if parsed is not None:
            updated = _merge_parsed_bundle(cur, parsed)
            if coord is not None:
                for d in updated.get(CONF_DEVICES, []):
                    if isinstance(d, dict) and d.get("did"):
                        coord.suppressed_dids.discard(str(d["did"]))
            return self.async_create_entry(
                title="",
                data=updated,
                description="cloud_qr_summary",
                description_placeholders=qr_summary,
            )

        placeholders = _qr_description_placeholders(sess, region=self._qr_region, detail=detail)
        schema = vol.Schema(
            {
                vol.Optional("cloud_region", default=self._qr_region): _select_field(
                    CLOUD_REGIONS, translation_key="cloud_region"
                ),
                vol.Optional("rescan", default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="cloud_qr_sync",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )
    async def async_step_learn_mesh_switch(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Auto-detect recent physical switch presses and pre-fill Mesh onboarding."""
        errors: dict[str, str] = {}
        cur = self._current()
        coord = self._coordinator()

        if user_input is None or bool(user_input.get("refresh")):
            self._learn_candidates = (
                await coord.async_learn_mesh_switch(window_s=45.0)
                if coord is not None
                else []
            )
            if user_input is not None and bool(user_input.get("refresh")) and not self._learn_candidates:
                errors["base"] = "no_switch_press_detected"
        elif user_input is not None:
            try:
                picked_key = str(user_input.get("pick_candidate") or "").strip()
                picked = next(
                    (c for c in self._learn_candidates if str(c.get("pri_address")) == picked_key),
                    self._learn_candidates[0] if self._learn_candidates else None,
                )
                name = str(user_input.get("device_name") or "").strip()
                mac_raw = str(user_input.get("mac") or (picked.get("mac") if picked else "") or "").strip()
                model_raw = str(user_input.get("model") or "").strip()[:64]
                addr_raw = str(
                    user_input.get("pri_address")
                    or (picked.get("pri_address_hex") if picked else "")
                    or ""
                ).strip()
                cat = str(
                    user_input.get("category")
                    or (picked.get("category") if picked else "switch")
                    or "switch"
                ).strip().lower()
                proto = str(
                    user_input.get("proto")
                    or (picked.get("proto") if picked else "auto")
                    or "auto"
                ).strip().lower()
                ele_num = max(
                    1,
                    min(
                        16,
                        int(user_input.get("ele_num") or (picked.get("ele_num") if picked else 1) or 1),
                    ),
                )
                if not name:
                    if mac_raw:
                        name = f"Mesh {mac_raw[-5:]}"
                    elif addr_raw:
                        name = f"Mesh {addr_raw}"
                    else:
                        raise ValueError("missing name")
                mac = _normalize_mac(mac_raw) if mac_raw else ""
                pri = _parse_unicast(addr_raw, allow_group=True) if addr_raw else 0
                if pri == 0 and not mac:
                    raise ValueError("need mac or pri_address")
                if _is_group_address(pri):
                    ele_num = 1

                existing_list = [d for d in cur.get(CONF_DEVICES, []) if isinstance(d, dict)]
                existing = None
                if picked is not None and picked.get("did"):
                    existing = next(
                        (d for d in existing_list if str(d.get("did") or "") == str(picked["did"])),
                        None,
                    )
                if existing is None and mac:
                    existing = next(
                        (d for d in existing_list if str(d.get("mac") or "").upper() == mac),
                        None,
                    )
                if existing is None and pri > 0:
                    existing = next(
                        (d for d in existing_list if int(d.get("pri_address") or 0) == pri),
                        None,
                    )

                did = (
                    str(picked["did"])
                    if (picked is not None and picked.get("did"))
                    else (
                        str(existing["did"])
                        if (existing is not None and existing.get("did"))
                        else (f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac.replace(':', '').lower()}")
                    )
                )
                if coord is not None:
                    coord.suppressed_dids.discard(did)

                exclude_dids = {did}
                if existing is not None and existing.get("did"):
                    exclude_dids.add(str(existing["did"]))

                if pri > 0 and not _is_group_address(pri) and _has_addr_conflict(
                    cur, pri, ele_num, exclude_dids=exclude_dids
                ):
                    errors["base"] = "address_conflict"
                else:
                    devices = [
                        d
                        for d in existing_list
                        if d.get("did") not in exclude_dids
                        and (not mac or str(d.get("mac") or "").upper() != mac)
                    ]
                    item_learn: dict[str, Any] = {
                        "did": did,
                        "name": name[:64],
                        "mac": mac or (str(existing.get("mac") or "").upper() if existing else ""),
                        "model": model_raw or (str(existing.get("model") or "").strip()[:64] if existing else ""),
                        "urn": str(existing.get("urn") or "").strip()[:128] if existing else "",
                        "pri_address": pri,
                        "category": cat if cat in _VALID_CATEGORIES else "switch",
                        "ele_num": ele_num,
                        "proto": proto if proto in _VALID_PROTOS else "auto",
                        "dev_key": str(existing.get("dev_key") or "").strip().lower() if existing else "",
                    }
                    learn_room = str(existing.get("room") or "").strip()[:64] if existing else ""
                    if not learn_room and coord is not None and picked is not None:
                        pred_l = coord.predict_nearest_room(
                            did=did,
                            mac=mac,
                            fallback_proxy=str(picked.get("proxy") or ""),
                            fallback_rssi=picked.get("rssi"),
                        )
                        if pred_l is not None:
                            learn_room = pred_l[0][:64]
                    if learn_room:
                        item_learn["room"] = learn_room
                    devices.append(item_learn)
                    return self.async_create_entry(title="", data={**cur, CONF_DEVICES: devices})
            except Exception:
                errors["base"] = "invalid_device"

        cands = self._learn_candidates
        if not cands:
            schema = vol.Schema({vol.Optional("refresh", default=True): bool})
            return self.async_show_form(
                step_id="learn_mesh_switch",
                data_schema=schema,
                errors=errors,
                description_placeholders={"candidates": _NONE_DISPLAY, "count": "0"},
            )

        top = cands[0]
        cand_choices: dict[str, str] = {}
        for c in cands[:12]:
            c_addr = str(c.get("pri_address_hex") or f"0x{int(c.get('pri_address') or 0):04X}")
            c_mac = f" · {c['mac']}" if c.get("mac") else ""
            c_age = f"{c.get('age_s', 0)}s"
            pred_tag = ""
            if coord is not None:
                pred_c = coord.predict_nearest_room(
                    did=str(c.get("did") or ""),
                    mac=str(c.get("mac") or ""),
                    fallback_proxy=str(c.get("proxy") or ""),
                    fallback_rssi=c.get("rssi"),
                )
                if pred_c is not None:
                    pred_tag = f" · [{pred_c[0]}]"
            cand_choices[str(c["pri_address"])] = (
                f"{c_addr}{c_mac} · {c.get('category', 'switch')} · {c.get('ele_num', 1)}ch ({c.get('proto', 'auto')}, {c_age}){pred_tag}"
            )
        top_cat = str(top.get("category") or "switch").lower()
        if top_cat not in _VALID_CATEGORIES:
            top_cat = "switch"
        top_proto = str(top.get("proto") or "auto").lower()
        if top_proto not in _VALID_PROTOS:
            top_proto = "auto"
        top_mac = str(top.get("mac") or "")
        top_addr = str(top.get("pri_address_hex") or f"0x{int(top.get('pri_address') or 0):04X}")
        default_name = f"Mesh {top_mac[-5:]}" if top_mac else f"Mesh {top_addr}"

        schema = vol.Schema(
            {
                vol.Required("pick_candidate", default=str(top["pri_address"])): _select_field(cand_choices),
                vol.Required("device_name", default=default_name): str,
                vol.Optional("mac", default=top_mac): str,
                vol.Optional("model", default=""): str,
                vol.Optional("category", default=top_cat): _select_field(
                    _VALID_CATEGORIES, translation_key="category"
                ),
                vol.Optional("ele_num", default=max(1, min(16, int(top.get("ele_num") or 1)))): int,
                vol.Optional("pri_address", default=top_addr): str,
                vol.Optional("proto", default=top_proto): _select_field(
                    _VALID_PROTOS, translation_key="proto"
                ),
                vol.Optional("refresh", default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="learn_mesh_switch",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "candidates": ", ".join(cand_choices.values()),
                "count": str(len(cands)),
            },
        )
    async def async_step_add_mesh_device(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        coord = self._coordinator()
        discovered = coord.discovered_unsaved_devices if coord is not None else []
        disc_text = (
            ", ".join(
                f"{d.mac + ' / ' if d.mac else ''}0x{d.pri_address:04X} ({d.category})"
                for d in discovered[:8]
            )
            if discovered
            else _NONE_DISPLAY
        )
        suggested_mac = discovered[0].mac if (discovered and discovered[0].mac) else ""
        suggested_addr = f"0x{discovered[0].pri_address:04X}" if discovered else ""
        disc_by_did = {d.did: d for d in discovered}
        disc_choices: dict[str, str] = {"": _NONE_DISPLAY}
        room_ctx = coord._collect_room_context() if coord is not None else None
        for d in discovered[:12]:
            pred_d = (
                coord._predict_with_ctx(
                    room_ctx,
                    did=d.did,
                    mac=d.mac,
                    fallback_proxy=d.last_proxy,
                    fallback_rssi=d.last_rssi,
                )
                if (coord is not None and room_ctx is not None and not d.room and not d.is_group)
                else None
            )
            room_label = d.room or (pred_d[0] if pred_d else "")
            room_suffix = f" · [{room_label}]" if room_label else ""
            disc_choices[d.did] = (
                f"{d.name} ({d.mac + ' / ' if d.mac else ''}0x{d.pri_address:04X} · {d.category}){room_suffix}"
            )

        if user_input is not None:
            try:
                picked_did = str(user_input.get("pick_discovered") or "").strip()
                picked = disc_by_did.get(picked_did)
                name = str(user_input.get("device_name") or "").strip()
                mac_raw = str(user_input.get("mac") or "").strip()
                model_raw = str(user_input.get("model") or "").strip()[:64]
                addr_str = str(user_input.get("pri_address") or "").strip()
                cat = str(user_input.get("category") or "switch").strip().lower()
                proto = str(user_input.get("proto") or "auto").strip().lower()
                ele_num = max(1, min(16, int(user_input.get("ele_num") or 1)))
                if picked is not None:
                    if not name:
                        name = picked.name or picked.did
                    if (not mac_raw or mac_raw == suggested_mac) and picked.mac:
                        mac_raw = picked.mac
                    if (not addr_str or addr_str == suggested_addr) and picked.pri_address > 0:
                        addr_str = f"0x{picked.pri_address:04X}"
                    if cat == "switch" and picked.category != "switch":
                        cat = picked.category
                    if ele_num == 1 and picked.ele_num > 1:
                        ele_num = picked.ele_num
                if not name:
                    raise ValueError("missing name")
                mac = _normalize_mac(mac_raw) if mac_raw else ""
                pri = _parse_unicast(addr_str, allow_group=True) if addr_str else 0
                if pri == 0 and not mac:
                    raise ValueError("need mac or pri_address")
                if _is_group_address(pri):
                    ele_num = 1

                existing_list = [d for d in cur.get(CONF_DEVICES, []) if isinstance(d, dict)]
                existing = None
                if picked is not None:
                    existing = next((d for d in existing_list if str(d.get("did") or "") == picked.did), None)
                if existing is None and mac:
                    existing = next((d for d in existing_list if str(d.get("mac") or "").upper() == mac), None)
                if existing is None and pri > 0:
                    existing = next((d for d in existing_list if int(d.get("pri_address") or 0) == pri), None)

                did = (
                    picked.did
                    if picked is not None
                    else (
                        str(existing["did"])
                        if (existing is not None and existing.get("did"))
                        else (f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac.replace(':', '').lower()}")
                    )
                )
                if pri == 0 and existing is not None and int(existing.get("pri_address") or 0) > 0:
                    pri = int(existing["pri_address"])
                if coord is not None:
                    coord.suppressed_dids.discard(did)

                exclude_dids = {did}
                if existing is not None and existing.get("did"):
                    exclude_dids.add(str(existing["did"]))

                if pri > 0 and not _is_group_address(pri) and _has_addr_conflict(cur, pri, ele_num, exclude_dids=exclude_dids):
                    errors["base"] = "address_conflict"
                else:
                    devices = [
                        d
                        for d in existing_list
                        if d.get("did") not in exclude_dids
                        and (not mac or str(d.get("mac") or "").upper() != mac)
                    ]
                    item_add: dict[str, Any] = {
                        "did": did,
                        "name": name,
                        "mac": mac or (str(existing.get("mac") or "").upper() if existing else ""),
                        "model": model_raw or (str(existing.get("model") or "").strip()[:64] if existing else ""),
                        "urn": str(existing.get("urn") or "").strip()[:128] if existing else "",
                        "pri_address": pri,
                        "category": cat if cat in _VALID_CATEGORIES else "switch",
                        "ele_num": ele_num,
                        "proto": proto if proto in _VALID_PROTOS else "auto",
                        "dev_key": str(existing.get("dev_key") or "").strip().lower() if existing else "",
                    }
                    add_room = str(existing.get("room") or "").strip()[:64] if existing else ""
                    if not add_room and picked is not None:
                        add_room = str(picked.room or "").strip()[:64]
                    if not add_room and coord is not None and not _is_group_address(pri):
                        pred_a = coord.predict_nearest_room(did=did, mac=mac)
                        if pred_a is not None:
                            add_room = pred_a[0][:64]
                    if add_room:
                        item_add["room"] = add_room
                    devices.append(item_add)
                    return self.async_create_entry(title="", data={**cur, CONF_DEVICES: devices})
            except Exception:
                errors["base"] = "invalid_device"

        fields: dict[Any, Any] = {}
        if len(disc_choices) > 1:
            fields[vol.Optional("pick_discovered", default="")] = _select_field(disc_choices)
        fields.update(
            {
                vol.Required("device_name", default=""): str,
                vol.Optional("mac", default=suggested_mac): str,
                vol.Optional("model", default=""): str,
                vol.Optional("category", default="switch"): _select_field(
                    _VALID_CATEGORIES, translation_key="category"
                ),
                vol.Optional("ele_num", default=1): int,
                vol.Optional("pri_address", default=suggested_addr): str,
                vol.Optional("proto", default="auto"): _select_field(_VALID_PROTOS, translation_key="proto"),
            }
        )
        return self.async_show_form(
            step_id="add_mesh_device",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={
                "suggested_addr": suggested_addr or f"0x{_next_free_addr(cur):04X}",
                "discovered": disc_text,
            },
        )
    def _editable_device_records(self) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        cur = self._current()
        coord = self._coordinator()
        records: dict[str, dict[str, Any]] = {}
        choices: dict[str, str] = {}
        for d in cur.get(CONF_DEVICES, []):
            if not isinstance(d, dict) or not d.get("did"):
                continue
            did_s = str(d["did"])
            records[did_s] = dict(d)
            label_id = d.get("mac") or f"0x{int(d.get('pri_address') or 0):04X}"
            choices[did_s] = f"{d.get('name') or did_s} ({label_id})"
        if coord is not None:
            for dev in coord.mesh.devices_by_did.values():
                if dev.did not in records and coord.is_device_exposed(dev):
                    records[dev.did] = {
                        "did": dev.did,
                        "name": dev.name or dev.did,
                        "mac": dev.mac,
                        "model": dev.model,
                        "urn": dev.urn,
                        "pri_address": dev.pri_address,
                        "category": dev.category,
                        "ele_num": dev.ele_num,
                        "proto": dev.proto,
                        "dev_key": dev.dev_key,
                    }
                    label_id = dev.mac or f"0x{dev.pri_address:04X}"
                    choices[dev.did] = f"{dev.name or dev.did} ({label_id})"
        return records, choices
    async def async_step_edit_mesh_device(self, user_input: dict[str, Any] | None = None):
        """Select an existing Mesh device to edit."""
        records, choices = self._editable_device_records()
        if not choices:
            return self.async_abort(reason="no_devices")
        if user_input is not None:
            did = str(user_input.get("did") or self._edit_did or "").strip()
            if did in records:
                self._edit_did = did
                if any(k in user_input for k in ("device_name", "category", "ele_num", "pri_address", "proto", "model")):
                    return await self.async_step_edit_mesh_device_detail(user_input)
                return await self.async_step_edit_mesh_device_detail()
        schema = vol.Schema({vol.Required("did"): _select_field(choices)})
        return self.async_show_form(step_id="edit_mesh_device", data_schema=schema)
    async def async_step_edit_mesh_device_detail(self, user_input: dict[str, Any] | None = None):
        """Edit name, category, channels, address, and protocol of a selected Mesh device."""
        errors: dict[str, str] = {}
        cur = self._current()
        coord = self._coordinator()
        records, _ = self._editable_device_records()
        target = records.get(self._edit_did)
        if target is None:
            return self.async_abort(reason="no_devices")

        cur_name = str(target.get("name") or self._edit_did)
        cur_cat = str(target.get("category") or "switch").strip().lower()
        if cur_cat not in _VALID_CATEGORIES:
            cur_cat = "switch"
        cur_ele = max(1, min(16, int(target.get("ele_num") or 1)))
        cur_pri = int(target.get("pri_address") or 0)
        cur_addr_str = f"0x{cur_pri:04X}" if cur_pri > 0 else ""
        cur_proto = str(target.get("proto") or "auto").strip().lower()
        if cur_proto not in _VALID_PROTOS:
            cur_proto = "auto"
        cur_model = str(target.get("model") or "").strip()[:64]

        if user_input is not None:
            try:
                name = str(user_input.get("device_name") or "").strip()
                if not name:
                    raise ValueError("missing name")
                cat = str(user_input.get("category") or cur_cat).strip().lower()
                if cat not in _VALID_CATEGORIES:
                    cat = cur_cat
                proto = str(user_input.get("proto") or cur_proto).strip().lower()
                if proto not in _VALID_PROTOS:
                    proto = cur_proto
                model_raw = (
                    str(user_input.get("model") or "").strip()[:64]
                    if "model" in user_input
                    else cur_model
                )
                addr_str = str(user_input.get("pri_address") or "").strip()
                pri = _parse_unicast(addr_str, allow_group=True) if addr_str else 0
                mac = str(target.get("mac") or "").strip().upper()
                if pri == 0 and not mac:
                    raise ValueError("need mac or pri_address")
                ele_num = 1 if _is_group_address(pri) else max(1, min(16, int(user_input.get("ele_num") or cur_ele)))

                if pri > 0 and not _is_group_address(pri) and _has_addr_conflict(cur, pri, ele_num, exclude_did=self._edit_did):
                    errors["base"] = "address_conflict"
                else:
                    updates = {
                        "name": name[:64],
                        "model": model_raw,
                        "category": cat,
                        "ele_num": ele_num,
                        "pri_address": pri,
                        "proto": proto,
                    }
                    if coord is not None and self._edit_did in coord.mesh.devices_by_did:
                        ok = await coord.async_update_mesh_device(self._edit_did, updates)
                        if not ok:
                            errors["base"] = "address_conflict"
                    if not errors:
                        existing_list = [dict(d) for d in cur.get(CONF_DEVICES, []) if isinstance(d, dict)]
                        updated_rec = {**target, **updates, "did": self._edit_did}
                        replaced = False
                        for idx, item in enumerate(existing_list):
                            if str(item.get("did") or "") == self._edit_did:
                                existing_list[idx] = {**item, **updated_rec}
                                replaced = True
                                break
                        if not replaced:
                            existing_list.append(updated_rec)
                        return self.async_create_entry(title="", data={**cur, CONF_DEVICES: existing_list})
            except Exception:
                errors["base"] = "invalid_device"

        schema = vol.Schema(
            {
                vol.Required("device_name", default=cur_name): str,
                vol.Optional("model", default=cur_model): str,
                vol.Optional("category", default=cur_cat): _select_field(
                    _VALID_CATEGORIES, translation_key="category"
                ),
                vol.Optional("ele_num", default=cur_ele): int,
                vol.Optional("pri_address", default=cur_addr_str): str,
                vol.Optional("proto", default=cur_proto): _select_field(
                    _VALID_PROTOS, translation_key="proto"
                ),
            }
        )
        return self.async_show_form(
            step_id="edit_mesh_device_detail",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "device_name": cur_name,
                "did": self._edit_did,
            },
        )
