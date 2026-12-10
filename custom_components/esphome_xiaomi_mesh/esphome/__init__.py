"""ESPHome Native API (:6053) client & multi-proxy BLE Mesh pool subpackage."""
from __future__ import annotations

from ._deploy_gen import (
    BOARD_PROFILES,
    build_offline_component_zip,
    generate_docker_proxy_compose,
    generate_esphome_adv_yaml,
    generate_noise_psk,
)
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
    "BOARD_PROFILES",
    "ActiveGattSession",
    "BreakerState",
    "EspHomeApiError",
    "EspHomeProxyClient",
    "EspHomeProxyPool",
    "ProxyCircuitBreaker",
    "ProxyConfig",
    "build_offline_component_zip",
    "discover_esphome_mdns",
    "generate_docker_proxy_compose",
    "generate_esphome_adv_yaml",
    "generate_noise_psk",
    "pb_iter_views",
]
