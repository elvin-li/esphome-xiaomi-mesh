"""Passive BLE advertisement parser and multi-brand sensor decoder.

Parses raw BLE advertising payloads (`0xFE95` MiBeacon v2-v5, `0xFCD2` BTHome v2,
`0x181C`/`0x181E` BTHome v1, `0xFDCD` Qingping, `0x181A` ATC1441/PVVX, `0x181D`/`0x181B`
Xiaomi Scales, `0xFD50` HHCC Flower Care, `0xFD3D`/`0x0969` SwitchBot) alongside
SIG BLE Mesh (`0x1827`/`0x1828`/`0x2A`/`0x2B`) and local names (`0x08`/`0x09`).
"""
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


import collections
import functools
import math
import struct
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from . import protocol_core as _pc

try:
    from ._native_loader import load_native
except ImportError:
    from ..core._native_loader import load_native
_load_split_part('_mibeacon_part_1', globals())
_load_split_part('_mibeacon_part_2', globals())
_load_split_part('_mibeacon_part_3', globals())


_NATIVE_BTHOME_BUTTON_MAP: dict[str, str] = {
    "press": "single",
    "double_press": "double",
    "triple_press": "triple",
    "long_press": "long",
    "long_double_press": "long_double",
    "long_triple_press": "long_triple",
    "hold_press": "hold",
}


def _map_native_bthome_measurements(
    meas_list: Sequence[tuple[int, str, str, Any, str, int | None]],
) -> list[_EID_ITEM]:
    out: list[_EID_ITEM] = []
    for oid, _name, _kind, val, _unit, steps in meas_list:
        if oid == 0x01 and isinstance(val, (int, float)):
            _emit_bat(out, int(val))
        elif oid in (0x02, 0x45, 0x57, 0x58) and isinstance(val, (int, float)):
            _emit_temp(out, float(val), ndigits=2 if oid == 0x02 else 1)
        elif oid in (0x03, 0x2E) and isinstance(val, (int, float)):
            _emit_hum(out, float(val), ndigits=2 if oid == 0x03 else 0)
        elif oid == 0x04 and isinstance(val, (int, float)):
            _emit_pressure(out, float(val), ndigits=2)
        elif oid == 0x05 and isinstance(val, (int, float)):
            _emit_lux(out, float(val), ndigits=2)
        elif oid == 0x06 and isinstance(val, (int, float)):
            w_kg = round(float(val), 2)
            if 0.0 <= w_kg <= 500.0:
                out.append(("weight", w_kg, "sensor", _META_WEIGHT))
        elif oid == 0x07 and isinstance(val, (int, float)):
            w_lb = round(float(val), 2)
            if 0.0 <= w_lb <= 1100.0:
                out.append(("weight", w_lb, "sensor", _META_WEIGHT_LB))
        elif oid == 0x08 and isinstance(val, (int, float)):
            dp = round(float(val), 2)
            if -60.0 <= dp <= 100.0:
                out.append(("dewpoint", dp, "sensor", _META_TEMP))
        elif oid in (0x0A, 0x4D) and isinstance(val, (int, float)):
            out.append(("energy", round(float(val), 3), "sensor", _META_ENERGY))
        elif oid in (0x0B, 0x5C) and isinstance(val, (int, float)):
            out.append(("power", round(float(val), 2), "sensor", _META_POWER))
        elif oid in (0x0C, 0x4A) and isinstance(val, (int, float)):
            v_f = round(float(val), 3)
            if 0.0 < v_f <= 65.0:
                out.append(("voltage", v_f, "sensor", _META_VOLTAGE))
        elif oid == 0x0D and isinstance(val, (int, float)):
            pm25 = round(float(val))
            if 0 <= pm25 <= 2000:
                out.append(("pm25", pm25, "sensor", _META_PM25))
        elif oid == 0x0E and isinstance(val, (int, float)):
            pm10 = round(float(val))
            if 0 <= pm10 <= 2000:
                out.append(("pm10", pm10, "sensor", _META_PM10))
        elif oid == 0x10:
            out.append(("power_switch", "ON" if val else "OFF", "binary_sensor", _META_POWER_BIN))
        elif oid in (0x11, 0x1A, 0x2D):
            out.append(("opening", "ON" if val else "OFF", "binary_sensor", _META_DOOR))
        elif oid == 0x12 and isinstance(val, (int, float)):
            co2 = round(float(val))
            if 200 <= co2 <= 10000:
                out.append(("co2", co2, "sensor", _META_CO2))
        elif oid == 0x13 and isinstance(val, (int, float)):
            tvoc = round(float(val))
            if 0 <= tvoc <= 65000:
                out.append(("tvoc", tvoc, "sensor", _META_TVOC))
        elif oid == 0x14 and isinstance(val, (int, float)):
            moist = round(float(val), 2)
            if 0.0 <= moist <= 100.0:
                out.append(("soil_moisture", moist, "sensor", _META_SOIL_MOISTURE))
        elif oid == 0x2F and isinstance(val, (int, float)):
            moist_i = round(float(val))
            if 0 <= moist_i <= 100:
                out.append(("soil_moisture", moist_i, "sensor", _META_SOIL_MOISTURE))
        elif oid == 0x15:
            out.append(("battery_low", "ON" if val else "OFF", "binary_sensor", _META_BAT_LOW))
        elif oid == 0x1C:
            out.append(("gas", "ON" if val else "OFF", "binary_sensor", _META_GAS))
        elif oid == 0x1E:
            out.append(("light", "ON" if val else "OFF", "binary_sensor", _META_LIGHT))
        elif oid == 0x1F:
            out.append(("lock_open", "ON" if val else "OFF", "binary_sensor", _META_LOCK_INFO))
        elif oid == 0x20:
            out.append(("moisture", "ON" if val else "OFF", "binary_sensor", _META_MOISTURE))
        elif oid in (0x21, 0x23, 0x25):
            out.append(("occupancy", "ON" if val else "OFF", "binary_sensor", _META_OCC))
        elif oid == 0x29:
            out.append(("smoke", "ON" if val else "OFF", "binary_sensor", _META_SMOKE))
        elif oid == 0x2B:
            out.append(("tamper", "ON" if val else "OFF", "binary_sensor", _META_TAMPER))
        elif oid == 0x2C:
            out.append(("vibration", "ON" if val else "OFF", "binary_sensor", _META_VIBRATION))
        elif oid == 0x3A and isinstance(val, str):
            act = _NATIVE_BTHOME_BUTTON_MAP.get(val)
            if act is not None:
                out.append(("action", act, "sensor", _META_ACTION))
        elif oid == 0x3C and isinstance(val, str) and steps and steps > 0:
            if val in ("rotate_left", "rotate_right"):
                out.append(("action", f"{val}_{steps}", "sensor", _META_ACTION))
    return out


def decode_bthome_v1_service_data(
    raw: bytes,
    mac: str,
    *,
    uuid16: int = 0x181C,
    bindkey: bytes = b"",
    counter_tracker: MiBeaconCounterTracker | None = None,
    now: float = 0.0,
) -> PassiveBleResult | None:
    """Decode BTHome v1 (`0x181C` plaintext / `0x181E` AES-CCM) service data."""
    if not raw or len(raw) < 2:
        return None
    norm_pair = _fallback_mac_triple(mac)
    if norm_pair is None:
        return None
    norm_mac, _mac_le, mac_be = norm_pair
    encrypted = uuid16 == 0x181E
    frame_cnt: int | None = None

    if encrypted:
        if len(raw) < 9:
            return None
        cnt_bytes = raw[-8:-4]
        cnt = _ST_U32_LE.unpack_from(cnt_bytes, 0)[0]
        frame_cnt = cnt
        if len(bindkey) != 16 or is_placeholder_beaconkey(bindkey):
            return PassiveBleResult(
                mac=norm_mac,
                brand="BTHome",
                model="BTHome v1 Sensor",
                protocol="bthome_v1",
                frame_cnt=cnt,
                items=[],
                encrypted=True,
                need_key=True,
            )
        ct_payload = raw[:-8]
        if counter_tracker is not None and not counter_tracker.should_decrypt(
            norm_mac, cnt, now, strict_v4=True, payload=ct_payload
        ):
            return None
        if _BTHOME_PARSE_SERVICE_DATA is not None:
            try:
                _v, _m, _enc, _trig, _pkt, _cnt, meas = _BTHOME_PARSE_SERVICE_DATA(
                    0x181E, raw, norm_mac, bindkey
                )
            except ValueError as exc:
                if "decryption" in str(exc).lower() or "key" in str(exc).lower():
                    return None
                meas = None
            if meas is not None:
                if counter_tracker is not None and not counter_tracker.commit(
                    norm_mac, cnt, now, strict_v4=True, payload=ct_payload
                ):
                    return None
                items = _map_native_bthome_measurements(meas)
                if items:
                    return PassiveBleResult(
                        mac=norm_mac,
                        brand="BTHome",
                        model="BTHome v1 Sensor",
                        protocol="bthome_v1",
                        frame_cnt=frame_cnt,
                        items=items,
                    )
                return None
        nonce = _ST_NONCE_BTHOME_V1.pack(mac_be, 0x181E, cnt_bytes)
        payload = _decrypt_bthome_ccm(bindkey, nonce, ct_payload, raw[-4:])
        if payload is None:
            return None
        if counter_tracker is not None and not counter_tracker.commit(
            norm_mac, cnt, now, strict_v4=True, payload=ct_payload
        ):
            return None
    else:
        if counter_tracker is not None and not counter_tracker.accept_passive(
            norm_mac, _passive_sig(0x181C, raw), now
        ):
            return None
        if _BTHOME_PARSE_SERVICE_DATA is not None:
            try:
                _v, _m, _enc, _trig, pkt_id, _cnt, meas = _BTHOME_PARSE_SERVICE_DATA(
                    0x181C, raw, norm_mac, None
                )
                items = _map_native_bthome_measurements(meas)
                if items:
                    return PassiveBleResult(
                        mac=norm_mac,
                        brand="BTHome",
                        model="BTHome v1 Sensor",
                        protocol="bthome_v1",
                        frame_cnt=pkt_id,
                        items=items,
                    )
            except ValueError:
                pass
        payload = raw

    out: list[_EID_ITEM] = []
    pos = 0
    n = len(payload)
    while pos < n:
        ctrl = payload[pos]
        pos += 1
        ln = ctrl & 0x1F
        dtype = (ctrl >> 5) & 0x07
        if ln < 1 or pos + ln > n:
            break
        oid = payload[pos]
        vbytes = payload[pos + 1 : pos + ln]
        pos += ln
        if not vbytes:
            continue
        if oid == 0x3C and len(vbytes) >= 2:
            direction, steps = vbytes[0], vbytes[1]
            if direction == 1 and steps > 0:
                out.append(("action", f"rotate_left_{steps}", "sensor", _META_ACTION))
            elif direction == 2 and steps > 0:
                out.append(("action", f"rotate_right_{steps}", "sensor", _META_ACTION))
            continue
        raw_val: int | float | None = None
        if dtype == 0:
            raw_val = int.from_bytes(vbytes, "little", signed=False)
        elif dtype == 1:
            raw_val = int.from_bytes(vbytes, "little", signed=True)
        elif dtype == 2 and len(vbytes) in (2, 4):
            fval = _ST_F32_LE.unpack_from(vbytes, 0)[0] if len(vbytes) == 4 else _ST_F16_LE.unpack_from(vbytes, 0)[0]
            if math.isfinite(fval):
                raw_val = fval
        if raw_val is not None:
            pkt = _decode_bthome_common_object(oid, raw_val, out, allow_packet_id=not encrypted)
            if pkt is not None:
                frame_cnt = pkt

    if not out:
        return None
    return PassiveBleResult(
        mac=norm_mac, brand="BTHome", model="BTHome v1 Sensor", protocol="bthome_v1", frame_cnt=frame_cnt, items=out
    )


def decode_bthome_v2_service_data(
    raw: bytes,
    mac: str,
    *,
    bindkey: bytes = b"",
    counter_tracker: MiBeaconCounterTracker | None = None,
    now: float = 0.0,
) -> PassiveBleResult | None:
    """Decode BTHome v2 (`0xFCD2`) plaintext or AES-CCM encrypted service data."""
    if not raw or len(raw) < 2:
        return None
    dev_info = raw[0]
    if ((dev_info >> 5) & 0x07) != 2:
        return None
    encrypted = bool(dev_info & 0x01)
    has_mac = bool(dev_info & 0x02)
    idx = 1
    if has_mac:
        if len(raw) < 7:
            return None
        mac_le = raw[1:7]
        mac_be = mac_le[::-1]
        norm_mac = _mac_int_to_str_cached(int.from_bytes(mac_le, "little"))
        idx = 7
    else:
        norm_pair = _fallback_mac_triple(mac)
        if norm_pair is None:
            return None
        norm_mac, mac_le, mac_be = norm_pair

    frame_cnt: int | None = None

    if encrypted:
        if len(raw) - idx < 9:
            return None
        cnt_bytes = raw[-8:-4]
        cnt = _ST_U32_LE.unpack_from(cnt_bytes, 0)[0]
        frame_cnt = cnt
        if len(bindkey) != 16 or is_placeholder_beaconkey(bindkey):
            return PassiveBleResult(
                mac=norm_mac,
                brand="BTHome",
                model="BTHome v2 Sensor",
                protocol="bthome_v2",
                frame_cnt=cnt,
                items=[],
                encrypted=True,
                need_key=True,
            )
        ct_payload = raw[idx:-8]
        if counter_tracker is not None and not counter_tracker.should_decrypt(
            norm_mac, cnt, now, strict_v4=True, payload=ct_payload
        ):
            return None
        if _BTHOME_PARSE_SERVICE_DATA is not None and not has_mac:
            try:
                _v, _m, _enc, _trig, _pkt, _cnt, meas = _BTHOME_PARSE_SERVICE_DATA(
                    0xFCD2, raw, norm_mac, bindkey
                )
            except ValueError as exc:
                if "decryption" in str(exc).lower() or "key" in str(exc).lower():
                    return None
                meas = None
            if meas is not None:
                if counter_tracker is not None and not counter_tracker.commit(
                    norm_mac, cnt, now, strict_v4=True, payload=ct_payload
                ):
                    return None
                items = _map_native_bthome_measurements(meas)
                if items and b"\x3a\x81" not in raw:
                    return PassiveBleResult(
                        mac=norm_mac,
                        brand="BTHome",
                        model="BTHome v2 Sensor",
                        protocol="bthome_v2",
                        frame_cnt=frame_cnt,
                        items=items,
                    )
                if not items and b"\x3a\x81" not in raw:
                    return None
        nonce = _ST_NONCE_BTHOME.pack(mac_be, 0xFCD2, dev_info, cnt_bytes)
        payload = _decrypt_bthome_ccm(bindkey, nonce, ct_payload, raw[-4:])
        if payload is None:
            return None
        if counter_tracker is not None and not counter_tracker.commit(
            norm_mac, cnt, now, strict_v4=True, payload=ct_payload
        ):
            return None
    else:
        if counter_tracker is not None and not counter_tracker.accept_passive(
            norm_mac, _passive_sig(0xFCD2, raw), now
        ):
            return None
        if _BTHOME_PARSE_SERVICE_DATA is not None and b"\x3a\x81" not in raw:
            std_raw = (bytes([dev_info & ~0x02]) + raw[7:]) if has_mac else raw
            try:
                _v, _m, _enc, _trig, pkt_id, _cnt, meas = _BTHOME_PARSE_SERVICE_DATA(
                    0xFCD2, std_raw, norm_mac, None
                )
                items = _map_native_bthome_measurements(meas)
                if items:
                    return PassiveBleResult(
                        mac=norm_mac,
                        brand="BTHome",
                        model="BTHome v2 Sensor",
                        protocol="bthome_v2",
                        frame_cnt=pkt_id,
                        items=items,
                    )
            except ValueError:
                pass
        payload = raw[idx:]

    out: list[_EID_ITEM] = []
    pos = 0
    n = len(payload)
    while pos < n:
        oid = payload[pos]
        pos += 1
        if oid in (0x00, 0x01, 0x10, 0x11, 0x15, 0x1A, 0x1C, 0x1E, 0x1F, 0x20, 0x21, 0x23, 0x29, 0x2B, 0x2C, 0x2D, 0x2E, 0x2F, 0x3A):
            if pos + 1 > n:
                break
            pkt = _decode_bthome_common_object(oid, payload[pos], out, allow_packet_id=not encrypted)
            if pkt is not None:
                frame_cnt = pkt
            pos += 1
        elif oid in (0x02, 0x08, 0x45):
            if pos + 2 > n:
                break
            _decode_bthome_common_object(oid, _ST_I16_LE.unpack_from(payload, pos)[0], out, allow_packet_id=False)
            pos += 2
        elif oid in (0x03, 0x06, 0x07, 0x0C, 0x0D, 0x0E, 0x12, 0x13, 0x14, 0x4A):
            if pos + 2 > n:
                break
            _decode_bthome_common_object(oid, _ST_U16_LE.unpack_from(payload, pos)[0], out, allow_packet_id=False)
            pos += 2
        elif oid in (0x04, 0x05, 0x0A, 0x0B):
            if pos + 3 > n:
                break
            _decode_bthome_common_object(oid, _u24_le(payload, pos), out, allow_packet_id=False)
            pos += 3
        elif oid == 0x3C and pos + 2 <= n:
            direction, steps = payload[pos], payload[pos + 1]
            if direction == 1 and steps > 0:
                out.append(("action", f"rotate_left_{steps}", "sensor", _META_ACTION))
            elif direction == 2 and steps > 0:
                out.append(("action", f"rotate_right_{steps}", "sensor", _META_ACTION))
            pos += 2
        elif oid in (0x53, 0x54) and pos + 1 <= n:
            slen = payload[pos]
            if pos + 1 + slen > n:
                break
            pos += 1 + slen
        elif (skip := _BTHOME_SKIP_SIZES.get(oid)) is not None and pos + skip <= n:
            pos += skip
        else:
            break

    if not out:
        return None
    return PassiveBleResult(
        mac=norm_mac, brand="BTHome", model="BTHome v2 Sensor", protocol="bthome_v2", frame_cnt=frame_cnt, items=out
    )


def decode_switchbot_adv(
    svc_data: bytes | None,
    mfr_data: bytes | None = None,
    *,
    mac: str,
    counter_tracker: MiBeaconCounterTracker | None = None,
    now: float = 0.0,
) -> PassiveBleResult | None:
    """Decode SwitchBot (`0xFD3D` / manufacturer `0x0969`) sensor advertisements."""
    pair = _fallback_mac_pair(mac)
    if pair is None:
        return None
    norm_mac, _ = pair
    svc = svc_data or b""
    mfr = mfr_data or b""
    if not svc and not mfr:
        return None
    if counter_tracker is not None:
        sig = zlib.crc32(mfr, zlib.crc32(svc, 0xFD3D)) & 0x7FFFFFFFFFFFFFFF
        if not counter_tracker.accept_passive(norm_mac, sig, now):
            return None

    out: list[_EID_ITEM] = []
    dev_type = (svc[0] & 0x7F) if svc else 0
    model = "SwitchBot BLE"

    if dev_type in (0x54, 0x69, 0x77, 0x35):  # Meter / Meter Plus / Outdoor / Pro CO2
        model = {0x54: "WoSensorTH", 0x69: "WoSensorTHPlus", 0x77: "WoIOSensorTH", 0x35: "MeterProCO2"}[dev_type]
        if len(svc) >= 3:
            _emit_bat(out, svc[2] & 0x7F)
        th_buf = mfr[8:11] if len(mfr) >= 11 else (svc[3:6] if len(svc) >= 6 else b"")
        if len(th_buf) == 3:
            sign = 1.0 if (th_buf[1] & 0x80) else -1.0
            temp = sign * ((th_buf[1] & 0x7F) + (th_buf[0] & 0x0F) * 0.1)
            _emit_temp(out, temp)
            _emit_hum(out, float(th_buf[2] & 0x7F), ndigits=0)
        if dev_type == 0x35 and len(mfr) >= 15:
            co2 = _ST_U16_BE.unpack_from(mfr, 13)[0]
            if 200 <= co2 <= 10000:
                out.append(("co2", co2, "sensor", _META_CO2))
    elif dev_type == 0x64 and len(svc) >= 4:  # Contact
        model = "WoContact"
        _emit_bat(out, svc[2] & 0x7F)
        out.append(("occupancy", "ON" if (svc[1] & 0x40) else "OFF", "binary_sensor", _META_OCC))
        out.append(("opening", "ON" if (svc[3] & 0x06) else "OFF", "binary_sensor", _META_DOOR))
        out.append(("light", "ON" if (svc[3] & 0x01) else "OFF", "binary_sensor", _META_LIGHT))
    elif dev_type == 0x73 and len(svc) >= 6:  # Motion
        model = "WoMotion"
        _emit_bat(out, svc[2] & 0x7F)
        out.append(("occupancy", "ON" if (svc[1] & 0x40) else "OFF", "binary_sensor", _META_OCC))
        out.append(("light", "ON" if (svc[5] & 0x02) else "OFF", "binary_sensor", _META_LIGHT))
    elif dev_type == 0x26 and len(svc) >= 3:  # Water Leak
        model = "WoWaterLeak"
        _emit_bat(out, svc[2] & 0x7F)
        out.append(("moisture", "ON" if (svc[1] & 0x01) else "OFF", "binary_sensor", _META_MOISTURE))
    elif dev_type == 0x48 and len(svc) >= 3:  # Bot
        model = "WoHand"
        _emit_bat(out, svc[2] & 0x7F)
    elif len(mfr) >= 11 and not svc:  # Manufacturer-only Meter Plus / Outdoor packet
        th_buf = mfr[8:11]
        sign = 1.0 if (th_buf[1] & 0x80) else -1.0
        _emit_temp(out, sign * ((th_buf[1] & 0x7F) + (th_buf[0] & 0x0F) * 0.1))
        _emit_hum(out, float(th_buf[2] & 0x7F), ndigits=0)
    if not out:
        return None
    return PassiveBleResult(mac=norm_mac, brand="SwitchBot", model=model, protocol="switchbot", frame_cnt=None, items=out)


def decode_multi_brand_passive_adv(
    adv: ParsedBleAdv,
    *,
    bindkey: bytes = b"",
    counter_tracker: MiBeaconCounterTracker | None = None,
    now: float = 0.0,
) -> PassiveBleResult | None:
    """Decode non-MiBeacon passive BLE advertisements (`0xFCD2`, `0x181C`/`0x181E`, `0xFDCD`, `0x181A`, `0x181D`/`0x181B`, `0xFD50`, `0xFD3D`/`0x0969`)."""
    svc = adv.service_data_16
    if (bth := svc.get(0xFCD2)) is not None:
        return decode_bthome_v2_service_data(
            bth, adv.mac, bindkey=bindkey, counter_tracker=counter_tracker, now=now
        )
    if (bth1_enc := svc.get(0x181E)) is not None:
        return decode_bthome_v1_service_data(
            bth1_enc, adv.mac, uuid16=0x181E, bindkey=bindkey, counter_tracker=counter_tracker, now=now
        )
    if (bth1 := svc.get(0x181C)) is not None:
        return decode_bthome_v1_service_data(
            bth1, adv.mac, uuid16=0x181C, counter_tracker=counter_tracker, now=now
        )
    if (qp := svc.get(0xFDCD)) is not None:
        return decode_qingping_service_data(qp, fallback_mac=adv.mac, counter_tracker=counter_tracker, now=now)
    if (atc := svc.get(0x181A)) is not None:
        return decode_atc_pvvx_service_data(atc, fallback_mac=adv.mac, counter_tracker=counter_tracker, now=now)
    if (scale_comp := svc.get(0x181B)) is not None:
        return decode_xiaomi_scale_service_data(
            scale_comp, adv.mac, uuid16=0x181B, counter_tracker=counter_tracker, now=now
        )
    if (scale_wt := svc.get(0x181D)) is not None:
        return decode_xiaomi_scale_service_data(
            scale_wt, adv.mac, uuid16=0x181D, counter_tracker=counter_tracker, now=now
        )
    if (hhcc := svc.get(0xFD50)) is not None:
        return decode_hhcc_service_data(hhcc, adv.mac, counter_tracker=counter_tracker, now=now)
    sb_svc = svc.get(0xFD3D)
    sb_mfr = adv.manufacturer_data.get(0x0969)
    if sb_svc is not None or sb_mfr is not None:
        return decode_switchbot_adv(sb_svc, sb_mfr, mac=adv.mac, counter_tracker=counter_tracker, now=now)
    return None
