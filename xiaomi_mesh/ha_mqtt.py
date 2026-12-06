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
from typing import Any

from .mesh_crypto import MeshDevice, is_group_address

_LOGGER = logging.getLogger(__name__)
_MAX_PACKET_BYTES = 64 * 1024
_KEEPALIVE_S = 30
_PING_INTERVAL_S = 20.0
_RECONNECT_S = 4.0
_ST_U16_BE = struct.Struct(">H")
_MISSING = object()
_NUMERIC_FMTS = frozenset({"uint8", "int8", "uint16", "int16", "uint32", "int32", "float"})
_NUMBER_DEVICE_CLASSES = frozenset(
    {
        "apparent_power",
        "aqi",
        "area",
        "atmospheric_pressure",
        "battery",
        "carbon_dioxide",
        "carbon_monoxide",
        "conductivity",
        "current",
        "data_rate",
        "data_size",
        "distance",
        "duration",
        "energy",
        "energy_storage",
        "frequency",
        "gas",
        "humidity",
        "illuminance",
        "irradiance",
        "moisture",
        "monetary",
        "nitrogen_dioxide",
        "nitrogen_monoxide",
        "nitrous_oxide",
        "ozone",
        "ph",
        "pm1",
        "pm10",
        "pm25",
        "power",
        "power_factor",
        "precipitation",
        "precipitation_intensity",
        "pressure",
        "reactive_energy",
        "reactive_power",
        "signal_strength",
        "sound_pressure",
        "speed",
        "sulphur_dioxide",
        "temperature",
        "temperature_delta",
        "volatile_organic_compounds",
        "volatile_organic_compounds_parts",
        "voltage",
        "volume",
        "volume_flow_rate",
        "volume_storage",
        "water",
        "weight",
        "wind_direction",
        "wind_speed",
    }
)
_BINARY_DEVICE_CLASSES = frozenset(
    {
        "battery",
        "battery_charging",
        "carbon_monoxide",
        "cold",
        "connectivity",
        "door",
        "garage_door",
        "gas",
        "glass_break",
        "heat",
        "light",
        "lock",
        "moisture",
        "motion",
        "moving",
        "occupancy",
        "opening",
        "plug",
        "power",
        "presence",
        "problem",
        "running",
        "safety",
        "smoke",
        "sound",
        "tamper",
        "update",
        "vibration",
        "window",
    }
)
_EVENT_DEVICE_CLASSES = frozenset({"button", "motion", "doorbell"})
_UNITLESS_SENSOR_CLASSES = frozenset({"aqi", "date", "enum", "ph", "timestamp"})

_MIBEACON_DYNAMIC_SPECS: dict[str, tuple[str, str, dict[str, object]]] = {
    "co2": (
        "co2",
        "sensor",
        {
            "device_class": "carbon_dioxide",
            "unit_of_measurement": "ppm",
            "state_class": "measurement",
        },
    ),
    "occupancy_distance_m": (
        "distance",
        "sensor",
        {
            "device_class": "distance",
            "unit_of_measurement": "m",
            "state_class": "measurement",
        },
    ),
    "distance": (
        "distance",
        "sensor",
        {
            "device_class": "distance",
            "unit_of_measurement": "m",
            "state_class": "measurement",
        },
    ),
    "tamper": (
        "tamper",
        "binary_sensor",
        {
            "device_class": "tamper",
            "payload_on": "ON",
            "payload_off": "OFF",
        },
    ),
    "locked": (
        "lock",
        "binary_sensor",
        {
            "device_class": "lock",
            "payload_on": "OFF",
            "payload_off": "ON",
        },
    ),
    "lock": (
        "lock",
        "binary_sensor",
        {
            "device_class": "lock",
            "payload_on": "ON",
            "payload_off": "OFF",
        },
    ),
    "occupancy_close_range": (
        "close_range",
        "binary_sensor",
        {
            "device_class": "occupancy",
            "payload_on": "ON",
            "payload_off": "OFF",
        },
    ),
    "close_range": (
        "close_range",
        "binary_sensor",
        {
            "device_class": "occupancy",
            "payload_on": "ON",
            "payload_off": "OFF",
        },
    ),
}


def _default_curtain_spec() -> dict[str, Any]:
    return {
        "siid": 2,
        "motor_control_piid": 1,
        "target_position_piid": 2,
        "current_position_piid": 3,
        "status_piid": None,
        "open_val": 1,
        "close_val": 2,
        "stop_val": 0,
        "opening_val": 1,
        "closing_val": 2,
        "stopped_val": 0,
        "device_class": "curtain",
    }


def _curtain_spec_for_dev(dev: MeshDevice) -> dict[str, Any]:
    spec = dev.spec
    if spec is not None:
        fn = getattr(spec, "curtain_spec", None)
        if callable(fn):
            cs = fn()
            if cs is not None:
                return {
                    "siid": int(getattr(cs, "siid", 2)),
                    "motor_control_piid": getattr(cs, "motor_control_piid", 1),
                    "target_position_piid": getattr(cs, "target_position_piid", 2),
                    "current_position_piid": getattr(cs, "current_position_piid", 3),
                    "status_piid": getattr(cs, "status_piid", None),
                    "open_val": int(getattr(cs, "open_val", 1)),
                    "close_val": int(getattr(cs, "close_val", 2)),
                    "stop_val": int(getattr(cs, "stop_val", 0)),
                    "opening_val": int(getattr(cs, "opening_val", 1)),
                    "closing_val": int(getattr(cs, "closing_val", 2)),
                    "stopped_val": int(getattr(cs, "stopped_val", 0)),
                    "device_class": str(getattr(cs, "device_class", "curtain") or "curtain"),
                }
    return _default_curtain_spec()


def _mesh_device_obj(node: str, dev: MeshDevice) -> dict[str, object]:
    return {
        "identifiers": [node],
        "name": dev.name or dev.did,
        "manufacturer": "Xiaomi",
        "model": dev.model or f"BLE Mesh ({dev.category})",
    }


def _base_discovery_doc(
    *,
    name: str,
    unique_id: str,
    state_topic: str,
    avail_topic: str,
    device_obj: dict[str, object],
    **extra: object,
) -> dict[str, object]:
    doc: dict[str, object] = {
        "name": name,
        "unique_id": unique_id,
        "state_topic": state_topic,
        "availability_topic": avail_topic,
        "device": device_obj,
    }
    doc.update(extra)
    return doc


def _light_ranges(dev: MeshDevice) -> tuple[int, int, int, int]:
    """Return `(bri_min, bri_max, ct_min_k, ct_max_k)` from `dev.spec` with safe defaults."""
    bri_lo, bri_hi = 1, 100
    ct_lo, ct_hi = 2700, 6500
    spec = dev.spec
    if spec is None:
        return bri_lo, bri_hi, ct_lo, ct_hi
    bri_fn = getattr(spec, "light_brightness_range", None)
    if callable(bri_fn):
        try:
            lo, hi = bri_fn()
            if int(hi) >= 1:
                bri_lo, bri_hi = max(0, int(lo)), int(hi)
        except (TypeError, ValueError):
            pass
    else:
        bprop = spec.get_property(2, 2)
        if bprop is not None and bprop.value_range is not None and bprop.value_range[1] >= 1:
            bri_lo, bri_hi = max(0, int(round(bprop.value_range[0]))), int(round(bprop.value_range[1]))

    ct_fn = getattr(spec, "light_color_temp_range", None)
    if callable(ct_fn):
        try:
            lo, hi = ct_fn()
            if 1000 <= int(lo) < int(hi) <= 20000:
                ct_lo, ct_hi = int(lo), int(hi)
        except (TypeError, ValueError):
            pass
    else:
        cprop = spec.get_property(2, 3)
        if cprop is not None and cprop.value_range is not None:
            lo_f, hi_f = cprop.value_range[0], cprop.value_range[1]
            if 1000 <= lo_f < hi_f <= 20000:
                ct_lo, ct_hi = int(round(lo_f)), int(round(hi_f))
    return bri_lo, bri_hi, ct_lo, ct_hi


def _prop_state_class(prop: object) -> str:
    sc = getattr(prop, "state_class", _MISSING)
    if sc is not _MISSING:
        return str(sc or "")
    if getattr(prop, "value_list", ()):
        return ""
    if getattr(prop, "device_class", None) == "energy" or getattr(prop, "prop_type", "") in (
        "power-consumption",
        "electric-quantity",
    ):
        return "total_increasing"
    if getattr(prop, "fmt", "") in _NUMERIC_FMTS:
        return "measurement"
    return ""


def _prop_entity_category(prop: object, kind: str) -> str:
    ec = getattr(prop, "entity_category", _MISSING)
    if ec is _MISSING:
        ec = "config" if getattr(prop, "is_config", False) else ""
    ec_s = str(ec or "")
    if ec_s == "config" and kind in ("sensor", "binary_sensor"):
        return "diagnostic"
    return ec_s if ec_s in ("config", "diagnostic") else ""


def _prop_number_mode(prop: object) -> str:
    nm = getattr(prop, "number_mode", _MISSING)
    if nm is not _MISSING:
        nm_s = str(nm or "")
        return nm_s if nm_s in ("box", "slider", "auto") else ""
    vr = getattr(prop, "value_range", None)
    if vr is not None:
        lo, hi, step = vr
        return "box" if (hi - lo) / max(step, 1e-9) > 100 else "slider"
    return ""


def _prop_binary_device_class(prop: object) -> str:
    bdc = getattr(prop, "binary_device_class", _MISSING)
    if bdc is not _MISSING:
        bdc_s = str(bdc or "")
        return bdc_s if bdc_s in _BINARY_DEVICE_CLASSES else ""
    dc = str(getattr(prop, "device_class", "") or "")
    if dc in _BINARY_DEVICE_CLASSES:
        return dc
    stype = str(getattr(prop, "service_type", "") or "")
    ptype = str(getattr(prop, "prop_type", "") or "")
    combined = f"{stype}:{ptype}"
    for kw, cls in (
        ("occup", "occupancy"),
        ("presence", "occupancy"),
        ("motion", "motion"),
        ("door", "door"),
        ("window", "window"),
        ("moisture", "moisture"),
        ("leak", "moisture"),
        ("smoke", "smoke"),
        ("gas", "gas"),
        ("lock", "lock"),
    ):
        if kw in combined:
            return cls
    return ""


def _event_group_device_class(grp: object) -> str:
    for attr in ("device_class", "event_device_class"):
        dc = str(getattr(grp, attr, "") or "")
        if dc in _EVENT_DEVICE_CLASSES:
            return dc
    for ev in getattr(grp, "events", ()) or ():
        ev_dc = str(getattr(ev, "event_device_class", "") or "")
        if ev_dc in _EVENT_DEVICE_CLASSES:
            return ev_dc
    stype = str(getattr(grp, "service_type", "") or "")
    types = tuple(getattr(grp, "event_types", ()) or ())
    if "doorbell" in stype:
        return "doorbell"
    if stype in ("switch-sensor", "switch", "gateway", "indicator-light") or any(
        t in ("click", "double_click", "long_press", "single_click") for t in types
    ):
        return "button"
    if stype in ("motion-sensor", "occupancy-sensor") or any(
        "motion" in t or "approach" in t or "presence" in t for t in types
    ):
        return "motion"
    return ""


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
        self._node_curtain_specs: dict[str, dict[str, Any]] = {}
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
            self._node_curtain_specs.clear()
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
            self._node_curtain_specs.pop(node, None)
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
            eff_key = key
            eff_comp = component
            eff_meta: dict[str, object] = dict(meta or {})
            eff_val: object = value
            dyn = _MIBEACON_DYNAMIC_SPECS.get(key)
            if dyn is not None:
                eff_key, dyn_comp, dyn_meta = dyn
                eff_comp = dyn_comp
                eff_meta = {**dyn_meta, **eff_meta}
            if eff_comp == "binary_sensor" and isinstance(eff_val, bool):
                eff_val = "ON" if eff_val else "OFF"

            node = node_id_for_did(did)
            disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()
            state_topic = f"{topic_prefix}/ble/{node}/{eff_key}"
            is_event = eff_key == "action"

            disc_key = (node, f"ble_{eff_key}")
            if disc_key not in self._discovered:
                cfg_topic = f"{disc_prefix}/{eff_comp}/{node}/{eff_key}/config"
                doc = _base_discovery_doc(
                    name=f"{name} {eff_key}",
                    unique_id=f"{node}_{eff_key}",
                    state_topic=state_topic,
                    avail_topic=avail_topic,
                    device_obj={
                        "identifiers": [node],
                        "name": name,
                        "manufacturer": "Xiaomi",
                        "model": model or "MiBeacon BLE",
                    },
                    **({"force_update": True} if is_event else {}),
                    **eff_meta,
                )
                self._queue_discovery_locked(disc_key, cfg_topic, doc)
            self._queue.append((state_topic, str(eff_val).encode("utf-8"), not is_event))

    def _register_mesh_device_locked(self, dev: MeshDevice, *, force: bool = False) -> None:
        if not self._cfg.get("enabled") or not dev.saved or dev.pri_address <= 0:
            return
        node = node_id_for_did(dev.did)
        self._node_to_did[node] = dev.did
        if force:
            self._node_curtain_specs.pop(node, None)
            for k in [key for key in self._node_spec_props if key[0] == node]:
                self._node_spec_props.pop(k, None)
        disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()
        device_obj = _mesh_device_obj(node, dev)
        dev_label = dev.name or dev.did
        is_grp = bool(dev.is_group or is_group_address(dev.pri_address))

        desired: dict[tuple[str, str], tuple[str, bytes]] = {}
        if dev.category in ("light", "dimmer", "cct_light"):
            _bri_lo, bri_hi, ct_lo, ct_hi = _light_ranges(dev)
            light_extra: dict[str, object] = {
                "schema": "json",
                "command_topic": f"{topic_prefix}/mesh/{node}/set",
                "brightness": True,
                "brightness_scale": bri_hi,
            }
            if dev.category == "cct_light":
                light_extra["supported_color_modes"] = ["color_temp"]
                light_extra["color_temp_kelvin"] = True
                light_extra["min_kelvin"] = ct_lo
                light_extra["max_kelvin"] = ct_hi
            else:
                light_extra["supported_color_modes"] = ["brightness"]
            if is_grp:
                light_extra["optimistic"] = True
            doc = _base_discovery_doc(
                name=dev_label,
                unique_id=f"{node}_light",
                state_topic=f"{topic_prefix}/mesh/{node}/state",
                avail_topic=avail_topic,
                device_obj=device_obj,
                **light_extra,
            )
            desired[(node, "mesh_light")] = (
                f"{disc_prefix}/light/{node}/light/config",
                json.dumps(doc, separators=(",", ":")).encode("utf-8"),
            )
        elif dev.category == "curtain":
            cspec = _curtain_spec_for_dev(dev)
            self._node_curtain_specs[node] = cspec
            cover_doc: dict[str, object] = {
                "name": dev_label,
                "unique_id": f"{node}_cover",
                "availability_topic": avail_topic,
                "device": device_obj,
                "device_class": "window" if cspec["device_class"] == "window" else "curtain",
                "command_topic": f"{topic_prefix}/mesh/{node}/cover/set",
                "payload_open": "OPEN",
                "payload_close": "CLOSE",
                "payload_stop": "STOP",
            }
            if cspec["current_position_piid"] is not None or cspec["target_position_piid"] is not None:
                cover_doc["position_topic"] = f"{topic_prefix}/mesh/{node}/cover/position"
                cover_doc["position_open"] = 100
                cover_doc["position_closed"] = 0
            if cspec["target_position_piid"] is not None:
                cover_doc["set_position_topic"] = f"{topic_prefix}/mesh/{node}/cover_pos/set"
            if cspec["status_piid"] is not None:
                cover_doc["state_topic"] = f"{topic_prefix}/mesh/{node}/cover/state"
                cover_doc["state_open"] = "open"
                cover_doc["state_closed"] = "closed"
                cover_doc["state_opening"] = "opening"
                cover_doc["state_closing"] = "closing"
                cover_doc["state_stopped"] = "stopped"
            if is_grp:
                cover_doc["optimistic"] = True
            desired[(node, "mesh_cover")] = (
                f"{disc_prefix}/cover/{node}/mesh_cover/config",
                json.dumps(cover_doc, separators=(",", ":")).encode("utf-8"),
            )
        elif dev.category == "sensor":
            doc = _base_discovery_doc(
                name=f"{dev_label} Occupancy",
                unique_id=f"{node}_occupancy",
                state_topic=f"{topic_prefix}/mesh/{node}/occupancy",
                avail_topic=avail_topic,
                device_obj=device_obj,
                device_class="occupancy",
                payload_on="ON",
                payload_off="OFF",
            )
            desired[(node, "mesh_occupancy")] = (
                f"{disc_prefix}/binary_sensor/{node}/occupancy/config",
                json.dumps(doc, separators=(",", ":")).encode("utf-8"),
            )
        else:
            channels = dev.switch_siids()
            is_outlet = bool(
                (dev.spec is not None and getattr(dev.spec, "is_outlet", False))
                or dev.category == "plug"
                or ".plug." in (dev.model or "").lower()
                or ".outlet." in (dev.model or "").lower()
            )
            for idx, siid in enumerate(channels):
                ent_key = f"switch_{siid}"
                suffix = f" Ch{idx + 1}" if len(channels) > 1 else ""
                sw_extra: dict[str, object] = {
                    "command_topic": f"{topic_prefix}/mesh/{node}/ch{siid}/set",
                    "payload_on": "ON",
                    "payload_off": "OFF",
                }
                if is_outlet:
                    sw_extra["device_class"] = "outlet"
                if is_grp:
                    sw_extra["optimistic"] = True
                doc = _base_discovery_doc(
                    name=f"{dev_label}{suffix}",
                    unique_id=f"{node}_{ent_key}",
                    state_topic=f"{topic_prefix}/mesh/{node}/ch{siid}/state",
                    avail_topic=avail_topic,
                    device_obj=device_obj,
                    **sw_extra,
                )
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
                pdoc = _base_discovery_doc(
                    name=f"{dev_label} {prop.name}",
                    unique_id=f"{node}_{ent_key}",
                    state_topic=f"{base_topic}/state",
                    avail_topic=avail_topic,
                    device_obj=device_obj,
                )
                ent_cat = _prop_entity_category(prop, kind)
                if ent_cat:
                    pdoc["entity_category"] = ent_cat
                icon = str(getattr(prop, "icon", "") or "")
                if icon:
                    pdoc["icon"] = icon
                if kind == "switch":
                    pdoc["command_topic"] = f"{base_topic}/set"
                    pdoc["payload_on"] = "ON"
                    pdoc["payload_off"] = "OFF"
                    if is_grp:
                        pdoc["optimistic"] = True
                elif kind == "select":
                    pdoc["command_topic"] = f"{base_topic}/set"
                    pdoc["options"] = prop.option_labels()
                    if is_grp:
                        pdoc["optimistic"] = True
                elif kind == "number":
                    pdoc["command_topic"] = f"{base_topic}/set"
                    if is_grp:
                        pdoc["optimistic"] = True
                    if prop.value_range is not None:
                        pdoc["min"] = prop.value_range[0]
                        pdoc["max"] = prop.value_range[1]
                        pdoc["step"] = prop.value_range[2]
                    if prop.unit:
                        pdoc["unit_of_measurement"] = prop.unit
                    if prop.device_class and prop.device_class in _NUMBER_DEVICE_CLASSES and prop.unit:
                        pdoc["device_class"] = prop.device_class
                    num_mode = _prop_number_mode(prop)
                    if num_mode:
                        pdoc["mode"] = num_mode
                elif kind == "binary_sensor":
                    pdoc["payload_on"] = "ON"
                    pdoc["payload_off"] = "OFF"
                    bdc = _prop_binary_device_class(prop)
                    if bdc:
                        pdoc["device_class"] = bdc
                elif kind == "sensor":
                    if prop.value_list:
                        pdoc["device_class"] = "enum"
                        pdoc["options"] = prop.option_labels()
                    else:
                        if prop.unit:
                            pdoc["unit_of_measurement"] = prop.unit
                        if prop.device_class and (prop.unit or prop.device_class in _UNITLESS_SENSOR_CLASSES):
                            pdoc["device_class"] = prop.device_class
                        sc = _prop_state_class(prop)
                        if sc:
                            pdoc["state_class"] = sc
                        prec = getattr(prop, "suggested_display_precision", None)
                        if isinstance(prec, int) and not isinstance(prec, bool) and prec >= 0:
                            pdoc["suggested_display_precision"] = prec
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/{kind}/{node}/{ent_key}/config",
                    json.dumps(pdoc, separators=(",", ":")).encode("utf-8"),
                )
            if dev.spec.event_groups:
                ev_doc = _base_discovery_doc(
                    name=f"{dev_label} Event",
                    unique_id=f"{node}_event",
                    state_topic=f"{topic_prefix}/mesh/{node}/event",
                    avail_topic=avail_topic,
                    device_obj=device_obj,
                    icon="mdi:gesture-tap-button",
                    force_update=True,
                )
                desired[(node, "mesh_event")] = (
                    f"{disc_prefix}/sensor/{node}/event/config",
                    json.dumps(ev_doc, separators=(",", ":")).encode("utf-8"),
                )
                for grp in dev.spec.event_groups:
                    grp_key = f"ev_{grp.siid}"
                    grp_doc = _base_discovery_doc(
                        name=f"{dev_label} {grp.name}",
                        unique_id=f"{node}_{grp_key}",
                        state_topic=f"{topic_prefix}/mesh/{node}/{grp_key}",
                        avail_topic=avail_topic,
                        device_obj=device_obj,
                        event_types=list(grp.event_types),
                    )
                    ev_dc = _event_group_device_class(grp)
                    if ev_dc:
                        grp_doc["device_class"] = ev_dc
                    desired[(node, grp_key)] = (
                        f"{disc_prefix}/event/{node}/{grp_key}/config",
                        json.dumps(grp_doc, separators=(",", ":")).encode("utf-8"),
                    )

        if force:
            # Clear stale primary/spec/fallback entities when category, channels, or spec changes
            for old_key in list(self._discovered.keys()):
                if old_key[0] != node:
                    continue
                if (
                    old_key[1].startswith(("mesh_light", "mesh_cover", "mesh_occupancy", "mesh_event", "switch_", "spec_", "ev_", "prop_"))
                    and old_key not in desired
                ):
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
                        if lbl is None:
                            return
                        raw_val = lbl.encode("utf-8")
                    else:
                        raw_val = str(value).encode("utf-8")
                    self._queue.append((st_topic, raw_val, True))
                    return

            if dev.category in ("light", "dimmer", "cct_light"):
                _bri_lo, bri_hi, ct_lo, ct_hi = _light_ranges(dev)
                state_doc: dict = {
                    "state": "ON" if bool(dev.last_values.get((2, 1), True)) else "OFF",
                    "color_mode": "color_temp" if dev.category == "cct_light" else "brightness",
                }
                if (2, 2) in dev.last_values:
                    with contextlib.suppress(ValueError, TypeError):
                        state_doc["brightness"] = max(0, min(bri_hi, int(round(float(dev.last_values[(2, 2)])))))  # type: ignore[arg-type]
                if dev.category == "cct_light" and (2, 3) in dev.last_values:
                    with contextlib.suppress(ValueError, TypeError):
                        state_doc["color_temp"] = max(ct_lo, min(ct_hi, int(round(float(dev.last_values[(2, 3)])))))  # type: ignore[arg-type]
                self._queue.append(
                    (
                        f"{topic_prefix}/mesh/{node}/state",
                        json.dumps(state_doc, separators=(",", ":")).encode("utf-8"),
                        True,
                    )
                )
                return

            if dev.category == "curtain":
                cspec = _curtain_spec_for_dev(dev)
                if siid == cspec["siid"]:
                    cur_piid = cspec["current_position_piid"]
                    tgt_piid = cspec["target_position_piid"]
                    st_piid = cspec["status_piid"]
                    if piid is not None and piid in (cur_piid, tgt_piid):
                        with contextlib.suppress(ValueError, TypeError):
                            pos = max(0, min(100, int(round(float(value)))))  # type: ignore[arg-type]
                            self._queue.append((f"{topic_prefix}/mesh/{node}/cover/position", str(pos).encode("utf-8"), True))
                    elif st_piid is not None and piid == st_piid:
                        with contextlib.suppress(ValueError, TypeError):
                            st_val = int(value)  # type: ignore[arg-type]
                            if st_val == cspec["opening_val"]:
                                self._queue.append((f"{topic_prefix}/mesh/{node}/cover/state", b"opening", True))
                            elif st_val == cspec["closing_val"]:
                                self._queue.append((f"{topic_prefix}/mesh/{node}/cover/state", b"closing", True))
                            elif st_val == cspec["stopped_val"]:
                                self._queue.append((f"{topic_prefix}/mesh/{node}/cover/state", b"stopped", True))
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
                    meta: dict[str, object] = {}
                    label = f"Prop {siid}:{piid}"
                    if siid == 3 and piid == 1 and isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 100:
                        label = "Battery"
                        meta = {"device_class": "battery", "unit_of_measurement": "%", "state_class": "measurement"}
                    elif isinstance(value, (int, float)) and not isinstance(value, bool):
                        meta = {"state_class": "measurement"}
                    doc = _base_discovery_doc(
                        name=f"{dev.name or dev.did} {label}",
                        unique_id=f"{node}_{ent_key}",
                        state_topic=state_topic,
                        avail_topic=avail_topic,
                        device_obj=_mesh_device_obj(node, dev),
                        **meta,
                    )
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
                doc = _base_discovery_doc(
                    name=f"{dev.name or dev.did} Event",
                    unique_id=f"{node}_event",
                    state_topic=state_topic,
                    avail_topic=avail_topic,
                    device_obj=_mesh_device_obj(node, dev),
                    icon="mdi:gesture-tap-button",
                    force_update=True,
                )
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
            curtain_specs = dict(self._node_curtain_specs)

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

        # Cover command topic: .../mesh/<node>/cover/set (OPEN / CLOSE / STOP)
        if len(rest) == 2 and rest[1] == "cover":
            cspec = curtain_specs.get(node) or _default_curtain_spec()
            cmd = text.upper()
            mc_piid = cspec.get("motor_control_piid")
            tgt_piid = cspec.get("target_position_piid")
            c_siid = int(cspec.get("siid", 2))
            if cmd == "OPEN":
                if mc_piid is not None:
                    self._on_mesh_command(did, c_siid, int(mc_piid), int(cspec.get("open_val", 1)))
                elif tgt_piid is not None:
                    self._on_mesh_command(did, c_siid, int(tgt_piid), 100)
            elif cmd == "CLOSE":
                if mc_piid is not None:
                    self._on_mesh_command(did, c_siid, int(mc_piid), int(cspec.get("close_val", 2)))
                elif tgt_piid is not None:
                    self._on_mesh_command(did, c_siid, int(tgt_piid), 0)
            elif cmd == "STOP" and mc_piid is not None:
                self._on_mesh_command(did, c_siid, int(mc_piid), int(cspec.get("stop_val", 0)))
            return

        # Cover target position topic: .../mesh/<node>/cover_pos/set (0..100)
        if len(rest) == 2 and rest[1] == "cover_pos":
            cspec = curtain_specs.get(node) or _default_curtain_spec()
            tgt_piid = cspec.get("target_position_piid")
            if tgt_piid is None:
                return
            try:
                pos = max(0, min(100, int(round(float(text)))))
            except ValueError:
                return
            self._on_mesh_command(did, int(cspec.get("siid", 2)), int(tgt_piid), pos)
            return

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
                        clamp_fn = getattr(sprop, "clamp_value", None)
                        if callable(clamp_fn):
                            cmd_val = clamp_fn(cmd_val)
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
                with contextlib.suppress(OSError):
                    raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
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
