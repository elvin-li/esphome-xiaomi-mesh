"""SIG Mesh PB-GATT provisioning, device CRUD, switch learning, and dual-path self-heal mixin."""
from __future__ import annotations

def _load_split_part(_part: str, _g: dict) -> None:
    import pathlib as _pl
    _base = _pl.Path(_g.get("__xiaomi_mesh_dir__") or _g["__file__"]).resolve()
    if _base.is_file():
        _base = _base.parent
    _p = _base / f"{_part}.py"
    _prev = _g.get("__load_split_active__")
    _g["__load_split_active__"] = True
    try:
        exec(compile(_p.read_bytes(), str(_p), "exec"), _g)
    finally:
        if _prev is None:
            _g.pop("__load_split_active__", None)
        else:
            _g["__load_split_active__"] = _prev


import asyncio
import contextlib
import logging
import sys
import time
from collections.abc import Mapping, Sequence
from typing import Any

import bleak_retry_connector
from bleak_retry_connector import BleakClientWithServiceCache as _BleakClientCls
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr

from ..const import (
    CONF_DEVICES,
    CONF_MIBEACON_DEVICES,
    DOMAIN,
)
from ..esphome._esphome_api import finish_cleanup
from ..mesh import (
    GATT_PROV_DATA_IN_UUID,
    GATT_PROV_DATA_OUT_UUID,
    PENDING_WATCHDOG_INTERVAL_S,
    PROXY_MSG_PROV,
    WATCHDOG_INTERVAL_S,
    MeshDevice,
    PbGattProvisioner,
    ProvisioningError,
    build_restore_writes,
    configure_provisioned_node,
    find_default_power_on_prop,
    find_switch_flex_prop,
    frame_prov_pdu,
    is_placeholder_beaconkey,
    make_prov_sar_assembler,
    sar_encode,
    update_device_restore_prefs,
    validate_device_unicast_span,
)
from ..mesh._mesh_crypto import is_group_address, normalize_mac, parse_mesh_address
from ._bundle import HEX24_OR_32_RE, VALID_CATEGORIES, _norm_split_names
from ._entity_base import strip_device_identifiers_from_config, update_config_entry_data

_LOGGER = logging.getLogger(__name__)
_GATT_WRITE_TIMEOUT_S = 6.0
_DISCONNECT_TIMEOUT_S = 4.0


_load_split_part('__coord_provisioning_coordinatorprovisionings_1_1', globals())
_load_split_part('__coord_provisioning_coordinatorprovisionings_2_2', globals())
class CoordinatorProvisioningSelfHealMixin(_CoordinatorProvisioningSelfHealMixinSplitMixin1, _CoordinatorProvisioningSelfHealMixinSplitMixin2):
    """Domain mixin for device lifecycle CRUD, PB-GATT provisioning, and reset self-healing."""
