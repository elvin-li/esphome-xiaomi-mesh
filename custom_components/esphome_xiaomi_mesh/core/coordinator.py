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

import asyncio
import collections
import contextlib
import hashlib
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeAlias

import bleak_retry_connector

try:
    from bleak_retry_connector import BleakClientWithServiceCache as _BleakClientCls
except ImportError:  # minimal test stubs without BleakClientWithServiceCache
    from bleak import BleakClient as _BleakClientCls  # type: ignore[assignment]

try:
    from homeassistant.components import bluetooth
except ImportError:  # pragma: no cover - optional when HA bluetooth disabled
    bluetooth = None  # type: ignore[assignment]

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store

try:
    from homeassistant.helpers import issue_registry as ir
except ImportError:  # minimal stubbed test runners without issue_registry
    ir = None  # type: ignore[assignment]

from ..const import (
    CONF_APP_KEY,
    CONF_AUTO_DISCOVER,
    CONF_COMMAND_RETRIES,
    CONF_COMMAND_VERIFY,
    CONF_DEVICES,
    CONF_IV_INDEX,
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
from ..esphome._esphome_pool import ConnectionBackoff, put_lru
from ..mesh import (
    GATT_PROV_DATA_IN_UUID,
    GATT_PROV_DATA_OUT_UUID,
    GATT_PROXY_DATA_IN_UUID,
    GATT_PROXY_DATA_OUT_UUID,
    PROXY_MSG_NETWORK,
    PROXY_MSG_PROV,
    MeshDevice,
    MeshEngine,
    MeshSpecRule,
    MiotSpecRegistry,
    PbGattProvisioner,
    ProvisioningError,
    ProxySarAssembler,
    configure_provisioned_node,
    decode_mibeacon_eid,
    decrypt_mibeacon,
    frame_prov_pdu,
    is_placeholder_beaconkey,
    make_prov_sar_assembler,
    parse_mibeacon,
    parse_mibeacon_objects,
    sar_encode,
)
from ..mesh._mesh_crypto import (
    PROXY_FILTER_BLACKLIST,
    is_group_address,
    mesh_values_match,
    normalize_mac,
    parse_mesh_address,
)
from ..mesh._mibeacon import (
    MiBeaconCounterTracker,
    _has_relevant_ble_ad,
    extract_mibeacon_frame_counter,
    parse_mesh_raw_ad,
)
from ..mesh._miot_spec import default_query_props
from ._entity_base import strip_device_identifiers_from_config, update_config_entry_data

XiaomiMeshConfigEntry: TypeAlias = ConfigEntry["XiaomiMeshCoordinator"]

_LOGGER = logging.getLogger(__name__)
_SEQ_STARTUP_STRIDE = 64
_SEQ_PERSIST_STEP = 32
_MAX_ADV_MAC_WATCHES = 128
_MAX_PROXY_CANDIDATES = 256
_MAX_BACKOFF_ENTRIES = 256
_PROXY_CAND_TTL_S = 60.0
_GATT_WRITE_TIMEOUT_S = 6.0
_DISCONNECT_TIMEOUT_S = 4.0
RUNTIME_STORE_VERSION = 1

_UUID_1828 = "00001828-0000-1000-8000-00805f9b34fb"
_UUID_1827 = "00001827-0000-1000-8000-00805f9b34fb"
_UUID_FE95 = "0000fe95-0000-1000-8000-00805f9b34fb"


def runtime_store_key(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_runtime"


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


def _serialize_learned_rules(dev: MeshDevice) -> dict[str, dict[str, Any]]:
    rules_out: dict[str, dict[str, Any]] = {}
    for (siid, piid), rule in dev.learned_rules.items():
        rules_out[f"{siid}:{piid}"] = {
            "siid": rule.siid,
            "piid": rule.piid,
            "fmt": rule.fmt,
            "index": rule.index,
            "notify": rule.notify,
            "name": rule.name,
        }
    return rules_out


def _restore_learned_rules(dev: MeshDevice, raw_rules: Any) -> None:
    if not isinstance(raw_rules, dict):
        return
    for k_str, rdict in raw_rules.items():
        if not isinstance(rdict, dict) or ":" not in str(k_str):
            continue
        try:
            s_str, p_str = str(k_str).split(":", 1)
            siid = int(rdict.get("siid", s_str))
            piid = int(rdict.get("piid", p_str))
            fmt = str(rdict.get("fmt") or "bool")
            idx = max(0, min(15, int(rdict.get("index") or 0)))
            notify = str(rdict.get("notify") or "C5").upper()
            rname = str(rdict.get("name") or "")
            dev.learned_rules[(siid, piid)] = MeshSpecRule(
                siid=siid,
                piid=piid,
                fmt=fmt,
                index=idx,
                notify=notify,
                name=rname,
            )
        except (ValueError, TypeError):
            continue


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
        )
        if cfg.key not in seen_keys:
            seen_keys.add(cfg.key)
            out.append(cfg)
    return out


@dataclass(slots=True)
class _PendingCommandVerify:
    token: int
    did: str
    siid: int
    piid: int
    target: Any
    category: str
    event: asyncio.Event
    matched: bool = False
    received_any: bool = False
    last_reported: Any = None
    task: asyncio.Task | None = None


class XiaomiMeshCoordinator:
    """Bridges HA Bluetooth + optional direct ESPHome `:6053` proxies with `MeshEngine`."""

    def __init__(self, hass: HomeAssistant, entry: XiaomiMeshConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.mesh = MeshEngine()
        self.spec_registry = MiotSpecRegistry()
        self._store: Store[dict[str, Any]] = Store(
            hass, RUNTIME_STORE_VERSION, runtime_store_key(entry.entry_id)
        )
        # Targeted listener fan-out: global listeners + discovery/hub listeners + per-did + per-mac buckets
        self._listeners: list[Callable[[], None]] = []
        self._discovery_listeners: list[Callable[[], None]] = []
        self._did_listeners: dict[str, list[Callable[[], None]]] = {}
        self._mac_listeners: dict[str, list[Callable[[], None]]] = {}
        self._mibeacon_action_listeners: dict[str, list[Callable[[str], None]]] = {}
        self._event_listeners: list[Callable[[str, int, int, dict], None]] = []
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
        self._bg_tasks: set[asyncio.Task] = set()
        self._gatt_wake: asyncio.Event | None = None
        self._client = None
        self._tx_lock = asyncio.Lock()
        self._gatt_conn_lock = asyncio.Lock()
        self._prov_lock = asyncio.Lock()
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

        # Discovery / suppression controls
        self.auto_discover: bool = True
        self.suppressed_dids: set[str] = set()
        self._proxy_configs: list[ProxyConfig] = []

        # Post-command ACK verification, retry & fallback GET state sync
        self.command_verify: bool = True
        self.command_retries: int = 2
        self._cmd_verify_wait_s: float = 1.2
        self._cmd_verify_get_wait_s: float = 1.2
        self._cmd_verify_token: int = 0
        self._pending_cmd_verify: dict[tuple[str, int, int], _PendingCommandVerify] = {}
        self._cmd_verify_stats: dict[str, int] = {
            "confirmed": 0,
            "retries": 0,
            "recovered": 0,
            "queries": 0,
            "mismatches": 0,
        }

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
        self._persisted_iv: int = 0
        self._runtime_dirty: bool = False
        self._pending_store_flush: bool = False
        self.last_gatt_error: str = ""
        self._active_repair_issues: set[str] = set()

        self.pool = EspHomeProxyPool(
            self.mesh,
            on_mesh_event=self._handle_pool_mesh_event,
            on_mibeacon_adv=self._handle_pool_mibeacon,
            on_gatt_connected=self._handle_pool_gatt_connected,
            on_gatt_disconnected=self._handle_pool_gatt_disconnected,
            external_gatt_active=self._has_ha_bleak_gatt,
        )

        self._load_config()

    @property
    def mibeacon_keys(self) -> dict[str, dict]:
        return self._mibeacon_keys

    def _merged_entry_config(self) -> dict[str, Any]:
        # Omit CONF_SEQ from entry.options so runtime SEQ is governed by HA Store
        opts = {k: v for k, v in self.entry.options.items() if k != CONF_SEQ}
        return {**self.entry.data, **opts}

    def _compute_scope_fingerprint(self, nk: str, uni: int) -> str:
        return hashlib.sha256(f"{nk.lower()}:{uni}".encode("ascii")).hexdigest()[:16]

    def _load_config(self) -> None:
        data = self._merged_entry_config()
        self.auto_discover = bool(data.get(CONF_AUTO_DISCOVER, True))
        self.command_verify = bool(data.get(CONF_COMMAND_VERIFY, True))
        try:
            self.command_retries = max(0, min(3, int(data.get(CONF_COMMAND_RETRIES, 2))))
        except (ValueError, TypeError):
            self.command_retries = 2
        self._proxy_configs = _parse_proxy_configs(data.get(CONF_PROXIES))
        if self._proxy_configs:
            self.pool.set_proxies(self._proxy_configs)

        nk = str(data.get(CONF_NET_KEY) or "").strip()
        ak = str(data.get(CONF_APP_KEY) or "").strip()
        iv = max(0, int(data.get(CONF_IV_INDEX, 0)))
        uni = max(1, min(0x7FFF, int(data.get(CONF_UNICAST_ADDRESS, 1))))
        seq = max(1, int(data.get(CONF_SEQ, 1)))
        self._scope_fingerprint = self._compute_scope_fingerprint(nk, uni) if nk else ""
        if nk and ak:
            self.mesh.configure(
                net_key_hex=nk,
                app_key_hex=ak,
                iv_index=iv,
                unicast_address=uni,
                seq=seq,
            )
            self._persisted_seq = self.mesh.seq
            self._persisted_iv = self.mesh.iv_index
        for item in data.get(CONF_DEVICES, []):
            if not isinstance(item, dict):
                continue
            pri = int(item.get("pri_address") or 0)
            mac_s = str(item.get("mac") or "").strip().upper()
            if pri <= 0 and not mac_s:
                continue
            did = str(
                item.get("did")
                or (f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac_s.replace(':', '').lower()}")
            )
            self.suppressed_dids.discard(did)
            model_s = str(item.get("model") or "").strip()
            urn_s = str(item.get("urn") or item.get("spec_type") or "").strip()
            dev_obj = MeshDevice(
                did=did,
                name=str(
                    item.get("name")
                    or (f"Mesh {mac_s[-5:]}" if mac_s else f"Xiaomi Mesh 0x{pri:04X}")
                ),
                mac=mac_s,
                pdid=int(item.get("pdid") or 0),
                model=model_s,
                urn=urn_s,
                pri_address=pri,
                ele_num=max(1, min(16, int(item.get("ele_num") or 1))),
                mesh_type=int(item.get("mesh_type") or 0),
                category=str(item.get("category") or "switch"),
                proto=str(item.get("proto") or "auto"),
                dev_key=str(item.get("dev_key") or "").strip().lower(),
                saved=True,
            )
            self.mesh.register_device(dev_obj)
        self._mibeacon_placeholder_macs.clear()
        for mb in data.get(CONF_MIBEACON_DEVICES, []):
            if isinstance(mb, dict) and mb.get("mac"):
                mac = str(mb["mac"]).strip().upper()
                self._mibeacon_keys[mac] = mb
                raw_bk = str(mb.get("beaconkey") or "").strip()
                if is_placeholder_beaconkey(raw_bk):
                    self._mibeacon_placeholder_macs.add(mac)
                    _LOGGER.warning(
                        "MiBeacon device %s (%s, %s) has placeholder beaconkey (%s); "
                        "ignoring placeholder key — enter the real 32-hex key in Options to decrypt encrypted frames",
                        str(mb.get("name") or mac),
                        str(mb.get("model") or "unknown"),
                        f"...{mac[-5:]}",
                        f"{raw_bk[:4]}...{raw_bk[-4:]}",
                    )
                elif raw_bk:
                    with contextlib.suppress(ValueError):
                        self._mibeacon_key_bytes[mac] = bytes.fromhex(raw_bk)

    def is_device_exposed(self, dev: MeshDevice) -> bool:
        """Whether `dev` should currently create Home Assistant entities."""
        if dev.did in self.suppressed_dids:
            return False
        return bool(dev.saved or self.auto_discover)

    @property
    def all_nearby_unprov_sig(self) -> dict[str, dict]:
        merged = dict(self.nearby_unprov_sig)
        for mac, rec in self.pool.get_nearby_unprov_sig().items():
            if mac not in merged:
                merged[mac] = rec
        return merged

    @property
    def all_nearby_unprov_xiaomi(self) -> dict[str, dict]:
        merged = dict(self.nearby_unprov_xiaomi)
        for mac, rec in self.pool.get_nearby_unprov_xiaomi().items():
            if mac not in merged:
                merged[mac] = rec
        return merged

    @property
    def all_nearby_mibeacon(self) -> dict[str, dict]:
        merged = dict(self.nearby_mibeacon)
        for mac, rec in self.pool.get_nearby_mibeacon().items():
            if mac not in merged:
                merged[mac] = rec
        return merged

    @property
    def all_mismatched_network_ids(self) -> set[str]:
        return set(self.nearby_mismatched_network_ids) | self.pool.get_mismatched_network_ids()

    def mismatched_network_details(self) -> tuple[list[str], list[str], list[str]]:
        """Return `(all_mismatched_nids, own_device_mismatched_nids, own_device_labels)`."""
        own_nid = self.mesh.network_id.hex() if self.mesh.keys_ready else ""
        all_nids = set(self.all_mismatched_network_ids)
        own_dev_nids: set[str] = set()
        own_dev_labels: list[str] = []
        seen_mac_nid: set[tuple[str, str]] = set()

        def _check_entry(mac: str, nid_hex: str, matches_net: bool) -> None:
            if not nid_hex or matches_net or nid_hex == own_nid:
                return
            all_nids.add(nid_hex)
            norm_mac = mac.strip().upper()
            dev = self.mesh.devices_by_mac.get(norm_mac) if norm_mac else None
            if dev is not None and dev.saved:
                own_dev_nids.add(nid_hex)
                pair = (norm_mac, nid_hex)
                if pair not in seen_mac_nid:
                    seen_mac_nid.add(pair)
                    own_dev_labels.append(f"{dev.name or norm_mac} ({nid_hex})")

        for mac, (proxy_bytes, _rssi, _ts, _dev_obj, _conn) in list(self._nearby_proxies.items()):
            if isinstance(proxy_bytes, (bytes, bytearray)) and len(proxy_bytes) >= 9 and proxy_bytes[0] == 0x00:
                nid_hex = bytes(proxy_bytes[1:9]).hex()
                matched = bool(self.mesh.keys_ready and nid_hex == own_nid)
                _check_entry(mac, nid_hex, matched)

        for mac, rec in list(self.pool._nearby_proxies.items()):
            if isinstance(rec, dict):
                _check_entry(
                    str(rec.get("mac") or mac),
                    str(rec.get("network_id") or ""),
                    bool(rec.get("matches_network")),
                )

        return sorted(all_nids), sorted(own_dev_nids), own_dev_labels

    @property
    def direct_proxies_online(self) -> list[str]:
        return self.pool.connected_proxy_keys

    def get_diagnostics_snapshot(
        self,
        *,
        device_did: str | None = None,
        mibeacon_mac: str | None = None,
    ) -> dict[str, Any]:
        """Return a secret-free runtime snapshot for HA Diagnostics & System Health."""
        mesh = self.mesh
        all_devs = list(mesh.devices_by_did.values())
        exposed_count = sum(1 for d in all_devs if self.is_device_exposed(d))
        unsaved_count = sum(1 for d in all_devs if not d.saved and d.did not in self.suppressed_dids)
        mismatched, own_mismatched, own_labels = self.mismatched_network_details()
        snapshot: dict[str, Any] = {
            "keys_ready": mesh.keys_ready,
            "network_id": mesh.network_id.hex() if mesh.keys_ready else "",
            "iv_index": mesh.iv_index,
            "iv_update_in_progress": mesh.iv_update_in_progress,
            "seq": mesh.seq,
            "unicast_address": f"0x{mesh.unicast_address:04X}",
            "active_proxy_mac": self.active_proxy_mac,
            "active_proxy_source": self.active_proxy_source or "none",
            "last_gatt_error": self.last_gatt_error or self.pool.last_gatt_error,
            "auto_discover": self.auto_discover,
            "ha_bluetooth": {
                "scanner_count": self._bt_scanner_count(),
                "candidate_count": len(self._proxy_candidates),
                "watched_adv_macs": len(self._adv_mac_unsubs),
                "gatt_connected": self._has_ha_bleak_gatt(),
            },
            "direct_pool": {
                "running": self.pool.running,
                "connected_proxies": self.pool.connected_proxy_keys,
                "gatt_connected": self.pool.has_active_gatt,
                "subscription_conflicts": self.pool.subscription_conflicts,
                "snapshot": self.pool.snapshot(),
            },
            "subscription_conflicts": self.pool.subscription_conflicts,
            "mesh_stats": {
                "rx_pdus": mesh.rx_pdus,
                "rx_adv_pdus": mesh.rx_adv_pdus,
                "rx_adv_unmatched": mesh.rx_adv_unmatched,
                "tx_pdus": mesh.tx_pdus,
                "device_count": len(all_devs),
                "exposed_device_count": exposed_count,
                "unsaved_device_count": unsaved_count,
                "suppressed_dids_count": len(self.suppressed_dids),
                "mibeacon_count": len(self._mibeacon_keys),
                "placeholder_beaconkey_count": len(self._mibeacon_placeholder_macs),
                "spec_cache_size": len(getattr(self.spec_registry, "_cached_compact", ())),
                "catalog_loaded": bool(getattr(self.spec_registry, "_catalog_loaded", False)),
                "command_verify": self.command_verify,
                "command_retries": self.command_retries,
                "command_verify_stats": dict(self._cmd_verify_stats),
            },
            "mismatched_network_ids": mismatched,
            "own_device_mismatched_network_ids": own_mismatched,
            "own_device_mismatched_labels": own_labels,
        }
        if device_did is not None:
            dev = mesh.devices_by_did.get(device_did)
            if dev is not None:
                snapshot["device"] = {
                    **dev.to_dict(),
                    "exposed": self.is_device_exposed(dev),
                    "learned_rules": _serialize_learned_rules(dev),
                }
        elif mibeacon_mac is not None:
            norm = mibeacon_mac.strip().upper()
            meta = self._mibeacon_keys.get(norm)
            snapshot["mibeacon_device"] = {
                "mac": norm,
                "name": str(meta.get("name") or "") if isinstance(meta, dict) else "",
                "model": str(meta.get("model") or "") if isinstance(meta, dict) else "",
                "has_beaconkey": norm in self._mibeacon_key_bytes,
                "placeholder_beaconkey": norm in self._mibeacon_placeholder_macs,
                "last_cnt": self._mibeacon_last_cnt.get(norm),
                "state": dict(self.mibeacon_states.get(norm, {})),
                "seen_keys": sorted(self.mibeacon_seen_keys.get(norm, ())),
                "unhandled_eids": dict(self._mibeacon_unhandled_eids.get(norm, {})),
            }
        else:
            snapshot["devices"] = [
                {
                    "did": d.did,
                    "name": d.name,
                    "mac": d.mac,
                    "model": d.model,
                    "pri_address": f"0x{d.pri_address:04X}" if d.pri_address else "unbound",
                    "is_group": d.is_group,
                    "ele_num": d.ele_num,
                    "category": d.category,
                    "proto": d.proto,
                    "learned_proto": d.learned_proto,
                    "saved": d.saved,
                    "exposed": self.is_device_exposed(d),
                    "has_spec": d.spec is not None,
                    "values_count": len(d.last_values),
                }
                for d in all_devs
            ]
            snapshot["mibeacon_devices"] = [
                {
                    "mac": mac,
                    "name": str(meta.get("name") or "") if isinstance(meta, dict) else "",
                    "model": str(meta.get("model") or "") if isinstance(meta, dict) else "",
                    "has_beaconkey": mac in self._mibeacon_key_bytes,
                    "placeholder_beaconkey": mac in self._mibeacon_placeholder_macs,
                    "state_keys": sorted(self.mibeacon_states.get(mac, {}).keys()),
                    "seen_keys": sorted(self.mibeacon_seen_keys.get(mac, ())),
                    "unhandled_eids": sorted(self._mibeacon_unhandled_eids.get(mac, {}).keys()),
                }
                for mac, meta in sorted(self._mibeacon_keys.items())
            ]
        return snapshot

    def _attach_cached_spec(self, dev: MeshDevice) -> bool:
        if dev.spec is not None or not (dev.model or dev.urn):
            return dev.spec is not None
        spec = self.spec_registry.get_cached_spec(model=dev.model, urn=dev.urn)
        if spec is None:
            return False
        dev.spec = spec
        if not dev.urn and spec.urn:
            dev.urn = spec.urn
        return True

    async def _async_fetch_missing_specs(self) -> None:
        targets = [
            dev
            for dev in list(self.mesh.devices_by_did.values())
            if dev.spec is None and (dev.model or dev.urn)
        ]
        if not targets:
            return
        updated = False
        for dev in targets:
            if not self._running:
                return
            try:
                spec = await self.hass.async_add_executor_job(
                    lambda m=dev.model, u=dev.urn: self.spec_registry.fetch_spec(model=m, urn=u, timeout=8.0)
                )
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001
                spec = None
            if spec is not None:
                dev.spec = spec
                if not dev.urn and spec.urn:
                    dev.urn = spec.urn
                updated = True
        if updated and self._running:
            self._runtime_dirty = True
            self._schedule_runtime_save()
            self._notify_listeners()

    def mibeacon_has_key(self, mac: str, key: str) -> bool:
        """Whether MiBeacon entity `key` has live or persisted observations for `mac`."""
        mb_state = self.mibeacon_states.get(mac)
        if mb_state is not None and mb_state.get(key) is not None:
            return True
        return key in self.mibeacon_seen_keys.get(mac, ())

    def _serialize_runtime_state(self) -> dict[str, Any]:
        self._pending_store_flush = False
        self._persisted_seq = self.mesh.seq
        self._persisted_iv = self.mesh.iv_index
        dev_meta: dict[str, dict[str, Any]] = {}
        auto_devs: list[dict[str, Any]] = []
        for dev in self.mesh.devices_by_did.values():
            rules_out = _serialize_learned_rules(dev)
            if dev.saved:
                if dev.pri_address > 0 or dev.learned_proto or rules_out:
                    dev_meta[dev.did] = {
                        "pri_address": dev.pri_address,
                        "ele_num": dev.ele_num,
                        "mac": dev.mac,
                        "learned_proto": dev.learned_proto,
                        "learned_rules": rules_out,
                    }
            elif dev.did not in self.suppressed_dids and dev.pri_address > 0:
                auto_devs.append(
                    {
                        "did": dev.did,
                        "name": dev.name,
                        "mac": dev.mac,
                        "pri_address": dev.pri_address,
                        "ele_num": dev.ele_num,
                        "category": dev.category,
                        "proto": dev.proto,
                        "learned_proto": dev.learned_proto,
                        "learned_rules": rules_out,
                    }
                )
        export_seeds = getattr(self.pool, "export_health_seeds", None)
        return {
            "scope": self._scope_fingerprint,
            "seq": self.mesh.seq,
            "iv_index": self.mesh.iv_index,
            "devices": dev_meta,
            "auto_devices": auto_devs,
            "suppressed_dids": sorted(self.suppressed_dids),
            "miot_spec_cache": self.spec_registry.export_cache_dict(),
            "proxy_seeds": export_seeds() if callable(export_seeds) else {},
            "mibeacon_seen_keys": {
                mac: sorted(keys)
                for mac, keys in self.mibeacon_seen_keys.items()
                if keys and mac in self._mibeacon_keys
            },
            "mibeacon_dynamic_v1": bool(self._mibeacon_dynamic_migrated),
        }

    async def async_save_runtime_state(self) -> None:
        """Persist current runtime state (Mesh seq/devices and seen MiBeacon keys) to HA Store."""
        self._persisted_seq = self.mesh.seq
        self._persisted_iv = self.mesh.iv_index
        self._runtime_dirty = False
        self._pending_store_flush = False
        await self._store.async_save(self._serialize_runtime_state())

    def _apply_saved_dev_meta(self, dev: MeshDevice, meta: dict[str, Any]) -> None:
        changed_dev = False
        s_pri = int(meta.get("pri_address") or 0)
        s_ele = max(1, min(16, int(meta.get("ele_num") or 1)))
        if dev.pri_address == 0 and 1 <= s_pri <= 0x7FFF:
            dev.pri_address = s_pri
            changed_dev = True
        if s_ele > dev.ele_num:
            dev.ele_num = s_ele
            changed_dev = True
        s_mac = str(meta.get("mac") or "").strip().upper()
        if not dev.mac and s_mac:
            dev.mac = s_mac
            changed_dev = True
        lp = str(meta.get("learned_proto") or "").strip().lower()
        if lp in ("sig", "miot"):
            dev.learned_proto = lp
        _restore_learned_rules(dev, meta.get("learned_rules"))
        if changed_dev:
            self.mesh.register_device(dev)

    async def _async_load_runtime_state(self) -> None:
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            raw_seeds = stored.get("proxy_seeds")
            if isinstance(raw_seeds, dict):
                import_seeds = getattr(self.pool, "import_health_seeds", None)
                if callable(import_seeds):
                    import_seeds(raw_seeds)
            raw_mb_seen = stored.get("mibeacon_seen_keys")
            if isinstance(raw_mb_seen, dict):
                self.mibeacon_seen_keys = {
                    str(mac).strip().upper(): {str(k) for k in keys if str(k)}
                    for mac, keys in raw_mb_seen.items()
                    if isinstance(keys, list) and str(mac).strip().upper() in self._mibeacon_keys
                }
            if stored.get("mibeacon_dynamic_v1"):
                self._mibeacon_dynamic_migrated = True
        data = self._merged_entry_config()
        nk = str(data.get(CONF_NET_KEY) or "").strip()
        ak = str(data.get(CONF_APP_KEY) or "").strip()
        if not (nk and ak and self.mesh.keys_ready):
            return

        base_seq = max(1, int(self.mesh.seq))
        base_iv = int(self.mesh.iv_index)
        if isinstance(stored, dict) and stored.get("scope") == self._scope_fingerprint:
            if isinstance(stored.get("miot_spec_cache"), dict):
                self.spec_registry.load_cache_dict(stored["miot_spec_cache"])
                for dev in self.mesh.devices_by_did.values():
                    self._attach_cached_spec(dev)
            raw_supp = stored.get("suppressed_dids")
            if isinstance(raw_supp, list):
                # Saved devices explicitly present in config override suppression
                saved_dids = {d.did for d in self.mesh.devices_by_did.values() if d.saved}
                self.suppressed_dids = {str(x) for x in raw_supp if x} - saved_dids

            stored_iv = max(0, int(stored.get("iv_index") or 0))
            stored_seq = max(1, int(stored.get("seq") or 1))
            if stored_iv > base_iv:
                base_iv = stored_iv
                base_seq = stored_seq
            elif stored_iv == base_iv:
                base_seq = max(base_seq, stored_seq)

            saved_devs = stored.get("devices")
            if isinstance(saved_devs, dict):
                for did, meta in saved_devs.items():
                    if not isinstance(meta, dict):
                        continue
                    dev = self.mesh.devices_by_did.get(str(did))
                    if dev is not None and dev.saved:
                        self._apply_saved_dev_meta(dev, meta)

            auto_devs = stored.get("auto_devices")
            if isinstance(auto_devs, list):
                for meta in auto_devs:
                    if not isinstance(meta, dict):
                        continue
                    did = str(meta.get("did") or "").strip()
                    pri = int(meta.get("pri_address") or 0)
                    mac_s = str(meta.get("mac") or "").strip().upper()
                    if (
                        not did
                        or did in self.suppressed_dids
                        or not (1 <= pri <= 0x7FFF)
                        or self.mesh.is_provisioner_address(pri)
                    ):
                        continue
                    existing = self.mesh.devices_by_did.get(did)
                    if existing is None and mac_s:
                        mac_owner = self.mesh.devices_by_mac.get(mac_s)
                        if mac_owner is not None and mac_owner.saved:
                            mac_s = ""
                        else:
                            existing = mac_owner
                    if existing is None:
                        entry = self.mesh.addr_to_dev.get(pri)
                        if entry is not None:
                            existing = entry[0]
                    if existing is not None:
                        self._apply_saved_dev_meta(existing, meta)
                        continue
                    cat = str(meta.get("category") or "switch").strip().lower()
                    dev = MeshDevice(
                        did=did,
                        name=str(meta.get("name") or (f"Mesh {mac_s[-5:]}" if mac_s else f"Xiaomi Mesh 0x{pri:04X}")),
                        mac=mac_s,
                        pri_address=pri,
                        ele_num=max(1, min(16, int(meta.get("ele_num") or 1))),
                        category=cat,
                        proto=str(meta.get("proto") or "auto"),
                        saved=False,
                    )
                    lp = str(meta.get("learned_proto") or "").strip().lower()
                    if lp in ("sig", "miot"):
                        dev.learned_proto = lp
                    _restore_learned_rules(dev, meta.get("learned_rules"))
                    self.mesh.register_device(dev)

        # Startup SEQ stride jump so unclean HA restarts never trigger SIG Mesh replay drops
        bumped = base_seq + _SEQ_STARTUP_STRIDE
        if bumped > 0xFFFFFF:
            bumped = 0xFFFFFF
        self.mesh.iv_index = base_iv
        self.mesh.seq = max(1, bumped)
        self._persisted_seq = self.mesh.seq
        self._persisted_iv = self.mesh.iv_index
        await self._store.async_save(self._serialize_runtime_state())

    @callback
    def _schedule_runtime_save(self, *, force: bool = False) -> None:
        if not self.mesh.keys_ready and not self._runtime_dirty and not force:
            return
        delta = (self.mesh.seq - self._persisted_seq) & 0xFFFFFF
        iv_changed = self.mesh.iv_index != self._persisted_iv
        if not force and not iv_changed and not self._runtime_dirty and delta < _SEQ_PERSIST_STEP:
            return
        self._runtime_dirty = False
        self._pending_store_flush = True
        self._store.async_delay_save(self._serialize_runtime_state, delay=10.0)

    @property
    def discovered_unsaved_devices(self) -> list[MeshDevice]:
        return sorted(
            (
                d
                for d in self.mesh.devices_by_did.values()
                if not d.saved and d.did not in self.suppressed_dids
            ),
            key=lambda d: d.pri_address,
        )

    def suggest_next_unicast_address(self, start: int = 0x0010, ele_num: int = 1) -> int:
        return self.mesh.suggest_next_unicast_address(start=start, ele_num=ele_num)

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

    @callback
    def async_add_discovery_listener(
        self,
        update_callback: Callable[[], None],
    ) -> Callable[[], None]:
        """Register a hub/platform discovery callback invoked only on structural/proxy/discovery changes."""
        self._discovery_listeners.append(update_callback)

        def _remove_discovery() -> None:
            if update_callback in self._discovery_listeners:
                self._discovery_listeners.remove(update_callback)

        return _remove_discovery

    @callback
    def async_add_event_listener(
        self,
        event_callback: Callable[[str, int, int, dict], None],
    ) -> Callable[[], None]:
        self._event_listeners.append(event_callback)

        def _remove() -> None:
            if event_callback in self._event_listeners:
                self._event_listeners.remove(event_callback)

        return _remove

    @callback
    def async_add_mibeacon_action_listener(
        self,
        mac: str,
        listener: Callable[[str], None],
    ) -> Callable[[], None]:
        """Register a per-MAC callback fired whenever a MiBeacon button `action` arrives."""
        norm = mac.strip().upper()
        self._mibeacon_action_listeners.setdefault(norm, []).append(listener)

        def _remove() -> None:
            bucket = self._mibeacon_action_listeners.get(norm)
            if bucket and listener in bucket:
                bucket.remove(listener)
                if not bucket:
                    self._mibeacon_action_listeners.pop(norm, None)

        return _remove

    @callback
    def _notify_event_listeners(self, dev: MeshDevice, ev_out: dict) -> None:
        siid = int(ev_out.get("siid") or 0)
        eiid = int(ev_out.get("eiid") or 0)
        for cb in list(self._event_listeners):
            try:
                cb(dev.did, siid, eiid, ev_out)
            except Exception:
                _LOGGER.exception("Error notifying event entity listener")
        self.hass.bus.async_fire(
            f"{DOMAIN}_event",
            {
                "did": dev.did,
                "name": dev.name,
                "mac": dev.mac,
                "model": dev.model,
                "siid": siid,
                "eiid": eiid,
                "event": str(ev_out.get("event_slug") or f"{siid}:{eiid}"),
                "event_name": str(ev_out.get("event_name") or dev.last_event),
                "data_hex": str(ev_out.get("data_hex") or ""),
            },
        )

    @callback
    def _notify_listeners(
        self,
        *,
        did: str | None = None,
        mac: str | None = None,
        discover: bool | None = None,
    ) -> None:
        """Invoke matching device/MAC listeners, global listeners, and discovery listeners when needed."""
        targets: list[Callable[[], None]] = list(self._listeners)
        if discover is True or discover is None or (did is None and mac is None):
            targets.extend(self._discovery_listeners)
        if did is not None:
            did_cbs = self._did_listeners.get(did)
            if did_cbs:
                targets.extend(did_cbs)
        elif mac is not None:
            mac_cbs = self._mac_listeners.get(mac.strip().upper())
            if mac_cbs:
                targets.extend(mac_cbs)
        else:
            for cbs in list(self._did_listeners.values()):
                targets.extend(cbs)
            for cbs in list(self._mac_listeners.values()):
                targets.extend(cbs)
        for cb in targets:
            try:
                cb()
            except Exception:
                _LOGGER.exception("Error notifying entity listener")

    # ------------------------------------------------------------------
    # Home Assistant 2026.9+ Bluetooth helpers
    # ------------------------------------------------------------------

    def _bt_scanner_count(self) -> int:
        if bluetooth is None:
            return 0
        try:
            passive = int(bluetooth.async_scanner_count(self.hass, connectable=False))
            conn = int(bluetooth.async_scanner_count(self.hass, connectable=True))
            return max(passive, conn)
        except Exception:  # noqa: BLE001
            return 0

    def _bt_ble_device_from_address(self, mac: str, *, connectable: bool = True) -> Any:
        if bluetooth is None:
            return None
        try:
            return bluetooth.async_ble_device_from_address(self.hass, mac, connectable=connectable)
        except Exception:  # noqa: BLE001
            return None

    @callback
    def _watch_raw_adv_mac(self, mac: str) -> None:
        if not self._running or bluetooth is None:
            return
        norm = mac.strip().upper()
        if not norm:
            return
        if norm in self._adv_mac_unsubs:
            self._adv_mac_unsubs.move_to_end(norm)
            return
        try:
            unsub = bluetooth.async_register_advertisement_callback(
                self.hass, self._handle_raw_bt_adv, norm
            )
        except Exception:  # noqa: BLE001
            return
        self._adv_mac_unsubs[norm] = unsub
        while len(self._adv_mac_unsubs) > _MAX_ADV_MAC_WATCHES:
            _old_mac, old_unsub = self._adv_mac_unsubs.popitem(last=False)
            with contextlib.suppress(Exception):
                old_unsub()

    @callback
    def _refresh_bt_discovered(self, *, include_raw: bool = False) -> None:
        if bluetooth is None:
            return
        now = time.monotonic()
        for conn_flag in (True, False):
            try:
                infos = bluetooth.async_discovered_service_info(self.hass, connectable=conn_flag)
            except Exception:  # noqa: BLE001
                continue
            for info in infos or ():
                t_seen = getattr(info, "time", None)
                if isinstance(t_seen, (int, float)) and 0 < t_seen <= now and (now - float(t_seen)) > 120.0:
                    continue
                self._ingest_ha_service_info(
                    info,
                    include_raw=include_raw,
                    connectable_hint=conn_flag,
                )

    def _prune_proxy_caches(self, now: float) -> None:
        cutoff = now - _PROXY_CAND_TTL_S
        for mac in [m for m, (_d, _r, ts) in self._proxy_candidates.items() if ts < cutoff]:
            self._proxy_candidates.pop(mac, None)
            self._proxy_connectable.pop(mac, None)
        if len(self._proxy_candidates) > _MAX_PROXY_CANDIDATES:
            oldest = sorted(self._proxy_candidates.items(), key=lambda kv: kv[1][2])
            for mac, _ in oldest[: len(self._proxy_candidates) - _MAX_PROXY_CANDIDATES]:
                self._proxy_candidates.pop(mac, None)
                self._proxy_connectable.pop(mac, None)
        for mac in [m for m in self._proxy_connectable if m not in self._proxy_candidates]:
            self._proxy_connectable.pop(mac, None)
        if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
            for mac in [m for m, (_f, ra) in self._cand_backoff.items() if ra <= now]:
                self._cand_backoff.pop(mac, None)
            if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
                by_retry = sorted(self._cand_backoff.items(), key=lambda kv: kv[1][1])
                for mac, _ in by_retry[: len(self._cand_backoff) - _MAX_BACKOFF_ENTRIES]:
                    self._cand_backoff.pop(mac, None)

    @callback
    def _recheck_node_identity_matches(self) -> None:
        if not self.mesh.keys_ready:
            return
        now = time.monotonic()
        for mac, (raw_p, rssi, ts, dev_obj, conn) in list(self._nearby_proxies.items()):
            if now - ts > _PROXY_CAND_TTL_S:
                self._nearby_proxies.pop(mac, None)
                continue
            # Type 0x00 is matched on ingest; only re-evaluate Type 0x01 Node Identity entries
            if not raw_p or raw_p[0] != 0x01:
                continue
            prev_cand = self._proxy_candidates.get(mac)
            if prev_cand is not None and prev_cand[2] >= ts:
                continue
            matched, matched_addr = self.mesh.match_proxy_adv(raw_p)
            if not matched:
                continue
            self._proxy_candidates[mac] = (dev_obj, rssi, ts)
            if conn:
                self._proxy_connectable[mac] = True
            if self.mesh.bind_node_identity_mac(matched_addr, mac):
                self._runtime_dirty = True
                self._schedule_runtime_save()

    def _wake_gatt_loop(self) -> None:
        if self._gatt_wake is not None:
            self._gatt_wake.set()

    def _spawn_bg_task(self, coro: Any, *, name: str) -> asyncio.Task:
        task = self.hass.async_create_background_task(coro, name=name)
        self._bg_tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._bg_tasks.discard(t)
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()

        task.add_done_callback(_done)
        return task

    async def async_start(self) -> None:
        if self._running:
            return
        self._running = True
        self._gatt_wake = asyncio.Event()
        # Offload gzipped MIoT catalog decompression to the executor thread pool
        await self.hass.async_add_executor_job(self.spec_registry.preload_catalog)
        await self._async_load_runtime_state()
        for dev in list(self.mesh.devices_by_did.values()):
            self._attach_cached_spec(dev)

        # Subscribe HA Bluetooth global passive callback
        if bluetooth is not None:
            try:
                self._unsub_bt = bluetooth.async_register_callback(
                    self.hass,
                    self._handle_bt_adv,
                    bluetooth.BluetoothCallbackMatcher(connectable=False),
                    bluetooth.BluetoothScanningMode.PASSIVE,
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("HA Bluetooth callback unavailable (%s); direct ESPHome pool remains active", exc)
                self._unsub_bt = None

        # Watch known Mesh & MiBeacon MACs for raw 0x2A packet delivery (bypasses dedup)
        for dev in list(self.mesh.devices_by_did.values()):
            if dev.mac:
                self._watch_raw_adv_mac(dev.mac)
        for mac in list(self._mibeacon_keys.keys()):
            self._watch_raw_adv_mac(mac)

        # Pull currently cached HA Bluetooth devices once on startup
        self._refresh_bt_discovered(include_raw=True)

        # Start direct ESPHome :6053 pool if configured; otherwise probe mDNS when HA BT has 0 scanners
        if self._proxy_configs:
            self.pool.set_proxies(self._proxy_configs)
            await self.pool.start()
        elif self._bt_scanner_count() == 0:
            self._mdns_task = self.hass.async_create_background_task(
                self._async_mdns_auto_connect(),
                name=f"esphome_xiaomi_mesh_mdns_{self.entry.entry_id}",
            )

        if any(dev.spec is None and (dev.model or dev.urn) for dev in self.mesh.devices_by_did.values()):
            self._spec_task = self.hass.async_create_background_task(
                self._async_fetch_missing_specs(),
                name=f"esphome_xiaomi_mesh_spec_{self.entry.entry_id}",
            )

        self._gatt_task = self.hass.async_create_background_task(
            self._gatt_loop(),
            name=f"esphome_xiaomi_mesh_gatt_{self.entry.entry_id}",
        )
        self._sync_repair_issues()

    @callback
    def _sync_repair_issues(self) -> None:
        if ir is None:
            return
        conflicts = set(getattr(self.pool, "subscription_conflicts", ()) or ()) if self._running else set()
        desired = {f"subscription_conflict_{proxy_key}": str(proxy_key) for proxy_key in conflicts}
        for stale_id in list(self._active_repair_issues - set(desired)):
            with contextlib.suppress(Exception):
                ir.async_delete_issue(self.hass, DOMAIN, stale_id)
            self._active_repair_issues.discard(stale_id)
        for issue_id, proxy_key in desired.items():
            if issue_id not in self._active_repair_issues:
                with contextlib.suppress(Exception):
                    ir.async_create_issue(
                        self.hass,
                        DOMAIN,
                        issue_id,
                        is_fixable=False,
                        severity=ir.IssueSeverity.WARNING,
                        translation_key="proxy_subscription_conflict",
                        translation_placeholders={"proxy": proxy_key},
                    )
                self._active_repair_issues.add(issue_id)

    async def _async_mdns_auto_connect(self) -> None:
        try:
            discovered = await self.hass.async_add_executor_job(discover_esphome_mdns, 2.0)
            if not self._running or not discovered or self._proxy_configs:
                return
            cfgs = [ProxyConfig(host=d.host, port=d.port, name=d.name) for d in discovered]
            self.pool.set_proxies(cfgs)
            await self.pool.start()
            self._notify_listeners()
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("Auto mDNS ESPHome proxy discovery failed: %s", exc)

    @staticmethod
    async def _safe_disconnect_client(client: Any) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.disconnect(), timeout=_DISCONNECT_TIMEOUT_S)

    async def async_stop(self) -> None:
        self._running = False
        self._wake_gatt_loop()
        if self._unsub_bt is not None:
            with contextlib.suppress(Exception):
                self._unsub_bt()
            self._unsub_bt = None
        for unsub in list(self._adv_mac_unsubs.values()):
            with contextlib.suppress(Exception):
                unsub()
        self._adv_mac_unsubs.clear()

        to_cancel: list[asyncio.Task] = []
        for pending in list(self._pending_cmd_verify.values()):
            if pending.task is not None and not pending.task.done():
                pending.task.cancel()
                to_cancel.append(pending.task)
        self._pending_cmd_verify.clear()
        for task_attr in ("_spec_task", "_mdns_task", "_sync_task", "_gatt_task"):
            task = getattr(self, task_attr, None)
            if task is not None:
                setattr(self, task_attr, None)
                if not task.done():
                    task.cancel()
                to_cancel.append(task)
        for bg in list(self._bg_tasks):
            if not bg.done():
                bg.cancel()
            to_cancel.append(bg)
        self._bg_tasks.clear()
        if to_cancel:
            await asyncio.gather(*to_cancel, return_exceptions=True)

        await self.pool.stop()
        for issue_id in list(self._active_repair_issues):
            if ir is not None:
                with contextlib.suppress(Exception):
                    ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            self._active_repair_issues.discard(issue_id)

        if self._client is not None:
            client = self._client
            self._client = None
            self.active_proxy_mac = ""
            self.active_proxy_source = ""
            with contextlib.suppress(BaseException):
                await finish_cleanup(self._safe_disconnect_client(client), grace=_DISCONNECT_TIMEOUT_S)

        self._write_locks.clear()
        self._coalesced_writes.clear()
        self._last_watched_info.clear()
        self._gatt_wake = None

        if (
            self.mesh.keys_ready
            or self._runtime_dirty
            or self._pending_store_flush
            or self.mibeacon_seen_keys
            or self._mibeacon_dynamic_migrated
        ):
            with contextlib.suppress(Exception):
                await self.async_save_runtime_state()

    def _record_cand_failure(self, mac: str) -> None:
        now = time.monotonic()
        fails, _ = self._cand_backoff.get(mac, (0, 0.0))
        fails += 1
        self._cand_backoff[mac] = (fails, now + ConnectionBackoff.cand_delay(fails))
        if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
            self._prune_proxy_caches(now)

    def _has_ha_bleak_gatt(self) -> bool:
        return bool(self._client is not None and getattr(self._client, "is_connected", False))

    def _has_any_gatt(self) -> bool:
        return self._has_ha_bleak_gatt() or self.pool.has_active_gatt

    def _is_relevant_ha_service_info(self, service_info: Any, mac: str) -> bool:
        if (
            mac in self._adv_mac_unsubs
            or mac in self.mesh.devices_by_mac
            or mac in self._mibeacon_keys
        ):
            return True
        raw_sdata = getattr(service_info, "service_data", None)
        if raw_sdata:
            for k in raw_sdata:
                kl = str(k).lower()
                if "fe95" in kl or "1828" in kl or "1827" in kl:
                    return True
        raw_uuids = getattr(service_info, "service_uuids", None)
        if raw_uuids:
            for u in raw_uuids:
                ul = str(u).lower()
                if "1828" in ul or "1827" in ul:
                    return True
        raw_adv = getattr(service_info, "raw", None)
        if isinstance(raw_adv, (bytes, bytearray)) and raw_adv and _has_relevant_ble_ad(memoryview(raw_adv)):
            return True
        return False

    def _seen_watched_dispatch(self, mac: str, service_info: Any) -> bool:
        prev = self._last_watched_info.get(mac)
        if prev is not None and prev[1] is service_info:
            return True
        self._last_watched_info[mac] = (id(service_info), service_info)
        self._last_watched_info.move_to_end(mac)
        while len(self._last_watched_info) > _MAX_ADV_MAC_WATCHES:
            self._last_watched_info.popitem(last=False)
        return False

    @callback
    def _handle_bt_adv(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        _change: bluetooth.BluetoothChange,
    ) -> None:
        mac = str(getattr(service_info, "address", "") or "").upper()
        if not mac or not self._is_relevant_ha_service_info(service_info, mac):
            return
        if mac in self._adv_mac_unsubs and self._seen_watched_dispatch(mac, service_info):
            return
        self._ingest_ha_service_info(service_info, include_raw=True)

    @callback
    def _handle_raw_bt_adv(self, service_info: bluetooth.BluetoothServiceInfoBleak) -> None:
        mac = str(getattr(service_info, "address", "") or "").upper()
        if not mac:
            return
        if self._seen_watched_dispatch(mac, service_info):
            return
        self._ingest_ha_service_info(service_info, include_raw=True)

    @callback
    def _ingest_ha_service_info(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        *,
        include_raw: bool = True,
        connectable_hint: bool | None = None,
    ) -> None:
        mac = str(getattr(service_info, "address", "") or "").upper()
        if not mac:
            return
        rssi = int(getattr(service_info, "rssi", None) or -75)
        svc_data = _normalize_svc_data(getattr(service_info, "service_data", None))
        svc_uuids = {str(u).lower() for u in (getattr(service_info, "service_uuids", None) or ())}
        now = time.monotonic()
        conn_attr = getattr(service_info, "connectable", None)
        is_connectable = bool(conn_attr if conn_attr is not None else (True if connectable_hint is None else connectable_hint))
        ble_dev_obj = getattr(service_info, "device", None)

        should_watch = False

        # 1. Check 0x1828 GATT Proxy Service Data
        proxy_bytes = _get_svc_bytes(svc_data, _UUID_1828, "1828")
        if proxy_bytes:
            should_watch = True
            prev_proxy = self._nearby_proxies.get(mac)
            keep_dev = ble_dev_obj
            keep_conn = is_connectable
            if not is_connectable and prev_proxy is not None and prev_proxy[4]:
                keep_dev = prev_proxy[3]
                keep_conn = True
            put_lru(self._nearby_proxies, mac, (proxy_bytes, rssi, now, keep_dev, keep_conn), 128)

            if self.mesh.keys_ready:
                matched, matched_addr = self.mesh.match_proxy_adv(proxy_bytes)
                if matched:
                    prev_c = self._proxy_candidates.get(mac)
                    if not is_connectable and prev_c is not None and self._proxy_connectable.get(mac):
                        self._proxy_candidates[mac] = (prev_c[0], rssi, now)
                    else:
                        self._proxy_candidates[mac] = (keep_dev, rssi, now)
                        if keep_conn:
                            self._proxy_connectable[mac] = True
                    if len(self._proxy_candidates) > _MAX_PROXY_CANDIDATES:
                        self._prune_proxy_caches(now)
                    if not self._has_any_gatt():
                        self._wake_gatt_loop()
                    if self.mesh.bind_node_identity_mac(matched_addr, mac):
                        self._runtime_dirty = True
                        self._schedule_runtime_save()
                elif len(proxy_bytes) >= 9 and proxy_bytes[0] == 0x00:
                    nid_hex = proxy_bytes[1:9].hex()
                    if (
                        nid_hex != self.mesh.network_id.hex()
                        and nid_hex not in self.nearby_mismatched_network_ids
                        and len(self.nearby_mismatched_network_ids) < 16
                    ):
                        self.nearby_mismatched_network_ids.add(nid_hex)
                        self._notify_listeners()

        # 2. Check 0x1827 PB-GATT unprovisioned standard SIG Mesh devices
        prov_bytes = _get_svc_bytes(svc_data, _UUID_1827, "1827")
        if prov_bytes or _UUID_1827 in svc_uuids or "1827" in svc_uuids:
            should_watch = True
            uuid_hex = prov_bytes[:16].hex() if len(prov_bytes) >= 16 else ""
            loc_name = str(getattr(service_info, "name", "") or "").strip()
            prev_sig = self.nearby_unprov_sig.get(mac)
            if prev_sig is not None:
                prev_sig["rssi"] = rssi
                if loc_name:
                    prev_sig["name"] = loc_name
                if uuid_hex:
                    prev_sig["uuid"] = uuid_hex
                if ble_dev_obj is not None:
                    prev_sig["device"] = ble_dev_obj
                prev_sig["last_seen"] = now
                self.nearby_unprov_sig.move_to_end(mac)
            else:
                put_lru(
                    self.nearby_unprov_sig,
                    mac,
                    {
                        "mac": mac,
                        "name": loc_name,
                        "rssi": rssi,
                        "uuid": uuid_hex,
                        "device": ble_dev_obj,
                        "last_seen": now,
                    },
                    64,
                )

        # 3. Check 0xFE95 Xiaomi MiBeacon Service Data
        mb_bytes = _get_svc_bytes(svc_data, _UUID_FE95, "fe95")
        if mb_bytes:
            should_watch = True
            self._handle_mibeacon(
                mac,
                rssi,
                mb_bytes,
                now,
                local_name=str(getattr(service_info, "name", "") or "").strip(),
            )

        # 4. Passive raw AD Type 0x2A Mesh Message & 0x2B Secure Network Beacon (skip 0x16/0x08/0x09 re-parse)
        raw_adv = getattr(service_info, "raw", None) if include_raw else None
        if isinstance(raw_adv, (bytes, bytearray)) and raw_adv:
            mesh_pdus, mesh_beacons = parse_mesh_raw_ad(raw_adv)
            if mesh_beacons or mesh_pdus:
                should_watch = True
            if self.mesh.keys_ready:
                if mesh_beacons:
                    prev_iv = self.mesh.iv_index
                    for beacon in mesh_beacons:
                        self.mesh.ingest_adv_beacon(beacon)
                    if self.mesh.iv_index != prev_iv:
                        self._schedule_runtime_save(force=True)
                if mesh_pdus:
                    changed_dids: dict[str, bool] = {}
                    for net_pdu in mesh_pdus:
                        for evt in self.mesh.ingest_adv_mesh_pdu(net_pdu):
                            src = evt.get("src")
                            ttl = int(evt.get("ttl", 0))
                            if isinstance(src, int):
                                prev_t = self._src_best_ttl.get(src)
                                if prev_t is None or (now - prev_t[2] > 600.0) or ttl >= prev_t[0]:
                                    put_lru(self._src_best_ttl, src, (ttl, mac, now), 512)
                                    evt["adv_mac"] = mac
                            ok_evt, did_evt, disc_evt = self._apply_resolved_event_did_info(evt, now)
                            if ok_evt and did_evt:
                                changed_dids[did_evt] = changed_dids.get(did_evt, False) or disc_evt
                    for changed_did, need_disc in changed_dids.items():
                        self._notify_listeners(did=changed_did, discover=need_disc)
                    self._schedule_pending_segment_acks()

        if should_watch:
            self._watch_raw_adv_mac(mac)

    def _cleanup_stale_device_registry(self, orphan_dids: tuple[str, ...]) -> None:
        if not orphan_dids:
            return
        try:
            dev_reg = dr.async_get(self.hass)
        except Exception:  # noqa: BLE001
            return
        for did in orphan_dids:
            with contextlib.suppress(Exception):
                dev_entry = dev_reg.async_get_device(identifiers={(DOMAIN, did)})
                if dev_entry is not None:
                    dev_reg.async_remove_device(dev_entry.id)

    def _apply_resolved_event_did_info(self, evt: dict, now: float) -> tuple[bool, str | None, bool]:
        src = evt.get("src")
        prev_entry = self.mesh.addr_to_dev.get(src) if isinstance(src, int) else None
        prev_dev = prev_entry[0] if prev_entry is not None else None
        had_last_event = bool(prev_dev.last_event) if prev_dev is not None else False
        prev_val_cnt = len(prev_dev.last_values) if prev_dev is not None else 0

        dev, props, ev_out, meta_changed, removed_orphans = self.mesh.resolve_decoded_event_with_meta(evt, now)
        if dev is None:
            return False, None, False

        if removed_orphans:
            self._cleanup_stale_device_registry(removed_orphans)
            self._runtime_dirty = True

        if dev.mac:
            self._watch_raw_adv_mac(dev.mac)

        if meta_changed:
            self._runtime_dirty = True
            self._schedule_runtime_save()
            self._recheck_node_identity_matches()

        if dev.did in self.suppressed_dids:
            return False, None, False
        for p in props:
            p_siid = p.get("siid")
            p_piid = p.get("piid")
            if isinstance(p_siid, int) and isinstance(p_piid, int):
                pending = self._pending_cmd_verify.get((dev.did, p_siid, p_piid))
                if pending is not None:
                    pending.received_any = True
                    pending.last_reported = p.get("value")
                    if mesh_values_match(
                        p.get("value"),
                        pending.target,
                        category=pending.category,
                        piid=pending.piid,
                    ):
                        pending.matched = True
                        pending.event.set()
        if ev_out is not None:
            self._notify_event_listeners(dev, ev_out)
        need_discover = (
            meta_changed
            or (prev_dev is not dev)
            or (not had_last_event and bool(dev.last_event))
            or (dev.category == "sensor" and len(dev.last_values) > prev_val_cnt)
        )
        return bool(props or ev_out is not None or self.is_device_exposed(dev)), dev.did, need_discover

    def _apply_resolved_event_did(self, evt: dict, now: float) -> tuple[bool, str | None]:
        ok, did, _disc = self._apply_resolved_event_did_info(evt, now)
        return ok, did

    def _apply_resolved_event(self, evt: dict, now: float) -> bool:
        ok, _did, _disc = self._apply_resolved_event_did_info(evt, now)
        return ok

    def _handle_mibeacon(
        self,
        mac: str,
        rssi: int,
        raw: bytes,
        now: float,
        *,
        update_nearby: bool = True,
        local_name: str = "",
    ) -> None:
        frame = parse_mibeacon(raw, rssi=rssi, fallback_mac=mac)
        if frame is None:
            return
        if update_nearby:
            if frame.is_mesh and frame.is_unprov:
                prev_ux = self.nearby_unprov_xiaomi.get(frame.mac)
                if prev_ux is not None:
                    prev_ux["pdid"] = frame.pdid
                    prev_ux["rssi"] = rssi
                    prev_ux["mesh_ver"] = frame.mesh_ver
                    prev_ux["pb_type"] = frame.pb_type
                    if local_name:
                        prev_ux["local_name"] = local_name
                    prev_ux["last_seen"] = now
                    self.nearby_unprov_xiaomi.move_to_end(frame.mac)
                else:
                    put_lru(
                        self.nearby_unprov_xiaomi,
                        frame.mac,
                        {
                            "mac": frame.mac,
                            "pdid": frame.pdid,
                            "rssi": rssi,
                            "mesh_ver": frame.mesh_ver,
                            "pb_type": frame.pb_type,
                            "local_name": local_name,
                            "last_seen": now,
                        },
                        64,
                    )
            elif not frame.is_mesh:
                prev_mb = self.nearby_mibeacon.get(frame.mac)
                if prev_mb is not None:
                    prev_mb["pdid"] = frame.pdid
                    prev_mb["rssi"] = rssi
                    prev_mb["encrypted"] = frame.is_encrypted
                    prev_mb["last_seen"] = now
                    self.nearby_mibeacon.move_to_end(frame.mac)
                else:
                    put_lru(
                        self.nearby_mibeacon,
                        frame.mac,
                        {
                            "mac": frame.mac,
                            "pdid": frame.pdid,
                            "rssi": rssi,
                            "encrypted": frame.is_encrypted,
                            "last_seen": now,
                        },
                        64,
                    )
        if not frame.has_object:
            return

        bkey = self._mibeacon_key_bytes.get(frame.mac, b"")
        if frame.is_encrypted and not bkey:
            return
        # Devices with a configured bindkey emit encrypted frames; reject matching plaintext spoofs
        if not frame.is_encrypted and bkey:
            return

        strict_v4 = frame.is_encrypted and frame.version >= 4
        pre_cnt = extract_mibeacon_frame_counter(frame)
        if pre_cnt is None or not self._mibeacon_counters.should_decrypt(
            frame.mac, pre_cnt, now, strict_v4=strict_v4
        ):
            return

        dec = decrypt_mibeacon(frame, bkey)
        if dec is None:
            return
        plaintext, full_cnt = dec
        if not self._mibeacon_counters.commit(frame.mac, full_cnt, now, strict_v4=strict_v4):
            return
        put_lru(self._mibeacon_last_cnt, frame.mac, full_cnt, 512)

        bucket = self.mibeacon_states.get(frame.mac)
        if bucket is None:
            bucket = {}
        put_lru(self.mibeacon_states, frame.mac, bucket, 512)

        prev_bucket_keys = set(bucket.keys())
        prev_seen = self.mibeacon_seen_keys.get(frame.mac)
        changed = False
        actions: list[str] = []
        new_keys: set[str] = set()
        for obj in parse_mibeacon_objects(plaintext):
            decoded = decode_mibeacon_eid(obj.eid, obj.edata)
            if not decoded:
                eid_hex = f"0x{obj.eid:04X}"
                unhandled = self._mibeacon_unhandled_eids.get(frame.mac)
                if unhandled is None:
                    unhandled = {}
                put_lru(self._mibeacon_unhandled_eids, frame.mac, unhandled, 256)
                first_for_mac = eid_hex not in unhandled
                if eid_hex in unhandled or len(unhandled) < 16:
                    unhandled[eid_hex] = obj.edata[:8].hex()
                if first_for_mac:
                    _LOGGER.debug(
                        "Unhandled MiBeacon EID %s (len=%d) from ...%s",
                        eid_hex,
                        len(obj.edata),
                        frame.mac[-5:],
                    )
                continue
            for key, val, _comp, _m in decoded:
                bucket[key] = val
                changed = True
                if key not in prev_bucket_keys or not prev_seen or key not in prev_seen:
                    new_keys.add(key)
                if key == "action" and isinstance(val, str) and val:
                    actions.append(val)
        if changed:
            if new_keys and frame.mac in self._mibeacon_keys:
                mac_seen = self.mibeacon_seen_keys.setdefault(frame.mac, set())
                before_len = len(mac_seen)
                mac_seen.update(new_keys)
                if len(mac_seen) != before_len:
                    self._runtime_dirty = True
                    self._schedule_runtime_save()
            self._notify_listeners(mac=frame.mac, discover=bool(new_keys))
            if actions:
                for cb in list(self._mibeacon_action_listeners.get(frame.mac, ())):
                    for act in actions:
                        try:
                            cb(act)
                        except Exception:
                            _LOGGER.exception("Error notifying MiBeacon button listener")

    # ------------------------------------------------------------------
    # Direct ESPHome :6053 Pool Callbacks
    # ------------------------------------------------------------------

    @callback
    def _handle_pool_mesh_event(self, evt: dict) -> None:
        self._dispatch_waiters(evt)
        self._schedule_pending_segment_acks()
        self._sync_repair_issues()
        kind = str(evt.get("kind") or "")
        if kind == "mesh_beacon":
            self._schedule_runtime_save(force=True)
            return
        ok, did, need_disc = self._apply_resolved_event_did_info(evt, time.monotonic())
        if ok and did:
            self._notify_listeners(did=did, discover=need_disc)

    @callback
    def _handle_pool_mibeacon(self, _proxy_key: str, adv: Any) -> None:
        self._sync_repair_issues()
        if getattr(adv, "mibeacon_raw", None):
            self._handle_mibeacon(
                adv.mac,
                adv.rssi,
                bytes(adv.mibeacon_raw),
                time.monotonic(),
                update_nearby=False,
            )

    @callback
    def _handle_pool_gatt_connected(self, sess: ActiveGattSession) -> None:
        self._sync_repair_issues()
        if not self._has_ha_bleak_gatt():
            self.active_proxy_mac = sess.ble_mac
            self.active_proxy_source = "esphome_pool"
            self.last_gatt_error = ""
            self._schedule_runtime_save()
            self._notify_listeners()
            if self._sync_task is None or self._sync_task.done():
                self._sync_task = self.hass.async_create_background_task(
                    self._async_initial_sync(),
                    name=f"esphome_xiaomi_mesh_sync_{self.entry.entry_id}",
                )

    @callback
    def _handle_pool_gatt_disconnected(self) -> None:
        self._sync_repair_issues()
        if self.active_proxy_source == "esphome_pool" and not self._has_ha_bleak_gatt():
            self.active_proxy_mac = ""
            self.active_proxy_source = ""
            self._wake_gatt_loop()
            self._notify_listeners()

    # ------------------------------------------------------------------
    # GATT Proxy Management (HA Bleak + Pool)
    # ------------------------------------------------------------------

    def _select_ha_candidates(
        self,
        *,
        prefer_mac: str = "",
        ignore_backoff: bool = False,
    ) -> list[tuple[str, object, int]]:
        now = time.monotonic()
        self._prune_proxy_caches(now)
        fresh: list[tuple[str, object, int]] = []
        pref = prefer_mac.strip().upper()
        for mac, (dev, rssi, _ts) in list(self._proxy_candidates.items()):
            bo = self._cand_backoff.get(mac)
            if not ignore_backoff and bo is not None and bo[1] > now:
                continue
            fresh.append((mac, dev, rssi))
        fresh.sort(key=lambda item: (1 if (pref and item[0] == pref) else 0, item[2]), reverse=True)
        return fresh

    async def _restart_initial_sync(self) -> None:
        prev = self._sync_task
        if prev is not None and not prev.done():
            prev.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await prev
        self._sync_task = self.hass.async_create_background_task(
            self._async_initial_sync(),
            name=f"esphome_xiaomi_mesh_sync_{self.entry.entry_id}",
        )

    async def _connect_ha_bleak_candidate(self, mac: str, fallback_dev: object, rssi: int) -> bool:
        async with self._gatt_conn_lock:
            if self._has_ha_bleak_gatt():
                return True
            fresh_dev = self._bt_ble_device_from_address(mac, connectable=True)
            if fresh_dev is None and self._proxy_connectable.get(mac):
                fresh_dev = fallback_dev
            if fresh_dev is None:
                self.last_gatt_error = (
                    f"{mac}: no connectable HA Bluetooth proxy "
                    "(enable bluetooth_proxy active: true or configure a direct :6053 proxy)"
                )
                return False

            client = None
            connected = False
            try:
                sar = ProxySarAssembler()

                def _on_disc(cl) -> None:
                    def _clear() -> None:
                        if self._client is cl:
                            self._client = None
                            if self.active_proxy_source == "ha_bluetooth":
                                sess = self.pool.active_session
                                if sess is not None and self.pool.has_active_gatt:
                                    self.active_proxy_mac = sess.ble_mac
                                    self.active_proxy_source = "esphome_pool"
                                else:
                                    self.active_proxy_mac = ""
                                    self.active_proxy_source = ""
                            self._wake_gatt_loop()
                            self._notify_listeners()

                    self.hass.loop.call_soon_threadsafe(_clear)

                client = await bleak_retry_connector.establish_connection(
                    _BleakClientCls,
                    fresh_dev,
                    f"xiaomi_mesh_{mac}",
                    disconnected_callback=_on_disc,
                )
                connected = True

                def _on_notify(_sender, data: bytearray) -> None:
                    self.hass.loop.call_soon_threadsafe(self._process_gatt_chunk, sar, bytes(data))

                await asyncio.wait_for(
                    client.start_notify(GATT_PROXY_DATA_OUT_UUID, _on_notify),
                    timeout=_GATT_WRITE_TIMEOUT_S,
                )

                # Explicit 0x2902 CCCD descriptor write for ESPHome/BlueZ interoperability
                services = getattr(client, "services", None)
                if services is not None:
                    for svc in services:
                        for ch in getattr(svc, "characteristics", ()) or ():
                            if str(getattr(ch, "uuid", "")).lower() == GATT_PROXY_DATA_OUT_UUID:
                                for desc in getattr(ch, "descriptors", ()) or ():
                                    if str(getattr(desc, "uuid", "")).lower().startswith("00002902"):
                                        with contextlib.suppress(Exception):
                                            await asyncio.wait_for(
                                                client.write_gatt_descriptor(desc.handle, b"\x01\x00"),
                                                timeout=4.0,
                                            )

                mtu = int(getattr(client, "mtu_size", 23) or 23)
                filter_pdu = self.mesh.build_proxy_set_filter_type_pdu(PROXY_FILTER_BLACKLIST)
                if filter_pdu:
                    async with self._tx_lock:
                        try:
                            await asyncio.wait_for(
                                client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, filter_pdu, response=False),
                                timeout=_GATT_WRITE_TIMEOUT_S,
                            )
                        except Exception as exc:  # noqa: BLE001
                            _LOGGER.debug(
                                "Proxy Config Blacklist filter write ignored on %s: %s",
                                mac,
                                exc,
                            )

                self._client = client
                self.active_proxy_mac = mac
                self.active_proxy_source = "ha_bluetooth"
                self.last_gatt_error = ""
                self._cand_backoff.pop(mac, None)
                self._schedule_runtime_save()
                _LOGGER.info(
                    "Connected to Xiaomi Mesh GATT Proxy %s via HA Bluetooth (RSSI %d dBm, MTU %d)",
                    mac,
                    rssi,
                    mtu,
                )
                self._notify_listeners()
                await self._restart_initial_sync()
                return True
            except asyncio.CancelledError:
                if connected and client is not None:
                    with contextlib.suppress(BaseException):
                        await finish_cleanup(self._safe_disconnect_client(client), grace=_DISCONNECT_TIMEOUT_S)
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_gatt_error = f"{mac}: {exc}"
                _LOGGER.debug("Xiaomi Mesh GATT Proxy connect to %s failed: %s", mac, exc)
                self._record_cand_failure(mac)
                if self._client is client:
                    self._client = None
                if connected and client is not None:
                    await self._safe_disconnect_client(client)
                return False

    async def _gatt_loop(self) -> None:
        wake = self._gatt_wake
        last_prune = time.monotonic()
        while self._running:
            try:
                is_connected = self._has_any_gatt()
                wait_s = 15.0 if is_connected else 2.0
                if wake is not None:
                    wake.clear()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(wake.wait(), timeout=wait_s)
                else:
                    await asyncio.sleep(wait_s)
            except asyncio.CancelledError:
                return
            if not self._running:
                return
            self._sync_repair_issues()
            if not self.mesh.keys_ready or self._provisioning:
                continue

            now = time.monotonic()
            if (now - last_prune) >= 30.0:
                self._prune_proxy_caches(now)
                last_prune = now

            # While GATT is connected, skip HA Bluetooth full discovery scans and ECB loops
            if self._has_ha_bleak_gatt():
                continue
            if self.pool.has_active_gatt and self.pool.active_session is not None:
                self.active_proxy_mac = self.pool.active_session.ble_mac
                self.active_proxy_source = "esphome_pool"
                continue

            if self.active_proxy_source == "ha_bluetooth":
                self.active_proxy_mac = ""
                self.active_proxy_source = ""

            # Refresh HA Bluetooth candidates only while disconnected
            self._refresh_bt_discovered(include_raw=False)
            self._recheck_node_identity_matches()

            cands = self._select_ha_candidates(ignore_backoff=False)
            if not cands:
                continue
            mac, ble_dev, rssi = cands[0]
            try:
                ok = await asyncio.wait_for(self._connect_ha_bleak_candidate(mac, ble_dev, rssi), timeout=15.0)
            except asyncio.CancelledError:
                return
            except TimeoutError:
                self._record_cand_failure(mac)
                ok = False
            if not ok:
                await asyncio.sleep(1.5)

    async def async_ensure_gatt_connected(self, timeout: float = 8.0, *, prefer_mac: str = "") -> bool:
        """Establish an active `0x1828` GATT Proxy connection strictly bounded by `timeout`."""
        if not self.mesh.keys_ready:
            return False
        if self._has_any_gatt():
            return True

        deadline = time.monotonic() + max(1.0, float(timeout))
        self._refresh_bt_discovered(include_raw=False)
        self._recheck_node_identity_matches()

        cands = self._select_ha_candidates(prefer_mac=prefer_mac, ignore_backoff=False)
        if not cands:
            cands = self._select_ha_candidates(prefer_mac=prefer_mac, ignore_backoff=True)
        for mac, ble_dev, rssi in cands[:2]:
            rem = deadline - time.monotonic()
            if rem <= 0.25:
                break
            try:
                if await asyncio.wait_for(self._connect_ha_bleak_candidate(mac, ble_dev, rssi), timeout=rem):
                    return True
            except TimeoutError:
                self.last_gatt_error = f"{mac}: GATT connect timed out"
                self._record_cand_failure(mac)

        rem = deadline - time.monotonic()
        if self.pool.running and rem > 0.25:
            return await self.pool.wait_for_gatt_ready(timeout=rem, prefer_mac=prefer_mac)
        return self._has_any_gatt()

    async def _async_initial_sync(self) -> None:
        try:
            await asyncio.sleep(0.5)
            for did in list(self.mesh.devices_by_did.keys()):
                if not self._running or not self._has_any_gatt():
                    break
                dev = self.mesh.devices_by_did.get(did)
                if dev is None or not self.is_device_exposed(dev) or dev.pri_address <= 0 or dev.is_group:
                    continue
                await self.async_query_device_state(did)
                await asyncio.sleep(0.15)
        except asyncio.CancelledError:
            return

    def _dispatch_waiters(self, evt: dict) -> None:
        if not self._event_waiters:
            return
        kind = str(evt.get("kind") or "")
        src = evt.get("src")
        rem: list[tuple[str, int, asyncio.Future[dict]]] = []
        for w_kind, w_src, fut in self._event_waiters:
            if fut.done():
                continue
            if w_kind == kind and (w_src == 0 or w_src == src):
                fut.set_result(evt)
            else:
                rem.append((w_kind, w_src, fut))
        self._event_waiters = rem

    @callback
    def _schedule_pending_segment_acks(self) -> None:
        if not self._running or not self._has_any_gatt():
            return
        acks = self.mesh.pop_pending_segment_acks()
        if not acks:
            return
        self._spawn_bg_task(
            self._async_send_segment_acks(acks),
            name=f"esphome_xiaomi_mesh_seg_ack_{self.entry.entry_id}",
        )

    async def _async_send_segment_acks(self, ack_pdus: list[bytes]) -> None:
        if not ack_pdus:
            return
        if self._has_ha_bleak_gatt():
            async with self._tx_lock:
                client = self._client
                if client is not None and getattr(client, "is_connected", False):
                    try:
                        mtu = int(getattr(client, "mtu_size", 23) or 23)
                        chunks = [
                            chunk
                            for ack_pdu in ack_pdus
                            for chunk in sar_encode(PROXY_MSG_NETWORK, ack_pdu, mtu=mtu)
                        ]
                        for idx, chunk in enumerate(chunks):
                            if idx > 0:
                                await asyncio.sleep(0.012)
                            await asyncio.wait_for(
                                client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False),
                                timeout=_GATT_WRITE_TIMEOUT_S,
                            )
                        self._schedule_runtime_save()
                        return
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.debug("Best-effort HA Bleak Segment Ack TX failed: %s", exc)
                        return
        if self.pool.running and self.pool.has_active_gatt:
            with contextlib.suppress(Exception):
                await self.pool.send_mesh_pdus_detailed(ack_pdus, prefer_adv_fallback=False)
                self._schedule_runtime_save()

    @callback
    def _process_gatt_chunk(self, sar: ProxySarAssembler, data: bytes) -> None:
        assembled = sar.feed(data)
        if assembled is None:
            return
        mtype, payload = assembled
        changed_dids: dict[str, bool] = {}
        now = time.monotonic()
        for evt in self.mesh.ingest_proxy_pdu(mtype, payload):
            kind = str(evt.get("kind") or "")
            self._dispatch_waiters(evt)
            if kind == "mesh_beacon":
                self._schedule_runtime_save(force=True)
                continue
            ok, did, need_disc = self._apply_resolved_event_did_info(evt, now)
            if ok and did:
                changed_dids[did] = changed_dids.get(did, False) or need_disc
        self._schedule_pending_segment_acks()
        for did, need_disc in changed_dids.items():
            self._notify_listeners(did=did, discover=need_disc)

    async def _wait_mesh_event(self, kind: str, src: int = 0, timeout: float = 4.0) -> dict | None:
        fut: asyncio.Future[dict] = self.hass.loop.create_future()
        waiter = (kind, int(src), fut)
        self._event_waiters.append(waiter)
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            return None
        finally:
            if waiter in self._event_waiters:
                self._event_waiters.remove(waiter)

    async def _send_raw_mesh_pdus(self, pdus: list[bytes]) -> bool:
        if not pdus or not self._has_ha_bleak_gatt():
            return False
        async with self._tx_lock:
            client = self._client
            if client is None or not getattr(client, "is_connected", False):
                return False
            try:
                mtu = int(getattr(client, "mtu_size", 23) or 23)
                chunks = [
                    chunk
                    for net_pdu in pdus
                    for chunk in sar_encode(PROXY_MSG_NETWORK, net_pdu, mtu=mtu)
                ]
                for idx, chunk in enumerate(chunks):
                    if idx > 0:
                        await asyncio.sleep(0.012)
                    await asyncio.wait_for(
                        client.write_gatt_char(GATT_PROXY_DATA_IN_UUID, chunk, response=False),
                        timeout=_GATT_WRITE_TIMEOUT_S,
                    )
                self._schedule_runtime_save()
                return True
            except Exception as exc:  # noqa: BLE001
                self.last_gatt_error = f"GATT 写入失败: {exc}"
                _LOGGER.warning("Failed writing Mesh GATT Proxy command: %s", exc)
                if self._client is client:
                    mac = self.active_proxy_mac
                    self._client = None
                    if self.active_proxy_source == "ha_bluetooth":
                        self.active_proxy_mac = ""
                        self.active_proxy_source = ""
                    if mac:
                        self._record_cand_failure(mac)
                    self._wake_gatt_loop()
                    self._notify_listeners()
                await self._safe_disconnect_client(client)
                return False

    async def _send_via_ha_esphome_adv_service(self, pdus: list[bytes]) -> bool:
        esphome_svcs = self.hass.services.async_services_for_domain("esphome")
        adv_svcs = [name for name in esphome_svcs if str(name).endswith("_send_mesh_pdu")]
        if not adv_svcs:
            return False

        async def _call_one(svc_name: str) -> bool:
            try:
                ok_one = False
                for net_pdu in pdus:
                    await asyncio.wait_for(
                        self.hass.services.async_call(
                            "esphome",
                            svc_name,
                            {"pdu_hex": net_pdu.hex()},
                            blocking=True,
                        ),
                        timeout=5.0,
                    )
                    ok_one = True
                return ok_one
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("HA esphome.%s call failed: %s", svc_name, exc)
                return False

        results = await asyncio.gather(*(_call_one(name) for name in adv_svcs), return_exceptions=True)
        sent_any = any(res is True for res in results)
        if sent_any:
            self._schedule_runtime_save()
        return sent_any

    async def _send_any_mesh_pdus(
        self,
        pdus: list[bytes],
        *,
        prefer_mac: str = "",
        allow_on_demand: bool = True,
    ) -> tuple[bool, str]:
        if not pdus:
            return False, "无法构造加密 Mesh 指令包（请检查 NetKey/AppKey 与设备地址）"

        # 1. Existing HA Bleak GATT Proxy session
        if await self._send_raw_mesh_pdus(pdus):
            return True, "ha_gatt_proxy"

        # 2. Existing direct ESPHome :6053 GATT Proxy session
        if self.pool.running and self.pool.active_session is not None:
            ok, _bearer, detail = await self.pool.send_mesh_pdus_detailed(pdus, prefer_adv_fallback=False)
            if ok:
                self._schedule_runtime_save()
                return True, detail

        # 3. On-demand GATT Proxy connection (handles initial startup / idle proxy disconnect)
        if allow_on_demand and await self.async_ensure_gatt_connected(timeout=8.0, prefer_mac=prefer_mac):
            if await self._send_raw_mesh_pdus(pdus):
                return True, "ha_gatt_proxy"
            if self.pool.running:
                ok, _bearer, detail = await self.pool.send_mesh_pdus_detailed(pdus, prefer_adv_fallback=False)
                if ok:
                    self._schedule_runtime_save()
                    return True, detail

        # 4. 0x2A ADV-Bearer TX fallback (direct :6053 ExecuteService + HA native esphome service)
        if self.pool.running:
            ok, _bearer, detail = await self.pool.send_mesh_pdus_detailed(pdus, prefer_adv_fallback=True)
            if ok:
                self._schedule_runtime_save()
                return True, detail

        if await self._send_via_ha_esphome_adv_service(pdus):
            return True, "ha_esphome_adv_0x2a"

        # 5. Build clear diagnostic reason for UI notification
        reasons: list[str] = ["no active Mesh GATT Proxy connection"]
        if not self._proxy_candidates and self.pool.candidate_count == 0:
            own_nid = self.mesh.network_id.hex() if self.mesh.keys_ready else "unset"
            mismatched, own_mismatched, own_labels = self.mismatched_network_details()
            if own_mismatched:
                reasons.append(
                    f"own device 0x1828 NetworkID mismatch (device {', '.join(own_labels[:2])} vs configured {own_nid}) "
                    "— re-scan with the Mi Home owner account or import this home's real NetKey/AppKey"
                )
            elif mismatched and self.mesh.rx_adv_pdus > 0:
                reasons.append(
                    f"configured NetKey (NetworkID {own_nid}) already decrypts 0x2A states, so nearby 0x1828 "
                    f"({', '.join(mismatched[:2])}) belongs to another/neighbor Mesh network; your own devices are not "
                    "advertising 0x1828 GATT Proxy — add a same-network 0x1828 constant-power Mesh node or flash "
                    "xiaomi_mesh_adv on an ESP32 for 0x2A TX"
                )
            elif mismatched:
                reasons.append(
                    f"nearby 0x1828 NetworkID ({', '.join(mismatched[:2])}) differs from configured NetKey "
                    f"(NetworkID {own_nid}) — verify whether that 0x1828 node is your own device (if so, re-scan "
                    "with the Mi Home owner account / import real NetKey) or a neighbor's device (if your switch does "
                    "not advertise 0x1828, add a same-network 0x1828 node or ESP32 xiaomi_mesh_adv)"
                )
            elif self._bt_scanner_count() == 0 and not self.direct_proxies_online:
                reasons.append("0 active HA Bluetooth scanners and 0 direct :6053 ESPHome proxies online")
            elif self.mesh.rx_adv_pdus > 0:
                reasons.append(
                    f"receiving 0x2A states (NetworkID {own_nid}) but no matching 0x1828 GATT Proxy seen nearby "
                    "— add a same-network 0x1828 constant-power Mesh node or flash xiaomi_mesh_adv on an ESP32"
                )
            else:
                reasons.append(
                    f"no matching 0x1828 Mesh GATT Proxy advertisements seen nearby (configured NetworkID {own_nid})"
                )
        elif self.last_gatt_error or self.pool.last_gatt_error:
            reasons.append(self.last_gatt_error or self.pool.last_gatt_error)
        return False, "; ".join(reasons)

    def _try_bind_mac_from_seen(self, dev: MeshDevice) -> bool:
        """If a MAC-only device already transmitted a 0x2A frame, bind its unicast `src` now."""
        if dev.pri_address > 0 or not dev.mac:
            return dev.pri_address > 0
        target_mac = dev.mac.strip().upper()
        matched_srcs: list[int] = []
        for src, (_ttl, seen_mac, _ts) in list(self._src_best_ttl.items()):
            if seen_mac.strip().upper() == target_mac and 1 <= src <= 0x7FFF:
                occ = self.mesh.addr_to_dev.get(src)
                if occ is None or occ[0].did == dev.did:
                    matched_srcs.append(src)
        for src in self.pool.find_srcs_for_mac(target_mac):
            occ = self.mesh.addr_to_dev.get(src)
            if occ is None or occ[0].did == dev.did:
                matched_srcs.append(src)
        if not matched_srcs:
            return False
        dev.pri_address = min(matched_srcs)
        self.mesh.register_device(dev)
        self._runtime_dirty = True
        self._schedule_runtime_save()
        return True

    def _cancel_pending_verify(self, key: tuple[str, int, int]) -> None:
        pending = self._pending_cmd_verify.pop(key, None)
        if pending is not None and pending.task is not None and not pending.task.done():
            pending.task.cancel()

    def _cancel_device_verifies(self, did: str) -> None:
        for key in [k for k in self._pending_cmd_verify if k[0] == did]:
            self._cancel_pending_verify(key)

    async def _async_verify_command(self, pending: _PendingCommandVerify) -> None:
        key = (pending.did, pending.siid, pending.piid)

        def _still_active() -> bool:
            return (
                self._running
                and self._pending_cmd_verify.get(key) is pending
                and key not in self._coalesced_writes
            )

        try:
            if not _still_active():
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(pending.event.wait(), timeout=self._cmd_verify_wait_s)
            if pending.matched:
                self._cmd_verify_stats["confirmed"] += 1
                return
            if not _still_active():
                return

            retried_any = False
            for attempt in range(1, self.command_retries + 1):
                if not _still_active() or pending.matched:
                    break
                lock = self._write_locks.setdefault(pending.did, asyncio.Lock())
                async with lock:
                    if not _still_active() or pending.matched:
                        break
                    dev = self.mesh.devices_by_did.get(pending.did)
                    if dev is None or dev.pri_address <= 0 or dev.is_group:
                        return
                    pdus = self.mesh.build_set_property_pdus(
                        pending.did, pending.siid, pending.piid, pending.target, ack=True, dual_fallback=True
                    )
                    if not pdus:
                        break
                    pending.received_any = False
                    ok, detail = await self._send_any_mesh_pdus(
                        pdus, prefer_mac=dev.mac, allow_on_demand=True
                    )
                    if ok:
                        retried_any = True
                        self._cmd_verify_stats["retries"] += 1
                        _LOGGER.debug(
                            "Mesh command verify retry %d/%d for %s (%d:%d=%r) via %s",
                            attempt,
                            self.command_retries,
                            dev.name or pending.did,
                            pending.siid,
                            pending.piid,
                            pending.target,
                            detail,
                        )
                if pending.matched:
                    self._cmd_verify_stats["confirmed"] += 1
                    self._cmd_verify_stats["recovered"] += 1
                    return
                if not _still_active():
                    return
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(pending.event.wait(), timeout=self._cmd_verify_wait_s)
                if pending.matched:
                    self._cmd_verify_stats["confirmed"] += 1
                    self._cmd_verify_stats["recovered"] += 1
                    return

            if not _still_active() or pending.matched:
                return

            # Final fallback GET query to reconcile true device state
            lock = self._write_locks.setdefault(pending.did, asyncio.Lock())
            async with lock:
                if not _still_active() or pending.matched:
                    return
                dev = self.mesh.devices_by_did.get(pending.did)
                if dev is None or dev.pri_address <= 0 or dev.is_group:
                    return
                get_pdus = self.mesh.build_get_property_pdus(
                    pending.did, pending.siid, pending.piid, dual_fallback=True
                )
                if get_pdus:
                    pending.received_any = False
                    q_ok, _q_detail = await self._send_any_mesh_pdus(
                        get_pdus, prefer_mac=dev.mac, allow_on_demand=False
                    )
                    if q_ok:
                        self._cmd_verify_stats["queries"] += 1

            if pending.matched:
                self._cmd_verify_stats["confirmed"] += 1
                if retried_any:
                    self._cmd_verify_stats["recovered"] += 1
                return
            if not _still_active():
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(pending.event.wait(), timeout=self._cmd_verify_get_wait_s)
            if pending.matched:
                self._cmd_verify_stats["confirmed"] += 1
                if retried_any:
                    self._cmd_verify_stats["recovered"] += 1
            elif pending.received_any and _still_active():
                self._cmd_verify_stats["mismatches"] += 1
                dev = self.mesh.devices_by_did.get(pending.did)
                if dev is not None:
                    dev.last_values[(pending.siid, pending.piid)] = pending.last_reported
                    self._notify_listeners(did=pending.did, discover=False)
                _LOGGER.warning(
                    "Mesh command %s (%d:%d=%r) unconfirmed after %d retries; device reported %r",
                    dev.name if dev is not None else pending.did,
                    pending.siid,
                    pending.piid,
                    pending.target,
                    self.command_retries,
                    pending.last_reported,
                )
        except asyncio.CancelledError:
            return
        finally:
            if self._pending_cmd_verify.get(key) is pending:
                self._pending_cmd_verify.pop(key, None)

    async def _exec_set_property_detailed(
        self, did: str, siid: int, piid: int, value: object
    ) -> tuple[bool, str]:
        dev = self.mesh.devices_by_did.get(did)
        if dev is None:
            return False, f"device {did} not registered"
        is_grp = dev.is_group
        key = (did, siid, piid)
        self._cancel_pending_verify(key)
        pending: _PendingCommandVerify | None = None
        if self.command_verify and not is_grp and self._running:
            self._cmd_verify_token += 1
            pending = _PendingCommandVerify(
                token=self._cmd_verify_token,
                did=did,
                siid=siid,
                piid=piid,
                target=value,
                category=dev.category,
                event=asyncio.Event(),
            )
            self._pending_cmd_verify[key] = pending
        pdus = self.mesh.build_set_property_pdus(
            did, siid, piid, value, ack=not is_grp, dual_fallback=True
        )
        ok, detail = await self._send_any_mesh_pdus(
            pdus, prefer_mac="" if is_grp else dev.mac, allow_on_demand=True
        )
        if not ok:
            if pending is not None and self._pending_cmd_verify.get(key) is pending:
                self._pending_cmd_verify.pop(key, None)
            return False, detail
        if pending is not None and pending.matched:
            if self._pending_cmd_verify.get(key) is pending:
                self._pending_cmd_verify.pop(key, None)
            self._cmd_verify_stats["confirmed"] += 1
            return True, detail
        dev.last_values[(siid, piid)] = value
        self._notify_listeners(did=did, discover=False)
        if pending is not None and self._running:
            pending.task = self._spawn_bg_task(
                self._async_verify_command(pending),
                name=f"esphome_xiaomi_mesh_verify_{did}_{siid}_{piid}",
            )
        elif pending is not None and self._pending_cmd_verify.get(key) is pending:
            self._pending_cmd_verify.pop(key, None)
        return True, detail

    async def async_set_property_detailed(
        self, did: str, siid: int, piid: int, value: object
    ) -> tuple[bool, str]:
        """Send an encrypted Mesh property write with per-device serialization & write coalescing."""
        if not self.mesh.keys_ready:
            return False, "Mesh NetKey/AppKey not configured"
        dev = self.mesh.devices_by_did.get(did)
        if dev is None:
            return False, f"device {did} not registered"
        if dev.pri_address <= 0 and not self._try_bind_mac_from_seen(dev):
            return (
                False,
                f"{dev.name or did} has no Mesh unicast address yet — press the physical switch once to auto-bind or set Primary Unicast Address in Configure",
            )

        lock = self._write_locks.setdefault(did, asyncio.Lock())
        # Fast uncontended path: execute immediately with zero extra task overhead
        if not lock.locked():
            async with lock:
                return await self._exec_set_property_detailed(did, siid, piid, value)

        # Contended path: coalesce rapid slider/control writes per (did, siid, piid) to latest value
        key = (did, siid, piid)
        fut: asyncio.Future[tuple[bool, str]] = self.hass.loop.create_future()
        pending = self._coalesced_writes.get(key)
        if pending is not None:
            pending[0] = value
            pending[1].append(fut)
            return await fut

        pending = [value, [fut]]
        self._coalesced_writes[key] = pending

        async def _flush_coalesced() -> None:
            try:
                async with lock:
                    cur = self._coalesced_writes.pop(key, None)
                    if cur is None:
                        return
                    val_to_send, waiters = cur
                    if all(w.cancelled() for w in waiters):
                        return
                    res = await self._exec_set_property_detailed(did, siid, piid, val_to_send)
                    for w in waiters:
                        if not w.done():
                            w.set_result(res)
            except BaseException as exc:  # noqa: BLE001
                cur = self._coalesced_writes.pop(key, None)
                waiters = cur[1] if cur is not None else pending[1]
                for w in waiters:
                    if not w.done():
                        w.set_exception(exc)

        self._spawn_bg_task(_flush_coalesced(), name=f"esphome_xiaomi_mesh_tx_{did}_{siid}_{piid}")
        return await fut

    async def async_send_miot_set(
        self, did: str, siid: int, piid: int, value: object
    ) -> tuple[bool, str]:
        """Alias for `async_set_property_detailed` supporting both unicast and group Mesh devices."""
        return await self.async_set_property_detailed(did, siid, piid, value)

    async def async_send_group_command_detailed(
        self,
        group_addr: int,
        *,
        siid: int = 2,
        piid: int = 1,
        value: Any = True,
        props: list[tuple[int, int, Any]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_color: tuple[int, int, int] | Sequence[int] | None = None,
    ) -> tuple[bool, str]:
        """Send unacknowledged AppKey-encrypted Mesh group multicast PDUs (`0xC000..0xFEFF`)."""
        if not self.mesh.keys_ready:
            return False, "Mesh NetKey/AppKey not configured"
        try:
            addr = int(group_addr)
        except (TypeError, ValueError):
            return False, f"invalid Mesh group address: {group_addr!r}"
        if not is_group_address(addr):
            return False, f"invalid Mesh group address: 0x{addr:04X} (expected 0xC000..0xFEFF)"
        rgb_u32: int | None = None
        if rgb_color is not None:
            if isinstance(rgb_color, (str, bytes)) or len(rgb_color) != 3:
                return False, f"invalid rgb_color: {rgb_color!r}"
            try:
                r, g, b = (max(0, min(255, int(c))) for c in rgb_color)
            except (TypeError, ValueError):
                return False, f"invalid rgb_color: {rgb_color!r}"
            rgb_u32 = (r << 16) | (g << 8) | b
        pdus = self.mesh.build_group_command_pdus(
            addr,
            siid=siid,
            piid=piid,
            value=value,
            props=props,
            onoff=onoff,
            brightness_pct=brightness_pct,
            color_temp_k=color_temp_k,
            rgb_u32=rgb_u32,
        )
        if not pdus:
            return False, f"unable to build Mesh group command for 0x{addr:04X}"
        ok, detail = await self._send_any_mesh_pdus(pdus, allow_on_demand=True)
        if ok:
            for dev in list(self.mesh.devices_by_did.values()):
                if dev.pri_address != addr:
                    continue
                if onoff is not None:
                    dev.last_values[(2, 1)] = bool(onoff)
                if brightness_pct is not None:
                    dev.last_values[(2, 2)] = max(0, min(100, int(brightness_pct)))
                if color_temp_k is not None:
                    dev.last_values[(2, 3)] = max(800, min(20000, int(color_temp_k)))
                if rgb_u32 is not None:
                    dev.last_values[(int(siid), 4)] = rgb_u32
                if props is not None:
                    for p_siid, p_piid, p_val in props:
                        dev.last_values[(int(p_siid), int(p_piid))] = p_val
                elif onoff is None and brightness_pct is None and color_temp_k is None and rgb_u32 is None:
                    dev.last_values[(int(siid), int(piid))] = value
                self._notify_listeners(did=dev.did, discover=False)
        return ok, detail

    async def async_send_group_command(
        self,
        group_addr: int,
        *,
        siid: int = 2,
        piid: int = 1,
        value: Any = True,
        props: list[tuple[int, int, Any]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_color: tuple[int, int, int] | Sequence[int] | None = None,
    ) -> bool:
        """Send unacknowledged Mesh group multicast command (`0xC000..0xFEFF`); returns True on TX success."""
        ok, _detail = await self.async_send_group_command_detailed(
            group_addr,
            siid=siid,
            piid=piid,
            value=value,
            props=props,
            onoff=onoff,
            brightness_pct=brightness_pct,
            color_temp_k=color_temp_k,
            rgb_color=rgb_color,
        )
        return ok

    async def async_query_device_state(self, did: str) -> bool:
        """Send `GET` queries for a device's primary properties, aborting early if GATT drops."""
        dev = self.mesh.devices_by_did.get(did)
        if dev is None or not self.mesh.keys_ready or dev.pri_address <= 0 or dev.is_group:
            return False
        props = list(default_query_props(dev.category, dev.ele_num, spec=dev.spec))
        if dev.category == "climate" and dev.spec is None:
            for fallback_prop in ((2, 1), (2, 2), (2, 4)):
                if fallback_prop not in props:
                    props.append(fallback_prop)
        if dev.category in ("switch", "plug"):
            seen_p = set(props)
            for siid in dev.switch_siids():
                if (siid, 1) not in seen_p:
                    props.append((siid, 1))
                    seen_p.add((siid, 1))
        sent_any = False
        for siid, piid in props:
            if not self._running:
                break
            pdus = self.mesh.build_get_property_pdus(did, siid, piid, dual_fallback=True)
            ok, _detail = await self._send_any_mesh_pdus(
                pdus, prefer_mac=dev.mac, allow_on_demand=False
            )
            if ok:
                sent_any = True
            elif not self._has_any_gatt():
                break
        return sent_any

    async def async_remove_device_identifiers(self, identifiers: set[str]) -> None:
        """Remove Mesh (`did`) or MiBeacon (`ble_<mac>`) devices from runtime, Store, and ConfigEntry."""
        mesh_dids = {ident for ident in identifiers if ident and not ident.startswith("ble_")}
        mibeacon_ids = {ident.lower() for ident in identifiers if ident.startswith("ble_")}

        for did in mesh_dids:
            self._cancel_device_verifies(did)
            self.mesh.remove_device(did)
            self.suppressed_dids.add(did)
            self._write_locks.pop(did, None)
            self._did_listeners.pop(did, None)

        removed_macs = [
            mac
            for mac in list(self._mibeacon_keys.keys())
            if f"ble_{mac.replace(':', '').lower()}" in mibeacon_ids
        ]
        for mac in removed_macs:
            self._mibeacon_keys.pop(mac, None)
            self._mibeacon_key_bytes.pop(mac, None)
            self._mibeacon_placeholder_macs.discard(mac)
            self._mibeacon_counters.discard(mac)
            self.mibeacon_states.pop(mac, None)
            self.mibeacon_seen_keys.pop(mac, None)
            self._mibeacon_last_cnt.pop(mac, None)
            self._mac_listeners.pop(mac, None)
            self._mibeacon_action_listeners.pop(mac, None)

        new_data = strip_device_identifiers_from_config(dict(self.entry.data), mesh_dids, mibeacon_ids)
        new_options = strip_device_identifiers_from_config(dict(self.entry.options), mesh_dids, mibeacon_ids)

        self._suppress_reload = True
        try:
            update_config_entry_data(self.hass, self.entry, new_data, new_options)
        finally:
            self._suppress_reload = False

        if self.mesh.keys_ready or removed_macs:
            await self.async_save_runtime_state()
        self._notify_listeners()

    async def async_update_mesh_device(self, did: str, updates: Mapping[str, Any]) -> bool:
        """Update an existing Mesh device's metadata/address in runtime state and ConfigEntry."""
        dev = self.mesh.devices_by_did.get(did)
        if dev is None or not isinstance(updates, Mapping):
            return False

        valid_cats = {"switch", "plug", "light", "dimmer", "cct_light", "sensor", "curtain", "climate"}
        valid_protos = {"auto", "sig", "miot"}

        new_name = str(updates.get("name", dev.name)).strip() or dev.name
        new_cat = str(updates.get("category", dev.category)).strip().lower()
        if "category" in updates and new_cat not in valid_cats:
            return False
        new_proto = str(updates.get("proto", dev.proto)).strip().lower()
        if "proto" in updates and new_proto not in valid_protos:
            return False

        new_pri = dev.pri_address
        if "pri_address" in updates:
            raw_pri = updates["pri_address"]
            if raw_pri in ("", None, 0):
                new_pri = 0
            else:
                parsed_pri = parse_mesh_address(raw_pri, allow_group=True)
                if parsed_pri == 0:
                    return False
                new_pri = parsed_pri

        raw_ele = updates.get("ele_num", updates.get("channels", dev.ele_num))
        try:
            new_ele = max(1, min(16, int(raw_ele)))
        except (TypeError, ValueError):
            return False
        if is_group_address(new_pri):
            new_ele = 1

        new_mac = dev.mac
        if "mac" in updates:
            raw_mac = str(updates["mac"] or "").strip()
            if raw_mac:
                norm = normalize_mac(raw_mac)
                if not norm:
                    return False
                new_mac = norm
            else:
                new_mac = ""

        if new_pri == 0 and not new_mac:
            return False

        if 1 <= new_pri <= 0x7FFF:
            for off in range(new_ele):
                addr = new_pri + off
                if addr > 0x7FFF or addr == self.mesh.unicast_address:
                    return False
                occ = self.mesh.addr_to_dev.get(addr)
                if occ is not None and occ[0].did != dev.did:
                    return False

        new_model = str(updates.get("model", dev.model)).strip()[:64]
        new_urn = str(updates.get("urn", dev.urn)).strip()[:128]
        model_changed = new_model != dev.model or new_urn != dev.urn

        dev.name = new_name[:64]
        dev.category = new_cat if new_cat in valid_cats else dev.category
        dev.proto = new_proto if new_proto in valid_protos else dev.proto
        dev.pri_address = new_pri
        dev.ele_num = new_ele
        dev.mac = new_mac
        dev.model = new_model
        dev.urn = new_urn
        dev.saved = True
        self.suppressed_dids.discard(did)
        self.mesh.register_device(dev)
        if model_changed:
            dev.spec = None
            self._attach_cached_spec(dev)
        if dev.mac:
            self._watch_raw_adv_mac(dev.mac)

        new_data = dict(self.entry.data)
        new_options = dict(self.entry.options)
        target_cfg = new_options if isinstance(new_options.get(CONF_DEVICES), list) else new_data
        existing_list = [dict(d) for d in (target_cfg.get(CONF_DEVICES) or []) if isinstance(d, dict)]
        updated_item = {
            "did": dev.did,
            "name": dev.name,
            "mac": dev.mac,
            "pdid": dev.pdid,
            "model": dev.model,
            "urn": dev.urn,
            "pri_address": dev.pri_address,
            "category": dev.category,
            "ele_num": dev.ele_num,
            "mesh_type": dev.mesh_type,
            "proto": dev.proto,
            "dev_key": dev.dev_key,
        }
        replaced = False
        for idx, item in enumerate(existing_list):
            if str(item.get("did") or "") == did:
                existing_list[idx] = {**item, **updated_item}
                replaced = True
                break
        if not replaced:
            existing_list.append(updated_item)
        if target_cfg is new_data and not isinstance(new_data.get(CONF_DEVICES), list):
            new_options[CONF_DEVICES] = existing_list
        else:
            target_cfg[CONF_DEVICES] = existing_list

        self._suppress_reload = True
        try:
            update_config_entry_data(self.hass, self.entry, new_data, new_options)
        finally:
            self._suppress_reload = False

        if self.mesh.keys_ready:
            self._persisted_seq = self.mesh.seq
            self._persisted_iv = self.mesh.iv_index
            self._runtime_dirty = False
            await self._store.async_save(self._serialize_runtime_state())
        self._notify_listeners(did=did)
        return True

    async def async_provision_sig_device(
        self,
        mac: str,
        *,
        pri_address: int,
        category: str = "switch",
    ) -> dict:
        """Provision a standard SIG Mesh `0x1827` PB-GATT device via HA Bluetooth or direct `:6053` proxies."""
        if not self.mesh.keys_ready:
            raise ProvisioningError("Mesh NetKey / AppKey not configured")
        norm_mac = mac.strip().upper()
        if norm_mac in self.all_nearby_unprov_xiaomi and norm_mac not in self.all_nearby_unprov_sig:
            raise ProvisioningError(
                f"{norm_mac} is broadcasting Xiaomi proprietary 0xFE95 unprovisioned Mesh, "
                "not standard SIG 0x1827 PB-GATT; pair once in Mi Home then import NetKey/AppKey"
            )
        ble_dev = self._bt_ble_device_from_address(norm_mac, connectable=True)
        if ble_dev is None and norm_mac in self.nearby_unprov_sig:
            ble_dev = self.nearby_unprov_sig[norm_mac].get("device")

        def _resolve_addr(requested: int, num_elements: int) -> int:
            if all(
                (requested + off) not in self.mesh.addr_to_dev
                and (requested + off) != self.mesh.unicast_address
                for off in range(num_elements)
            ) and requested + num_elements - 1 <= 0x7FFF:
                return requested
            return self.mesh.suggest_next_unicast_address(start=requested, ele_num=num_elements)

        if ble_dev is None and self.pool.running:
            res = await self.pool.provision_pb_gatt(
                norm_mac,
                pri_address=pri_address,
                resolve_address=_resolve_addr,
            )
        elif ble_dev is None:
            raise ProvisioningError(
                f"BLE device {norm_mac} not currently visible via HA Bluetooth or direct ESPHome proxies"
            )
        else:
            async with self._prov_lock:
                self._provisioning = True
                try:
                    q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)

                    def _on_prov_disc(_cl) -> None:
                        def _sig() -> None:
                            with contextlib.suppress(asyncio.QueueFull):
                                q.put_nowait(b"")

                        self.hass.loop.call_soon_threadsafe(_sig)

                    client = await bleak_retry_connector.establish_connection(
                        _BleakClientCls,
                        ble_dev,
                        f"sig_prov_{norm_mac}",
                        disconnected_callback=_on_prov_disc,
                    )
                    try:
                        asm = make_prov_sar_assembler()

                        def _on_prov_notify(_sender, data: bytearray) -> None:
                            assembled = asm.feed(bytes(data))
                            if assembled is not None and assembled[0] == PROXY_MSG_PROV:
                                def _put(item: bytes = assembled[1]) -> None:
                                    with contextlib.suppress(asyncio.QueueFull):
                                        q.put_nowait(item)

                                self.hass.loop.call_soon_threadsafe(_put)

                        await asyncio.wait_for(
                            client.start_notify(GATT_PROV_DATA_OUT_UUID, _on_prov_notify),
                            timeout=_GATT_WRITE_TIMEOUT_S,
                        )
                        mtu = int(getattr(client, "mtu_size", 23) or 23)

                        async def _write_pdu(pdu: bytes) -> None:
                            prov_chunks = frame_prov_pdu(pdu, mtu=mtu)
                            for idx, chunk in enumerate(prov_chunks):
                                if idx > 0:
                                    await asyncio.sleep(0.012)
                                await asyncio.wait_for(
                                    client.write_gatt_char(GATT_PROV_DATA_IN_UUID, chunk, response=False),
                                    timeout=_GATT_WRITE_TIMEOUT_S,
                                )

                        async def _recv_pdu(tmo: float) -> bytes:
                            try:
                                data = await asyncio.wait_for(q.get(), timeout=tmo)
                            except TimeoutError as exc:
                                raise ProvisioningError(f"PB-GATT timeout ({tmo:.0f}s)") from exc
                            if not data:
                                raise ProvisioningError("PB-GATT disconnected during provisioning")
                            return data

                        prov = PbGattProvisioner(
                            net_key=self.mesh.net_key,
                            iv_index=self.mesh.iv_index,
                            pri_address=pri_address,
                            flags=0x02 if self.mesh.iv_update_in_progress else 0x00,
                            resolve_address=_resolve_addr,
                        )
                        res = await prov.run(_write_pdu, _recv_pdu)
                    finally:
                        with contextlib.suppress(BaseException):
                            await finish_cleanup(self._safe_disconnect_client(client), grace=_DISCONNECT_TIMEOUT_S)
                finally:
                    self._provisioning = False

        self.nearby_unprov_sig.pop(norm_mac, None)
        self.mesh.set_device_key(res.pri_address, res.device_key)

        inferred_cat = category
        ele_num = res.ele_num
        configured = False
        if await self.async_ensure_gatt_connected(timeout=10.0, prefer_mac=norm_mac):
            async def _cfg_send(pdus: list[bytes]) -> bool:
                ok, _ = await self._send_any_mesh_pdus(pdus, prefer_mac=norm_mac, allow_on_demand=False)
                return ok

            cfg = await configure_provisioned_node(
                self.mesh,
                pri_address=res.pri_address,
                dev_key=res.device_key,
                ele_num=res.ele_num,
                category=category,
                send_pdus=_cfg_send,
                wait_event=self._wait_mesh_event,
            )
            self._schedule_runtime_save(force=True)
            configured = bool(cfg.get("configured"))
            inferred_cat = str(cfg.get("inferred_category") or category)
            ele_num = int(cfg.get("ele_num") or res.ele_num)

        return {
            "pri_address": res.pri_address,
            "ele_num": ele_num,
            "dev_key": res.device_key.hex(),
            "category": inferred_cat,
            "configured": configured,
        }
