"""Zero-dependency Home Assistant MQTT Auto-Discovery & local Mesh command bridge.

Pure Python 3 stdlib MQTT v3.1.1 over TCP/TLS (QoS 0, CleanSession, LWT).
Publishes instant (<5 ms LAN) Home Assistant Auto-Discovery configs and states
for Xiaomi MiBeacon sensors (`0xFE95`) and BLE Mesh 1.0/2.0 lights, switches,
dimmers, CCT ceiling lamps, and sensors, and dispatches HA commands back down
to the ESPHome proxy pool.
"""
from __future__ import annotations

import collections
import contextlib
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
from collections.abc import Callable

from .mesh_crypto import MeshDevice

_LOGGER = logging.getLogger(__name__)
_MAX_PACKET_BYTES = 64 * 1024
_KEEPALIVE_S = 30
_PING_INTERVAL_S = 20.0
_RECONNECT_S = 4.0
_ST_U16_BE = struct.Struct(">H")


def node_id_for_did(did: str) -> str:
    digest = hashlib.sha1(did.strip().encode("utf-8")).hexdigest()[:10]
    return f"exm_{digest}"


def _enc_varlen(length: int) -> bytes:
    if length < 0x80:
        return bytes((length,))
    out = bytearray()
    while True:
        b = length & 0x7F
        length >>= 7
        if length > 0:
            b |= 0x80
        out.append(b)
        if length == 0:
            break
    return bytes(out)


def _enc_utf8(text: str) -> bytes:
    raw = text.encode("utf-8")
    return _ST_U16_BE.pack(len(raw)) + raw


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
        payload.extend(_ST_U16_BE.pack(len(will_payload)) + will_payload)
    if username:
        flags |= 0x80
        payload.extend(_enc_utf8(username))
        if password:
            flags |= 0x40
            pw = password.encode("utf-8")
            payload.extend(_ST_U16_BE.pack(len(pw)) + pw)
    var_hdr = b"\x00\x04MQTT\x04" + bytes([flags]) + _ST_U16_BE.pack(keepalive)
    body = var_hdr + bytes(payload)
    return b"\x10" + _enc_varlen(len(body)) + body


def build_mqtt_publish(topic: str, payload: bytes, *, retain: bool = False) -> bytes:
    hdr_byte = 0x31 if retain else 0x30
    body = _enc_utf8(topic) + payload
    return bytes([hdr_byte]) + _enc_varlen(len(body)) + body


def build_mqtt_subscribe(packet_id: int, topic_filter: str) -> bytes:
    body = _ST_U16_BE.pack(packet_id & 0xFFFF) + _enc_utf8(topic_filter) + b"\x00"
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
                raise ValueError("malformed MQTT remaining length")
        if not complete:
            break
        if rem_len > _MAX_PACKET_BYTES:
            buf.clear()
            raise ValueError(f"MQTT packet too large: {rem_len}")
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
        on_connect: Callable[[], None] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._cfg = dict(config)
        self._on_mesh_command = on_mesh_command
        self._on_connect = on_connect
        self._queue: collections.deque[tuple[str, bytes, bool]] = collections.deque(maxlen=512)
        # Dedicated discovery stores immune to state queue maxlen eviction:
        #   _discovered: (node, ent_key) -> cfg_topic
        #   _discovery_docs: cfg_topic -> payload_bytes
        #   _pending_discovery: cfg_topic -> payload_bytes (empty bytes clears retained config in HA)
        self._discovered: dict[tuple[str, str], str] = {}
        self._discovery_docs: dict[str, bytes] = {}
        self._pending_discovery: dict[str, bytes] = {}
        self._node_to_did: dict[str, str] = {}
        self._node_spec_props: dict[tuple[str, int, int], object] = {}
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
            self._discovery_docs.clear()
            self._pending_discovery.clear()
            enabled = bool(self._cfg.get("enabled") and self._cfg.get("host"))
        self.stop()
        if enabled:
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

    def _topic_prefixes_locked(self) -> tuple[str, str, str]:
        disc_prefix = str(self._cfg.get("discovery_prefix") or "homeassistant")
        topic_prefix = str(self._cfg.get("topic_prefix") or "esphome_xiaomi_mesh")
        return disc_prefix, topic_prefix, f"{topic_prefix}/bridge/status"

    def _queue_discovery_locked(self, disc_key: tuple[str, str], cfg_topic: str, doc: dict) -> None:
        raw_doc = json.dumps(doc, separators=(",", ":")).encode("utf-8")
        self._discovered[disc_key] = cfg_topic
        self._discovery_docs[cfg_topic] = raw_doc
        self._pending_discovery[cfg_topic] = raw_doc

    def _unregister_node_locked(self, node: str, *, clear_mapping: bool) -> None:
        if clear_mapping:
            self._node_to_did.pop(node, None)
            for k in [key for key in self._node_spec_props if key[0] == node]:
                self._node_spec_props.pop(k, None)
        for key in [k for k in self._discovered if k[0] == node]:
            cfg_topic = self._discovered.pop(key)
            self._discovery_docs.pop(cfg_topic, None)
            self._pending_discovery[cfg_topic] = b""

    def _requeue_all_discovery(self) -> None:
        with self._lock:
            for topic, raw in self._discovery_docs.items():
                self._pending_discovery[topic] = raw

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
        with self._lock:
            if not self._cfg.get("enabled"):
                return
            node = node_id_for_did(did)
            disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()
            state_topic = f"{topic_prefix}/ble/{node}/{key}"
            is_event = key == "action"

            disc_key = (node, f"ble_{key}")
            if disc_key not in self._discovered:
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
                if is_event:
                    doc["force_update"] = True
                doc.update(meta)
                self._queue_discovery_locked(disc_key, cfg_topic, doc)
            self._queue.append((state_topic, str(value).encode("utf-8"), not is_event))

    def _register_mesh_device_locked(self, dev: MeshDevice, *, force: bool = False) -> None:
        if not self._cfg.get("enabled") or not dev.saved or dev.pri_address <= 0:
            return
        node = node_id_for_did(dev.did)
        self._node_to_did[node] = dev.did
        disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()
        device_obj = {
            "identifiers": [node],
            "name": dev.name or dev.did,
            "manufacturer": "Xiaomi",
            "model": dev.model or f"BLE Mesh ({dev.category})",
        }

        desired: dict[tuple[str, str], tuple[str, bytes]] = {}
        if dev.category in ("light", "dimmer", "cct_light"):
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
            desired[(node, "mesh_light")] = (
                f"{disc_prefix}/light/{node}/light/config",
                json.dumps(doc, separators=(",", ":")).encode("utf-8"),
            )
        elif dev.category == "sensor":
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
            desired[(node, "mesh_occupancy")] = (
                f"{disc_prefix}/binary_sensor/{node}/occupancy/config",
                json.dumps(doc, separators=(",", ":")).encode("utf-8"),
            )
        else:
            channels = dev.switch_siids()
            for idx, siid in enumerate(channels):
                ent_key = f"switch_{siid}"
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
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/switch/{node}/{ent_key}/config",
                    json.dumps(doc, separators=(",", ":")).encode("utf-8"),
                )

        if dev.spec is not None:
            for prop in dev.spec.extended_properties:
                kind = prop.entity_kind
                if kind not in ("switch", "select", "number", "sensor", "binary_sensor"):
                    continue
                self._node_spec_props[(node, prop.siid, prop.piid)] = prop
                ent_key = f"spec_{kind}_{prop.siid}_{prop.piid}"
                base_topic = f"{topic_prefix}/mesh/{node}/p_{prop.siid}_{prop.piid}"
                pdoc: dict = {
                    "name": f"{dev.name or dev.did} {prop.name}",
                    "unique_id": f"{node}_{ent_key}",
                    "state_topic": f"{base_topic}/state",
                    "availability_topic": avail_topic,
                    "device": device_obj,
                }
                if prop.is_config:
                    pdoc["entity_category"] = "config"
                if kind == "switch":
                    pdoc["command_topic"] = f"{base_topic}/set"
                    pdoc["payload_on"] = "ON"
                    pdoc["payload_off"] = "OFF"
                elif kind == "select":
                    pdoc["command_topic"] = f"{base_topic}/set"
                    pdoc["options"] = prop.option_labels()
                elif kind == "number":
                    pdoc["command_topic"] = f"{base_topic}/set"
                    if prop.value_range is not None:
                        pdoc["min"] = prop.value_range[0]
                        pdoc["max"] = prop.value_range[1]
                        pdoc["step"] = prop.value_range[2]
                    if prop.unit:
                        pdoc["unit_of_measurement"] = prop.unit
                elif kind == "binary_sensor":
                    pdoc["payload_on"] = "ON"
                    pdoc["payload_off"] = "OFF"
                elif kind == "sensor":
                    if prop.unit and not prop.value_list:
                        pdoc["unit_of_measurement"] = prop.unit
                    if prop.device_class and not prop.value_list:
                        pdoc["device_class"] = prop.device_class
                    if not prop.value_list and prop.fmt in ("uint8", "int8", "uint16", "int16", "uint32", "int32", "float"):
                        pdoc["state_class"] = "measurement"
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/{kind}/{node}/{ent_key}/config",
                    json.dumps(pdoc, separators=(",", ":")).encode("utf-8"),
                )
            if dev.spec.event_groups:
                ev_doc = {
                    "name": f"{dev.name or dev.did} Event",
                    "unique_id": f"{node}_event",
                    "state_topic": f"{topic_prefix}/mesh/{node}/event",
                    "availability_topic": avail_topic,
                    "icon": "mdi:gesture-tap-button",
                    "force_update": True,
                    "device": device_obj,
                }
                desired[(node, "mesh_event")] = (
                    f"{disc_prefix}/sensor/{node}/event/config",
                    json.dumps(ev_doc, separators=(",", ":")).encode("utf-8"),
                )
                for grp in dev.spec.event_groups:
                    grp_key = f"ev_{grp.siid}"
                    grp_doc: dict = {
                        "name": f"{dev.name or dev.did} {grp.name}",
                        "unique_id": f"{node}_{grp_key}",
                        "state_topic": f"{topic_prefix}/mesh/{node}/{grp_key}",
                        "availability_topic": avail_topic,
                        "event_types": list(grp.event_types),
                        "device": device_obj,
                    }
                    if grp.service_type in ("switch-sensor", "switch", "gateway"):
                        grp_doc["device_class"] = "button"
                    desired[(node, grp_key)] = (
                        f"{disc_prefix}/event/{node}/{grp_key}/config",
                        json.dumps(grp_doc, separators=(",", ":")).encode("utf-8"),
                    )

        if force:
            # Clear stale primary/spec entities if device category, channel count, or spec changed
            for old_key in list(self._discovered.keys()):
                if old_key[0] != node:
                    continue
                if old_key[1].startswith(("mesh_light", "mesh_occupancy", "switch_", "spec_", "ev_")) and old_key not in desired:
                    old_topic = self._discovered.pop(old_key)
                    self._discovery_docs.pop(old_topic, None)
                    self._pending_discovery[old_topic] = b""

        for dkey, (cfg_topic, raw_doc) in desired.items():
            if force or dkey not in self._discovered or self._discovery_docs.get(cfg_topic) != raw_doc:
                self._discovered[dkey] = cfg_topic
                self._discovery_docs[cfg_topic] = raw_doc
                self._pending_discovery[cfg_topic] = raw_doc

    def register_mesh_device(self, dev: MeshDevice, *, force: bool = False) -> None:
        """Publish HA Auto-Discovery entity config for a Xiaomi BLE Mesh device."""
        with self._lock:
            self._register_mesh_device_locked(dev, force=force)

    def unregister_mesh_device(self, did: str) -> None:
        """Remove all Home Assistant MQTT discovery configs for a deleted Mesh device."""
        with self._lock:
            self._unregister_node_locked(node_id_for_did(did), clear_mapping=True)

    def unregister_mibeacon_device(self, did: str) -> None:
        """Remove all Home Assistant MQTT discovery configs for a deleted MiBeacon device."""
        with self._lock:
            self._unregister_node_locked(node_id_for_did(did), clear_mapping=False)

    def publish_mesh_state(self, dev: MeshDevice, siid: int, piid: int, value: object) -> None:
        with self._lock:
            if not self._cfg.get("enabled") or not dev.saved or dev.pri_address <= 0:
                return
            self._register_mesh_device_locked(dev, force=False)
            node = node_id_for_did(dev.did)
            disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()

            if dev.spec is not None:
                sprop = dev.spec.get_property(siid, piid)
                if sprop is not None and sprop.entity_kind and sprop.entity_kind != "primary":
                    st_topic = f"{topic_prefix}/mesh/{node}/p_{siid}_{piid}/state"
                    if sprop.entity_kind in ("switch", "binary_sensor"):
                        raw_val = b"ON" if bool(value) else b"OFF"
                    elif sprop.value_list:
                        lbl = sprop.label_for_value(value)
                        raw_val = (lbl if lbl is not None else str(value)).encode("utf-8")
                    else:
                        raw_val = str(value).encode("utf-8")
                    self._queue.append((st_topic, raw_val, True))
                    return

            if dev.category in ("light", "dimmer", "cct_light"):
                state_doc: dict = {
                    "state": "ON" if bool(dev.last_values.get((2, 1), True)) else "OFF",
                    "color_mode": "color_temp" if dev.category == "cct_light" else "brightness",
                }
                if (2, 2) in dev.last_values:
                    try:
                        state_doc["brightness"] = max(0, min(100, int(round(float(dev.last_values[(2, 2)])))))  # type: ignore[arg-type]
                    except (ValueError, TypeError):
                        pass
                if dev.category == "cct_light" and (2, 3) in dev.last_values:
                    try:
                        state_doc["color_temp"] = max(2700, min(6500, int(round(float(dev.last_values[(2, 3)])))))  # type: ignore[arg-type]
                    except (ValueError, TypeError):
                        pass
                self._queue.append(
                    (
                        f"{topic_prefix}/mesh/{node}/state",
                        json.dumps(state_doc, separators=(",", ":")).encode("utf-8"),
                        True,
                    )
                )
                return

            if dev.category == "sensor":
                if siid == 2 and piid == 1:
                    payload = b"ON" if bool(value) else b"OFF"
                    self._queue.append((f"{topic_prefix}/mesh/{node}/occupancy", payload, True))
                    return
                ent_key = f"prop_{siid}_{piid}"
                state_topic = f"{topic_prefix}/mesh/{node}/{ent_key}"
                if (node, ent_key) not in self._discovered:
                    cfg_topic = f"{disc_prefix}/sensor/{node}/{ent_key}/config"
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
                    self._queue_discovery_locked((node, ent_key), cfg_topic, doc)
                self._queue.append((state_topic, str(value).encode("utf-8"), True))
                return

            if piid == 1 and siid in dev.switch_siids():
                payload = b"ON" if bool(value) else b"OFF"
                self._queue.append((f"{topic_prefix}/mesh/{node}/ch{siid}/state", payload, True))

    def publish_mesh_event(
        self,
        dev: MeshDevice,
        siid: int,
        eiid: int,
        data_hex: str = "",
        *,
        label: str = "",
        event_slug: str = "",
    ) -> None:
        """Publish a Mesh MIoT event (`0xC8`/`0xCB`, e.g. presence approach/away or wireless switch click)."""
        with self._lock:
            if not self._cfg.get("enabled") or not dev.saved or dev.pri_address <= 0:
                return
            self._register_mesh_device_locked(dev, force=False)
            node = node_id_for_did(dev.did)
            disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()
            state_topic = f"{topic_prefix}/mesh/{node}/event"
            if (node, "mesh_event") not in self._discovered:
                cfg_topic = f"{disc_prefix}/sensor/{node}/event/config"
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
                self._queue_discovery_locked((node, "mesh_event"), cfg_topic, doc)
            if label:
                val = f"{label} ({data_hex})" if data_hex else label
            else:
                val = f"{siid}:{eiid}:{data_hex}" if data_hex else f"{siid}:{eiid}"
            self._queue.append((state_topic, val.encode("utf-8"), False))
            if event_slug and (node, f"ev_{siid}") in self._discovered:
                ev_payload = json.dumps(
                    {
                        "event_type": event_slug,
                        "siid": siid,
                        "eiid": eiid,
                        "data_hex": data_hex,
                    },
                    separators=(",", ":"),
                ).encode("utf-8")
                self._queue.append((f"{topic_prefix}/mesh/{node}/ev_{siid}", ev_payload, False))

    def _handle_incoming_publish(self, topic: str, payload: bytes) -> None:
        with self._lock:
            disc_prefix, topic_prefix, _ = self._topic_prefixes_locked()
            node_map = dict(self._node_to_did)
            spec_props = dict(self._node_spec_props)

        # Home Assistant birth message -> re-announce all discovery docs & states
        if topic == f"{disc_prefix}/status":
            if payload.decode("utf-8", errors="replace").strip().lower() == "online":
                self._requeue_all_discovery()
                if self._on_connect is not None:
                    try:
                        self._on_connect()
                    except Exception:  # noqa: BLE001
                        pass
            return

        if self._on_mesh_command is None:
            return
        prefix = f"{topic_prefix}/mesh/"
        if not topic.startswith(prefix) or not topic.endswith("/set"):
            return
        rest = topic[len(prefix) : -len("/set")].split("/")
        node = rest[0]
        did = node_map.get(node)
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

        # MIoT-Spec extended property topic: .../mesh/<node>/p_<siid>_<piid>/set
        if len(rest) == 2 and rest[1].startswith("p_"):
            parts = rest[1].split("_")
            if len(parts) == 3:
                try:
                    siid = int(parts[1])
                    piid = int(parts[2])
                except ValueError:
                    return
                sprop = spec_props.get((node, siid, piid))
                cmd_val: object = text
                if sprop is not None:
                    kind = getattr(sprop, "entity_kind", "")
                    if kind == "switch":
                        cmd_val = text.upper() in ("ON", "1", "TRUE")
                    elif kind == "select":
                        mapped = sprop.value_for_label(text)  # type: ignore[attr-defined]
                        if mapped is None:
                            return
                        cmd_val = mapped
                    elif kind == "number":
                        try:
                            cmd_val = float(text) if getattr(sprop, "fmt", "") == "float" else int(round(float(text)))
                        except ValueError:
                            return
                self._on_mesh_command(did, siid, piid, cmd_val)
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
                try:
                    self._on_mesh_command(did, 2, 2, int(round(float(obj["brightness"]))))
                except (ValueError, TypeError):
                    pass
            ct_val = obj.get("color_temp_kelvin")
            if ct_val is None:
                ct_val = obj.get("color_temp")
            if ct_val is not None:
                try:
                    self._on_mesh_command(did, 2, 3, int(round(float(ct_val))))
                except (ValueError, TypeError):
                    pass
        else:
            self._on_mesh_command(did, 2, 1, text.upper() in ("ON", "1", "TRUE"))

    @staticmethod
    def _recv_nonblocking(sock: socket.socket) -> bytes | None:
        """Read available bytes from non-blocking TCP/TLS socket (`None` = EAGAIN/WantRead, `b''` = EOF)."""
        try:
            return sock.recv(4096)
        except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
            return None

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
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
                disc_prefix = str(cfg.get("discovery_prefix") or "homeassistant")
                topic_prefix = str(cfg.get("topic_prefix") or "esphome_xiaomi_mesh")
                avail_topic = f"{topic_prefix}/bridge/status"
                client_id = f"exm_{os.getpid()}_{id(self) & 0xFFFF:04x}"
                conn_pkt = build_mqtt_connect(
                    client_id,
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
                    has_pending = isinstance(sock, ssl.SSLSocket) and sock.pending() > 0
                    if not has_pending and not sel.select(timeout=0.2):
                        continue
                    chunk = self._recv_nonblocking(sock)
                    if chunk is None:
                        continue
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
                self._send_all_blocking(sock, build_mqtt_subscribe(3, f"{disc_prefix}/status"))
                self._requeue_all_discovery()
                if self._on_connect is not None:
                    try:
                        self._on_connect()
                    except Exception:  # noqa: BLE001
                        pass

                now = time.monotonic()
                last_ping = now
                last_rx = now
                while not self._stop.is_set():
                    # 1. Flush retained discovery configs first (pop only AFTER send succeeds)
                    while True:
                        with self._lock:
                            if not self._pending_discovery:
                                break
                            d_topic = next(iter(self._pending_discovery))
                            d_payload = self._pending_discovery[d_topic]
                        self._send_all_blocking(sock, build_mqtt_publish(d_topic, d_payload, retain=True))
                        with self._lock:
                            if self._pending_discovery.get(d_topic) == d_payload:
                                self._pending_discovery.pop(d_topic, None)
                        self.published += 1

                    # 2. Flush state/event queue (pop only AFTER send succeeds)
                    while True:
                        with self._lock:
                            if not self._queue:
                                break
                            item = self._queue[0]
                        topic, payload, retain = item
                        self._send_all_blocking(sock, build_mqtt_publish(topic, payload, retain=retain))
                        with self._lock:
                            if self._queue and self._queue[0] == item:
                                self._queue.popleft()
                        self.published += 1

                    now = time.monotonic()
                    if now - last_rx > _KEEPALIVE_S * 1.5:
                        raise TimeoutError("MQTT keepalive timeout (no PINGRESP)")
                    if now - last_ping >= _PING_INTERVAL_S:
                        self._send_all_blocking(sock, b"\xc0\x00")  # PINGREQ
                        last_ping = now

                    has_pending = isinstance(sock, ssl.SSLSocket) and sock.pending() > 0
                    if has_pending or sel.select(timeout=0.1):
                        while True:
                            chunk = self._recv_nonblocking(sock)
                            if chunk is None:
                                break
                            if not chunk:
                                raise ConnectionError("broker closed connection")
                            last_rx = time.monotonic()
                            rx_buf.extend(chunk)
                            for ptype, flags, body in parse_mqtt_packets(rx_buf):
                                if ptype == 3 and len(body) >= 2:  # PUBLISH
                                    tlen = _ST_U16_BE.unpack_from(body, 0)[0]
                                    if 2 + tlen <= len(body):
                                        topic_s = body[2 : 2 + tlen].decode("utf-8", errors="replace")
                                        qos = (flags >> 1) & 0x03
                                        p_start = 2 + tlen + (2 if qos > 0 else 0)
                                        self._handle_incoming_publish(topic_s, body[p_start:])
                            if not (isinstance(sock, ssl.SSLSocket) and sock.pending() > 0):
                                break
            except Exception as exc:  # noqa: BLE001
                self.connected = False
                self.last_error = str(exc)
                _LOGGER.debug("HA MQTT disconnected: %s", exc)
            finally:
                sel.close()
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.close()
                self.connected = False
            self._stop.wait(_RECONNECT_S)

    @staticmethod
    def _send_all_blocking(sock: socket.socket, data: bytes) -> None:
        sock.settimeout(5.0)
        try:
            sock.sendall(data)
        finally:
            sock.setblocking(False)
