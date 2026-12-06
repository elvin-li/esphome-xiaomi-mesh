"""Config flow and menu-based Options flow for ESPHome Xiaomi BLE Mesh."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr

from ._esphome_pool import discover_esphome_mdns
from ._mesh_crypto import generate_local_mesh_keys
from ._mi_cloud import CLOUD_REGIONS, MiCloudError, MiCloudQrManager, MiCloudQrSession
from .const import (
    CONF_APP_KEY,
    CONF_AUTO_DISCOVER,
    CONF_DEVICES,
    CONF_IMPORT_JSON,
    CONF_IV_INDEX,
    CONF_MIBEACON_DEVICES,
    CONF_NET_KEY,
    CONF_PROXIES,
    CONF_SEQ,
    CONF_UNICAST_ADDRESS,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)
_MAC_SEP_RE = re.compile(r"[:\-\.\s]")
_HEX12_RE = re.compile(r"[0-9A-F]{12}")
_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_HEX24_OR_32_RE = re.compile(r"^[0-9a-fA-F]{24}$|^[0-9a-fA-F]{32}$")
_VALID_CATEGORIES = ("switch", "plug", "light", "dimmer", "cct_light", "sensor", "curtain")
_VALID_PROTOS = ("auto", "miot", "sig")
_QR_MANAGER = MiCloudQrManager()


async def _run_blocking(hass: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
    exec_job = getattr(hass, "async_add_executor_job", None) if hass is not None else None
    if callable(exec_job):
        return await exec_job(lambda: fn(*args, **kwargs))
    return await asyncio.to_thread(fn, *args, **kwargs)


async def _try_start_qr_session(hass: Any, region: str) -> tuple[MiCloudQrSession | None, str]:
    try:
        return await _run_blocking(hass, _QR_MANAGER.start_session, region), ""
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("Failed to start Mi Cloud QR session (%s): %s", region, exc)
        return None, str(exc)


def _qr_description_placeholders(sess: MiCloudQrSession | None, *, region: str, detail: str = "") -> dict[str, str]:
    parts: list[str] = []
    if sess is not None:
        # Prefer HTTPS QR URL because Home Assistant's Markdown sanitizer strips `data:` image URIs
        img_src = sess.qr_image_url or sess.qr_data_uri
        if img_src:
            parts.append(f"![米家扫码登录]({img_src})")
        links: list[str] = []
        if sess.login_url:
            links.append(f"**[点此在手机/电脑浏览器直接打开确认链接（不挑扫码工具）]({sess.login_url})**")
        if sess.qr_image_url:
            links.append(f"[单独打开二维码图片]({sess.qr_image_url})")
        if links:
            parts.append(" · ".join(links))
    if detail:
        parts.append(f"> {detail}")
    return {"qr_markdown": "\n\n".join(parts), "region": sess.region if sess is not None else region}


def _merge_parsed_bundle(updated: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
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
        out[CONF_PROXIES] = _merge_proxy_lists(out.get(CONF_PROXIES, []), parsed["proxies"])
    return out


def _parse_hex32(val: str) -> str:
    s = val.strip().lower()
    if not _HEX32_RE.fullmatch(s):
        raise ValueError("must be 32 hex characters")
    return s


def _normalize_mac(mac: str) -> str:
    raw = str(mac or "").strip()
    if not raw:
        raise ValueError("invalid MAC address")
    clean = _MAC_SEP_RE.sub("", raw).upper()
    if not _HEX12_RE.fullmatch(clean):
        raise ValueError("invalid MAC address")
    return ":".join(clean[i : i + 2] for i in range(0, 12, 2))


def _parse_unicast(raw: object) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip().lower()
        val = int(s, 16) if s.startswith("0x") else int(s, 10)
    else:
        raise ValueError("invalid unicast address")
    if not (1 <= val <= 0x7FFF):
        raise ValueError("unicast address out of 0x0001..0x7FFF")
    return val


def _fmt_unicast(addr: int) -> str:
    return f"0x{addr:04X}" if addr > 1 else str(addr)


def _collect_used_unicast(cur: dict[str, Any], extra_used: set[int] | None = None) -> set[int]:
    used: set[int] = set(extra_used or ()) | {int(cur.get(CONF_UNICAST_ADDRESS, 1))}
    for d in cur.get(CONF_DEVICES, []):
        if isinstance(d, dict) and d.get("pri_address"):
            p = int(d["pri_address"])
            n = max(1, min(16, int(d.get("ele_num") or 1)))
            if 1 <= p <= 0x7FFF:
                used.update(range(p, p + n))
    return used


def _next_free_addr(cur: dict[str, Any], ele_num: int = 1) -> int:
    used = _collect_used_unicast(cur)
    cand = 0x0010
    while cand + ele_num - 1 <= 0x7FFF:
        if all((cand + off) not in used for off in range(ele_num)):
            return cand
        cand += 1
    return 0x0010


def _pick_rotated_controller_addr(cur: dict[str, Any], extra_used: set[int] | None = None) -> int:
    used = _collect_used_unicast(cur, extra_used=extra_used)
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


def _has_addr_conflict(
    cur: dict[str, Any],
    pri: int,
    ele_num: int,
    *,
    exclude_did: str = "",
    exclude_dids: set[str] | None = None,
) -> bool:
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


def _parse_proxy_host_port(raw: str) -> tuple[str, int]:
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


def _merge_proxy_lists(base: list[dict[str, Any]], extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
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


def _parse_json_bundle(raw_json: str) -> dict[str, Any]:
    obj = json.loads(raw_json)
    return _parse_bundle_dict(obj)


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


def _parse_bundle_dict(obj: Any) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError("JSON root must be an object")
    src = obj.get("mesh") if isinstance(obj.get("mesh"), dict) else obj
    out: dict[str, Any] = {}

    nk = _extract_bundle_key(src, "primary_netkey", ("net_key", "netkey"), "net_keys")
    ak = _extract_bundle_key(src, "ctl_appkey", ("app_key", "appkey"), "app_keys")

    if nk:
        out["net_key"] = _parse_hex32(nk)
    if ak:
        out["app_key"] = _parse_hex32(ak)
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
        out["unicast_address"] = _parse_unicast(src.get("unicast_address", src.get("uni_address", 1)))
    if isinstance(src.get("devices"), list):
        devs = []
        for d in src["devices"]:
            if not isinstance(d, dict):
                continue
            mac_raw = str(d.get("mac") or "").strip()
            mac = ""
            if mac_raw:
                try:
                    mac = _normalize_mac(mac_raw)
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
                    pri = _parse_unicast(addr_raw)
                except ValueError:
                    continue
            if pri == 0 and not mac:
                continue
            cat = str(d.get("category") or "switch").strip().lower()
            if cat not in _VALID_CATEGORIES:
                cat = "switch"
            proto = str(d.get("proto") or "auto").strip().lower()
            if proto not in _VALID_PROTOS:
                proto = "auto"
            dkey = str(d.get("dev_key") or d.get("device_key") or "").strip().lower()
            if dkey and not _HEX32_RE.fullmatch(dkey):
                dkey = ""
            default_did = f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac.replace(':', '').lower()}"
            default_name = f"Mesh 0x{pri:04X}" if pri > 0 else f"Mesh {mac[-5:]}"
            devs.append(
                {
                    "did": str(d.get("did") or default_did).strip(),
                    "name": str(d.get("name") or default_name).strip()[:64],
                    "mac": mac,
                    "model": str(d.get("model") or "").strip()[:64],
                    "urn": str(d.get("urn") or d.get("spec_type") or "").strip()[:128],
                    "pri_address": pri,
                    "ele_num": max(1, min(16, int(d.get("ele_num") or 1))),
                    "category": cat,
                    "proto": proto,
                    "dev_key": dkey,
                }
            )
        out["devices"] = devs

    mb_raw = []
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
                mac = _normalize_mac(str(item.get("mac") or ""))
            except ValueError:
                continue
            bkey = str(item.get("beaconkey") or item.get("bindkey") or item.get("key") or "").strip().lower()
            if bkey and not _HEX24_OR_32_RE.fullmatch(bkey):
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


class EspHomeXiaomiMeshConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for ESPHome Xiaomi BLE Mesh."""

    VERSION = 1

    def __init__(self) -> None:
        self._qr_flow_id: str = ""
        self._qr_region: str = "cn"
        self._pending_proxies: list[dict[str, Any]] = []
        self._pending_auto_discover: bool = True

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            raw_json = str(user_input.get(CONF_IMPORT_JSON) or "").strip()
            net_key = str(user_input.get(CONF_NET_KEY) or "").strip()
            app_key = str(user_input.get(CONF_APP_KEY) or "").strip()
            proxy_raw = str(user_input.get("esphome_proxy") or "").strip()
            noise_psk = str(user_input.get("noise_psk") or "").strip()
            auto_discover = bool(user_input.get(CONF_AUTO_DISCOVER, True))
            qr_sync = bool(user_input.get("qr_cloud_sync", False))
            cloud_region = str(user_input.get("cloud_region") or "cn").strip().lower()
            devices: list[dict] = []
            mb_devices: list[dict] = []
            proxies: list[dict] = []

            try:
                if proxy_raw:
                    host, port = _parse_proxy_host_port(proxy_raw)
                    proxies = [{"host": host, "port": port, "noise_psk": noise_psk, "name": host, "enabled": True}]

                if qr_sync:
                    self._qr_region = cloud_region if cloud_region in CLOUD_REGIONS else "cn"
                    self._pending_proxies = proxies
                    self._pending_auto_discover = auto_discover
                    sess = await _run_blocking(self.hass, _QR_MANAGER.start_session, self._qr_region)
                    self._qr_flow_id = sess.flow_id
                    return await self.async_step_cloud_qr()

                iv_index = max(0, int(user_input.get(CONF_IV_INDEX, 0)))
                uni_addr = _parse_unicast(user_input.get(CONF_UNICAST_ADDRESS, "1"))
                if raw_json:
                    parsed = _parse_json_bundle(raw_json)
                    net_key = str(parsed.get("net_key") or net_key)
                    app_key = str(parsed.get("app_key") or app_key)
                    if "iv_index" in parsed:
                        iv_index = int(parsed["iv_index"])
                    if "unicast_address" in parsed:
                        uni_addr = int(parsed["unicast_address"])
                    if "devices" in parsed:
                        devices = list(parsed["devices"])
                    if "mibeacon" in parsed:
                        mb_devices = list(parsed["mibeacon"])
                    if "proxies" in parsed:
                        proxies = _merge_proxy_lists(parsed["proxies"], proxies)

                if not net_key and not app_key:
                    gen = generate_local_mesh_keys()
                    net_key = gen["net_key"]
                    app_key = gen["app_key"]
                else:
                    net_key = _parse_hex32(net_key)
                    app_key = _parse_hex32(app_key)

                return self.async_create_entry(
                    title="ESPHome Xiaomi BLE Mesh",
                    data={
                        CONF_NET_KEY: net_key,
                        CONF_APP_KEY: app_key,
                        CONF_IV_INDEX: iv_index,
                        CONF_UNICAST_ADDRESS: uni_addr,
                        CONF_DEVICES: devices,
                        CONF_MIBEACON_DEVICES: mb_devices,
                        CONF_PROXIES: proxies,
                        CONF_AUTO_DISCOVER: auto_discover,
                    },
                )
            except MiCloudError as exc:
                _LOGGER.warning("Mi Cloud QR start failed (%s): %s", self._qr_region, exc)
                errors["base"] = "cloud_sync_failed"
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_keys"

        schema = vol.Schema(
            {
                vol.Optional("qr_cloud_sync", default=False): bool,
                vol.Optional("cloud_region", default="cn"): vol.In(list(CLOUD_REGIONS)),
                vol.Optional(CONF_NET_KEY, default=""): str,
                vol.Optional(CONF_APP_KEY, default=""): str,
                vol.Optional(CONF_IV_INDEX, default=0): int,
                vol.Optional(CONF_UNICAST_ADDRESS, default="1"): str,
                vol.Optional("esphome_proxy", default=""): str,
                vol.Optional("noise_psk", default=""): str,
                vol.Optional(CONF_AUTO_DISCOVER, default=True): bool,
                vol.Optional(CONF_IMPORT_JSON, default=""): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_cloud_qr(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        detail = ""
        sess = _QR_MANAGER.get_session(self._qr_flow_id) if self._qr_flow_id else None

        if user_input is not None:
            if user_input.get("rescan") or sess is None:
                was_expired = not user_input.get("rescan") and sess is None
                sess, start_err = await _try_start_qr_session(self.hass, self._qr_region)
                if sess is not None:
                    self._qr_flow_id = sess.flow_id
                    if was_expired:
                        errors["base"] = "qr_expired"
                else:
                    errors["base"] = "cloud_sync_failed"
                    detail = start_err
            else:
                res = await _run_blocking(self.hass, _QR_MANAGER.poll_and_extract, self._qr_flow_id, poll_timeout=8.0)
                state = str(res.get("state") or "")
                if state == "done":
                    parsed = _parse_bundle_dict(res["bundle"])
                    nk = str(parsed.get("net_key") or "")
                    ak = str(parsed.get("app_key") or "")
                    if not (nk and ak):
                        gen = generate_local_mesh_keys()
                        nk = gen["net_key"]
                        ak = gen["app_key"]
                    proxies = _merge_proxy_lists(parsed.get("proxies", []), self._pending_proxies)
                    return self.async_create_entry(
                        title="ESPHome Xiaomi BLE Mesh",
                        data={
                            CONF_NET_KEY: nk,
                            CONF_APP_KEY: ak,
                            CONF_IV_INDEX: int(parsed.get("iv_index", 0)),
                            CONF_UNICAST_ADDRESS: int(parsed.get("unicast_address", 0x7E88)),
                            CONF_DEVICES: list(parsed.get("devices", [])),
                            CONF_MIBEACON_DEVICES: list(parsed.get("mibeacon", [])),
                            CONF_PROXIES: proxies,
                            CONF_AUTO_DISCOVER: self._pending_auto_discover,
                        },
                    )
                if state == "pending":
                    errors["base"] = "qr_pending"
                    detail = str(res.get("warning") or "")
                else:
                    err_msg = str(res.get("error") or "")
                    if err_msg:
                        _LOGGER.warning("Mi Cloud QR sync %s (%s): %s", state, self._qr_region, err_msg)
                        detail = err_msg
                    errors["base"] = "qr_expired" if state == "expired" else "cloud_sync_failed"
                    sess, start_err = await _try_start_qr_session(self.hass, self._qr_region)
                    if sess is not None:
                        self._qr_flow_id = sess.flow_id
                    else:
                        if state == "expired":
                            errors["base"] = "cloud_sync_failed"
                        if not detail:
                            detail = start_err

        placeholders = _qr_description_placeholders(sess, region=self._qr_region, detail=detail)
        schema = vol.Schema({vol.Optional("rescan", default=False): bool})
        return self.async_show_form(
            step_id="cloud_qr",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        return EspHomeXiaomiMeshOptionsFlow(config_entry)


class EspHomeXiaomiMeshOptionsFlow(config_entries.OptionsFlow):
    """Menu-based OptionsFlow to add/remove/provision Mesh devices, MiBeacon sensors & keys."""

    def __init__(self, config_entry: config_entries.ConfigEntry | None = None) -> None:
        self._entry = config_entry
        self._qr_flow_id: str = ""
        self._qr_region: str = "cn"

    @property
    def _active_entry(self) -> config_entries.ConfigEntry:
        return self._entry if self._entry is not None else self.config_entry

    def _coordinator(self):
        return self.hass.data.get(DOMAIN, {}).get(self._active_entry.entry_id)

    def _current(self) -> dict[str, Any]:
        entry = self._active_entry
        merged = {**entry.data, **entry.options}
        merged.pop(CONF_SEQ, None)
        return merged

    def _remove_device_registry_entry(self, ident: str) -> None:
        dev_reg = dr.async_get(self.hass)
        dev_entry = dev_reg.async_get_device(identifiers={(DOMAIN, ident)})
        if dev_entry is not None:
            dev_reg.async_remove_device(dev_entry.id)

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "cloud_qr_sync",
                "add_mesh_device",
                "provision_sig_device",
                "remove_mesh_device",
                "manage_proxies",
                "add_mibeacon",
                "remove_mibeacon",
                "rotate_controller_address",
                "update_keys",
            ],
        )

    async def async_step_cloud_qr_sync(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        detail = ""
        cur = self._current()
        coord = self._coordinator()
        sess = _QR_MANAGER.get_session(self._qr_flow_id) if self._qr_flow_id else None

        if user_input is None:
            if sess is None:
                sess, start_err = await _try_start_qr_session(self.hass, self._qr_region)
                if sess is not None:
                    self._qr_flow_id = sess.flow_id
                else:
                    errors["base"] = "cloud_sync_failed"
                    detail = start_err
        else:
            req_region = str(user_input.get("cloud_region") or self._qr_region).strip().lower()
            if req_region not in CLOUD_REGIONS:
                req_region = self._qr_region
            if user_input.get("rescan") or req_region != self._qr_region or sess is None:
                was_expired = not user_input.get("rescan") and req_region == self._qr_region and sess is None
                self._qr_region = req_region
                sess, start_err = await _try_start_qr_session(self.hass, self._qr_region)
                if sess is not None:
                    self._qr_flow_id = sess.flow_id
                    if was_expired:
                        errors["base"] = "qr_expired"
                else:
                    errors["base"] = "cloud_sync_failed"
                    detail = start_err
            else:
                res = await _run_blocking(self.hass, _QR_MANAGER.poll_and_extract, self._qr_flow_id, poll_timeout=8.0)
                state = str(res.get("state") or "")
                if state == "done":
                    parsed = _parse_bundle_dict(res["bundle"])
                    updated = _merge_parsed_bundle(cur, parsed)
                    if coord is not None:
                        for d in updated.get(CONF_DEVICES, []):
                            if isinstance(d, dict) and d.get("did"):
                                coord.suppressed_dids.discard(str(d["did"]))
                    return self.async_create_entry(title="", data=updated)
                if state == "pending":
                    errors["base"] = "qr_pending"
                    detail = str(res.get("warning") or "")
                else:
                    err_msg = str(res.get("error") or "")
                    if err_msg:
                        _LOGGER.warning("Mi Cloud QR options sync %s (%s): %s", state, self._qr_region, err_msg)
                        detail = err_msg
                    errors["base"] = "qr_expired" if state == "expired" else "cloud_sync_failed"
                    sess, start_err = await _try_start_qr_session(self.hass, self._qr_region)
                    if sess is not None:
                        self._qr_flow_id = sess.flow_id
                    else:
                        if state == "expired":
                            errors["base"] = "cloud_sync_failed"
                        if not detail:
                            detail = start_err

        placeholders = _qr_description_placeholders(sess, region=self._qr_region, detail=detail)
        schema = vol.Schema(
            {
                vol.Optional("cloud_region", default=self._qr_region): vol.In(list(CLOUD_REGIONS)),
                vol.Optional("rescan", default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="cloud_qr_sync",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_add_mesh_device(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        coord = self._coordinator()
        discovered = coord.discovered_unsaved_devices if coord is not None else []
        disc_text = (
            ", ".join(
                f"{d.mac + ' / ' if d.mac else ''}0x{d.pri_address:04X} ({d.category})"
                for d in discovered[:8]
            )
            if discovered
            else "暂无（按一下实体开关或在米家操作一次即可自动发现）"
        )
        suggested_mac = discovered[0].mac if (discovered and discovered[0].mac) else ""
        suggested_addr = f"0x{discovered[0].pri_address:04X}" if discovered else ""
        disc_by_did = {d.did: d for d in discovered}
        disc_choices = {"": "手动填写 / 新建"}
        for d in discovered[:12]:
            disc_choices[d.did] = (
                f"{d.name} ({d.mac + ' / ' if d.mac else ''}0x{d.pri_address:04X} · {d.category})"
            )

        if user_input is not None:
            try:
                picked_did = str(user_input.get("pick_discovered") or "").strip()
                picked = disc_by_did.get(picked_did)
                name = str(user_input.get("device_name") or "").strip()
                mac_raw = str(user_input.get("mac") or "").strip()
                model_raw = str(user_input.get("model") or "").strip()[:64]
                addr_str = str(user_input.get("pri_address") or "").strip()
                cat = str(user_input.get("category") or "switch").strip().lower()
                proto = str(user_input.get("proto") or "auto").strip().lower()
                ele_num = max(1, min(16, int(user_input.get("ele_num") or 1)))
                if picked is not None:
                    if not name:
                        name = picked.name or picked.did
                    if (not mac_raw or mac_raw == suggested_mac) and picked.mac:
                        mac_raw = picked.mac
                    if (not addr_str or addr_str == suggested_addr) and picked.pri_address > 0:
                        addr_str = f"0x{picked.pri_address:04X}"
                    if cat == "switch" and picked.category != "switch":
                        cat = picked.category
                    if ele_num == 1 and picked.ele_num > 1:
                        ele_num = picked.ele_num
                if not name:
                    raise ValueError("missing name")
                mac = _normalize_mac(mac_raw) if mac_raw else ""
                pri = _parse_unicast(addr_str) if addr_str else 0
                if pri == 0 and not mac:
                    raise ValueError("need mac or pri_address")

                existing_list = [d for d in cur.get(CONF_DEVICES, []) if isinstance(d, dict)]
                existing = None
                if picked is not None:
                    existing = next((d for d in existing_list if str(d.get("did") or "") == picked.did), None)
                if existing is None and mac:
                    existing = next((d for d in existing_list if str(d.get("mac") or "").upper() == mac), None)
                if existing is None and pri > 0:
                    existing = next((d for d in existing_list if int(d.get("pri_address") or 0) == pri), None)

                did = (
                    picked.did
                    if picked is not None
                    else (
                        str(existing["did"])
                        if (existing is not None and existing.get("did"))
                        else (f"mesh_{pri:04x}" if pri > 0 else f"mesh_{mac.replace(':', '').lower()}")
                    )
                )
                if pri == 0 and existing is not None and int(existing.get("pri_address") or 0) > 0:
                    pri = int(existing["pri_address"])
                if coord is not None:
                    coord.suppressed_dids.discard(did)

                exclude_dids = {did}
                if existing is not None and existing.get("did"):
                    exclude_dids.add(str(existing["did"]))

                if pri > 0 and _has_addr_conflict(cur, pri, ele_num, exclude_dids=exclude_dids):
                    errors["base"] = "address_conflict"
                else:
                    devices = [
                        d
                        for d in existing_list
                        if d.get("did") not in exclude_dids
                        and (not mac or str(d.get("mac") or "").upper() != mac)
                    ]
                    devices.append(
                        {
                            "did": did,
                            "name": name,
                            "mac": mac or (str(existing.get("mac") or "").upper() if existing else ""),
                            "model": model_raw or (str(existing.get("model") or "").strip()[:64] if existing else ""),
                            "urn": str(existing.get("urn") or "").strip()[:128] if existing else "",
                            "pri_address": pri,
                            "category": cat if cat in _VALID_CATEGORIES else "switch",
                            "ele_num": ele_num,
                            "proto": proto if proto in _VALID_PROTOS else "auto",
                            "dev_key": str(existing.get("dev_key") or "").strip().lower() if existing else "",
                        }
                    )
                    return self.async_create_entry(title="", data={**cur, CONF_DEVICES: devices})
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_device"

        fields: dict[Any, Any] = {}
        if len(disc_choices) > 1:
            fields[vol.Optional("pick_discovered", default="")] = vol.In(disc_choices)
        fields.update(
            {
                vol.Required("device_name", default=""): str,
                vol.Optional("mac", default=suggested_mac): str,
                vol.Optional("model", default=""): str,
                vol.Optional("category", default="switch"): vol.In(list(_VALID_CATEGORIES)),
                vol.Optional("ele_num", default=1): int,
                vol.Optional("pri_address", default=suggested_addr): str,
                vol.Optional("proto", default="auto"): vol.In(list(_VALID_PROTOS)),
            }
        )
        schema = vol.Schema(fields)
        return self.async_show_form(
            step_id="add_mesh_device",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "suggested_addr": suggested_addr or f"0x{_next_free_addr(cur):04X}",
                "discovered": disc_text,
            },
        )

    async def async_step_provision_sig_device(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        coord = self._coordinator()
        if coord is not None:
            coord._refresh_bt_discovered(include_raw=False)
        nearby = list(coord.all_nearby_unprov_sig.values()) if coord is not None else []
        nearby_xiaomi = list(coord.all_nearby_unprov_xiaomi.values()) if coord is not None else []
        nearby_text = (
            ", ".join(f"{u['mac']} ({u['rssi']}dBm)" for u in nearby[:6])
            if nearby
            else "暂未扫描到 0x1827 标准 SIG Mesh 待配网设备"
        )
        nearby_xiaomi_text = (
            ", ".join(
                f"{u['mac']} (PDID {u.get('pdid', 0)}, {u.get('rssi', -75)}dBm)"
                for u in nearby_xiaomi[:6]
            )
            if nearby_xiaomi
            else "暂未扫描到（全新领普/小米原厂 Mesh 开关处于待配网时会显示在此处）"
        )
        default_mac = nearby[0]["mac"] if nearby else ""
        default_addr = f"0x{_next_free_addr(cur):04X}"

        form_mac = str(user_input.get("mac") or "").strip() if user_input is not None else default_mac
        form_name = str(user_input.get("device_name") or "").strip() if user_input is not None else ""
        form_addr = str(user_input.get("pri_address") or default_addr).strip() if user_input is not None else default_addr
        form_cat = str(user_input.get("category") or "switch").strip() if user_input is not None else "switch"
        if form_cat not in _VALID_CATEGORIES:
            form_cat = "switch"

        if user_input is not None:
            if coord is None:
                errors["base"] = "provision_failed"
            else:
                try:
                    mac = _normalize_mac(str(user_input.get("mac") or ""))
                    name = str(user_input.get("device_name") or "").strip()
                    pri = _parse_unicast(str(user_input.get("pri_address") or default_addr))
                    cat = str(user_input.get("category") or "switch").strip()
                    if mac in coord.all_nearby_unprov_xiaomi and mac not in coord.all_nearby_unprov_sig:
                        errors["base"] = "xiaomi_unprov_not_sig"
                    elif _has_addr_conflict(cur, pri, 1):
                        errors["base"] = "address_conflict"
                    else:
                        res = await coord.async_provision_sig_device(mac, pri_address=pri, category=cat)
                        did = f"mesh_{res['pri_address']:04x}"
                        devices = [d for d in cur.get(CONF_DEVICES, []) if isinstance(d, dict) and d.get("did") != did]
                        devices.append(
                            {
                                "did": did,
                                "name": name or f"SIG Mesh 0x{res['pri_address']:04X}",
                                "mac": mac,
                                "pri_address": res["pri_address"],
                                "ele_num": res["ele_num"],
                                "category": res["category"],
                                "proto": "auto",
                                "dev_key": res["dev_key"],
                            }
                        )
                        return self.async_create_entry(title="", data={**cur, CONF_DEVICES: devices})
                except Exception:  # noqa: BLE001
                    errors["base"] = "provision_failed"

        schema = vol.Schema(
            {
                vol.Required("mac", default=form_mac): str,
                vol.Optional("device_name", default=form_name): str,
                vol.Required("pri_address", default=form_addr): str,
                vol.Optional("category", default=form_cat): vol.In(list(_VALID_CATEGORIES)),
            }
        )
        return self.async_show_form(
            step_id="provision_sig_device",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "nearby_sig": nearby_text,
                "nearby_xiaomi": nearby_xiaomi_text,
                "suggested_addr": default_addr,
            },
        )

    async def async_step_remove_mesh_device(self, user_input: dict[str, Any] | None = None):
        cur = self._current()
        coord = self._coordinator()
        devices = [d for d in cur.get(CONF_DEVICES, []) if isinstance(d, dict) and d.get("did")]
        choices = {}
        for d in devices:
            did_s = str(d["did"])
            label_id = d.get("mac") or f"0x{int(d.get('pri_address', 0)):04X}"
            choices[did_s] = f"{d.get('name') or did_s} ({label_id})"
        if coord is not None:
            for dev in coord.mesh.devices_by_did.values():
                if dev.did not in choices and coord.is_device_exposed(dev):
                    label_id = dev.mac or f"0x{dev.pri_address:04X}"
                    choices[dev.did] = f"{dev.name or dev.did} ({label_id})"
        if not choices:
            return self.async_abort(reason="no_devices")
        if user_input is not None:
            target = str(user_input.get("did") or "")
            kept = [d for d in devices if str(d.get("did")) != target]
            if coord is not None and target:
                await coord.async_remove_device_identifiers({target})
            self._remove_device_registry_entry(target)
            return self.async_create_entry(title="", data={**cur, CONF_DEVICES: kept})

        schema = vol.Schema({vol.Required("did"): vol.In(choices)})
        return self.async_show_form(step_id="remove_mesh_device", data_schema=schema)

    async def async_step_manage_proxies(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        proxies = [dict(p) for p in cur.get(CONF_PROXIES, []) if isinstance(p, dict) and p.get("host")]
        try:
            mdns_found = await self.hass.async_add_executor_job(discover_esphome_mdns, 1.5)
        except Exception:  # noqa: BLE001
            mdns_found = []

        if user_input is not None:
            try:
                auto_discover = bool(user_input.get(CONF_AUTO_DISCOVER, True))
                rm_key = str(user_input.get("remove_proxy") or "").strip()
                if rm_key:
                    proxies = [
                        p
                        for p in proxies
                        if f"{str(p.get('host') or '').lower()}:{int(p.get('port') or 6053)}" != rm_key
                    ]
                proxy_raw = str(user_input.get("esphome_proxy") or "").strip()
                noise_psk = str(user_input.get("noise_psk") or "").strip()
                if proxy_raw:
                    host, port = _parse_proxy_host_port(proxy_raw)
                    proxies = _merge_proxy_lists(
                        proxies,
                        [{"host": host, "port": port, "noise_psk": noise_psk, "name": host, "enabled": True}],
                    )
                return self.async_create_entry(
                    title="",
                    data={**cur, CONF_PROXIES: proxies, CONF_AUTO_DISCOVER: auto_discover},
                )
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_proxy"

        cur_text = (
            ", ".join(f"{p['host']}:{int(p.get('port') or 6053)}" for p in proxies)
            if proxies
            else "无手动指定（将自动复用 HA 蓝牙代理或局域网 mDNS 发现）"
        )
        mdns_text = (
            ", ".join(f"{d.name} ({d.host}:{d.port})" for d in mdns_found[:8])
            if mdns_found
            else "暂未扫描到（可手动填写 ESPHome 设备 IP）"
        )
        suggested_proxy = f"{mdns_found[0].host}:{mdns_found[0].port}" if (not proxies and mdns_found) else ""

        fields: dict[Any, Any] = {
            vol.Optional(CONF_AUTO_DISCOVER, default=bool(cur.get(CONF_AUTO_DISCOVER, True))): bool,
            vol.Optional("esphome_proxy", default=suggested_proxy): str,
            vol.Optional("noise_psk", default=""): str,
        }
        if proxies:
            rm_choices = {"": "不删除"}
            for p in proxies:
                k = f"{str(p['host']).lower()}:{int(p.get('port') or 6053)}"
                rm_choices[k] = f"{p.get('name') or p['host']} ({k})"
            fields[vol.Optional("remove_proxy", default="")] = vol.In(rm_choices)

        return self.async_show_form(
            step_id="manage_proxies",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"configured_proxies": cur_text, "mdns_proxies": mdns_text},
        )

    async def async_step_add_mibeacon(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        coord = self._coordinator()
        nearby = list(coord.all_nearby_mibeacon.values()) if coord is not None else []
        nearby_text = (
            ", ".join(f"{b['mac']} (PDID {b['pdid']})" for b in nearby[:8])
            if nearby
            else "暂未扫描到 MiBeacon 传感器"
        )

        if user_input is not None:
            try:
                mac = _normalize_mac(str(user_input.get("mac") or ""))
                existing_list = [d for d in cur.get(CONF_MIBEACON_DEVICES, []) if isinstance(d, dict)]
                existing = next((d for d in existing_list if str(d.get("mac") or "").upper() == mac), None)
                name = (
                    str(user_input.get("device_name") or "").strip()
                    or (str(existing.get("name") or "") if existing else "")
                    or f"MiBeacon {mac[-5:]}"
                )
                bkey = str(user_input.get("beaconkey") or "").strip().lower()
                if bkey and not _HEX24_OR_32_RE.fullmatch(bkey):
                    raise ValueError("invalid beaconkey")
                if not bkey and existing is not None:
                    bkey = str(existing.get("beaconkey") or "").strip().lower()
                mb_list = [d for d in existing_list if str(d.get("mac") or "").upper() != mac]
                mb_list.append(
                    {
                        "mac": mac,
                        "did": f"ble_{mac.replace(':', '').lower()}",
                        "name": name,
                        "beaconkey": bkey,
                    }
                )
                return self.async_create_entry(title="", data={**cur, CONF_MIBEACON_DEVICES: mb_list})
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_mibeacon"

        schema = vol.Schema(
            {
                vol.Required("mac", default=nearby[0]["mac"] if nearby else ""): str,
                vol.Optional("device_name", default=""): str,
                vol.Optional("beaconkey", default=""): str,
            }
        )
        return self.async_show_form(
            step_id="add_mibeacon",
            data_schema=schema,
            errors=errors,
            description_placeholders={"nearby_mibeacon": nearby_text},
        )

    async def async_step_remove_mibeacon(self, user_input: dict[str, Any] | None = None):
        cur = self._current()
        devices = [d for d in cur.get(CONF_MIBEACON_DEVICES, []) if isinstance(d, dict) and d.get("mac")]
        if not devices:
            return self.async_abort(reason="no_mibeacon")
        choices = {
            str(d["mac"]).upper(): f"{d.get('name') or d['mac']} ({str(d['mac']).upper()})"
            for d in devices
        }
        if user_input is not None:
            target = str(user_input.get("mac") or "").upper()
            kept = [d for d in devices if str(d.get("mac") or "").upper() != target]
            coord = self._coordinator()
            ident = f"ble_{target.replace(':', '').lower()}"
            if coord is not None and target:
                await coord.async_remove_device_identifiers({ident})
            self._remove_device_registry_entry(ident)
            return self.async_create_entry(title="", data={**cur, CONF_MIBEACON_DEVICES: kept})

        schema = vol.Schema({vol.Required("mac"): vol.In(choices)})
        return self.async_show_form(step_id="remove_mibeacon", data_schema=schema)

    async def async_step_rotate_controller_address(self, user_input: dict[str, Any] | None = None):
        cur = self._current()
        coord = self._coordinator()
        extra_used = set(coord.mesh.addr_to_dev.keys()) if coord is not None else set()
        cur_addr = int(cur.get(CONF_UNICAST_ADDRESS, 1))
        suggested = _pick_rotated_controller_addr(cur, extra_used=extra_used)
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                chosen = _parse_unicast(user_input.get(CONF_UNICAST_ADDRESS, f"0x{suggested:04X}"))
                if any(
                    isinstance(d, dict)
                    and int(d.get("pri_address") or 0) > 0
                    and int(d["pri_address"]) <= chosen <= int(d["pri_address"]) + max(1, int(d.get("ele_num") or 1)) - 1
                    for d in cur.get(CONF_DEVICES, [])
                ):
                    errors["base"] = "address_conflict"
                else:
                    return self.async_create_entry(title="", data={**cur, CONF_UNICAST_ADDRESS: chosen})
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_keys"

        schema = vol.Schema({vol.Required(CONF_UNICAST_ADDRESS, default=f"0x{suggested:04X}"): str})
        return self.async_show_form(
            step_id="rotate_controller_address",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "current_addr": f"0x{cur_addr:04X}",
                "suggested_addr": f"0x{suggested:04X}",
            },
        )

    async def async_step_update_keys(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        cur = self._current()
        if user_input is not None:
            try:
                raw_json = str(user_input.get(CONF_IMPORT_JSON) or "").strip()
                nk = str(user_input.get(CONF_NET_KEY) or "").strip()
                ak = str(user_input.get(CONF_APP_KEY) or "").strip()
                iv = max(0, int(user_input.get(CONF_IV_INDEX, cur.get(CONF_IV_INDEX, 0))))
                uni = _parse_unicast(user_input.get(CONF_UNICAST_ADDRESS, _fmt_unicast(int(cur.get(CONF_UNICAST_ADDRESS, 1)))))
                updated = dict(cur)

                if raw_json:
                    parsed = _parse_json_bundle(raw_json)
                    updated = _merge_parsed_bundle(updated, parsed)
                else:
                    if nk:
                        updated[CONF_NET_KEY] = _parse_hex32(nk)
                    if ak:
                        updated[CONF_APP_KEY] = _parse_hex32(ak)
                    updated[CONF_IV_INDEX] = iv
                    updated[CONF_UNICAST_ADDRESS] = uni
                return self.async_create_entry(title="", data=updated)
            except Exception:  # noqa: BLE001
                errors["base"] = "invalid_keys"

        schema = vol.Schema(
            {
                vol.Optional(CONF_NET_KEY, default=""): str,
                vol.Optional(CONF_APP_KEY, default=""): str,
                vol.Optional(CONF_IV_INDEX, default=int(cur.get(CONF_IV_INDEX, 0))): int,
                vol.Optional(CONF_UNICAST_ADDRESS, default=_fmt_unicast(int(cur.get(CONF_UNICAST_ADDRESS, 1)))): str,
                vol.Optional(CONF_IMPORT_JSON, default=""): str,
            }
        )
        return self.async_show_form(step_id="update_keys", data_schema=schema, errors=errors)
