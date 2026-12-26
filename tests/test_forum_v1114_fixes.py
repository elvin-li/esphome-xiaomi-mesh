"""Regression tests for v1.1.14 real-world production bug fixes (legacy 0x0001 conflict, Noise PSK inheritance, OEM breaker force_dual)."""
from __future__ import annotations

import asyncio
import importlib
import logging
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tests.test_hacs_integration import _FakeHass, _install_ha_stubs, _restore_modules
from xiaomi_mesh.esphome_pool import EspHomeProxyPool, ProxyConfig, _is_esphome_auth_mismatch_error
from xiaomi_mesh.mesh_crypto import (
    OP_GEN_ONOFF_GET,
    OP_GEN_ONOFF_SET,
    OP_MIOT_GET,
    OP_MIOT_SET,
    MeshDevice,
    MeshEngine,
    MeshSpecRule,
    decrypt_access_payload,
    decrypt_network_pdu,
)
from xiaomi_mesh.mesh_self_heal import is_ble_mesh_gateway_model
from xiaomi_mesh.mi_cloud import CloudRegionEndpoints, MiCloudQrManager


class TestForumV1114Fixes(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._saved_mods, self._ir_issues = _install_ha_stubs()

    def tearDown(self) -> None:
        _restore_modules(self._saved_mods)

    async def test_bug1_legacy_0x0001_gateway_sanitized_and_cloud_filtered(self) -> None:
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_exc = sys.modules["homeassistant.exceptions"]
        ha_ir = sys.modules["homeassistant.helpers.issue_registry"]

        # Expanded gateway model markers
        self.assertTrue(is_ble_mesh_gateway_model("xiaomi.wifispeaker.lx06"))
        self.assertTrue(is_ble_mesh_gateway_model("xiaomi.soundbar.v1"))
        self.assertTrue(is_ble_mesh_gateway_model("xiaomi.clock.lyws01"))
        self.assertFalse(is_ble_mesh_gateway_model("qudian.switch.qd01"))

        hass = _FakeHass(asyncio.get_running_loop())
        ha_ir._issues[(const.DOMAIN, "routing_conflict_entry_flysand")] = {"old": True}
        entry = ha_ce.ConfigEntry(
            "entry_flysand",
            {
                const.CONF_NET_KEY: "11" * 16,
                const.CONF_APP_KEY: "22" * 16,
                const.CONF_UNICAST_ADDRESS: 0x7E88,
                const.CONF_DEVICES: [
                    {"did": "1123996867", "name": "Legacy Provisioner", "pri_address": 0x0001, "ele_num": 1},
                    {
                        "did": "1123996868",
                        "name": "Bogus Cloud Subdev",
                        "mac": "AA:BB:CC:11:22:33",
                        "pri_address": 0x0001,
                        "ele_num": 1,
                    },
                    {
                        "did": "1123996869",
                        "name": "Xiaomi Speaker Gateway",
                        "model": "xiaomi.wifispeaker.lx06",
                        "pri_address": 0x0001,
                        "ele_num": 1,
                    },
                    {
                        "did": "sw_real",
                        "name": "QD智能通断器Mesh版",
                        "mac": "AA:BB:CC:44:55:66",
                        "pri_address": 0x0015,
                        "ele_num": 1,
                    },
                ],
            },
        )
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        self.assertNotIn((const.DOMAIN, "routing_conflict_entry_flysand"), ha_ir._issues)
        self.assertNotIn("1123996867", coord.mesh.devices_by_did)
        self.assertNotIn("1123996869", coord.mesh.devices_by_did)
        self.assertEqual(coord.mesh.devices_by_did["1123996868"].pri_address, 0)
        self.assertEqual(coord.mesh.devices_by_did["sw_real"].pri_address, 0x0015)

        # Duplicate DIDs at 0x0001 are never masked and still raise ConfigEntryError
        entry_dup = ha_ce.ConfigEntry(
            "entry_dup_0001",
            {
                const.CONF_NET_KEY: "11" * 16,
                const.CONF_APP_KEY: "22" * 16,
                const.CONF_UNICAST_ADDRESS: 0x7E88,
                const.CONF_DEVICES: [
                    {"did": "1123996867", "pri_address": 0x0001, "ele_num": 1},
                    {"did": "1123996867", "pri_address": 0x0020, "ele_num": 1},
                ],
            },
        )
        with self.assertRaises(ha_exc.ConfigEntryError):
            coord_mod.XiaomiMeshCoordinator(hass, entry_dup)

        # Cloud QR bundle extraction drops 0x0001 gateway nodes and demotes MAC-confirmed 0x0001 sub-devices to pri=0
        mgr = MiCloudQrManager()
        endpoints = CloudRegionEndpoints(region="cn", account_base="https://account.xiaomi.com", api_base="https://api.io.mi.com/app")

        def _fake_api(*, path: str, payload: dict, **_kw):
            if path == "/v2/blemesh/ctl_info":
                return {"primary_netkey": {"key": "11" * 16}, "ctl_appkey": {"key": "22" * 16}, "iv_index": 0}
            if path == "/home/device_list":
                return {
                    "list": [
                        {"did": "1123996867", "name": "Gateway Prov", "model": "xiaomi.blemesh.prov", "pid": "16"},
                        {"did": "1123996868", "name": "Subdev With MAC", "model": "qudian.switch.qd01", "pid": "16", "mac": "AA:BB:CC:11:22:33"},
                        {"did": "1123996870", "name": "Clock Gateway", "model": "xiaomi.clock.lyws01", "pid": "16", "mac": "AA:BB:CC:99:88:77"},
                        {"did": "1123996871", "name": "Normal Switch", "model": "linp.switch.qh1db1", "pid": "16", "mac": "AA:BB:CC:77:66:55"},
                    ]
                }
            if path == "/v2/homeroom/gethome":
                return {"homelist": []}
            if path == "/v2/blemesh/query_dev":
                did = payload.get("did")
                if did in ("1123996867", "1123996868", "1123996870"):
                    return {"pri_address": 1}
                return {"pri_address": 0x0025}
            return {}

        with patch.object(mgr, "_api_post_with_conn", side_effect=_fake_api):
            bundle, _summary = mgr._extract_bundle(
                endpoints=endpoints,
                user_agent="ua",
                user_id="1001",
                ssecurity="ssec",
                service_token="tok",
            )
        bundle_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core._bundle")
        parsed = bundle_mod.parse_bundle_dict(bundle)
        by_did = {d["did"]: d for d in parsed["devices"]}
        self.assertNotIn("1123996867", by_did)
        self.assertNotIn("1123996870", by_did)
        self.assertEqual(by_did["1123996868"]["pri_address"], 0)
        self.assertEqual(by_did["1123996871"]["pri_address"], 0x0025)

    async def test_bug2_ha_esphome_noise_psk_inheritance_and_0x01_log_suppression(self) -> None:
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        bundle_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core._bundle")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        ha_ce = sys.modules["homeassistant.config_entries"]

        hass = _FakeHass(asyncio.get_running_loop())
        esphome_e1 = SimpleNamespace(
            entry_id="esp_1",
            domain="esphome",
            title="BLE Proxy Living",
            data={"host": "192.168.3.140", "noise_psk": "cHNrMTQwX3NlY3JldF8zMmJ5dGVzX2Jhc2U2NA==", "device_name": "ble-proxy-living"},
            options={},
        )
        esphome_e2 = SimpleNamespace(
            entry_id="esp_2",
            domain="esphome",
            title="ble_proxy_bedroom",
            data={"host": "ble-proxy-bedroom.local", "noise_psk": "cHNrMTk1X3NlY3JldF8zMmJ5dGVzX2Jhc2U2NA=="},
            options={},
        )
        orig_async_entries = hass.config_entries.async_entries
        hass.config_entries.async_entries = lambda domain=None: (  # type: ignore[assignment]
            [esphome_e1, esphome_e2] if domain == "esphome" else orig_async_entries(domain)
        )

        self.assertEqual(
            bundle_mod.resolve_ha_esphome_noise_psk(hass, "192.168.3.140"),
            "cHNrMTQwX3NlY3JldF8zMmJ5dGVzX2Jhc2U2NA==",
        )
        self.assertEqual(
            bundle_mod.resolve_ha_esphome_noise_psk(hass, "192.168.3.195", "ble-proxy-bedroom"),
            "cHNrMTk1X3NlY3JldF8zMmJ5dGVzX2Jhc2U2NA==",
        )

        # Disabled/ignored official esphome entries must not hijack reassigned DHCP IPs on different nodes
        esphome_ignored = SimpleNamespace(
            entry_id="esp_ign",
            domain="esphome",
            source="ignore",
            disabled_by=None,
            title="Ignored Proxy",
            data={"host": "192.168.3.210", "noise_psk": "aWdub3JlZF9wc2tfMzJieXRlc19iYXNlNjQ9PQ==", "device_name": "study-proxy"},
            options={},
        )
        esphome_disabled_retired = SimpleNamespace(
            entry_id="esp_old",
            domain="esphome",
            source="user",
            disabled_by="user",
            title="Retired Plug",
            data={"host": "192.168.3.210", "noise_psk": "c3RhbGVfb2xkX3Bza18zMmJ5dGVzX2Jhc2U2NA==", "device_name": "retired-plug"},
            options={},
        )
        esphome_active_new = SimpleNamespace(
            entry_id="esp_new",
            domain="esphome",
            source="zeroconf",
            disabled_by=None,
            title="Study Proxy",
            data={"host": "192.168.3.210", "noise_psk": "YWN0aXZlX25ld19wc2tfMzJieXRlc19iYXNlNjQ=", "device_name": "study-proxy"},
            options={},
        )
        hass.config_entries.async_entries = lambda domain=None: (  # type: ignore[assignment]
            [esphome_ignored, esphome_disabled_retired, esphome_active_new]
            if domain == "esphome"
            else orig_async_entries(domain)
        )
        self.assertEqual(
            bundle_mod.resolve_ha_esphome_noise_psk(hass, "192.168.3.210", "study-proxy"),
            "YWN0aXZlX25ld19wc2tfMzJieXRlc19iYXNlNjQ=",
        )
        hass.config_entries.async_entries = lambda domain=None: (  # type: ignore[assignment]
            [esphome_ignored, esphome_disabled_retired]
            if domain == "esphome"
            else orig_async_entries(domain)
        )
        self.assertEqual(
            bundle_mod.resolve_ha_esphome_noise_psk(hass, "192.168.3.210", "study-proxy"),
            "",
        )
        self.assertEqual(
            bundle_mod.resolve_ha_esphome_noise_psk(hass, "192.168.3.210", "retired-plug"),
            "c3RhbGVfb2xkX3Bza18zMmJ5dGVzX2Jhc2U2NA==",
        )
        hass.config_entries.async_entries = lambda domain=None: (  # type: ignore[assignment]
            [esphome_e1, esphome_e2] if domain == "esphome" else orig_async_entries(domain)
        )

        entry = ha_ce.ConfigEntry(
            "entry_psk",
            {
                const.CONF_NET_KEY: "11" * 16,
                const.CONF_APP_KEY: "22" * 16,
                const.CONF_UNICAST_ADDRESS: 0x7E88,
                const.CONF_PROXIES: [{"host": "192.168.3.140", "port": 6053, "noise_psk": ""}],
            },
        )
        coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        self.assertEqual(
            coord._proxy_configs[0].noise_psk,
            "cHNrMTQwX3NlY3JldF8zMmJ5dGVzX2Jhc2U2NA==",
        )

        # Verify 0x01 auth mismatch warning deduplication and >=120s backoff
        err = RuntimeError("192.168.3.140: disconnected: unexpected ESPHome plaintext indicator 0x01 (Noise PSK required?)")
        self.assertTrue(_is_esphome_auth_mismatch_error(err))

        eng = MeshEngine()
        pool = EspHomeProxyPool(eng)
        cfg = ProxyConfig(host="192.168.3.140", port=6053, noise_psk="")
        pool._configs[cfg.key] = cfg
        pool._running = True
        gen = pool._next_proxy_generation(cfg.key)
        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)
            if len(sleeps) >= 3:
                pool._running = False

        with (
            patch("xiaomi_mesh.esphome_pool.EspHomeProxyClient") as mock_cls,
            patch("xiaomi_mesh.esphome_pool.asyncio.sleep", side_effect=_fake_sleep),
            self.assertLogs("xiaomi_mesh.esphome_pool", level=logging.WARNING) as cm,
        ):
            inst = mock_cls.return_value
            inst.connect = AsyncMock(side_effect=err)
            inst.close = AsyncMock()
            await pool._proxy_runner(cfg, gen=gen)

        self.assertEqual(len(cm.output), 1)
        self.assertIn("inherit it automatically", cm.output[0])
        self.assertEqual(len(sleeps), 3)
        self.assertTrue(all(d >= 120.0 for d in sleeps))

    def test_bug3_qd_breaker_c5_heartbeat_force_dual_retry_and_get(self) -> None:
        eng = MeshEngine()
        nk = "11" * 16
        ak = "22" * 16
        eng.configure(net_key_hex=nk, app_key_hex=ak, iv_index=0, unicast_address=0x7E88)
        dev = MeshDevice(
            did="qd_1",
            name="QD智能通断器Mesh版",
            mac="AA:BB:CC:12:34:56",
            pri_address=0x0020,
            ele_num=1,
            category="switch",
            proto="auto",
            learned_proto="miot",
            saved=True,
        )
        # Simulate periodic 0xC5 heartbeat having populated learned_rules[(2, 1)] = C5
        dev.learned_rules[(2, 1)] = MeshSpecRule(siid=2, piid=1, fmt="bool", index=0, notify="C5", name="on")
        eng.register_device(dev)

        def _extract_opcodes(pdus: list[bytes]) -> list[bytes]:
            ops: list[bytes] = []
            for pdu in pdus:
                dec = decrypt_network_pdu(
                    pdu,
                    nid=eng.nid,
                    enc_key=eng.enc_key,
                    priv_key=eng.priv_key,
                    iv_index=eng.iv_index,
                )
                assert dec is not None
                acc = decrypt_access_payload(
                    app_key=eng.app_key,
                    iv_index=dec.iv_index,
                    seq=dec.seq,
                    src=dec.src,
                    dst=dec.dst,
                    enc_access=dec.transport_pdu[1:],
                    aszmic=0,
                    is_dev_key=False,
                )
                assert acc is not None
                ops.append(acc[:3] if (acc[0] & 0xC0) == 0xC0 else acc[:2])
            return ops

        # Steady-state first attempt stays single-PDU (OP_MIOT_SET)
        pdus_initial = eng.build_set_property_pdus("qd_1", 2, 1, True, ack=True, dual_fallback=True, force_dual=False)
        self.assertEqual(_extract_opcodes(pdus_initial), [OP_MIOT_SET])

        # Unacked retry with force_dual=True emits BOTH OP_MIOT_SET (0xC3 0x8F 0x03) AND OP_GEN_ONOFF_SET (0x8202)
        pdus_retry = eng.build_set_property_pdus("qd_1", 2, 1, True, ack=True, dual_fallback=True, force_dual=True)
        self.assertEqual(_extract_opcodes(pdus_retry), [OP_MIOT_SET, OP_GEN_ONOFF_SET])

        # Fallback GET with force_dual=True emits BOTH OP_MIOT_GET (0xC1 0x8F 0x03) AND OP_GEN_ONOFF_GET (0x8201)
        pdus_get = eng.build_get_property_pdus("qd_1", 2, 1, dual_fallback=True, force_dual=True)
        self.assertEqual(_extract_opcodes(pdus_get), [OP_MIOT_GET, OP_GEN_ONOFF_GET])


if __name__ == "__main__":
    unittest.main()
