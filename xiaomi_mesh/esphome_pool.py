"""Multi-ESPHome Bluetooth Proxy pool, mDNS auto-discovery & Mesh GATT Proxy manager.

Coordinates 1..N ESPHome `bluetooth_proxy` nodes (`:6053`) simultaneously:
  - Streams raw BLE advertisements (`0xFE95`, `0x1828`, `0x2A`, `0x2B`) from every
    ESP32 in the house into a unified deduplicated pipeline.
  - Ranks Mesh GATT Proxy (`0x1828`) candidates across online proxies by circuit
    breaker health, free BLE slot headroom, EWMA RSSI, rolling success rate, and RTT.
  - Maintains an active GATT Proxy session (`0x2ADD` write / `0x2ADE` notify)
    with encrypted Proxy Configuration Blacklist filter, service-handle caching,
    and automatic failover.
  - Supports active `0x2A` ADV-Bearer TX via ESPHome nodes running the
    optional `xiaomi_mesh_adv` external component (`send_mesh_pdu` service).
  - Includes lightweight stdlib-only mDNS (`_esphomelib._tcp.local.`) scanner with
    QU unicast-response and multicast fallback to auto-discover proxies on the LAN.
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
import enum
import functools
import ipaddress
import logging
import math
import os
import random
import socket
import struct
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

try:
    from .esphome_api import (
        BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH,
        EspHomeApiError,
        EspHomeProxyClient,
        finish_cleanup,
    )
    from .mesh_crypto import (
        GATT_PROV_DATA_IN_UUID,
        GATT_PROV_DATA_OUT_UUID,
        GATT_PROV_SERVICE_UUID,
        GATT_PROXY_DATA_IN_UUID,
        GATT_PROXY_DATA_OUT_UUID,
        GATT_PROXY_SERVICE_UUID,
        PROXY_FILTER_BLACKLIST,
        PROXY_MSG_NETWORK,
        PROXY_MSG_PROV,
        MeshEngine,
        ProxySarAssembler,
        encrypt_network_pdu,
        sar_encode,
    )
    from .mesh_provisioner import (
        PbGattProvisioner,
        ProvisioningError,
        ProvisioningResult,
        frame_prov_pdu,
        make_prov_sar_assembler,
    )
    from .mibeacon import ParsedBleAdv, mac_str_to_int, parse_mibeacon
except ImportError:
    from ..mesh._mesh_crypto import (
        GATT_PROV_DATA_IN_UUID,
        GATT_PROV_DATA_OUT_UUID,
        GATT_PROV_SERVICE_UUID,
        GATT_PROXY_DATA_IN_UUID,
        GATT_PROXY_DATA_OUT_UUID,
        GATT_PROXY_SERVICE_UUID,
        PROXY_FILTER_BLACKLIST,
        PROXY_MSG_NETWORK,
        PROXY_MSG_PROV,
        MeshEngine,
        ProxySarAssembler,
        encrypt_network_pdu,
        sar_encode,
    )
    from ..mesh._mesh_provisioner import (
        PbGattProvisioner,
        ProvisioningError,
        ProvisioningResult,
        frame_prov_pdu,
        make_prov_sar_assembler,
    )
    from ..mesh._mibeacon import ParsedBleAdv, mac_str_to_int, parse_mibeacon
    from ._esphome_api import (
        BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH,
        EspHomeApiError,
        EspHomeProxyClient,
        finish_cleanup,
    )
_load_split_part('_esphome_pool_part_7', globals())
_load_split_part('_esphome_pool_part_8', globals())


_load_split_part('_esphome_pool_esphomeproxypool_1_1', globals())
_load_split_part('_esphome_pool_esphomeproxypool_2_2', globals())
_load_split_part('_esphome_pool_esphomeproxypool_3_3', globals())
_load_split_part('_esphome_pool_esphomeproxypool_4_4', globals())
_load_split_part('_esphome_pool_esphomeproxypool_5_5', globals())
_load_split_part('_esphome_pool_esphomeproxypool_6_6', globals())
class EspHomeProxyPool(_EspHomeProxyPoolSplitMixin1, _EspHomeProxyPoolSplitMixin2, _EspHomeProxyPoolSplitMixin3, _EspHomeProxyPoolSplitMixin4, _EspHomeProxyPoolSplitMixin5, _EspHomeProxyPoolSplitMixin6):
    """Manages multiple ESPHome proxies, GATT Proxy roaming, and BLE advertisement dispatch."""
    def __init__(
        self,
        mesh_engine: MeshEngine,
        *,
        on_mesh_event: Callable[[dict], None] | None = None,
        on_mibeacon_adv: Callable[[str, ParsedBleAdv], None] | None = None,
        on_raw_adv: Callable[[str, ParsedBleAdv], None] | None = None,
        on_gatt_connected: Callable[[ActiveGattSession], None] | None = None,
        on_gatt_disconnected: Callable[[], None] | None = None,
        external_gatt_active: Callable[[], bool] | None = None,
        candidate_ttl_s: float = 45.0,
        nearby_ttl_s: float = 120.0,
        max_gatt_sessions: int = 2,
    ) -> None:
        self.mesh = mesh_engine
        self._on_mesh_event = on_mesh_event
        self._on_mibeacon_adv = on_mibeacon_adv
        self._on_raw_adv = on_raw_adv
        self._on_gatt_connected = on_gatt_connected
        self._on_gatt_disconnected = on_gatt_disconnected
        self._external_gatt_active = external_gatt_active
        self._candidate_ttl_s = candidate_ttl_s
        self._nearby_ttl_s = nearby_ttl_s
        self._max_gatt_sessions = max(1, min(4, int(max_gatt_sessions)))

        self._configs: dict[str, ProxyConfig] = {}
        self._clients: dict[str, EspHomeProxyClient] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._proxy_gen_seq: int = 0
        self._proxy_generations: dict[str, int] = {}
        self._client_generations: dict[str, int] = {}
        self._session_generations: dict[str, int] = {}
        self._bg_tasks: set[asyncio.Task] = set()
        self._breakers: dict[str, ProxyCircuitBreaker] = {}
        self._auth_warned_proxies: set[str] = set()
        self._proxy_health: dict[str, ProxyHealth] = {}
        self._health_seeds: collections.OrderedDict[str, dict[str, float]] = collections.OrderedDict()
        self._gatt_handle_cache: collections.OrderedDict[str, tuple[int, int, int]] = collections.OrderedDict()
        self._candidates: collections.OrderedDict[tuple[str, str], ProxyCandidate] = collections.OrderedDict()
        self._cand_backoff: dict[tuple[str, str], tuple[int, float]] = {}  # (proxy_key, ble_mac) -> (fails, retry_at)
        self._session: ActiveGattSession | None = None
        self._primary_key: str = ""
        self._sessions: dict[str, ActiveGattSession] = {}
        self._device_affinity: collections.OrderedDict[str, DeviceProxyAffinity] = collections.OrderedDict()
        self._last_tx_proxy: collections.OrderedDict[str, tuple[str, str]] = collections.OrderedDict()
        self._tx_diag_history: collections.OrderedDict[str, tuple[str, str]] = collections.OrderedDict()
        self._cluster_primary: str = ""
        self._cluster_secondary: str = ""
        self._cluster_roles: dict[str, str] = {}
        self._cluster_scores: dict[str, float] = {}
        self._cluster_epoch: int = 0
        self._cluster_elected_at: float = 0.0
        self._cluster_reason: str = ""
        self._cluster_cache_ts: float = 0.0
        self._cluster_cache_fp: tuple[Any, ...] | None = None
        self._cluster_cache_result: tuple[str, str] = ("", "")
        self._connect_lock = asyncio.Lock()
        self._prov_lock = asyncio.Lock()
        self._provisioning = False
        self._prov_hook: tuple[str, int, int, asyncio.Queue[bytes], ProxySarAssembler] | None = None
        self._adv_probe_hook: dict[bytes, tuple[str, asyncio.Future[tuple[str, int, str]]]] = {}
        self._event_waiters: set[tuple[str, int, asyncio.Future[dict]]] = set()
        self._running = False
        self._manager_task: asyncio.Task | None = None
        self._gatt_wake: asyncio.Event | None = None
        self._proxy_tx_locks: collections.OrderedDict[str, asyncio.Lock] = collections.OrderedDict()

        # Live nearby BLE / Mesh discovery & diagnostics (O(1) LRU, bounded to 128 entries each)
        self._nearby_proxies: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self._nearby_unprov_sig: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self._nearby_unprov_xiaomi: collections.OrderedDict[str, dict] = collections.OrderedDict()
        self._nearby_mibeacon: collections.OrderedDict[str, dict] = collections.OrderedDict()
        # Track highest-TTL direct 0x2A originator MAC per Mesh src address: src -> (ttl, mac, last_seen)
        self._src_best_ttl: collections.OrderedDict[int, tuple[int, str, float]] = collections.OrderedDict()
        # Bounded per-device, per-proxy EWMA RSSI matrix: dev_key -> {proxy_key -> ProxyRssiSample}
        self._device_proxy_rssi: collections.OrderedDict[str, dict[str, ProxyRssiSample]] = collections.OrderedDict()

        # Stats & diagnostics
        self.adv_total: int = 0
        self.mibeacon_total: int = 0
        self.mesh_adv_total: int = 0
        self.mesh_gatt_rx_total: int = 0
        self.mesh_tx_total: int = 0
        self.last_gatt_error: str = ""
