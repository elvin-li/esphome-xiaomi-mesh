"""Unit and end-to-end tests for MIoT-Spec v2 catalog, dynamic resolver, HACS, MQTT, and Web UI."""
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
import importlib
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from tests.test_hacs_integration import _FakeHass, _install_ha_stubs, _restore_modules
from xiaomi_mesh.app import BridgeApp
from xiaomi_mesh.ha_mqtt import HaMqttBridge, node_id_for_did
from xiaomi_mesh.mesh_crypto import (
    OP_MIOT_EVENT,
    OP_MIOT_SET,
    OP_MIOT_STATUS,
    MeshDevice,
    MeshEngine,
)
from xiaomi_mesh.miot_spec import (
    _CLASS_UNITS,
    MiotCurtainSpec,
    MiotSpecRegistry,
    build_device_spec,
    clean_float,
    compact_raw_spec,
    default_query_props,
    infer_category,
)
from xiaomi_mesh.web_ui import create_web_server, start_web_thread


_load_split_part('_test_miot_spec_testmiotspeccataloganden_1_1', globals())
class TestMiotSpecCatalogAndEngine(_TestMiotSpecCatalogAndEngineSplitMixin1, unittest.TestCase):
    pass


class TestMiotSpecHacsEndToEnd(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._saved_mods, self._store_backend = _install_ha_stubs()

    def tearDown(self) -> None:
        _restore_modules(self._saved_mods)

    async def test_hacs_spec_entities_control_events_and_store_cache(self) -> None:
        cc = importlib.import_module("custom_components.esphome_xiaomi_mesh")
        const = importlib.import_module("custom_components.esphome_xiaomi_mesh.const")
        crypto = importlib.import_module("custom_components.esphome_xiaomi_mesh.mesh._mesh_crypto")
        pool_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.esphome._esphome_pool")
        sw_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.switch")
        sel_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.select")
        num_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.number")
        ev_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.event")
        sn_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.sensor")
        bs_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.binary_sensor")
        ha_ce = sys.modules["homeassistant.config_entries"]
        ha_const = sys.modules["homeassistant.const"]
        ha_ev = sys.modules["homeassistant.components.event"]
        ha_bs = sys.modules["homeassistant.components.binary_sensor"]

        net_key = "00112233445566778899aabbccddeeff"
        app_key = "ffeeddccbbaa99887766554433221100"
        hass = _FakeHass(asyncio.get_running_loop())
        entry = ha_ce.ConfigEntry(
            "entry_spec",
            {
                const.CONF_NET_KEY: net_key,
                const.CONF_APP_KEY: app_key,
                const.CONF_IV_INDEX: 0,
                const.CONF_UNICAST_ADDRESS: 0x7E20,
                const.CONF_DEVICES: [
                    {
                        "did": "qh1_sw",
                        "name": "客厅开关",
                        "mac": "AA:BB:CC:11:22:01",
                        "pri_address": 0x0010,
                        "ele_num": 3,
                        "model": "linp.switch.qh1db3",
                        "category": "switch",
                    },
                    {
                        "did": "e2_sw",
                        "name": "卧室屏显",
                        "mac": "AA:BB:CC:11:22:02",
                        "pri_address": 0x0018,
                        "ele_num": 3,
                        "model": "linp.switch.e2db3",
                        "category": "switch",
                    },
                    {
                        "did": "hb01_occ",
                        "name": "玄关人在",
                        "mac": "AA:BB:CC:11:22:03",
                        "pri_address": 0x0024,
                        "ele_num": 1,
                        "model": "linp.sensor_occupy.hb01",
                        "category": "sensor",
                    },
                ],
                const.CONF_MIBEACON_DEVICES: [],
            },
        )
        self.assertTrue(await cc.async_setup_entry(hass, entry))
        self.assertEqual(
            hass.forwarded,
            ["light", "switch", "cover", "climate", "sensor", "binary_sensor", "select", "number", "event"],
        )
        coord = entry.runtime_data
        # Bundled MIoT catalog must be preloaded via HA executor thread, never blocking __init__
        self.assertIn(coord.spec_registry.preload_catalog, hass.executor_jobs)
        self.assertIsNotNone(coord.mesh.devices_by_did["qh1_sw"].spec)

        # Verify constructing a fresh coordinator performs zero disk reads on the event loop
        coord_mod = importlib.import_module("custom_components.esphome_xiaomi_mesh.core.coordinator")
        fresh_coord = coord_mod.XiaomiMeshCoordinator(hass, entry)
        self.assertFalse(fresh_coord.spec_registry._catalog_loaded)
        self.assertIsNone(fresh_coord.mesh.devices_by_did["qh1_sw"].spec)

        # Attach a fake connected direct proxy to capture outgoing GATT Proxy PDUs
        written_pdus: list[bytes] = []

        class _FakeClient:
            connected = True
            supports_adv_tx = False

            async def ble_write_gatt(self, _addr: int, _handle: int, data: bytes, response: bool = False) -> None:
                written_pdus.append(bytes(data))

        coord.pool._running = True
        coord.pool._clients = {"198.51.100.10:6053": _FakeClient()}
        coord.pool._session = pool_mod.ActiveGattSession(
            proxy_key="198.51.100.10:6053",
            ble_mac="AA:BB:CC:DD:EE:FF",
            ble_addr_int=0xAABBCCDDEEFF,
            mtu=69,
            handle_data_in=11,
            handle_data_out=12,
            connected_at=0.0,
        )

        # 1. Switch platform: 3 relays for qh1 + 3 relays for e2 + spec boolean switches (indicator light, night mode, etc.)
        sw_entities: list[Any] = []
        await sw_mod.async_setup_entry(hass, entry, sw_entities.extend)
        qh1_relays = [e for e in sw_entities if isinstance(e, sw_mod.XiaomiMeshSwitch) and e._did == "qh1_sw"]
        self.assertEqual([e._siid for e in qh1_relays], [2, 3, 4])
        qh1_ind = next(
            e for e in sw_entities if isinstance(e, sw_mod.XiaomiMeshSpecSwitch) and e._did == "qh1_sw" and (e._prop.siid, e._prop.piid) == (5, 1)
        )
        self.assertEqual(qh1_ind._attr_entity_category, ha_const.EntityCategory.CONFIG)
        await qh1_ind.async_turn_off()
        self.assertFalse(qh1_ind.is_on)
        self.assertGreaterEqual(len(written_pdus), 1)

        # 2. Select platform: Left Switch Mode -> 无线开关 (1)
        sel_entities: list[Any] = []
        await sel_mod.async_setup_entry(hass, entry, sel_entities.extend)
        left_mode = next(
            e for e in sel_entities if e._did == "qh1_sw" and (e._prop.siid, e._prop.piid) == (2, 3)
        )
        self.assertEqual(left_mode._attr_options, ["有线和无线开关", "无线开关"])
        await left_mode.async_select_option("无线开关")
        self.assertEqual(left_mode.current_option, "无线开关")
        self.assertEqual(coord.mesh.devices_by_did["qh1_sw"].last_values[(2, 3)], 1)

        # 3. Number platform: Led Time (7, 7) -> 30
        num_entities: list[Any] = []
        await num_mod.async_setup_entry(hass, entry, num_entities.extend)
        led_time = next(
            e for e in num_entities if e._did == "qh1_sw" and (e._prop.siid, e._prop.piid) == (7, 7)
        )
        self.assertEqual(led_time._attr_native_min_value, 15.0)
        self.assertEqual(led_time._attr_native_max_value, 60.0)
        await led_time.async_set_native_value(30)
        self.assertEqual(led_time.native_value, 30.0)

        # 4. Event platform + HA event bus + Event sensor
        ev_entities: list[Any] = []
        await ev_mod.async_setup_entry(hass, entry, ev_entities.extend)
        for ent in ev_entities:
            await ent.async_added_to_hass()
        first_btn = next(e for e in ev_entities if e._did == "qh1_sw" and e._group.siid == 9)
        self.assertEqual(first_btn._attr_device_class, ha_ev.EventDeviceClass.BUTTON)
        self.assertEqual(first_btn._attr_event_types, ["click", "double_click", "long_press"])

        sn_entities: list[Any] = []
        await sn_mod.async_setup_entry(hass, entry, sn_entities.extend)
        qh1_ev_sensor = next(
            e for e in sn_entities if isinstance(e, sn_mod.XiaomiMeshEventSensor) and e._did == "qh1_sw"
        )
        # hb01 spec sensor must not duplicate generic Prop 2:2..3:1 entities
        hb01_generic_props = [
            e for e in sn_entities if isinstance(e, sn_mod.XiaomiMeshPropertySensor) and e._did == "hb01_occ"
        ]
        self.assertEqual(hb01_generic_props, [])
        hb01_lux = next(
            e for e in sn_entities if isinstance(e, sn_mod.XiaomiMeshSpecSensor) and e._did == "hb01_occ" and (e._prop.siid, e._prop.piid) == (2, 5)
        )
        self.assertEqual(hb01_lux._attr_native_unit_of_measurement, "lx")

        # Simulate incoming Mesh 0x038F C8 button click (siid=9, eiid=1) from qh1_sw
        node = crypto.MeshEngine()
        node.configure(net_key_hex=net_key, app_key_hex=app_key, iv_index=0, unicast_address=0x0010, seq=1)
        click_pdu = node.build_network_pdus_for_access(0xFFFF, crypto.OP_MIOT_EVENT + bytes([9, 1]))[0]
        click_evts = coord.mesh.ingest_adv_mesh_pdu(click_pdu)
        self.assertEqual(len(click_evts), 1)
        coord._apply_resolved_event(click_evts[0], 0.0)
        self.assertEqual(len(first_btn.triggered_events), 1)
        self.assertEqual(first_btn.triggered_events[0][0], "click")
        self.assertTrue(
            any(
                ev_type == f"{const.DOMAIN}_event" and ev_data["did"] == "qh1_sw" and ev_data["event"] == "click"
                for ev_type, ev_data in hass.fired_events
            )
        )
        self.assertIn("click", str(qh1_ev_sensor.native_value))

        # 5. Binary sensor platform: e2db3 proximity/occupy exposed with OCCUPANCY class
        bs_entities: list[Any] = []
        await bs_mod.async_setup_entry(hass, entry, bs_entities.extend)
        e2_occ = next(
            e for e in bs_entities if isinstance(e, bs_mod.XiaomiMeshSpecBinarySensor) and e._did == "e2_sw" and (e._prop.siid, e._prop.piid) == (10, 13)
        )
        self.assertEqual(e2_occ._attr_device_class, ha_bs.BinarySensorDeviceClass.OCCUPANCY)

        # 6. Dynamic cache entry persists through Store across unload/reload
        demo_urn = "urn:miot-spec-v2:device:switch:0000A003:demo-x:1:0000C808"
        coord.spec_registry.load_cache_dict(
            {
                "models": {"demo.switch.x": demo_urn},
                "specs": {
                    demo_urn: {
                        "s": [
                            {
                                "i": 2,
                                "t": "switch",
                                "d": "Switch",
                                "p": [{"i": 1, "t": "on", "d": "On", "f": "bool", "a": ["r", "w", "n"]}],
                            }
                        ]
                    }
                },
            }
        )
        coord.pool._running = False
        coord.pool._clients.clear()
        coord.pool._session = None
        await cc.async_unload_entry(hass, entry)

        entry2 = ha_ce.ConfigEntry("entry_spec", entry.data)
        self.assertTrue(await cc.async_setup_entry(hass, entry2))
        coord2 = entry2.runtime_data
        self.assertEqual(coord2.spec_registry.resolve_urn("demo.switch.x"), demo_urn)
        self.assertIsNotNone(coord2.spec_registry.get_cached_spec(model="demo.switch.x"))
        await cc.async_unload_entry(hass, entry2)
        await cc.async_remove_entry(hass, entry2)


class TestMiotSpecMqttAndWebUi(unittest.IsolatedAsyncioTestCase):
    async def test_mqtt_discovery_commands_events_and_web_ui_status(self) -> None:
        reg = MiotSpecRegistry()
        spec = reg.get_cached_spec(model="linp.switch.qh1db3")
        assert spec is not None

        received_cmds: list[tuple[str, int, int, object]] = []
        bridge = HaMqttBridge(
            {
                "enabled": True,
                "host": "127.0.0.1",
                "port": 1883,
                "discovery_prefix": "homeassistant",
                "topic_prefix": "xiaomi_mesh",
            },
            on_mesh_command=lambda did, siid, piid, val: received_cmds.append((did, siid, piid, val)),
        )
        dev = MeshDevice(
            did="qh1_mqtt",
            name="Hall QH1",
            mac="AA:BB:CC:DD:EE:22",
            pri_address=0x0012,
            ele_num=3,
            model="linp.switch.qh1db3",
            category="switch",
            spec=spec,
        )
        bridge.register_mesh_device(dev, force=True)

        # Verify extended discovery topics for switch, select, number, sensor, and event
        node = node_id_for_did("qh1_mqtt")
        disc_topics = set(bridge._discovery_docs.keys())
        self.assertIn(f"homeassistant/switch/{node}/spec_switch_5_1/config", disc_topics)
        self.assertIn(f"homeassistant/select/{node}/spec_select_2_3/config", disc_topics)
        self.assertIn(f"homeassistant/number/{node}/spec_number_7_7/config", disc_topics)
        self.assertIn(f"homeassistant/sensor/{node}/spec_sensor_7_2/config", disc_topics)
        self.assertIn(f"homeassistant/event/{node}/ev_9/config", disc_topics)

        # Verify incoming MQTT commands translate cleanly to wire types
        bridge._handle_incoming_publish(f"xiaomi_mesh/mesh/{node}/p_5_1/set", b"OFF")
        bridge._handle_incoming_publish(f"xiaomi_mesh/mesh/{node}/p_2_3/set", "无线开关".encode())
        bridge._handle_incoming_publish(f"xiaomi_mesh/mesh/{node}/p_7_7/set", b"35")
        self.assertEqual(
            received_cmds,
            [
                ("qh1_mqtt", 5, 1, False),
                ("qh1_mqtt", 2, 3, 1),
                ("qh1_mqtt", 7, 7, 35),
            ],
        )

        # Verify state & event publishing payloads
        bridge._queue.clear()
        bridge.publish_mesh_state(dev, 2, 3, 1)
        bridge.publish_mesh_state(dev, 5, 1, True)
        bridge.publish_mesh_event(dev, 9, 1, "", label="First Switch Sensor: click", event_slug="click")
        queued = {topic: payload for topic, payload, _ret in bridge._queue}
        self.assertEqual(queued[f"xiaomi_mesh/mesh/{node}/p_2_3/state"], "无线开关".encode())
        self.assertEqual(queued[f"xiaomi_mesh/mesh/{node}/p_5_1/state"], b"ON")
        ev_payload = json.loads(queued[f"xiaomi_mesh/mesh/{node}/ev_9"].decode("utf-8"))
        self.assertEqual(ev_payload["event_type"], "click")

        # Verify BridgeApp + Web UI exposes MIoT-Spec metadata in /api/status
        with tempfile.TemporaryDirectory() as tmp:
            app = BridgeApp(Path(tmp) / "config.json")
            app.store.upsert_mesh_device(
                {
                    "did": "qh1_web",
                    "name": "Web QH1",
                    "mac": "AA:BB:CC:DD:EE:33",
                    "pri_address": 0x0015,
                    "ele_num": 3,
                    "model": "linp.switch.qh1db3",
                    "category": "switch",
                }
            )
            app.reload_mesh_config()
            loop = asyncio.get_running_loop()
            server = create_web_server(app, loop, "127.0.0.1", 0)
            port = server.server_address[1]
            start_web_thread(server)
            try:
                def _get_status() -> dict[str, Any]:
                    req = Request(
                        f"http://127.0.0.1:{port}/api/status",
                        headers={"Authorization": f"Bearer {server.auth_token}"},
                    )
                    with urlopen(req, timeout=3) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                status = await asyncio.to_thread(_get_status)
                self.assertGreaterEqual(status["miot_spec"]["catalog_models"], 4400)
                self.assertGreaterEqual(status["miot_spec"]["bundled_specs"], 330)
                web_dev = next(d for d in status["mesh"]["devices"] if d["did"] == "qh1_web")
                self.assertIsNotNone(web_dev["spec"])
                self.assertGreaterEqual(len(web_dev["spec"]["props"]), 10)

                def _post_sync() -> dict[str, Any]:
                    req = Request(
                        f"http://127.0.0.1:{port}/api/mesh/spec/sync",
                        data=b"{}",
                        headers={
                            "Content-Type": "application/json",
                            "Origin": f"http://127.0.0.1:{port}",
                            "Authorization": f"Bearer {server.auth_token}",
                        },
                        method="POST",
                    )
                    with urlopen(req, timeout=3) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                sync_res = await asyncio.to_thread(_post_sync)
                self.assertTrue(sync_res["ok"])
            finally:
                server.shutdown()
                server.server_close()


        # Verify ESPHome external component supports ESPHome 2026.x static GAP callbacks & PRIu32
        root = Path(__file__).resolve().parent.parent
        adv_dir = root / "esphome" / "components" / "xiaomi_mesh_adv"
        adv_py = (adv_dir / "__init__.py").read_text(encoding="utf-8")
        adv_h = (adv_dir / "xiaomi_mesh_adv.h").read_text(encoding="utf-8")
        adv_cpp = (adv_dir / "xiaomi_mesh_adv.cpp").read_text(encoding="utf-8")
        self.assertIn("register_gap_event_handler", adv_py)
        self.assertIn("USE_XIAOMI_MESH_ADV_STATIC_GAP_CB", adv_py)
        self.assertIn("USE_XIAOMI_MESH_ADV_STATIC_GAP_CB", adv_h)
        self.assertIn("PRIu32", adv_cpp)
        self.assertNotIn('"%u ms"', adv_cpp)
        self.assertIn("XIAOMI_MESH_ADV_HAS_STRING_REF", adv_h)
        self.assertIn("StringRef", adv_h)
        self.assertNotIn("stale_config_drops_", adv_h)
        self.assertNotIn("stale_config_drops_", adv_cpp)
        self.assertIn("this->state_ != AdvTxState::STOPPING", adv_cpp)
        self.assertIn("!esp32_ble::global_ble->is_active()", adv_cpp)
        from xiaomi_mesh import deploy_gen as dg
        self.assertEqual(dg._EMBEDDED_HEADER_H, adv_h)
        self.assertEqual(dg._EMBEDDED_CPP, adv_cpp)
        import importlib
        _saved_dg, _ = _install_ha_stubs()
        try:
            cc_dg = importlib.import_module("custom_components.esphome_xiaomi_mesh.esphome._deploy_gen")
        finally:
            _restore_modules(_saved_dg)
        self.assertEqual(dg._EMBEDDED_HEADER_H, cc_dg._EMBEDDED_HEADER_H)
        self.assertEqual(dg._EMBEDDED_CPP, cc_dg._EMBEDDED_CPP)

    def test_r3_light_curtain_climate_specs_templates_68_168_and_query_props(self) -> None:
        from xiaomi_mesh.miot_spec import default_query_props

        reg = MiotSpecRegistry()
        spec68 = reg.get_cached_spec(model="090615.switch.akstft")
        spec168 = reg.get_cached_spec(model="lemesh.switch.sw2d02")
        assert spec68 is not None and spec168 is not None

        # Template 68: siid=10 has on=1, mode=2, brightness=3, color=4
        ls68 = spec68.light_specs()
        self.assertEqual([x.siid for x in ls68], [8, 9, 10])
        self.assertEqual((ls68[2].on_piid, ls68[2].mode_piid, ls68[2].brightness_piid, ls68[2].color_piid), (1, 2, 3, 4))
        self.assertEqual([c.siid for c in spec68.curtain_specs()], [11, 12])
        self.assertEqual([cl.siid for cl in spec68.climate_specs()], [13])

        # Template 168: 3 RGB+CCT lights [11,12,13], 2 curtains [14,15], climate siid=16 + fan siid=17 + env temp siid=18
        ls168 = spec168.light_specs()
        self.assertEqual([x.siid for x in ls168], [11, 12, 13])
        self.assertTrue(all(x.color_piid == 4 and x.color_temp_piid == 3 for x in ls168))
        self.assertEqual([c.siid for c in spec168.curtain_specs()], [14, 15])
        cl168 = spec168.climate_specs()
        self.assertEqual(len(cl168), 1)
        self.assertEqual((cl168[0].siid, cl168[0].fan_siid, cl168[0].fan_piid), (16, 17, 1))
        self.assertEqual((cl168[0].current_temp_siid, cl168[0].current_temp_piid), (18, 2))

        q168 = default_query_props("switch", 3, spec=spec168)
        self.assertIn((11, 4), q168)
        self.assertIn((14, 5), q168)
        self.assertIn((16, 4), q168)
        self.assertIn((17, 1), q168)
        self.assertIn((18, 2), q168)
        self.assertEqual(default_query_props("climate", 1, spec=None), [(2, 1), (2, 2), (2, 4)])

    def test_plug_centiwatt_electric_power_scaling_without_affecting_1w_switches(self) -> None:
        from xiaomi_mesh.miot_spec import build_device_spec, compact_raw_spec

        raw_plug = {
            "type": "urn:miot-spec-v2:device:outlet:0000A002:zimi-zncz01:2",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:switch:0000780C:zimi-zncz01:1",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:zimi-zncz01:1",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        }
                    ],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:power-consumption:0000780E:zimi-zncz01:1",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:electric-power:00000066:zimi-zncz01:1",
                            "description": "Electric Power",
                            "format": "uint32",
                            "access": ["read", "notify"],
                            "unit": "watt",
                            "value-range": [0, 350000, 1],
                            "comment": "电功率，单位为0.01w，即上报值为实际功率的100倍",
                        }
                    ],
                },
            ],
        }
        compact_with_comment = compact_raw_spec(raw_plug)
        spec_comment = build_device_spec(compact_with_comment, model="zimi.plug.zncz01")
        p_comment = spec_comment.get_property(3, 1)
        assert p_comment is not None
        self.assertEqual(p_comment.scale, 0.01)
        self.assertEqual(p_comment.suggested_display_precision, 2)
        self.assertEqual(p_comment.apply_scale(465), 4.65)
        self.assertEqual(p_comment.apply_scale(229), 2.29)

        # Cached/compact spec without comment or explicit "k" still infers 0.01W from int uint32 vr=[0, 350000, 1]
        raw_plug_nocomment = json.loads(json.dumps(raw_plug))
        del raw_plug_nocomment["services"][1]["properties"][0]["comment"]
        spec_vr = build_device_spec(compact_raw_spec(raw_plug_nocomment), model="zimi.plug.zncz01")
        p_vr = spec_vr.get_property(3, 1)
        assert p_vr is not None
        self.assertEqual(p_vr.scale, 0.01)
        self.assertEqual(p_vr.apply_scale(465), 4.65)

        # Normal 1W wall switch (vr=[0, 10000, 1]) MUST NOT be scaled
        compact_switch = {
            "s": [
                {
                    "i": 3,
                    "t": "power-consumption",
                    "p": [
                        {
                            "i": 1,
                            "t": "electric-power",
                            "f": "uint16",
                            "a": "rn",
                            "u": "watt",
                            "vr": [0, 10000, 1],
                        }
                    ],
                }
            ]
        }
        spec_sw = build_device_spec(compact_switch, model="linp.switch.sw01")
        p_sw = spec_sw.get_property(3, 1)
        assert p_sw is not None
        self.assertEqual(p_sw.scale, 1.0)
        self.assertEqual(p_sw.apply_scale(465), 465)

    def test_unihome_q16_power_protect_config_tokens_powerstrip_and_offline_backoff(self) -> None:
        """Verify Q16.16 power-value scaling, `-locked`/power-strip categories, and 300s offline backoff."""
        from xiaomi_mesh.miot_spec import infer_category

        zimi_spec = build_device_spec(
            {
                "s": [
                    {
                        "i": 2,
                        "t": "switch",
                        "p": [{"i": 1, "t": "on", "f": "bool", "a": "rwn"}],
                    },
                    {
                        "i": 5,
                        "t": "power-protect",
                        "p": [
                            {"i": 1, "t": "physical-controls-locked", "f": "bool", "a": "rwn"},
                            {"i": 2, "t": "power-value", "f": "uint32", "a": "rwn", "vr": [0, 163840000, 1]},
                        ],
                    },
                ]
            },
            urn="urn:miot-spec-v2:device:outlet:0000A002:zimi-zncz01:1",
            model="zimi.plug.zncz01",
        )
        p_lock = zimi_spec.get_property(5, 1)
        p_limit = zimi_spec.get_property(5, 2)
        assert p_lock is not None and p_limit is not None
        self.assertEqual(p_lock.entity_kind, "switch")
        self.assertEqual(p_lock.entity_category, "config")
        self.assertEqual(p_limit.entity_kind, "number")
        self.assertEqual(p_limit.entity_category, "config")
        self.assertEqual(p_limit.unit, "W")
        self.assertEqual(p_limit.device_class, "power")
        self.assertEqual(p_limit.suggested_display_precision, 0)
        self.assertEqual(p_limit.display_value_range(), (0.0, 2500.0, 1.0))
        self.assertEqual(p_limit.apply_scale(163840000), 2500)
        self.assertIs(type(p_limit.apply_scale(131072000)), int)
        self.assertEqual(p_limit.to_wire_value(2000), 131072000)

        ui_d = p_limit.to_ui_dict(131072000)
        self.assertEqual(ui_d["min"], 0.0)
        self.assertEqual(ui_d["max"], 2500.0)
        self.assertEqual(ui_d["step"], 1.0)
        self.assertEqual(ui_d["value"], 2000)

        # Power-strip outlet classification
        self.assertEqual(infer_category(model="qmi.powerstrip.v1"), "plug")
        self.assertEqual(infer_category(urn="urn:miot-spec-v2:device:powerstrip:0000A002:qmi-v1:1"), "plug")
        ps_spec = build_device_spec(
            {"s": [{"i": 2, "t": "switch", "p": [{"i": 1, "t": "on", "f": "bool", "a": "rwn"}]}]},
            urn="urn:miot-spec-v2:device:switch:0000A003:demo-ps:1",
            model="demo.power-strip.s1",
        )
        self.assertTrue(ps_spec.is_outlet)

        # Failed /instances?status=released fetch backs off for 300s
        reg = MiotSpecRegistry()
        reg.preload_catalog()
        calls = 0

        def _fail_http(*_a: Any, **_kw: Any) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            raise OSError("network offline")

        from unittest.mock import patch

        with patch.object(MiotSpecRegistry, "_http_get_json", side_effect=_fail_http):
            self.assertIsNone(reg.fetch_spec(model="offline.unknown.m1"))
            self.assertIsNone(reg.fetch_spec(model="offline.unknown.m2"))
        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
