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
            except socket.timeout:
                continue
            except OSError:
                break
            self._client = conn
            conn.settimeout(0.2)
            buf = bytearray()
            while not self._stop.is_set():
                try:
                    data = conn.recv(4096)
                except socket.timeout:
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


if __name__ == "__main__":
    unittest.main()
