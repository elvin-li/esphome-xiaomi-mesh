"""Regression tests for swarm-fix 2026-12-31 transport findings EXM-C01, EXM-C02 and EXM-C04."""
from __future__ import annotations

import asyncio
import importlib
import sys
import unittest
from types import SimpleNamespace
from typing import Any

from tests.test_hacs_integration import _FakeHass, _install_ha_stubs, _restore_modules
from xiaomi_mesh.esphome_api import EspHomeProxyClient
from xiaomi_mesh.esphome_pool import EspHomeProxyPool, ProxyConfig
from xiaomi_mesh.mesh_crypto import MeshEngine


def _mk_engine() -> MeshEngine:
    gw = MeshEngine()
    gw.configure(
        net_key_hex="0102030405060708090a0b0c0d0e0f10",
        app_key_hex="100f0e0d0c0b0a090807060504030201",
        iv_index=5,
        unicast_address=0x0001,
    )
    return gw


class _PartialBatchClient(EspHomeProxyClient):
    """ADV-capable client that accepts the first 16-PDU batch and rejects the rest."""

    def __init__(self, name: str, accept_batches: int) -> None:
        super().__init__("10.0.9.1", 6053, name=name)
        self._connected = True
        self.accept_batches = accept_batches
        self.calls: list[Any] = []

    @property
    def supports_adv_tx(self) -> bool:  # type: ignore[override]
        return True

    async def send_adv_mesh_pdu(self, pdu: Any, **_kw: Any) -> bool:  # type: ignore[override]
        self.calls.append(pdu)
        return len(self.calls) <= self.accept_batches


class TestExmC02AdvPartialBatches(unittest.IsolatedAsyncioTestCase):
    async def test_partial_batch_success_is_failure(self) -> None:
        pool = EspHomeProxyPool(_mk_engine())
        pk = "10.0.9.1:6053"
        pool.set_proxies([ProxyConfig("10.0.9.1", 6053, name="px")])
        cl = _PartialBatchClient("px", accept_batches=1)
        pool._clients = {pk: cl}
        pdus = [bytes([i + 1]) * 10 for i in range(20)]  # 16 + 4 batches
        res = await pool._dispatch_adv_tx(pdus)
        self.assertIsNone(res)
        self.assertEqual(len(cl.calls), 2)
        self.assertEqual(pool._health_for(pk).adv_tx_err, 1)
        self.assertEqual(pool.mesh_tx_total, 0)

    async def test_all_batches_success_reported(self) -> None:
        pool = EspHomeProxyPool(_mk_engine())
        pk = "10.0.9.1:6053"
        pool.set_proxies([ProxyConfig("10.0.9.1", 6053, name="px")])
        cl = _PartialBatchClient("px", accept_batches=2)
        pool._clients = {pk: cl}
        pdus = [bytes([i + 1]) * 10 for i in range(20)]
        self.assertEqual(await pool._dispatch_adv_tx(pdus), "adv_0x2a(px)")
        self.assertEqual(pool.mesh_tx_total, 20)

    async def test_generic_client_partial_per_pdu_failure(self) -> None:
        pool = EspHomeProxyPool(_mk_engine())
        pk = "10.0.9.2:6053"
        pool.set_proxies([ProxyConfig("10.0.9.2", 6053, name="gx")])
        sent: list[Any] = []

        async def _send(pdu: Any) -> bool:
            sent.append(pdu)
            return len(sent) == 1

        pool._clients = {
            pk: SimpleNamespace(  # type: ignore[dict-item]
                name="gx", connected=True, supports_adv_tx=True, send_adv_mesh_pdu=_send
            )
        }
        self.assertIsNone(await pool._dispatch_adv_tx([b"\x01" * 10, b"\x02" * 10, b"\x03" * 10]))
        self.assertEqual(len(sent), 2)


class TestExmC04NativePoolRemoval(unittest.TestCase):
    def test_removed_proxy_evicted_from_native_pool(self) -> None:
        pool = EspHomeProxyPool(_mk_engine())
        removed: list[str] = []
        pool._native_proxy_pool = SimpleNamespace(remove_proxy=removed.append)
        pool.set_proxies([ProxyConfig("10.0.8.1", 6053), ProxyConfig("10.0.8.2", 6053)])
        pool._npool_adv_keys = {"10.0.8.1:6053", "10.0.8.2:6053"}
        pool.set_proxies([ProxyConfig("10.0.8.2", 6053)])
        self.assertEqual(removed, ["10.0.8.1:6053"])
        self.assertEqual(pool._npool_adv_keys, {"10.0.8.2:6053"})

    def test_unloaded_native_pool_not_loaded_on_removal(self) -> None:
        pool = EspHomeProxyPool(_mk_engine())
        pool.set_proxies([ProxyConfig("10.0.8.1", 6053)])
        pool.set_proxies([])
        self.assertFalse(hasattr(pool, "_native_proxy_pool"))


class _FailingBleakClient:
    is_connected = True
    mtu_size = 69

    def __init__(self) -> None:
        self.writes = 0

    async def write_gatt_char(self, *_a: Any, **_kw: Any) -> None:
        self.writes += 1
        raise RuntimeError("gatt write failed")


class _FakePool:
    def __init__(self, *, gatt_ok: bool | None, adv_ok: bool | None) -> None:
        self.running = True
        self.has_active_gatt = gatt_ok is not None
        self.has_adv_tx = adv_ok is not None
        self._gatt_ok = bool(gatt_ok)
        self._adv_ok = bool(adv_ok)
        self.calls: list[tuple[str, Any]] = []

    async def send_mesh_pdus_detailed(self, pdus: list[bytes], **kw: Any) -> tuple[bool, str, str]:
        self.calls.append(("gatt", kw))
        return (self._gatt_ok, "gatt_proxy" if self._gatt_ok else "none", "")

    async def _dispatch_adv_tx(self, pdus: list[bytes], **kw: Any) -> str | None:
        self.calls.append(("adv", kw))
        return "adv_0x2a(px)" if self._adv_ok else None


class TestExmC01SegmentAckFailover(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._saved_mods, _ = _install_ha_stubs()

    def tearDown(self) -> None:
        _restore_modules(self._saved_mods)

    def _mk_coord(self) -> Any:
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        ha_ce = sys.modules["homeassistant.config_entries"]
        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry(
            "entry_seg_ack",
            {
                const.CONF_NET_KEY: "00" * 16,
                const.CONF_APP_KEY: "11" * 16,
                const.CONF_UNICAST_ADDRESS: 0x7E88,
                const.CONF_DEVICES: [],
            },
        )
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        coord._schedule_runtime_save = lambda *a, **k: None
        return coord, hass

    async def test_ha_gatt_failure_falls_through_to_pool_gatt(self) -> None:
        coord, _hass = self._mk_coord()
        coord._client = _FailingBleakClient()
        coord.pool = _FakePool(gatt_ok=True, adv_ok=True)
        await coord._async_send_segment_acks([b"\x01" * 12])
        self.assertEqual(coord._client.writes, 1)
        self.assertEqual([c[0] for c in coord.pool.calls], ["gatt"])

    async def test_pool_gatt_failure_falls_through_to_single_proxy_adv(self) -> None:
        coord, _hass = self._mk_coord()
        coord._client = _FailingBleakClient()
        coord.pool = _FakePool(gatt_ok=False, adv_ok=True)
        await coord._async_send_segment_acks([b"\x01" * 12])
        self.assertEqual([c[0] for c in coord.pool.calls], ["gatt", "adv"])
        self.assertEqual(coord.pool.calls[1][1].get("max_proxies"), 1)

    async def test_all_pool_paths_fail_falls_through_to_ha_esphome_adv(self) -> None:
        coord, hass = self._mk_coord()
        coord._client = _FailingBleakClient()
        coord.pool = _FakePool(gatt_ok=False, adv_ok=False)
        hass.services.registered.setdefault("esphome", {})["px_send_mesh_pdu"] = {}
        calls: list[tuple[str, str, dict]] = []

        async def _async_call(domain: str, service: str, data: dict, blocking: bool = False, **_kw: Any) -> None:
            calls.append((domain, service, data))

        hass.services.async_call = _async_call
        await coord._async_send_segment_acks([b"\x01" * 12])
        self.assertEqual([c[0] for c in coord.pool.calls], ["gatt", "adv"])
        self.assertEqual(calls, [("esphome", "px_send_mesh_pdu", {"pdu_hex": "01" * 12})])

    async def test_schedule_with_adv_tx_only(self) -> None:
        coord, _hass = self._mk_coord()
        coord._running = True
        coord._client = None
        coord.pool = _FakePool(gatt_ok=None, adv_ok=True)
        coord.mesh = SimpleNamespace(pop_pending_segment_acks=lambda: [b"\x02" * 12])
        spawned: list[str] = []

        def _spawn(coro: Any, *, name: str) -> Any:
            spawned.append(name)
            return asyncio.ensure_future(coro)

        coord._spawn_bg_task = _spawn
        coord._schedule_pending_segment_acks()
        self.assertEqual(len(spawned), 1)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual([c[0] for c in coord.pool.calls], ["adv"])


if __name__ == "__main__":
    unittest.main()
