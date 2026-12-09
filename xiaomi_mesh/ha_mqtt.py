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
import functools
import hashlib
import json
import logging
import os
import re
import selectors
import socket
import ssl
import struct
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from .mesh_crypto import MeshDevice, effective_brightness_range_for_device, is_group_address
from .miot_spec import infer_brand_manufacturer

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
_BASE_BLE_BUTTON_EVENTS = ("single", "double", "long", "triple", "hold", "rotate")
_BLE_ACTION_TRIGGERS = {
    "single": "button_short_press",
    "double": "button_double_press",
    "long": "button_long_press",
    "hold": "button_long_press",
    "triple": "button_triple_press",
}


def _ble_action_trigger_meta(act: str) -> tuple[str, str]:
    """Map MiBeacon action slugs (e.g. `single`, `button_2_double`) to HA device_trigger `(type, subtype)`."""
    clean = re.sub(r"[^a-zA-Z0-9_]", "_", act.strip().lower()).strip("_") or "action"
    subtype = "button_1"
    kind = clean
    if clean.startswith("button_"):
        parts = clean.split("_", 2)
        if len(parts) == 3 and parts[1].isdigit():
            subtype = f"button_{parts[1]}"
            kind = parts[2]
    elif "_" in clean:
        head, tail = clean.rsplit("_", 1)
        if tail.isdigit():
            subtype = f"button_{tail}"
            kind = head
    return _BLE_ACTION_TRIGGERS.get(kind, clean), subtype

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


def _coerce_int_label_pairs(raw: object) -> list[tuple[int, str]]:
    """Normalize `(int, str)` or `{label: int}` / `{int: label}` collections into ordered `(int, str)` pairs."""
    pairs: list[tuple[int, str]] = []
    seen_vals: set[int] = set()
    if isinstance(raw, dict):
        items: list[tuple[object, object]] = list(raw.items())
    elif isinstance(raw, (list, tuple)):
        items = []
        for elem in raw:
            if isinstance(elem, dict) and "value" in elem and ("label" in elem or "mode" in elem):
                items.append((elem["value"], elem.get("label") if "label" in elem else elem.get("mode")))
            elif isinstance(elem, (list, tuple)) and len(elem) >= 2:
                items.append((elem[0], elem[1]))
    else:
        return pairs

    for k, v in items:
        val_int: int | None = None
        lbl_str: str = ""
        if isinstance(k, int) and not isinstance(k, bool):
            val_int, lbl_str = k, str(v or "").strip()
        elif isinstance(v, int) and not isinstance(v, bool):
            val_int, lbl_str = v, str(k or "").strip()
        elif isinstance(k, str) and k.strip().lstrip("-").isdigit():
            val_int, lbl_str = int(k.strip()), str(v or "").strip()
        elif isinstance(v, str) and v.strip().lstrip("-").isdigit():
            val_int, lbl_str = int(v.strip()), str(k or "").strip()
        if val_int is not None and lbl_str and val_int not in seen_vals:
            seen_vals.add(val_int)
            pairs.append((val_int, lbl_str))
    return pairs


def _lookup_label_for_val(pairs: list[tuple[int, str]], val: object) -> str | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        iv = round(float(val))  # type: ignore[arg-type]
    except (ValueError, TypeError):
        s = str(val).strip()
        for _v, lbl in pairs:
            if lbl.lower() == s.lower():
                return lbl
        return None
    for v, lbl in pairs:
        if v == iv:
            return lbl
    return None


def _lookup_val_for_label(pairs: list[tuple[int, str]], text: str) -> int | None:
    needle = text.strip().lower()
    for v, lbl in pairs:
        if lbl.lower() == needle:
            return v
    try:
        iv = int(needle)
    except ValueError:
        return None
    for v, _lbl in pairs:
        if v == iv:
            return v
    return None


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


def _normalize_curtain_obj(cs: object) -> dict[str, Any]:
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


def _curtain_spec_for_dev(dev: MeshDevice) -> dict[str, Any]:
    spec = dev.spec
    if spec is not None:
        fn = getattr(spec, "curtain_spec", None)
        if callable(fn):
            cs = fn()
            if cs is not None:
                return _normalize_curtain_obj(cs)
    return _default_curtain_spec()


def _curtain_specs_for_dev(dev: MeshDevice) -> list[dict[str, Any]]:
    spec = dev.spec
    if spec is not None:
        fn = getattr(spec, "curtain_specs", None)
        if callable(fn):
            items = fn()
            if items:
                return [_normalize_curtain_obj(cs) for cs in items]
    return [_curtain_spec_for_dev(dev)]


def _mqtt_brightness_range(
    dev: MeshDevice, siid: int, piid: int | None, raw_range: tuple[int, int]
) -> tuple[int, int]:
    """Return MQTT brightness_scale once SIG 824E transport is active or configured."""
    if piid is None:
        return raw_range
    learned_rule = dev.learned_rules.get((siid, piid))
    sig_active = (
        dev.proto == "sig"
        or dev.learned_proto == "sig"
        or (learned_rule is not None and learned_rule.notify.upper() == "824E")
    )
    if not sig_active:
        return raw_range
    return effective_brightness_range_for_device(dev, siid, piid, raw_range)


def _light_specs_for_dev(dev: MeshDevice) -> list[dict[str, Any]]:
    spec = dev.spec
    if spec is not None:
        fn = getattr(spec, "light_specs", None)
        if callable(fn):
            items = fn()
            if items:
                out: list[dict[str, Any]] = []
                for ls in items:
                    ls_siid = int(getattr(ls, "siid", 2))
                    bri_piid = getattr(ls, "brightness_piid", None)
                    br = getattr(ls, "brightness_range", None)
                    raw_bri_range = (
                        (max(0, int(br[0])), max(1, int(br[1])))
                        if isinstance(br, (list, tuple)) and len(br) >= 2 and int(br[1]) >= 1
                        else (1, 100)
                    )
                    bri_range = _mqtt_brightness_range(
                        dev, ls_siid, int(bri_piid) if bri_piid is not None else None, raw_bri_range
                    )
                    cr = getattr(ls, "color_temp_range", None)
                    ct_range = (
                        (int(cr[0]), int(cr[1]))
                        if isinstance(cr, (list, tuple)) and len(cr) >= 2 and 1000 <= int(cr[0]) < int(cr[1]) <= 20000
                        else (2700, 6500)
                    )
                    out.append(
                        {
                            "siid": ls_siid,
                            "on_piid": getattr(ls, "on_piid", 1),
                            "brightness_piid": bri_piid,
                            "color_temp_piid": getattr(ls, "color_temp_piid", None),
                            "color_piid": getattr(ls, "color_piid", None),
                            "mode_piid": getattr(ls, "mode_piid", None),
                            "brightness_range": bri_range,
                            "color_temp_range": ct_range,
                            "effects": _coerce_int_label_pairs(getattr(ls, "effects", ())),
                        }
                    )
                return out
    bri_lo, bri_hi, ct_lo, ct_hi = _light_ranges(dev)
    return [
        {
            "siid": 2,
            "on_piid": 1,
            "brightness_piid": 2,
            "color_temp_piid": 3 if dev.category in ("cct_light", "rgb_light") else None,
            "color_piid": 4 if dev.category == "rgb_light" else None,
            "mode_piid": None,
            "brightness_range": (bri_lo, bri_hi),
            "color_temp_range": (ct_lo, ct_hi),
            "effects": [],
        }
    ]


def _climate_specs_for_dev(dev: MeshDevice) -> list[dict[str, Any]]:
    spec = dev.spec
    if spec is not None:
        fn = getattr(spec, "climate_specs", None)
        if callable(fn):
            items = fn()
            if items:
                out: list[dict[str, Any]] = []
                for cl in items:
                    siid = int(getattr(cl, "siid", 2))
                    tr = getattr(cl, "temp_range", None)
                    if isinstance(tr, (list, tuple)) and len(tr) >= 2:
                        t_min = float(tr[0])
                        t_max = float(tr[1])
                        t_step = float(tr[2]) if len(tr) >= 3 and float(tr[2]) > 0 else 1.0
                    else:
                        t_min, t_max, t_step = 16.0, 30.0, 1.0
                    cur_piid = getattr(cl, "current_temp_piid", None)
                    cur_siid = getattr(cl, "current_temp_siid", None)
                    if cur_piid is not None and cur_siid is None:
                        cur_siid = siid
                    fan_piid = getattr(cl, "fan_piid", None)
                    fan_siid = getattr(cl, "fan_siid", None)
                    if fan_piid is not None and fan_siid is None:
                        fan_siid = siid
                    out.append(
                        {
                            "siid": siid,
                            "on_piid": getattr(cl, "on_piid", None),
                            "mode_piid": getattr(cl, "mode_piid", None),
                            "target_temp_piid": getattr(cl, "target_temp_piid", None),
                            "current_temp_siid": cur_siid,
                            "current_temp_piid": cur_piid,
                            "fan_siid": fan_siid,
                            "fan_piid": fan_piid,
                            "temp_range": (t_min, t_max, t_step),
                            "hvac_modes": _coerce_int_label_pairs(getattr(cl, "hvac_modes", ())),
                            "fan_modes": _coerce_int_label_pairs(getattr(cl, "fan_modes", ())),
                        }
                    )
                return out
    return [
        {
            "siid": 2,
            "on_piid": 1,
            "mode_piid": 2,
            "target_temp_piid": 4,
            "current_temp_siid": None,
            "current_temp_piid": None,
            "fan_siid": None,
            "fan_piid": None,
            "temp_range": (16.0, 32.0, 1.0),
            "hvac_modes": [(0, "auto"), (1, "cool"), (2, "dry"), (3, "heat"), (4, "fan_only")],
            "fan_modes": [],
        }
    ]


def _mesh_device_obj(node: str, dev: MeshDevice) -> dict[str, object]:
    is_grp = bool(dev.is_group or is_group_address(dev.pri_address))
    return {
        "identifiers": [node],
        "name": dev.name or dev.did,
        "manufacturer": infer_brand_manufacturer(
            dev.model, protocol=dev.proto or dev.learned_proto, is_group=is_grp
        ),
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
        return *_mqtt_brightness_range(dev, 2, 2, (bri_lo, bri_hi)), ct_lo, ct_hi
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
            bri_lo, bri_hi = max(0, round(bprop.value_range[0])), round(bprop.value_range[1])

    bri_lo, bri_hi = _mqtt_brightness_range(dev, 2, 2, (bri_lo, bri_hi))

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
                ct_lo, ct_hi = round(lo_f), round(hi_f)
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


@functools.lru_cache(maxsize=512)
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
    if not buf and sys.getsizeof(buf) > 65536:
        buf.clear()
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
        self._node_curtain_specs: dict[str, list[dict[str, Any]]] = {}
        self._node_light_specs: dict[str, list[dict[str, Any]]] = {}
        self._node_climate_specs: dict[str, list[dict[str, Any]]] = {}
        self._node_climate_on: dict[tuple[str, int], bool] = {}
        self._node_ble_event_types: dict[str, list[str]] = {}
        self._node_disc_sig: dict[str, tuple] = {}
        self._stop = threading.Event()
        self._wake_w: socket.socket | None = None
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
            self._node_light_specs.clear()
            self._node_climate_specs.clear()
            self._node_climate_on.clear()
            self._node_ble_event_types.clear()
            self._node_disc_sig.clear()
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

    def _wake_loop(self) -> None:
        w = self._wake_w
        if w is not None:
            with contextlib.suppress(OSError, BlockingIOError):
                w.send(b"\x00")

    def stop(self) -> None:
        self._stop.set()
        self._wake_loop()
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
        self._wake_loop()

    def _unregister_node_locked(self, node: str, *, clear_mapping: bool) -> None:
        self._node_disc_sig.pop(node, None)
        if clear_mapping:
            self._node_to_did.pop(node, None)
            self._node_curtain_specs.pop(node, None)
            self._node_light_specs.pop(node, None)
            self._node_climate_specs.pop(node, None)
            self._node_ble_event_types.pop(node, None)
            for k in [key for key in self._node_climate_on if key[0] == node]:
                self._node_climate_on.pop(k, None)
            for k in [key for key in self._node_spec_props if key[0] == node]:
                self._node_spec_props.pop(k, None)
        removed_any = False
        for key in [k for k in self._discovered if k[0] == node]:
            cfg_topic = self._discovered.pop(key)
            self._discovery_docs.pop(cfg_topic, None)
            self._pending_discovery[cfg_topic] = b""
            removed_any = True
        if removed_any:
            self._wake_loop()

    def _requeue_all_discovery(self) -> None:
        with self._lock:
            for topic, raw in self._discovery_docs.items():
                self._pending_discovery[topic] = raw
            if self._discovery_docs:
                self._wake_loop()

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
            device_obj = {
                "identifiers": [node],
                "name": name,
                "manufacturer": infer_brand_manufacturer(model, protocol="mibeacon"),
                "model": model or "BLE Passive Sensor",
            }

            disc_key = (node, f"ble_{eff_key}")
            if disc_key not in self._discovered:
                cfg_topic = f"{disc_prefix}/{eff_comp}/{node}/{eff_key}/config"
                doc = _base_discovery_doc(
                    name=f"{name} {eff_key}",
                    unique_id=f"{node}_{eff_key}",
                    state_topic=state_topic,
                    avail_topic=avail_topic,
                    device_obj=device_obj,
                    **({"force_update": True} if is_event else {}),
                    **eff_meta,
                )
                self._queue_discovery_locked(disc_key, cfg_topic, doc)
            self._queue.append((state_topic, str(eff_val).encode("utf-8"), not is_event))
            if is_event:
                act_str = str(eff_val).strip() or "single"
                ev_types = self._node_ble_event_types.setdefault(node, list(_BASE_BLE_BUTTON_EVENTS))
                ev_disc_key = (node, "ble_button_event")
                ev_cfg_topic = f"{disc_prefix}/event/{node}/button/config"
                ev_state_topic = f"{topic_prefix}/ble/{node}/button_event"
                types_changed = False
                if act_str not in ev_types:
                    ev_types.append(act_str)
                    types_changed = True
                if ev_disc_key not in self._discovered or types_changed:
                    ev_doc = _base_discovery_doc(
                        name=f"{name} button",
                        unique_id=f"{node}_button_event",
                        state_topic=ev_state_topic,
                        avail_topic=avail_topic,
                        device_obj=device_obj,
                        device_class="button",
                        event_types=list(ev_types),
                    )
                    self._queue_discovery_locked(ev_disc_key, ev_cfg_topic, ev_doc)
                self._queue.append(
                    (ev_state_topic, json.dumps({"event_type": act_str}, separators=(",", ":")).encode("utf-8"), False)
                )
                safe_act = re.sub(r"[^a-zA-Z0-9_]", "_", act_str).strip("_") or "act"
                trig_key = (node, f"ble_trig_{safe_act}")
                if trig_key not in self._discovered:
                    trig_type, trig_subtype = _ble_action_trigger_meta(act_str)
                    trig_topic = f"{disc_prefix}/device_automation/{node}/action_{safe_act}/config"
                    trig_doc = {
                        "automation_type": "trigger",
                        "type": trig_type,
                        "subtype": trig_subtype,
                        "topic": state_topic,
                        "payload": act_str,
                        "device": device_obj,
                    }
                    self._queue_discovery_locked(trig_key, trig_topic, trig_doc)
            if self._queue or self._pending_discovery:
                self._wake_loop()

    def _register_mesh_device_locked(self, dev: MeshDevice, *, force: bool = False) -> None:
        if not self._cfg.get("enabled") or not dev.saved or dev.pri_address <= 0:
            return
        node = node_id_for_did(dev.did)
        disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()
        is_grp = bool(dev.is_group or is_group_address(dev.pri_address))
        sig = (
            dev.did,
            dev.name,
            dev.model,
            dev.category,
            dev.pri_address,
            dev.ele_num,
            id(dev.spec),
            is_grp,
            disc_prefix,
            topic_prefix,
        )
        if not force and self._node_disc_sig.get(node) == sig and self._node_to_did.get(node) == dev.did:
            return
        self._node_to_did[node] = dev.did
        if force:
            self._node_curtain_specs.pop(node, None)
            self._node_light_specs.pop(node, None)
            self._node_climate_specs.pop(node, None)
            self._node_ble_event_types.pop(node, None)
            for k in [key for key in self._node_climate_on if key[0] == node]:
                self._node_climate_on.pop(k, None)
            for k in [key for key in self._node_spec_props if key[0] == node]:
                self._node_spec_props.pop(k, None)
        device_obj = _mesh_device_obj(node, dev)
        dev_label = dev.name or dev.did

        desired: dict[tuple[str, str], tuple[str, bytes]] = {}
        if dev.category in ("light", "dimmer", "cct_light", "rgb_light"):
            lspecs = _light_specs_for_dev(dev)
            self._node_light_specs[node] = lspecs
            for idx, ls in enumerate(lspecs):
                ls_siid = int(ls["siid"])
                ent_key = "mesh_light" if idx == 0 else f"mesh_light_s{ls_siid}"
                disc_sub = "light" if idx == 0 else ent_key
                uid = f"{node}_light" if idx == 0 else f"{node}_{ent_key}"
                base_topic = f"{topic_prefix}/mesh/{node}" if idx == 0 else f"{topic_prefix}/mesh/{node}/light_s{ls_siid}"
                _bri_lo, bri_hi = ls["brightness_range"]
                ct_lo, ct_hi = ls["color_temp_range"]
                color_modes: list[str] = []
                if ls["color_temp_piid"] is not None:
                    color_modes.append("color_temp")
                if ls["color_piid"] is not None:
                    color_modes.append("rgb")
                if not color_modes:
                    color_modes.append("brightness" if ls["brightness_piid"] is not None else "onoff")
                light_extra: dict[str, object] = {
                    "schema": "json",
                    "command_topic": f"{base_topic}/set",
                    "supported_color_modes": color_modes,
                }
                if ls["brightness_piid"] is not None:
                    light_extra["brightness"] = True
                    light_extra["brightness_scale"] = bri_hi
                else:
                    light_extra["brightness"] = False
                if "color_temp" in color_modes:
                    light_extra["color_temp_kelvin"] = True
                    light_extra["min_kelvin"] = ct_lo
                    light_extra["max_kelvin"] = ct_hi
                if ls["effects"] and ls["mode_piid"] is not None:
                    light_extra["effect"] = True
                    light_extra["effect_list"] = [lbl for _v, lbl in ls["effects"]]
                if is_grp:
                    light_extra["optimistic"] = True
                ent_name = dev_label if len(lspecs) == 1 else f"{dev_label} Light {idx + 1}"
                doc = _base_discovery_doc(
                    name=ent_name,
                    unique_id=uid,
                    state_topic=f"{base_topic}/state",
                    avail_topic=avail_topic,
                    device_obj=device_obj,
                    **light_extra,
                )
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/light/{node}/{disc_sub}/config",
                    json.dumps(doc, separators=(",", ":")).encode("utf-8"),
                )
        elif dev.category == "curtain":
            cspecs = _curtain_specs_for_dev(dev)
            self._node_curtain_specs[node] = cspecs
            for idx, cspec in enumerate(cspecs):
                c_siid = int(cspec["siid"])
                ent_key = "mesh_cover" if idx == 0 else f"mesh_cover_s{c_siid}"
                uid = f"{node}_cover" if idx == 0 else f"{node}_cover_s{c_siid}"
                cmd_sub = "cover" if idx == 0 else f"cover_s{c_siid}"
                pos_sub = "cover_pos" if idx == 0 else f"cover_pos_s{c_siid}"
                ent_name = dev_label if len(cspecs) == 1 else f"{dev_label} Ch{idx + 1}"
                cover_doc: dict[str, object] = {
                    "name": ent_name,
                    "unique_id": uid,
                    "availability_topic": avail_topic,
                    "device": device_obj,
                    "device_class": "window" if cspec["device_class"] == "window" else "curtain",
                    "command_topic": f"{topic_prefix}/mesh/{node}/{cmd_sub}/set",
                    "payload_open": "OPEN",
                    "payload_close": "CLOSE",
                    "payload_stop": "STOP",
                }
                if cspec["current_position_piid"] is not None or cspec["target_position_piid"] is not None:
                    cover_doc["position_topic"] = f"{topic_prefix}/mesh/{node}/{cmd_sub}/position"
                    cover_doc["position_open"] = 100
                    cover_doc["position_closed"] = 0
                if cspec["target_position_piid"] is not None:
                    cover_doc["set_position_topic"] = f"{topic_prefix}/mesh/{node}/{pos_sub}/set"
                if cspec["status_piid"] is not None:
                    cover_doc["state_topic"] = f"{topic_prefix}/mesh/{node}/{cmd_sub}/state"
                    cover_doc["state_open"] = "open"
                    cover_doc["state_closed"] = "closed"
                    cover_doc["state_opening"] = "opening"
                    cover_doc["state_closing"] = "closing"
                    cover_doc["state_stopped"] = "stopped"
                if is_grp:
                    cover_doc["optimistic"] = True
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/cover/{node}/{ent_key}/config",
                    json.dumps(cover_doc, separators=(",", ":")).encode("utf-8"),
                )
        elif dev.category == "climate":
            clspecs = _climate_specs_for_dev(dev)
            self._node_climate_specs[node] = clspecs
            for idx, cl in enumerate(clspecs):
                cl_siid = int(cl["siid"])
                ent_key = "mesh_climate" if idx == 0 else f"mesh_climate_s{cl_siid}"
                uid = f"{node}_climate" if idx == 0 else f"{node}_climate_s{cl_siid}"
                sfx = "" if idx == 0 else f"_s{cl_siid}"
                ent_name = dev_label if len(clspecs) == 1 else f"{dev_label} Ch{idx + 1}"
                t_min, t_max, t_step = cl["temp_range"]
                cl_doc: dict[str, object] = {
                    "name": ent_name,
                    "unique_id": uid,
                    "availability_topic": avail_topic,
                    "device": device_obj,
                    "temperature_unit": "C",
                    "min_temp": t_min,
                    "max_temp": t_max,
                    "temp_step": t_step,
                }
                mode_labels = [lbl for _v, lbl in cl["hvac_modes"]]
                if cl["on_piid"] is not None and "off" not in mode_labels:
                    mode_labels = ["off", *mode_labels]
                if not mode_labels and cl["on_piid"] is not None:
                    mode_labels = ["off", "heat"]
                if cl["mode_piid"] is not None or cl["on_piid"] is not None:
                    cl_doc["modes"] = mode_labels
                    cl_doc["mode_command_topic"] = f"{topic_prefix}/mesh/{node}/climate_mode{sfx}/set"
                    cl_doc["mode_state_topic"] = f"{topic_prefix}/mesh/{node}/climate_mode{sfx}/state"
                if cl["target_temp_piid"] is not None:
                    cl_doc["temperature_command_topic"] = f"{topic_prefix}/mesh/{node}/climate_temp{sfx}/set"
                    cl_doc["temperature_state_topic"] = f"{topic_prefix}/mesh/{node}/climate_temp{sfx}/state"
                if cl["current_temp_piid"] is not None:
                    cl_doc["current_temperature_topic"] = f"{topic_prefix}/mesh/{node}/climate_cur_temp{sfx}/state"
                if cl["fan_piid"] is not None and cl["fan_modes"]:
                    cl_doc["fan_modes"] = [lbl for _v, lbl in cl["fan_modes"]]
                    cl_doc["fan_mode_command_topic"] = f"{topic_prefix}/mesh/{node}/climate_fan{sfx}/set"
                    cl_doc["fan_mode_state_topic"] = f"{topic_prefix}/mesh/{node}/climate_fan{sfx}/state"
                if is_grp:
                    cl_doc["optimistic"] = True
                desired[(node, ent_key)] = (
                    f"{disc_prefix}/climate/{node}/{ent_key}/config",
                    json.dumps(cl_doc, separators=(",", ":")).encode("utf-8"),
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
                    old_key[1].startswith(
                        (
                            "mesh_light",
                            "mesh_cover",
                            "mesh_climate",
                            "mesh_occupancy",
                            "mesh_event",
                            "switch_",
                            "spec_",
                            "ev_",
                            "prop_",
                        )
                    )
                    and old_key not in desired
                ):
                    old_topic = self._discovered.pop(old_key)
                    self._discovery_docs.pop(old_topic, None)
                    self._pending_discovery[old_topic] = b""

        queued_any = False
        for dkey, (cfg_topic, raw_doc) in desired.items():
            if force or dkey not in self._discovered or self._discovery_docs.get(cfg_topic) != raw_doc:
                self._discovered[dkey] = cfg_topic
                self._discovery_docs[cfg_topic] = raw_doc
                self._pending_discovery[cfg_topic] = raw_doc
                queued_any = True
        self._node_disc_sig[node] = sig
        if queued_any or force:
            self._wake_loop()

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
            self._publish_mesh_state_locked(dev, siid, piid, value)
            if self._queue or self._pending_discovery:
                self._wake_loop()

    def _publish_mesh_state_locked(self, dev: MeshDevice, siid: int, piid: int, value: object) -> None:
        if not self._cfg.get("enabled") or not dev.saved or dev.pri_address <= 0:
            return
        self._register_mesh_device_locked(dev, force=False)
        node = node_id_for_did(dev.did)
        disc_prefix, topic_prefix, avail_topic = self._topic_prefixes_locked()

        if dev.category == "climate":
            clspecs = self._node_climate_specs.get(node) or _climate_specs_for_dev(dev)
            for idx, cl in enumerate(clspecs):
                sfx = "" if idx == 0 else f"_s{cl['siid']}"
                if (
                    cl["current_temp_piid"] is not None
                    and siid == (cl["current_temp_siid"] or cl["siid"])
                    and piid == cl["current_temp_piid"]
                ):
                    self._queue.append(
                        (f"{topic_prefix}/mesh/{node}/climate_cur_temp{sfx}/state", str(value).encode("utf-8"), True)
                    )
                if (
                    cl["fan_piid"] is not None
                    and siid == (cl.get("fan_siid") or cl["siid"])
                    and piid == cl["fan_piid"]
                ):
                    f_lbl = _lookup_label_for_val(cl["fan_modes"], value)
                    if f_lbl is not None:
                        self._queue.append(
                            (f"{topic_prefix}/mesh/{node}/climate_fan{sfx}/state", f_lbl.encode("utf-8"), True)
                        )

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
                    raw_val = str(sprop.apply_scale(value)).encode("utf-8")
                self._queue.append((st_topic, raw_val, True))
                return

        if dev.category in ("light", "dimmer", "cct_light", "rgb_light"):
            lspecs = self._node_light_specs.get(node) or _light_specs_for_dev(dev)
            matched = [(idx, ls) for idx, ls in enumerate(lspecs) if ls["siid"] == siid]
            if not matched and siid == 2 and lspecs:
                matched = [(0, lspecs[0])]
            for idx, ls in matched:
                ls_siid = int(ls["siid"])
                _bri_lo, bri_hi = ls["brightness_range"]
                ct_lo, ct_hi = ls["color_temp_range"]
                on_piid = ls["on_piid"] if ls["on_piid"] is not None else 1
                bri_piid = ls["brightness_piid"]
                ct_piid = ls["color_temp_piid"]
                col_piid = ls["color_piid"]
                mode_piid = ls["mode_piid"]

                c_mode = "brightness"
                if ct_piid is not None and (
                    (ls_siid, ct_piid) in dev.last_values or dev.category == "cct_light" or col_piid is None
                ):
                    c_mode = "color_temp"
                elif col_piid is not None:
                    c_mode = "rgb"
                if col_piid is not None and (piid == col_piid or dev.category == "rgb_light"):
                    c_mode = "rgb"
                elif ct_piid is not None and piid == ct_piid:
                    c_mode = "color_temp"

                state_doc: dict[str, object] = {
                    "state": "ON" if bool(dev.last_values.get((ls_siid, on_piid), True)) else "OFF",
                    "color_mode": c_mode,
                }
                if bri_piid is not None and (ls_siid, bri_piid) in dev.last_values:
                    with contextlib.suppress(ValueError, TypeError):
                        state_doc["brightness"] = max(
                            0,
                            min(bri_hi, round(float(dev.last_values[(ls_siid, bri_piid)]))),  # type: ignore[arg-type]
                        )
                if ct_piid is not None and (ls_siid, ct_piid) in dev.last_values:
                    with contextlib.suppress(ValueError, TypeError):
                        state_doc["color_temp"] = max(
                            ct_lo,
                            min(ct_hi, round(float(dev.last_values[(ls_siid, ct_piid)]))),  # type: ignore[arg-type]
                        )
                if col_piid is not None and (ls_siid, col_piid) in dev.last_values:
                    with contextlib.suppress(ValueError, TypeError):
                        u32 = int(dev.last_values[(ls_siid, col_piid)]) & 0xFFFFFF  # type: ignore[arg-type]
                        r_c, g_c, b_c = (u32 >> 16) & 0xFF, (u32 >> 8) & 0xFF, u32 & 0xFF
                        state_doc["color"] = {"r": r_c, "g": g_c, "b": b_c}
                        rgb_sub = "rgb" if idx == 0 else f"light_s{ls_siid}_rgb"
                        self._queue.append(
                            (f"{topic_prefix}/mesh/{node}/{rgb_sub}/state", f"{r_c},{g_c},{b_c}".encode(), True)
                        )
                if mode_piid is not None and ls["effects"] and (ls_siid, mode_piid) in dev.last_values:
                    eff_lbl = _lookup_label_for_val(ls["effects"], dev.last_values[(ls_siid, mode_piid)])
                    if eff_lbl is not None:
                        state_doc["effect"] = eff_lbl
                        eff_sub = "effect" if idx == 0 else f"light_s{ls_siid}_effect"
                        self._queue.append(
                            (f"{topic_prefix}/mesh/{node}/{eff_sub}/state", eff_lbl.encode("utf-8"), True)
                        )
                st_sub = "state" if idx == 0 else f"light_s{ls_siid}/state"
                self._queue.append(
                    (
                        f"{topic_prefix}/mesh/{node}/{st_sub}",
                        json.dumps(state_doc, separators=(",", ":")).encode("utf-8"),
                        True,
                    )
                )
            return

        if dev.category == "curtain":
            cspecs = self._node_curtain_specs.get(node) or _curtain_specs_for_dev(dev)
            for idx, cspec in enumerate(cspecs):
                if siid != int(cspec["siid"]):
                    continue
                cmd_sub = "cover" if idx == 0 else f"cover_s{cspec['siid']}"
                cur_piid = cspec["current_position_piid"]
                tgt_piid = cspec["target_position_piid"]
                st_piid = cspec["status_piid"]
                if piid is not None and piid in (cur_piid, tgt_piid):
                    with contextlib.suppress(ValueError, TypeError):
                        pos = max(0, min(100, round(float(value))))  # type: ignore[arg-type]
                        self._queue.append(
                            (f"{topic_prefix}/mesh/{node}/{cmd_sub}/position", str(pos).encode("utf-8"), True)
                        )
                elif st_piid is not None and piid == st_piid:
                    with contextlib.suppress(ValueError, TypeError):
                        st_val = int(value)  # type: ignore[arg-type]
                        if st_val == cspec["opening_val"]:
                            self._queue.append((f"{topic_prefix}/mesh/{node}/{cmd_sub}/state", b"opening", True))
                        elif st_val == cspec["closing_val"]:
                            self._queue.append((f"{topic_prefix}/mesh/{node}/{cmd_sub}/state", b"closing", True))
                        elif st_val == cspec["stopped_val"]:
                            self._queue.append((f"{topic_prefix}/mesh/{node}/{cmd_sub}/state", b"stopped", True))
            return

        if dev.category == "climate":
            clspecs = self._node_climate_specs.get(node) or _climate_specs_for_dev(dev)
            for idx, cl in enumerate(clspecs):
                cl_siid = int(cl["siid"])
                if siid != cl_siid:
                    continue
                sfx = "" if idx == 0 else f"_s{cl_siid}"
                on_piid = cl["on_piid"]
                mode_piid = cl["mode_piid"]
                if on_piid is not None and piid == on_piid:
                    is_on = bool(value)
                    self._node_climate_on[(node, cl_siid)] = is_on
                    if not is_on:
                        self._queue.append((f"{topic_prefix}/mesh/{node}/climate_mode{sfx}/state", b"off", True))
                    elif mode_piid is not None and (cl_siid, mode_piid) in dev.last_values:
                        m_lbl = _lookup_label_for_val(cl["hvac_modes"], dev.last_values[(cl_siid, mode_piid)])
                        if m_lbl is not None:
                            self._queue.append(
                                (f"{topic_prefix}/mesh/{node}/climate_mode{sfx}/state", m_lbl.encode("utf-8"), True)
                            )
                elif mode_piid is not None and piid == mode_piid and self._node_climate_on.get((node, cl_siid)) is not False:
                    m_lbl = _lookup_label_for_val(cl["hvac_modes"], value)
                    if m_lbl is not None:
                        self._queue.append(
                            (f"{topic_prefix}/mesh/{node}/climate_mode{sfx}/state", m_lbl.encode("utf-8"), True)
                        )
                elif cl["target_temp_piid"] is not None and piid == cl["target_temp_piid"]:
                    self._queue.append(
                        (f"{topic_prefix}/mesh/{node}/climate_temp{sfx}/state", str(value).encode("utf-8"), True)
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
            self._wake_loop()

    def _resolve_channel_spec(
        self,
        specs: list[dict[str, Any]],
        sub: str,
        base_prefix: str,
    ) -> dict[str, Any] | None:
        if sub == base_prefix:
            return specs[0] if specs else None
        pfx = f"{base_prefix}_s"
        if sub.startswith(pfx):
            try:
                target_siid = int(sub[len(pfx) :])
            except ValueError:
                return None
            return next((s for s in specs if int(s["siid"]) == target_siid), None)
        return None

    def _resolve_light_spec(self, specs: list[dict[str, Any]], siid_hint: int | None = None) -> dict[str, Any]:
        if siid_hint is not None:
            for ls in specs:
                if int(ls["siid"]) == siid_hint:
                    return ls
        if specs:
            return specs[0]
        return {
            "siid": 2,
            "on_piid": 1,
            "brightness_piid": 2,
            "color_temp_piid": 3,
            "color_piid": None,
            "mode_piid": None,
            "effects": [],
        }

    def _handle_incoming_publish(self, topic: str, payload: bytes) -> None:
        with self._lock:
            disc_prefix, topic_prefix, _ = self._topic_prefixes_locked()

        # Home Assistant birth message -> re-announce all discovery docs & states
        if topic == f"{disc_prefix}/status":
            if payload.decode("utf-8", errors="replace").strip().lower() == "online":
                self._requeue_all_discovery()
                if self._on_connect is not None:
                    with contextlib.suppress(Exception):
                        self._on_connect()
            return

        if self._on_mesh_command is None:
            return
        prefix = f"{topic_prefix}/mesh/"
        if not topic.startswith(prefix) or not topic.endswith("/set"):
            return
        rest = topic[len(prefix) : -len("/set")].split("/")
        node = rest[0]
        with self._lock:
            did = self._node_to_did.get(node)
            if not did:
                return
            curtain_specs = list(self._node_curtain_specs.get(node, ()))
            light_specs = list(self._node_light_specs.get(node, ()))
            climate_specs = list(self._node_climate_specs.get(node, ()))
            climate_on_map = (
                {k: v for k, v in self._node_climate_on.items() if k[0] == node}
                if climate_specs
                else {}
            )
            spec_prop = None
            if len(rest) == 2 and rest[1].startswith("p_"):
                p_parts = rest[1].split("_")
                if len(p_parts) == 3 and p_parts[1].isdigit() and p_parts[2].isdigit():
                    spec_prop = self._node_spec_props.get((node, int(p_parts[1]), int(p_parts[2])))
        text = payload.decode("utf-8", errors="replace").strip()
        self.commands_rx += 1

        # Cover command topic: .../mesh/<node>/cover[_s<siid>]/set (OPEN / CLOSE / STOP)
        if len(rest) == 2 and (rest[1] == "cover" or rest[1].startswith("cover_s")):
            cspec = self._resolve_channel_spec(
                curtain_specs or [_default_curtain_spec()],
                rest[1],
                "cover",
            )
            if cspec is None:
                return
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

        # Cover target position topic: .../mesh/<node>/cover_pos[_s<siid>]/set (0..100)
        if len(rest) == 2 and (rest[1] == "cover_pos" or rest[1].startswith("cover_pos_s")):
            cspec = self._resolve_channel_spec(
                curtain_specs or [_default_curtain_spec()],
                rest[1],
                "cover_pos",
            )
            if cspec is None:
                return
            tgt_piid = cspec.get("target_position_piid")
            if tgt_piid is None:
                return
            try:
                pos = max(0, min(100, round(float(text))))
            except ValueError:
                return
            self._on_mesh_command(did, int(cspec.get("siid", 2)), int(tgt_piid), pos)
            return

        # Climate mode command topic: .../mesh/<node>/climate_mode[_s<siid>]/set
        if len(rest) == 2 and (rest[1] == "climate_mode" or rest[1].startswith("climate_mode_s")):
            cl = self._resolve_channel_spec(climate_specs, rest[1], "climate_mode")
            if cl is None:
                return
            cl_siid = int(cl["siid"])
            on_piid = cl.get("on_piid")
            mode_piid = cl.get("mode_piid")
            mode_low = text.strip().lower()
            if mode_low == "off":
                if on_piid is not None:
                    self._on_mesh_command(did, cl_siid, int(on_piid), False)
                elif mode_piid is not None:
                    m_val = _lookup_val_for_label(cl["hvac_modes"], "off")
                    if m_val is not None:
                        self._on_mesh_command(did, cl_siid, int(mode_piid), m_val)
                return
            if on_piid is not None and climate_on_map.get((node, cl_siid)) is not True:
                self._on_mesh_command(did, cl_siid, int(on_piid), True)
            if mode_piid is not None:
                m_val = _lookup_val_for_label(cl["hvac_modes"], text)
                if m_val is not None:
                    self._on_mesh_command(did, cl_siid, int(mode_piid), m_val)
            return

        # Climate target temperature command topic: .../mesh/<node>/climate_temp[_s<siid>]/set
        if len(rest) == 2 and (rest[1] == "climate_temp" or rest[1].startswith("climate_temp_s")):
            cl = self._resolve_channel_spec(climate_specs, rest[1], "climate_temp")
            if cl is None or cl.get("target_temp_piid") is None:
                return
            try:
                t_val = float(text)
            except ValueError:
                return
            t_min, t_max, t_step = cl["temp_range"]
            t_val = max(float(t_min), min(float(t_max), t_val))
            if t_step >= 1.0 and abs(t_val - round(t_val)) < 1e-6:
                cmd_t: int | float = round(t_val)
            else:
                cmd_t = round(t_val, 1)
            self._on_mesh_command(did, int(cl["siid"]), int(cl["target_temp_piid"]), cmd_t)
            return

        # Climate fan mode command topic: .../mesh/<node>/climate_fan[_s<siid>]/set
        if len(rest) == 2 and (rest[1] == "climate_fan" or rest[1].startswith("climate_fan_s")):
            cl = self._resolve_channel_spec(climate_specs, rest[1], "climate_fan")
            if cl is None or cl.get("fan_piid") is None:
                return
            f_val = _lookup_val_for_label(cl["fan_modes"], text)
            if f_val is not None:
                self._on_mesh_command(did, int(cl.get("fan_siid") or cl["siid"]), int(cl["fan_piid"]), f_val)
            return

        # Light RGB command topic: .../mesh/<node>/rgb/set or .../light_s<siid>_rgb/set ("r,g,b")
        if len(rest) == 2 and (rest[1] == "rgb" or (rest[1].startswith("light_s") and rest[1].endswith("_rgb"))):
            siid_hint = int(rest[1][7:-4]) if rest[1].startswith("light_s") and rest[1][7:-4].isdigit() else None
            ls = self._resolve_light_spec(light_specs, siid_hint)
            col_piid = ls.get("color_piid")
            if col_piid is None:
                return
            parts = [p.strip() for p in text.split(",")]
            if len(parts) != 3:
                return
            try:
                r_c, g_c, b_c = (max(0, min(255, round(float(x)))) for x in parts)
            except ValueError:
                return
            rgb_u32 = ((r_c & 0xFF) << 16) | ((g_c & 0xFF) << 8) | (b_c & 0xFF)
            self._on_mesh_command(did, int(ls["siid"]), int(col_piid), rgb_u32)
            return

        # Light Effect command topic: .../mesh/<node>/effect/set or .../light_s<siid>_effect/set
        if len(rest) == 2 and (rest[1] == "effect" or (rest[1].startswith("light_s") and rest[1].endswith("_effect"))):
            siid_hint = int(rest[1][7:-7]) if rest[1].startswith("light_s") and rest[1][7:-7].isdigit() else None
            ls = self._resolve_light_spec(light_specs, siid_hint)
            mode_piid = ls.get("mode_piid")
            if mode_piid is None or not ls.get("effects"):
                return
            eff_val = _lookup_val_for_label(ls["effects"], text)
            if eff_val is not None:
                self._on_mesh_command(did, int(ls["siid"]), int(mode_piid), eff_val)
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
                sprop = spec_prop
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
                            cmd_val = float(text) if getattr(sprop, "fmt", "") == "float" else round(float(text))
                        except ValueError:
                            return
                        clamp_fn = getattr(sprop, "clamp_value", None)
                        if callable(clamp_fn):
                            cmd_val = clamp_fn(cmd_val)
                self._on_mesh_command(did, siid, piid, cmd_val)
            return

        # JSON Light topic: .../mesh/<node>/set or .../mesh/<node>/light_s<siid>/set
        siid_hint = None
        if len(rest) == 2 and rest[1].startswith("light_s") and rest[1][7:].isdigit():
            siid_hint = int(rest[1][7:])
        ls = self._resolve_light_spec(light_specs, siid_hint)
        ls_siid = int(ls["siid"])
        on_piid = int(ls["on_piid"]) if ls.get("on_piid") is not None else 1
        bri_piid = ls.get("brightness_piid")
        ct_piid = ls.get("color_temp_piid")
        col_piid = ls.get("color_piid")
        mode_piid = ls.get("mode_piid")

        if text.startswith("{"):
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                return
            if not isinstance(obj, dict):
                return
            if "state" in obj:
                self._on_mesh_command(did, ls_siid, on_piid, str(obj["state"]).upper() == "ON")
            if "brightness" in obj and bri_piid is not None:
                with contextlib.suppress(ValueError, TypeError):
                    self._on_mesh_command(did, ls_siid, int(bri_piid), round(float(obj["brightness"])))
            ct_val = obj.get("color_temp_kelvin")
            if ct_val is None:
                ct_val = obj.get("color_temp")
            if ct_val is not None and ct_piid is not None:
                with contextlib.suppress(ValueError, TypeError):
                    self._on_mesh_command(did, ls_siid, int(ct_piid), round(float(ct_val)))
            if isinstance(obj.get("color"), dict) and col_piid is not None:
                cobj = obj["color"]
                if all(k in cobj for k in ("r", "g", "b")):
                    with contextlib.suppress(ValueError, TypeError):
                        r_c = max(0, min(255, round(float(cobj["r"]))))
                        g_c = max(0, min(255, round(float(cobj["g"]))))
                        b_c = max(0, min(255, round(float(cobj["b"]))))
                        rgb_u32 = ((r_c & 0xFF) << 16) | ((g_c & 0xFF) << 8) | (b_c & 0xFF)
                        self._on_mesh_command(did, ls_siid, int(col_piid), rgb_u32)
            if "effect" in obj and mode_piid is not None and ls.get("effects"):
                eff_val = _lookup_val_for_label(ls["effects"], str(obj["effect"]))
                if eff_val is not None:
                    self._on_mesh_command(did, ls_siid, int(mode_piid), eff_val)
        else:
            self._on_mesh_command(did, ls_siid, on_piid, text.upper() in ("ON", "1", "TRUE"))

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
            wake_r: socket.socket | None = None
            wake_w: socket.socket | None = None
            try:
                wake_r, wake_w = socket.socketpair()
                wake_r.setblocking(False)
                wake_w.setblocking(False)
                sel.register(wake_r, selectors.EVENT_READ, data="wake")
                with self._lock:
                    self._wake_w = wake_w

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
                sel.register(sock, selectors.EVENT_READ, data="sock")

                rx_buf = bytearray()
                connack_ok = False
                deadline = time.monotonic() + 5.0
                while not connack_ok and not self._stop.is_set():
                    rem_conn = deadline - time.monotonic()
                    if rem_conn <= 0:
                        break
                    has_pending = isinstance(sock, ssl.SSLSocket) and sock.pending() > 0
                    if not has_pending:
                        events = sel.select(timeout=min(0.5, rem_conn))
                        sock_ready = False
                        for key, _mask in events:
                            if key.data == "wake":
                                with contextlib.suppress(OSError, BlockingIOError):
                                    while wake_r.recv(1024):
                                        pass
                            elif key.data == "sock":
                                sock_ready = True
                        if not sock_ready:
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
                    with contextlib.suppress(Exception):
                        self._on_connect()

                now = time.monotonic()
                last_ping = now
                last_rx = now
                while not self._stop.is_set():
                    # 1. Flush retained discovery configs in batches
                    flushed_disc = 0
                    while True:
                        with self._lock:
                            if not self._pending_discovery:
                                break
                            disc_batch = list(self._pending_discovery.items())[:16]
                        wire_disc = b"".join(build_mqtt_publish(t, p, retain=True) for t, p in disc_batch)
                        self._send_all_blocking(sock, wire_disc)
                        with self._lock:
                            for d_topic, d_payload in disc_batch:
                                if self._pending_discovery.get(d_topic) == d_payload:
                                    self._pending_discovery.pop(d_topic, None)
                        self.published += len(disc_batch)
                        flushed_disc += len(disc_batch)

                    # Let HA subscribe after newly emitted discovery before firing non-retained events
                    if flushed_disc > 0:
                        with self._lock:
                            has_non_retained = any(not item[2] for item in self._queue)
                        if has_non_retained:
                            self._stop.wait(0.12)

                    # 2. Flush state/event queue in batches
                    while True:
                        with self._lock:
                            if not self._queue:
                                break
                            state_batch = [self._queue[i] for i in range(min(32, len(self._queue)))]
                        wire_state = b"".join(build_mqtt_publish(t, p, retain=r) for t, p, r in state_batch)
                        self._send_all_blocking(sock, wire_state)
                        with self._lock:
                            for item in state_batch:
                                if self._queue and self._queue[0] == item:
                                    self._queue.popleft()
                        self.published += len(state_batch)

                    now = time.monotonic()
                    if now - last_rx > _KEEPALIVE_S * 1.5:
                        raise TimeoutError("MQTT keepalive timeout (no PINGRESP)")
                    if now - last_ping >= _PING_INTERVAL_S:
                        self._send_all_blocking(sock, b"\xc0\x00")  # PINGREQ
                        last_ping = now

                    with self._lock:
                        has_work = bool(self._pending_discovery or self._queue)
                    has_pending = isinstance(sock, ssl.SSLSocket) and sock.pending() > 0
                    if has_work and not has_pending:
                        continue
                    if has_pending:
                        sock_ready = True
                    else:
                        next_deadline = min(last_ping + _PING_INTERVAL_S, last_rx + _KEEPALIVE_S * 1.5)
                        wait_s = max(0.05, next_deadline - now)
                        events = sel.select(timeout=wait_s)
                        sock_ready = False
                        for key, _mask in events:
                            if key.data == "wake":
                                with contextlib.suppress(OSError, BlockingIOError):
                                    while wake_r.recv(1024):
                                        pass
                            elif key.data == "sock":
                                sock_ready = True
                    if sock_ready:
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
            except Exception as exc:
                self.connected = False
                self.last_error = str(exc)
                _LOGGER.debug("HA MQTT disconnected: %s", exc)
            finally:
                with self._lock:
                    if self._wake_w is wake_w:
                        self._wake_w = None
                sel.close()
                for s_close in (wake_r, wake_w, sock):
                    if s_close is not None:
                        with contextlib.suppress(OSError):
                            s_close.close()
                self.connected = False
            self._stop.wait(_RECONNECT_S)

    @staticmethod
    def _send_all_blocking(sock: socket.socket, data: bytes) -> None:
        sock.settimeout(5.0)
        try:
            sock.sendall(data)
        finally:
            sock.setblocking(False)
