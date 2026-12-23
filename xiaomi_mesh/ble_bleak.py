"""Optional local BlueZ / CoreBluetooth adapter backend via `bleak`.

Allows users with a local USB Bluetooth dongle, Raspberry Pi, or macOS host
to scan `0xFE95` / `0x1828` and connect to a Xiaomi Mesh GATT Proxy (`0x1828`)
directly — either standalone without ESP32s or alongside ESPHome proxies.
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
import contextlib
import functools
import logging
import re
import sys
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from .esphome_api import finish_cleanup
from .esphome_pool import ConnectionBackoff, put_lru
from .mesh_crypto import (
    GATT_PROV_DATA_IN_UUID,
    GATT_PROV_DATA_OUT_UUID,
    GATT_PROXY_DATA_IN_UUID,
    GATT_PROXY_DATA_OUT_UUID,
    PROXY_MSG_NETWORK,
    PROXY_MSG_PROV,
    MeshEngine,
    ProxySarAssembler,
    normalize_mac,
    sar_encode,
)
from .mesh_provisioner import (
    PbGattProvisioner,
    ProvisioningError,
    ProvisioningResult,
    frame_prov_pdu,
    make_prov_sar_assembler,
)
from .mibeacon import ParsedBleAdv, mac_int_to_str, parse_mibeacon

_LOGGER = logging.getLogger(__name__)
_CANDIDATE_TTL_S = 45.0
_NEARBY_TTL_S = 120.0
_MAX_BACKOFF_ENTRIES = 256
_MAX_NEARBY_ENTRIES = 64
_SEEN_DEVICES_MAX = 256
_UUID_META_TTL_S = 60.0
_CB_SEEN_TRIM_CADENCE = 100
_GATT_WRITE_TIMEOUT_S = 6.0
_DISCONNECT_TIMEOUT_S = 4.0
_EMPTY_BYTES_MAP: dict[int, bytes] = {}
_MAC_STR_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")

_MACOS_ARP_CHECKED = False
_MACOS_ARP_FN = None
_CB_UUIDS_CHECKED = False
_CB_SD_UUIDS: tuple[object, ...] | None = None
_CB_MESH_UUIDS: tuple[object, object] | None = None
_CB_SCAN_UUID16_MAP = {
    "0000fe95": 0xFE95,
    "0000fcd2": 0xFCD2,
    "0000fdcd": 0xFDCD,
    "0000181a": 0x181A,
    "0000181b": 0x181B,
    "0000181c": 0x181C,
    "0000181d": 0x181D,
    "0000181e": 0x181E,
    "0000fd3d": 0xFD3D,
    "0000fd50": 0xFD50,
    "00001828": 0x1828,
    "00001827": 0x1827,
}


@functools.lru_cache(maxsize=128)
def _parse_mibeacon_cached(raw: bytes, fallback_mac: str):
    return parse_mibeacon(raw, fallback_mac=fallback_mac)


def _macos_autorelease_pool():
    global _MACOS_ARP_CHECKED, _MACOS_ARP_FN
    if sys.platform != "darwin":
        return None
    if not _MACOS_ARP_CHECKED:
        _MACOS_ARP_CHECKED = True
        try:
            import objc  # type: ignore[import-not-found]

            _MACOS_ARP_FN = getattr(objc, "autorelease_pool", None)
        except Exception:
            _MACOS_ARP_FN = None
    return _MACOS_ARP_FN


def _install_macos_autorelease_loop(loop: asyncio.AbstractEventLoop) -> bool:
    """Drain PyObjC's thread-local @autoreleasepool on every asyncio loop turn on macOS."""
    arp = _macos_autorelease_pool()
    run_once = getattr(loop, "_run_once", None)
    if arp is None or not callable(run_once) or getattr(loop, "_exm_arp_installed", False):
        return False

    def _wrapped_run_once(_orig=run_once, _pool=arp):
        with _pool():
            return _orig()

    try:
        loop._run_once = _wrapped_run_once  # type: ignore[method-assign]
        loop._exm_arp_installed = True  # type: ignore[attr-defined]
        return True
    except Exception:
        return False


def _cb_target_uuids() -> tuple[tuple[object, ...], tuple[object, object]] | None:
    global _CB_UUIDS_CHECKED, _CB_SD_UUIDS, _CB_MESH_UUIDS
    if sys.platform != "darwin":
        return None
    if not _CB_UUIDS_CHECKED:
        _CB_UUIDS_CHECKED = True
        try:
            from CoreBluetooth import CBUUID  # type: ignore[import-not-found]

            u1828 = CBUUID.UUIDWithString_("1828")
            u1827 = CBUUID.UUIDWithString_("1827")
            _CB_MESH_UUIDS = (u1828, u1827)
            _CB_SD_UUIDS = (
                CBUUID.UUIDWithString_("FE95"),
                CBUUID.UUIDWithString_("FCD2"),
                CBUUID.UUIDWithString_("FDCD"),
                CBUUID.UUIDWithString_("181A"),
                CBUUID.UUIDWithString_("181B"),
                CBUUID.UUIDWithString_("181C"),
                CBUUID.UUIDWithString_("181D"),
                CBUUID.UUIDWithString_("181E"),
                CBUUID.UUIDWithString_("FD3D"),
                CBUUID.UUIDWithString_("FD50"),
                u1828,
                u1827,
            )
        except Exception:
            _CB_SD_UUIDS = None
            _CB_MESH_UUIDS = None
    if _CB_SD_UUIDS is None or _CB_MESH_UUIDS is None:
        return None
    return _CB_SD_UUIDS, _CB_MESH_UUIDS


def _install_cb_service_data_filter(scanner: object) -> None:
    """Drop non-telemetry/non-Mesh advertisements in O(1) and drain PyObjC autorelease pool."""
    backend = getattr(scanner, "_backend", None)
    manager = getattr(backend, "_manager", None)
    cb_map = getattr(manager, "callbacks", None)
    if not isinstance(cb_map, dict) or not cb_map:
        return
    arp = _macos_autorelease_pool()
    targets = _cb_target_uuids()
    sd_uuids, mesh_uuids = targets if targets is not None else ((), ())
    for key, orig_cb in list(cb_map.items()):
        if callable(orig_cb) and not getattr(orig_cb, "_exm_sd_filtered", False):
            if arp is not None:

                def _filtered(
                    p,
                    a,
                    r,
                    _orig=orig_cb,
                    _pool=arp,
                    _sd_uuids=sd_uuids,
                    _mesh_uuids=mesh_uuids,
                ):
                    with _pool():
                        obj_for_key = getattr(a, "objectForKey_", None)
                        if obj_for_key is not None:
                            sd = obj_for_key("kCBAdvDataServiceData")
                            su = obj_for_key("kCBAdvDataServiceUUIDs")
                            md = obj_for_key("kCBAdvDataManufacturerData")
                            matched = False
                            if sd and _sd_uuids:
                                sd_get = getattr(sd, "objectForKey_", None)
                                matched = any(sd_get(u) is not None for u in _sd_uuids) if sd_get is not None else True
                            elif sd:
                                matched = True
                            if not matched and md:
                                raw_md = None
                                with contextlib.suppress(Exception):
                                    raw_md = bytes(md)
                                if raw_md is not None and len(raw_md) >= 2 and raw_md[:2] == b"\x69\x09":
                                    matched = True
                                elif raw_md is None:
                                    # Fallback when manufacturer blob type cannot be inspected directly
                                    matched = True
                            if not matched and su and _mesh_uuids:
                                contains = getattr(su, "containsObject_", None)
                                matched = (
                                    bool(contains(_mesh_uuids[0]) or contains(_mesh_uuids[1]))
                                    if contains is not None
                                    else True
                                )
                            if not matched:
                                return
                            _orig(p, a, r)
                        elif a.get("kCBAdvDataServiceData") or a.get("kCBAdvDataServiceUUIDs") or a.get("kCBAdvDataManufacturerData"):
                            _orig(p, a, r)

            else:

                def _filtered(p, a, r, _orig=orig_cb):
                    if a.get("kCBAdvDataServiceData") or a.get("kCBAdvDataServiceUUIDs") or a.get("kCBAdvDataManufacturerData"):
                        _orig(p, a, r)

            _filtered._exm_sd_filtered = True  # type: ignore[attr-defined]
            cb_map[key] = _filtered


def _trim_seen_devices(scanner: object, *, min_len: int = _SEEN_DEVICES_MAX) -> int:
    """Clear bleak's cached `seen_devices` once it grows past `min_len`."""
    backend = getattr(scanner, "_backend", None)
    seen = getattr(backend, "seen_devices", None)
    if not isinstance(seen, dict):
        return 0
    n = len(seen)
    if n <= min_len:
        return 0
    seen.clear()
    return n


def has_bleak() -> bool:
    try:
        import bleak  # noqa: F401

        return True
    except Exception:
        return False


_load_split_part('_ble_bleak_localbleakbackend_1_1', globals())
_load_split_part('_ble_bleak_localbleakbackend_2_2', globals())
class LocalBleakBackend(_LocalBleakBackendSplitMixin1, _LocalBleakBackendSplitMixin2):
    """Optional local Bluetooth adapter scanner + GATT Proxy client using `bleak`."""
    def __init__(
        self,
        mesh_engine: MeshEngine,
        *,
        adapter: str = "",
        on_mesh_event: Callable[[dict], None] | None = None,
        on_mibeacon_adv: Callable[[str, ParsedBleAdv], None] | None = None,
        on_gatt_connected: Callable[[str, int], None] | None = None,
        has_external_gatt: Callable[[], bool] | None = None,
    ) -> None:
        self.mesh = mesh_engine
        self.adapter = adapter.strip()
        self._on_mesh_event = on_mesh_event
        self._on_mibeacon_adv = on_mibeacon_adv
        self._on_gatt_connected = on_gatt_connected
        self._has_external_gatt = has_external_gatt
        self._running = False
        self._scanner = None
        self._client = None
        self._connected_mac: str = ""
        self.last_error: str = ""
        self._candidates: OrderedDict[str, tuple[int, float]] = OrderedDict()  # mac -> (rssi, last_seen)
        self._cand_backoff: dict[str, tuple[int, float]] = {}  # mac -> (fails, retry_at)
        self._nearby_proxies: OrderedDict[str, dict] = OrderedDict()
        self._nearby_unprov_sig: OrderedDict[str, dict] = OrderedDict()
        self._nearby_unprov_xiaomi: OrderedDict[str, dict] = OrderedDict()
        self._nearby_mibeacon: OrderedDict[str, dict] = OrderedDict()
        self._uuid_to_mac: OrderedDict[str, str] = OrderedDict()
        self._uuid_meta: OrderedDict[str, tuple[str, int, float]] = OrderedDict()
        self._mac_to_connect_addr: OrderedDict[str, str] = OrderedDict()
        self._tx_lock = asyncio.Lock()
        self._prov_lock = asyncio.Lock()
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task | None = None
        self._bg_tasks: set[asyncio.Task] = set()
        self._pending_disc_tasks: set[asyncio.Task] = set()
        self._network_gen: int = 0
