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
import concurrent.futures
import contextlib
import hashlib
import http.client
import http.cookiejar
import json
import os
import re
import secrets
import ssl
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

try:
    from .mesh_crypto import k3, normalize_mac, parse_mesh_address
except ImportError:
    from ..mesh._mesh_crypto import k3, normalize_mac, parse_mesh_address

CLOUD_REGIONS: tuple[str, ...] = ("cn", "de", "us", "ru", "sg", "in", "tw")
SID = "xiaomiio"
STS_CALLBACK = "https://sts.api.io.mi.com/sts"
_ACCOUNT_BASE = "https://account.xiaomi.com"
_JSON_PREFIX = "&&&START&&&"
_UA_LOWER = string.ascii_lowercase
_UA_UPPER = string.ascii_uppercase
_RC4_DROP = 1024
_MAX_QR_BYTES = 256 * 1024
_MAX_RESP_BYTES = 2 * 1024 * 1024
_MAX_DEVICES_DETAIL = 64
_SET_COOKIE_TOKEN_RE = re.compile(r"(?:^|[,;\s])(serviceToken|yetAnotherServiceToken)=([^;,\s]+)")

_HEX8_RE = re.compile(r"^[0-9a-fA-F]{8}$")
_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_HEX24_OR_32_RE = re.compile(r"^[0-9a-fA-F]{24}$|^[0-9a-fA-F]{32}$")
_MESH_URN_RE = re.compile(r":0000[cC]8[0-9a-fA-F]{2}$")
_SPLIT_DID_RE = re.compile(r"^(.+)\.s(\d+)$")
_MESH_MODEL_PREFIXES = (
    "xiaomi.",
    "mijia.",
    "lumi.",
    "aqara.",
    "linp.",
    "yeelink.",
    "yilai.",
    "ptx.",
    "lemesh.",
    "leshi.",
    "iot.",
    "qudian.",
    "dooya.",
    "babai.",
    "opple.",
    "philips.",
    "nvc.",
    "nvcsmt.",
    "cuco.",
    "giot.",
    "090615.",
    "lipro.",
    "aupu.",
    "novo.",
    "isa.",
    "zimi.",
)


class MiCloudError(Exception):
    """Raised on Mi Cloud HTTP, auth, or extraction failure."""

    def __init__(self, message: str, *, code: int | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True, slots=True)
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
    ) -> CloudRegionEndpoints:
        r = (region or "cn").strip().lower()
        if r not in CLOUD_REGIONS:
            raise MiCloudError(f"不支持的区域 {region!r}，可选: {', '.join(CLOUD_REGIONS)}")
        default_api = "https://api.io.mi.com/app" if r == "cn" else f"https://{r}.api.io.mi.com/app"
        return cls(
            region=r,
            account_base=(account_base or _ACCOUNT_BASE).rstrip("/"),
            api_base=(api_base or default_api).rstrip("/"),
        )


def _parse_hex_key(raw: Any, pat: re.Pattern[str]) -> str:
    s = str(raw or "").strip().lower()
    return s if pat.fullmatch(s) else ""


def _is_placeholder_hex_key(raw: Any) -> bool:
    s = str(raw or "").strip().lower()
    return bool(s) and _HEX24_OR_32_RE.fullmatch(s) is not None and (s[0] in ("0", "f") and all(ch == s[0] for ch in s))


def _extract_row_pdid(row: dict[str, Any]) -> int:
    for cand in (
        row.get("pdid"),
        row.get("extra", {}).get("pdid") if isinstance(row.get("extra"), dict) else None,
    ):
        if isinstance(cand, int) and not isinstance(cand, bool) and cand > 0:
            return cand
        if isinstance(cand, str) and cand.strip().isdigit():
            val = int(cand.strip())
            if val > 0:
                return val
    return 0


def _parse_iv_index(raw: Any) -> int:
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        return max(0, min(0xFFFFFFFF, raw))
    s = str(raw).strip()
    if not s:
        return 0
    val = int(s, 16) if (s.lower().startswith("0x") or _HEX8_RE.fullmatch(s)) else int(s, 10)
    return max(0, min(0xFFFFFFFF, val))


def _parse_unicast(raw: Any) -> int:
    return parse_mesh_address(raw, allow_group=False)


# ---------------------------------------------------------------------------
# Pure-Python RC4 signing & decryption for api.io.mi.com/app
# ---------------------------------------------------------------------------


class RC4:
    """Standard RC4 cipher compatible with Xiaomi MiOT `ENCRYPT-RC4` transport."""

    __slots__ = ("_i", "_j", "_s")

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

    def clone(self) -> RC4:
        r = RC4.__new__(RC4)
        r._s = self._s.copy()
        r._i = self._i
        r._j = self._j
        return r

    def drop(self, n: int = _RC4_DROP) -> None:
        s = self._s
        i = self._i
        j = self._j
        for _ in range(n):
            i = (i + 1) & 0xFF
            j = (j + s[i]) & 0xFF
            s[i], s[j] = s[j], s[i]
        self._i = i
        self._j = j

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
    r.drop(_RC4_DROP)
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
    base_rc4 = _rc4_stream(sn)
    enc = {k: base64.b64encode(base_rc4.clone().crypt(v.encode("utf-8"))).decode("ascii") for k, v in p.items()}
    enc["signature"] = signature(method, path, sn, enc)
    enc["ssecurity"] = ssecurity
    enc["_nonce"] = nonce
    return enc, sn


def _strip_json_prefix(text: str) -> str:
    s = text.strip()
    return s[len(_JSON_PREFIX) :] if s.startswith(_JSON_PREFIX) else s


def decrypt_response(signed_nonce: str, raw_b64: bytes) -> Any:
    """Decrypt base64 RC4 response payload from `api.io.mi.com/app`."""
    raw = raw_b64.strip()
    if raw.startswith(b"{"):
        return json.loads(raw.decode("utf-8"))
    plain = _rc4_stream(signed_nonce).crypt(base64.b64decode(raw))
    return json.loads(_strip_json_prefix(plain.decode("utf-8")))


def _strip_start_prefix(text: str) -> dict[str, Any]:
    data = json.loads(_strip_json_prefix(text))
    if not isinstance(data, dict):
        raise MiCloudError("小米账号服务返回了非预期 JSON 格式")
    return data


def _is_timeout_exc(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    return isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError)


# ---------------------------------------------------------------------------
# Device classification & heuristics (BLE Mesh vs MiBeacon)
# ---------------------------------------------------------------------------


def _infer_mesh_category(model: str, urn: str) -> str:
    ml = model.lower()
    ul = urn.lower()
    if any(tok in ml for tok in ("sensor", "occupy", "magnet", "motion", "pir", "subm", "wleak", "flood", "smoke", "natgas")) or "-sensor:" in ul or ":sensor" in ul:
        return "sensor"
    if any(tok in ml for tok in ("curtain", "wopener", ".motor.", "blind", "shutter", "airer")) or any(
        tok in ul for tok in (":curtain", ":window-opener", ":motor-controller")
    ):
        return "curtain"
    if any(tok in ml for tok in ("air-conditioner", "aircondition", ".airc.", "thermostat", "airrtc", "bath-heater", "ptc-bath-heater", "bhf_light", "heater")) or any(
        tok in ul for tok in (":air-conditioner", ":thermostat", ":bath-heater", ":ptc-bath-heater", ":heater")
    ):
        return "climate"
    if any(tok in ml for tok in ("plug", "socket", "outlet", "powerstrip")) or ":outlet" in ul:
        return "plug"
    if any(tok in ml for tok in ("light", "lamp", "bulb", "ceiling", "ceil", "downlight", "dimmer")) or ":light" in ul:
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
    for n, toks in (
        (8, ("8key", "8gang")),
        (6, ("6key", "6gang")),
        (4, ("sw4", "db4", "kg04", "4key", "4gang", ".v4.")),
        (3, ("sw3", "db3", "kg03", "3key", "3gang", ".v3.")),
        (2, ("sw2", "db2", "kg02", "2key", "2gang", ".v2.")),
    ):
        if any(tok in ml for tok in toks):
            return n
    return 1


def _is_mesh_device(row: dict[str, Any]) -> bool:
    did = str(row.get("did") or "").strip()
    if not did or did.startswith(("blt.", "miwifi.", "lumi.", "ir.")):
        return False
    pid = str(row.get("pid") or "").strip()
    if pid in ("16", "17", "21"):
        return True
    urn = str(row.get("spec_type") or row.get("urn") or "")
    if urn and _MESH_URN_RE.search(urn):
        return True
    ip = str(row.get("localip") or row.get("local_ip") or "").strip()
    has_wifi = bool(ip or row.get("bssid") or row.get("ssid"))
    if pid == "8" and not has_wifi:
        return True
    model_low = str(row.get("model") or "").strip().lower()
    if not model_low or pid == "3" or has_wifi:
        return False
    if model_low.startswith(("lumi.", "aqara.")) and not did.isdigit():
        return False
    return model_low.startswith(_MESH_MODEL_PREFIXES)


def _is_mibeacon_device(row: dict[str, Any]) -> bool:
    did = str(row.get("did") or "").strip()
    pid = str(row.get("pid") or "").strip()
    return did.startswith("blt.") or pid == "6"


# ---------------------------------------------------------------------------
# Authenticated Cloud API + QR Login Session Manager
# ---------------------------------------------------------------------------


@dataclass(slots=True)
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
    cookie_jar: http.cookiejar.CookieJar = field(default_factory=http.cookiejar.CookieJar, repr=False)
    ready_event: threading.Event = field(default_factory=threading.Event, repr=False)
    stop_event: threading.Event = field(default_factory=threading.Event, repr=False)
    bg_active: bool = False
    status: str = "pending"
    done_result: dict[str, Any] | None = field(default=None, repr=False)
    last_error: str = ""


def _extract_set_cookie_token(headers: Any) -> str:
    """Extract `serviceToken` or `yetAnotherServiceToken` directly from `Set-Cookie` headers."""
    if headers is None:
        return ""
    raw_cookies = headers.get_all("Set-Cookie") if hasattr(headers, "get_all") else []
    for hdr in raw_cookies or ():
        m = _SET_COOKIE_TOKEN_RE.search(str(hdr))
        if m:
            val = m.group(2).strip().strip('"')
            if val:
                return val
    return ""


class _TokenCaptureRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Capture `Set-Cookie` service tokens on every 3xx redirect hop."""

    def __init__(self, captured: list[str]) -> None:
        super().__init__()
        self._captured = captured

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        tok = _extract_set_cookie_token(headers)
        if tok:
            self._captured.append(tok)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _extract_ctl_key(ctl: dict[str, Any], obj_key: str, flat_keys: tuple[str, ...], list_key: str) -> str:
    obj = ctl.get(obj_key)
    raw = obj.get("key") if isinstance(obj, dict) else next((ctl.get(k) for k in flat_keys if ctl.get(k)), "")
    if not raw and isinstance(ctl.get(list_key), list) and ctl[list_key]:
        first = ctl[list_key][0]
        raw = first.get("key") if isinstance(first, dict) else first
    return _parse_hex_key(raw, _HEX32_RE)


def _norm_key_id(raw: Any) -> str:
    return str(raw or "").strip().lower()


def _collect_key_map(
    items: Any,
    *,
    primary_obj: Any = None,
    id_field: str = "id",
    bind_field: str = "",
) -> dict[str, tuple[str, str]]:
    """Index validated 32-hex Mesh keys as `{id_str: (key_hex, bind_id_str)}`."""
    out: dict[str, tuple[str, str]] = {}

    def _add(obj: Any, *, fallback_id: str = "") -> None:
        if not isinstance(obj, dict):
            return
        khex = _parse_hex_key(obj.get("key"), _HEX32_RE)
        if not khex:
            return
        kid = _norm_key_id(obj.get(id_field)) or fallback_id
        bind_val = _norm_key_id(obj.get(bind_field)) if bind_field else ""
        if kid and kid not in out:
            out[kid] = (khex, bind_val)

    _add(primary_obj, fallback_id="primary")
    if isinstance(items, list):
        for idx, item in enumerate(items):
            if isinstance(item, dict):
                _add(item, fallback_id=f"#{idx}")
            else:
                khex = _parse_hex_key(item, _HEX32_RE)
                if khex:
                    out.setdefault(f"#{idx}", (khex, ""))
    return out


def _lookup_mapped_key(key_map: dict[str, tuple[str, str]], target_id: str) -> tuple[str, str] | None:
    if not key_map or not target_id:
        return None
    norm = _norm_key_id(target_id)
    if norm in key_map:
        return key_map[norm]
    try:
        target_num = int(norm, 16)
    except ValueError:
        return None
    for kid, pair in key_map.items():
        try:
            if int(kid, 16) == target_num:
                return pair
        except ValueError:
            continue
    return None


def _make_mibeacon_entry(mac: str, name: str, bkey: str, model: str) -> dict[str, Any]:
    return {
        "did": f"ble_{mac.replace(':', '').lower()}",
        "mac": mac,
        "name": (name or f"MiBeacon {mac[-5:]}")[:64],
        "beaconkey": bkey,
        "model": model[:64],
    }


class _KeepAliveHostPool:
    """Thread-local HTTP/HTTPS keep-alive connection pool scoped to one bundle extraction."""

    __slots__ = ("_api_base", "_base_path", "_conns", "_host", "_local", "_lock", "_port", "_scheme", "_ssl_ctx", "_use_urllib")

    def __init__(self, api_base: str) -> None:
        self._api_base = api_base.rstrip("/")
        parsed = urllib.parse.urlsplit(self._api_base)
        self._scheme = (parsed.scheme or "https").lower()
        self._host = parsed.hostname or ""
        self._port = parsed.port or (443 if self._scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")
        proxies = urllib.request.getproxies()
        is_local = self._host in ("127.0.0.1", "localhost", "::1")
        self._use_urllib = (not self._host) or (not is_local and self._scheme in proxies)
        self._ssl_ctx = ssl.create_default_context() if (self._scheme == "https" and not self._use_urllib) else None
        self._local = threading.local()
        self._lock = threading.Lock()
        self._conns: set[http.client.HTTPConnection] = set()

    def _get_conn(self, timeout: float) -> http.client.HTTPConnection:
        conn: http.client.HTTPConnection | None = getattr(self._local, "conn", None)
        if conn is not None:
            conn.timeout = timeout
            if conn.sock is not None:
                conn.sock.settimeout(timeout)
            return conn
        if self._scheme == "https":
            conn = http.client.HTTPSConnection(self._host, self._port, timeout=timeout, context=self._ssl_ctx)
        else:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=timeout)
        self._local.conn = conn
        with self._lock:
            self._conns.add(conn)
        return conn

    def _reset_conn(self) -> None:
        conn: http.client.HTTPConnection | None = getattr(self._local, "conn", None)
        self._local.conn = None
        if conn is not None:
            with self._lock:
                self._conns.discard(conn)
            with contextlib.suppress(Exception):
                conn.close()

    @staticmethod
    def _urllib_post(url: str, body: bytes, headers: dict[str, str], *, err_label: str, timeout: float) -> bytes:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise MiCloudError(f"{err_label}: HTTP {resp.status}", status=int(resp.status))
            return resp.read(_MAX_RESP_BYTES)

    def post(self, path: str, body: bytes, headers: dict[str, str], *, timeout: float = 12.0) -> bytes:
        if self._use_urllib:
            return self._urllib_post(self._api_base + path, body, headers, err_label=path, timeout=timeout)

        full_path = f"{self._base_path}{path}"
        req_headers = {**headers, "Connection": "keep-alive"}
        for attempt in range(2):
            conn = self._get_conn(timeout)
            try:
                conn.request("POST", full_path, body=body, headers=req_headers)
                resp = conn.getresponse()
                status = int(resp.status)
                raw = resp.read(_MAX_RESP_BYTES)
                if resp.will_close or not resp.isclosed():
                    self._reset_conn()
                if status != 200:
                    raise MiCloudError(f"{path}: HTTP {status}", status=status)
                return raw
            except MiCloudError:
                raise
            except (http.client.HTTPException, OSError):
                self._reset_conn()
                if attempt == 1:
                    raise
        raise MiCloudError(f"{path}: 连接失败")

    def close_all(self) -> None:
        with self._lock:
            conns = list(self._conns)
            self._conns.clear()
        for conn in conns:
            with contextlib.suppress(Exception):
                conn.close()


class MiCloudQrManager:
    """Thread-safe manager for zero-gateway Mi Home QR key extraction flows."""

    def __init__(self, *, ttl_s: float = 300.0, max_flows: int = 8) -> None:
        self._ttl_s = ttl_s
        self._max_flows = max_flows
        self._lock = threading.Lock()
        self._flows: OrderedDict[str, MiCloudQrSession] = OrderedDict()

    def _gc_locked(self, now: float) -> None:
        for fid in [k for k, v in self._flows.items() if now >= v.deadline]:
            old = self._flows.pop(fid, None)
            if old is not None:
                old.stop_event.set()
        while len(self._flows) > self._max_flows:
            _k, old = self._flows.popitem(last=False)
            old.stop_event.set()

    def clear(self) -> None:
        with self._lock:
            for sess in self._flows.values():
                sess.stop_event.set()
            self._flows.clear()

    def get_session(self, flow_id: str) -> MiCloudQrSession | None:
        now = time.monotonic()
        with self._lock:
            self._gc_locked(now)
            return self._flows.get(flow_id)

    def _http_get_bytes(
        self,
        url: str,
        user_agent: str,
        timeout: float = 10.0,
        max_bytes: int = _MAX_RESP_BYTES,
        *,
        cookie_jar: http.cookiejar.CookieJar | None = None,
    ) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": user_agent})
        opener = (
            urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))
            if cookie_jar is not None
            else None
        )
        ctx = opener.open(req, timeout=timeout) if opener is not None else urllib.request.urlopen(req, timeout=timeout)
        with ctx as resp:
            if resp.status != 200:
                raise MiCloudError(f"HTTP {resp.status}", status=int(resp.status))
            return resp.read(max_bytes + 1)[:max_bytes]

    def start_session(
        self,
        region: str = "cn",
        *,
        account_base: str | None = None,
        api_base: str | None = None,
        auto_poll: bool = True,
    ) -> MiCloudQrSession:
        """Request a fresh Mi Home QR login session and immediately start background LP polling."""
        endpoints = CloudRegionEndpoints.for_region(region, account_base=account_base, api_base=api_base)
        rand_text = "".join(_UA_LOWER[b % 26] for b in secrets.token_bytes(12))
        agent_id = "".join(_UA_UPPER[b % 5] for b in secrets.token_bytes(13))
        ua = f"{rand_text}-{agent_id} APP/com.xiaomi.mihome APPV/10.5.201"
        cj = http.cookiejar.CookieJar()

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
            raw = self._http_get_bytes(url, ua, timeout=12.0, cookie_jar=cj)
            body = _strip_start_prefix(raw.decode("utf-8"))
        except MiCloudError:
            raise
        except Exception as exc:
            raise MiCloudError(f"无法获取米家登录二维码: {exc}") from exc

        if body.get("code", 0) != 0 or not body.get("lp") or not body.get("loginUrl"):
            desc = str(body.get("desc") or body.get("description") or "").strip()
            raise MiCloudError(
                f"小米账号服务未返回有效的登录二维码 (code={body.get('code')}{f': {desc}' if desc else ''})",
                code=body.get("code"),
            )

        qr_url = str(body.get("qr") or "")
        qr_data_uri = ""
        if qr_url.startswith("http"):
            try:
                img_bytes = self._http_get_bytes(qr_url, ua, timeout=8.0, max_bytes=_MAX_QR_BYTES, cookie_jar=cj)
                if img_bytes:
                    qr_data_uri = "data:image/png;base64," + base64.b64encode(img_bytes).decode("ascii")
            except Exception:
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
            cookie_jar=cj,
            bg_active=bool(auto_poll),
        )
        with self._lock:
            self._gc_locked(time.monotonic())
            self._flows[sess.flow_id] = sess
        if auto_poll:
            threading.Thread(
                target=self._bg_poll_loop,
                args=(sess,),
                name=f"mi-qr-{sess.flow_id[:6]}",
                daemon=True,
            ).start()
        return sess

    def _finish_sts(
        self,
        location: str,
        ua: str,
        timeout: float = 12.0,
        *,
        cookie_jar: http.cookiejar.CookieJar | None = None,
    ) -> str:
        cj = cookie_jar if cookie_jar is not None else http.cookiejar.CookieJar()
        captured: list[str] = []
        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(cj),
            _TokenCaptureRedirectHandler(captured),
        )
        req = urllib.request.Request(
            location,
            headers={
                "User-Agent": ua,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                tok = _extract_set_cookie_token(resp.headers)
                if tok:
                    captured.append(tok)
                resp.read(4096)
        except urllib.error.HTTPError as exc:
            tok = _extract_set_cookie_token(exc.headers)
            if tok:
                captured.append(tok)
            _ = exc.read(1024)
        for cookie in cj:
            if cookie.name in ("serviceToken", "yetAnotherServiceToken") and cookie.value:
                return str(cookie.value)
        if captured:
            return captured[-1]
        raise MiCloudError("STS 登录回调未返回 serviceToken（请重新扫码确认）")

    def _api_post_with_conn(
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
        conn_holder: _KeepAliveHostPool | None = None,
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
        if conn_holder is not None:
            raw = conn_holder.post(path, form_bytes, headers, timeout=timeout)
        else:
            raw = _KeepAliveHostPool._urllib_post(
                endpoints.api_base + path, form_bytes, headers, err_label=path, timeout=timeout
            )
        body = decrypt_response(sn, raw)
        if not isinstance(body, dict):
            raise MiCloudError(f"{path}: 非预期返回类型")
        code = body.get("code", 0)
        if code not in (0, None):
            raise MiCloudError(
                f"{path}: 云端错误 {code} {body.get('message', '')}".strip(),
                code=int(code) if isinstance(code, int) else None,
            )
        return body.get("result")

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
        return self._api_post_with_conn(
            endpoints=endpoints,
            user_agent=user_agent,
            user_id=user_id,
            ssecurity=ssecurity,
            service_token=service_token,
            path=path,
            payload=payload,
            timeout=timeout,
        )

    def _extract_bundle(
        self,
        *,
        endpoints: CloudRegionEndpoints,
        user_agent: str,
        user_id: str,
        ssecurity: str,
        service_token: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        conn_pool = _KeepAliveHostPool(endpoints.api_base)

        def _call(path: str, payload: dict[str, Any]) -> Any:
            return self._api_post_with_conn(
                endpoints=endpoints,
                user_agent=user_agent,
                user_id=user_id,
                ssecurity=ssecurity,
                service_token=service_token,
                path=path,
                payload=payload,
                conn_holder=conn_pool,
            )

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="micloud") as pool:
                # 1. Fetch Mesh family keys, primary device list, and home list concurrently
                f_ctl = pool.submit(_call, "/v2/blemesh/ctl_info", {})
                f_devs = pool.submit(
                    _call,
                    "/home/device_list",
                    {
                        "getVirtualModel": True,
                        "getHuamiDevices": 1,
                        "get_split_device": True,
                        "support_smart_home": True,
                    },
                )
                f_homes = pool.submit(
                    _call,
                    "/v2/homeroom/gethome",
                    {
                        "fg": True,
                        "fetch_share": True,
                        "fetch_share_dev": True,
                        "limit": 300,
                        "app_ver": 7,
                    },
                )

                net_key = ""
                app_key = ""
                iv_index = 0
                ctl_err = ""
                primary_net_id = ""
                primary_app_id = ""
                netkey_map: dict[str, tuple[str, str]] = {}
                appkey_map: dict[str, tuple[str, str]] = {}
                try:
                    ctl = f_ctl.result()
                except Exception as exc:
                    ctl = None
                    ctl_err = str(exc)[:120]
                if isinstance(ctl, dict):
                    net_key = _extract_ctl_key(ctl, "primary_netkey", ("net_key", "netkey"), "net_keys")
                    app_key = _extract_ctl_key(ctl, "ctl_appkey", ("app_key", "appkey"), "app_keys")
                    iv_index = _parse_iv_index(ctl.get("iv_index"))
                    pn_obj = ctl.get("primary_netkey")
                    ca_obj = ctl.get("ctl_appkey")
                    if isinstance(pn_obj, dict):
                        primary_net_id = _norm_key_id(pn_obj.get("id"))
                    if isinstance(ca_obj, dict):
                        primary_app_id = _norm_key_id(ca_obj.get("id"))
                    netkey_map = _collect_key_map(
                        ctl.get("net_keys") or ctl.get("netkey_list"),
                        primary_obj=pn_obj,
                    )
                    appkey_map = _collect_key_map(
                        ctl.get("app_keys") or ctl.get("appkey_list"),
                        primary_obj=ca_obj,
                        bind_field="bind_id",
                    )

                # 2. Merge account devices + multi-home / shared-home devices + virtual multi-gang children
                raw_rows: list[dict[str, Any]] = []
                seen_raw_dids: set[str] = set()
                owned_home_dids: set[str] = set()
                shared_home_dids: dict[str, str] = {}
                dev_list_shared_dids: set[str] = set()
                uid_norm = str(user_id or "").strip()

                def _append_rows(
                    items: Any,
                    *,
                    home_is_shared: bool | None = None,
                    home_name: str = "",
                ) -> None:
                    if not isinstance(items, list):
                        return
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        did_s = str(item.get("did") or "").strip()
                        if did_s:
                            item_uid = str(item.get("uid") or "").strip()
                            item_shared = bool(item.get("isShared") or item.get("share_flag"))
                            if home_is_shared is True:
                                shared_home_dids.setdefault(did_s, home_name)
                            elif home_is_shared is False:
                                if not item_shared:
                                    owned_home_dids.add(did_s)
                                else:
                                    shared_home_dids.setdefault(did_s, home_name)
                            elif item_shared or (uid_norm and item_uid and item_uid != uid_norm):
                                dev_list_shared_dids.add(did_s)
                        if did_s and did_s in seen_raw_dids:
                            continue
                        if did_s:
                            seen_raw_dids.add(did_s)
                        raw_rows.append(item)

                dev_list_err: Exception | None = None
                try:
                    dev_res = f_devs.result()
                    _append_rows(dev_res.get("list") if isinstance(dev_res, dict) else None)
                except Exception as exc:
                    dev_list_err = exc

                try:
                    homes_res = f_homes.result()
                    home_list = homes_res.get("homelist") if isinstance(homes_res, dict) else None
                    if isinstance(home_list, list):
                        home_futs: list[tuple[str, bool, concurrent.futures.Future[Any]]] = []
                        for hm in home_list[:12]:
                            if not isinstance(hm, dict):
                                continue
                            hid = hm.get("id")
                            owner = hm.get("uid")
                            if not hid or not owner:
                                continue
                            hm_name = str(hm.get("name") or "").strip()
                            is_shared_hm = bool(uid_norm and str(owner).strip() != uid_norm)
                            home_futs.append(
                                (
                                    hm_name,
                                    is_shared_hm,
                                    pool.submit(
                                        _call,
                                        "/v2/home/home_device_list",
                                        {
                                            "home_owner": int(owner),
                                            "home_id": int(hid),
                                            "limit": 200,
                                            "get_split_device": True,
                                            "support_smart_home": True,
                                        },
                                    ),
                                )
                            )
                        for hm_name, is_shared_hm, hf in home_futs:
                            with contextlib.suppress(Exception):
                                hdevs = hf.result()
                                _append_rows(
                                    hdevs.get("list") if isinstance(hdevs, dict) else None,
                                    home_is_shared=is_shared_hm,
                                    home_name=hm_name,
                                )
                except Exception:
                    pass

                if not raw_rows and dev_list_err is not None and not (net_key and app_key):
                    raise MiCloudError(f"拉取米家设备列表失败: {dev_list_err}") from dev_list_err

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
                    p_did: (
                        len(nums)
                        if (len(nums) >= 2 and min(nums) >= 2 and max(nums) - len(nums) >= 1 and 1 not in nums and max(nums) > 3)
                        else max(nums)
                    )
                    for p_did, nums in split_nums.items()
                    if nums
                }

                # 3. Classify Mesh & MiBeacon rows and fan out per-device detail RPCs concurrently
                mesh_work: list[tuple[int, dict[str, Any], str]] = []
                mibeacon_work: list[tuple[int, dict[str, Any], str, str]] = []
                placeholder_bkey_idx: set[int] = set()
                for idx, r in enumerate(real_rows):
                    did = str(r.get("did") or "").strip()
                    mac = normalize_mac(str(r.get("mac") or ""))
                    if _is_mesh_device(r) and len(mesh_work) < _MAX_DEVICES_DETAIL:
                        mesh_work.append((idx, r, did))
                    elif _is_mibeacon_device(r) and mac and len(mibeacon_work) < _MAX_DEVICES_DETAIL:
                        extra = r.get("extra") if isinstance(r.get("extra"), dict) else {}
                        raw_cand = (
                            r.get("beaconkey")
                            or r.get("bindkey")
                            or extra.get("beaconkey")
                            or extra.get("bindkey")
                        )
                        bkey = _parse_hex_key(raw_cand, _HEX24_OR_32_RE)
                        if _is_placeholder_hex_key(bkey):
                            placeholder_bkey_idx.add(idx)
                            bkey = ""
                        mibeacon_work.append((idx, r, did, bkey))

                qdev_futs: dict[int, concurrent.futures.Future[Any]] = {
                    idx: pool.submit(_call, "/v2/blemesh/query_dev", {"did": did})
                    for idx, _r, did in mesh_work
                }
                bkey_futs: dict[int, concurrent.futures.Future[Any]] = {
                    idx: pool.submit(_call, "/v2/device/blt_get_beaconkey", {"did": did, "pdid": 1})
                    for idx, _r, did, bkey in mibeacon_work
                    if not bkey
                }

                qdev_results: dict[int, dict[str, Any]] = {}
                needed_pdids: set[int] = set()
                for idx, r, _did in mesh_work:
                    qdev: dict[str, Any] = {}
                    with contextlib.suppress(Exception):
                        qd = qdev_futs[idx].result()
                        if isinstance(qd, dict):
                            qdev = qd
                    qdev_results[idx] = qdev
                    pdid = _extract_row_pdid(r)
                    if pdid <= 0 and isinstance(qdev.get("pdid"), int):
                        pdid = int(qdev["pdid"])
                    if pdid > 0:
                        needed_pdids.add(pdid)

                def _did_is_shared(did_s: str) -> bool:
                    return (did_s in shared_home_dids or did_s in dev_list_shared_dids) and did_s not in owned_home_dids

                # Reconcile secondary NetKey / AppKey references from query_dev (appkey_id_list)
                pair_counts: Counter[tuple[str, str]] = Counter()
                own_mesh_work = [(idx, r, did) for idx, r, did in mesh_work if not _did_is_shared(did)]
                key_scope_work = own_mesh_work or mesh_work
                for idx, _r, _did in key_scope_work:
                    ak_list = qdev_results.get(idx, {}).get("appkey_id_list")
                    if not isinstance(ak_list, list):
                        continue
                    for entry in ak_list:
                        if not isinstance(entry, dict):
                            continue
                        nid_s = _norm_key_id(entry.get("net_id") or entry.get("netkey_id"))
                        aid_s = _norm_key_id(entry.get("app_id") or entry.get("appkey_id"))
                        if nid_s or aid_s:
                            pair_counts[(nid_s, aid_s)] += 1

                target_net_id, target_app_id = pair_counts.most_common(1)[0][0] if pair_counts else ("", "")
                differs_from_primary = bool(
                    (target_net_id and primary_net_id and target_net_id != primary_net_id)
                    or (target_app_id and primary_app_id and target_app_id != primary_app_id)
                )
                if not (net_key and app_key) or differs_from_primary:
                    need_net_rpc = (not net_key) or (
                        bool(target_net_id) and _lookup_mapped_key(netkey_map, target_net_id) is None
                    )
                    need_app_rpc = (not app_key) or (
                        bool(target_app_id) and _lookup_mapped_key(appkey_map, target_app_id) is None
                    )
                    if need_net_rpc:
                        with contextlib.suppress(Exception):
                            n_res = _call("/v2/blemesh/ctl_netkey_get", {"offset": 0, "limit": 20})
                            if isinstance(n_res, dict):
                                netkey_map.update(
                                    _collect_key_map(n_res.get("netkey_list") or n_res.get("net_keys"))
                                )
                    if need_app_rpc:
                        with contextlib.suppress(Exception):
                            a_res = _call("/v2/blemesh/ctl_appkey_get", {"offset": 0, "limit": 20})
                            if isinstance(a_res, dict):
                                appkey_map.update(
                                    _collect_key_map(
                                        a_res.get("appkey_list") or a_res.get("app_keys"),
                                        bind_field="bind_id",
                                    )
                                )

                    cand_nk = ""
                    cand_ak = ""
                    if target_net_id:
                        nk_pair = _lookup_mapped_key(netkey_map, target_net_id)
                        if nk_pair is not None:
                            cand_nk = nk_pair[0]
                    elif netkey_map:
                        cand_nk = next(iter(netkey_map.values()))[0]
                    elif net_key:
                        cand_nk = net_key

                    if target_app_id:
                        ak_pair = _lookup_mapped_key(appkey_map, target_app_id)
                        if ak_pair is not None:
                            cand_ak = ak_pair[0]
                    if not cand_ak and target_net_id:
                        for ak_hex, bind_id in appkey_map.values():
                            if bind_id == target_net_id:
                                cand_ak = ak_hex
                                break
                    if not cand_ak and not target_app_id:
                        if appkey_map:
                            cand_ak = next(iter(appkey_map.values()))[0]
                        elif app_key:
                            cand_ak = app_key

                    if cand_nk and cand_ak:
                        net_key = cand_nk
                        app_key = cand_ak

                model_futs: dict[int, concurrent.futures.Future[Any]] = {
                    pdid: pool.submit(_call, "/v2/blemesh/query_model", {"pdid": pdid})
                    for pdid in sorted(needed_pdids)
                }
                model_ele_cache: dict[int, int] = {}
                for pdid, mf in model_futs.items():
                    model_ele_n = 0
                    with contextlib.suppress(Exception):
                        qm = mf.result()
                        elems = qm.get("elements") if isinstance(qm, dict) else None
                        if isinstance(elems, list) and 1 <= len(elems) <= 16:
                            model_ele_n = len(elems)
                    model_ele_cache[pdid] = model_ele_n

                bkey_results: dict[int, str] = {}
                for idx, bf in bkey_futs.items():
                    fetched = ""
                    with contextlib.suppress(Exception):
                        bk = bf.result()
                        if isinstance(bk, dict):
                            raw_bk = _parse_hex_key(bk.get("beaconkey"), _HEX24_OR_32_RE)
                            if _is_placeholder_hex_key(raw_bk):
                                placeholder_bkey_idx.add(idx)
                            else:
                                fetched = raw_bk
                    bkey_results[idx] = fetched

                retry_bkey_futs: dict[int, concurrent.futures.Future[Any]] = {}
                for idx, r, did, init_bk in mibeacon_work:
                    if init_bk or bkey_results.get(idx):
                        continue
                    row_pdid = _extract_row_pdid(r)
                    if row_pdid > 1:
                        retry_bkey_futs[idx] = pool.submit(
                            _call, "/v2/device/blt_get_beaconkey", {"did": did, "pdid": row_pdid}
                        )
                for idx, rf in retry_bkey_futs.items():
                    with contextlib.suppress(Exception):
                        bk = rf.result()
                        if isinstance(bk, dict):
                            raw_bk = _parse_hex_key(bk.get("beaconkey"), _HEX24_OR_32_RE)
                            if _is_placeholder_hex_key(raw_bk):
                                placeholder_bkey_idx.add(idx)
                            elif raw_bk:
                                bkey_results[idx] = raw_bk
                                placeholder_bkey_idx.discard(idx)

                mesh_idx_set = {idx for idx, _r, _did in mesh_work}
                mibeacon_init = {idx: bkey for idx, _r, _did, bkey in mibeacon_work}

                mesh_devices: list[dict[str, Any]] = []
                mibeacon_devices: list[dict[str, Any]] = []
                placeholder_bkey_labels: list[str] = []

                for idx, r in enumerate(real_rows):
                    did = str(r.get("did") or "").strip()
                    model = str(r.get("model") or "").strip()
                    name = str(r.get("name") or "").strip()
                    urn = str(r.get("spec_type") or r.get("urn") or "").strip()
                    mac = normalize_mac(str(r.get("mac") or ""))
                    pdid = _extract_row_pdid(r)

                    if idx in mesh_idx_set:
                        qdev = qdev_results.get(idx, {})
                        if not mac:
                            mac = normalize_mac(str(qdev.get("mac") or ""))
                        if pdid <= 0 and isinstance(qdev.get("pdid"), int):
                            pdid = int(qdev["pdid"])

                        pri = 0
                        for k_addr in ("pri_address", "unicast_address", "uni_address", "address", "addr"):
                            pri = _parse_unicast(qdev.get(k_addr, r.get(k_addr)))
                            if pri > 0:
                                break

                        dkey = _parse_hex_key(qdev.get("dev_key") or qdev.get("device_key"), _HEX32_RE)
                        split_n = split_gangs.get(did, 0)
                        model_ele_n = model_ele_cache.get(pdid, 0) if pdid > 0 else 0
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
                                    "urn": urn[:128],
                                    "pri_address": pri,
                                    "ele_num": ele_num,
                                    "category": cat,
                                    "proto": "auto",
                                    "dev_key": dkey,
                                }
                            )
                            # Dual-mode Mesh + MiBeacon sensor (if non-placeholder beaconkey returned)
                            bkey = _parse_hex_key(qdev.get("beaconkey") or r.get("beaconkey"), _HEX24_OR_32_RE)
                            if bkey and not _is_placeholder_hex_key(bkey) and mac and len(mibeacon_devices) < _MAX_DEVICES_DETAIL:
                                mibeacon_devices.append(_make_mibeacon_entry(mac, name, bkey, model))
                    elif idx in mibeacon_init and mac and len(mibeacon_devices) < _MAX_DEVICES_DETAIL:
                        bkey = mibeacon_init[idx] or bkey_results.get(idx, "")
                        if _is_placeholder_hex_key(bkey):
                            placeholder_bkey_idx.add(idx)
                            bkey = ""
                        if not bkey and idx in placeholder_bkey_idx:
                            label = name or mac
                            if model:
                                label = f"{label} ({model})"
                            placeholder_bkey_labels.append(label)
                        mibeacon_devices.append(_make_mibeacon_entry(mac, name, bkey, model))
        finally:
            conn_pool.close_all()

        if not (net_key and app_key) and not mibeacon_devices and not mesh_devices:
            detail = f"（ctl_info: {ctl_err}）" if ctl_err else ""
            raise MiCloudError(
                f"当前账号（{endpoints.region} 区）下未找到蓝牙 Mesh 密钥（NetKey/AppKey）或蓝牙设备{detail}；"
                "请确认开关已在米家 App 用手机蓝牙配网完成且区域选择正确"
            )

        mesh_own_cnt = sum(1 for d in mesh_devices if not _did_is_shared(str(d.get("did") or "")))
        mesh_shared_cnt = len(mesh_devices) - mesh_own_cnt
        network_id_hex = k3(bytes.fromhex(net_key)).hex() if net_key else ""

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

        summary: dict[str, Any] = {
            "region": endpoints.region,
            "has_mesh_keys": bool(net_key and app_key),
            "network_id": network_id_hex,
            "iv_index": iv_index,
            "mesh_devices": len(mesh_devices),
            "own_mesh_devices": mesh_own_cnt,
            "shared_mesh_devices": mesh_shared_cnt,
            "mibeacon_devices": len(mibeacon_devices),
        }
        if not (net_key and app_key) and mesh_devices:
            if mesh_shared_cnt > 0 and mesh_own_cnt == 0:
                summary["warning"] = (
                    f"已提取 {mesh_shared_cnt} 台他人共享家庭的 Mesh 设备，但米家云端仅向家庭创建者（房主）账号返回 NetKey/AppKey；"
                    "请改用家庭创建者账号扫码提取，或从原家庭导出导入真实 NetKey/AppKey"
                )
            else:
                summary["warning"] = (
                    f"已提取 {len(mesh_devices)} 台 Mesh 设备，但云端未返回 NetKey/AppKey"
                    + (f"（{ctl_err}）" if ctl_err else "")
                    + "；请在设备配置中导入家庭 NetKey/AppKey"
                )
        elif mesh_shared_cnt > 0 and mesh_own_cnt == 0:
            summary["warning"] = (
                f"检测到的 {mesh_shared_cnt} 台 Mesh 设备来自他人共享家庭；米家云端仅向家庭创建者（房主）账号返回该家庭真实的 NetKey/AppKey，"
                f"当前账号提取的密钥（NetworkID: {network_id_hex or '--'}）可能与实际开关不匹配，请使用家庭创建者账号扫码提取"
            )
        elif mesh_shared_cnt > 0 and mesh_own_cnt > 0:
            summary["warning"] = (
                f"其中 {mesh_shared_cnt} 台 Mesh 设备来自他人共享家庭（仅家庭创建者账号可提取该共享家庭的 NetKey/AppKey），"
                f"本账号自身 {mesh_own_cnt} 台设备不受影响"
            )

        if placeholder_bkey_labels:
            summary["placeholder_beaconkey_devices"] = placeholder_bkey_labels
            preview = "、".join(placeholder_bkey_labels[:4])
            if len(placeholder_bkey_labels) > 4:
                preview += f" 等 {len(placeholder_bkey_labels)} 台"
            mb_warn = (
                f"云端对 {preview} 返回了全 f 占位符 BeaconKey（常见于部分高安全蓝牙门锁或共享设备），已自动置空；"
                "请从已绑定的多模网关本地缓存、抓包工具或房主账号获取真实 32 位 Hex 密钥后，在 MiBeacon 设备配置中手动填入"
                "（后续重新扫码同步会自动保留已填入的真实密钥）"
            )
            if summary.get("warning"):
                summary["warning"] = f"{summary['warning']}；{mb_warn}"
            else:
                summary["warning"] = mb_warn
        return bundle, summary

    def _complete_from_lp_body(self, sess: MiCloudQrSession, body: dict[str, Any]) -> dict[str, Any] | None:
        """Inspect one decoded LP JSON response; return terminal dict or `None` if still pending."""
        notif = str(body.get("notificationUrl") or "").strip()
        if notif:
            return {
                "state": "error",
                "error": f"小米账号触发安全验证，请先在浏览器打开链接完成验证或登录 account.xiaomi.com 解除风控后重试：{notif}",
            }

        code = body.get("code", 0)
        if code not in (0, None):
            desc = str(body.get("desc") or body.get("description") or "").strip()
            low_desc = desc.lower()
            if code in (70016, 87001, 10002) or "timeout" in low_desc or "expired" in low_desc:
                return {
                    "state": "expired",
                    "error": f"二维码已过期或被取消 (code={code}{f': {desc}' if desc else ''})，请刷新二维码重试",
                }
            return {
                "state": "error",
                "error": f"小米账号扫码登录失败 (code={code}{f': {desc}' if desc else ''})",
            }

        location = str(body.get("location") or "").strip()
        ssecurity = str(body.get("ssecurity") or "").strip()
        user_id = str(body.get("userId") or body.get("cUserId") or "").strip()
        if not location or not ssecurity:
            return None

        sess.status = "confirmed"
        service_token = ""
        try:
            service_token = self._finish_sts(location, sess.user_agent, timeout=12.0, cookie_jar=sess.cookie_jar)
            bundle, summary = self._extract_bundle(
                endpoints=sess.endpoints,
                user_agent=sess.user_agent,
                user_id=user_id,
                ssecurity=ssecurity,
                service_token=service_token,
            )
            return {"state": "done", "bundle": bundle, "summary": summary}
        except MiCloudError as exc:
            sess.last_error = str(exc)
            return {"state": "error", "error": str(exc)}
        except Exception as exc:
            sess.last_error = str(exc)
            return {"state": "error", "error": f"拉取米家蓝牙 Mesh 配置失败: {exc}"}
        finally:
            sess.cookie_jar.clear()

    def _finish_session(self, sess: MiCloudQrSession, result: dict[str, Any]) -> None:
        sess.status = str(result.get("state") or "error")
        if result.get("error"):
            sess.last_error = str(result["error"])
        sess.qr_data_uri = ""
        sess.cookie_jar.clear()
        sess.done_result = result
        sess.ready_event.set()

    def _bg_poll_loop(self, sess: MiCloudQrSession) -> None:
        """Continuously hold `sess.lp` open in the background until confirmed, expired, or stopped."""
        consecutive_errs = 0
        try:
            while not sess.stop_event.is_set():
                left = sess.deadline - time.monotonic()
                if left <= 0:
                    self._finish_session(sess, {"state": "expired", "error": "二维码已过期，请点击重新生成二维码"})
                    return
                try:
                    raw = self._http_get_bytes(
                        sess.lp,
                        sess.user_agent,
                        timeout=max(2.0, min(10.0, left)),
                        cookie_jar=sess.cookie_jar,
                    )
                    body = _strip_start_prefix(raw.decode("utf-8"))
                    consecutive_errs = 0
                except urllib.error.HTTPError as exc:
                    if exc.code in (404, 410):
                        self._finish_session(
                            sess,
                            {"state": "expired", "error": f"登录二维码票据已失效 (HTTP {exc.code})，请刷新二维码重试"},
                        )
                        return
                    if exc.code in (400, 401, 403):
                        self._finish_session(
                            sess,
                            {"state": "error", "error": f"小米扫码轮询被拒绝 (HTTP {exc.code})，请检查网络或代理设置后重试"},
                        )
                        return
                    consecutive_errs += 1
                    sess.last_error = f"HTTP {exc.code}"
                    if consecutive_errs >= 5:
                        self._finish_session(
                            sess,
                            {"state": "error", "error": f"小米扫码轮询持续异常 (HTTP {exc.code})，请稍后重试"},
                        )
                        return
                    if sess.stop_event.wait(1.0):
                        return
                    continue
                except Exception as exc:
                    if _is_timeout_exc(exc):
                        consecutive_errs = 0
                        continue
                    consecutive_errs += 1
                    sess.last_error = str(exc)[:160]
                    if consecutive_errs >= 5:
                        self._finish_session(
                            sess,
                            {"state": "error", "error": f"无法连接小米扫码轮询服务: {sess.last_error}"},
                        )
                        return
                    if sess.stop_event.wait(1.0):
                        return
                    continue

                if sess.stop_event.is_set():
                    return
                terminal = self._complete_from_lp_body(sess, body)
                if terminal is not None:
                    self._finish_session(sess, terminal)
                    return
                # Server returned an intermediate 200 without location; brief pause before next LP hop
                if sess.stop_event.wait(0.8):
                    return
        finally:
            sess.qr_data_uri = ""
            sess.cookie_jar.clear()
            if (
                sess.stop_event.is_set()
                or (sess.done_result is not None and sess.done_result.get("state") == "expired")
                or time.monotonic() >= sess.deadline
            ):
                with self._lock:
                    if self._flows.get(sess.flow_id) is sess:
                        self._flows.pop(sess.flow_id, None)
            sess.bg_active = False
            sess.ready_event.set()

    def poll_and_extract(self, flow_id: str, *, poll_timeout: float = 8.0) -> dict[str, Any]:
        """Wait for or step the QR login flow; returns `pending` / `done` / `expired` / `error`."""
        now = time.monotonic()
        with self._lock:
            self._gc_locked(now)
            sess = self._flows.get(flow_id)
        if sess is None:
            return {"state": "expired", "error": "二维码已过期，请点击重新生成二维码"}
        if sess.done_result is not None:
            res = sess.done_result
            with self._lock:
                self._flows.pop(flow_id, None)
            return res

        left = sess.deadline - time.monotonic()
        if left <= 0:
            sess.stop_event.set()
            with self._lock:
                self._flows.pop(flow_id, None)
            return {"state": "expired", "error": "二维码已过期，请点击重新生成二维码"}

        if sess.bg_active or sess.ready_event.is_set():
            wait_s = max(0.05, min(float(poll_timeout), left))
            sess.ready_event.wait(timeout=wait_s)
            if sess.done_result is None and sess.status == "confirmed":
                # Phone already confirmed; allow STS + device extraction to finish cleanly
                sess.ready_event.wait(timeout=max(0.5, min(15.0, max(0.0, sess.deadline - time.monotonic()))))
            if sess.done_result is not None:
                res = sess.done_result
                with self._lock:
                    self._flows.pop(flow_id, None)
                return res
            out: dict[str, Any] = {"state": "pending"}
            if sess.last_error:
                out["warning"] = sess.last_error
            return out

        # Synchronous single-poll fallback when `auto_poll=False`
        try:
            raw = self._http_get_bytes(
                sess.lp,
                sess.user_agent,
                timeout=max(1.5, min(float(poll_timeout), left)),
                cookie_jar=sess.cookie_jar,
            )
            body = _strip_start_prefix(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                res = {"state": "expired", "error": f"登录二维码票据已失效 (HTTP {exc.code})，请刷新二维码重试"}
                with self._lock:
                    self._flows.pop(flow_id, None)
                return res
            if exc.code in (400, 401, 403):
                res = {"state": "error", "error": f"小米扫码轮询被拒绝 (HTTP {exc.code})，请检查网络后重试"}
                with self._lock:
                    self._flows.pop(flow_id, None)
                return res
            return {"state": "pending", "warning": f"HTTP {exc.code}"}
        except Exception as exc:
            if _is_timeout_exc(exc):
                return {"state": "pending"}
            if time.monotonic() >= sess.deadline:
                with self._lock:
                    self._flows.pop(flow_id, None)
                return {"state": "expired", "error": "二维码已过期，请重新生成"}
            return {"state": "pending", "warning": str(exc)[:120]}

        terminal = self._complete_from_lp_body(sess, body)
        if terminal is None:
            return {"state": "pending"}
        self._finish_session(sess, terminal)
        with self._lock:
            self._flows.pop(flow_id, None)
        return terminal
