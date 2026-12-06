"""Reusable bundle parsing, validation, proxy merging, and unicast address helpers for config flows."""
from __future__ import annotations

import json
import re
import secrets
from typing import Any

from ..const import (
    CONF_APP_KEY,
    CONF_DEVICES,
    CONF_IV_INDEX,
    CONF_MIBEACON_DEVICES,
    CONF_NET_KEY,
    CONF_PROXIES,
    CONF_UNICAST_ADDRESS,
)

MAC_SEP_RE = re.compile(r"[:\-\.\s]")
HEX12_RE = re.compile(r"[0-9A-F]{12}")
HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
HEX24_OR_32_RE = re.compile(r"^[0-9a-fA-F]{24}$|^[0-9a-fA-F]{32}$")
VALID_CATEGORIES: tuple[str, ...] = ("switch", "plug", "light", "dimmer", "cct_light", "sensor", "curtain")
VALID_PROTOS: tuple[str, ...] = ("auto", "miot", "sig")
GROUP_ADDR_MIN = 0xC000
GROUP_ADDR_MAX = 0xFEFF


def is_group_address(addr: int) -> bool:
    """Return True when `addr` is a valid SIG Mesh group address (`0xC000..0xFEFF`)."""
    return GROUP_ADDR_MIN <= int(addr) <= GROUP_ADDR_MAX


def parse_hex32(val: str) -> str:
    s = val.strip().lower()
    if not HEX32_RE.fullmatch(s):
        raise ValueError("must be 32 hex characters")
    return s


def normalize_mac(mac: str) -> str:
    raw = str(mac or "").strip()
    if not raw:
        raise ValueError("invalid MAC address")
    clean = MAC_SEP_RE.sub("", raw).upper()
    if not HEX12_RE.fullmatch(clean):
        raise ValueError("invalid MAC address")
    return ":".join(clean[i : i + 2] for i in range(0, 12, 2))


def parse_unicast(raw: object, *, allow_group: bool = False) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip().lower()
        if not s:
            raise ValueError("empty mesh address")
        if s.startswith("0x") or any(ch in s for ch in "abcdef"):
            val = int(s, 16)
        else:
            val = int(s, 10)
    else:
        raise ValueError("invalid mesh address")
    if 1 <= val <= 0x7FFF:
        return val
    if allow_group and is_group_address(val):
        return val
    if allow_group:
        raise ValueError("mesh address out of 0x0001..0x7FFF or group 0xC000..0xFEFF")
    raise ValueError("unicast address out of 0x0001..0x7FFF")


def parse_mesh_address(raw: object) -> int:
    """Parse a Mesh unicast (`0x0001..0x7FFF`) or group (`0xC000..0xFEFF`) address."""
    return parse_unicast(raw, allow_group=True)


def fmt_unicast(addr: int) -> str:
    return f"0x{addr:04X}" if addr > 1 else str(addr)


def collect_used_unicast(cur: dict[str, Any], extra_used: set[int] | None = None) -> set[int]:
    used: set[int] = {a for a in (extra_used or ()) if 1 <= int(a) <= 0x7FFF} | {
        int(cur.get(CONF_UNICAST_ADDRESS, 1))
    }
    for d in cur.get(CONF_DEVICES, []):
        if isinstance(d, dict) and d.get("pri_address"):
            p = int(d["pri_address"])
            n = max(1, min(16, int(d.get("ele_num") or 1)))
            if 1 <= p <= 0x7FFF:
                used.update(range(p, p + n))
    return used


def next_free_addr(cur: dict[str, Any], ele_num: int = 1) -> int:
    used = collect_used_unicast(cur)
    cand = 0x0010
    while cand + ele_num - 1 <= 0x7FFF:
        if all((cand + off) not in used for off in range(ele_num)):
            return cand
        cand += 1
    return 0x0010


def pick_rotated_controller_addr(cur: dict[str, Any], extra_used: set[int] | None = None) -> int:
    used = collect_used_unicast(cur, extra_used=extra_used)
    if 0x7E88 not in used:
        return 0x7E88
    for _ in range(32):
        cand = 0x7E00 + secrets.randbelow(0xEF)
        if cand not in used:
            return cand
    for cand in range(0x7E00, 0x7EFF):
        if cand not in used:
            return cand
    return 0x7EFE


def has_addr_conflict(
    cur: dict[str, Any],
    pri: int,
    ele_num: int,
    *,
    exclude_did: str = "",
    exclude_dids: set[str] | None = None,
) -> bool:
    if is_group_address(pri):
        return False
    lo = pri
    hi = pri + ele_num - 1
    if lo < 1 or hi > 0x7FFF:
        return True
    gw = int(cur.get(CONF_UNICAST_ADDRESS, 1))
    if lo <= gw <= hi:
        return True
    skip = set(exclude_dids or ())
    if exclude_did:
        skip.add(exclude_did)
    for d in cur.get(CONF_DEVICES, []):
        if not isinstance(d, dict) or (skip and d.get("did") in skip):
            continue
        p = int(d.get("pri_address") or 0)
        n = max(1, min(16, int(d.get("ele_num") or 1)))
        if 1 <= p <= 0x7FFF and not (hi < p or lo > p + n - 1):
            return True
    return False


def parse_proxy_host_port(raw: str) -> tuple[str, int]:
    s = str(raw or "").strip()
    if not s:
        raise ValueError("empty proxy host")
    port = 6053
    if s.startswith("[") and "]:" in s:
        h, p_str = s[1:].split("]:", 1)
        host = h.strip()
        port = int(p_str.strip())
    elif ":" in s and s.count(":") == 1:
        h, p_str = s.split(":", 1)
        host = h.strip()
        port = int(p_str.strip())
    else:
        host = s.strip("[]")
    if not host or not (1 <= port <= 65535):
        raise ValueError("invalid proxy host or port")
    return host, port


def merge_proxy_lists(base: list[dict[str, Any]], extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for item in [*base, *extra]:
        if not isinstance(item, dict):
            continue
        host = str(item.get("host") or "").strip()
        if not host:
            continue
        port = int(item.get("port") or 6053)
        if not (1 <= port <= 65535):
            port = 6053
        key = f"{host.lower()}:{port}"
        prev = merged.get(key, {})
        psk = str(item.get("noise_psk") or prev.get("noise_psk") or "").strip()
        merged[key] = {
            "host": host,
            "port": port,
            "noise_psk": psk,
            "name": str(item.get("name") or prev.get("name") or host).strip()[:64],
            "enabled": bool(item.get("enabled", True)),
        }
    return list(merged.values())


def _extract_bundle_key(src: dict[str, Any], obj_key: str, str_keys: tuple[str, ...], list_key: str) -> str:
    obj = src.get(obj_key)
    if isinstance(obj, dict):
        return str(obj.get("key") or "")
    for key_name in str_keys:
        if src.get(key_name):
            return str(src[key_name])
    lst = src.get(list_key)
    if isinstance(lst, list) and lst:
        first = lst[0]
        return str(first.get("key") or "") if isinstance(first, dict) else str(first)
    return ""


def parse_json_bundle(raw_json: str) -> dict[str, Any]:
    return parse_bundle_dict(json.loads(raw_json))


def parse_bundle_dict(obj: Any) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError("JSON root must be an object")
    src = obj.get("mesh") if isinstance(obj.get("mesh"), dict) else obj
    out: dict[str, Any] = {}

    nk = _extract_bundle_key(src, "primary_netkey", ("net_key", "netkey"), "net_keys")
    ak = _extract_bundle_key(src, "ctl_appkey", ("app_key", "appkey"), "app_keys")
    if nk:
        out["net_key"] = parse_hex32(nk)
    if ak:
        out["app_key"] = parse_hex32(ak)

    if "iv_index" in src and src["iv_index"] is not None:
        iv_raw = src["iv_index"]
        if isinstance(iv_raw, str):
            s = iv_raw.strip()
            iv_val = int(s, 16) if (s.lower().startswith("0x") or len(s) == 8) else int(s)
        else:
            iv_val = int(iv_raw)
        if not (0 <= iv_val <= 0xFFFFFFFF):
            raise ValueError("iv_index out of range")
        out["iv_index"] = iv_val
    if "unicast_address" in src or "uni_address" in src:
        out["unicast_address"] = parse_unicast(src.get("unicast_address", src.get("uni_address", 1)))

    if isinstance(src.get("devices"), list):
        devs = []
        for d in src["devices"]:
            if not isinstance(d, dict):
                continue
            mac_raw = str(d.get("mac") or "").strip()
            mac = ""
            if mac_raw:
                try:
                    mac = normalize_mac(mac_raw)
                except ValueError:
                    mac = ""
            addr_raw = None
            for k in ("pri_address", "unicast_address", "uni_address", "addr", "address"):
                if d.get(k) is not None:
                    addr_raw = d.get(k)
                    break
            pri = 0
            if addr_raw is not None and not (isinstance(addr_raw, str) and not addr_raw.strip()) and addr_raw != 0:
                try:
                    pri = parse_unicast(addr_raw, allow_group=True)
                except ValueError:
                    continue
            if pri == 0 and not mac:
                continue
            cat = str(d.get("category") or "switch").strip().lower()
            if cat not in VALID_CATEGORIES:
                cat = "switch"
            proto = str(d.get("proto") or "auto").strip().lower()
            if proto not in VALID_PROTOS:
                proto = "auto"
            dkey = str(d.get("dev_key") or d.get("device_key") or "").strip().lower()
            if dkey and not HEX32_RE.fullmatch(dkey):
                dkey = ""
            default_did = f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac.replace(':', '').lower()}"
            default_name = (
                f"Mesh Group 0x{pri:04X}"
                if is_group_address(pri)
                else (f"Mesh 0x{pri:04X}" if pri > 0 else f"Mesh {mac[-5:]}")
            )
            devs.append(
                {
                    "did": str(d.get("did") or default_did).strip(),
                    "name": str(d.get("name") or default_name).strip()[:64],
                    "mac": mac,
                    "model": str(d.get("model") or "").strip()[:64],
                    "urn": str(d.get("urn") or d.get("spec_type") or "").strip()[:128],
                    "pri_address": pri,
                    "ele_num": 1 if is_group_address(pri) else max(1, min(16, int(d.get("ele_num") or 1))),
                    "category": cat,
                    "proto": proto,
                    "dev_key": dkey,
                }
            )
        out["devices"] = devs

    mb_raw: list[Any] = []
    if isinstance(obj.get("mibeacon"), dict) and isinstance(obj["mibeacon"].get("devices"), list):
        mb_raw = obj["mibeacon"]["devices"]
    elif isinstance(obj.get("mibeacon"), list):
        mb_raw = obj["mibeacon"]
    elif isinstance(obj.get("bindkeys"), list):
        mb_raw = obj["bindkeys"]
    if mb_raw:
        parsed_mb = []
        for item in mb_raw:
            if not isinstance(item, dict):
                continue
            try:
                mac = normalize_mac(str(item.get("mac") or ""))
            except ValueError:
                continue
            bkey = str(item.get("beaconkey") or item.get("bindkey") or item.get("key") or "").strip().lower()
            if bkey and not HEX24_OR_32_RE.fullmatch(bkey):
                raise ValueError("invalid beaconkey")
            parsed_mb.append(
                {
                    "mac": mac,
                    "did": str(item.get("did") or f"ble_{mac.replace(':', '').lower()}").strip(),
                    "name": str(item.get("name") or f"MiBeacon {mac[-5:]}").strip()[:64],
                    "beaconkey": bkey,
                    "model": str(item.get("model") or "").strip()[:64],
                }
            )
        if parsed_mb:
            out["mibeacon"] = parsed_mb

    if isinstance(obj.get("proxies"), list):
        parsed_proxies = []
        for item in obj["proxies"]:
            if not isinstance(item, dict):
                continue
            host = str(item.get("host") or "").strip()
            if not host:
                continue
            try:
                port = int(item.get("port") or 6053)
            except (ValueError, TypeError):
                port = 6053
            if not (1 <= port <= 65535):
                port = 6053
            parsed_proxies.append(
                {
                    "host": host,
                    "port": port,
                    "noise_psk": str(item.get("noise_psk") or "").strip(),
                    "name": str(item.get("name") or host).strip()[:64],
                    "enabled": bool(item.get("enabled", True)),
                }
            )
        if parsed_proxies:
            out["proxies"] = parsed_proxies
    return out


def merge_parsed_bundle(updated: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
    """Merge a parsed JSON/MiCloud bundle into `updated`, keeping existing dev_keys & learned addrs."""
    out = dict(updated)
    if "net_key" in parsed:
        out[CONF_NET_KEY] = parsed["net_key"]
    if "app_key" in parsed:
        out[CONF_APP_KEY] = parsed["app_key"]
    if "iv_index" in parsed:
        out[CONF_IV_INDEX] = int(parsed["iv_index"])
    if "unicast_address" in parsed:
        cur_uni = int(out.get(CONF_UNICAST_ADDRESS, 1) or 1)
        inc_uni = int(parsed["unicast_address"])
        if cur_uni == 1 or CONF_UNICAST_ADDRESS not in out:
            out[CONF_UNICAST_ADDRESS] = inc_uni
    if "devices" in parsed:
        by_did = {
            str(d["did"]): dict(d)
            for d in out.get(CONF_DEVICES, [])
            if isinstance(d, dict) and d.get("did")
        }
        for d in parsed["devices"]:
            d_copy = dict(d)
            prev = by_did.get(d_copy["did"])
            if prev is None and d_copy.get("mac"):
                prev = next(
                    (x for x in by_did.values() if str(x.get("mac") or "").upper() == d_copy["mac"]),
                    None,
                )
            if prev is None and int(d_copy.get("pri_address") or 0) > 0:
                prev = next(
                    (x for x in by_did.values() if int(x.get("pri_address") or 0) == int(d_copy["pri_address"])),
                    None,
                )
            if prev is not None:
                if not d_copy.get("dev_key") and prev.get("dev_key"):
                    d_copy["dev_key"] = str(prev["dev_key"]).strip().lower()
                if not d_copy.get("model") and prev.get("model"):
                    d_copy["model"] = str(prev["model"]).strip()[:64]
                if not d_copy.get("urn") and prev.get("urn"):
                    d_copy["urn"] = str(prev["urn"]).strip()[:128]
                if int(d_copy.get("pri_address") or 0) == 0 and int(prev.get("pri_address") or 0) > 0:
                    d_copy["pri_address"] = int(prev["pri_address"])
                if int(d_copy.get("ele_num") or 1) < int(prev.get("ele_num") or 1):
                    d_copy["ele_num"] = int(prev["ele_num"])
                if d_copy.get("proto") == "auto" and prev.get("proto") in ("miot", "sig"):
                    d_copy["proto"] = str(prev["proto"])
                if prev["did"] != d_copy["did"]:
                    by_did.pop(prev["did"], None)
            by_did[d_copy["did"]] = d_copy
        out[CONF_DEVICES] = list(by_did.values())
    if "mibeacon" in parsed:
        by_mac = {
            str(d["mac"]).upper(): dict(d)
            for d in out.get(CONF_MIBEACON_DEVICES, [])
            if isinstance(d, dict) and d.get("mac")
        }
        for d in parsed["mibeacon"]:
            d_copy = dict(d)
            prev_mb = by_mac.get(d_copy["mac"])
            if prev_mb is not None and not d_copy.get("beaconkey") and prev_mb.get("beaconkey"):
                d_copy["beaconkey"] = str(prev_mb["beaconkey"]).strip().lower()
            by_mac[d_copy["mac"]] = d_copy
        out[CONF_MIBEACON_DEVICES] = list(by_mac.values())
    if "proxies" in parsed:
        out[CONF_PROXIES] = merge_proxy_lists(out.get(CONF_PROXIES, []), parsed["proxies"])
    return out
