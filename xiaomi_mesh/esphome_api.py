"""Pure-Python ESPHome Native API (:6053) client with Bluetooth Proxy & Noise NNpsk0.

Implements ESPHome Native API plaintext and Noise NNpsk0 framing, protobuf wire
helpers, and Bluetooth Proxy / User Service RPCs using stdlib and `cryptography`.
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
import base64
import codecs
import collections
import contextlib
import hashlib
import hmac
import logging
import socket
import struct
import sys
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TypeVar

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

try:
    from ._native_loader import load_native
    from .mibeacon import ParsedBleAdv, mac_int_to_str, parse_raw_ble_adv_fast
except ImportError:
    from ..core._native_loader import load_native
    from ..mesh._mibeacon import ParsedBleAdv, mac_int_to_str, parse_raw_ble_adv_fast
_load_split_part('_esphome_api_part_3', globals())
_load_split_part('_esphome_api_part_4', globals())


# ---------------------------------------------------------------------------
# Async ESPHome Native API Client
# ---------------------------------------------------------------------------

class EspHomeApiError(Exception):
    """Raised on ESPHome API connection, handshake, or GATT errors."""

    def __init__(self, message: str, *, error_code: int = 0) -> None:
        super().__init__(message)
        self.error_code = int(error_code)


_load_split_part('_esphome_api_esphomeproxyclient_1_1', globals())
_load_split_part('_esphome_api_esphomeproxyclient_2_2', globals())
class EspHomeProxyClient(_EspHomeProxyClientSplitMixin1, _EspHomeProxyClientSplitMixin2):
    """Async client for one ESPHome node (`:6053`) with Bluetooth Proxy support."""
    def __init__(
        self,
        host: str,
        port: int = 6053,
        *,
        noise_psk: str = "",
        name: str = "",
        client_info: str = "esphome-xiaomi-mesh",
        on_raw_adv: Callable[[str, ParsedBleAdv], None] | None = None,
        on_gatt_notify: Callable[[str, int, int, bytes], None] | None = None,
        on_disconnect: Callable[[str, str], None] | None = None,
        on_scanner_state: Callable[[str, int, int, int], None] | None = None,
    ) -> None:
        self.host = host.strip()
        self.port = int(port)
        self.noise_psk = noise_psk.strip()
        self.name = name.strip() or f"{self.host}:{self.port}"
        self.client_info = client_info
        self._on_raw_adv = on_raw_adv
        self._on_gatt_notify = on_gatt_notify
        self._on_disconnect = on_disconnect
        self._on_scanner_state = on_scanner_state

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._enc_cs: NoiseCipherState | None = None
        self._dec_cs: NoiseCipherState | None = None
        self._codec: object | None = None
        self._rx_queue: collections.deque[tuple[int, bytes]] = collections.deque()
        self._rx_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._sub_watchdog_task: asyncio.Task | None = None
        self._sub_retry_delays: tuple[float, ...] = _SUBSCRIPTION_RETRY_DELAYS
        self._bg_tasks: set[asyncio.Task] = set()
        self._write_lock = asyncio.Lock()
        self._reader_buf: bytearray | None = None
        self.device_info = EspHomeDeviceInfo(name=self.name)
        self.services: dict[str, EspHomeServiceDef] = {}
        self._sub_max_retries: int = 3
        self.rtt_ms: float | None = None
        self.adv_count: int = 0
        self.bad_adv_addr_dropped: int = 0
        self.last_error: str = ""
        self._ble_connected_addrs: set[int] = set()
        self._peer_disconnecting: bool = False
        self._reset_session_state()

        # Pending request futures & active peripheral BLE connections
        self._pending_one: dict[int, collections.deque[asyncio.Future[bytes]]] = {}
        self._pending_conn: dict[int, asyncio.Future] = {}
        self._pending_services: dict[int, tuple[list[GattService], asyncio.Future]] = {}
        self._pending_write: dict[tuple[int, int], asyncio.Future] = {}
        self._pending_notify: dict[tuple[int, int], asyncio.Future] = {}
        self._pending_list_services: asyncio.Future | None = None
        self._pending_service_calls: dict[int, asyncio.Future[tuple[bool, str]]] = {}
        self._next_service_call_id: int = 1
