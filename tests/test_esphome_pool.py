"""Loopback multi-proxy RSSI selection, GATT Proxy roaming & 0x2B ADV TX tests."""
from __future__ import annotations

from xiaomi_mesh._split_loader import load_split_part as _load_split_part


import asyncio
import base64
import os
import struct
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from tests.test_esphome_api import FakeEspHomeServer
from xiaomi_mesh.ble_bleak import LocalBleakBackend
from xiaomi_mesh.esphome_api import BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH, FEATURE_STATE_AND_MODE
from xiaomi_mesh.esphome_pool import (
    ActiveGattSession,
    BreakerState,
    ConnectionBackoff,
    EspHomeProxyPool,
    ProxyCandidate,
    ProxyCircuitBreaker,
    ProxyConfig,
    ProxyHealth,
    _is_fake_ip,
    discover_esphome_mdns,
)
from xiaomi_mesh.mesh_crypto import (
    OP_GEN_ONOFF_STATUS,
    OP_MIOT_STATUS,
    PROXY_CFG_SET_FILTER_TYPE,
    PROXY_FILTER_BLACKLIST,
    PROXY_MSG_CONFIG,
    PROXY_MSG_NETWORK,
    MeshDevice,
    MeshEngine,
    decrypt_network_pdu,
    sar_encode,
)


_load_split_part('_test_esphome_pool_testesphomeproxypool_1_1', globals())
_load_split_part('_test_esphome_pool_testesphomeproxypool_2_2', globals())
_load_split_part('_test_esphome_pool_testesphomeproxypool_3_3', globals())
class TestEspHomeProxyPool(_TestEspHomeProxyPoolSplitMixin1, _TestEspHomeProxyPoolSplitMixin2, _TestEspHomeProxyPoolSplitMixin3, unittest.IsolatedAsyncioTestCase):
    pass


if __name__ == "__main__":
    unittest.main()
