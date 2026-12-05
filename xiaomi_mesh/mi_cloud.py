"""Zero-dependency Mi Home (Xiaomi Cloud) QR login & BLE Mesh/MiBeacon key extractor.

Lets users who paired brand-new Xiaomi / Linptech BLE Mesh switches using ONLY
their phone's Bluetooth in the Mi Home app (with ZERO Xiaomi hardware gateway)
log in once by scanning a QR code in Mi Home and extract:
  - Family Mesh `NetKey`, `AppKey`, and `IV Index` (`/v2/blemesh/ctl_info`)
  - All Mesh child devices, BLE MACs, element counts & categories
    (`/home/device_list`, `/v2/blemesh/query_dev`, `/v2/blemesh/query_model`)
  - MiBeacon (`0xFE95`) `BeaconKey` / `Bindkey` (`/v2/device/blt_get_beaconkey`)

Security invariants:
  - Uses Python stdlib only (`urllib`, `http.cookiejar`, `hashlib`, `base64`, `json`).
  - `ssecurity`, `service_token`, and extracted keys are NEVER written to disk or logged
    by this module; session secrets are wiped from RAM as soon as extraction finishes.
  - Endpoints are injectable via `CloudRegionEndpoints` for offline loopback testing.
"""
from __future__ import annotations

import base64
import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import socket
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

CLOUD_REGIONS: tuple[str, ...] = ("cn", "de", "us", "ru", "sg", "in", "tw")
SID = "xiaomiio"
STS_CALLBACK = "https://sts.api.io.mi.com/sts"
_ACCOUNT_BASE = "https://account.xiaomi.com"
_JSON_PREFIX = "&&&START&&&"
_UA_ALPHABET = string.ascii_uppercase
_RC4_DROP = 1024
_MAX_QR_BYTES = 256 * 1024
_MAX_RESP_BYTES = 2 * 1024 * 1024
_MAX_DEVICES_DETAIL = 64

_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_HEX24_OR_32_RE = re.compile(r"^[0-9a-fA-F]{24}$|^[0-9a-fA-F]{32}$")
_MESH_URN_RE = re.compile(r":0000[cC]8[0-9a-fA-F]{2}$")
_SPLIT_DID_RE = re.compile(r"^(.+)\.s(\d+)$")
_MESH_MODEL_PREFIXES = (
    "lemesh.",
    "linp.switch.",
    "linp.sensor_occupy.",
    "yeelink.light.ml",
    "yeelink.light.mbulb",
    "isa.light.",
    "ptx.switch.",
    "zimi.switch.",
)


class MiCloudError(Exception):
    """Raised on Mi Cloud HTTP, auth, or extraction failure."""

    def __init__(self, message: str, *, code: int | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class CloudRegionEndpoints:
    region: str
    account_base: str
    api_base: str

    @classmethod
    def for_region(
        cls,
        region: str,
        *,
        account_base: str | None = None,
        api_base: str | None = None,
    ) -> "CloudRegionEndpoints":
        r = (region or "cn").strip().lower()
        if r not in CLOUD_REGIONS:
            raise MiCloudError(f"不支持的区域 {region!r}，可选: {', '.join(CLOUD_REGIONS)}")
        default_api = "https://api.io.mi.com/app" if r == "cn" else f"https://{r}.api.io.mi.com/app"
        return cls(
            region=r,
            account_base=(account_base or _ACCOUNT_BASE).rstrip("/"),
            api_base=(api_base or default_api).rstrip("/"),
        )


def _norm_mac(mac: Any) -> str:
    raw = str(mac or "").strip()
    if not raw:
        return ""
    clean = re.sub(r"[:\-\.\s]", "", raw).upper()
    if not re.fullmatch(r"[0-9A-F]{12}", clean):
        return ""
    return ":".join(clean[i : i + 2] for i in range(0, 12, 2))


def _parse_hex_key(raw: Any, pat: re.Pattern[str]) -> str:
    s = str(raw or "").strip().lower()
    return s if pat.fullmatch(s) else ""


def _parse_iv_index(raw: Any) -> int:
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        return max(0, min(0xFFFFFFFF, raw))
    s = str(raw).strip()
    if not s:
        return 0
    val = int(s, 16) if (s.lower().startswith("0x") or (len(s) == 8 and all(c in "0123456789abcdefABCDEF" for c in s))) else int(s, 10)
    return max(0, min(0xFFFFFFFF, val))


def _parse_unicast(raw: Any) -> int:
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip().lower()
        if not s:
            return 0
        val = int(s, 16) if s.startswith("0x") else int(s, 10)
    else:
        return 0
    return val if 1 <= val <= 0x7FFF else 0


# ---------------------------------------------------------------------------
# Pure-Python RC4 signing & decryption for api.io.mi.com/app
# ---------------------------------------------------------------------------


class RC4:
    """Standard RC4 cipher compatible with Xiaomi MiOT `ENCRYPT-RC4` transport."""

    def __init__(self, key: bytes) -> None:
        if not key:
            raise ValueError("empty RC4 key")
        s = list(range(256))
        j = 0
        klen = len(key)
        for i in range(256):
            j = (j + s[i] + key[i % klen]) & 0xFF
            s[i], s[j] = s[j], s[i]
        self._s = s
        self._i = 0
        self._j = 0

    def crypt(self, data: bytes) -> bytes:
        s = self._s
        i = self._i
        j = self._j
        out = bytearray(len(data))
        for n, b in enumerate(data):
            i = (i + 1) & 0xFF
            j = (j + s[i]) & 0xFF
            s[i], s[j] = s[j], s[i]
            out[n] = b ^ s[(s[i] + s[j]) & 0xFF]
        self._i = i
        self._j = j
        return bytes(out)


def _rc4_stream(signed_nonce: str) -> RC4:
    r = RC4(base64.b64decode(signed_nonce))
    r.crypt(bytes(_RC4_DROP))
    return r


def make_nonce(now: float | None = None, rand: Callable[[int], bytes] = os.urandom) -> str:
    minutes = int((time.time() if now is None else now) // 60)
    return base64.b64encode(rand(8) + minutes.to_bytes(4, "big")).decode("ascii")


def sign_nonce(ssecurity: str, nonce: str) -> str:
    h = hashlib.sha256(base64.b64decode(ssecurity) + base64.b64decode(nonce)).digest()
    return base64.b64encode(h).decode("ascii")


def signature(method: str, path: str, signed_nonce: str, params: dict[str, str]) -> str:
    parts = [method.upper(), path]
    parts.extend(f"{k}={v}" for k, v in params.items())
    parts.append(signed_nonce)
    return base64.b64encode(hashlib.sha1("&".join(parts).encode("utf-8")).digest()).decode("ascii")


def encrypt_params(
    method: str,
    path: str,
    ssecurity: str,
    nonce: str,
    params: dict[str, str],
) -> tuple[dict[str, str], str]:
    """Sign and RC4-encrypt query/body params for `api.io.mi.com/app`."""
    sn = sign_nonce(ssecurity, nonce)
    p = dict(params)
    p["rc4_hash__"] = signature(method, path, sn, p)
    enc = {k: base64.b64encode(_rc4_stream(sn).crypt(v.encode("utf-8"))).decode("ascii") for k, v in p.items()}
    enc["signature"] = signature(method, path, sn, enc)
    enc["ssecurity"] = ssecurity
    enc["_nonce"] = nonce
    return enc, sn


def decrypt_response(signed_nonce: str, raw_b64: bytes) -> Any:
    """Decrypt base64 RC4 response payload from `api.io.mi.com/app`."""
    raw = raw_b64.strip()
    if raw.startswith(b"{"):
        return json.loads(raw.decode("utf-8"))
    plain = _rc4_stream(signed_nonce).crypt(base64.b64decode(raw))
    text = plain.decode("utf-8")
    if text.startswith(_JSON_PREFIX):
        text = text[len(_JSON_PREFIX) :]
    return json.loads(text)


def _strip_start_prefix(text: str) -> dict[str, Any]:
    s = text.strip()
    if s.startswith(_JSON_PREFIX):
        s = s[len(_JSON_PREFIX) :]
    data = json.loads(s)
    if not isinstance(data, dict):
        raise MiCloudError("小米账号服务返回了非预期 JSON 格式")
    return data


def _is_timeout_exc(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, (TimeoutError, socket.timeout)):
        return True
    return False


# ---------------------------------------------------------------------------
# Device classification & heuristics (BLE Mesh vs MiBeacon)
# ---------------------------------------------------------------------------


def _infer_mesh_category(model: str, urn: str) -> str:
    ml = model.lower()
    ul = urn.lower()
    if "sensor" in ml or "occupy" in ml or "magnet" in ml or "motion" in ml or ":sensor" in ul:
        return "sensor"
    if "curtain" in ml or ":curtain" in ul:
        return "curtain"
    if "plug" in ml or "socket" in ml or "outlet" in ml or ":outlet" in ul:
        return "plug"
    if "light" in ml or "lamp" in ml or "bulb" in ml or "ceiling" in ml or "downlight" in ml or ":light" in ul:
        if "mono" in ml or "dimmer" in ml or "spot" in ml:
            return "light"
        return "cct_light"
    return "switch"


def _infer_ele_num(model: str, split_count: int = 0, model_ele_count: int = 0) -> int:
    if split_count >= 2:
        return min(16, split_count)
    if model_ele_count >= 1:
        return min(16, model_ele_count)
    ml = model.lower()
    if any(tok in ml for tok in ("sw3", "db3", "kg03", "3key", "3gang", ".v3.")):
        return 3
    if any(tok in ml for tok in ("sw2", "db2", "kg02", "2key", "2gang", ".v2.")):
        return 2
    return 1


def _is_mesh_device(row: dict[str, Any]) -> bool:
    did = str(row.get("did") or "").strip()
    if not did or did.startswith(("blt.", "miwifi.", "lumi.")):
        return False
    pid = str(row.get("pid") or "").strip()
    if pid in ("16", "17"):
        return True
    urn = str(row.get("spec_type") or row.get("urn") or "")
    if urn and _MESH_URN_RE.search(urn):
        return True
    ip = str(row.get("localip") or row.get("local_ip") or "").strip()
    if pid == "8" and not ip:
        return True
    model_low = str(row.get("model") or "").strip().lower()
    if model_low and pid != "3" and not ip and model_low.startswith(_MESH_MODEL_PREFIXES):
        return True
    return False


def _is_mibeacon_device(row: dict[str, Any]) -> bool:
    did = str(row.get("did") or "").strip()
    pid = str(row.get("pid") or "").strip()
    return did.startswith("blt.") or pid == "6"


# ---------------------------------------------------------------------------
# Authenticated Cloud API + QR Login Session Manager
# ---------------------------------------------------------------------------


@dataclass
class MiCloudQrSession:
    """In-memory QR login flow (tokens stay strictly in RAM until cleared)."""

    flow_id: str
    region: str
    endpoints: CloudRegionEndpoints
    user_agent: str
    qr_image_url: str
    qr_data_uri: str
    login_url: str
    lp: str
    deadline: float
    done_result: dict[str, Any] | None = field(default=None, repr=False)
    last_error: str = ""


class MiCloudQrManager:
    """Thread-safe manager for zero-gateway Mi Home QR key extraction flows."""

    def __init__(self, *, ttl_s: float = 300.0, max_flows: int = 8) -> None:
        self._ttl_s = ttl_s
        self._max_flows = max_flows
        self._lock = threading.Lock()
        self._flows: dict[str, MiCloudQrSession] = {}

    def _gc_locked(self, now: float) -> None:
        for fid in [k for k, v in self._flows.items() if now >= v.deadline]:
            self._flows.pop(fid, None)
        while len(self._flows) > self._max_flows:
            oldest = min(self._flows.items(), key=lambda kv: kv[1].deadline)[0]
            self._flows.pop(oldest, None)

    def clear(self) -> None:
        with self._lock:
            self._flows.clear()

    def get_session(self, flow_id: str) -> MiCloudQrSession | None:
        now = time.monotonic()
        with self._lock:
            self._gc_locked(now)
            return self._flows.get(flow_id)

    def _http_get_bytes(self, url: str, user_agent: str, timeout: float = 10.0, max_bytes: int = _MAX_RESP_BYTES) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": user_agent})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise MiCloudError(f"HTTP {resp.status}", status=int(resp.status))
            return resp.read(max_bytes + 1)[:max_bytes]

    def start_session(
        self,
        region: str = "cn",
        *,
        account_base: str | None = None,
        api_base: str | None = None,
    ) -> MiCloudQrSession:
        """Request a fresh Mi Home QR login session (blocking network call)."""
        endpoints = CloudRegionEndpoints.for_region(region, account_base=account_base, api_base=api_base)
        client_id = "".join(_UA_ALPHABET[b % 26] for b in secrets.token_bytes(6))
        ua = f"Android-7.1.1-1.0.0-ONEPLUS A3010-136-{client_id} APP/xiaomi.smarthome APPV/62830"

        query = urllib.parse.urlencode(
            {
                "_qrsize": "240",
                "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
                "callback": STS_CALLBACK,
                "_hasLogo": "false",
                "sid": SID,
                "serviceParam": "",
                "_locale": "zh_CN",
                "_dc": str(int(time.time() * 1000)),
            }
        )
        url = f"{endpoints.account_base}/longPolling/loginUrl?{query}"
        try:
            raw = self._http_get_bytes(url, ua, timeout=12.0)
            body = _strip_start_prefix(raw.decode("utf-8"))
        except MiCloudError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise MiCloudError(f"无法获取米家登录二维码: {exc}") from exc

        if body.get("code", 0) != 0 or not body.get("lp") or not body.get("loginUrl"):
            raise MiCloudError("小米账号服务未返回有效的登录二维码", code=body.get("code"))

        qr_url = str(body.get("qr") or "")
        qr_data_uri = ""
        if qr_url.startswith("http"):
            try:
                img_bytes = self._http_get_bytes(qr_url, ua, timeout=8.0, max_bytes=_MAX_QR_BYTES)
                if img_bytes:
                    qr_data_uri = "data:image/png;base64," + base64.b64encode(img_bytes).decode("ascii")
            except Exception:  # noqa: BLE001
                qr_data_uri = ""

        sess = MiCloudQrSession(
            flow_id=secrets.token_urlsafe(12),
            region=endpoints.region,
            endpoints=endpoints,
            user_agent=ua,
            qr_image_url=qr_url,
            qr_data_uri=qr_data_uri,
            login_url=str(body["loginUrl"]),
            lp=str(body["lp"]),
            deadline=time.monotonic() + self._ttl_s,
        )
        with self._lock:
            self._gc_locked(time.monotonic())
            self._flows[sess.flow_id] = sess
        return sess

    def _finish_sts(self, location: str, ua: str, timeout: float = 10.0) -> str:
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        req = urllib.request.Request(location, headers={"User-Agent": ua})
        try:
            with opener.open(req, timeout=timeout) as resp:
                resp.read(4096)
        except urllib.error.HTTPError as exc:
            # 3xx/4xx after Set-Cookie can still populate CookieJar
            _ = exc.read(1024)
        for cookie in cj:
            if cookie.name in ("serviceToken", "yetAnotherServiceToken") and cookie.value:
                return str(cookie.value)
        raise MiCloudError("STS 登录回调未返回 serviceToken（请重新扫码确认）")

    def _api_post(
        self,
        *,
        endpoints: CloudRegionEndpoints,
        user_agent: str,
        user_id: str,
        ssecurity: str,
        service_token: str,
        path: str,
        payload: dict[str, Any],
        timeout: float = 12.0,
    ) -> Any:
        nonce = make_nonce()
        wire_params, sn = encrypt_params(
            "POST",
            path,
            ssecurity,
            nonce,
            {"data": json.dumps(payload, separators=(",", ":"), ensure_ascii=False)},
        )
        form_bytes = urllib.parse.urlencode(wire_params).encode("utf-8")
        cookie_hdr = "; ".join(
            [
                f"userId={user_id}",
                f"yetAnotherServiceToken={service_token}",
                f"serviceToken={service_token}",
                "locale=zh_CN",
                "timezone=GMT+08:00",
                "is_daylight=0",
                "dst_offset=0",
                "channel=MI_APP_STORE",
            ]
        )
        headers = {
            "User-Agent": user_agent,
            "Accept-Encoding": "identity",
            "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
            "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
            "Content-Type": "application/x-www-form-urlencoded",
            "Cookie": cookie_hdr,
        }
        req = urllib.request.Request(endpoints.api_base + path, data=form_bytes, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise MiCloudError(f"{path}: HTTP {resp.status}", status=int(resp.status))
            raw = resp.read(_MAX_RESP_BYTES)
        body = decrypt_response(sn, raw)
        if not isinstance(body, dict):
            raise MiCloudError(f"{path}: 非预期返回类型")
        code = body.get("code", 0)
        if code not in (0, None):
            raise MiCloudError(f"{path}: 云端错误 {code} {body.get('message', '')}".strip(), code=int(code) if isinstance(code, int) else None)
        return body.get("result")

    def _extract_bundle(
        self,
        *,
        endpoints: CloudRegionEndpoints,
        user_agent: str,
        user_id: str,
        ssecurity: str,
        service_token: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        def _call(path: str, payload: dict[str, Any]) -> Any:
            return self._api_post(
                endpoints=endpoints,
                user_agent=user_agent,
                user_id=user_id,
                ssecurity=ssecurity,
                service_token=service_token,
                path=path,
                payload=payload,
            )

        # 1. Fetch BLE Mesh family keys (NetKey / AppKey / IV Index)
        net_key = ""
        app_key = ""
        iv_index = 0
        try:
            ctl = _call("/v2/blemesh/ctl_info", {})
        except Exception:  # noqa: BLE001
            ctl = None
        if isinstance(ctl, dict):
            pnk = ctl.get("primary_netkey")
            nk_raw = pnk.get("key") if isinstance(pnk, dict) else (ctl.get("net_key") or ctl.get("netkey") or "")
            if not nk_raw and isinstance(ctl.get("net_keys"), list) and ctl["net_keys"]:
                first = ctl["net_keys"][0]
                nk_raw = first.get("key") if isinstance(first, dict) else first
            cak = ctl.get("ctl_appkey")
            ak_raw = cak.get("key") if isinstance(cak, dict) else (ctl.get("app_key") or ctl.get("appkey") or "")
            if not ak_raw and isinstance(ctl.get("app_keys"), list) and ctl["app_keys"]:
                first = ctl["app_keys"][0]
                ak_raw = first.get("key") if isinstance(first, dict) else first
            net_key = _parse_hex_key(nk_raw, _HEX32_RE)
            app_key = _parse_hex_key(ak_raw, _HEX32_RE)
            iv_index = _parse_iv_index(ctl.get("iv_index"))

        # 2. Fetch account devices + multi-gang virtual children (<did>.s<siid>)
        dev_res = _call(
            "/home/device_list",
            {
                "getVirtualModel": True,
                "getHuamiDevices": 1,
                "get_split_device": True,
                "support_smart_home": True,
            },
        )
        raw_rows = [r for r in (dev_res.get("list") if isinstance(dev_res, dict) else []) or [] if isinstance(r, dict)]
        split_nums: dict[str, set[int]] = {}
        real_rows: list[dict[str, Any]] = []
        for r in raw_rows:
            did = str(r.get("did") or "").strip()
            if not did or did.startswith("miwifi."):
                continue
            m_split = _SPLIT_DID_RE.match(did)
            if m_split:
                parent_did = m_split.group(1)
                split_nums.setdefault(parent_did, set()).add(int(m_split.group(2)))
                continue
            real_rows.append(r)

        split_gangs: dict[str, int] = {
            p_did: (len(nums) if (len(nums) >= 2 and min(nums) >= 2 and max(nums) - len(nums) >= 1 and 1 not in nums and max(nums) > 3) else max(nums))
            for p_did, nums in split_nums.items()
            if nums
        }

        mesh_devices: list[dict[str, Any]] = []
        mibeacon_devices: list[dict[str, Any]] = []
        model_ele_cache: dict[int, int] = {}

        for r in real_rows:
            did = str(r.get("did") or "").strip()
            model = str(r.get("model") or "").strip()
            name = str(r.get("name") or "").strip()
            urn = str(r.get("spec_type") or r.get("urn") or "").strip()
            mac = _norm_mac(r.get("mac"))
            pdid = int(r.get("pdid") or 0) if str(r.get("pdid") or "").isdigit() else 0

            if _is_mesh_device(r) and len(mesh_devices) < _MAX_DEVICES_DETAIL:
                qdev: dict[str, Any] = {}
                try:
                    qd = _call("/v2/blemesh/query_dev", {"did": did})
                    if isinstance(qd, dict):
                        qdev = qd
                except Exception:  # noqa: BLE001
                    qdev = {}

                if not mac:
                    mac = _norm_mac(qdev.get("mac"))
                if pdid <= 0 and isinstance(qdev.get("pdid"), int):
                    pdid = int(qdev["pdid"])

                pri = 0
                for k_addr in ("pri_address", "unicast_address", "uni_address", "address", "addr"):
                    pri = _parse_unicast(qdev.get(k_addr, r.get(k_addr)))
                    if pri > 0:
                        break

                dkey = _parse_hex_key(qdev.get("dev_key") or qdev.get("device_key"), _HEX32_RE)
                split_n = split_gangs.get(did, 0)
                model_ele_n = 0
                if pdid > 0:
                    if pdid in model_ele_cache:
                        model_ele_n = model_ele_cache[pdid]
                    else:
                        try:
                            qm = _call("/v2/blemesh/query_model", {"pdid": pdid})
                            elems = qm.get("elements") if isinstance(qm, dict) else None
                            if isinstance(elems, list) and 1 <= len(elems) <= 8:
                                model_ele_n = len(elems)
                        except Exception:  # noqa: BLE001
                            model_ele_n = 0
                        model_ele_cache[pdid] = model_ele_n

                ele_num = _infer_ele_num(model, split_count=max(split_n, model_ele_n), model_ele_count=model_ele_n)
                cat = _infer_mesh_category(model, urn)
                if pri > 0 or mac:
                    mesh_devices.append(
                        {
                            "did": did,
                            "name": (name or (f"Mesh {mac[-5:]}" if mac else f"Mesh 0x{pri:04X}"))[:64],
                            "mac": mac,
                            "pdid": pdid,
                            "model": model[:64],
                            "pri_address": pri,
                            "ele_num": ele_num,
                            "category": cat,
                            "proto": "auto",
                            "dev_key": dkey,
                        }
                    )
                    # Dual-mode Mesh + MiBeacon sensor (if beaconkey returned)
                    bkey = _parse_hex_key(qdev.get("beaconkey") or r.get("beaconkey"), _HEX24_OR_32_RE)
                    if bkey and mac and len(mibeacon_devices) < _MAX_DEVICES_DETAIL:
                        mibeacon_devices.append(
                            {
                                "did": f"ble_{mac.replace(':', '').lower()}",
                                "mac": mac,
                                "name": (name or f"MiBeacon {mac[-5:]}")[:64],
                                "beaconkey": bkey,
                                "model": model[:64],
                            }
                        )
            elif _is_mibeacon_device(r) and mac and len(mibeacon_devices) < _MAX_DEVICES_DETAIL:
                bkey = _parse_hex_key(r.get("beaconkey") or r.get("bindkey"), _HEX24_OR_32_RE)
                if not bkey:
                    try:
                        bk = _call("/v2/device/blt_get_beaconkey", {"did": did, "pdid": 1})
                        if isinstance(bk, dict):
                            bkey = _parse_hex_key(bk.get("beaconkey"), _HEX24_OR_32_RE)
                    except Exception:  # noqa: BLE001
                        bkey = ""
                mibeacon_devices.append(
                    {
                        "did": f"ble_{mac.replace(':', '').lower()}",
                        "mac": mac,
                        "name": (name or f"MiBeacon {mac[-5:]}")[:64],
                        "beaconkey": bkey,
                        "model": model[:64],
                    }
                )

        if not (net_key and app_key) and not mibeacon_devices:
            raise MiCloudError(
                f"当前账号（{endpoints.region} 区）下未找到蓝牙 Mesh 密钥（NetKey/AppKey）或 MiBeacon 设备；"
                "请确认开关已在米家 App 用手机蓝牙配网完成且区域选择正确"
            )

        bundle: dict[str, Any] = {
            "mesh": {
                "iv_index": iv_index,
                "unicast_address": 0x7E88,
                "devices": mesh_devices,
            },
            "mibeacon": {"devices": mibeacon_devices},
        }
        if net_key and app_key:
            bundle["mesh"]["net_key"] = net_key
            bundle["mesh"]["app_key"] = app_key

        summary = {
            "region": endpoints.region,
            "has_mesh_keys": bool(net_key and app_key),
            "iv_index": iv_index,
            "mesh_devices": len(mesh_devices),
            "mibeacon_devices": len(mibeacon_devices),
        }
        return bundle, summary

    def poll_and_extract(self, flow_id: str, *, poll_timeout: float = 8.0) -> dict[str, Any]:
        """Single long-poll step; returns `pending` / `done` / `expired` / `error`."""
        now = time.monotonic()
        with self._lock:
            self._gc_locked(now)
            sess = self._flows.get(flow_id)
        if sess is None:
            return {"state": "expired", "error": "二维码已过期，请点击重新生成二维码"}
        if sess.done_result is not None:
            return sess.done_result

        left = sess.deadline - time.monotonic()
        if left <= 0:
            with self._lock:
                self._flows.pop(flow_id, None)
            return {"state": "expired", "error": "二维码已过期，请点击重新生成二维码"}

        try:
            raw = self._http_get_bytes(
                sess.lp,
                sess.user_agent,
                timeout=max(1.5, min(float(poll_timeout), left)),
            )
            body = _strip_start_prefix(raw.decode("utf-8"))
        except Exception as exc:
            if _is_timeout_exc(exc):
                return {"state": "pending"}
            if time.monotonic() >= sess.deadline:
                with self._lock:
                    self._flows.pop(flow_id, None)
                return {"state": "expired", "error": "二维码已过期，请重新生成"}
            return {"state": "pending", "warning": str(exc)[:120]}

        location = str(body.get("location") or "").strip()
        ssecurity = str(body.get("ssecurity") or "").strip()
        user_id = str(body.get("userId") or body.get("cUserId") or "").strip()
        if not location or not ssecurity:
            return {"state": "pending"}

        service_token = ""
        try:
            service_token = self._finish_sts(location, sess.user_agent, timeout=10.0)
            bundle, summary = self._extract_bundle(
                endpoints=sess.endpoints,
                user_agent=sess.user_agent,
                user_id=user_id,
                ssecurity=ssecurity,
                service_token=service_token,
            )
            result = {"state": "done", "bundle": bundle, "summary": summary}
            sess.done_result = result
            return result
        except MiCloudError as exc:
            sess.last_error = str(exc)
            return {"state": "error", "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            sess.last_error = str(exc)
            return {"state": "error", "error": f"拉取米家蓝牙 Mesh 配置失败: {exc}"}
        finally:
            # Wipe transient cloud session material from RAM immediately
            ssecurity = ""
            service_token = ""
            with self._lock:
                self._flows.pop(flow_id, None)
