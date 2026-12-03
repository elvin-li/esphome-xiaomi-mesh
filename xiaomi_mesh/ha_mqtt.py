"""Zero-dependency Home Assistant MQTT Auto-Discovery & local Mesh command bridge.

Pure Python 3 stdlib MQTT v3.1.1 over TCP/TLS (QoS 0, CleanSession, LWT).
Publishes instant (<5 ms LAN) Home Assistant Auto-Discovery configs and states
for Xiaomi MiBeacon sensors (`0xFE95`) and BLE Mesh 1.0/2.0 lights, switches,
dimmers, CCT ceiling lamps, and sensors, and dispatches HA commands back down
to the ESPHome proxy pool.
"""
from __future__ import annotations

import collections
import hashlib
import json
import logging
import os
import selectors
import socket
import ssl
import struct
import threading
import time
from typing import Callable

from .mesh_crypto import MeshDevice

_LOGGER = logging.getLogger(__name__)
_MAX_PACKET_BYTES = 64 * 1024
_KEEPALIVE_S = 30
_PING_INTERVAL_S = 20.0
_RECONNECT_S = 4.0


def node_id_for_did(did: str) -> str:
    digest = hashlib.sha1(did.strip().encode("utf-8")).hexdigest()[:10]
    return f"exm_{digest}"


def _enc_varlen(length: int) -> bytes:
    out = bytearray()
    while True:
        b = length % 128
        length //= 128
        if length > 0:
            b |= 0x80
        out.append(b)
        if length == 0:
            break
    return bytes(out)


def _enc_utf8(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack(">H", len(raw)) + raw


def build_mqtt_connect(
    client_id: str,
    *,
    username: str = "",
    password: str = "",
    will_topic: str = "",
    will_payload: bytes = b"offline",
    keepalive: int = _KEEPALIVE_S,
) -> bytes:
    flags = 0x02  # CleanSession
    payload = bytearray(_enc_utf8(client_id))
    if will_topic:
        flags |= 0x04 | 0x20  # Will Flag + Will Retain
        payload.extend(_enc_utf8(will_topic))
        payload.extend(struct.pack(">H", len(will_payload)) + will_payload)
    if username:
        flags |= 0x80
        payload.extend(_enc_utf8(username))
        if password:
            flags |= 0x40
            pw = password.encode("utf-8")
            payload.extend(struct.pack(">H", len(pw)) + pw)
    var_hdr = b"\x00\x04MQTT\x04" + bytes([flags]) + struct.pack(">H", keepalive)
    body = var_hdr + bytes(payload)
    return b"\x10" + _enc_varlen(len(body)) + body


def build_mqtt_publish(topic: str, payload: bytes, *, retain: bool = False) -> bytes:
    hdr_byte = 0x31 if retain else 0x30
    body = _enc_utf8(topic) + payload
    return bytes([hdr_byte]) + _enc_varlen(len(body)) + body


def build_mqtt_subscribe(packet_id: int, topic_filter: str) -> bytes:
    body = struct.pack(">H", packet_id & 0xFFFF) + _enc_utf8(topic_filter) + b"\x00"
    return b"\x82" + _enc_varlen(len(body)) + body


def parse_mqtt_packets(buf: bytearray) -> list[tuple[int, int, bytes]]:
    frames: list[tuple[int, int, bytes]] = []
    while len(buf) >= 2:
        first = buf[0]
        mult = 1
        rem_len = 0
        idx = 1
        complete = True
        while True:
            if idx >= len(buf):
                complete = False
                break
            encoded = buf[idx]
            rem_len += (encoded & 0x7F) * mult
            idx += 1
            if (encoded & 0x80) == 0:
                break
            mult *= 128
            if mult > 128 * 128 * 128:
                buf.clear()
                return frames
        if not complete:
            break
        if rem_len > _MAX_PACKET_BYTES:
            buf.clear()
            return frames
        total = idx + rem_len
        if len(buf) < total:
            break
        body = bytes(buf[idx:total])
        del buf[:total]
        frames.append(((first >> 4) & 0x0F, first & 0x0F, body))
    return frames


class HaMqttBridge:
    """Single-thread stdlib MQTT client publishing HA Auto-Discovery & receiving Mesh commands."""

    def __init__(
        self,
        config: dict,
        *,
        on_mesh_command: Callable[[str, int, int, object], None] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._cfg = dict(config)
        self._on_mesh_command = on_mesh_command
        self._queue: collections.deque[tuple[str, bytes, bool]] = collections.deque(maxlen=512)
        self._discovered: set[tuple[str, str]] = set()
        self._node_to_did: dict[str, str] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.connected: bool = False
        self.published: int = 0
        self.commands_rx: int = 0
        self.last_error: str = ""

    def update_config(self, config: dict) -> None:
        with self._lock:
            self._cfg = dict(config)
            self._discovered.clear()
        self.stop()
        if self._cfg.get("enabled") and self._cfg.get("host"):
            self.start()

    def start(self) -> None:
        with self._lock:
            if not self._cfg.get("enabled") or not self._cfg.get("host"):
                return
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run_loop, name="ha-mqtt", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self._thread = None
        self.connected = False

    def _enqueue(self, topic: str, payload: str | bytes, *, retain: bool = False) -> None:
        raw = payload.encode("utf-8") if isinstance(payload, str) else payload
        with self._lock:
            self._queue.append((topic, raw, retain))

    def publish_mibeacon_reading(
        self,
        did: str,
        name: str,
        key: str,
        value: object,
        component: str,
        meta: dict,
        *,
        model: str = "Xiaomi MiBeacon",
    ) -> None:
        if not self._cfg.get("enabled"):
            return
        node = node_id_for_did(did)
        disc_prefix = self._cfg.get("discovery_prefix", "homeassistant")
        topic_prefix = self._cfg.get("topic_prefix", "esphome_xiaomi_mesh")
        avail_topic = f"{topic_prefix}/bridge/status"
        state_topic = f"{topic_prefix}/ble/{node}/{key}"

        disc_key = (node, f"ble_{key}")
        if disc_key not in self._discovered:
            self._discovered.add(disc_key)
            cfg_topic = f"{disc_prefix}/{component}/{node}/{key}/config"
            doc = {
                "name": f"{name} {key}",
                "unique_id": f"{node}_{key}",
                "state_topic": state_topic,
                "availability_topic": avail_topic,
                "device": {
                    "identifiers": [node],
                    "name": name,
                    "manufacturer": "Xiaomi",
                    "model": model or "MiBeacon BLE",
                },
            }
            doc.update(meta)
            self._enqueue(cfg_topic, json.dumps(doc, separators=(",", ":")), retain=True)
        self._enqueue(state_topic, str(value), retain=True)

    def register_mesh_device(self, dev: MeshDevice) -> None:
        """Publish HA Auto-Discovery entity config for a Xiaomi BLE Mesh device."""
        if not self._cfg.get("enabled") or dev.pri_address <= 0:
            return
        node = node_id_for_did(dev.did)
        self._node_to_did[node] = dev.did
        disc_prefix = self._cfg.get("discovery_prefix", "homeassistant")
        topic_prefix = self._cfg.get("topic_prefix", "esphome_xiaomi_mesh")
        avail_topic = f"{topic_prefix}/bridge/status"
        device_obj = {
            "identifiers": [node],
            "name": dev.name or dev.did,
            "manufacturer": "Xiaomi",
            "model": dev.model or f"BLE Mesh ({dev.category})",
        }

        if dev.category in ("light", "dimmer", "cct_light"):
            if (node, "mesh_light") in self._discovered:
                return
            self._discovered.add((node, "mesh_light"))
            state_topic = f"{topic_prefix}/mesh/{node}/state"
            cmd_topic = f"{topic_prefix}/mesh/{node}/set"
            doc: dict = {
                "name": dev.name or dev.did,
                "unique_id": f"{node}_light",
                "schema": "json",
                "state_topic": state_topic,
                "command_topic": cmd_topic,
                "availability_topic": avail_topic,
                "brightness": True,
                "brightness_scale": 100,
                "device": device_obj,
            }
            if dev.category == "cct_light":
                doc["supported_color_modes"] = ["color_temp"]
                doc["color_temp_kelvin"] = True
                doc["min_kelvin"] = 2700
                doc["max_kelvin"] = 6500
            else:
                doc["supported_color_modes"] = ["brightness"]
            self._enqueue(f"{disc_prefix}/light/{node}/light/config", json.dumps(doc, separators=(",", ":")), retain=True)
            return

        if dev.category == "sensor":
            if (node, "mesh_occupancy") not in self._discovered:
                self._discovered.add((node, "mesh_occupancy"))
                state_topic = f"{topic_prefix}/mesh/{node}/occupancy"
                doc = {
                    "name": f"{dev.name or dev.did} Occupancy",
                    "unique_id": f"{node}_occupancy",
                    "device_class": "occupancy",
                    "state_topic": state_topic,
                    "availability_topic": avail_topic,
                    "payload_on": "ON",
                    "payload_off": "OFF",
                    "device": device_obj,
                }
                self._enqueue(
                    f"{disc_prefix}/binary_sensor/{node}/occupancy/config",
                    json.dumps(doc, separators=(",", ":")),
                    retain=True,
                )
            return

        # Default: 1..N gang switch/plug (including any learned non-consecutive MIoT siids)
        channels = dev.switch_siids()
        for idx, siid in enumerate(channels):
            ent_key = f"switch_{siid}"
            if (node, ent_key) in self._discovered:
                continue
            self._discovered.add((node, ent_key))
            state_topic = f"{topic_prefix}/mesh/{node}/ch{siid}/state"
            cmd_topic = f"{topic_prefix}/mesh/{node}/ch{siid}/set"
            suffix = f" Ch{idx + 1}" if len(channels) > 1 else ""
            doc = {
                "name": f"{dev.name or dev.did}{suffix}",
                "unique_id": f"{node}_{ent_key}",
                "state_topic": state_topic,
                "command_topic": cmd_topic,
                "availability_topic": avail_topic,
                "payload_on": "ON",
                "payload_off": "OFF",
                "device": device_obj,
            }
            self._enqueue(f"{disc_prefix}/switch/{node}/{ent_key}/config", json.dumps(doc, separators=(",", ":")), retain=True)

    def publish_mesh_state(self, dev: MeshDevice, siid: int, piid: int, value: object) -> None:
        if not self._cfg.get("enabled"):
            return
        self.register_mesh_device(dev)
        node = node_id_for_did(dev.did)
        disc_prefix = self._cfg.get("discovery_prefix", "homeassistant")
        topic_prefix = self._cfg.get("topic_prefix", "esphome_xiaomi_mesh")
        avail_topic = f"{topic_prefix}/bridge/status"

        if dev.category in ("light", "dimmer", "cct_light"):
            state_doc: dict = {
                "state": "ON" if bool(dev.last_values.get((2, 1), True)) else "OFF",
            }
            if (2, 2) in dev.last_values:
                state_doc["brightness"] = int(dev.last_values[(2, 2)])  # type: ignore[arg-type]
            if dev.category == "cct_light" and (2, 3) in dev.last_values:
                state_doc["color_temp"] = int(dev.last_values[(2, 3)])  # type: ignore[arg-type]
            self._enqueue(f"{topic_prefix}/mesh/{node}/state", json.dumps(state_doc, separators=(",", ":")), retain=True)
            return

        if dev.category == "sensor":
            if siid == 2 and piid == 1:
                payload = "ON" if bool(value) else "OFF"
                self._enqueue(f"{topic_prefix}/mesh/{node}/occupancy", payload, retain=True)
                return
            ent_key = f"prop_{siid}_{piid}"
            state_topic = f"{topic_prefix}/mesh/{node}/{ent_key}"
            if (node, ent_key) not in self._discovered:
                self._discovered.add((node, ent_key))
                device_obj = {
                    "identifiers": [node],
                    "name": dev.name or dev.did,
                    "manufacturer": "Xiaomi",
                    "model": dev.model or "BLE Mesh (sensor)",
                }
                meta: dict = {}
                label = f"Prop {siid}:{piid}"
                if siid == 3 and piid == 1 and isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 100:
                    label = "Battery"
                    meta = {"device_class": "battery", "unit_of_measurement": "%", "state_class": "measurement"}
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    meta = {"state_class": "measurement"}
                doc = {
                    "name": f"{dev.name or dev.did} {label}",
                    "unique_id": f"{node}_{ent_key}",
                    "state_topic": state_topic,
                    "availability_topic": avail_topic,
                    "device": device_obj,
                    **meta,
                }
                self._enqueue(
                    f"{disc_prefix}/sensor/{node}/{ent_key}/config",
                    json.dumps(doc, separators=(",", ":")),
                    retain=True,
                )
            self._enqueue(state_topic, str(value), retain=True)
            return

        if piid == 1:
            payload = "ON" if bool(value) else "OFF"
            self._enqueue(f"{topic_prefix}/mesh/{node}/ch{siid}/state", payload, retain=True)

    def publish_mesh_event(self, dev: MeshDevice, siid: int, eiid: int, data_hex: str = "") -> None:
        """Publish a Mesh MIoT event (`0xC8`/`0xCB`, e.g. presence approach/away or wireless switch click)."""
        if not self._cfg.get("enabled") or dev.pri_address <= 0:
            return
        self.register_mesh_device(dev)
        node = node_id_for_did(dev.did)
        disc_prefix = self._cfg.get("discovery_prefix", "homeassistant")
        topic_prefix = self._cfg.get("topic_prefix", "esphome_xiaomi_mesh")
        avail_topic = f"{topic_prefix}/bridge/status"
        state_topic = f"{topic_prefix}/mesh/{node}/event"
        if (node, "mesh_event") not in self._discovered:
            self._discovered.add((node, "mesh_event"))
            doc = {
                "name": f"{dev.name or dev.did} Event",
                "unique_id": f"{node}_event",
                "state_topic": state_topic,
                "availability_topic": avail_topic,
                "icon": "mdi:gesture-tap-button",
                "force_update": True,
                "device": {
                    "identifiers": [node],
                    "name": dev.name or dev.did,
                    "manufacturer": "Xiaomi",
                    "model": dev.model or f"BLE Mesh ({dev.category})",
                },
            }
            self._enqueue(
                f"{disc_prefix}/sensor/{node}/event/config",
                json.dumps(doc, separators=(",", ":")),
                retain=True,
            )
        val = f"{siid}:{eiid}:{data_hex}" if data_hex else f"{siid}:{eiid}"
        self._enqueue(state_topic, val, retain=False)

    def _handle_incoming_publish(self, topic: str, payload: bytes) -> None:
        if self._on_mesh_command is None:
            return
        topic_prefix = self._cfg.get("topic_prefix", "esphome_xiaomi_mesh")
        prefix = f"{topic_prefix}/mesh/"
        if not topic.startswith(prefix) or not topic.endswith("/set"):
            return
        rest = topic[len(prefix) : -len("/set")].split("/")
        node = rest[0]
        did = self._node_to_did.get(node)
        if not did:
            return
        text = payload.decode("utf-8", errors="replace").strip()
        self.commands_rx += 1

        # Switch channel topic: .../mesh/<node>/ch<siid>/set
        if len(rest) == 2 and rest[1].startswith("ch"):
            try:
                siid = int(rest[1][2:])
            except ValueError:
                return
            val = text.upper() in ("ON", "1", "TRUE")
            self._on_mesh_command(did, siid, 1, val)
            return

        # JSON Light topic: .../mesh/<node>/set
        if text.startswith("{"):
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                return
            if not isinstance(obj, dict):
                return
            if "state" in obj:
                self._on_mesh_command(did, 2, 1, str(obj["state"]).upper() == "ON")
            if "brightness" in obj:
                self._on_mesh_command(did, 2, 2, int(obj["brightness"]))
            if "color_temp" in obj:
                self._on_mesh_command(did, 2, 3, int(obj["color_temp"]))
        else:
            self._on_mesh_command(did, 2, 1, text.upper() in ("ON", "1", "TRUE"))

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            cfg = dict(self._cfg)
            host = str(cfg.get("host") or "").strip()
            port = int(cfg.get("port") or 1883)
            if not cfg.get("enabled") or not host:
                return
            sock: socket.socket | None = None
            sel = selectors.DefaultSelector()
            try:
                raw_sock = socket.create_connection((host, port), timeout=8.0)
                if cfg.get("tls"):
                    ctx = ssl.create_default_context()
                    sock = ctx.wrap_socket(raw_sock, server_hostname=host)
                else:
                    sock = raw_sock
                sock.setblocking(False)
                topic_prefix = str(cfg.get("topic_prefix") or "esphome_xiaomi_mesh")
                avail_topic = f"{topic_prefix}/bridge/status"
                conn_pkt = build_mqtt_connect(
                    f"esphome_xiaomi_mesh_{os.getpid()}",
                    username=str(cfg.get("username") or ""),
                    password=str(cfg.get("password") or ""),
                    will_topic=avail_topic,
                    will_payload=b"offline",
                )
                self._send_all_blocking(sock, conn_pkt)
                sel.register(sock, selectors.EVENT_READ)

                rx_buf = bytearray()
                connack_ok = False
                deadline = time.monotonic() + 5.0
                while not connack_ok and time.monotonic() < deadline and not self._stop.is_set():
                    if not sel.select(timeout=0.2):
                        continue
                    chunk = sock.recv(4096)
                    if not chunk:
                        raise ConnectionError("broker closed before CONNACK")
                    rx_buf.extend(chunk)
                    for ptype, _fl, body in parse_mqtt_packets(rx_buf):
                        if ptype == 2 and len(body) >= 2:
                            if body[1] != 0:
                                raise ConnectionError(f"MQTT CONNACK rejected (rc={body[1]})")
                            connack_ok = True
                if not connack_ok:
                    raise TimeoutError("MQTT CONNACK timeout")

                self.connected = True
                self.last_error = ""
                self._send_all_blocking(sock, build_mqtt_publish(avail_topic, b"online", retain=True))
                self._send_all_blocking(sock, build_mqtt_subscribe(1, f"{topic_prefix}/mesh/+/set"))
                self._send_all_blocking(sock, build_mqtt_subscribe(2, f"{topic_prefix}/mesh/+/+/set"))

                last_ping = time.monotonic()
                while not self._stop.is_set():
                    # Flush outgoing queue
                    while True:
                        with self._lock:
                            if not self._queue:
                                break
                            topic, payload, retain = self._queue.popleft()
                        self._send_all_blocking(sock, build_mqtt_publish(topic, payload, retain=retain))
                        self.published += 1

                    now = time.monotonic()
                    if now - last_ping >= _PING_INTERVAL_S:
                        self._send_all_blocking(sock, b"\xc0\x00")  # PINGREQ
                        last_ping = now

                    if sel.select(timeout=0.15):
                        chunk = sock.recv(4096)
                        if not chunk:
                            raise ConnectionError("broker closed connection")
                        rx_buf.extend(chunk)
                        for ptype, flags, body in parse_mqtt_packets(rx_buf):
                            if ptype == 3 and len(body) >= 2:  # PUBLISH
                                tlen = struct.unpack_from(">H", body, 0)[0]
                                if 2 + tlen <= len(body):
                                    topic_s = body[2 : 2 + tlen].decode("utf-8", errors="replace")
                                    qos = (flags >> 1) & 0x03
                                    p_start = 2 + tlen + (2 if qos > 0 else 0)
                                    self._handle_incoming_publish(topic_s, body[p_start:])
            except Exception as exc:  # noqa: BLE001
                self.connected = False
                self.last_error = str(exc)
                _LOGGER.debug("HA MQTT disconnected: %s", exc)
            finally:
                sel.close()
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
                self.connected = False
            self._stop.wait(_RECONNECT_S)

    @staticmethod
    def _send_all_blocking(sock: socket.socket, data: bytes) -> None:
        sock.setblocking(True)
        try:
            sock.sendall(data)
        finally:
            sock.setblocking(False)
