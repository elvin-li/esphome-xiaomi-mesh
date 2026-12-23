"""Unified single-process daemon tying ESPHome proxies, Mesh engine, PB-GATT provisioner, MiBeacon, MQTT & Web UI."""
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
import json
import logging
import os
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .mi_cloud import MiCloudQrManager

from . import __version__
from .ble_bleak import LocalBleakBackend, has_bleak
from .esphome_pool import (
    ActiveGattSession,
    EspHomeProxyPool,
    ProxyConfig,
    discover_esphome_mdns,
    proxy_seeds_within_epsilon,
    put_lru,
)
from .ha_mqtt import (
    HaMqttBridge,
    climate_specs_for_dev,
    curtain_specs_for_dev,
    default_curtain_spec,
    light_ranges,
    light_specs_for_dev,
)
from .key_store import (
    KeyStore,
    _clamp_ele_num,
    _norm_category,
    _norm_proto,
    atomic_write_json,
    normalize_mac,
    parse_address,
)
from .mesh_crypto import (
    AsyncCommandVerifier,
    MeshDevice,
    MeshEngine,
    PendingCommandVerify,
    is_group_address,
    normalize_single_light_sig_rules,
)
from .mesh_provisioner import ProvisioningError, configure_provisioned_node
from .mesh_self_heal import (
    PENDING_WATCHDOG_INTERVAL_S,
    WATCHDOG_INTERVAL_S,
    MeshSelfHealCoordinator,
    build_restore_writes,
    find_default_power_on_prop,
    find_switch_flex_prop,
    maybe_update_restore_prefs,
    redact_gateway_list,
    update_device_restore_prefs,
)
from .mibeacon import (
    MiBeaconCounterTracker,
    ParsedBleAdv,
    decode_mibeacon_payload,
    decode_multi_brand_passive_adv,
    decrypt_mibeacon,
    extract_mibeacon_frame_counter,
    is_placeholder_beaconkey,
    parse_mibeacon,
    parse_mibeacon_objects,
)
from .miot_spec import MiotSpecRegistry, is_sleepy_mesh_device, query_props_for_device
from .proximity_room import (
    PeerRoomSample,
    canonicalize_room_name,
    infer_nearest_room,
    infer_proxy_room_from_peers,
)
from .web_ui import create_web_server, start_web_thread

_LOGGER = logging.getLogger(__name__)
_SEQ_STARTUP_STRIDE = 64
_SEQ_BLOCK_RESERVE = 4096
_MISSING = object()


def _etag_matches(header_val: str, etag: str) -> bool:
    if not header_val:
        return False
    norm = etag.removeprefix("W/").strip()
    for part in header_val.split(","):
        tok = part.strip()
        if tok == "*" or tok == etag or tok.removeprefix("W/").strip() == norm:
            return True
    return False


def _merge_nearby_lists(base: list[dict], extra: list[dict]) -> list[dict]:
    """Merge proxy/local BLE nearby discovery lists by MAC, keeping stronger RSSI."""
    if not extra:
        return base
    by_mac: dict[str, dict] = {}
    for item in base:
        mac = str(item.get("mac") or "")
        if mac:
            by_mac[mac] = dict(item)
    for item in extra:
        mac = str(item.get("mac") or "")
        if not mac:
            continue
        cur = by_mac.get(mac)
        if cur is None or int(item.get("rssi", -127)) > int(cur.get("rssi", -127)):
            by_mac[mac] = dict(item)
    merged = list(by_mac.values())
    merged.sort(key=lambda x: int(x.get("rssi", -127)), reverse=True)
    return merged


_load_split_part('_app_bridgeapp_1_1', globals())
_load_split_part('_app_bridgeapp_2_2', globals())
_load_split_part('_app_bridgeapp_3_3', globals())
_load_split_part('_app_bridgeapp_4_4', globals())
_load_split_part('_app_bridgeapp_5_5', globals())
_load_split_part('_app_bridgeapp_6_6', globals())
_load_split_part('_app_bridgeapp_7_7', globals())
class BridgeApp(_BridgeAppSplitMixin1, _BridgeAppSplitMixin2, _BridgeAppSplitMixin3, _BridgeAppSplitMixin4, _BridgeAppSplitMixin5, _BridgeAppSplitMixin6, _BridgeAppSplitMixin7):
    """Main runtime coordinator for standalone / Docker / HAOS Add-on mode."""
    def __init__(self, config_path: str | Path) -> None:
        self.store = KeyStore(config_path)
        self.mesh = MeshEngine()
        self.spec_registry = MiotSpecRegistry()
        self._spec_cache_path = Path(config_path).with_name("miot_specs_cache.json")
        self._mesh_state_path = Path(config_path).with_name("mesh_state.json")
        self.spec_registry.load_cache_file(self._spec_cache_path)
        self._loop: asyncio.AbstractEventLoop | None = None
        self.pool = EspHomeProxyPool(
            self.mesh,
            on_mesh_event=self._on_mesh_event,
            on_mibeacon_adv=self._on_mibeacon_adv,
            on_gatt_connected=self._on_gatt_connected,
        )
        self.self_healer = MeshSelfHealCoordinator()
        self._loaded_reset_pending_dids: set[str] = set()
        self._last_saved_mesh_state_digest: bytes | None = None
        self._last_saved_proxy_seeds: dict[str, dict[str, float]] | None = None
        self._load_mesh_state()
        self.local_ble: LocalBleakBackend | None = None
        self.local_ble_error: str = ""
        self._cloud_qr: MiCloudQrManager | None = None
        self.mqtt = HaMqttBridge(
            self.store.config["mqtt"],
            on_mesh_command=self._on_mqtt_command,
            on_connect=self._on_mqtt_connect,
        )
        self._web_server = None
        self._recent_events: collections.deque[dict] = collections.deque(maxlen=80)
        self._mb_counter = MiBeaconCounterTracker(max_entries=512)
        self._mb_readings: collections.OrderedDict[str, dict[str, object]] = collections.OrderedDict()
        self._mb_meta: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._last_net_id: bytes = b""
        self._persisted_seq: int = int(self.store.config["mesh"].get("seq", 1))
        self._reserved_seq: int = 0
        self._persisted_iv: int = int(self.store.config["mesh"].get("iv_index", 0))
        self._last_persist_ts: float = 0.0
        self._last_meta_save_ts: float = 0.0
        self._sync_task: asyncio.Task | None = None
        self._spec_task: asyncio.Task | None = None
        self._self_heal_task: asyncio.Task | None = None
        self._self_heal_watchdog_task: asyncio.Task | None = None
        self._restore_tasks: set[asyncio.Task] = set()
        self._trim_handle: asyncio.TimerHandle | None = None
        self._sse_lock = threading.Lock()
        self._sse_subs: set[queue.Queue[tuple[str, dict[str, Any]] | None]] = set()
        self._stopping: bool = False
        self._learn_until: float = 0.0
        self._learn_target_did: str = ""
        self._learn_hits: collections.deque[dict] = collections.deque(maxlen=200)
        self._rev: int = 1
        self._event_seq: int = 0
        self._status_cache: tuple[tuple, str, bytes] | None = None
        self._cmd_verify_enabled: bool = True
        self._cmd_verify_retries: int = 2
        self._cmd_verify_wait_s: float = 0.85
        self._cmd_verify_get_wait_s: float = 1.2
        self._cmd_verifier = AsyncCommandVerifier()
        self._cmd_verify_stats = self._cmd_verifier.stats
        self._unreachable_dids: set[str] = set()
        self._restoring_dids: set[str] = set()
        self._self_heal_run_lock = asyncio.Lock()
        self._last_tx_meta: collections.OrderedDict[str, tuple[float, str, str]] = collections.OrderedDict()

        # Crash-safe startup SEQ stride bump so an abrupt reboot never triggers SIG Mesh replay drops
        if self.store.config["mesh"].get("net_key") and self.store.config["mesh"].get("app_key"):
            confirmed_seq = self.store.advance_seq_stride(_SEQ_STARTUP_STRIDE)
            self._persisted_seq = confirmed_seq
            self._persisted_iv = int(self.store.config["mesh"].get("iv_index", 0))

        self.reload_mesh_config()
