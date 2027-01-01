"""Issue #15 Bluetooth/GATT contention diagnostics and pool cache regressions."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
import unittest

from tests.test_esphome_api import FakeEspHomeServer
from xiaomi_mesh.esphome_api import FEATURE_STATE_AND_MODE, EspHomeProxyClient
from xiaomi_mesh.esphome_pool import EspHomeProxyPool, ProxyCandidate, ProxyConfig
from xiaomi_mesh.mesh_crypto import MeshEngine


class TestIssue15ClientDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def test_scan_subscriber_and_scanner_mode_conflicts_are_counted(self) -> None:
        server = FakeEspHomeServer(
            feature_flags=0x3F | FEATURE_STATE_AND_MODE,
            emit_scanner_state_on_sub=False,
        )
        port = await server.start()
        events: list[tuple[str, bool]] = []
        client = EspHomeProxyClient(
            "127.0.0.1",
            port,
            on_diagnostic_event=lambda code, active, _detail: events.append((code, active)),
        )
        client._sub_retry_delays = (0.02,)
        client._sub_max_retries = 1
        try:
            await client.connect(timeout=5.0)
            await client.subscribe_bluetooth()
            await asyncio.sleep(0.06)
            self.assertTrue(client.subscription_conflict)
            self.assertEqual(client.diagnostic_counters["scan_subscriber_contention_events"], 1)
            self.assertEqual(client.diagnostic_counters["subscription_retries"], 1)

            await server.push_scanner_state(state=2, mode=0, configured_mode=1)
            await asyncio.sleep(0.03)
            self.assertFalse(client.subscription_conflict)
            self.assertEqual(client.diagnostic_counters["scanner_mode_conflict_events"], 1)
            self.assertIn(("scan_subscriber_contention", False), events)
            self.assertIn(("scanner_mode_conflict", True), events)

            await server.push_scanner_state(state=2, mode=1, configured_mode=1)
            await asyncio.sleep(0.03)
            self.assertIn(("scanner_mode_conflict", False), events)
        finally:
            await client.close()
            await server.stop()


class TestIssue15PoolDiagnostics(unittest.TestCase):
    @staticmethod
    def _client(*, free: int = 0, mode: int = 0, configured_mode: int = 1) -> SimpleNamespace:
        return SimpleNamespace(
            connected=True,
            name="proxy",
            connections_free=free,
            connections_limit=3,
            connections_reported=True,
            supports_active_ble=True,
            supports_adv_tx=False,
            adv_count=0,
            device_info=SimpleNamespace(esphome_version="2026.12.0"),
            services={},
            rtt_ms=8.0,
            subscription_confirmed=True,
            subscription_conflict=True,
            scanner_state=2,
            scanner_mode=mode,
            scanner_configured_mode=configured_mode,
            last_ble_error=0,
            diagnostic_counters={},
            last_error="",
        )

    def test_structured_contention_categories_remain_distinct(self) -> None:
        pool = EspHomeProxyPool(MeshEngine())
        config = ProxyConfig("192.0.2.10")
        pool.set_proxies([config])
        pool._clients[config.key] = self._client()
        now = time.monotonic()
        candidate = ProxyCandidate(config.key, "AA:BB:CC:DD:EE:01", 0, -48, now, ema_rssi=-48.0)
        pool._candidates[(config.key, candidate.ble_mac)] = candidate

        self.assertIsNone(pool.select_best_candidate(now=now))
        snapshot = pool.snapshot()
        contention = snapshot["contention"]
        self.assertEqual(
            contention["active_causes"],
            ["scan_subscriber_contention", "gatt_slot_exhaustion", "scanner_mode_conflict"],
        )
        self.assertTrue(contention["scan_subscriber_contention"]["active"])
        self.assertTrue(contention["gatt_slot_exhaustion"]["active"])
        self.assertTrue(contention["scanner_mode_conflict"]["active"])
        self.assertFalse(contention["esphome_proxy_failure"]["active"])
        self.assertEqual(contention["counters"]["gatt_slot_exhaustion_events"], 1)

        pool._diagnostic_active["esphome_proxy_failure"].add(config.key)
        pool._diagnostic_counters["esphome_proxy_failure_events"] = 2
        pool._proxy_last_errors[config.key] = ("connection reset", now)
        failure = pool.snapshot()["contention"]["esphome_proxy_failure"]
        self.assertTrue(failure["active"])
        self.assertEqual(failure["proxies"][0]["last_error"], "connection reset")

    def test_candidate_ranking_and_rssi_cache_keep_existing_semantics(self) -> None:
        pool = EspHomeProxyPool(MeshEngine())
        now = time.monotonic()
        for index in range(2):
            key = f"192.0.2.{index + 1}:6053"
            pool._clients[key] = self._client(free=2, mode=1, configured_mode=1)
            pool._clients[key].subscription_conflict = False
            pool._candidates[(key, f"AA:BB:CC:DD:EE:0{index}")] = ProxyCandidate(
                key,
                f"AA:BB:CC:DD:EE:0{index}",
                0,
                -40 - index * 20,
                now,
                ema_rssi=float(-40 - index * 20),
            )
        best = pool.select_best_candidate(now=now)
        self.assertIsNotNone(best)
        self.assertEqual(best.proxy_key, "192.0.2.1:6053")

        for index in range(33):
            pool._observe_device_rssi("device", f"proxy-{index}", -60, now + index, "gap")
        samples = pool._device_proxy_rssi["device"]
        self.assertEqual(len(samples), 32)
        self.assertNotIn("proxy-0", samples)
        self.assertIn("proxy-32", samples)
