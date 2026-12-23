"""Loopback fake MQTT broker test for Home Assistant Auto-Discovery & Mesh commands."""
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


_load_split_part('_test_ha_mqtt_testhamqttbridge_1_1', globals())
_load_split_part('_test_ha_mqtt_testhamqttbridge_2_2', globals())
class TestHaMqttBridge(_TestHaMqttBridgeSplitMixin1, _TestHaMqttBridgeSplitMixin2, unittest.TestCase):
    pass


if __name__ == "__main__":
    unittest.main()
