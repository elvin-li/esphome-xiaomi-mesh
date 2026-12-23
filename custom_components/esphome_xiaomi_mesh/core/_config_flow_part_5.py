from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('..config_flow', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class EspHomeXiaomiMeshConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for ESPHome Xiaomi BLE Mesh."""

    VERSION = 1

    def __init__(self) -> None:
        self._qr_flow_id: str = ""
        self._qr_region: str = "cn"
        self._pending_proxies: list[dict[str, Any]] = []
        self._pending_auto_discover: bool = True

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            raw_json = str(user_input.get(CONF_IMPORT_JSON) or "").strip()
            net_key = str(user_input.get(CONF_NET_KEY) or "").strip()
            app_key = str(user_input.get(CONF_APP_KEY) or "").strip()
            proxy_raw = str(user_input.get("esphome_proxy") or "").strip()
            noise_psk = str(user_input.get("noise_psk") or "").strip()
            auto_discover = bool(user_input.get(CONF_AUTO_DISCOVER, True))
            qr_sync = bool(user_input.get("qr_cloud_sync", False))
            cloud_region = str(user_input.get("cloud_region") or "cn").strip().lower()
            devices: list[dict[str, Any]] = []
            mb_devices: list[dict[str, Any]] = []
            proxies: list[dict[str, Any]] = []
            mesh_gateways: list[dict[str, Any]] = []

            try:
                if proxy_raw:
                    host, port = _parse_proxy_host_port(proxy_raw)
                    eff_psk = noise_psk or _resolve_ha_esphome_noise_psk(self.hass, host, host)
                    proxies = [{"host": host, "port": port, "noise_psk": eff_psk, "name": host, "enabled": True}]

                if qr_sync:
                    self._qr_region = cloud_region if cloud_region in CLOUD_REGIONS else "cn"
                    self._pending_proxies = proxies
                    self._pending_auto_discover = auto_discover
                    _prune_and_drop_qr_session(self._qr_flow_id)
                    sess = await _run_blocking(self.hass, _QR_MANAGER.start_session, self._qr_region)
                    self._qr_flow_id = sess.flow_id
                    return await self.async_step_cloud_qr()

                iv_index = max(0, int(user_input.get(CONF_IV_INDEX, 0)))
                uni_addr = _parse_unicast(user_input.get(CONF_UNICAST_ADDRESS, "1"))
                if raw_json:
                    parsed = _parse_json_bundle(raw_json)
                    net_key = str(parsed.get("net_key") or net_key)
                    app_key = str(parsed.get("app_key") or app_key)
                    if "iv_index" in parsed:
                        iv_index = int(parsed["iv_index"])
                    if "unicast_address" in parsed:
                        uni_addr = int(parsed["unicast_address"])
                    if "devices" in parsed:
                        devices = list(parsed["devices"])
                    if "mibeacon" in parsed:
                        mb_devices = list(parsed["mibeacon"])
                    if "proxies" in parsed:
                        proxies = _merge_proxy_lists(parsed["proxies"], proxies)
                    if "mesh_gateways" in parsed:
                        mesh_gateways = list(parsed["mesh_gateways"])

                if not net_key and not app_key:
                    gen = generate_local_mesh_keys()
                    net_key = gen["net_key"]
                    app_key = gen["app_key"]
                else:
                    net_key = _parse_hex32(net_key)
                    app_key = _parse_hex32(app_key)

                if devices and find_device_routing_conflicts(devices, controller_addr=uni_addr):
                    errors["base"] = "address_conflict"
                elif _find_conflicting_entry(self.hass, net_key, uni_addr) is not None:
                    return self.async_abort(reason="already_configured")
                else:
                    uid = _compute_controller_unique_id(net_key, uni_addr)
                    await self.async_set_unique_id(uid)
                    self._abort_if_unique_id_configured()

                    return self.async_create_entry(
                        title="ESPHome Xiaomi BLE Mesh",
                        data={
                            CONF_NET_KEY: net_key,
                            CONF_APP_KEY: app_key,
                            CONF_IV_INDEX: iv_index,
                            CONF_UNICAST_ADDRESS: uni_addr,
                            CONF_DEVICES: devices,
                            CONF_MIBEACON_DEVICES: mb_devices,
                            CONF_PROXIES: proxies,
                            CONF_AUTO_DISCOVER: auto_discover,
                            **({CONF_MESH_GATEWAYS: mesh_gateways} if mesh_gateways else {}),
                        },
                    )
            except MiCloudError as exc:
                _LOGGER.warning("Mi Cloud QR start failed (%s): %s", self._qr_region, exc)
                errors["base"] = "cloud_sync_failed"
            except Exception:
                errors["base"] = "invalid_keys"

        schema = vol.Schema(
            {
                vol.Optional("qr_cloud_sync", default=False): bool,
                vol.Optional("cloud_region", default="cn"): _select_field(
                    CLOUD_REGIONS, translation_key="cloud_region"
                ),
                vol.Optional(CONF_NET_KEY, default=""): _password_field(),
                vol.Optional(CONF_APP_KEY, default=""): _password_field(),
                vol.Optional(CONF_IV_INDEX, default=0): int,
                vol.Optional(CONF_UNICAST_ADDRESS, default="1"): str,
                vol.Optional("esphome_proxy", default=""): str,
                vol.Optional("noise_psk", default=""): _password_field(),
                vol.Optional(CONF_AUTO_DISCOVER, default=True): bool,
                vol.Optional(CONF_IMPORT_JSON, default=""): _multiline_field(),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_cloud_qr(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        parsed, self._qr_flow_id, self._qr_region, sess, errors, detail, qr_summary = await _handle_qr_step(
            self.hass,
            flow_id=self._qr_flow_id,
            region=self._qr_region,
            user_input=user_input,
            allow_region_switch=False,
            log_prefix="Mi Cloud QR sync",
            require_mesh_keys_when_devices_present=True,
        )
        if parsed is not None:
            nk = str(parsed.get("net_key") or "")
            ak = str(parsed.get("app_key") or "")
            if not (nk and ak):
                gen = generate_local_mesh_keys()
                nk = gen["net_key"]
                ak = gen["app_key"]
            proxies = _merge_proxy_lists(parsed.get("proxies", []), self._pending_proxies)
            mesh_gws = list(parsed.get("mesh_gateways", []))
            uni_addr = int(parsed.get("unicast_address", 0x7E88))
            qr_devices = list(parsed.get("devices", []))
            if qr_devices and find_device_routing_conflicts(qr_devices, controller_addr=uni_addr):
                return self.async_abort(reason="address_conflict")
            if _find_conflicting_entry(self.hass, nk, uni_addr) is not None:
                return self.async_abort(reason="already_configured")
            uid = _compute_controller_unique_id(nk, uni_addr)
            await self.async_set_unique_id(uid)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title="ESPHome Xiaomi BLE Mesh",
                data={
                    CONF_NET_KEY: nk,
                    CONF_APP_KEY: ak,
                    CONF_IV_INDEX: int(parsed.get("iv_index", 0)),
                    CONF_UNICAST_ADDRESS: uni_addr,
                    CONF_DEVICES: list(parsed.get("devices", [])),
                    CONF_MIBEACON_DEVICES: list(parsed.get("mibeacon", [])),
                    CONF_PROXIES: proxies,
                    CONF_AUTO_DISCOVER: self._pending_auto_discover,
                    **({CONF_MESH_GATEWAYS: mesh_gws} if mesh_gws else {}),
                },
                description="cloud_qr_summary",
                description_placeholders=qr_summary,
            )

        placeholders = _qr_description_placeholders(sess, region=self._qr_region, detail=detail)
        schema = vol.Schema({vol.Optional("rescan", default=False): bool})
        return self.async_show_form(
            step_id="cloud_qr",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Reconfigure connection mode (auto-discover) and direct ESPHome proxy list."""
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()
        cur = {**entry.data, **entry.options}
        cur_nk = str(cur.get(CONF_NET_KEY) or "").strip()
        cur_uni = int(cur.get(CONF_UNICAST_ADDRESS, 1) or 1)
        if cur_nk:
            try:
                if (
                    _find_conflicting_entry(
                        self.hass,
                        cur_nk,
                        cur_uni,
                        exclude_entry_id=entry.entry_id,
                    )
                    is not None
                ):
                    return self.async_abort(reason="already_configured")
            except ValueError:
                pass
        proxies = [dict(p) for p in cur.get(CONF_PROXIES, []) if isinstance(p, dict) and p.get("host")]

        if user_input is not None:
            try:
                updated_proxies, auto_discover = _apply_proxy_form_input(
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
                kwargs: dict[str, Any] = {
                    "data_updates": {
                        CONF_PROXIES: updated_proxies,
                        CONF_AUTO_DISCOVER: auto_discover,
                        CONF_AUTO_DISCOVER_BLE: auto_discover_ble,
                        CONF_AUTO_ASSIGN_ROOM: auto_assign_room,
                        CONF_AUTO_SELF_HEAL: auto_self_heal,
                        CONF_MESH_GATEWAYS: updated_gateways,
                        CONF_COMMAND_VERIFY: cmd_verify,
                        CONF_COMMAND_RETRIES: cmd_retries,
                    }
                }
                if any(
                    k in entry.options
                    for k in (
                        CONF_PROXIES,
                        CONF_AUTO_DISCOVER,
                        CONF_AUTO_DISCOVER_BLE,
                        CONF_AUTO_ASSIGN_ROOM,
                        CONF_AUTO_SELF_HEAL,
                        CONF_MESH_GATEWAYS,
                        CONF_COMMAND_VERIFY,
                        CONF_COMMAND_RETRIES,
                    )
                ):
                    kwargs["options"] = {
                        **entry.options,
                        CONF_PROXIES: updated_proxies,
                        CONF_AUTO_DISCOVER: auto_discover,
                        CONF_AUTO_DISCOVER_BLE: auto_discover_ble,
                        CONF_AUTO_ASSIGN_ROOM: auto_assign_room,
                        CONF_AUTO_SELF_HEAL: auto_self_heal,
                        CONF_MESH_GATEWAYS: updated_gateways,
                        CONF_COMMAND_VERIFY: cmd_verify,
                        CONF_COMMAND_RETRIES: cmd_retries,
                    }
                return self.async_update_reload_and_abort(entry, **kwargs)
            except Exception:
                errors["base"] = "invalid_proxy"

        schema, placeholders = await _build_proxy_form(self.hass, cur, proxies)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    @callback
    def async_remove(self) -> None:
        _prune_and_drop_qr_session(self._qr_flow_id)
        self._qr_flow_id = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: XiaomiMeshConfigEntry) -> EspHomeXiaomiMeshOptionsFlow:
        return EspHomeXiaomiMeshOptionsFlow()
