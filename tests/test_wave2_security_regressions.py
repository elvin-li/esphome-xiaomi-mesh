"""Regression tests for Wave 2 security, concurrency, memory, and performance fixes."""
from __future__ import annotations

import asyncio
import gzip
import http.client
import importlib
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_ble_proxy_server import _FakeBleBackend
from tests.test_hacs_integration import _FakeHass, _install_ha_stubs, _restore_modules
from xiaomi_mesh import ble_proxy_server as bps
from xiaomi_mesh import esphome_pool as ep
from xiaomi_mesh import remote_catalog
from xiaomi_mesh.app import BridgeApp
from xiaomi_mesh.esphome_api import pb_field_bytes, pb_field_fixed32, pb_field_str, pb_field_varint
from xiaomi_mesh.ha_mqtt import HaMqttBridge
from xiaomi_mesh.ha_mqtt.wire import MqttConfig
from xiaomi_mesh.web_ui import create_web_server, start_web_thread


class _FakeHttpResp:
    def __init__(self, body: bytes, *, encoding: str = "") -> None:
        self.status = 200
        self.headers = {"Content-Encoding": encoding} if encoding else {}
        self._body = body

    def read(self, limit: int = -1) -> bytes:
        return self._body if limit < 0 else self._body[:limit]

    def __enter__(self) -> _FakeHttpResp:
        return self

    def __exit__(self, *_a: object) -> None:
        return None


def _encode_dns_name(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.strip(".").split(".")) + b"\x00"


def _make_dns_a_rr(name: str, ip: str) -> bytes:
    return _encode_dns_name(name) + struct.pack(">HHIH", 1, 1, 120, 4) + socket.inet_aton(ip)


def _make_dns_srv_rr(instance: str, target: str, port: int) -> bytes:
    rdata = struct.pack(">HHH", 0, 0, port) + _encode_dns_name(target)
    return _encode_dns_name(instance) + struct.pack(">HHIH", 33, 1, 120, len(rdata)) + rdata


def _make_dns_txt_rr(instance: str, items: list[str]) -> bytes:
    rdata = b"".join(bytes([len(it)]) + it.encode("utf-8") for it in items)
    return _encode_dns_name(instance) + struct.pack(">HHIH", 16, 1, 120, len(rdata)) + rdata


class TestWave2RemoteCatalog(unittest.TestCase):
    def test_gzip_bomb_and_truncated_stream_rejected(self) -> None:
        # Compressed size is tiny (~150B), expanded is 20 KiB > limit (1024 * 8 = 8192B)
        bomb = gzip.compress(b"a" * 20_000)
        self.assertLess(len(bomb), 1024)
        self.assertIsNone(remote_catalog._decompress_gzip_bounded(bomb, max_bytes=8192))

        with patch("urllib.request.urlopen", return_value=_FakeHttpResp(bomb, encoding="gzip")):
            self.assertIsNone(
                remote_catalog._http_get_json_bytes(("https://example.invalid/bomb.json",), timeout=1.0, max_bytes=1024)
            )

        # Truncated gzip stream must be rejected (eof is False)
        valid = gzip.compress(b'{"models":{}}')
        self.assertIsNone(remote_catalog._decompress_gzip_bounded(valid[:-4], max_bytes=8192))

    def test_cache_read_rejects_symlink_oversize_and_writes_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "secret.json"
            target.write_text('{"models":{}}', encoding="utf-8")
            link = root / "link.json"
            link.symlink_to(target)
            self.assertIsNone(remote_catalog._read_cache_file(link, max_bytes=4096, ttl_s=3600.0))

            big = root / "big.json"
            big.write_bytes(b"x" * 200)
            self.assertIsNone(remote_catalog._read_cache_file(big, max_bytes=100, ttl_s=3600.0))

            out_path = root / "nested" / "shard.json"
            remote_catalog._write_cache_file_atomic(out_path, b'{"ok":true}')
            self.assertEqual(out_path.read_bytes(), b'{"ok":true}')
            self.assertEqual(list(out_path.parent.glob("*.tmp")), [])
            self.assertEqual(remote_catalog._read_cache_file(out_path, max_bytes=1024, ttl_s=3600.0), b'{"ok":true}')

            # Expired TTL rejected
            old_ts = time.time() - 7200.0
            os.utime(out_path, (old_ts, old_ts))
            self.assertIsNone(remote_catalog._read_cache_file(out_path, max_bytes=1024, ttl_s=3600.0))


class TestWave2BleProxySession(unittest.IsolatedAsyncioTestCase):
    async def test_execute_service_batch_cap_and_gatt_lock_hygiene(self) -> None:
        backend = _FakeBleBackend(supports_adv_tx=True)
        srv = bps.EspHomeProxyServer(backend, host="127.0.0.1", port=0, name="cap-test", advertise_mdns=False)
        writer = SimpleNamespace(write=lambda _b: None, drain=lambda: asyncio.sleep(0), close=lambda: None, wait_closed=lambda: asyncio.sleep(0))
        sess = bps._ProxyClientSession(srv, SimpleNamespace(), writer)  # type: ignore[arg-type]

        # 1. Batch cap: 40 valid PDUs -> only _MAX_TX_BATCH_PDUS executed
        pdu = bytes(range(14, 32))
        batch_hex = " ".join([pdu.hex()] * 40)
        req_pb = (
            pb_field_fixed32(1, bps.SEND_MESH_PDU_SERVICE_KEY, force=True)
            + pb_field_bytes(2, pb_field_str(4, batch_hex, force=True))
        )
        with self.assertLogs(bps._LOGGER, level="WARNING"):
            await sess._handle_execute_service(req_pb)
        self.assertEqual(len(backend.sent_mesh_pdus), bps._MAX_TX_BATCH_PDUS)

        # 2. Unowned addresses must never populate _gatt_locks
        for addr in range(0x1001, 0x1020):
            await sess._handle_gatt_write(
                pb_field_varint(1, addr) + pb_field_varint(2, 11) + pb_field_varint(3, 1) + pb_field_bytes(4, b"\x01")
            )
            await sess._handle_desc_write(
                pb_field_varint(1, addr) + pb_field_varint(2, 15) + pb_field_bytes(3, b"\x01\x00")
            )
            await sess._handle_gatt_notify(
                pb_field_varint(1, addr) + pb_field_varint(2, 14) + pb_field_varint(3, 1)
            )
        self.assertEqual(sess._gatt_locks, {})

        # 3. Task cap returns False and does not wedge _flushing
        gate = asyncio.Event()

        async def _blocker() -> None:
            await gate.wait()

        for _ in range(bps._MAX_SESSION_TASKS):
            self.assertTrue(sess._spawn(_blocker()))
        with self.assertLogs(bps._LOGGER, level="WARNING"):
            self.assertFalse(sess._spawn(_blocker()))
        sess.sub_adv = True
        sess._flushing = False
        for _ in range(bps._MAX_ADV_BATCH):
            sess.enqueue_adv(b"\x01")
        self.assertFalse(sess._flushing)
        gate.set()
        await sess.close()


class TestWave2WebUiCsrf(unittest.IsolatedAsyncioTestCase):
    async def test_x_forwarded_host_only_trusted_from_trusted_proxy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            app = BridgeApp(Path(td) / "config.json")
            loop = asyncio.get_running_loop()

            def _post(port: int, headers: dict[str, str]) -> int:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                try:
                    conn.request("POST", "/api/proxies", body=b"{}", headers=headers)
                    resp = conn.getresponse()
                    resp.read()
                    return resp.status
                finally:
                    conn.close()

            srv_untrusted = create_web_server(
                app, loop, "127.0.0.1", 0, auth_token="tok", trusted_proxies=["172.30.32.2"]
            )
            start_web_thread(srv_untrusted)
            try:
                self.assertTrue(srv_untrusted.is_trusted_proxy_peer("172.30.32.2"))
                self.assertTrue(srv_untrusted.is_trusted_proxy_peer("::ffff:172.30.32.2"))
                self.assertFalse(srv_untrusted.is_trusted_proxy_peer("127.0.0.1"))
                code = await asyncio.to_thread(
                    _post,
                    int(srv_untrusted.server_address[1]),
                    {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer tok",
                        "Origin": "https://evil.example",
                        "X-Forwarded-Host": "evil.example",
                    },
                )
                self.assertEqual(code, 403)
            finally:
                await asyncio.to_thread(srv_untrusted.shutdown)
                srv_untrusted.server_close()

            srv_trusted = create_web_server(
                app, loop, "127.0.0.1", 0, auth_token="tok", trusted_proxies=["127.0.0.1"]
            )
            start_web_thread(srv_trusted)
            try:
                self.assertTrue(srv_trusted.is_trusted_proxy_peer("127.0.0.1"))
                code = await asyncio.to_thread(
                    _post,
                    int(srv_trusted.server_address[1]),
                    {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer tok",
                        "Origin": "https://ha.example",
                        "X-Forwarded-Host": "ha.example",
                    },
                )
                self.assertNotEqual(code, 403)
            finally:
                await asyncio.to_thread(srv_trusted.shutdown)
                srv_trusted.server_close()


class TestWave2CoordinatorHardening(unittest.IsolatedAsyncioTestCase):
    async def test_uuid_hot_path_rssi_cap_and_bleak_callback_shutdown_safety(self) -> None:
        saved, _ = _install_ha_stubs()
        try:
            coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
            ha_ce = sys.modules["homeassistant.config_entries"]
            loop = asyncio.get_running_loop()
            hass = _FakeHass(loop)
            entry = ha_ce.ConfigEntry(
                entry_id="wave2_test",
                data={
                    "net_key": "01" * 16,
                    "app_key": "02" * 16,
                    "unicast_address": 1,
                },
            )
            coord = coord_mod.XiaomiMeshCoordinator(hass, entry)

            # 1. O(1) UUID relevance check
            self.assertFalse(
                coord._is_relevant_ha_service_info(
                    SimpleNamespace(
                        service_data={"0000fe2c-0000-1000-8000-00805f9b34fb": b"\x01\x02"},
                        manufacturer_data={0x004C: b"\x01\x02"},
                        service_uuids=["0000180f-0000-1000-8000-00805f9b34fb"],
                        raw=b"",
                    ),
                    "AA:BB:CC:DD:EE:01",
                )
            )
            self.assertTrue(
                coord._is_relevant_ha_service_info(
                    SimpleNamespace(
                        service_data={"0000FE95-0000-1000-8000-00805F9B34FB": b"\x50\x20"},
                        manufacturer_data={},
                        service_uuids=[],
                        raw=b"",
                    ),
                    "AA:BB:CC:DD:EE:02",
                )
            )

            # 2. Inner _ha_source_rssi src_map capped at _MAX_PROXIES_PER_DEV (32)
            for i in range(coord_mod._MAX_PROXIES_PER_DEV + 12):
                coord._record_ha_source_rssi("AA:BB:CC:DD:EE:99", f"proxy_{i}", -90 + i)
            src_map = coord._ha_source_rssi["AA:BB:CC:DD:EE:99"]
            self.assertEqual(len(src_map), coord_mod._MAX_PROXIES_PER_DEV)
            self.assertNotIn("proxy_0", src_map)
            self.assertIn(f"proxy_{coord_mod._MAX_PROXIES_PER_DEV + 11}", src_map)
            # Weaker reading than weakest entry is ignored
            coord._record_ha_source_rssi("AA:BB:CC:DD:EE:99", "proxy_weak", -120)
            self.assertNotIn("proxy_weak", src_map)

            # 3. _SIG_FULL_DECODE_MIN_PDU_LEN matches exact unsegmented SIG status sizes
            self.assertEqual(
                coord_mod._SIG_FULL_DECODE_MIN_PDU_LEN,
                {"sig": 23, "lightness_status": 25, "ctl_status": 29, "ctl_temp_status": 29},
            )

            # 4. Bleak _on_disc and _on_notify suppress RuntimeError on closed loop
            captured_disc = None
            captured_notify = None

            class _FakeClient:
                mtu_size = 23
                is_connected = True
                services = None

                async def start_notify(self, _uuid: str, cb):
                    nonlocal captured_notify
                    captured_notify = cb

                async def write_gatt_char(self, *_args, **_kwargs) -> None:
                    return None

                async def disconnect(self) -> None:
                    return None

            async def _fake_establish(_cls, _dev, _name, disconnected_callback=None):
                nonlocal captured_disc
                captured_disc = disconnected_callback
                return _FakeClient()

            coord._running = True
            coord._bt_ble_device_from_address = lambda _mac, connectable=True: object()  # type: ignore[method-assign]
            with patch.object(coord_mod.bleak_retry_connector, "establish_connection", side_effect=_fake_establish):
                ok = await coord._connect_ha_bleak_candidate("AA:BB:CC:11:22:33", object(), -55)
            self.assertTrue(ok)
            assert captured_disc is not None and captured_notify is not None

            # Shutdown drops notification without scheduling
            coord._running = False
            with patch.object(loop, "call_soon_threadsafe", side_effect=AssertionError("should not schedule")):
                captured_notify(None, bytearray(b"\x01\x02"))

            # Closed/raising loop errors are suppressed in both callbacks
            coord._running = True
            with patch.object(loop, "call_soon_threadsafe", side_effect=RuntimeError("Event loop is closed")):
                captured_notify(None, bytearray(b"\x01\x02"))
                captured_disc(coord._client)

            await coord.async_stop()
        finally:
            _restore_modules(saved)


class TestWave2MdnsAndMqttBackoff(unittest.TestCase):
    def test_mdns_caps_unrelated_records_and_preserves_esphome_target(self) -> None:
        # Build >300 unrelated A records followed by a real ESPHome SRV + A + huge TXT
        noise_rrs = b"".join(_make_dns_a_rr(f"noise-{i}.local", f"10.0.{i // 256}.{i % 256}") for i in range(300))
        real_srv = _make_dns_srv_rr("real-esp._esphomelib._tcp.local", "real-esp.local", 6053)
        real_a = _make_dns_a_rr("real-esp.local", "192.168.1.77")
        real_txt = _make_dns_txt_rr(
            "real-esp._esphomelib._tcp.local",
            ["mac=AA:BB:CC:11:22:33", *[f"k{i}=v{i}" for i in range(60)]],
        )
        pkt = struct.pack(">HHHHHH", 0, 0x8400, 0, 303, 0, 0) + noise_rrs + real_srv + real_a + real_txt

        class _FakeSock:
            def __init__(self, *_a, **_kw) -> None:
                self._sent = False

            def setsockopt(self, *_a, **_kw) -> None:
                return None

            def bind(self, *_a, **_kw) -> None:
                return None

            def settimeout(self, *_a, **_kw) -> None:
                return None

            def sendto(self, *_a, **_kw) -> int:
                return 0

            def recvfrom(self, _n: int):
                if not self._sent:
                    self._sent = True
                    return pkt, ("192.168.1.77", 5353)
                raise TimeoutError

            def close(self) -> None:
                return None

        with patch("xiaomi_mesh.esphome_pool.socket.socket", _FakeSock):
            found = ep.discover_esphome_mdns(timeout=0.35)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].host, "192.168.1.77")
        self.assertEqual(found[0].mac, "AA:BB:CC:11:22:33")

    def test_mqtt_run_loop_exponential_backoff_and_auth_floor(self) -> None:
        waits: list[float] = []
        stop = threading.Event()

        class _RecordingStop:
            def is_set(self) -> bool:
                return stop.is_set()

            def wait(self, timeout: float | None = None) -> bool:
                if timeout is not None:
                    waits.append(timeout)
                if len(waits) >= 3:
                    stop.set()
                return stop.is_set()

        bridge = HaMqttBridge(MqttConfig(enabled=True, host="127.0.0.1", port=1883))
        with patch("xiaomi_mesh.ha_mqtt.bridge.socket.create_connection", side_effect=OSError("refused")):
            with patch("xiaomi_mesh.esphome_pool.random.random", return_value=0.5):
                bridge._run_loop(stop_evt=_RecordingStop())  # type: ignore[arg-type]

        self.assertEqual(len(waits), 3)
        self.assertAlmostEqual(waits[0], 4.0, places=3)
        self.assertGreater(waits[1], waits[0])
        self.assertGreater(waits[2], waits[1])

        # CONNACK rc=5 (not authorized) enforces >= 15s floor
        waits_auth: list[float] = []
        stop_auth = threading.Event()

        class _AuthStop:
            def is_set(self) -> bool:
                return stop_auth.is_set()

            def wait(self, timeout: float | None = None) -> bool:
                if timeout is not None:
                    waits_auth.append(timeout)
                stop_auth.set()
                return True

        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(1)
        port = int(srv_sock.getsockname()[1])

        def _reject_broker() -> None:
            conn, _ = srv_sock.accept()
            try:
                conn.recv(1024)
                conn.sendall(b"\x20\x02\x00\x05")  # CONNACK rc=5 (Not authorized)
            finally:
                conn.close()
                srv_sock.close()

        t = threading.Thread(target=_reject_broker, daemon=True)
        t.start()
        auth_bridge = HaMqttBridge(MqttConfig(enabled=True, host="127.0.0.1", port=port))
        with patch("xiaomi_mesh.esphome_pool.random.random", return_value=0.5):
            auth_bridge._run_loop(stop_evt=_AuthStop())  # type: ignore[arg-type]
        t.join(timeout=2.0)
        self.assertEqual(len(waits_auth), 1)
        self.assertGreaterEqual(waits_auth[0], 15.0)
