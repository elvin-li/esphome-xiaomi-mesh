"""Config flow and Options flow for ESPHome Xiaomi BLE Mesh."""
from __future__ import annotations

import json
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback

from ._mesh_crypto import generate_local_mesh_keys
from .const import (
    CONF_APP_KEY,
    CONF_DEVICES,
    CONF_IMPORT_JSON,
    CONF_IV_INDEX,
    CONF_MIBEACON_DEVICES,
    CONF_NET_KEY,
    CONF_UNICAST_ADDRESS,
    DOMAIN,
)


def _parse_hex32(val: str) -> str:
    s = val.strip().lower()
    if len(s) != 32:
        raise ValueError("must be 32 hex characters")
    bytes.fromhex(s)
    return s


class EspHomeXiaomiMeshConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for ESPHome Xiaomi BLE Mesh."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            raw_json = str(user_input.get(CONF_IMPORT_JSON) or "").strip()
            net_key = str(user_input.get(CONF_NET_KEY) or "").strip()
            app_key = str(user_input.get(CONF_APP_KEY) or "").strip()
            iv_index = int(user_input.get(CONF_IV_INDEX, 0))
            uni_addr = int(user_input.get(CONF_UNICAST_ADDRESS, 1))
            devices: list[dict] = []
            mb_devices: list[dict] = []

            try:
                if raw_json:
                    obj = json.loads(raw_json)
                    src = obj.get("mesh") if isinstance(obj.get("mesh"), dict) else obj
                    if isinstance(src.get("primary_netkey"), dict):
                        net_key = str(src["primary_netkey"].get("key") or "")
                    elif src.get("net_key"):
                        net_key = str(src["net_key"])
                    if isinstance(src.get("ctl_appkey"), dict):
                        app_key = str(src["ctl_appkey"].get("key") or "")
                    elif src.get("app_key"):
                        app_key = str(src["app_key"])
                    if "iv_index" in src:
                        iv_raw = src["iv_index"]
                        iv_index = int(iv_raw, 16) if isinstance(iv_raw, str) else int(iv_raw)
                    if "unicast_address" in src or "uni_address" in src:
                        uni_addr = int(src.get("unicast_address", src.get("uni_address", 1)))
                    if isinstance(src.get("devices"), list):
                        devices = src["devices"]
                    if isinstance(obj.get("mibeacon"), dict) and isinstance(obj["mibeacon"].get("devices"), list):
                        mb_devices = obj["mibeacon"]["devices"]
                    elif isinstance(obj.get("mibeacon"), list):
                        mb_devices = obj["mibeacon"]

                if not net_key and not app_key:
                    gen = generate_local_mesh_keys()
                    net_key = gen["net_key"]
                    app_key = gen["app_key"]
                else:
                    net_key = _parse_hex32(net_key)
                    app_key = _parse_hex32(app_key)

                return self.async_create_entry(
                    title="ESPHome Xiaomi BLE Mesh",
                    data={
                        CONF_NET_KEY: net_key,
                        CONF_APP_KEY: app_key,
                        CONF_IV_INDEX: iv_index,
                        CONF_UNICAST_ADDRESS: uni_addr,
                        CONF_DEVICES: devices,
                        CONF_MIBEACON_DEVICES: mb_devices,
                    },
                )
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_keys"

        schema = vol.Schema(
            {
                vol.Optional(CONF_NET_KEY, default=""): str,
                vol.Optional(CONF_APP_KEY, default=""): str,
                vol.Optional(CONF_IV_INDEX, default=0): int,
                vol.Optional(CONF_UNICAST_ADDRESS, default=1): int,
                vol.Optional(CONF_IMPORT_JSON, default=""): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        return EspHomeXiaomiMeshOptionsFlow(config_entry)


class EspHomeXiaomiMeshOptionsFlow(config_entries.OptionsFlow):
    """Manage Mesh devices and MiBeacon sensors from HA UI."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = {**self._entry.data, **self._entry.options}
        if user_input is not None:
            try:
                name = str(user_input.get("device_name") or "").strip()
                addr_str = str(user_input.get("pri_address") or "").strip()
                cat = str(user_input.get("category") or "switch").strip()
                ele_num = int(user_input.get("ele_num") or 1)
                devices = list(cur.get(CONF_DEVICES, []))
                if name and addr_str:
                    pri = int(addr_str, 16) if addr_str.lower().startswith("0x") else int(addr_str)
                    did = f"mesh_{pri:04x}"
                    devices = [d for d in devices if d.get("did") != did]
                    devices.append(
                        {
                            "did": did,
                            "name": name,
                            "pri_address": pri,
                            "category": cat,
                            "ele_num": max(1, min(16, ele_num)),
                        }
                    )
                return self.async_create_entry(
                    title="",
                    data={
                        **cur,
                        CONF_DEVICES: devices,
                    },
                )
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_device"

        schema = vol.Schema(
            {
                vol.Optional("device_name", default=""): str,
                vol.Optional("pri_address", default=""): str,
                vol.Optional("category", default="switch"): vol.In(
                    ["switch", "plug", "light", "dimmer", "cct_light", "sensor"]
                ),
                vol.Optional("ele_num", default=1): int,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
