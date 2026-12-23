"""Config flow and menu-based Options flow for ESPHome Xiaomi BLE Mesh."""
from __future__ import annotations

def _load_split_part(_part: str, _g: dict) -> None:
    import pathlib as _pl
    _base = _pl.Path(_g.get("__xiaomi_mesh_dir__") or _g["__file__"]).resolve()
    if _base.is_file():
        _base = _base.parent
    _p = (_base / "core" / f"{_part}.py") if not (_base / f"{_part}.py").is_file() else (_base / f"{_part}.py")
    _prev = _g.get("__load_split_active__")
    _g["__load_split_active__"] = True
    try:
        exec(compile(_p.read_bytes(), str(_p), "exec"), _g)
    finally:
        if _prev is None:
            _g.pop("__load_split_active__", None)
        else:
            _g["__load_split_active__"] = _prev


import logging
import time
from collections.abc import Mapping, Sequence
from functools import partial
from typing import Any

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, selector
import voluptuous as vol

from .cloud import CLOUD_REGIONS, MiCloudError, MiCloudQrManager, MiCloudQrSession
from .const import (
    CONF_APP_KEY,
    CONF_AUTO_ASSIGN_ROOM,
    CONF_AUTO_DISCOVER,
    CONF_AUTO_DISCOVER_BLE,
    CONF_AUTO_SELF_HEAL,
    CONF_COMMAND_RETRIES,
    CONF_COMMAND_VERIFY,
    CONF_DEVICES,
    CONF_IMPORT_JSON,
    CONF_IV_INDEX,
    CONF_MESH_GATEWAYS,
    CONF_MIBEACON_DEVICES,
    CONF_NET_KEY,
    CONF_PROXIES,
    CONF_SEQ,
    CONF_UNICAST_ADDRESS,
    DOMAIN,
)
from .core import XiaomiMeshConfigEntry, XiaomiMeshCoordinator
from .core._bundle import (
    HEX24_OR_32_RE as _HEX24_OR_32_RE,
    VALID_CATEGORIES as _VALID_CATEGORIES,
    VALID_PROTOS as _VALID_PROTOS,
    compute_controller_unique_id as _compute_controller_unique_id,
    fmt_unicast as _fmt_unicast,
    has_addr_conflict as _has_addr_conflict,
    is_group_address as _is_group_address,
    merge_parsed_bundle as _merge_parsed_bundle,
    merge_proxy_lists as _merge_proxy_lists,
    next_free_addr as _next_free_addr,
    normalize_mac as _normalize_mac,
    parse_bundle_dict as _parse_bundle_dict,
    parse_hex32 as _parse_hex32,
    parse_json_bundle as _parse_json_bundle,
    parse_proxy_host_port as _parse_proxy_host_port,
    parse_unicast as _parse_unicast,
    pick_rotated_controller_addr as _pick_rotated_controller_addr,
    resolve_ha_esphome_noise_psk as _resolve_ha_esphome_noise_psk,
    sanitize_legacy_provisioner_devices as _sanitize_legacy_provisioner_devices,
)
from .esphome import BOARD_PROFILES, discover_esphome_mdns, generate_esphome_adv_yaml
from .mesh import (
    find_device_routing_conflicts,
    generate_local_mesh_keys,
    is_placeholder_beaconkey,
    is_valid_gateway_ip,
    is_valid_miio_token,
    merge_gateway_lists,
    normalize_gateway_list,
)
from .mesh._mesh_crypto import k3
_load_split_part('_config_flow_part_3', globals())

__all__ = [
    "_HEX24_OR_32_RE",
    "_QR_MANAGER",
    "_VALID_CATEGORIES",
    "_VALID_PROTOS",
    "EspHomeXiaomiMeshConfigFlow",
    "EspHomeXiaomiMeshOptionsFlow",
    "_fmt_unicast",
    "_has_addr_conflict",
    "_is_group_address",
    "_merge_parsed_bundle",
    "_merge_proxy_lists",
    "_next_free_addr",
    "_normalize_mac",
    "_parse_bundle_dict",
    "_parse_hex32",
    "_parse_json_bundle",
    "_parse_proxy_host_port",
    "_parse_unicast",
    "_pick_rotated_controller_addr",
]
_load_split_part('_config_flow_part_4', globals())
_load_split_part('_config_flow_part_5', globals())


_load_split_part('_config_flow_esphomexiaomimeshoptions_1_1', globals())
_load_split_part('_config_flow_esphomexiaomimeshoptions_2_2', globals())
class EspHomeXiaomiMeshOptionsFlow(_EspHomeXiaomiMeshOptionsFlowSplitMixin1, _EspHomeXiaomiMeshOptionsFlowSplitMixin2, config_entries.OptionsFlow):
    """Menu-based OptionsFlow to add/edit/remove/provision Mesh devices, MiBeacon sensors & keys."""
    def __init__(self) -> None:
        self._qr_flow_id: str = ""
        self._qr_region: str = "cn"
        self._edit_did: str = ""
        self._learn_candidates: list[dict[str, Any]] = []
        self._generated_yaml: dict[str, Any] = {}
