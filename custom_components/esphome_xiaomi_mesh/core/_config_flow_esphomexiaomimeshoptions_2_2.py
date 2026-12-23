from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('..config_flow', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _EspHomeXiaomiMeshOptionsFlowSplitMixin2:
    __slots__ = ()

    async def async_step_provision_sig_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        cur = self._current()
        coord = self._coordinator()
        if coord is not None:
            coord._refresh_bt_discovered(include_raw=False)
        nearby = list(coord.all_nearby_unprov_sig.values()) if coord is not None else []
        nearby_xiaomi = list(coord.all_nearby_unprov_xiaomi.values()) if coord is not None else []
        nearby_text = (
            ", ".join(f"{u['mac']} ({u['rssi']}dBm)" for u in nearby[:6])
            if nearby
            else _NONE_DISPLAY
        )
        nearby_xiaomi_text = (
            ", ".join(
                f"{u['mac']} (PDID {u.get('pdid', 0)}, {u.get('rssi', -75)}dBm)"
                for u in nearby_xiaomi[:6]
            )
            if nearby_xiaomi
            else _NONE_DISPLAY
        )
        default_mac = nearby[0]["mac"] if nearby else ""
        default_addr = f"0x{_next_free_addr(cur):04X}"

        form_mac = str(user_input.get("mac") or "").strip() if user_input is not None else default_mac
        form_name = str(user_input.get("device_name") or "").strip() if user_input is not None else ""
        form_addr = str(user_input.get("pri_address") or default_addr).strip() if user_input is not None else default_addr
        form_cat = str(user_input.get("category") or "switch").strip() if user_input is not None else "switch"
        if form_cat not in _VALID_CATEGORIES:
            form_cat = "switch"

        if user_input is not None:
            if coord is None:
                errors["base"] = "provision_failed"
            else:
                try:
                    mac = _normalize_mac(str(user_input.get("mac") or ""))
                    name = str(user_input.get("device_name") or "").strip()
                    pri = _parse_unicast(str(user_input.get("pri_address") or default_addr))
                    cat = str(user_input.get("category") or "switch").strip()
                    existing_devs = [d for d in cur.get(CONF_DEVICES, []) if isinstance(d, dict)]
                    existing_by_mac = next(
                        (d for d in existing_devs if str(d.get("mac") or "").upper() == mac),
                        None,
                    )
                    excl_did = str(existing_by_mac["did"]) if (existing_by_mac and existing_by_mac.get("did")) else ""
                    if mac in coord.all_nearby_unprov_xiaomi and mac not in coord.all_nearby_unprov_sig:
                        errors["base"] = "xiaomi_unprov_not_sig"
                    elif _has_addr_conflict(cur, pri, 1, exclude_did=excl_did):
                        errors["base"] = "address_conflict"
                    else:
                        res = await coord.async_provision_sig_device(
                            mac,
                            pri_address=pri,
                            category=cat,
                            name=name,
                        )
                        did = str(res.get("did") or excl_did or f"mesh_{res['pri_address']:04x}")
                        devices = [
                            d
                            for d in existing_devs
                            if d.get("did") != did and str(d.get("mac") or "").upper() != mac
                        ]
                        prov_item: dict[str, Any] = {
                            "did": did,
                            "name": name or (str(existing_by_mac.get("name") or "") if existing_by_mac else "") or f"SIG Mesh 0x{res['pri_address']:04X}",
                            "mac": mac,
                            "pri_address": res["pri_address"],
                            "ele_num": res["ele_num"],
                            "category": res["category"],
                            "proto": str(existing_by_mac.get("proto") or "auto") if existing_by_mac else "auto",
                            "dev_key": res["dev_key"],
                        }
                        if not res.get("configured"):
                            prov_item["provisioning_pending"] = True
                        if existing_by_mac:
                            for keep_k in ("room", "model", "urn", "split_names", "restore_prefs"):
                                if existing_by_mac.get(keep_k):
                                    prov_item[keep_k] = existing_by_mac[keep_k]
                        devices.append(prov_item)
                        return self.async_create_entry(title="", data={**cur, CONF_DEVICES: devices})
                except Exception:
                    errors["base"] = "provision_failed"

        schema = vol.Schema(
            {
                vol.Required("mac", default=form_mac): str,
                vol.Optional("device_name", default=form_name): str,
                vol.Required("pri_address", default=form_addr): str,
                vol.Optional("category", default=form_cat): _select_field(
                    _VALID_CATEGORIES, translation_key="category"
                ),
            }
        )
        return self.async_show_form(
            step_id="provision_sig_device",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "nearby_sig": nearby_text,
                "nearby_xiaomi": nearby_xiaomi_text,
                "suggested_addr": default_addr,
            },
        )
    async def async_step_remove_mesh_device(self, user_input: dict[str, Any] | None = None):
        cur = self._current()
        coord = self._coordinator()
        devices = [d for d in cur.get(CONF_DEVICES, []) if isinstance(d, dict) and d.get("did")]
        choices: dict[str, str] = {}
        for d in devices:
            did_s = str(d["did"])
            label_id = d.get("mac") or f"0x{int(d.get('pri_address', 0)):04X}"
            choices[did_s] = f"{d.get('name') or did_s} ({label_id})"
        if coord is not None:
            for dev in coord.mesh.devices_by_did.values():
                if dev.did not in choices and coord.is_device_exposed(dev):
                    label_id = dev.mac or f"0x{dev.pri_address:04X}"
                    choices[dev.did] = f"{dev.name or dev.did} ({label_id})"
        if not choices:
            return self.async_abort(reason="no_devices")
        if user_input is not None:
            target = str(user_input.get("did") or "")
            kept = [d for d in devices if str(d.get("did")) != target]
            if coord is not None and target:
                await coord.async_remove_device_identifiers({target})
            self._remove_device_registry_entry(target)
            return self.async_create_entry(title="", data={**cur, CONF_DEVICES: kept})

        schema = vol.Schema({vol.Required("did"): _select_field(choices)})
        return self.async_show_form(step_id="remove_mesh_device", data_schema=schema)
    async def async_step_manage_proxies(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        proxies = [dict(p) for p in cur.get(CONF_PROXIES, []) if isinstance(p, dict) and p.get("host")]

        if user_input is not None:
            try:
                proxies, auto_discover = _apply_proxy_form_input(
                    proxies,
                    user_input,
                    default_auto_discover=bool(cur.get(CONF_AUTO_DISCOVER, True)),
                    hass=self.hass,
                )
                auto_discover_ble = bool(
                    user_input.get(CONF_AUTO_DISCOVER_BLE, cur.get(CONF_AUTO_DISCOVER_BLE, False))
                )
                auto_assign_room = bool(
                    user_input.get(CONF_AUTO_ASSIGN_ROOM, cur.get(CONF_AUTO_ASSIGN_ROOM, True))
                )
                auto_self_heal = bool(
                    user_input.get(CONF_AUTO_SELF_HEAL, cur.get(CONF_AUTO_SELF_HEAL, True))
                )
                updated_gateways = _apply_gateway_form_input(cur.get(CONF_MESH_GATEWAYS, []), user_input)
                cmd_verify, cmd_retries = _parse_command_options(cur, user_input)
                return self.async_create_entry(
                    title="",
                    data={
                        **cur,
                        CONF_PROXIES: proxies,
                        CONF_AUTO_DISCOVER: auto_discover,
                        CONF_AUTO_DISCOVER_BLE: auto_discover_ble,
                        CONF_AUTO_ASSIGN_ROOM: auto_assign_room,
                        CONF_AUTO_SELF_HEAL: auto_self_heal,
                        CONF_MESH_GATEWAYS: updated_gateways,
                        CONF_COMMAND_VERIFY: cmd_verify,
                        CONF_COMMAND_RETRIES: cmd_retries,
                    },
                )
            except Exception:
                errors["base"] = "invalid_proxy"

        schema, placeholders = await _build_proxy_form(self.hass, cur, proxies)
        return self.async_show_form(
            step_id="manage_proxies",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )
    async def async_step_generate_esphome_yaml(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Generate ready-to-flash ESPHome `xiaomi_mesh_adv` firmware YAML."""
        if user_input is not None:
            self._generated_yaml = generate_esphome_adv_yaml(
                board_profile=str(user_input.get("board_profile") or "esp32dev"),
                node_name=str(user_input.get("node_name") or "xiaomi-mesh-adv-proxy"),
                friendly_name=str(user_input.get("friendly_name") or "Xiaomi Mesh ADV Proxy"),
                mode=str(user_input.get("mode") or "full"),
                source_mode=str(user_input.get("source_mode") or "github"),
                api_syntax=str(user_input.get("api_syntax") or "actions"),
                wifi_ssid=str(user_input.get("wifi_ssid") or ""),
                wifi_password=str(user_input.get("wifi_password") or ""),
                api_key=str(user_input.get("api_key") or ""),
                ota_password=str(user_input.get("ota_password") or ""),
                tx_duration_ms=int(user_input.get("tx_duration_ms") or 120),
                repeat_count=int(user_input.get("repeat_count") or 1),
                active_scan=bool(user_input.get("active_scan", True)),
            )
            return await self.async_step_generate_esphome_yaml_result()

        board_choices = {k: prof.label for k, prof in BOARD_PROFILES.items()}
        schema = vol.Schema(
            {
                vol.Required("board_profile", default="esp32dev"): _select_field(board_choices),
                vol.Optional("node_name", default="xiaomi-mesh-adv-proxy"): str,
                vol.Optional("friendly_name", default="Xiaomi Mesh ADV Proxy"): str,
                vol.Optional("mode", default="full"): _select_field(
                    ("full", "snippet"), translation_key="yaml_mode"
                ),
                vol.Optional("source_mode", default="github"): _select_field(
                    ("github", "offline_local"), translation_key="yaml_source_mode"
                ),
                vol.Optional("api_syntax", default="actions"): _select_field(
                    ("actions", "services"), translation_key="yaml_api_syntax"
                ),
                vol.Optional("wifi_ssid", default=""): str,
                vol.Optional("wifi_password", default=""): _password_field(),
                vol.Optional("api_key", default=""): _password_field(),
                vol.Optional("ota_password", default=""): _password_field(),
                vol.Optional("tx_duration_ms", default=120): int,
                vol.Optional("repeat_count", default=1): int,
                vol.Optional("active_scan", default=True): bool,
            }
        )
        return self.async_show_form(step_id="generate_esphome_yaml", data_schema=schema)
    async def async_step_generate_esphome_yaml_result(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Display generated ESPHome `xiaomi_mesh_adv` YAML in a read-only multiline block."""
        if not self._generated_yaml:
            return await self.async_step_generate_esphome_yaml()
        if user_input is not None:
            return self.async_abort(
                reason="esphome_yaml_generated",
                description_placeholders={
                    "node_name": str(self._generated_yaml.get("node_name") or ""),
                    "board": str(self._generated_yaml.get("board") or ""),
                    "api_key": str(self._generated_yaml.get("api_key") or _NONE_DISPLAY),
                },
            )
        schema = vol.Schema(
            {
                vol.Optional(
                    "yaml_output",
                    default=str(self._generated_yaml.get("yaml") or ""),
                ): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True, read_only=True)
                ),
            }
        )
        return self.async_show_form(
            step_id="generate_esphome_yaml_result",
            data_schema=schema,
            description_placeholders={
                "node_name": str(self._generated_yaml.get("node_name") or ""),
                "board": str(self._generated_yaml.get("board") or ""),
                "api_key": str(self._generated_yaml.get("api_key") or _NONE_DISPLAY),
            },
        )
    async def async_step_add_mibeacon(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        coord = self._coordinator()
        if user_input is None and coord is not None:
            coord._refresh_bt_discovered(include_raw=False)

        existing_list = [d for d in cur.get(CONF_MIBEACON_DEVICES, []) if isinstance(d, dict)]
        saved_macs = {str(d.get("mac") or "").strip().upper() for d in existing_list if d.get("mac")}
        nearby_all = list(coord.all_nearby_mibeacon.values()) if coord is not None else []
        nearby = [b for b in nearby_all if str(b.get("mac") or "").strip().upper() not in saved_macs]

        nearby_by_mac: dict[str, dict[str, Any]] = {}
        nearby_options: list[selector.SelectOptionDict] = []
        nearby_summary_parts: list[str] = []
        room_ctx_mb = coord._collect_room_context() if coord is not None else None
        for b in nearby[:25]:
            b_mac = str(b.get("mac") or "").strip().upper()
            if not b_mac:
                continue
            nearby_by_mac[b_mac] = b
            b_name = str(b.get("local_name") or b.get("brand") or "").strip()
            b_proto = str(b.get("protocol") or ("mibeacon" if b.get("pdid") else "ble")).strip()
            b_pdid = int(b.get("pdid") or 0)
            b_rssi = int(b.get("rssi") or -75)
            status_tag = (
                "[Encrypted · Needs Bindkey / QR Sync]"
                if b.get("encrypted")
                else "[Plaintext · Ready]"
            )
            title_part = b_name or (f"PDID {b_pdid}" if b_pdid else b_proto)
            pred_room = ""
            if coord is not None and room_ctx_mb is not None:
                pred_mb = coord._predict_with_ctx(
                    room_ctx_mb,
                    did=f"ble_{b_mac.replace(':', '').lower()}",
                    mac=b_mac,
                    fallback_rssi=b_rssi,
                )
                if pred_mb is not None:
                    pred_room = pred_mb[0]
            room_tag = f" [{pred_room}]" if pred_room else ""
            if pred_room:
                b["predicted_room"] = pred_room
            label = f"{title_part} ({b_mac} · {b_proto}, {b_rssi}dBm){room_tag} {status_tag}"
            nearby_options.append(selector.SelectOptionDict(value=b_mac, label=label))
            if len(nearby_summary_parts) < 8:
                nearby_summary_parts.append(f"{b_mac} ({title_part})")
        nearby_text = ", ".join(nearby_summary_parts) if nearby_summary_parts else _NONE_DISPLAY

        if user_input is not None:
            try:
                raw_picked = user_input.get("pick_nearby") or []
                if isinstance(raw_picked, str):
                    picked_list = [raw_picked] if raw_picked.strip() else []
                elif isinstance(raw_picked, Sequence):
                    picked_list = [str(x) for x in raw_picked if str(x).strip()]
                else:
                    picked_list = []

                manual_mac_raw = str(user_input.get("mac") or "").strip()
                target_macs: list[str] = []
                for item_mac in picked_list:
                    norm_m = _normalize_mac(item_mac)
                    if norm_m not in target_macs:
                        target_macs.append(norm_m)
                if manual_mac_raw:
                    norm_manual = _normalize_mac(manual_mac_raw)
                    if norm_manual not in target_macs:
                        target_macs.append(norm_manual)
                if not target_macs:
                    raise ValueError("missing mac")

                bkey = str(user_input.get("beaconkey") or "").strip().lower()
                if bkey and not _HEX24_OR_32_RE.fullmatch(bkey):
                    raise ValueError("invalid beaconkey")
                if is_placeholder_beaconkey(bkey):
                    errors["base"] = "placeholder_beaconkey"
                else:
                    custom_name = str(user_input.get("device_name") or "").strip()
                    batch_entries: list[dict[str, Any]] = []
                    for idx, mac in enumerate(target_macs):
                        nb_meta = nearby_by_mac.get(mac, {})
                        entry_name = (
                            custom_name
                            if (custom_name and (len(target_macs) == 1 or (manual_mac_raw and idx == len(target_macs) - 1)))
                            else str(nb_meta.get("local_name") or "").strip()
                        )
                        batch_entries.append(
                            {
                                "mac": mac,
                                "device_name": entry_name,
                                "beaconkey": bkey,
                                "model": str(nb_meta.get("brand") or "").strip(),
                                "room": str(nb_meta.get("predicted_room") or "").strip(),
                            }
                        )
                    if coord is not None:
                        mb_list = await coord.async_batch_add_mibeacon(
                            batch_entries, update_entry=False
                        )
                    else:
                        by_mac = {
                            str(d["mac"]).upper(): dict(d)
                            for d in existing_list
                            if d.get("mac")
                        }
                        for be in batch_entries:
                            mac = be["mac"]
                            existing = by_mac.get(mac)
                            eff_bk = be["beaconkey"]
                            if not eff_bk and existing is not None:
                                prev_bk = str(existing.get("beaconkey") or "").strip().lower()
                                if prev_bk and not is_placeholder_beaconkey(prev_bk):
                                    eff_bk = prev_bk
                            eff_name = (
                                be["device_name"]
                                or (str(existing.get("name") or "") if existing else "")
                                or f"MiBeacon {mac[-5:]}"
                            )[:64]
                            eff_model = (
                                be["model"]
                                or (str(existing.get("model") or "").strip() if existing else "")
                            )[:64]
                            item_mb: dict[str, Any] = {
                                "mac": mac,
                                "did": f"ble_{mac.replace(':', '').lower()}",
                                "name": eff_name,
                                "beaconkey": eff_bk,
                            }
                            if eff_model:
                                item_mb["model"] = eff_model
                            by_mac[mac] = item_mb
                        mb_list = list(by_mac.values())
                    return self.async_create_entry(
                        title="", data={**cur, CONF_MIBEACON_DEVICES: mb_list}
                    )
            except Exception as exc:
                if "placeholder" in str(exc).lower():
                    errors["base"] = "placeholder_beaconkey"
                else:
                    errors["base"] = "invalid_mibeacon"

        fields: dict[Any, Any] = {}
        if nearby_options:
            fields[vol.Optional("pick_nearby", default=[])] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=nearby_options,
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            )
        fields.update(
            {
                vol.Optional("mac", default=""): str,
                vol.Optional("device_name", default=""): str,
                vol.Optional("beaconkey", default=""): _password_field(),
            }
        )
        return self.async_show_form(
            step_id="add_mibeacon",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"nearby_mibeacon": nearby_text},
        )
    async def async_step_remove_mibeacon(self, user_input: dict[str, Any] | None = None):
        cur = self._current()
        coord = self._coordinator()
        devices = [d for d in cur.get(CONF_MIBEACON_DEVICES, []) if isinstance(d, dict) and d.get("mac")]
        choices = {
            str(d["mac"]).upper(): f"{d.get('name') or d['mac']} ({str(d['mac']).upper()})"
            for d in devices
        }
        if coord is not None:
            for mac, meta in coord.mibeacon_keys.items():
                if mac not in choices:
                    disp = meta.get("name") if isinstance(meta, dict) else mac
                    choices[mac] = f"{disp or mac} ({mac})"
        if not choices:
            return self.async_abort(reason="no_mibeacon")
        if user_input is not None:
            target = str(user_input.get("mac") or "").upper()
            kept = [d for d in devices if str(d.get("mac") or "").upper() != target]
            coord = self._coordinator()
            ident = f"ble_{target.replace(':', '').lower()}"
            if coord is not None and target:
                await coord.async_remove_device_identifiers({ident})
            self._remove_device_registry_entry(ident)
            return self.async_create_entry(title="", data={**cur, CONF_MIBEACON_DEVICES: kept})

        schema = vol.Schema({vol.Required("mac"): _select_field(choices)})
        return self.async_show_form(step_id="remove_mibeacon", data_schema=schema)
    async def async_step_rotate_controller_address(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        cur = self._current()
        coord = self._coordinator()
        extra_used = set(coord.mesh.addr_to_dev.keys()) if coord is not None else set()
        cur_addr = int(cur.get(CONF_UNICAST_ADDRESS, 1))
        suggested = _pick_rotated_controller_addr(cur, extra_used=extra_used)
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                chosen = _parse_unicast(user_input.get(CONF_UNICAST_ADDRESS, f"0x{suggested:04X}"))
                eff_nk = str(cur.get(CONF_NET_KEY) or "").strip()
                clean_devs, _ = _sanitize_legacy_provisioner_devices(cur.get(CONF_DEVICES, []))
                if find_device_routing_conflicts(clean_devs, controller_addr=chosen):
                    errors["base"] = "address_conflict"
                elif (
                    eff_nk
                    and _find_conflicting_entry(
                        self.hass,
                        eff_nk,
                        chosen,
                        exclude_entry_id=self.config_entry.entry_id,
                    )
                    is not None
                ):
                    errors["base"] = "address_conflict"
                else:
                    updated = {**cur, CONF_DEVICES: clean_devs, CONF_UNICAST_ADDRESS: chosen}
                    if eff_nk:
                        new_uid = _compute_controller_unique_id(eff_nk, chosen)
                        self.hass.config_entries.async_update_entry(
                            self.config_entry,
                            options=updated,
                            unique_id=new_uid,
                        )
                    return self.async_create_entry(title="", data=updated)
            except Exception:
                errors["base"] = "invalid_keys"

        schema = vol.Schema({vol.Required(CONF_UNICAST_ADDRESS, default=f"0x{suggested:04X}"): str})
        return self.async_show_form(
            step_id="rotate_controller_address",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "current_addr": f"0x{cur_addr:04X}",
                "suggested_addr": f"0x{suggested:04X}",
            },
        )
    async def async_step_update_keys(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        cur = self._current()
        if user_input is not None:
            try:
                raw_json = str(user_input.get(CONF_IMPORT_JSON) or "").strip()
                nk = str(user_input.get(CONF_NET_KEY) or "").strip()
                ak = str(user_input.get(CONF_APP_KEY) or "").strip()
                iv = max(0, int(user_input.get(CONF_IV_INDEX, cur.get(CONF_IV_INDEX, 0))))
                uni = _parse_unicast(
                    user_input.get(CONF_UNICAST_ADDRESS, _fmt_unicast(int(cur.get(CONF_UNICAST_ADDRESS, 1))))
                )
                updated = dict(cur)

                if raw_json:
                    parsed = _parse_json_bundle(raw_json)
                    updated = _merge_parsed_bundle(updated, parsed)
                else:
                    if nk:
                        updated[CONF_NET_KEY] = _parse_hex32(nk)
                    if ak:
                        updated[CONF_APP_KEY] = _parse_hex32(ak)
                    updated[CONF_IV_INDEX] = iv
                    updated[CONF_UNICAST_ADDRESS] = uni

                eff_uni = int(updated.get(CONF_UNICAST_ADDRESS, 1) or 1)
                eff_nk = str(updated.get(CONF_NET_KEY) or "").strip()
                if not raw_json and CONF_DEVICES in updated:
                    clean_upd_devs, _ = _sanitize_legacy_provisioner_devices(updated.get(CONF_DEVICES, []))
                    updated[CONF_DEVICES] = clean_upd_devs
                if find_device_routing_conflicts(updated.get(CONF_DEVICES, []), controller_addr=eff_uni):
                    errors["base"] = "address_conflict"
                elif (
                    eff_nk
                    and _find_conflicting_entry(
                        self.hass,
                        eff_nk,
                        eff_uni,
                        exclude_entry_id=self.config_entry.entry_id,
                    )
                    is not None
                ):
                    errors["base"] = "address_conflict"
                else:
                    if eff_nk:
                        new_uid = _compute_controller_unique_id(eff_nk, eff_uni)
                        self.hass.config_entries.async_update_entry(
                            self.config_entry,
                            options=updated,
                            unique_id=new_uid,
                        )
                    return self.async_create_entry(title="", data=updated)
            except Exception:
                errors["base"] = "invalid_keys"

        schema = vol.Schema(
            {
                vol.Optional(CONF_NET_KEY, default=""): _password_field(),
                vol.Optional(CONF_APP_KEY, default=""): _password_field(),
                vol.Optional(CONF_IV_INDEX, default=int(cur.get(CONF_IV_INDEX, 0))): int,
                vol.Optional(CONF_UNICAST_ADDRESS, default=_fmt_unicast(int(cur.get(CONF_UNICAST_ADDRESS, 1)))): str,
                vol.Optional(CONF_IMPORT_JSON, default=""): _multiline_field(),
            }
        )
        return self.async_show_form(step_id="update_keys", data_schema=schema, errors=errors)
    @callback
    def async_remove(self) -> None:
        _prune_and_drop_qr_session(self._qr_flow_id)
        self._qr_flow_id = ""
