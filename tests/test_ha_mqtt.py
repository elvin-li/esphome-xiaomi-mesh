"""Loopback fake MQTT broker test for Home Assistant Auto-Discovery & Mesh commands."""
from __future__ import annotations

import json
import socket
import struct
import threading
import time
import unittest

from xiaomi_mesh.ha_mqtt import (
    HaMqttBridge,
    build_mqtt_publish,
    node_id_for_did,
    parse_mqtt_packets,
)
from xiaomi_mesh.mesh_crypto import MeshDevice
from xiaomi_mesh.miot_spec import build_device_spec


class FakeMqttBroker:
    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(4)
        self.publishes: list[tuple[str, bytes]] = []
        self._client: socket.socket | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        self._sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            self._client = conn
            conn.settimeout(0.2)
            buf = bytearray()
            while not self._stop.is_set():
                try:
                    data = conn.recv(4096)
                except TimeoutError:
                    continue
                except OSError:
                    break
                if not data:
                    break
                buf.extend(data)
                for ptype, _fl, body in parse_mqtt_packets(buf):
                    if ptype == 1:  # CONNECT
                        conn.sendall(b"\x20\x02\x00\x00")  # CONNACK OK
                    elif ptype == 3 and len(body) >= 2:  # PUBLISH
                        tlen = struct.unpack_from(">H", body, 0)[0]
                        topic = body[2 : 2 + tlen].decode("utf-8")
                        self.publishes.append((topic, body[2 + tlen :]))
                    elif ptype == 8 and len(body) >= 2:  # SUBSCRIBE
                        conn.sendall(b"\x90\x03" + body[:2] + b"\x00")
                    elif ptype == 12:  # PINGREQ
                        conn.sendall(b"\xd0\x00")
            conn.close()

    def inject_publish(self, topic: str, payload: bytes) -> None:
        if self._client is not None:
            self._client.sendall(build_mqtt_publish(topic, payload))

    def close(self) -> None:
        self._stop.set()
        self._sock.close()
        self._thread.join(timeout=1.5)


class TestHaMqttBridge(unittest.TestCase):
    def test_discovery_and_command_roundtrip(self) -> None:
        broker = FakeMqttBroker()
        cmds = []
        bridge = HaMqttBridge(
            {
                "enabled": True,
                "host": "127.0.0.1",
                "port": broker.port,
                "discovery_prefix": "homeassistant",
                "topic_prefix": "exm",
            },
            on_mesh_command=lambda did, siid, piid, val: cmds.append((did, siid, piid, val)),
        )
        try:
            bridge.start()
            dev = MeshDevice(did="lamp_1", name="Ceiling Lamp", pri_address=0x0010, category="cct_light")
            dev.last_values[(2, 1)] = True
            dev.last_values[(2, 2)] = 80
            dev.last_values[(2, 3)] = 4000
            bridge.publish_mesh_state(dev, 2, 1, True)
            bridge.publish_mibeacon_reading(
                "ble_01",
                "Room Sensor",
                "temperature",
                23.4,
                "sensor",
                {"device_class": "temperature"},
            )

            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not bridge.connected:
                time.sleep(0.05)
            self.assertTrue(bridge.connected)
            time.sleep(0.25)

            topics = [t for t, _ in broker.publishes]
            node = node_id_for_did("lamp_1")
            self.assertIn(f"homeassistant/light/{node}/light/config", topics)
            self.assertIn(f"exm/mesh/{node}/state", topics)

            # Inject command from Home Assistant back to bridge
            broker.inject_publish(
                f"exm/mesh/{node}/set",
                json.dumps({"state": "ON", "brightness": 45, "color_temp": 3200}).encode(),
            )
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(cmds) < 3:
                time.sleep(0.05)
            self.assertEqual(
                cmds,
                [
                    ("lamp_1", 2, 1, True),
                    ("lamp_1", 2, 2, 45),
                    ("lamp_1", 2, 3, 3200),
                ],
            )

            # BLE Mesh presence sensor publishes binary_sensor/occupancy + numeric prop + event (NOT switch!)
            sens = MeshDevice(did="es1_60", name="客厅人在", pri_address=0x0060, ele_num=1, category="sensor")
            bridge.publish_mesh_state(sens, 2, 1, True)
            bridge.publish_mesh_state(sens, 2, 3, 237.0)
            bridge.publish_mesh_event(sens, 2, 1, "01")
            time.sleep(0.25)

            snode = node_id_for_did("es1_60")
            pub_map = {t: p.decode("utf-8", errors="replace") for t, p in broker.publishes}
            self.assertIn(f"homeassistant/binary_sensor/{snode}/occupancy/config", pub_map)
            self.assertNotIn(f"homeassistant/switch/{snode}/switch_2/config", pub_map)
            self.assertEqual(pub_map.get(f"exm/mesh/{snode}/occupancy"), "ON")
            self.assertIn(f"homeassistant/sensor/{snode}/prop_2_3/config", pub_map)
            self.assertEqual(pub_map.get(f"exm/mesh/{snode}/prop_2_3"), "237.0")
            self.assertIn(f"homeassistant/sensor/{snode}/event/config", pub_map)
            self.assertEqual(pub_map.get(f"exm/mesh/{snode}/event"), "2:1:01")
        finally:
            bridge.stop()
            broker.close()

    def test_force_purge_and_ha_2026_discovery_metadata(self) -> None:
        bridge = HaMqttBridge(
            {
                "enabled": True,
                "host": "192.0.2.20",
                "port": 1883,
                "discovery_prefix": "homeassistant",
                "topic_prefix": "exm",
            }
        )
        # 1. Spec with energy sensor (total_increasing), enum sensor (enum + options),
        #    writable config number (mode + unit), binary sensor, and button event + custom light ranges
        spec = build_device_spec(
            {
                "s": [
                    {
                        "i": 2,
                        "t": "light",
                        "p": [
                            {"i": 1, "t": "on", "f": "bool", "a": "rwn"},
                            {"i": 2, "t": "brightness", "f": "uint16", "a": "rwn", "vr": [1, 65535, 1]},
                            {"i": 3, "t": "color-temperature", "f": "uint16", "a": "rwn", "u": "kelvin", "vr": [2000, 7000, 1]},
                        ],
                    },
                    {
                        "i": 3,
                        "t": "power-consumption",
                        "p": [
                            {"i": 1, "t": "power-consumption", "f": "float", "a": "rn", "u": "kWh", "vr": [0, 99999, 0.01]},
                        ],
                    },
                    {
                        "i": 4,
                        "t": "vendor",
                        "p": [
                            {"i": 1, "t": "wiring-method", "f": "uint8", "a": "rn", "vl": [[0, "Single Fire"], [1, "Zero Fire"]]},
                            {"i": 2, "t": "delay-time", "f": "uint16", "a": "rwn", "u": "s", "vr": [0, 3600, 1]},
                            {"i": 3, "t": "presence", "f": "bool", "a": "rn"},
                        ],
                        "e": [{"i": 1, "t": "click", "d": "Click"}],
                    },
                ]
            },
            urn="urn:miot-spec-v2:device:light:0000A001:demo-l1:1",
            model="demo.light.l1",
        )
        dev = MeshDevice(did="demo_l1", name="Demo Lamp", pri_address=0x0025, category="cct_light", spec=spec)
        bridge.register_mesh_device(dev, force=True)
        node = node_id_for_did("demo_l1")

        def _doc(path: str) -> dict:
            return json.loads(bridge._discovery_docs[f"homeassistant/{path}/config"].decode("utf-8"))

        light_doc = _doc(f"light/{node}/light")
        self.assertEqual(light_doc["brightness_scale"], 65535)
        self.assertEqual(light_doc["min_kelvin"], 2000)
        self.assertEqual(light_doc["max_kelvin"], 7000)

        # Once SIG 824E transport is active on the same spec, MQTT discovery switches to 1..100
        dev_sig = MeshDevice(
            did="demo_l1_sig",
            name="Demo Lamp SIG",
            pri_address=0x0026,
            category="cct_light",
            spec=spec,
            learned_proto="sig",
        )
        bridge.register_mesh_device(dev_sig, force=True)
        light_sig_doc = _doc(f"light/{node_id_for_did('demo_l1_sig')}/light")
        self.assertEqual(light_sig_doc["brightness_scale"], 100)

        energy_doc = _doc(f"sensor/{node}/spec_sensor_3_1")
        self.assertEqual(energy_doc["device_class"], "energy")
        self.assertEqual(energy_doc["state_class"], "total_increasing")
        self.assertEqual(energy_doc["unit_of_measurement"], "kWh")

        enum_doc = _doc(f"sensor/{node}/spec_sensor_4_1")
        self.assertEqual(enum_doc["device_class"], "enum")
        self.assertEqual(enum_doc["options"], ["Single Fire", "Zero Fire"])
        self.assertEqual(enum_doc["entity_category"], "diagnostic")

        num_doc = _doc(f"number/{node}/spec_number_4_2")
        self.assertEqual(num_doc["entity_category"], "config")
        self.assertEqual(num_doc["mode"], "box")
        self.assertEqual(num_doc["device_class"], "duration")

        bs_doc = _doc(f"binary_sensor/{node}/spec_binary_sensor_4_3")
        self.assertEqual(bs_doc["device_class"], "occupancy")

        ev_doc = _doc(f"event/{node}/ev_4")
        self.assertEqual(ev_doc["device_class"], "button")

        # Enum publish skips unmapped raw ints
        bridge._queue.clear()
        bridge.publish_mesh_state(dev, 4, 1, 99)
        self.assertEqual(len(bridge._queue), 0)
        bridge.publish_mesh_state(dev, 4, 1, 1)
        self.assertEqual(bridge._queue[-1][1], b"Zero Fire")

        # 2. force=True purges stale mesh_event, prop_*, spec_*, and ev_* topics
        sens = MeshDevice(did="sens_purge", name="Purge Sensor", pri_address=0x0040, category="sensor")
        bridge.publish_mesh_state(sens, 2, 3, 42)
        bridge.publish_mesh_event(sens, 2, 1, "01")
        snode = node_id_for_did("sens_purge")
        prop_topic = f"homeassistant/sensor/{snode}/prop_2_3/config"
        evt_topic = f"homeassistant/sensor/{snode}/event/config"
        self.assertIn(prop_topic, bridge._discovery_docs)
        self.assertIn(evt_topic, bridge._discovery_docs)

        sens.category = "switch"
        bridge.register_mesh_device(sens, force=True)
        self.assertEqual(bridge._pending_discovery.get(prop_topic), b"")
        self.assertEqual(bridge._pending_discovery.get(evt_topic), b"")
        self.assertNotIn(prop_topic, bridge._discovery_docs)
        self.assertNotIn(evt_topic, bridge._discovery_docs)

    def test_v080_mqtt_cover_outlet_group_and_dynamic_mibeacon(self) -> None:
        cmds: list[tuple[str, int, int, object]] = []
        bridge = HaMqttBridge(
            {
                "enabled": True,
                "host": "192.0.2.21",
                "port": 1883,
                "discovery_prefix": "homeassistant",
                "topic_prefix": "exm",
            },
            on_mesh_command=lambda did, s, p, v: cmds.append((did, s, p, v)),
        )

        # 1. MQTT Cover discovery, commands, state publishing, and force=True purge
        curt_spec = build_device_spec(
            {
                "s": [
                    {
                        "i": 2,
                        "t": "window-opener",
                        "p": [
                            {"i": 1, "t": "motor-control", "f": "uint8", "a": "w", "vl": [[0, "Pause"], [1, "Open"], [2, "Close"]]},
                            {"i": 2, "t": "target-position", "f": "uint8", "a": "rwn", "vr": [0, 100, 1]},
                            {"i": 3, "t": "current-position", "f": "uint8", "a": "rn", "vr": [0, 100, 1]},
                            {"i": 4, "t": "status", "f": "uint8", "a": "rn", "vl": [[0, "Stopped"], [1, "Opening"], [2, "Closing"]]},
                        ],
                    }
                ]
            },
            urn="urn:miot-spec-v2:device:window-opener:0000A0A1:demo-w1:1",
            model="demo.wopener.w1",
        )
        curt = MeshDevice(did="curt_1", name="Balcony Window", pri_address=0x0031, category="curtain", spec=curt_spec)
        bridge.register_mesh_device(curt, force=True)
        cnode = node_id_for_did("curt_1")
        cover_cfg_topic = f"homeassistant/cover/{cnode}/mesh_cover/config"
        self.assertIn(cover_cfg_topic, bridge._discovery_docs)
        cdoc = json.loads(bridge._discovery_docs[cover_cfg_topic].decode("utf-8"))
        self.assertEqual(cdoc["device_class"], "window")
        self.assertEqual(cdoc["payload_open"], "OPEN")
        self.assertEqual(cdoc["payload_close"], "CLOSE")
        self.assertEqual(cdoc["payload_stop"], "STOP")
        self.assertEqual(cdoc["position_topic"], f"exm/mesh/{cnode}/cover/position")
        self.assertEqual(cdoc["set_position_topic"], f"exm/mesh/{cnode}/cover_pos/set")
        self.assertEqual(cdoc["state_topic"], f"exm/mesh/{cnode}/cover/state")
        self.assertNotIn("optimistic", cdoc)

        bridge._handle_incoming_publish(f"exm/mesh/{cnode}/cover/set", b"OPEN")
        bridge._handle_incoming_publish(f"exm/mesh/{cnode}/cover/set", b"STOP")
        bridge._handle_incoming_publish(f"exm/mesh/{cnode}/cover/set", b"CLOSE")
        bridge._handle_incoming_publish(f"exm/mesh/{cnode}/cover_pos/set", b"65")
        self.assertEqual(
            cmds,
            [
                ("curt_1", 2, 1, 1),
                ("curt_1", 2, 1, 0),
                ("curt_1", 2, 1, 2),
                ("curt_1", 2, 2, 65),
            ],
        )

        bridge._queue.clear()
        bridge.publish_mesh_state(curt, 2, 3, 42)
        bridge.publish_mesh_state(curt, 2, 4, 1)
        bridge.publish_mesh_state(curt, 2, 4, 2)
        bridge.publish_mesh_state(curt, 2, 4, 0)
        q_list = [(t, p) for t, p, _r in bridge._queue]
        self.assertIn((f"exm/mesh/{cnode}/cover/position", b"42"), q_list)
        self.assertIn((f"exm/mesh/{cnode}/cover/state", b"opening"), q_list)
        self.assertIn((f"exm/mesh/{cnode}/cover/state", b"closing"), q_list)
        self.assertIn((f"exm/mesh/{cnode}/cover/state", b"stopped"), q_list)

        # Changing category with force=True purges mesh_cover
        curt.category = "switch"
        bridge.register_mesh_device(curt, force=True)
        self.assertEqual(bridge._pending_discovery.get(cover_cfg_topic), b"")
        self.assertNotIn(cover_cfg_topic, bridge._discovery_docs)

        # 2. Switch outlet device_class & group optimistic: True
        outlet_spec = build_device_spec(
            {"s": [{"i": 2, "t": "outlet", "p": [{"i": 1, "t": "on", "f": "bool", "a": "rwn"}]}]},
            urn="urn:miot-spec-v2:device:outlet:0000A002:demo-o1:1",
            model="demo.plug.o1",
        )
        plug = MeshDevice(did="plug_1", name="Wall Outlet", pri_address=0x0032, category="switch", spec=outlet_spec)
        bridge.register_mesh_device(plug, force=True)
        pnode = node_id_for_did("plug_1")
        pdoc = json.loads(bridge._discovery_docs[f"homeassistant/switch/{pnode}/switch_2/config"].decode("utf-8"))
        self.assertEqual(pdoc["device_class"], "outlet")

        grp_light = MeshDevice(did="grp_l", name="Group Lights", pri_address=0xC001, category="cct_light")
        grp_cover = MeshDevice(did="grp_c", name="Group Curtains", pri_address=0xC002, category="curtain")
        grp_sw = MeshDevice(did="grp_s", name="Group Switches", pri_address=0xC003, category="switch")
        for gdev in (grp_light, grp_cover, grp_sw):
            bridge.register_mesh_device(gdev, force=True)
        self.assertTrue(
            json.loads(bridge._discovery_docs[f"homeassistant/light/{node_id_for_did('grp_l')}/light/config"])["optimistic"]
        )
        self.assertTrue(
            json.loads(bridge._discovery_docs[f"homeassistant/cover/{node_id_for_did('grp_c')}/mesh_cover/config"])["optimistic"]
        )
        self.assertTrue(
            json.loads(bridge._discovery_docs[f"homeassistant/switch/{node_id_for_did('grp_s')}/switch_2/config"])["optimistic"]
        )

        # 3. Dynamic MiBeacon MQTT discovery for co2, distance, tamper, lock, close_range
        mb_did = "ble_a4c138998877"
        mb_node = node_id_for_did(mb_did)
        bridge.publish_mibeacon_reading(mb_did, "MultiSensor", "co2", 910, "sensor", {})
        bridge.publish_mibeacon_reading(mb_did, "MultiSensor", "occupancy_distance_m", 1.5, "sensor", {})
        bridge.publish_mibeacon_reading(mb_did, "MultiSensor", "tamper", "ON", "binary_sensor", {})
        bridge.publish_mibeacon_reading(mb_did, "MultiSensor", "locked", "OFF", "binary_sensor", {})
        bridge.publish_mibeacon_reading(mb_did, "MultiSensor", "occupancy_close_range", "ON", "binary_sensor", {})

        co2_doc = json.loads(bridge._discovery_docs[f"homeassistant/sensor/{mb_node}/co2/config"])
        self.assertEqual(co2_doc["device_class"], "carbon_dioxide")
        self.assertEqual(co2_doc["unit_of_measurement"], "ppm")
        self.assertEqual(co2_doc["state_class"], "measurement")

        dist_doc = json.loads(bridge._discovery_docs[f"homeassistant/sensor/{mb_node}/distance/config"])
        self.assertEqual(dist_doc["device_class"], "distance")
        self.assertEqual(dist_doc["unit_of_measurement"], "m")

        tamper_doc = json.loads(bridge._discovery_docs[f"homeassistant/binary_sensor/{mb_node}/tamper/config"])
        self.assertEqual(tamper_doc["device_class"], "tamper")

        lock_doc = json.loads(bridge._discovery_docs[f"homeassistant/binary_sensor/{mb_node}/lock/config"])
        self.assertEqual(lock_doc["device_class"], "lock")
        self.assertEqual(lock_doc["payload_on"], "OFF")
        self.assertEqual(lock_doc["payload_off"], "ON")

        cr_doc = json.loads(bridge._discovery_docs[f"homeassistant/binary_sensor/{mb_node}/close_range/config"])
        self.assertEqual(cr_doc["device_class"], "occupancy")

    def test_r3_mqtt_rgb_effect_multichannels_and_climate(self) -> None:
        cmds: list[tuple[str, int, int, object]] = []
        bridge = HaMqttBridge(
            {
                "enabled": True,
                "host": "192.0.2.22",
                "port": 1883,
                "discovery_prefix": "homeassistant",
                "topic_prefix": "exm",
            },
            on_mesh_command=lambda did, s, p, v: cmds.append((did, s, p, v)),
        )

        # 1. RGB + CCT + Effect light (valid HA schema:json discovery without invalid *_command_topic)
        rgb_spec = build_device_spec(
            {
                "s": [
                    {
                        "i": 10,
                        "t": "light",
                        "p": [
                            {"i": 1, "t": "on", "f": "bool", "a": "rwn"},
                            {"i": 3, "t": "brightness", "f": "uint8", "a": "rwn", "vr": [1, 100, 1]},
                            {"i": 4, "t": "color", "f": "uint32", "a": "rwn", "u": "rgb"},
                            {"i": 2, "t": "mode", "f": "uint8", "a": "rwn", "vl": [[1, "Warm"], [2, "Neon"]]},
                        ],
                    }
                ]
            },
            urn="urn:miot-spec-v2:device:light:0000A001:demo-rgb:1",
            model="demo.light.rgb",
        )
        rgb_dev = MeshDevice(did="rgb_1", name="RGB Strip", pri_address=0x0051, category="light", spec=rgb_spec)
        bridge.register_mesh_device(rgb_dev, force=True)
        rnode = node_id_for_did("rgb_1")
        rdoc = json.loads(bridge._discovery_docs[f"homeassistant/light/{rnode}/light/config"].decode("utf-8"))
        self.assertEqual(rdoc["schema"], "json")
        self.assertEqual(rdoc["supported_color_modes"], ["rgb"])
        self.assertTrue(rdoc["effect"])
        self.assertEqual(rdoc["effect_list"], ["Warm", "Neon"])
        self.assertNotIn("rgb_command_topic", rdoc)
        self.assertNotIn("effect_command_topic", rdoc)

        bridge._handle_incoming_publish(
            f"exm/mesh/{rnode}/set",
            json.dumps({"state": "ON", "brightness": 80, "color": {"r": 18, "g": 52, "b": 86}, "effect": "Neon"}).encode(),
        )
        self.assertIn(("rgb_1", 10, 1, True), cmds)
        self.assertIn(("rgb_1", 10, 3, 80), cmds)
        self.assertIn(("rgb_1", 10, 4, (18 << 16) | (52 << 8) | 86), cmds)
        self.assertIn(("rgb_1", 10, 2, 2), cmds)

        # 2. Multi-channel curtain discovery & commands
        cmds.clear()
        mc_spec = build_device_spec(
            {
                "s": [
                    {
                        "i": 14,
                        "t": "curtain",
                        "p": [
                            {"i": 1, "t": "motor-control", "f": "uint8", "a": "w", "vl": [[0, "Pause"], [1, "Open"], [2, "Close"]]},
                            {"i": 4, "t": "target-position", "f": "uint8", "a": "rwn", "vr": [0, 100, 1]},
                        ],
                    },
                    {
                        "i": 15,
                        "t": "curtain",
                        "p": [
                            {"i": 1, "t": "motor-control", "f": "uint8", "a": "w", "vl": [[0, "Pause"], [1, "Open"], [2, "Close"]]},
                            {"i": 4, "t": "target-position", "f": "uint8", "a": "rwn", "vr": [0, 100, 1]},
                        ],
                    },
                ]
            },
            urn="urn:miot-spec-v2:device:curtain:0000A00C:demo-mc:1",
            model="demo.curtain.mc",
        )
        mc_dev = MeshDevice(did="curt_mc", name="Dual Curtain", pri_address=0x0052, category="curtain", spec=mc_spec)
        bridge.register_mesh_device(mc_dev, force=True)
        mc_node = node_id_for_did("curt_mc")
        self.assertIn(f"homeassistant/cover/{mc_node}/mesh_cover/config", bridge._discovery_docs)
        self.assertIn(f"homeassistant/cover/{mc_node}/mesh_cover_s15/config", bridge._discovery_docs)
        bridge._handle_incoming_publish(f"exm/mesh/{mc_node}/cover_pos_s15/set", b"72")
        self.assertEqual(cmds, [("curt_mc", 15, 4, 72)])

        # 3. Climate discovery (with separate fan_siid & current_temp_siid), commands, state publish, and force=True purge
        cmds.clear()
        cl_spec = build_device_spec(
            {
                "s": [
                    {
                        "i": 16,
                        "t": "air-conditioner",
                        "p": [
                            {"i": 1, "t": "on", "f": "bool", "a": "rwn"},
                            {"i": 2, "t": "mode", "f": "uint8", "a": "rwn", "vl": [[1, "Cool"], [4, "Heat"]]},
                            {"i": 4, "t": "target-temperature", "f": "uint8", "a": "rwn", "vr": [16, 32, 1]},
                        ],
                    },
                    {"i": 17, "t": "fan-control", "p": [{"i": 1, "t": "fan-level", "f": "uint8", "a": "rwn", "vl": [[1, "Auto"], [2, "Low"]]}]},
                    {"i": 18, "t": "environment", "p": [{"i": 2, "t": "temperature", "f": "int8", "a": "rn"}]},
                ]
            },
            urn="urn:miot-spec-v2:device:air-conditioner:0000A004:demo-ac:1",
            model="demo.airc.ac1",
        )
        cl_dev = MeshDevice(did="ac_1", name="AC Unit", pri_address=0x0053, category="climate", spec=cl_spec)
        bridge.register_mesh_device(cl_dev, force=True)
        cl_node = node_id_for_did("ac_1")
        cl_topic = f"homeassistant/climate/{cl_node}/mesh_climate/config"
        cl_doc = json.loads(bridge._discovery_docs[cl_topic].decode("utf-8"))
        self.assertEqual(cl_doc["modes"], ["off", "cool", "heat"])
        self.assertEqual(cl_doc["fan_modes"], ["auto", "low"])
        self.assertEqual(cl_doc["temperature_unit"], "C")

        bridge._handle_incoming_publish(f"exm/mesh/{cl_node}/climate_mode/set", b"heat")
        bridge._handle_incoming_publish(f"exm/mesh/{cl_node}/climate_temp/set", b"25")
        bridge._handle_incoming_publish(f"exm/mesh/{cl_node}/climate_fan/set", b"low")
        self.assertEqual(
            cmds,
            [
                ("ac_1", 16, 1, True),
                ("ac_1", 16, 2, 4),
                ("ac_1", 16, 4, 25),
                ("ac_1", 17, 1, 2),
            ],
        )

        cl_dev.category = "switch"
        bridge.register_mesh_device(cl_dev, force=True)
        self.assertEqual(bridge._pending_discovery.get(cl_topic), b"")
        self.assertNotIn(cl_topic, bridge._discovery_docs)

    def test_mibeacon_button_event_and_device_trigger_discovery(self) -> None:
        bridge = HaMqttBridge(
            {
                "enabled": True,
                "host": "192.0.2.22",
                "port": 1883,
                "discovery_prefix": "homeassistant",
                "topic_prefix": "exm",
            }
        )
        bridge.publish_mibeacon_reading(
            "ble_btn1",
            "PTX Wireless",
            "action",
            "single",
            "sensor",
            {"icon": "mdi:gesture-tap-button"},
            model="ptx.btn.v1",
        )
        bnode = node_id_for_did("ble_btn1")
        ev_cfg = f"homeassistant/event/{bnode}/button/config"
        trig_cfg = f"homeassistant/device_automation/{bnode}/action_single/config"
        self.assertIn(f"homeassistant/sensor/{bnode}/action/config", bridge._discovery_docs)
        self.assertIn(ev_cfg, bridge._discovery_docs)
        self.assertIn(trig_cfg, bridge._discovery_docs)
        ev_doc = json.loads(bridge._discovery_docs[ev_cfg].decode("utf-8"))
        self.assertEqual(ev_doc["device_class"], "button")
        self.assertIn("single", ev_doc["event_types"])
        self.assertEqual(ev_doc["state_topic"], f"exm/ble/{bnode}/button_event")
        trig_doc = json.loads(bridge._discovery_docs[trig_cfg].decode("utf-8"))
        self.assertEqual(trig_doc["automation_type"], "trigger")
        self.assertEqual(trig_doc["type"], "button_short_press")
        self.assertEqual(trig_doc["subtype"], "button_1")
        self.assertEqual(trig_doc["payload"], "single")

        # Dynamic custom button slug appends to event_types and re-queues discovery
        bridge._queue.clear()
        bridge.publish_mibeacon_reading(
            "ble_btn1",
            "PTX Wireless",
            "action",
            "button_2_double",
            "sensor",
            {"icon": "mdi:gesture-tap-button"},
            model="ptx.btn.v1",
        )
        ev_doc2 = json.loads(bridge._discovery_docs[ev_cfg].decode("utf-8"))
        self.assertIn("button_2_double", ev_doc2["event_types"])
        self.assertIn(
            (f"exm/ble/{bnode}/button_event", b'{"event_type":"button_2_double"}', False),
            list(bridge._queue),
        )

    def test_plug_centiwatt_power_scaled_when_publishing_mesh_state(self) -> None:
        from xiaomi_mesh.miot_spec import build_device_spec

        spec = build_device_spec(
            {
                "s": [
                    {"i": 2, "t": "outlet", "p": [{"i": 1, "t": "on", "f": "bool", "a": "rwn"}]},
                    {
                        "i": 3,
                        "t": "power-consumption",
                        "p": [
                            {
                                "i": 1,
                                "t": "electric-power",
                                "f": "uint32",
                                "a": "rn",
                                "u": "watt",
                                "vr": [0, 350000, 1],
                            }
                        ],
                    },
                ]
            },
            model="zimi.plug.zncz01",
        )
        dev = MeshDevice(
            did="plug1",
            name="Rice Cooker Plug",
            mac="EC:4D:3E:CE:81:BF",
            pri_address=0x0010,
            category="plug",
            model="zimi.plug.zncz01",
            saved=True,
            spec=spec,
        )
        bridge = HaMqttBridge(
            {
                "enabled": True,
                "host": "192.0.2.22",
                "port": 1883,
                "discovery_prefix": "homeassistant",
                "topic_prefix": "exm",
            }
        )
        bridge.publish_mesh_state(dev, 3, 1, 465)
        node = node_id_for_did("plug1")
        self.assertIn(
            (f"exm/mesh/{node}/p_3_1/state", b"4.65", True),
            list(bridge._queue),
        )

    def test_scale_discovery_and_state_publishing(self) -> None:
        bridge = HaMqttBridge(
            {
                "enabled": True,
                "host": "192.0.2.23",
                "port": 1883,
                "discovery_prefix": "homeassistant",
                "topic_prefix": "exm",
            }
        )
        did = "ble_scale_01"
        snode = node_id_for_did(did)
        bridge.publish_mibeacon_reading(did, "Body Scale", "weight", 64.25, "sensor", {}, model="yunmai.scales.ms103")
        bridge.publish_mibeacon_reading(did, "Body Scale", "weight_non_stabilized", 64.1, "sensor", {}, model="yunmai.scales.ms103")
        bridge.publish_mibeacon_reading(did, "Body Scale", "impedance", 485, "sensor", {}, model="yunmai.scales.ms103")
        bridge.publish_mibeacon_reading(did, "Body Scale", "stabilized", True, "binary_sensor", {}, model="yunmai.scales.ms103")

        w_doc = json.loads(bridge._discovery_docs[f"homeassistant/sensor/{snode}/weight/config"].decode("utf-8"))
        self.assertEqual(w_doc["device_class"], "weight")
        self.assertEqual(w_doc["unit_of_measurement"], "kg")
        self.assertEqual(w_doc["state_class"], "measurement")
        self.assertEqual(w_doc["state_topic"], f"exm/ble/{snode}/weight")

        wns_doc = json.loads(
            bridge._discovery_docs[f"homeassistant/sensor/{snode}/weight_non_stabilized/config"].decode("utf-8")
        )
        self.assertEqual(wns_doc["device_class"], "weight")
        self.assertEqual(wns_doc["entity_category"], "diagnostic")

        imp_doc = json.loads(bridge._discovery_docs[f"homeassistant/sensor/{snode}/impedance/config"].decode("utf-8"))
        self.assertEqual(imp_doc["unit_of_measurement"], "Ω")
        self.assertEqual(imp_doc["state_class"], "measurement")

        stab_doc = json.loads(
            bridge._discovery_docs[f"homeassistant/binary_sensor/{snode}/stabilized/config"].decode("utf-8")
        )
        self.assertEqual(stab_doc["payload_on"], "ON")
        self.assertEqual(stab_doc["payload_off"], "OFF")

        q_list = list(bridge._queue)
        self.assertIn((f"exm/ble/{snode}/weight", b"64.25", True), q_list)
        self.assertIn((f"exm/ble/{snode}/weight_non_stabilized", b"64.1", True), q_list)
        self.assertIn((f"exm/ble/{snode}/impedance", b"485", True), q_list)
        self.assertIn((f"exm/ble/{snode}/stabilized", b"ON", True), q_list)

    def test_retained_state_dedup_and_no_orphan_rgb_or_effect_state_publishes(self) -> None:
        bridge = HaMqttBridge(
            {
                "enabled": True,
                "host": "192.0.2.24",
                "port": 1883,
                "discovery_prefix": "homeassistant",
                "topic_prefix": "exm",
            }
        )
        rgb_spec = build_device_spec(
            {
                "s": [
                    {
                        "i": 10,
                        "t": "light",
                        "p": [
                            {"i": 1, "t": "on", "f": "bool", "a": "rwn"},
                            {"i": 3, "t": "brightness", "f": "uint8", "a": "rwn", "vr": [1, 100, 1]},
                            {"i": 4, "t": "color", "f": "uint32", "a": "rwn", "u": "rgb"},
                            {"i": 2, "t": "mode", "f": "uint8", "a": "rwn", "vl": [[1, "Warm"], [2, "Neon"]]},
                        ],
                    }
                ]
            },
            urn="urn:miot-spec-v2:device:light:0000A001:demo-rgb2:1",
            model="demo.light.rgb2",
        )
        rgb_dev = MeshDevice(did="rgb_dedup", name="RGB Dedup", pri_address=0x0061, category="light", spec=rgb_spec)
        rgb_dev.last_values[(10, 1)] = True
        rgb_dev.last_values[(10, 3)] = 80
        rgb_dev.last_values[(10, 4)] = 0x123456
        rgb_dev.last_values[(10, 2)] = 2
        bridge.register_mesh_device(rgb_dev, force=True)

        bridge._queue.clear()
        bridge.publish_mesh_state(rgb_dev, 10, 4, 0x123456)
        rnode = node_id_for_did("rgb_dedup")
        state_topic = f"exm/mesh/{rnode}/state"
        self.assertEqual(len(bridge._queue), 1)
        self.assertEqual(bridge._queue[0][0], state_topic)
        self.assertTrue(bridge._queue[0][2])
        payload_doc = json.loads(bridge._queue[0][1].decode("utf-8"))
        self.assertEqual(payload_doc["color"], {"r": 0x12, "g": 0x34, "b": 0x56})
        self.assertEqual(payload_doc["effect"], "Neon")
        self.assertIn(state_topic, bridge._last_retained_state)

        # Ensure no orphan /rgb/state or /effect/state topics are queued or discovered
        all_topics = [t for t, _, _ in bridge._queue] + list(bridge._discovery_docs.keys())
        self.assertFalse(any(t.endswith(("/rgb/state", "/effect/state")) for t in all_topics))

        # Identical retained state publish is deduplicated and not re-queued
        bridge._queue.clear()
        bridge.publish_mesh_state(rgb_dev, 10, 4, 0x123456)
        bridge.publish_mesh_state(rgb_dev, 10, 1, True)
        self.assertEqual(len(bridge._queue), 0)

        # Changed state updates _last_retained_state and queues a new retained message
        rgb_dev.last_values[(10, 3)] = 55
        bridge.publish_mesh_state(rgb_dev, 10, 3, 55)
        self.assertEqual(len(bridge._queue), 1)
        self.assertEqual(json.loads(bridge._queue[0][1].decode("utf-8"))["brightness"], 55)

        # Passive MiBeacon retained reading also deduplicates identical payloads
        ble_did = "ble_temp_dedup"
        bridge.publish_mibeacon_reading(ble_did, "TH", "temperature", 24.5, "sensor", {})
        bridge._queue.clear()
        bridge.publish_mibeacon_reading(ble_did, "TH", "temperature", 24.5, "sensor", {})
        self.assertEqual(len(bridge._queue), 0)
        bridge.publish_mibeacon_reading(ble_did, "TH", "temperature", 25.0, "sensor", {})
        self.assertEqual(len(bridge._queue), 1)

    def test_yeelink_light3_mqtt_auto_command_and_state_rescaling(self) -> None:
        cmds: list[tuple[str, int, int, object]] = []
        bridge = HaMqttBridge(
            {
                "enabled": True,
                "host": "192.0.2.25",
                "port": 1883,
                "discovery_prefix": "homeassistant",
                "topic_prefix": "exm",
            },
            on_mesh_command=lambda did, s, p, v: cmds.append((did, s, p, v)),
        )
        l3_spec = build_device_spec(
            {
                "s": [
                    {
                        "i": 2,
                        "t": "light",
                        "p": [
                            {"i": 1, "t": "on", "f": "bool", "a": "rwn"},
                            {"i": 2, "t": "brightness", "f": "uint16", "u": "percentage", "a": "rwn", "vr": [1, 65535, 1]},
                            {"i": 3, "t": "color-temperature", "f": "uint16", "u": "kelvin", "a": "rwn", "vr": [2700, 6500, 1]},
                        ],
                    }
                ]
            },
            urn="urn:miot-spec-v2:device:light:0000A001:yeelink-light3:1:0000C802",
            model="yeelink.light.light3",
        )
        dev = MeshDevice(
            did="l3_mqtt",
            name="Yeelight L3",
            pri_address=0x0060,
            ele_num=2,
            category="cct_light",
            proto="auto",
            model="yeelink.light.light3",
            spec=l3_spec,
        )
        bridge.register_mesh_device(dev, force=True)
        node = node_id_for_did("l3_mqtt")
        disc_doc = json.loads(bridge._discovery_docs[f"homeassistant/light/{node}/light/config"].decode("utf-8"))
        self.assertEqual(disc_doc["brightness_scale"], 65535)

        # Unlearned auto command in 1..65535 is rescaled to 1..100 for SIG 824E + verification
        bridge._handle_incoming_publish(
            f"exm/mesh/{node}/set",
            json.dumps({"state": "ON", "brightness": 32896}).encode("utf-8"),
        )
        self.assertIn(("l3_mqtt", 2, 1, True), cmds)
        self.assertIn(("l3_mqtt", 2, 2, 50), cmds)

        # While unlearned discovery scale is still 65535, published state 50 scales back to ~32768
        bridge._queue.clear()
        dev.last_values[(2, 2)] = 50
        bridge.publish_mesh_state(dev, 2, 2, 50)
        st_payload = json.loads(bridge._queue[-1][1].decode("utf-8"))
        self.assertAlmostEqual(st_payload["brightness"], 32768, delta=400)

        # After learning sig proto, re-discovery switches scale to 100 and state publishes 50 verbatim
        dev.learned_proto = "sig"
        bridge.register_mesh_device(dev, force=True)
        disc_doc_sig = json.loads(bridge._discovery_docs[f"homeassistant/light/{node}/light/config"].decode("utf-8"))
        self.assertEqual(disc_doc_sig["brightness_scale"], 100)
        bridge._queue.clear()
        bridge.publish_mesh_state(dev, 2, 2, 50)
        st_payload_sig = json.loads(bridge._queue[-1][1].decode("utf-8"))
        self.assertEqual(st_payload_sig["brightness"], 50)

    def test_v0122_mqtt_discovery_suggested_area_and_room_updates(self) -> None:
        """Verify suggested_area is emitted on non-group Mesh & MiBeacon discovery and updates cleanly."""
        bridge = HaMqttBridge({"enabled": True, "host": "127.0.0.1"}, on_mesh_command=lambda *a: None)
        dev_lr = MeshDevice(
            did="lr_sw",
            name="Living Switch",
            pri_address=0x0041,
            ele_num=1,
            category="switch",
            room="Living Room",
        )
        grp_lr = MeshDevice(
            did="lr_grp",
            name="All Lights",
            pri_address=0xC001,
            ele_num=1,
            category="light",
            room="Living Room",
        )
        bridge.register_mesh_device(dev_lr, force=True)
        bridge.register_mesh_device(grp_lr, force=True)

        node_lr = node_id_for_did("lr_sw")
        node_grp = node_id_for_did("lr_grp")
        node_mb = node_id_for_did("ble_aabbcc001122")
        doc_lr = json.loads(bridge._discovery_docs[f"homeassistant/switch/{node_lr}/switch_2/config"].decode("utf-8"))
        doc_grp = json.loads(bridge._discovery_docs[f"homeassistant/light/{node_grp}/light/config"].decode("utf-8"))
        self.assertEqual(doc_lr["device"]["suggested_area"], "Living Room")
        self.assertNotIn("suggested_area", doc_grp["device"])

        bridge.publish_mibeacon_reading(
            "ble_aabbcc001122",
            "Bedroom Sensor",
            "temperature",
            23.5,
            "sensor",
            {"unit_of_measurement": "°C"},
            model="LYWSD03MMC",
            room="Bedroom",
        )
        mb_topic = f"homeassistant/sensor/{node_mb}/temperature/config"
        doc_mb = json.loads(bridge._discovery_docs[mb_topic].decode("utf-8"))
        self.assertEqual(doc_mb["device"]["suggested_area"], "Bedroom")

        bridge.publish_mibeacon_reading(
            "ble_aabbcc001122",
            "Bedroom Sensor",
            "temperature",
            24.0,
            "sensor",
            {"unit_of_measurement": "°C"},
            model="LYWSD03MMC",
            room="Study",
        )
        doc_mb_updated = json.loads(bridge._discovery_docs[mb_topic].decode("utf-8"))
        self.assertEqual(doc_mb_updated["device"]["suggested_area"], "Study")


if __name__ == "__main__":
    unittest.main()
