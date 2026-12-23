"""Zero-dependency Mi Home (Xiaomi Cloud) QR login & BLE Mesh/MiBeacon key extractor.

Lets users who paired brand-new Xiaomi / Linptech BLE Mesh switches using ONLY
their phone's Bluetooth in the Mi Home app (with ZERO Xiaomi hardware gateway)
log in once by scanning a QR code in Mi Home and extract:
  - Family Mesh `NetKey`, `AppKey`, and `IV Index` (`/v2/blemesh/ctl_info`)
  - All Mesh child devices, BLE MACs, element counts & categories
    (`/home/device_list`, `/v2/blemesh/query_dev`, `/v2/blemesh/query_model`)
  - MiBeacon (`0xFE95`) `BeaconKey` / `Bindkey` (`/v2/device/blt_get_beaconkey`)

Security invariants:
  - Uses pure-Rust `xiaomi-cloud-auth` (`rustls`) via `xiaomi_mesh_native` for QR polling,
    STS redirect capture, and `ENCRYPT-RC4` signing/encryption.
  - `ssecurity`, `service_token`, and extracted keys are NEVER written to disk or logged
    by this module; session secrets are wiped from RAM as soon as extraction finishes.
  - Endpoints are injectable via `CloudRegionEndpoints` for offline loopback testing.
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


import base64
import concurrent.futures
import contextlib
import http.cookiejar
import json
import os
import re
import secrets
import ssl
import threading
import time
import urllib.parse
from collections import Counter, OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

try:
    from ._native_loader import load_native
    from .mesh_crypto import k3, normalize_mac, parse_mesh_address
    from .mesh_self_heal import is_ble_mesh_gateway_model, is_valid_gateway_ip, is_valid_miio_token
    from .mibeacon import is_placeholder_beaconkey
except ImportError:
    from ..core._native_loader import load_native
    from ..mesh._mesh_crypto import k3, normalize_mac, parse_mesh_address
    from ..mesh._mesh_self_heal import is_ble_mesh_gateway_model, is_valid_gateway_ip, is_valid_miio_token
    from ..mesh._mibeacon import is_placeholder_beaconkey

_NATIVE = load_native()
_CLOUD_RC4_CRYPT = _NATIVE.cloud_rc4_crypt
_CLOUD_MAKE_NONCE = _NATIVE.cloud_make_nonce
_CLOUD_SIGN_NONCE = _NATIVE.cloud_sign_nonce
_CLOUD_SIGNATURE = _NATIVE.cloud_signature
_CLOUD_ENCRYPT_PARAMS = _NATIVE.cloud_encrypt_params
_CLOUD_DECRYPT_RESPONSE_JSON = _NATIVE.cloud_decrypt_response_json
_CLOUD_ORIGIN_TUPLE = _NATIVE.cloud_origin_tuple
_CLOUD_VALIDATE_URL = _NATIVE.cloud_validate_url
_CLOUD_START_QR_LOGIN = _NATIVE.cloud_start_qr_login
_CLOUD_FINISH_STS = _NATIVE.cloud_finish_sts
_CLOUD_API_POST_RC4 = _NATIVE.cloud_api_post_rc4
_CLOUD_POLL_LP_ONCE = _NATIVE.cloud_poll_lp_once
_NATIVE_IS_WIFI_OVERRIDE = getattr(_NATIVE, "is_wifi_override_model", None)
_NATIVE_HAS_CLOUD_WIFI_EVIDENCE = getattr(_NATIVE, "has_cloud_wifi_evidence", None)

CLOUD_REGIONS: tuple[str, ...] = ("cn", "de", "us", "ru", "sg", "in", "i2", "tw")
SID = "xiaomiio"
STS_CALLBACK = "https://sts.api.io.mi.com/sts"
_ACCOUNT_BASE = "https://account.xiaomi.com"
_JSON_PREFIX = "&&&START&&&"
_MAX_DEVICES_DETAIL = 200
_DONE_RESULT_TTL_S = 180.0
_MAX_CLOUD_URL_LEN = 2048
_INVALID_TOKEN_VALUES = frozenset({"", "expired", "deleted", "null", "none"})
_HTTP_ERR_RE = re.compile(r"\bHTTP\s+(\d{3})\b")
_CLOUD_ERR_RE = re.compile(r"\bcloud error\s+(-?\d+)\b")

_HEX8_RE = re.compile(r"^[0-9a-fA-F]{8}$")
_HEX32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_HEX24_OR_32_RE = re.compile(r"^[0-9a-fA-F]{24}$|^[0-9a-fA-F]{32}$")
_MESH_URN_RE = re.compile(r":0000[cC]8[0-9a-fA-F]{2}$")
_SPLIT_DID_RE = re.compile(r"^(.+)\.s(\d+)$")
_WIFI_OVERRIDE_MODELS = frozenset({
    "jdjz.light.grf2",
    "xiaomi.light.bar2",
    "xiaomi.light.lamp34",
})
_NON_MESH_MODEL_TOKENS = (
    ".wifispeaker.",
    ".camera.",
    ".router.",
    ".tv.",
    ".projector.",
    ".vacuum.",
    ".ir.",
    ".gateway.",
    ".scales.",
    ".kettle.",
    ".plantmonitor.",
    ".toothbrush.",
    ".watch.",
    ".band.",
)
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


def _norm_pid(raw: Any) -> str:
    return "" if (raw is None or isinstance(raw, bool)) else str(raw).strip()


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
# Rust-backed RC4 signing & decryption for api.io.mi.com/app
# ---------------------------------------------------------------------------


class _NativeRc4:
    """Adapter exposing `.crypt(data)` over Rust `cloud_rc4_crypt`."""

    __slots__ = ("_sn",)

    def __init__(self, signed_nonce: str) -> None:
        self._sn = signed_nonce

    def crypt(self, data: bytes) -> bytes:
        return bytes(_CLOUD_RC4_CRYPT(self._sn, bytes(data)))


def _rc4_stream(signed_nonce: str) -> _NativeRc4:
    return _NativeRc4(signed_nonce)


def make_nonce(now: float | None = None, rand: Callable[[int], bytes] = os.urandom) -> str:
    if now is None and rand is os.urandom:
        return str(_CLOUD_MAKE_NONCE())
    minutes = int((time.time() if now is None else now) // 60)
    return base64.b64encode(rand(8) + minutes.to_bytes(4, "big")).decode("ascii")


def sign_nonce(ssecurity: str, nonce: str) -> str:
    return str(_CLOUD_SIGN_NONCE(ssecurity, nonce))


def signature(method: str, path: str, signed_nonce: str, params: dict[str, str]) -> str:
    return str(
        _CLOUD_SIGNATURE(
            method,
            path,
            signed_nonce,
            [(str(k), str(v)) for k, v in params.items()],
        )
    )


def encrypt_params(
    method: str,
    path: str,
    ssecurity: str,
    nonce: str,
    params: dict[str, str],
) -> tuple[dict[str, str], str]:
    """Sign and RC4-encrypt query/body params via Rust `xiaomi_mesh_native`."""
    wire, sn = _CLOUD_ENCRYPT_PARAMS(
        method,
        path,
        ssecurity,
        nonce,
        [(str(k), str(v)) for k, v in params.items()],
    )
    return dict(wire), str(sn)


def _strip_json_prefix(text: str) -> str:
    s = text.strip()
    return s[len(_JSON_PREFIX) :] if s.startswith(_JSON_PREFIX) else s


def decrypt_response(signed_nonce: str, raw_b64: bytes) -> Any:
    """Decrypt base64 RC4 response payload via Rust `xiaomi_mesh_native`."""
    raw = bytes(raw_b64).strip()
    return json.loads(_CLOUD_DECRYPT_RESPONSE_JSON(signed_nonce, raw))


def _default_api_base(region: str) -> str:
    return "https://api.io.mi.com/app" if region == "cn" else f"https://{region}.api.io.mi.com/app"


def _origin_tuple(raw_url: str) -> tuple[str, str, int] | None:
    return _CLOUD_ORIGIN_TUPLE(raw_url)


def _custom_allowed_origins(endpoints: CloudRegionEndpoints) -> frozenset[tuple[str, str, int]]:
    origins: set[tuple[str, str, int]] = set()
    if endpoints.account_base != _ACCOUNT_BASE:
        if orig := _origin_tuple(endpoints.account_base):
            origins.add(orig)
    if endpoints.api_base != _default_api_base(endpoints.region):
        if orig := _origin_tuple(endpoints.api_base):
            origins.add(orig)
    return frozenset(origins)


def validate_cloud_url(
    raw_url: str,
    *,
    allowed_origins: frozenset[tuple[str, str, int]] = frozenset(),
) -> str:
    """Enforce HTTPS and strict Xiaomi Cloud host allowlist via Rust."""
    if not isinstance(raw_url, str) or not raw_url.strip() or len(raw_url) > _MAX_CLOUD_URL_LEN:
        raise MiCloudError("小米云端地址格式无效或过长")
    try:
        return str(
            _CLOUD_VALIDATE_URL(
                raw_url,
                list(allowed_origins) if allowed_origins else None,
            )
        )
    except ValueError as exc:
        raise MiCloudError(str(exc)) from exc


def _is_timeout_exc(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    return isinstance(exc, ssl.SSLError) and "timed out" in str(exc).lower()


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
    if model_ele_count >= 2:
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
    if model_ele_count >= 1:
        return min(16, model_ele_count)
    return 1


def _is_wifi_override_model(model: str) -> bool:
    if _NATIVE_IS_WIFI_OVERRIDE is not None:
        return bool(_NATIVE_IS_WIFI_OVERRIDE(model))
    return model.strip().lower() in _WIFI_OVERRIDE_MODELS


def _has_wifi_evidence(row: dict[str, Any]) -> bool:
    """Ignore duplicated Internet-IP metadata on explicitly classified BLE devices."""
    bssid = str(row.get("bssid") or "").strip()
    ssid = str(row.get("ssid") or "").strip()
    ip = str(row.get("localip") or row.get("local_ip") or "").strip()
    internet_ip = str(row.get("internet_ip") or "").strip()
    pid = _norm_pid(row.get("pid"))
    if _NATIVE_HAS_CLOUD_WIFI_EVIDENCE is not None:
        return bool(_NATIVE_HAS_CLOUD_WIFI_EVIDENCE(ip, internet_ip, ssid, bssid, pid))
    if bssid or ssid:
        return True
    if ip and internet_ip and ip == internet_ip and pid in ("6", "16", "21"):
        return False
    return bool(ip)


def _is_mesh_device(row: dict[str, Any]) -> bool:
    did = str(row.get("did") or "").strip()
    if not did or did.startswith(("blt.", "miwifi.", "lumi.", "ir.", "group.")):
        return False
    model_low = str(row.get("model") or "").strip().lower()
    if _is_wifi_override_model(model_low) or ".virtual" in model_low:
        return False
    if _has_wifi_evidence(row):
        return False
    pid = _norm_pid(row.get("pid"))
    urn = str(row.get("spec_type") or row.get("urn") or "")
    has_mesh_urn = bool(urn and _MESH_URN_RE.search(urn))
    if pid:
        if pid in ("16", "21"):
            return True
        if pid == "17":
            return False
        if has_mesh_urn:
            return True
        return pid == "8" and "mesh" in model_low
    if has_mesh_urn:
        return True
    if not model_low:
        return False
    if any(tok in model_low for tok in _NON_MESH_MODEL_TOKENS):
        return False
    if model_low.startswith(("lumi.", "aqara.")) and not did.isdigit():
        return False
    return model_low.startswith(_MESH_MODEL_PREFIXES)


def _is_mibeacon_device(row: dict[str, Any]) -> bool:
    did = str(row.get("did") or "").strip()
    if not did or did.startswith(("miwifi.", "lumi.", "ir.", "group.")):
        return False
    model_low = str(row.get("model") or "").strip().lower()
    if ".virtual" in model_low or _is_wifi_override_model(model_low):
        return False
    if _has_wifi_evidence(row):
        return False
    pid = _norm_pid(row.get("pid"))
    if pid in ("0", "3", "8", "15", "16", "21"):
        return False
    if did.startswith("blt.") or pid == "6":
        return True
    if pid == "17" or _is_mesh_device(row):
        return False
    btype = row.get("btype")
    if btype is None and isinstance(row.get("extra"), dict):
        btype = row["extra"].get("btype")
    return not isinstance(btype, bool) and btype in (1, 2, "1", "2")


def _classify_skipped_kind(row: dict[str, Any]) -> str:
    did = str(row.get("did") or "").strip()
    model_low = str(row.get("model") or "").strip().lower()
    pid = _norm_pid(row.get("pid"))
    has_wifi = _has_wifi_evidence(row)
    if (
        did.startswith("miwifi.")
        or has_wifi
        or pid in ("0", "8")
        or _is_wifi_override_model(model_low)
        or any(tok in model_low for tok in (".wifispeaker.", ".camera.", ".router.", ".tv.", ".projector.", ".vacuum."))
    ):
        return "wifi"
    if did.startswith("lumi.") or pid == "3" or model_low.startswith(("lumi.", "aqara.")):
        return "zigbee"
    if did.startswith("ir.") or pid == "15" or ".ir." in model_low:
        return "ir"
    if ".virtual" in model_low or pid == "17":
        return "virtual"
    if did.startswith("group."):
        return "group"
    return "other"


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
    home_id: str | None = None
    known_bindkeys: dict[str, str] = field(default_factory=dict, repr=False)
    cookie_jar: http.cookiejar.CookieJar = field(default_factory=http.cookiejar.CookieJar, repr=False)
    ready_event: threading.Event = field(default_factory=threading.Event, repr=False)
    stop_event: threading.Event = field(default_factory=threading.Event, repr=False)
    bg_active: bool = False
    status: str = "pending"
    done_result: dict[str, Any] | None = field(default=None, repr=False)
    last_error: str = ""
    expire_timer: threading.Timer | None = field(default=None, repr=False)


def _is_valid_token_value(val: str) -> bool:
    v = val.strip().strip('"')
    return len(v) >= 4 and v.lower() not in _INVALID_TOKEN_VALUES


def _host_matches(host: str, preferred_hosts: tuple[str, ...]) -> bool:
    h = host.strip().lstrip(".").lower()
    if not h:
        return False
    return any(h == p or h.endswith(f".{p}") for p in preferred_hosts if p)


def _pick_best_service_token(
    cj: http.cookiejar.CookieJar,
    captured: list[tuple[str, str, str]],
    preferred_hosts: tuple[str, ...],
) -> str:
    """Select the highest-priority valid token, preferring `.api.io.mi.com` `serviceToken`."""
    best: tuple[int, int, str] | None = None
    seq = 0

    def _consider(host: str, name: str, val: str) -> None:
        nonlocal best, seq
        if not _is_valid_token_value(val):
            return
        seq += 1
        pref_dom = _host_matches(host, preferred_hosts)
        is_st = name == "serviceToken"
        if pref_dom and is_st:
            tier = 4
        elif pref_dom:
            tier = 3
        elif is_st:
            tier = 2
        else:
            tier = 1
        cand = (tier, seq, val)
        if best is None or (cand[0], cand[1]) > (best[0], best[1]):
            best = cand

    cj_lock = getattr(cj, "_cookies_lock", None)
    with (cj_lock if cj_lock is not None else contextlib.nullcontext()):
        snap_cookies = list(cj)
    for cookie in snap_cookies:
        if cookie.name in ("serviceToken", "yetAnotherServiceToken") and cookie.value:
            _consider(str(cookie.domain or ""), str(cookie.name), str(cookie.value))
    for src_url, name, val in captured:
        host = (urllib.parse.urlsplit(src_url).hostname or "") if src_url else ""
        _consider(host, name, val)
    return best[2] if best is not None else ""


def _extract_mesh_key_hex(raw: Any, _depth: int = 0) -> str:
    """Extract a validated 32-hex BLE Mesh key from a string, bytes, or nested dict."""
    if isinstance(raw, str):
        return _parse_hex_key(raw, _HEX32_RE)
    if isinstance(raw, (bytes, bytearray)):
        b = bytes(raw)
        return b.hex() if len(b) == 16 else ""
    if isinstance(raw, Mapping) and _depth < 2:
        for k in (
            "key",
            "net_key",
            "primary_netkey",
            "netkey",
            "app_key",
            "ctl_appkey",
            "appkey",
            "dev_key",
            "device_key",
            "value",
        ):
            if k in raw:
                got = _extract_mesh_key_hex(raw.get(k), _depth + 1)
                if got:
                    return got
    return ""


def _unwrap_qdev(raw: Any, did: str) -> dict[str, Any]:
    """Unwrap `/v2/blemesh/query_dev` payloads returned as `dev_info` or list wrappers."""
    if not isinstance(raw, dict):
        return {}
    dev_info = raw.get("dev_info")
    if isinstance(dev_info, dict):
        return dev_info
    for lk in ("list", "devices"):
        items = raw.get(lk)
        if isinstance(items, list):
            dicts = [item for item in items if isinstance(item, dict)]
            for item in dicts:
                if str(item.get("did") or item.get("dev_id") or "").strip() == did:
                    return item
            return dicts[0] if dicts else {}
    return raw


def _extract_ctl_key(
    ctl: dict[str, Any],
    obj_key: str,
    flat_keys: tuple[str, ...],
    list_keys: str | tuple[str, ...],
) -> str:
    if khex := _extract_mesh_key_hex(ctl.get(obj_key)):
        return khex
    for k in flat_keys:
        if khex := _extract_mesh_key_hex(ctl.get(k)):
            return khex
    keys_seq = (list_keys,) if isinstance(list_keys, str) else list_keys
    for lk in keys_seq:
        items = ctl.get(lk)
        if isinstance(items, list):
            for item in items:
                if khex := _extract_mesh_key_hex(item):
                    return khex
        elif isinstance(items, Mapping):
            if khex := _extract_mesh_key_hex(items):
                return khex
    return ""


def _norm_key_id(raw: Any) -> str:
    if raw is None or isinstance(raw, bool):
        return ""
    return str(raw).strip().lower()


def _parse_key_id_int(norm: str) -> int | None:
    if not norm:
        return None
    try:
        if norm.startswith("0x"):
            return int(norm, 16)
        if norm.isdigit():
            return int(norm, 10)
        return int(norm, 16)
    except ValueError:
        return None


def _same_key_id(a: Any, b: Any) -> bool:
    na = _norm_key_id(a)
    nb = _norm_key_id(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ia = _parse_key_id_int(na)
    ib = _parse_key_id_int(nb)
    return ia is not None and ib is not None and ia == ib


def _canon_key_id(raw: Any) -> str:
    n = _norm_key_id(raw)
    if not n:
        return ""
    val = _parse_key_id_int(n)
    return f"0x{val:x}" if val is not None else n


def _collect_key_map(
    items: Any,
    *,
    primary_obj: Any = None,
    id_field: str = "id",
    id_fields: tuple[str, ...] = ("id", "netkey_id", "net_id", "appkey_id", "app_id", "index"),
    bind_field: str = "",
) -> dict[str, tuple[str, str]]:
    """Index validated 32-hex Mesh keys as `{id_str: (key_hex, bind_id_str)}`."""
    out: dict[str, tuple[str, str]] = {}
    search_ids = (id_field, *(f for f in id_fields if f != id_field))

    def _add(obj: Any, *, fallback_id: str = "") -> None:
        if not isinstance(obj, Mapping):
            return
        khex = _extract_mesh_key_hex(obj)
        if not khex:
            return
        kid = ""
        for fname in search_ids:
            kid = _norm_key_id(obj.get(fname))
            if kid:
                break
        if not kid:
            kid = fallback_id
        bind_val = _norm_key_id(obj.get(bind_field)) if bind_field else ""
        if kid and kid not in out:
            out[kid] = (khex, bind_val)

    _add(primary_obj, fallback_id="primary")
    if isinstance(items, list):
        for idx, item in enumerate(items):
            if isinstance(item, Mapping):
                _add(item, fallback_id=f"#{idx}")
            else:
                khex = _extract_mesh_key_hex(item)
                if khex:
                    out.setdefault(f"#{idx}", (khex, ""))
    return out


def _lookup_mapped_key(key_map: dict[str, tuple[str, str]], target_id: str) -> tuple[str, str] | None:
    if not key_map or not target_id:
        return None
    norm = _norm_key_id(target_id)
    if norm in key_map:
        return key_map[norm]
    for kid, pair in key_map.items():
        if _same_key_id(kid, norm):
            return pair
    return None


def _make_mibeacon_entry(mac: str, name: str, bkey: str, model: str, *, room: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {
        "did": f"ble_{mac.replace(':', '').lower()}",
        "mac": mac,
        "name": (name or f"MiBeacon {mac[-5:]}")[:64],
        "beaconkey": bkey,
        "model": model[:64],
    }
    if room:
        out["room"] = room[:64]
    return out


_load_split_part('_mi_cloud_micloudqrmanager_1_1', globals())
_load_split_part('_mi_cloud_micloudqrmanager_2_2', globals())
_load_split_part('_mi_cloud_micloudqrmanager_3_3', globals())
class MiCloudQrManager(_MiCloudQrManagerSplitMixin1, _MiCloudQrManagerSplitMixin2, _MiCloudQrManagerSplitMixin3):
    """Thread-safe manager for zero-gateway Mi Home QR key extraction flows."""
    def __init__(self, *, ttl_s: float = 300.0, max_flows: int = 8) -> None:
        self._ttl_s = ttl_s
        self._max_flows = max_flows
        self._lock = threading.Lock()
        self._flows: OrderedDict[str, MiCloudQrSession] = OrderedDict()
