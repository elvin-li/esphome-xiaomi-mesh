"""ESPHome Native API (:6053) client & multi-proxy BLE Mesh pool subpackage."""
from __future__ import annotations

from ._esphome_api import EspHomeApiError, EspHomeProxyClient, pb_iter_views
from ._esphome_pool import (
    ActiveGattSession,
    BreakerState,
    EspHomeProxyPool,
    ProxyCircuitBreaker,
    ProxyConfig,
    discover_esphome_mdns,
)

__all__ = [
    "ActiveGattSession",
    "BreakerState",
    "EspHomeApiError",
    "EspHomeProxyClient",
    "EspHomeProxyPool",
    "ProxyCircuitBreaker",
    "ProxyConfig",
    "discover_esphome_mdns",
    "pb_iter_views",
]
