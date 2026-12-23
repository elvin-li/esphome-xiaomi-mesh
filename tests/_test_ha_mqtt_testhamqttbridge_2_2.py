from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_ha_mqtt', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _TestHaMqttBridgeSplitMixin2:
    __slots__ = ()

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
