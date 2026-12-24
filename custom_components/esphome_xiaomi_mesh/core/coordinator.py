"""Home Assistant Bluetooth & Direct ESPHome Coordinator for Xiaomi BLE Mesh 1.0/2.0 & MiBeacon.

Supports BOTH Home Assistant's built-in `bluetooth` integration (ESPHome proxies
paired into HA + local adapters) AND direct ESPHome Native API (`:6053`) connections
with LAN mDNS (`_esphomelib._tcp.local.`) fallback when HA Bluetooth is disabled
or lacks active scanners.

Key runtime behaviors:
  - Refreshes `async_discovered_service_info` on startup and while disconnected so
    static `0x1828` GATT Proxy Service Data stays fresh without polling while connected.
  - Registers bounded per-MAC `async_register_advertisement_callback` listeners so
    repeated `0x2A` Mesh packets and static `0x1828` beacons bypass change-only filters.
  - Deduplicates MiBeacon frames before AES-CCM decryption with cached binary keys,
    reboot-safe counter reset, and unencrypted spoof rejection.
  - Routes entity updates through targeted per-`did` / per-`mac` listeners and
    coalesces rapid per-device property writes.
  - Persists SEQ, IV Index, auto-discovered devices, learned MIoT/SIG channel rules,
    and user-deleted (`suppressed_dids`) exclusions in Home Assistant's JSON `Store`.
"""
from __future__ import annotations

from ._split_loader import load_split_part as _load_split_part


import asyncio
import collections
import contextlib
import hashlib
import json  # noqa: F401
import logging
import math
import re  # noqa: F401
import time
import zlib
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeAlias

import bleak_retry_connector

from bleak_retry_connector import BleakClientWithServiceCache as _BleakClientCls

try:
    from homeassistant.components import bluetooth
except ImportError:  # pragma: no cover - optional when HA bluetooth disabled
    bluetooth = None  # type: ignore[assignment]

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store

try:
    from homeassistant.helpers import area_registry as ar
except ImportError:  # minimal stubbed test runners without area_registry
    ar = None  # type: ignore[assignment]

try:
    from homeassistant.helpers import issue_registry as ir
except ImportError:  # minimal stubbed test runners without issue_registry
    ir = None  # type: ignore[assignment]

from ..const import (
    CONF_APP_KEY,
    CONF_AUTO_ASSIGN_ROOM,
    CONF_AUTO_DISCOVER,
    CONF_AUTO_DISCOVER_BLE,
    CONF_AUTO_SELF_HEAL,
    CONF_COMMAND_RETRIES,
    CONF_COMMAND_VERIFY,
    CONF_DEVICES,
    CONF_IV_INDEX,
    CONF_MESH_GATEWAYS,
    CONF_MIBEACON_DEVICES,
    CONF_NET_KEY,
    CONF_PROXIES,
    CONF_SEQ,
    CONF_UNICAST_ADDRESS,
    DOMAIN,
)
from ..esphome import (
    ActiveGattSession,
    EspHomeProxyPool,
    ProxyConfig,
    discover_esphome_mdns,
)
from ..esphome._esphome_api import finish_cleanup
from ..esphome._esphome_pool import ConnectionBackoff, proxy_seeds_within_epsilon, put_lru  # noqa: F401
from ..mesh import (  # noqa: F401
    PENDING_WATCHDOG_INTERVAL_S,
    WATCHDOG_INTERVAL_S,
    GATT_PROV_DATA_IN_UUID,
    GATT_PROV_DATA_OUT_UUID,
    GATT_PROXY_DATA_IN_UUID,
    GATT_PROXY_DATA_OUT_UUID,
    PASSIVE_BLE_UUID_META,
    PROXY_MSG_NETWORK,
    PROXY_MSG_PROV,
    HealthMonitorConfig,
    LifeguardObserver,
    MeshDevice,
    MeshEngine,
    MeshHealthTracker,
    MeshProbeScheduler,
    MeshSelfHealCoordinator,
    MeshSpecRule,
    MiotSpecRegistry,
    PbGattProvisioner,
    PeerRoomSample,
    PowerSource,
    ProbeCommand,
    ProbeOutcome,
    ProvisioningError,
    ProxySarAssembler,
    TrafficSource,
    build_restore_writes,
    canonicalize_room_name,
    classify_power_source,
    configure_provisioned_node,
    decode_mibeacon_eid,
    decrypt_mibeacon,
    find_default_power_on_prop,
    find_device_routing_conflicts,
    find_switch_flex_prop,
    frame_prov_pdu,
    infer_nearest_room,
    infer_proxy_room_from_peers,
    is_placeholder_beaconkey,
    is_sleepy_mesh_device,
    make_prov_sar_assembler,
    maybe_update_restore_prefs,
    normalize_gateway_list,
    normalize_proxy_key,
    normalize_room_key,
    parse_mibeacon,
    parse_mibeacon_objects,
    redact_gateway_list,
    sar_encode,
    update_device_restore_prefs,
    validate_device_unicast_span,
)
from ..mesh._mesh_crypto import (  # noqa: F401
    PROXY_FILTER_BLACKLIST,
    AsyncCommandVerifier,
    PendingCommandVerify,
    is_group_address,
    normalize_mac,
    normalize_single_light_sig_rules,
    parse_mesh_address,
)
from ..mesh._mibeacon import (
    MiBeaconCounterTracker,
    ParsedBleAdv,
    _has_relevant_ble_ad,
    decode_multi_brand_passive_adv,
    extract_mibeacon_frame_counter,
    parse_mesh_raw_ad,
)
from ..mesh._miot_spec import query_props_for_device
from ._bundle import (  # noqa: F401
    HEX24_OR_32_RE,
    VALID_CATEGORIES,
    _norm_split_names,
    compute_controller_unique_id,
    resolve_ha_esphome_noise_psk,
    sanitize_legacy_provisioner_devices,
)
from ._entity_base import strip_device_identifiers_from_config, update_config_entry_data  # noqa: F401
from ._native_loader import load_native
from ._coord_cluster_health import CoordinatorClusterHealthMixin
from ._coord_persistence import (  # noqa: F401
    CoordinatorPersistenceMixin,
    _restore_learned_rules,
    _serialize_learned_rules,
    runtime_store_key,
)
from ._coord_provisioning import CoordinatorProvisioningSelfHealMixin
from ._coord_rooms import CoordinatorRoomProximityMixin
from ._seq_store import MeshSeqJournal

XiaomiMeshConfigEntry: TypeAlias = ConfigEntry["XiaomiMeshCoordinator"]

_LOGGER = logging.getLogger(__name__)
_SEQ_STARTUP_STRIDE = 64
_SEQ_BLOCK_RESERVE = 4096
_MAX_ADV_MAC_WATCHES = 128
_MAX_AUTO_MIBEACON = 64
_MAX_PROXY_CANDIDATES = 256
_MAX_BACKOFF_ENTRIES = 256
_MAX_PROXIES_PER_DEV = 32
_PROXY_CAND_TTL_S = 60.0
_GATT_WRITE_TIMEOUT_S = 6.0
_DISCONNECT_TIMEOUT_S = 4.0
RUNTIME_STORE_VERSION = 1

_UUID_1828 = "00001828-0000-1000-8000-00805f9b34fb"
_UUID_1827 = "00001827-0000-1000-8000-00805f9b34fb"
_UUID_FE95 = "0000fe95-0000-1000-8000-00805f9b34fb"
_PASSIVE_BLE_SHORT_KEYS = (
    "fe95",
    "1828",
    "1827",
    *(short for _full, short, _uid16 in PASSIVE_BLE_UUID_META),
)
_PASSIVE_BLE_EXACT_KEYS: frozenset[str] = frozenset(
    {
        _UUID_1828,
        _UUID_1827,
        _UUID_FE95,
        *_PASSIVE_BLE_SHORT_KEYS,
        *(full for full, _short, _uid16 in PASSIVE_BLE_UUID_META),
    }
)
_PASSIVE_SVC_UUID_TO_UID16: dict[str, int] = {}
for _full, _short, _uid16 in PASSIVE_BLE_UUID_META:
    _PASSIVE_SVC_UUID_TO_UID16[_full] = _uid16
    _PASSIVE_SVC_UUID_TO_UID16[_short] = _uid16
_MESH_PROV_SERVICE_UUIDS: frozenset[str] = frozenset({_UUID_1828, "1828", _UUID_1827, "1827"})
_SIG_FULL_DECODE_MIN_PDU_LEN: dict[str, int] = {
    "sig": 23,
    "lightness_status": 25,
    "ctl_status": 29,
    "ctl_temp_status": 29,
}



def _normalize_svc_data(raw_map: dict[Any, Any] | None) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    if not raw_map:
        return out
    for k, v in raw_map.items():
        if v is None:
            continue
        ks = str(k).strip().lower()
        out[ks] = bytes(v)
    return out


def _get_svc_bytes(svc_data: dict[str, bytes], full_uuid: str, short_hex: str) -> bytes:
    if full_uuid in svc_data:
        return svc_data[full_uuid]
    if short_hex in svc_data:
        return svc_data[short_hex]
    pref = f"0000{short_hex}-"
    for k, v in svc_data.items():
        if k.startswith(pref):
            return v
    return b""



def _parse_proxy_configs(raw_list: Any) -> list[ProxyConfig]:
    out: list[ProxyConfig] = []
    if not isinstance(raw_list, list):
        return out
    seen_keys: set[str] = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        host = str(item.get("host") or "").strip()
        if not host:
            continue
        try:
            port = int(item.get("port") or 6053)
        except (ValueError, TypeError):
            port = 6053
        if not (1 <= port <= 65535):
            port = 6053
        cfg = ProxyConfig(
            host=host,
            port=port,
            noise_psk=str(item.get("noise_psk") or "").strip(),
            name=str(item.get("name") or host).strip(),
            enabled=bool(item.get("enabled", True)),
            room=str(item.get("room") or "").strip(),
        )
        if cfg.key not in seen_keys:
            seen_keys.add(cfg.key)
            out.append(cfg)
    return out


_load_split_part('_coordinator_xiaomimeshcoordinator_1_1', globals())
_load_split_part('_coordinator_xiaomimeshcoordinator_2_2', globals())
_load_split_part('_coordinator_xiaomimeshcoordinator_3_3', globals())
_load_split_part('_coordinator_xiaomimeshcoordinator_4_4', globals())
_load_split_part('_coordinator_xiaomimeshcoordinator_5_5', globals())
_load_split_part('_coordinator_xiaomimeshcoordinator_6_6', globals())
class XiaomiMeshCoordinator(_XiaomiMeshCoordinatorSplitMixin1, _XiaomiMeshCoordinatorSplitMixin2, _XiaomiMeshCoordinatorSplitMixin3, _XiaomiMeshCoordinatorSplitMixin4, _XiaomiMeshCoordinatorSplitMixin5, _XiaomiMeshCoordinatorSplitMixin6, CoordinatorPersistenceMixin,
    CoordinatorRoomProximityMixin,
    CoordinatorClusterHealthMixin,
    CoordinatorProvisioningSelfHealMixin,):
    """Bridges HA Bluetooth + optional direct ESPHome `:6053` proxies with `MeshEngine`."""
    def __init__(self, hass: HomeAssistant, entry: XiaomiMeshConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.mesh = MeshEngine()
        self.runtime = load_native().MeshRuntime(2048)
        self._rust_gatt_proxies: set[str] = set()
        self._rust_synced_net_cfg: tuple[bytes, bytes, int, int] | None = None
        self._rust_synced_seq_ceiling: int = 0
        self._rust_synced_mesh_devs: dict[str, tuple[Any, ...]] = {}
        self._rust_synced_mb_keys: dict[str, tuple[bytes, str]] = {}
        self.spec_registry = MiotSpecRegistry()
        store_key = runtime_store_key(entry.entry_id)
        self._store: Store[dict[str, Any]] = Store(
            hass, RUNTIME_STORE_VERSION, store_key
        )
        self._seq_journal = MeshSeqJournal(hass, store_key)
        self._runtime_save_timer: asyncio.TimerHandle | None = None
        self._runtime_save_task: asyncio.Task | None = None
        self._runtime_save_lock: asyncio.Lock | None = None
        self._runtime_save_fsync: bool = False
        # Targeted listener fan-out: global listeners + discovery/hub listeners + per-did + per-mac buckets
        self._listeners: list[Callable[[], None]] = []
        self._discovery_listeners: list[Callable[[], None]] = []
        self._did_listeners: dict[str, list[Callable[[], None]]] = {}
        self._mac_listeners: dict[str, list[Callable[[], None]]] = {}
        self._mibeacon_action_listeners: dict[str, list[Callable[[str], None]]] = {}
        self._event_listeners: dict[str, list[Callable[[str, int, int, dict], None]]] = {}
        self._unsub_bt: Callable[[], None] | None = None
        self._adv_mac_unsubs: collections.OrderedDict[str, Callable[[], None]] = (
            collections.OrderedDict()
        )
        self._last_watched_info: collections.OrderedDict[str, tuple[int, Any]] = (
            collections.OrderedDict()
        )
        self._gatt_task: asyncio.Task | None = None
        self._sync_task: asyncio.Task | None = None
        self._mdns_task: asyncio.Task | None = None
        self._spec_task: asyncio.Task | None = None
        self._trim_task: asyncio.Task | None = None
        self._room_assign_task: asyncio.Task | None = None
        self._bg_tasks: set[asyncio.Task] = set()
        self._gatt_wake: asyncio.Event | None = None
        self._client = None
        self._tx_lock = asyncio.Lock()
        self._gatt_conn_lock = asyncio.Lock()
        self._prov_lock = asyncio.Lock()
        self._stop_lock = asyncio.Lock()
        self._write_locks: dict[str, asyncio.Lock] = {}
        self._coalesced_writes: dict[tuple[str, int, int], list[Any]] = {}
        self._provisioning = False
        self._event_waiters: list[tuple[str, int, asyncio.Future[dict]]] = []
        self._running = False
        self._suppress_reload = False

        # Candidate 0x1828 proxy nodes from HA Bluetooth: mac -> (ble_device, rssi, last_seen)
        self._proxy_candidates: dict[str, tuple[object, int, float]] = {}
        self._proxy_connectable: dict[str, bool] = {}
        self._nearby_proxies: collections.OrderedDict[str, tuple[bytes, int, float, object, bool]] = (
            collections.OrderedDict()
        )
        self._cand_backoff: dict[str, tuple[int, float]] = {}  # mac -> (fails, retry_after)
        self._src_best_ttl: collections.OrderedDict[int, tuple[int, str, float]] = (
            collections.OrderedDict()
        )  # src -> (ttl, mac, last_seen)
        self.active_proxy_mac: str = ""
        self.active_proxy_source: str = ""
        self._ha_gatt_connected_at: float = 0.0
        self._ha_gatt_rssi: int = -75
        self._ha_gatt_last_tx_at: float = 0.0

        # Discovery / suppression controls
        self.auto_discover: bool = True
        self.auto_assign_room: bool = True
        self.auto_discover_ble: bool = False
        self.suppressed_dids: set[str] = set()
        self.suppressed_mibeacon_macs: set[str] = set()
        self._auto_mibeacon_macs: set[str] = set()
        self._ha_source_rssi: collections.OrderedDict[str, dict[str, float]] = collections.OrderedDict()
        self._ha_adv_health: dict[str, dict[str, float]] = {}
        self._ha_adv_affinity: collections.OrderedDict[str, tuple[str, float, float]] = collections.OrderedDict()
        self._ha_adv_primary: str = ""
        self._ha_adv_secondary: str = ""
        self._ha_adv_epoch: int = 0
        self._ha_adv_elected_at: float = 0.0
        self._ha_adv_summary_svcs: tuple[str, ...] = ()
        self._ha_adv_summary_ts: float = 0.0
        self._last_tx_meta: collections.OrderedDict[str, tuple[float, str, str]] = collections.OrderedDict()
        self.avg_ack_ms: float | None = None
        self._last_saved_proxy_seeds: dict[str, dict[str, float]] | None = None
        self._last_saved_runtime_digest: bytes | None = None
        self._proxy_configs: list[ProxyConfig] = []

        # Post-command ACK verification, retry & fallback GET state sync
        self.command_verify: bool = True
        self.command_retries: int = 2
        self._cmd_verify_wait_s: float = 0.85
        self._cmd_verify_get_wait_s: float = 1.2
        self._cmd_verifier = AsyncCommandVerifier()
        self._cmd_verify_stats = self._cmd_verifier.stats

        # Live nearby discovery & diagnostics (for sensor attributes + OptionsFlow UI)
        self.nearby_mismatched_network_ids: set[str] = set()
        self.nearby_unprov_sig: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self.nearby_unprov_xiaomi: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self.nearby_mibeacon: collections.OrderedDict[str, dict] = collections.OrderedDict()

        # MiBeacon keys (cached decoded bytes), reboot-safe replay tracker, and state map
        self._mibeacon_keys: dict[str, dict] = {}
        self._mibeacon_key_bytes: dict[str, bytes] = {}
        self._mibeacon_placeholder_macs: set[str] = set()
        self._mibeacon_counters = MiBeaconCounterTracker(max_entries=512)
        self._mibeacon_last_cnt: collections.OrderedDict[str, int] = collections.OrderedDict()
        self.mibeacon_states: collections.OrderedDict[str, dict[str, object]] = (
            collections.OrderedDict()
        )
        self.mibeacon_seen_keys: dict[str, set[str]] = {}
        self._mibeacon_unhandled_eids: collections.OrderedDict[str, dict[str, str]] = (
            collections.OrderedDict()
        )
        self._mibeacon_dynamic_migrated: bool = False

        self._scope_fingerprint: str = ""
        self._persisted_seq: int = 1
        self._reserved_seq: int = 1
        self._persisted_iv: int = 0
        self._runtime_dirty: bool = False
        self._pending_store_flush: bool = False
        self._unreachable_dids: set[str] = set()
        self._restoring_dids: set[str] = set()
        self._health_monitor_enabled: bool = True
        self._health_tracker = MeshHealthTracker(HealthMonitorConfig())
        self._lifeguard = LifeguardObserver()
        self._active_health_controls: int = 0
        self._last_health_adv_ts: dict[str, float] = {}
        self._probe_scheduler = MeshProbeScheduler(
            self._health_tracker,
            self._probe_health_device,
            on_offline=self._on_health_offline,
            on_online=self._on_health_online,
            is_control_busy=lambda: self._active_health_controls > 0,
            is_gateway_connected=lambda: bool(self.pool.connected_proxy_keys or self.has_adv_tx_ready),
            is_tx_ready=lambda: bool(self.pool.has_active_gatt or self.has_adv_tx_ready or self._has_ha_bleak_gatt()),
            observer=self._lifeguard,
        )
        self.last_gatt_error: str = ""
        self._active_repair_issues: set[str] = set()
        self._device_split_names: dict[str, dict[str, str]] = {}
        self.auto_self_heal: bool = True
        self._mesh_gateways: list[dict[str, Any]] = []
        self._entry_pri_map: dict[str, int] = {}
        self.self_healer = MeshSelfHealCoordinator()
        self._self_heal_run_lock = asyncio.Lock()
        self._self_heal_task: asyncio.Task | None = None
        self._self_heal_watchdog_task: asyncio.Task | None = None
        self._restore_tasks: set[asyncio.Task] = set()

        self.pool = EspHomeProxyPool(
            self.mesh,
            on_mesh_event=self._handle_pool_mesh_event,
            on_mibeacon_adv=self._handle_pool_mibeacon,
            on_gatt_connected=self._handle_pool_gatt_connected,
            on_gatt_disconnected=self._handle_pool_gatt_disconnected,
            external_gatt_active=self._has_ha_bleak_gatt,
        )

        self._load_config()
    @callback
    def async_add_listener(
        self,
        update_callback: Callable[[], None],
        *,
        did: str | None = None,
        mac: str | None = None,
    ) -> Callable[[], None]:
        """Register an entity update callback, optionally scoped to one Mesh `did` or MiBeacon `mac`."""
        if did is not None:
            bucket = self._did_listeners.setdefault(did, [])
            bucket.append(update_callback)

            def _remove_did() -> None:
                lst = self._did_listeners.get(did)
                if lst is not None and update_callback in lst:
                    lst.remove(update_callback)
                    if not lst:
                        self._did_listeners.pop(did, None)

            return _remove_did

        if mac is not None:
            norm_mac = mac.strip().upper()
            bucket = self._mac_listeners.setdefault(norm_mac, [])
            bucket.append(update_callback)

            def _remove_mac() -> None:
                lst = self._mac_listeners.get(norm_mac)
                if lst is not None and update_callback in lst:
                    lst.remove(update_callback)
                    if not lst:
                        self._mac_listeners.pop(norm_mac, None)

            return _remove_mac

        self._listeners.append(update_callback)

        def _remove_global() -> None:
            if update_callback in self._listeners:
                self._listeners.remove(update_callback)

        return _remove_global
    add_listener = async_add_listener

