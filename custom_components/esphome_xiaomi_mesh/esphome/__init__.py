"""ESPHome Native API (:6053) client & multi-proxy BLE Mesh pool subpackage."""
from __future__ import annotations

from ._esphome_api import EspHomeApiError, EspHomeProxyClient
from ._esphome_pool import (
    ActiveGattSession,
    EspHomeProxyPool,
    ProxyConfig,
    discover_esphome_mdns,
)

__all__ = [
    "ActiveGattSession",
    "EspHomeApiError",
    "EspHomeProxyClient",
    "EspHomeProxyPool",
    "ProxyConfig",
    "discover_esphome_mdns",
]
