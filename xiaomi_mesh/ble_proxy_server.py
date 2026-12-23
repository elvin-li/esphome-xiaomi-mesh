"""Standalone ESPHome Native API (:6053) Bluetooth Proxy server for Linux / N1 / Raspberry Pi.

Exposes a local BlueZ/CoreBluetooth adapter (via `bleak`) and optional Linux raw
HCI `0x2A`/`0x2B` Mesh transport over the standard ESPHome Native API wire protocol
(both Plaintext and `Noise_NNpsk0_25519_ChaChaPoly_SHA256`), allowing Home Assistant
(`esphome_xiaomi_mesh` HACS integration or HA's built-in ESPHome integration) to use
an N1 box or Linux host's onboard/USB Bluetooth over the network with zero
dual-controller/SEQ conflicts.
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
import collections
import contextlib
import ipaddress
import logging
import re
import secrets
import socket
import struct
import sys
import time
import uuid as _uuid_mod
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from . import __version__
from .ble_bleak import _install_macos_autorelease_loop, _trim_seen_devices
from .esphome_api import (
    BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS,
    BLE_PROXY_FEATURE_REMOTE_CACHING,
    BLE_REQ_CONNECT_V3_WITH_CACHE,
    BLE_REQ_CONNECT_V3_WITHOUT_CACHE,
    BLE_REQ_DISCONNECT,
    FEATURE_STATE_AND_MODE,
    MSG_BLE_CONN_FREE_RESP,
    MSG_BLE_CONN_FREE_SUB_REQ,
    MSG_BLE_DEVICE_CONN_RESP,
    MSG_BLE_DEVICE_REQ,
    MSG_BLE_GATT_ERROR_RESP,
    MSG_BLE_GATT_NOTIFY_DATA_RESP,
    MSG_BLE_GATT_NOTIFY_REQ,
    MSG_BLE_GATT_NOTIFY_RESP,
    MSG_BLE_GATT_SERVICES_DONE,
    MSG_BLE_GATT_SERVICES_REQ,
    MSG_BLE_GATT_SERVICES_RESP,
    MSG_BLE_GATT_WRITE_DESC_REQ,
    MSG_BLE_GATT_WRITE_REQ,
    MSG_BLE_GATT_WRITE_RESP,
    MSG_BLE_RAW_ADV_RESP,
    MSG_BLE_SCANNER_STATE_RESP,
    MSG_BLE_SUB_ADV_REQ,
    MSG_CONNECT_REQ,
    MSG_CONNECT_RESP,
    MSG_DEVICE_INFO_REQ,
    MSG_DEVICE_INFO_RESP,
    MSG_DISCONNECT_REQ,
    MSG_DISCONNECT_RESP,
    MSG_EXECUTE_SERVICE_REQ,
    MSG_HELLO_REQ,
    MSG_HELLO_RESP,
    MSG_LIST_ENTITIES_DONE,
    MSG_LIST_ENTITIES_REQ,
    MSG_LIST_ENTITIES_SERVICE_RESP,
    MSG_PING_REQ,
    MSG_PING_RESP,
    NoiseCipherState,
    NoiseNNpsk0Handshake,
    configure_tcp_socket,
    decode_noise_psk,
    finish_cleanup,
    pb_encode_varint,
    pb_field_bytes,
    pb_field_fixed32,
    pb_field_sint32,
    pb_field_str,
    pb_field_varint,
    pb_iter_views,
    pb_zigzag_decode,
)
from .mibeacon import mac_int_to_str, mac_str_to_int
_load_split_part('_ble_proxy_server_part_2', globals())
_load_split_part('_ble_proxy_server_part_3', globals())
_load_split_part('_ble_proxy_server_part_4', globals())


_load_split_part('_ble_proxy_server__proxyclientsession_1_1', globals())
class _ProxyClientSession(__ProxyClientSessionSplitMixin1):
    """Single connected ESPHome Native API TCP client session."""
    def __init__(
        self,
        server: EspHomeProxyServer,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.server = server
        self.reader = reader
        self.writer = writer
        self.enc_cs: NoiseCipherState | None = None
        self.dec_cs: NoiseCipherState | None = None
        self.write_lock = asyncio.Lock()
        self.closing = False
        self._closed: bool = False
        self.sub_adv = False
        self.sub_conn_free = False
        self.owned_addrs: set[int] = set()
        self.adv_queue: collections.deque[bytes] = collections.deque(maxlen=_MAX_CLIENT_QUEUE)
        self._flush_task: asyncio.Task | None = None
        self._flushing: bool = False
        self._tasks: set[asyncio.Task] = set()
        self._gatt_locks: dict[int, asyncio.Lock] = {}


def _encode_scanner_state(state: int, mode: int, cfg_mode: int) -> bytes:
    return (
        pb_field_varint(1, state, force=True)
        + pb_field_varint(2, mode, force=True)
        + pb_field_varint(3, cfg_mode, force=True)
    )


def _encode_gatt_service(svc: ProxyGattService) -> bytes:
    chunks: list[bytes] = [
        encode_esphome_uuid_fields(svc.uuid, full_field=1, short_field=4),
        pb_field_varint(2, svc.handle, force=True),
    ]
    for ch in svc.characteristics:
        ch_chunks: list[bytes] = [
            encode_esphome_uuid_fields(ch.uuid, full_field=1, short_field=5),
            pb_field_varint(2, ch.handle, force=True),
            pb_field_varint(3, ch.properties, force=True),
        ]
        for desc in ch.descriptors:
            d_pb = encode_esphome_uuid_fields(desc.uuid, full_field=1, short_field=3) + pb_field_varint(2, desc.handle, force=True)
            ch_chunks.append(pb_field_bytes(4, d_pb))
        chunks.append(pb_field_bytes(3, b"".join(ch_chunks)))
    return b"".join(chunks)


def _first_varint_field(payload: bytes, target_field: int, *, default: int = 0) -> int:
    for fnum, wtype, val in pb_iter_views(payload):
        if wtype == 0 and fnum == target_field:
            return int(val)
    return default


def _two_varint_fields(payload: bytes, f1: int, f2: int) -> tuple[int, int]:
    v1, v2 = 0, 0
    for fnum, wtype, val in pb_iter_views(payload):
        if wtype == 0:
            if fnum == f1:
                v1 = int(val)
            elif fnum == f2:
                v2 = int(val)
    return v1, v2


def _parse_ble_device_req(payload: bytes) -> tuple[int, int, int]:
    addr, rtype, addr_type = 0, 0, 0
    for fnum, wtype, val in pb_iter_views(payload):
        if wtype == 0:
            if fnum == 1:
                addr = int(val)
            elif fnum == 2:
                rtype = int(val)
            elif fnum == 4:
                addr_type = int(val)
    return addr, rtype, addr_type


def _parse_gatt_write_req(payload: bytes) -> tuple[int, int, bool, bytes]:
    addr, handle, resp, data = 0, 0, False, b""
    for fnum, wtype, val in pb_iter_views(payload):
        if wtype == 0:
            if fnum == 1:
                addr = int(val)
            elif fnum == 2:
                handle = int(val)
            elif fnum == 3:
                resp = bool(val)
        elif wtype == 2 and fnum == 4:
            data = bytes(val)  # type: ignore[arg-type]
    return addr, handle, resp, data


def _parse_desc_write_req(payload: bytes) -> tuple[int, int, bytes]:
    addr, handle, data = 0, 0, b""
    for fnum, wtype, val in pb_iter_views(payload):
        if wtype == 0:
            if fnum == 1:
                addr = int(val)
            elif fnum == 2:
                handle = int(val)
        elif wtype == 2 and fnum == 3:
            data = bytes(val)  # type: ignore[arg-type]
    return addr, handle, data


def _parse_gatt_notify_req(payload: bytes) -> tuple[int, int, bool]:
    addr, handle, enable = 0, 0, True
    for fnum, wtype, val in pb_iter_views(payload):
        if wtype == 0:
            if fnum == 1:
                addr = int(val)
            elif fnum == 2:
                handle = int(val)
            elif fnum == 3:
                enable = bool(val)
    return addr, handle, enable


def _is_loopback_host(host: str) -> bool:
    h = host.strip().lower().strip("[]")
    if h == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(h)
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    return isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None and addr.ipv4_mapped.is_loopback


def generate_noise_psk() -> str:
    """Generate a random 32-byte Base64 Noise NNpsk0 key."""
    return base64.b64encode(secrets.token_bytes(32)).decode("ascii")


class EspHomeProxyServer:
    """Async ESPHome Native API (:6053) Bluetooth Proxy server."""

    def __init__(
        self,
        backend: ProxyBackendProtocol,
        *,
        host: str = "0.0.0.0",
        port: int = 6053,
        name: str = "",
        noise_psk: str = "",
        advertise_mdns: bool = True,
        auto_generate_psk: bool = False,
        max_clients: int = 8,
        max_clients_per_ip: int = 4,
    ) -> None:
        self.backend = backend
        self.host = host.strip() or "0.0.0.0"
        self.port = int(port)
        self.name = (name or socket.gethostname() or "linux-ble-proxy").strip()
        self.noise_psk = noise_psk.strip()
        self._noise_psk_bytes = decode_noise_psk(self.noise_psk) if self.noise_psk else None
        self.auto_generated_psk = False
        if self._noise_psk_bytes is None and not _is_loopback_host(self.host):
            if auto_generate_psk:
                self.noise_psk = generate_noise_psk()
                self._noise_psk_bytes = decode_noise_psk(self.noise_psk)
                self.auto_generated_psk = True
                _LOGGER.warning(
                    "No EXM_PROXY_PSK supplied for non-loopback bind %s; auto-generated ephemeral Noise PSK: %s",
                    self.host,
                    self.noise_psk,
                )
            else:
                raise ValueError(
                    f"Refusing to bind unauthenticated BLE proxy on non-loopback host {self.host!r}; "
                    "set EXM_PROXY_PSK or pass --proxy-auto-psk / auto_generate_psk=True"
                )
        self.advertise_mdns = bool(advertise_mdns)
        self.max_clients = max(1, int(max_clients))
        self.max_clients_per_ip = max(1, int(max_clients_per_ip))

        self._server: asyncio.Server | None = None
        self._sessions: set[_ProxyClientSession] = set()
        self._clients_by_ip: dict[str, int] = {}
        self.rejected_clients: int = 0
        self._client_tasks: set[asyncio.Task[None]] = set()
        self._addr_owners: dict[int, set[_ProxyClientSession]] = {}
        self._mdns: EspHomeMdnsAdvertiser | None = None
        self.bound_port: int = 0

    def has_adv_subscribers(self) -> bool:
        return any(s.sub_adv and not s.closing for s in self._sessions)

    def can_acquire_addr(self, sess: _ProxyClientSession, addr: int) -> bool:
        owners = self._addr_owners.get(addr)
        if not owners:
            return True
        return all(o is sess or o.closing for o in owners)

    def acquire_addr(self, sess: _ProxyClientSession, addr: int) -> None:
        sess.owned_addrs.add(addr)
        self._addr_owners.setdefault(addr, set()).add(sess)

    def release_addr(self, sess: _ProxyClientSession, addr: int) -> bool:
        """Remove `sess` ownership of `addr`; return True if no active owners remain."""
        sess.owned_addrs.discard(addr)
        owners = self._addr_owners.get(addr)
        if owners is None:
            return True
        owners.discard(sess)
        if not owners:
            self._addr_owners.pop(addr, None)
            return True
        return False

    def encode_connections_free(self) -> bytes:
        allocated = self.backend.allocated_addresses
        limit = self.backend.connections_limit
        free = max(0, limit - len(allocated))
        chunks = [pb_field_varint(1, free, force=True), pb_field_varint(2, limit, force=True)]
        for addr in allocated:
            chunks.append(pb_field_varint(3, addr, force=True))
        return b"".join(chunks)

    def _on_raw_adv(self, address: int, address_type: int, rssi: int, raw_ad: bytes) -> None:
        if not self._sessions:
            return
        subs = [s for s in self._sessions if s.sub_adv and not s.closing]
        if not subs:
            return
        wrapped_pb = pb_field_bytes(
            1,
            pb_field_varint(1, address, force=True)
            + pb_field_sint32(2, rssi, force=True)
            + pb_field_varint(3, address_type, force=True)
            + pb_field_bytes(4, raw_ad),
        )
        for sess in subs:
            sess.enqueue_adv(wrapped_pb)

    def _on_gatt_notify(self, address: int, handle: int, data: bytes) -> None:
        if not self._sessions:
            return
        pb = pb_field_varint(1, address, force=True) + pb_field_varint(2, handle, force=True) + pb_field_bytes(3, data, force=True)
        for sess in list(self._sessions):
            if address in sess.owned_addrs:
                sess._spawn(sess.send_packet(MSG_BLE_GATT_NOTIFY_DATA_RESP, pb))

    def _on_peripheral_disconnect(self, address: int, err: int) -> None:
        pb = pb_field_varint(1, address) + pb_field_varint(2, 0) + pb_field_varint(3, 23)
        if err:
            pb += pb_field_varint(4, err)
        owners = self._addr_owners.pop(address, set())
        notified = False
        for sess in list(self._sessions):
            if address in sess.owned_addrs or sess in owners:
                sess.owned_addrs.discard(address)
                lk = sess._gatt_locks.get(address)
                if lk is not None and not lk.locked():
                    sess._gatt_locks.pop(address, None)
                sess._spawn(sess.send_packet(MSG_BLE_DEVICE_CONN_RESP, pb))
                notified = True
        if notified:
            for sess in list(self._sessions):
                if sess.sub_conn_free and not sess.closing:
                    sess._spawn(self.broadcast_connections_free())
                    break

    async def broadcast_connections_free(self) -> None:
        pb = self.encode_connections_free()
        for sess in list(self._sessions):
            if sess.sub_conn_free and not sess.closing:
                await sess.send_packet(MSG_BLE_CONN_FREE_RESP, pb)

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        peer_ip = str(peer[0]) if isinstance(peer, tuple) and peer else "unknown"
        peer_port = int(peer[1]) if isinstance(peer, tuple) and len(peer) > 1 else 0
        ip_count = self._clients_by_ip.get(peer_ip, 0)
        if len(self._sessions) >= self.max_clients or ip_count >= self.max_clients_per_ip:
            self.rejected_clients += 1
            _LOGGER.warning(
                "BLE proxy rejecting client %s:%d (active=%d/%d, peer=%d/%d)",
                peer_ip,
                peer_port,
                len(self._sessions),
                self.max_clients,
                ip_count,
                self.max_clients_per_ip,
            )
            with contextlib.suppress(Exception):
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            return

        task = asyncio.current_task()
        if task is not None:
            self._client_tasks.add(task)
        sess = _ProxyClientSession(self, reader, writer)
        self._sessions.add(sess)
        self._clients_by_ip[peer_ip] = ip_count + 1
        connected_at = time.monotonic()
        _LOGGER.info(
            "BLE proxy client connected: %s:%d (active=%d/%d, encrypted=%s)",
            peer_ip,
            peer_port,
            len(self._sessions),
            self.max_clients,
            bool(self._noise_psk_bytes),
        )
        try:
            await sess.run()
        finally:
            self._sessions.discard(sess)
            rem = self._clients_by_ip.get(peer_ip, 1) - 1
            if rem <= 0:
                self._clients_by_ip.pop(peer_ip, None)
            else:
                self._clients_by_ip[peer_ip] = rem
            if task is not None:
                self._client_tasks.discard(task)
            _LOGGER.info(
                "BLE proxy client disconnected: %s:%d (duration=%.1fs, active=%d)",
                peer_ip,
                peer_port,
                time.monotonic() - connected_at,
                len(self._sessions),
            )

    async def start(self) -> int:
        if hasattr(self.backend, "set_adv_subscriber_check"):
            self.backend.set_adv_subscriber_check(self.has_adv_subscribers)
        await self.backend.start(
            on_raw_adv=self._on_raw_adv,
            on_gatt_notify=self._on_gatt_notify,
            on_peripheral_disconnect=self._on_peripheral_disconnect,
        )
        try:
            self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
            self.bound_port = self._server.sockets[0].getsockname()[1]
            if self.advertise_mdns:
                mdns = EspHomeMdnsAdvertiser(name=self.name, port=self.bound_port, mac=self.backend.adapter_mac)
                if mdns.start(asyncio.get_running_loop()):
                    self._mdns = mdns
        except BaseException:
            await self.stop()
            raise
        _LOGGER.info(
            "ESPHome BLE Proxy server %r listening on %s:%d (encryption=%s, adv_tx=%s, mac=%s)",
            self.name,
            self.host,
            self.bound_port,
            "Noise NNpsk0" if self._noise_psk_bytes else "plaintext",
            self.backend.supports_adv_tx,
            self.backend.adapter_mac,
        )
        return self.bound_port

    async def stop(self) -> None:
        if self._mdns is not None:
            self._mdns.stop()
            self._mdns = None
        server = self._server
        self._server = None
        if server is not None:
            server.close()
        for sess in list(self._sessions):
            await sess.close()
        self._sessions.clear()
        pending_tasks = [t for t in list(self._client_tasks) if not t.done()]
        for task in pending_tasks:
            task.cancel()
        if pending_tasks:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*pending_tasks, return_exceptions=True),
                    timeout=2.0,
                )
        self._client_tasks.clear()
        if server is not None:
            if hasattr(server, "close_clients"):
                server.close_clients()
            try:
                await asyncio.wait_for(server.wait_closed(), timeout=3.0)
            except TimeoutError:
                if hasattr(server, "abort_clients"):
                    server.abort_clients()
        await self.backend.stop()


async def run_ble_proxy_server(
    *,
    host: str = "0.0.0.0",
    port: int = 6053,
    name: str = "",
    noise_psk: str = "",
    adapter: str = "",
    raw_hci_mode: str = "auto",
    tx_duration_ms: int = 120,
    advertise_mdns: bool = True,
    auto_generate_psk: bool = False,
    max_clients: int = 8,
    max_clients_per_ip: int = 4,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Start `EspHomeProxyServer` with `BleakProxyBackend` and run until `stop_event`."""
    backend = BleakProxyBackend(
        adapter=adapter,
        raw_hci_mode=raw_hci_mode,
        tx_duration_ms=tx_duration_ms,
    )
    server = EspHomeProxyServer(
        backend,
        host=host,
        port=port,
        name=name,
        noise_psk=noise_psk,
        advertise_mdns=advertise_mdns,
        auto_generate_psk=auto_generate_psk,
        max_clients=max_clients,
        max_clients_per_ip=max_clients_per_ip,
    )
    await server.start()
    try:
        if stop_event is not None:
            await stop_event.wait()
        else:
            await asyncio.Future()
    finally:
        await server.stop()
