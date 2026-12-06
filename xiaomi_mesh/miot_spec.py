"""MIoT-Spec v2 catalog, dynamic resolver & BLE Mesh entity mapper.

Maps Xiaomi / Linptech / Yeelight / Zimi / PTX / Lemesh BLE Mesh models to
structured `MiotDeviceSpec` definitions so switches, lights, plugs, curtains,
and sensors automatically expose:
  - Wireless / multi-gang button events (`switch-sensor` click / double-click / long-press)
  - Indicator / panel backlight controls (`indicator-light` on & brightness)
  - Switch & device settings (`mode`, `default-power-on-state`, `night-mode`,
    `relay-lock`, `anti-flicker`, `sensitivity`, `no-one-determine-time`, etc.)
  - Accurate MIoT wire formats (`bool`, `uint8`, `uint16`, `uint32`, `float`)
    and units (`%`, `lx`, `°C`, `s`, `min`, `m`, `W`, `V`)

Resolution hierarchy (zero third-party dependencies):
  1. Bundled compressed offline BLE Mesh catalog (`miot_mesh_catalog.json.gz`):
     all released `:0000C8xx` model->URN mappings + pre-normalized offline specs
     for popular Linptech/Xiaomi/Zimi/PTX/Lemesh/Yeelight/occupancy-sensor models.
  2. Local persistent cache (disk JSON or Home Assistant `Store`) for specs
     fetched previously so runtime stays 100% offline after initial resolution.
  3. On-demand HTTPS fetch from `https://miot-spec.org/miot-spec-v2/` (injectable
     base URL for offline loopback tests) covering all released MIoT-Spec models.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import tempfile
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)
_DEFAULT_BASE_URL = "https://miot-spec.org/miot-spec-v2"
_USER_AGENT = "esphome-xiaomi-mesh/0.6"
_MAX_SPEC_BYTES = 512 * 1024
_MAX_INSTANCES_BYTES = 8 * 1024 * 1024
_MAX_EXTENDED_PROPS = 24
_MAX_NUMERIC_SPAN = 100_000

_SKIP_SERVICE_TYPES = frozenset(
    {
        "device-information",
        "ble-conn",
        "ota",
        "mesh-ota",
        "debug",
        "factory",
        "test",
        "identify",
        "time-sync",
        "function-list",
    }
)

_SKIP_PROP_TYPES = frozenset(
    {
        "fault",
        "reset-device",
        "study-clear",
        "study-status",
        "seq-number",
        "is-seq-near-overflow",
        "distance-bitmap",
        "real-time-bitmap",
        "local-control",
        "wireless-num",
        "bound-keys",
        "max-key-count",
        "current-key",
        "switch-name",
        "screen-config",
        "saver-text",
        "key-mode",
        "key-relay-set",
        "night-mode-start",
        "night-mode-over",
        "powerup-setting",
        "iv",
        "conn-cmd",
        "motion-energy",
        "micro-energy",
        "motion-log",
        "timestamp",
        "radar-module-version",
        "device-version",
        "version",
    }
)

_CONFIG_SERVICE_TYPES = frozenset(
    {
        "indicator-light",
        "vendor",
        "config",
        "gateway",
        "yeelight-scene",
        "scenes",
        "power-change",
        "toggle",
    }
)

_CONFIG_PROP_TYPES = frozenset(
    {
        "mode",
        "default-power-on-state",
        "power-on-state",
        "anti-flicker",
        "flex-switch",
        "night-mode",
        "relay-lock",
        "smart-lock",
        "backlight",
        "brightness",
        "sensitivity",
        "no-one-determine-time",
        "shielding-distance",
        "approach-distance",
        "someone-judge-time",
        "delay-off",
        "compatible",
        "status-save",
        "led-time",
        "wireless-mode",
        "screen-awake-time",
    }
)

_UNIT_MAP: dict[str, tuple[str, str | None]] = {
    "percentage": ("%", None),
    "celsius": ("°C", "temperature"),
    "kelvin": ("K", None),
    "lux": ("lx", "illuminance"),
    "seconds": ("s", "duration"),
    "minutes": ("min", "duration"),
    "hours": ("h", "duration"),
    "metre": ("m", "distance"),
    "meter": ("m", "distance"),
    "cm": ("cm", "distance"),
    "watt": ("W", "power"),
    "volt": ("V", "voltage"),
    "kwh": ("kWh", "energy"),
    "arcdegrees": ("°", None),
}

_PROP_DEVICE_CLASS: dict[str, str] = {
    "battery-level": "battery",
    "battery": "battery",
    "temperature": "temperature",
    "relative-humidity": "humidity",
    "humidity": "humidity",
    "illumination": "illuminance",
    "illuminance": "illuminance",
    "body-distance": "distance",
    "electric-power": "power",
    "power-consumption": "energy",
    "voltage": "voltage",
}

_RESERVED_RE = re.compile(r"^(reserved|none|null|unused|保留|预留)$", re.IGNORECASE)
_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_NON_ALNUM_RE = re.compile(r"[\s\-_]+")


def _short_urn_type(raw: str) -> str:
    s = str(raw or "").strip()
    if s.count(":") >= 3:
        return s.split(":")[3].strip().lower()
    return s.lower()


def _humanize_slug(slug: str) -> str:
    return " ".join(w.capitalize() for w in _NON_ALNUM_RE.split(slug.strip()) if w)


def _normalize_event_slug(raw: str) -> str:
    s = raw.strip().lower().replace("-", "_").replace(" ", "_")
    s = _SLUG_RE.sub("_", s).strip("_")
    return s or "event"


def _friendly_service_label(stype: str, sdesc: str, siid: int, multi_same_type: bool) -> str:
    desc = sdesc.strip()
    if desc:
        cleaned = re.sub(r"\s+Service$", "", desc, flags=re.IGNORECASE).strip()
        if cleaned and cleaned.lower() not in ("vendor", "config", "gateway"):
            return cleaned
    base = _humanize_slug(stype)
    if multi_same_type:
        return f"{base} {siid}"
    return base


_ASCII_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)+$")


def _friendly_prop_name(
    stype: str,
    sdesc: str,
    ptype: str,
    pdesc: str,
    siid: int,
    multi_same_type: bool,
) -> str:
    svc_label = _friendly_service_label(stype, sdesc, siid, multi_same_type)
    if stype == "indicator-light" and ptype == "on":
        return "Indicator Light"
    raw_pd = pdesc.strip()
    if raw_pd and _ASCII_SLUG_RE.fullmatch(raw_pd):
        prop_label = _humanize_slug(raw_pd)
    else:
        prop_label = raw_pd if raw_pd else _humanize_slug(ptype)
    if stype in ("vendor", "config", "gateway"):
        return prop_label
    if prop_label.lower() in ("switch status", "on") and ptype == "on":
        return svc_label
    if prop_label.lower().startswith(svc_label.lower()):
        return prop_label
    return f"{svc_label} {prop_label}"


def _clean_value_list(raw_vl: Any) -> tuple[tuple[int, str], ...]:
    if not isinstance(raw_vl, list) or not raw_vl:
        return ()
    parsed: list[tuple[int, str]] = []
    for item in raw_vl:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            val, lbl = int(item[0]), str(item[1]).strip()
        elif isinstance(item, dict) and "value" in item:
            val = int(item["value"])
            lbl = str(item.get("comment") or item.get("description") or val).strip()
        else:
            continue
        parsed.append((val, lbl or str(val)))
    if not parsed:
        return ()
    non_reserved = [(v, lbl) for v, lbl in parsed if not _RESERVED_RE.fullmatch(lbl)]
    chosen = non_reserved if len(non_reserved) >= 2 else parsed
    # Disambiguate duplicate labels cleanly
    seen: dict[str, int] = {}
    out: list[tuple[int, str]] = []
    for val, lbl in chosen:
        if lbl in seen:
            lbl = f"{lbl} ({val})"
        seen[lbl] = val
        out.append((val, lbl))
    return tuple(out)


def compact_raw_spec(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a full `miot-spec.org` instance JSON into our compact cache format."""
    svcs_out: list[dict[str, Any]] = []
    for svc in raw.get("services", []):
        if not isinstance(svc, dict):
            continue
        stype = _short_urn_type(str(svc.get("type") or ""))
        if not stype or stype == "device-information":
            continue
        siid = int(svc.get("iid") or 0)
        if siid <= 0:
            continue
        props_out: list[dict[str, Any]] = []
        for p in svc.get("properties", []):
            if not isinstance(p, dict):
                continue
            acc_raw = p.get("access") or []
            acc = "".join(str(a)[0].lower() for a in acc_raw if a)
            if not acc:
                continue
            ptype = _short_urn_type(str(p.get("type") or ""))
            item: dict[str, Any] = {
                "i": int(p.get("iid") or 0),
                "t": ptype,
                "f": str(p.get("format") or "").strip().lower(),
                "a": acc,
            }
            if item["i"] <= 0:
                continue
            desc = str(p.get("description") or "").strip()
            if desc and desc.lower() != ptype.replace("-", " ").lower():
                item["d"] = desc
            unit = str(p.get("unit") or "").strip()
            if unit and unit.lower() != "none":
                item["u"] = unit
            vl = p.get("value-list")
            if isinstance(vl, list) and vl:
                item["vl"] = [
                    [int(v["value"]), str(v.get("comment") or v.get("description") or v["value"]).strip()]
                    for v in vl
                    if isinstance(v, dict) and "value" in v
                ]
            vr = p.get("value-range")
            if isinstance(vr, list) and len(vr) >= 2:
                item["vr"] = vr[:3]
            props_out.append(item)

        evts_out: list[dict[str, Any]] = []
        for e in svc.get("events", []):
            if not isinstance(e, dict):
                continue
            eiid = int(e.get("iid") or 0)
            if eiid <= 0:
                continue
            etype = _short_urn_type(str(e.get("type") or ""))
            ev_item: dict[str, Any] = {"i": eiid, "t": etype}
            desc = str(e.get("description") or "").strip()
            if desc and desc.lower() != etype.replace("-", " ").lower():
                ev_item["d"] = desc
            evts_out.append(ev_item)

        if not props_out and not evts_out:
            continue
        s_obj: dict[str, Any] = {"i": siid, "t": stype}
        sdesc = str(svc.get("description") or "").strip()
        if sdesc and sdesc.lower() != stype.replace("-", " ").lower():
            s_obj["d"] = sdesc
        if props_out:
            s_obj["p"] = props_out
        if evts_out:
            s_obj["e"] = evts_out
        svcs_out.append(s_obj)
    return {"s": svcs_out}


@dataclass(frozen=True, slots=True)
class MiotSpecProperty:
    """Normalized MIoT-Spec property metadata with HA entity classification."""

    siid: int
    piid: int
    service_type: str
    service_desc: str
    prop_type: str
    prop_desc: str
    fmt: str
    readable: bool
    writable: bool
    notifiable: bool
    unit: str = ""
    device_class: str | None = None
    value_list: tuple[tuple[int, str], ...] = ()
    value_range: tuple[float, float, float] | None = None
    entity_kind: str = ""  # primary | switch | select | number | binary_sensor | sensor | ""
    name: str = ""
    is_config: bool = False

    def option_labels(self) -> list[str]:
        return [lbl for _, lbl in self.value_list]

    def label_for_value(self, val: object) -> str | None:
        if val is None or not self.value_list:
            return None
        try:
            iv = int(val)  # type: ignore[arg-type]
        except (ValueError, TypeError):
            s = str(val)
            for _v, lbl in self.value_list:
                if lbl == s:
                    return lbl
            return None
        for v, lbl in self.value_list:
            if v == iv:
                return lbl
        return None

    def value_for_label(self, label: str) -> int | None:
        for v, lbl in self.value_list:
            if lbl == label:
                return v
        try:
            iv = int(label)
            for v, _lbl in self.value_list:
                if v == iv:
                    return v
        except ValueError:
            pass
        return None

    def to_ui_dict(self, current_value: object = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "siid": self.siid,
            "piid": self.piid,
            "name": self.name,
            "kind": self.entity_kind,
            "fmt": self.fmt,
            "writable": self.writable,
            "readable": self.readable,
            "unit": self.unit,
            "value": current_value,
        }
        if self.value_list:
            out["options"] = [{"value": v, "label": lbl} for v, lbl in self.value_list]
            if current_value is not None:
                out["value_label"] = self.label_for_value(current_value)
        if self.value_range is not None:
            out["min"] = self.value_range[0]
            out["max"] = self.value_range[1]
            out["step"] = self.value_range[2]
        return out


@dataclass(frozen=True, slots=True)
class MiotSpecEvent:
    """Normalized MIoT-Spec event (`0xC8`/`0xCB`)."""

    siid: int
    eiid: int
    service_type: str
    service_desc: str
    event_type: str
    event_desc: str
    slug: str
    name: str


@dataclass(frozen=True, slots=True)
class MiotEventGroup:
    """Per-service (`siid`) group of MIoT events (maps to one HA `EventEntity`)."""

    siid: int
    service_type: str
    name: str
    events: tuple[MiotSpecEvent, ...]
    event_types: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MiotDeviceSpec:
    """Compiled MIoT-Spec definition for a single Xiaomi/Linptech BLE Mesh device."""

    urn: str
    model: str
    switch_siids: tuple[int, ...]
    properties: dict[tuple[int, int], MiotSpecProperty]
    extended_properties: tuple[MiotSpecProperty, ...]
    events: dict[tuple[int, int], MiotSpecEvent]
    event_groups: tuple[MiotEventGroup, ...]
    queryable_extended_props: tuple[tuple[int, int], ...]

    def get_property(self, siid: int, piid: int) -> MiotSpecProperty | None:
        return self.properties.get((siid, piid))

    def get_event(self, siid: int, eiid: int) -> MiotSpecEvent | None:
        return self.events.get((siid, eiid))

    def to_ui_summary(self, values: dict[tuple[int, int], object]) -> dict[str, Any]:
        return {
            "urn": self.urn,
            "model": self.model,
            "props": [p.to_ui_dict(values.get((p.siid, p.piid))) for p in self.extended_properties],
            "events": [
                {"siid": g.siid, "name": g.name, "types": list(g.event_types)}
                for g in self.event_groups
            ],
        }


def _classify_property(
    *,
    stype: str,
    ptype: str,
    siid: int,
    piid: int,
    fmt: str,
    readable: bool,
    writable: bool,
    notifiable: bool,
    value_list: tuple[tuple[int, str], ...],
    value_range: tuple[float, float, float] | None,
) -> str:
    # Primary entities already handled by core switch/light/binary_sensor platforms
    if stype in ("switch", "outlet") and ptype == "on" and piid == 1:
        return "primary"
    if stype == "light" and (
        (ptype == "on" and piid == 1)
        or (ptype == "brightness" and piid == 2)
        or (ptype == "color-temperature" and piid == 3)
    ):
        return "primary"
    if stype in ("occupancy-sensor", "motion-sensor") and piid == 1 and "status" in ptype:
        return "primary"

    if stype in _SKIP_SERVICE_TYPES or ptype in _SKIP_PROP_TYPES:
        return ""
    if not (readable or writable or notifiable):
        return ""
    if fmt == "string":
        return ""

    if writable:
        if fmt == "bool":
            return "switch"
        if len(value_list) >= 2:
            return "select"
        if (
            (readable or notifiable)
            and value_range is not None
            and fmt in ("uint8", "int8", "uint16", "int16", "uint32", "int32", "float")
        ):
            lo, hi, _step = value_range
            if hi > lo and (hi - lo) <= _MAX_NUMERIC_SPAN:
                return "number"
        return ""

    # Read-only or notify-only telemetry
    if readable or notifiable:
        if fmt == "bool":
            return "binary_sensor"
        if len(value_list) >= 2:
            return "sensor"
        if fmt in ("uint8", "int8", "uint16", "int16", "uint32", "int32", "float"):
            if value_range is not None and (value_range[1] - value_range[0]) > 1_000_000:
                return ""
            return "sensor"
    return ""


def build_device_spec(compact: dict[str, Any], *, urn: str = "", model: str = "") -> MiotDeviceSpec:
    """Compile a compact (or raw `miot-spec.org`) spec dict into a `MiotDeviceSpec`."""
    if "services" in compact and "s" not in compact:
        compact = compact_raw_spec(compact)

    raw_svcs = compact.get("s") or []
    type_counts: dict[str, int] = {}
    for s in raw_svcs:
        st = str(s.get("t") or "")
        type_counts[st] = type_counts.get(st, 0) + 1

    switch_siids: list[int] = []
    props_map: dict[tuple[int, int], MiotSpecProperty] = {}
    ext_props: list[MiotSpecProperty] = []
    events_map: dict[tuple[int, int], MiotSpecEvent] = {}
    event_groups: list[MiotEventGroup] = []
    queryable_ext: list[tuple[int, int]] = []

    for s in raw_svcs:
        siid = int(s.get("i") or 0)
        stype = str(s.get("t") or "").strip().lower()
        sdesc = str(s.get("d") or "").strip()
        if siid <= 0 or not stype:
            continue
        multi = type_counts.get(stype, 0) > 1
        svc_label = _friendly_service_label(stype, sdesc, siid, multi)

        for p in s.get("p") or []:
            piid = int(p.get("i") or 0)
            ptype = str(p.get("t") or "").strip().lower()
            pdesc = str(p.get("d") or "").strip()
            fmt = str(p.get("f") or "").strip().lower()
            acc = str(p.get("a") or "").lower()
            if piid <= 0 or not ptype:
                continue
            readable = "r" in acc
            writable = "w" in acc
            notifiable = "n" in acc
            vl = _clean_value_list(p.get("vl"))
            vr_raw = p.get("vr")
            vr: tuple[float, float, float] | None = None
            if isinstance(vr_raw, (list, tuple)) and len(vr_raw) >= 2:
                try:
                    lo = float(vr_raw[0])
                    hi = float(vr_raw[1])
                    step = float(vr_raw[2]) if len(vr_raw) >= 3 and float(vr_raw[2]) > 0 else 1.0
                    vr = (lo, hi, step)
                except (ValueError, TypeError):
                    vr = None

            raw_unit = str(p.get("u") or "").strip().lower()
            mapped_unit, unit_dc = _UNIT_MAP.get(raw_unit, ("", None))
            dc = _PROP_DEVICE_CLASS.get(ptype, unit_dc)

            if stype in ("switch", "outlet") and ptype == "on" and piid == 1 and writable:
                switch_siids.append(siid)

            kind = _classify_property(
                stype=stype,
                ptype=ptype,
                siid=siid,
                piid=piid,
                fmt=fmt,
                readable=readable,
                writable=writable,
                notifiable=notifiable,
                value_list=vl,
                value_range=vr,
            )
            name = _friendly_prop_name(stype, sdesc, ptype, pdesc, siid, multi)
            is_cfg = (
                writable
                and kind in ("switch", "select", "number")
                and (stype in _CONFIG_SERVICE_TYPES or ptype in _CONFIG_PROP_TYPES)
            )
            prop = MiotSpecProperty(
                siid=siid,
                piid=piid,
                service_type=stype,
                service_desc=sdesc,
                prop_type=ptype,
                prop_desc=pdesc,
                fmt=fmt,
                readable=readable,
                writable=writable,
                notifiable=notifiable,
                unit=mapped_unit,
                device_class=dc,
                value_list=vl,
                value_range=vr,
                entity_kind=kind,
                name=name,
                is_config=is_cfg,
            )
            props_map[(siid, piid)] = prop
            if kind and kind != "primary" and len(ext_props) < _MAX_EXTENDED_PROPS:
                ext_props.append(prop)
                if readable and len(queryable_ext) < 10 and (
                    stype == "indicator-light"
                    or ptype in ("mode", "default-power-on-state", "night-mode", "relay-lock", "sensitivity", "no-one-determine-time")
                ):
                    queryable_ext.append((siid, piid))

        # Parse events on this service (skip internal-only services)
        if stype not in _SKIP_SERVICE_TYPES:
            svc_evts: list[MiotSpecEvent] = []
            seen_slugs: set[str] = set()
            slugs_ordered: list[str] = []
            for e in s.get("e") or []:
                eiid = int(e.get("i") or 0)
                etype = str(e.get("t") or "").strip().lower()
                edesc = str(e.get("d") or "").strip()
                if eiid <= 0 or not etype:
                    continue
                if etype in ("key-enter-learn-mode", "exit-learn-mode", "bound-keys-changed", "learn-success", "study-status"):
                    continue
                slug = _normalize_event_slug(etype)
                if slug in seen_slugs:
                    slug = f"{slug}_{eiid}"
                seen_slugs.add(slug)
                slugs_ordered.append(slug)
                ev_obj = MiotSpecEvent(
                    siid=siid,
                    eiid=eiid,
                    service_type=stype,
                    service_desc=sdesc,
                    event_type=etype,
                    event_desc=edesc,
                    slug=slug,
                    name=f"{svc_label}: {edesc or etype}",
                )
                events_map[(siid, eiid)] = ev_obj
                svc_evts.append(ev_obj)
            if svc_evts:
                grp_name = svc_label if "button" in svc_label.lower() or "sensor" in svc_label.lower() else f"{svc_label} Event"
                event_groups.append(
                    MiotEventGroup(
                        siid=siid,
                        service_type=stype,
                        name=grp_name,
                        events=tuple(svc_evts),
                        event_types=tuple(slugs_ordered),
                    )
                )

    return MiotDeviceSpec(
        urn=urn,
        model=model,
        switch_siids=tuple(sorted(set(switch_siids))),
        properties=props_map,
        extended_properties=tuple(ext_props),
        events=events_map,
        event_groups=tuple(event_groups),
        queryable_extended_props=tuple(queryable_ext),
    )


class MiotSpecRegistry:
    """Thread-safe MIoT-Spec catalog + live fetcher + persistent offline cache."""

    def __init__(self, *, base_url: str = _DEFAULT_BASE_URL) -> None:
        self._base_url = base_url.rstrip("/")
        self._lock = threading.RLock()
        self._catalog_loaded = False
        self._models_to_urn: dict[str, str] = {}
        self._bundled_templates: list[dict[str, Any]] = []
        self._bundled_urn_tpl: dict[str, int] = {}
        self._cached_compact: dict[str, dict[str, Any]] = {}  # urn -> compact dict
        self._compiled: dict[tuple[str, str], MiotDeviceSpec] = {}
        self._remote_instances_loaded = False
        self._dirty = False

    def _ensure_catalog_loaded(self) -> None:
        if self._catalog_loaded:
            return
        self._catalog_loaded = True
        here = Path(__file__).resolve().parent
        for fname in ("miot_mesh_catalog.json.gz", "_miot_mesh_catalog.json.gz"):
            cand = here / fname
            if cand.is_file():
                try:
                    raw = gzip.decompress(cand.read_bytes())
                    data = json.loads(raw.decode("utf-8"))
                    if isinstance(data, dict):
                        models = data.get("models")
                        if isinstance(models, dict):
                            self._models_to_urn.update({str(k).lower(): str(v) for k, v in models.items()})
                        tpls = data.get("templates")
                        if isinstance(tpls, list):
                            self._bundled_templates = tpls
                        ut = data.get("urn_tpl")
                        if isinstance(ut, dict):
                            self._bundled_urn_tpl = {str(k): int(v) for k, v in ut.items()}
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.debug("Failed loading bundled MIoT catalog %s: %s", cand.name, exc)
                break

    def preload_catalog(self) -> None:
        """Load the bundled offline MIoT catalog into memory (safe to run in an executor thread)."""
        with self._lock:
            self._ensure_catalog_loaded()

    @property
    def catalog_model_count(self) -> int:
        with self._lock:
            self._ensure_catalog_loaded()
            return len(self._models_to_urn)

    @property
    def bundled_spec_count(self) -> int:
        with self._lock:
            self._ensure_catalog_loaded()
            return len(self._bundled_urn_tpl)

    @property
    def dirty(self) -> bool:
        with self._lock:
            return self._dirty

    def load_cache_dict(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        with self._lock:
            models = data.get("models")
            if isinstance(models, dict):
                for k, v in models.items():
                    if k and v:
                        self._models_to_urn[str(k).lower()] = str(v)
            specs = data.get("specs")
            if isinstance(specs, dict):
                for urn, comp in specs.items():
                    if urn and isinstance(comp, dict) and "s" in comp:
                        self._cached_compact[str(urn)] = comp

    def export_cache_dict(self) -> dict[str, Any]:
        with self._lock:
            self._dirty = False
            # Only persist dynamically fetched specs (not bundled ones) to keep cache tiny
            extra_models = {
                m: u for m, u in self._models_to_urn.items()
                if u in self._cached_compact
            }
            return {
                "models": extra_models,
                "specs": dict(self._cached_compact),
            }

    def load_cache_file(self, path: Path) -> None:
        if not path.is_file() or path.is_symlink():
            return
        try:
            raw = path.read_bytes()
            if len(raw) <= 2 * 1024 * 1024:
                self.load_cache_dict(json.loads(raw.decode("utf-8")))
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("Failed loading MIoT cache %s: %s", path, exc)

    def save_cache_file(self, path: Path) -> None:
        payload = self.export_cache_dict()
        if not payload["specs"]:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
            try:
                try:
                    os.fchmod(fd, 0o600)
                    os.write(fd, data)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.replace(tmp, path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError as exc:
            _LOGGER.debug("Failed saving MIoT cache %s: %s", path, exc)

    def resolve_urn(self, model: str = "", urn: str = "") -> str:
        u = str(urn or "").strip()
        if u:
            return u
        m = str(model or "").strip().lower()
        if not m:
            return ""
        with self._lock:
            self._ensure_catalog_loaded()
            return self._models_to_urn.get(m, "")

    def get_cached_spec(self, *, model: str = "", urn: str = "") -> MiotDeviceSpec | None:
        """Zero-network lookup against memory, bundled offline catalog, and persisted cache."""
        m_low = str(model or "").strip().lower()
        with self._lock:
            self._ensure_catalog_loaded()
            eff_urn = str(urn or "").strip() or self._models_to_urn.get(m_low, "")
            if not eff_urn:
                return None
            cache_key = (eff_urn, m_low)
            if cache_key in self._compiled:
                return self._compiled[cache_key]
            comp = self._cached_compact.get(eff_urn)
            if comp is None:
                tpl_idx = self._bundled_urn_tpl.get(eff_urn)
                if tpl_idx is not None and 0 <= tpl_idx < len(self._bundled_templates):
                    comp = self._bundled_templates[tpl_idx]
            if comp is None:
                return None
            spec = build_device_spec(comp, urn=eff_urn, model=model or m_low)
            self._compiled[cache_key] = spec
            return spec

    def _http_get_json(self, url: str, *, timeout: float = 10.0, max_bytes: int = _MAX_SPEC_BYTES) -> dict[str, Any]:
        req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise RuntimeError("MIoT-Spec response exceeds size limit")
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise RuntimeError("unexpected MIoT-Spec JSON root")
        return obj

    def _ensure_remote_instances(self, *, timeout: float = 12.0) -> None:
        with self._lock:
            if self._remote_instances_loaded:
                return
        data = self._http_get_json(
            f"{self._base_url}/instances?status=released",
            timeout=timeout,
            max_bytes=_MAX_INSTANCES_BYTES,
        )
        insts = data.get("instances")
        if not isinstance(insts, list):
            return
        best: dict[str, tuple[int, str]] = {}
        for item in insts:
            if not isinstance(item, dict):
                continue
            m = str(item.get("model") or "").strip().lower()
            u = str(item.get("type") or "").strip()
            if not m or not u:
                continue
            parts = u.split(":")
            ver = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else 0
            if m not in best or ver >= best[m][0]:
                best[m] = (ver, u)
        with self._lock:
            for m, (_, u) in best.items():
                self._models_to_urn.setdefault(m, u)
            self._remote_instances_loaded = True

    def fetch_spec(
        self,
        *,
        model: str = "",
        urn: str = "",
        timeout: float = 10.0,
    ) -> MiotDeviceSpec | None:
        """Resolve a device spec from offline catalog/cache, falling back to `miot-spec.org`."""
        cached = self.get_cached_spec(model=model, urn=urn)
        if cached is not None:
            return cached

        m_low = str(model or "").strip().lower()
        eff_urn = self.resolve_urn(model=m_low, urn=urn)
        if not eff_urn and m_low:
            try:
                self._ensure_remote_instances(timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.debug("MIoT-Spec instances index fetch failed: %s", exc)
                return None
            eff_urn = self.resolve_urn(model=m_low)
        if not eff_urn:
            return None

        # Re-check cache in case URN resolved to a bundled spec
        cached = self.get_cached_spec(model=model, urn=eff_urn)
        if cached is not None:
            return cached

        try:
            q = urllib.parse.urlencode({"type": eff_urn})
            raw = self._http_get_json(f"{self._base_url}/instance?{q}", timeout=timeout)
            comp = compact_raw_spec(raw)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("MIoT-Spec fetch failed for %s (%s): %s", model, eff_urn, exc)
            return None

        spec = build_device_spec(comp, urn=eff_urn, model=model or m_low)
        with self._lock:
            self._cached_compact[eff_urn] = comp
            if m_low:
                self._models_to_urn[m_low] = eff_urn
            self._compiled[(eff_urn, m_low)] = spec
            self._dirty = True
        return spec


_DEFAULT_REGISTRY = MiotSpecRegistry()


def default_spec_registry() -> MiotSpecRegistry:
    """Return the process-wide shared `MiotSpecRegistry` instance."""
    return _DEFAULT_REGISTRY
