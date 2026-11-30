"""Config flow and menu-based Options flow for ESPHome Xiaomi BLE Mesh."""
from __future__ import annotations

import json
import re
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

_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_HEX24_OR_32_RE = re.compile(r"^[0-9a-fA-F]{24}$|^[0-9a-fA-F]{32}$")


def _parse_hex32(val: str) -> str:
    s = val.strip().lower()
    if not _HEX32_RE.fullmatch(s):
        raise ValueError("must be 32 hex characters")
    return s


def _normalize_mac(mac: str) -> str:
    clean = re.sub(r"[^0-9A-Fa-f]", "", str(mac or "")).upper()
    if len(clean) != 12:
        raise ValueError("invalid MAC address")
    return ":".join(clean[i : i + 2] for i in range(0, 12, 2))


def _parse_unicast(raw: object) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip().lower()
        val = int(s, 16) if s.startswith("0x") else int(s, 10)
    else:
        raise ValueError("invalid unicast address")
    if not (1 <= val <= 0x7FFF):
        raise ValueError("unicast address out of 0x0001..0x7FFF")
    return val


def _next_free_addr(cur: dict[str, Any], ele_num: int = 1) -> int:
    used = {int(cur.get(CONF_UNICAST_ADDRESS, 1))}
    for d in cur.get(CONF_DEVICES, []):
        if isinstance(d, dict) and d.get("pri_address"):
            p = int(d["pri_address"])
            n = max(1, min(16, int(d.get("ele_num") or 1)))
            for off in range(n):
                used.add(p + off)
    cand = 0x0010
    while cand + ele_num - 1 <= 0x7FFF:
        if all((cand + off) not in used for off in range(ele_num)):
            return cand
        cand += 1
    return 0x0010


def _has_addr_conflict(cur: dict[str, Any], pri: int, ele_num: int, *, exclude_did: str = "") -> bool:
    lo = pri
    hi = pri + ele_num - 1
    if lo < 1 or hi > 0x7FFF:
        return True
    gw = int(cur.get(CONF_UNICAST_ADDRESS, 1))
    if lo <= gw <= hi:
        return True
    for d in cur.get(CONF_DEVICES, []):
        if not isinstance(d, dict) or (exclude_did and d.get("did") == exclude_did):
            continue
        p = int(d.get("pri_address") or 0)
        n = max(1, min(16, int(d.get("ele_num") or 1)))
        if 1 <= p <= 0x7FFF and not (hi < p or lo > p + n - 1):
            return True
    return False


def _parse_json_bundle(raw_json: str) -> dict[str, Any]:
    obj = json.loads(raw_json)
    if not isinstance(obj, dict):
        raise ValueError("JSON root must be an object")
    src = obj.get("mesh") if isinstance(obj.get("mesh"), dict) else obj
    out: dict[str, Any] = {}

    nk = ""
    if isinstance(src.get("primary_netkey"), dict):
        nk = str(src["primary_netkey"].get("key") or "")
    elif src.get("net_key"):
        nk = str(src["net_key"])
    elif src.get("netkey"):
        nk = str(src["netkey"])
    elif isinstance(src.get("net_keys"), list) and src["net_keys"]:
        first = src["net_keys"][0]
        nk = str(first.get("key") or "") if isinstance(first, dict) else str(first)

    ak = ""
    if isinstance(src.get("ctl_appkey"), dict):
        ak = str(src["ctl_appkey"].get("key") or "")
    elif src.get("app_key"):
        ak = str(src["app_key"])
    elif src.get("appkey"):
        ak = str(src["appkey"])
    elif isinstance(src.get("app_keys"), list) and src["app_keys"]:
        first = src["app_keys"][0]
        ak = str(first.get("key") or "") if isinstance(first, dict) else str(first)

    if nk:
        out["net_key"] = _parse_hex32(nk)
    if ak:
        out["app_key"] = _parse_hex32(ak)
    if "iv_index" in src and src["iv_index"] is not None:
        iv_raw = src["iv_index"]
        if isinstance(iv_raw, str):
            s = iv_raw.strip()
            out["iv_index"] = int(s, 16) if (s.lower().startswith("0x") or len(s) == 8) else int(s)
        else:
            out["iv_index"] = int(iv_raw)
    if "unicast_address" in src or "uni_address" in src:
        out["unicast_address"] = _parse_unicast(src.get("unicast_address", src.get("uni_address", 1)))
    if isinstance(src.get("devices"), list):
        devs = []
        for d in src["devices"]:
            if not isinstance(d, dict):
                continue
            addr_raw = None
            for k in ("pri_address", "unicast_address", "uni_address", "addr", "address"):
                if d.get(k) is not None:
                    addr_raw = d.get(k)
                    break
            if addr_raw is None:
                continue
            pri = _parse_unicast(addr_raw)
            devs.append(
                {
                    "did": str(d.get("did") or f"mesh_{pri:04x}").strip(),
                    "name": str(d.get("name") or f"Mesh 0x{pri:04X}").strip()[:64],
                    "mac": str(d.get("mac") or "").strip().upper(),
                    "pri_address": pri,
                    "ele_num": max(1, min(16, int(d.get("ele_num") or 1))),
                    "category": str(d.get("category") or "switch").strip().lower(),
                    "dev_key": str(d.get("dev_key") or d.get("device_key") or "").strip().lower(),
                }
            )
        out["devices"] = devs

    mb_raw = []
    if isinstance(obj.get("mibeacon"), dict) and isinstance(obj["mibeacon"].get("devices"), list):
        mb_raw = obj["mibeacon"]["devices"]
    elif isinstance(obj.get("mibeacon"), list):
        mb_raw = obj["mibeacon"]
    elif isinstance(obj.get("bindkeys"), list):
        mb_raw = obj["bindkeys"]
    if mb_raw:
        out["mibeacon"] = mb_raw
    return out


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
    """Menu-based OptionsFlow to add/remove/provision Mesh devices, MiBeacon sensors & keys."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry

    def _coordinator(self):
        return self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id)

    def _current(self) -> dict[str, Any]:
        return {**self._entry.data, **self._entry.options}

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "add_mesh_device",
                "provision_sig_device",
                "remove_mesh_device",
                "add_mibeacon",
                "update_keys",
            ],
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
            else "暂无（按一下实体开关或在米家操作一次即可自动发现）"
        )
        suggested_mac = discovered[0].mac if (discovered and discovered[0].mac) else ""
        suggested_addr = f"0x{discovered[0].pri_address:04X}" if discovered else ""

        if user_input is not None:
            try:
                name = str(user_input.get("device_name") or "").strip()
                mac_raw = str(user_input.get("mac") or "").strip()
                addr_str = str(user_input.get("pri_address") or "").strip()
                cat = str(user_input.get("category") or "switch").strip()
                ele_num = max(1, min(16, int(user_input.get("ele_num") or 1)))
                if not name:
                    raise ValueError("missing name")
                mac = _normalize_mac(mac_raw) if mac_raw else ""
                pri = _parse_unicast(addr_str) if addr_str else 0
                if pri == 0 and not mac:
                    raise ValueError("need mac or pri_address")
                did = f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac.replace(':', '').lower()}"
                if pri > 0 and _has_addr_conflict(cur, pri, ele_num, exclude_did=did):
                    errors["base"] = "address_conflict"
                else:
                    devices = [
                        d
                        for d in cur.get(CONF_DEVICES, [])
                        if isinstance(d, dict)
                        and d.get("did") != did
                        and (not mac or str(d.get("mac") or "").upper() != mac)
                    ]
                    devices.append(
                        {
                            "did": did,
                            "name": name,
                            "mac": mac,
                            "pri_address": pri,
                            "category": cat,
                            "ele_num": ele_num,
                        }
                    )
                    return self.async_create_entry(title="", data={**cur, CONF_DEVICES: devices})
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_device"

        schema = vol.Schema(
            {
                vol.Required("device_name", default=""): str,
                vol.Optional("mac", default=suggested_mac): str,
                vol.Optional("category", default="switch"): vol.In(
                    ["switch", "plug", "light", "dimmer", "cct_light", "sensor"]
                ),
                vol.Optional("ele_num", default=1): int,
                vol.Optional("pri_address", default=suggested_addr): str,
            }
        )
        return self.async_show_form(
            step_id="add_mesh_device",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "suggested_addr": suggested_addr or f"0x{_next_free_addr(cur):04X}",
                "discovered": disc_text,
            },
        )

    async def async_step_provision_sig_device(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        coord = self._coordinator()
        nearby = list(coord.nearby_unprov_sig.values()) if coord is not None else []
        nearby_text = (
            ", ".join(f"{u['mac']} ({u['rssi']}dBm)" for u in nearby[:6])
            if nearby
            else "暂未扫描到 0x1827 标准 SIG Mesh 待配网设备（小米原厂 0xFE95 设备请先用米家入网）"
        )
        default_mac = nearby[0]["mac"] if nearby else ""
        default_addr = f"0x{_next_free_addr(cur):04X}"

        if user_input is not None:
            if coord is None:
                errors["base"] = "provision_failed"
            else:
                try:
                    mac = _normalize_mac(str(user_input.get("mac") or ""))
                    name = str(user_input.get("device_name") or "").strip()
                    pri = _parse_unicast(str(user_input.get("pri_address") or default_addr))
                    cat = str(user_input.get("category") or "switch").strip()
                    if _has_addr_conflict(cur, pri, 1):
                        errors["base"] = "address_conflict"
                    else:
                        res = await coord.async_provision_sig_device(mac, pri_address=pri, category=cat)
                        did = f"mesh_{res['pri_address']:04x}"
                        devices = [d for d in cur.get(CONF_DEVICES, []) if isinstance(d, dict) and d.get("did") != did]
                        devices.append(
                            {
                                "did": did,
                                "name": name or f"SIG Mesh 0x{res['pri_address']:04X}",
                                "mac": mac,
                                "pri_address": res["pri_address"],
                                "ele_num": res["ele_num"],
                                "category": res["category"],
                                "dev_key": res["dev_key"],
                            }
                        )
                        return self.async_create_entry(title="", data={**cur, CONF_DEVICES: devices})
                except Exception:  # noqa: BLE001
                    errors["base"] = "provision_failed"

        schema = vol.Schema(
            {
                vol.Required("mac", default=default_mac): str,
                vol.Optional("device_name", default=""): str,
                vol.Required("pri_address", default=default_addr): str,
                vol.Optional("category", default="switch"): vol.In(["switch", "plug", "light", "cct_light"]),
            }
        )
        return self.async_show_form(
            step_id="provision_sig_device",
            data_schema=schema,
            errors=errors,
            description_placeholders={"nearby_sig": nearby_text, "suggested_addr": default_addr},
        )

    async def async_step_remove_mesh_device(self, user_input: dict[str, Any] | None = None):
        cur = self._current()
        devices = [d for d in cur.get(CONF_DEVICES, []) if isinstance(d, dict) and d.get("did")]
        if not devices:
            return self.async_abort(reason="no_devices")
        choices = {
            str(d["did"]): f"{d.get('name') or d['did']} (0x{int(d.get('pri_address', 0)):04X})"
            for d in devices
        }
        if user_input is not None:
            target = str(user_input.get("did") or "")
            kept = [d for d in devices if str(d.get("did")) != target]
            return self.async_create_entry(title="", data={**cur, CONF_DEVICES: kept})

        schema = vol.Schema({vol.Required("did"): vol.In(choices)})
        return self.async_show_form(step_id="remove_mesh_device", data_schema=schema)

    async def async_step_add_mibeacon(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        coord = self._coordinator()
        nearby = list(coord.nearby_mibeacon.values()) if coord is not None else []
        nearby_text = (
            ", ".join(f"{b['mac']} (PDID {b['pdid']})" for b in nearby[:8])
            if nearby
            else "暂未扫描到 MiBeacon 传感器"
        )

        if user_input is not None:
            try:
                mac = _normalize_mac(str(user_input.get("mac") or ""))
                name = str(user_input.get("device_name") or "").strip() or f"MiBeacon {mac[-5:]}"
                bkey = str(user_input.get("beaconkey") or "").strip().lower()
                if bkey and not _HEX24_OR_32_RE.fullmatch(bkey):
                    raise ValueError("invalid beaconkey")
                mb_list = [
                    d
                    for d in cur.get(CONF_MIBEACON_DEVICES, [])
                    if isinstance(d, dict) and str(d.get("mac") or "").upper() != mac
                ]
                mb_list.append(
                    {
                        "mac": mac,
                        "did": f"ble_{mac.replace(':', '').lower()}",
                        "name": name,
                        "beaconkey": bkey,
                    }
                )
                return self.async_create_entry(title="", data={**cur, CONF_MIBEACON_DEVICES: mb_list})
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_mibeacon"

        schema = vol.Schema(
            {
                vol.Required("mac", default=nearby[0]["mac"] if nearby else ""): str,
                vol.Optional("device_name", default=""): str,
                vol.Optional("beaconkey", default=""): str,
            }
        )
        return self.async_show_form(
            step_id="add_mibeacon",
            data_schema=schema,
            errors=errors,
            description_placeholders={"nearby_mibeacon": nearby_text},
        )

    async def async_step_update_keys(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        if user_input is not None:
            try:
                raw_json = str(user_input.get(CONF_IMPORT_JSON) or "").strip()
                nk = str(user_input.get(CONF_NET_KEY) or "").strip()
                ak = str(user_input.get(CONF_APP_KEY) or "").strip()
                iv = int(user_input.get(CONF_IV_INDEX, cur.get(CONF_IV_INDEX, 0)))
                uni = int(user_input.get(CONF_UNICAST_ADDRESS, cur.get(CONF_UNICAST_ADDRESS, 1)))
                updated = dict(cur)

                if raw_json:
                    parsed = _parse_json_bundle(raw_json)
                    if "net_key" in parsed:
                        updated[CONF_NET_KEY] = parsed["net_key"]
                    if "app_key" in parsed:
                        updated[CONF_APP_KEY] = parsed["app_key"]
                    if "iv_index" in parsed:
                        updated[CONF_IV_INDEX] = int(parsed["iv_index"])
                    if "unicast_address" in parsed:
                        updated[CONF_UNICAST_ADDRESS] = int(parsed["unicast_address"])
                    if "devices" in parsed:
                        by_did = {
                            d["did"]: d
                            for d in updated.get(CONF_DEVICES, [])
                            if isinstance(d, dict) and d.get("did")
                        }
                        for d in parsed["devices"]:
                            by_did[d["did"]] = d
                        updated[CONF_DEVICES] = list(by_did.values())
                    if "mibeacon" in parsed:
                        updated[CONF_MIBEACON_DEVICES] = parsed["mibeacon"]
                else:
                    if nk:
                        updated[CONF_NET_KEY] = _parse_hex32(nk)
                    if ak:
                        updated[CONF_APP_KEY] = _parse_hex32(ak)
                    updated[CONF_IV_INDEX] = iv
                    updated[CONF_UNICAST_ADDRESS] = _parse_unicast(uni)
                return self.async_create_entry(title="", data=updated)
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_keys"

        schema = vol.Schema(
            {
                vol.Optional(CONF_NET_KEY, default=""): str,
                vol.Optional(CONF_APP_KEY, default=""): str,
                vol.Optional(CONF_IV_INDEX, default=int(cur.get(CONF_IV_INDEX, 0))): int,
                vol.Optional(CONF_UNICAST_ADDRESS, default=int(cur.get(CONF_UNICAST_ADDRESS, 1))): int,
                vol.Optional(CONF_IMPORT_JSON, default=""): str,
            }
        )
        return self.async_show_form(step_id="update_keys", data_schema=schema, errors=errors)
