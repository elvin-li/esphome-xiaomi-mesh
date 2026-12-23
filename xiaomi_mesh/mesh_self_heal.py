"""BLE Mesh switch factory-reset self-healing and pure-Python miIO LAN gateway RPC.

Detects accidentally factory-reset switches/relays, recovers them via local
PB-GATT (`0x1827`) or LAN Xiaomi BLE Mesh gateways (`miIO` UDP `:54321`),
re-binds new unicast addresses in-place without recreating entities, and
restores pre-reset Flex Mode (`凌动开关`) and default power-on state.
"""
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
import collections
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import socket
import struct
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

try:
    from ._native_loader import load_native as _load_native
    from .mesh_crypto import normalize_mac
    from .miot_spec import MiotDeviceSpec
except ImportError:  # pragma: no cover - HACS bundled copy uses `_mesh_crypto` & `_miot_spec`
    from ..core._native_loader import load_native as _load_native  # type: ignore[no-redef]
    from ._mesh_crypto import normalize_mac  # type: ignore[no-redef]
    from ._miot_spec import MiotDeviceSpec  # type: ignore[no-redef]
_load_split_part('_mesh_self_heal_part_1', globals())
_load_split_part('_mesh_self_heal_part_2', globals())


def maybe_update_restore_prefs(dev: Any, self_healer: MeshSelfHealCoordinator) -> bool:
    """Update *dev.restore_prefs* from live *last_values* when the device is healthy and not pending restore."""
    if dev is None or dev.factory_reset_pending or dev.is_group or self_healer.has_pending_restore(dev.did):
        return False
    merged = update_device_restore_prefs(
        dev.spec,
        dev.last_values,
        model=dev.model,
        prev_prefs=dev.restore_prefs,
        frozen=False,
    )
    if merged == dev.restore_prefs:
        return False
    dev.restore_prefs = merged
    return True


async def _default_async_rpc(
    ip: str,
    token: str,
    method: str,
    params: Any,
    timeout: float,
) -> dict[str, Any]:
    return await async_send_miio_rpc(ip, token, method, params, timeout=timeout)


__all__ = [
    "GATEWAY_BAD_TTL_S",
    "HEAL_MAC_COOLDOWN_S",
    "MIIO_UDP_PORT",
    "WATCHDOG_INTERVAL_S",
    "GatewayScanHit",
    "MeshSelfHealCoordinator",
    "MiioRpcError",
    "async_send_miio_rpc",
    "build_restore_writes",
    "find_default_power_on_prop",
    "find_switch_flex_prop",
    "is_ble_mesh_gateway_model",
    "is_flex_value_enabled",
    "is_unsupported_miio_error",
    "is_valid_gateway_ip",
    "is_valid_miio_token",
    "maybe_update_restore_prefs",
    "merge_gateway_lists",
    "normalize_gateway_list",
    "redact_gateway_list",
    "send_miio_rpc",
    "update_device_restore_prefs",
]
