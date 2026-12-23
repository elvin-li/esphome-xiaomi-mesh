from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.miot_spec', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_LOGGER = logging.getLogger(__name__)
_DEFAULT_BASE_URL = "https://miot-spec.org/miot-spec-v2"
_DEVICE_URN_PREFIX = "urn:miot-spec-v2:device:"
_MAX_SPEC_BYTES = 512 * 1024
_MAX_INSTANCES_BYTES = 8 * 1024 * 1024
_MAX_EXTENDED_PROPS = 24
_MAX_NUMERIC_SPAN = 100_000
_INT_FORMATS = frozenset({"uint8", "int8", "uint16", "int16", "uint32", "int32"})
_NUMERIC_FORMATS = _INT_FORMATS | frozenset({"float"})
_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "uint8": (0, 0xFF),
    "int8": (-128, 127),
    "uint16": (0, 0xFFFF),
    "int16": (-32768, 32767),
    "uint32": (0, 0xFFFFFFFF),
    "int32": (-2147483648, 2147483647),
}
_CURTAIN_SERVICE_TYPES = frozenset({"curtain", "window-opener", "motor-controller"})
_CURTAIN_PRIMARY_PROPS = frozenset({"motor-control", "target-position", "current-position", "status"})
_CLIMATE_SERVICE_TYPES = frozenset(
    {"air-conditioner", "thermostat", "heater", "ptc-bath-heater", "bath-heater"}
)
_CLIMATE_PRIMARY_PROPS = frozenset({"on", "mode", "target-temperature", "fan-level", "soft-wind"})
_LIGHT_PRIMARY_PROPS = frozenset({"on", "brightness", "color-temperature"})
_SENSOR_DEVICE_TYPES = frozenset(
    {
        "occupancy-sensor",
        "motion-sensor",
        "magnet-sensor",
        "illumination-sensor",
        "temperature-humidity-sensor",
        "smoke-sensor",
        "gas-sensor",
        "water-leak-sensor",
    }
)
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
        "femote-pairing",
        "remote-control-management",
        "wireless-remote",
    }
)
_SKIP_PROP_TYPES = frozenset(
    {
        "fault",
        "reset-device",
        "factory-reset",
        "parameter-reset",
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
        "del-remote",
        "sw-icon",
        "user-text",
        "remote-control-list",
        "debug-mode",
    }
)
_CONFIG_SERVICE_TYPES = frozenset(
    {
        "indicator-light",
        "vendor",
        "vandor",
        "config",
        "gateway",
        "yeelight-scene",
        "scenes",
        "power-change",
        "power-protect",
        "toggle",
        "switch-ext",
        "backlight",
        "back-light",
        "backlight-mode-ii",
        "lock-parameter",
        "setting",
        "screen-set",
        "occupancy-config",
        "switch-mode",
        "radar-range",
        "mianchu-config",
        "default",
        "alarm",
    }
)
_CONFIG_PROP_TYPES = frozenset(
    {
        "mode",
        "setmode",
        "power-on-state",
        "power-off-memory",
        "power-value",
        "physical-controls-locked",
        "interlock",
        "flex-switch",
        "jog-enable",
        "jog",
        "inching",
        "motor-reverse",
        "child-lock",
        "button-lock",
        "key-lock",
        "alarm",
        "beep",
        "buzzer",
        "remote-switch",
        "anti-flicker",
        "brightness",
        "sensitivity",
        "delay-off",
        "hasonetime",
        "gradient-duration",
        "compatible",
        "status-save",
        "radar-function-onoff",
        "approach-event-onoff",
        "human-trigger-lv",
        "distance-display-en",
        "external-switch",
        "anti-mistouch",
    }
)
_CONFIG_PROP_PREFIXES = (
    "night-mode",
    "indicator",
    "backlight",
    "delay-",
    "off-delay",
    "default-",
    "lock-",
    "flexible-",
    "flex-",
)
_CONFIG_PROP_SUFFIXES = (
    "-mode",
    "-delay",
    "-time",
    "-lock",
    "-locked",
    "-sensitivity",
    "-distance",
)
_DIAGNOSTIC_PROP_TYPES = frozenset(
    {
        "battery",
        "battery-level",
        "charging-state",
        "vol",
        "error",
        "mesh-reachable",
        "type-recognition",
        "power-consumption-accumulation-way",
    }
)
_DIAGNOSTIC_KEYWORDS = (
    "rssi",
    "signal",
    "firmware",
    "radar-ver",
    "wiring",
    "fault",
    "voltage",
    "device-type",
)
_TOTAL_INCREASING_PROPS = frozenset(
    {
        "power-consumption",
        "electric-quantity",
        "filter-used-time",
        "total-energy",
        "energy-consumption",
    }
)
# Case-sensitive SI prefix overrides evaluated before lowercase _UNIT_MAP lookup
_UNIT_CASE_MAP: dict[str, tuple[str, str | None]] = {
    "mW": ("mW", "power"),
    "MW": ("MW", "power"),
    "mWh": ("mWh", "energy"),
    "MWh": ("MWh", "energy"),
    "kV": ("kV", "voltage"),
    "μV": ("μV", "voltage"),
    "uV": ("μV", "voltage"),
    "μA": ("μA", "current"),
    "uA": ("μA", "current"),
    "dBm": ("dBm", "signal_strength"),
    "dB": ("dB", "signal_strength"),
    "Pa": ("Pa", "pressure"),
    "hPa": ("hPa", "atmospheric_pressure"),
    "kPa": ("kPa", "pressure"),
    "Hz": ("Hz", "frequency"),
    "kHz": ("kHz", "frequency"),
}
_UNIT_MAP: dict[str, tuple[str, str | None]] = {
    "percentage": ("%", None),
    "%": ("%", None),
    "celsius": ("°C", "temperature"),
    "°c": ("°C", "temperature"),
    "fahrenheit": ("°F", "temperature"),
    "°f": ("°F", "temperature"),
    "kelvin": ("K", None),
    "lux": ("lx", "illuminance"),
    "lx": ("lx", "illuminance"),
    "seconds": ("s", "duration"),
    "second": ("s", "duration"),
    "s": ("s", "duration"),
    "minutes": ("min", "duration"),
    "minute": ("min", "duration"),
    "min": ("min", "duration"),
    "hours": ("h", "duration"),
    "hour": ("h", "duration"),
    "h": ("h", "duration"),
    "days": ("d", "duration"),
    "day": ("d", "duration"),
    "d": ("d", "duration"),
    "ms": ("ms", "duration"),
    "milliseconds": ("ms", "duration"),
    "millisecond": ("ms", "duration"),
    "μs": ("μs", "duration"),
    "us": ("μs", "duration"),
    "microseconds": ("μs", "duration"),
    "metre": ("m", "distance"),
    "meter": ("m", "distance"),
    "m": ("m", "distance"),
    "cm": ("cm", "distance"),
    "centimetre": ("cm", "distance"),
    "centimeter": ("cm", "distance"),
    "mm": ("mm", "distance"),
    "millimetre": ("mm", "distance"),
    "millimeter": ("mm", "distance"),
    "km": ("km", "distance"),
    "watt": ("W", "power"),
    "kilowatt": ("kW", "power"),
    "milliwatt": ("mW", "power"),
    "w": ("W", "power"),
    "kw": ("kW", "power"),
    "volt": ("V", "voltage"),
    "millivolt": ("mV", "voltage"),
    "mv": ("mV", "voltage"),
    "v": ("V", "voltage"),
    "ampere": ("A", "current"),
    "amp": ("A", "current"),
    "milliampere": ("mA", "current"),
    "ma": ("mA", "current"),
    "a": ("A", "current"),
    "kwh": ("kWh", "energy"),
    "wh": ("Wh", "energy"),
    "mwh": ("mWh", "energy"),
    "arcdegrees": ("°", None),
    "degree": ("°", None),
    "degrees": ("°", None),
    "°": ("°", None),
    "ppm": ("ppm", None),
    "ppb": ("ppb", None),
    "mg/m3": ("mg/m³", None),
    "mg/m³": ("mg/m³", None),
    "ug/m3": ("μg/m³", None),
    "ug/m³": ("μg/m³", None),
    "μg/m3": ("μg/m³", None),
    "μg/m³": ("μg/m³", None),
    "rgb": ("", None),
}
_PROP_DEVICE_CLASS: dict[str, str] = {
    "battery-level": "battery",
    "battery": "battery",
    "temperature": "temperature",
    "target-temperature": "temperature",
    "relative-humidity": "humidity",
    "humidity": "humidity",
    "illumination": "illuminance",
    "illuminance": "illuminance",
    "body-distance": "distance",
    "electric-power": "power",
    "power-consumption": "energy",
    "electric-quantity": "energy",
    "voltage": "voltage",
    "vol": "voltage",
    "electric-current": "current",
    "rssi": "signal_strength",
    "signal-strength": "signal_strength",
    "co2-density": "carbon_dioxide",
    "co2": "carbon_dioxide",
    "pm25-density": "pm25",
    "pm10-density": "pm10",
    "tvoc-density": "volatile_organic_compounds",
}
_DEFAULT_CLASS_UNIT: dict[str, str] = {
    "energy": "kWh",
    "power": "W",
    "voltage": "V",
    "current": "A",
    "illuminance": "lx",
    "distance": "m",
    "temperature": "°C",
    "humidity": "%",
    "battery": "%",
    "duration": "s",
    "signal_strength": "dBm",
    "carbon_dioxide": "ppm",
    "pm25": "μg/m³",
    "pm10": "μg/m³",
    "volatile_organic_compounds": "μg/m³",
    "volatile_organic_compounds_parts": "ppb",
}
# Allowed unit sets aligned with Home Assistant 2026.9+ DEVICE_CLASS_UNITS
_CLASS_UNITS: dict[str, frozenset[str]] = {
    "temperature": frozenset({"°C", "°F", "K"}),
    "humidity": frozenset({"%"}),
    "battery": frozenset({"%"}),
    "illuminance": frozenset({"lx"}),
    "duration": frozenset({"d", "h", "min", "ms", "s", "μs"}),
    "distance": frozenset({"cm", "ft", "in", "km", "m", "mi", "mm", "nmi", "yd"}),
    "power": frozenset({"GW", "MW", "TW", "W", "kW", "mW"}),
    "voltage": frozenset({"MV", "V", "kV", "mV", "μV"}),
    "energy": frozenset(
        {"GJ", "GWh", "Gcal", "J", "MJ", "MWh", "Mcal", "TWh", "Wh", "cal", "kJ", "kWh", "kcal", "mWh", "thm"}
    ),
    "current": frozenset({"A", "mA", "μA"}),
    "signal_strength": frozenset({"dB", "dBm"}),
    "pressure": frozenset({"Pa", "atm", "bar", "cbar", "hPa", "inHg", "inH₂O", "kPa", "mPa", "mbar", "mmHg", "psi"}),
    "atmospheric_pressure": frozenset(
        {"Pa", "atm", "bar", "cbar", "hPa", "inHg", "inH₂O", "kPa", "mPa", "mbar", "mmHg", "psi"}
    ),
    "frequency": frozenset({"Hz", "kHz", "MHz", "GHz"}),
    "carbon_dioxide": frozenset({"ppm"}),
    "pm25": frozenset({"μg/m³"}),
    "pm10": frozenset({"μg/m³"}),
    "volatile_organic_compounds": frozenset({"μg/m³", "mg/m³"}),
    "volatile_organic_compounds_parts": frozenset({"ppb", "ppm"}),
}
_PRIMARY_TELEMETRY_CLASSES = frozenset(
    {"temperature", "humidity", "illuminance", "distance", "power", "energy", "carbon_dioxide", "pm25", "pm10"}
)
_PRIMARY_BINARY_CLASSES = frozenset(
    {"occupancy", "motion", "door", "window", "opening", "moisture", "smoke", "gas", "safety"}
)
_ICON_BY_PROP: dict[str, str] = {
    "night-mode": "mdi:weather-night",
    "relay-lock": "mdi:lock",
    "smart-lock": "mdi:lock",
    "child-lock": "mdi:lock",
    "anti-flicker": "mdi:lightbulb-auto",
    "wiring-method": "mdi:electric-switch",
    "sensitivity": "mdi:tune",
    "backlight": "mdi:television-ambient-light",
    "default-power-on-state": "mdi:power-settings",
    "power-on-state": "mdi:power-settings",
    "default-state": "mdi:power-settings",
    "device-type": "mdi:chip",
    "mode": "mdi:cog",
    "setmode": "mdi:cog",
    "flex-switch": "mdi:toggle-switch-variant",
    "flexible-mode": "mdi:toggle-switch-variant",
}
_RESERVED_RE = re.compile(r"^(reserved|none|null|unused|保留|预留)$", re.IGNORECASE)
_PLACEHOLDER_DESC_RE = re.compile(r"^(n/?a|none|null|-+)$", re.IGNORECASE)
_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_NON_ALNUM_RE = re.compile(r"[\s\-_]+")
_ASCII_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)+$")
_SERVICE_SUFFIX_RE = re.compile(r"\s+Service$", re.IGNORECASE)
_LABEL_PAREN_RE = re.compile(r"\s*[（(]([^（）()]+)[）)]")
_LABEL_BITMASK_RE = re.compile(
    r"(?:[，,;；:\s]+字节(?:\s*\[|\d|$)|[，,;；:\s]*字节\s*\[|[，,;；:\s]*(?<![a-z])bit\d+\s*[-:：]?|^字节(?:\s*\[|\d|$)|^(?<![a-z])bit\d+\s*[-:：]?).*$",
    re.IGNORECASE,
)
_LABEL_TRAILING_NOTE_RE = re.compile(r"[，,]\s*(?:单位|單位|即|上报|上報|格式|范围|範圍|注[:：]|例如).*$")
_LABEL_PRESENCE_ENUM_RE = re.compile(r"[，,;；:\s]*无人\s*0\s*[,，;；/\s]*有人\s*1\s*[-~～]\s*\d+.*$")
_LABEL_FAULT_ENUM_RE = re.compile(
    r"^((?:.*[^\d])?)[，,;；:\s]*0\s*[:：]\s*(?:无故障|正常|无)\s*[,，;；\s]*1\s*[-~～]\s*\d+\s*[:：]?\s*(?:具体)?(.+?)\s*$"
)
_LABEL_TRAILING_ENUM_RE = re.compile(
    r"(?:[，,;；:\s]+|(?<=[^\d\s]))0\s*[:：]\s*[^;；,，\s]+(?:[;；,，\s]+\d+\s*[:：]\s*[^;；,，\s]+)+.*$"
)
_LABEL_ENUM_PAIR_RE = re.compile(r"(\d+)\s*[:：]\s*([^;；,，\s]+)")
_LABEL_BIT_MARKER_RE = re.compile(r"(?<![a-z])bit(?:\d|\b)", re.IGNORECASE)
_LABEL_NOISY_MARKERS = ("字节", "极客", "0:", "0：", "1-")
_LABEL_CODE_PREFIX_RE = re.compile(r"^[A-Z]\d+[a-z]?\.\s*")
_LABEL_TRAILING_EXTRA_RE = re.compile(
    r"(?:：按照bit.*|：同上.*|：0：无人.*|，累计\d+小时.*|，水泵暂停\d+分钟.*|"
    r"，0表示关闭.*|-0恢复默认.*|\s+0-1分钟\s+1-3分钟.*|\s*1:电量低于.*|：?\s*0:普通状态.*)$"
)
_LABEL_SPACES_RE = re.compile(r"\s{2,}")
_LABEL_LEADING_ENUM_RE = re.compile(r"^0\s*[:：]")
_LABEL_REMOTE_CMD_RE = re.compile(r"遥控cmd\b", re.IGNORECASE)
_LABEL_PPC_FILTER_RE = re.compile(r"PPC复合滤芯\s+\d+滤芯剩余寿命")
_LABEL_RO_FILTER_RE = re.compile(r"RO反渗透滤芯\s+\d+滤芯剩余寿命")
def _is_noisy_paren(inner: str) -> bool:
    if len(inner) > 8:
        return True
    if any(m in inner for m in _LABEL_NOISY_MARKERS):
        return True
    return bool(_LABEL_BIT_MARKER_RE.search(inner))
def clean_spec_label(raw: str) -> str:
    """Strip developer and engineering annotations from a localized MIoT spec label."""
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s:
        return ""
    orig = s
    s = _LABEL_CODE_PREFIX_RE.sub("", s).strip()
    s = _LABEL_PAREN_RE.sub(lambda m: "" if _is_noisy_paren(m.group(1).strip()) else m.group(0), s).strip()
    s = _LABEL_BITMASK_RE.sub("", s).strip()
    s = _LABEL_TRAILING_NOTE_RE.sub("", s).strip()
    s = _LABEL_TRAILING_EXTRA_RE.sub("", s).strip()
    s = _LABEL_PRESENCE_ENUM_RE.sub("", s).strip()
    fault_m = _LABEL_FAULT_ENUM_RE.match(s)
    if fault_m:
        prefix = fault_m.group(1).strip(" \t\r\n:：,，;；")
        s = prefix or fault_m.group(2).strip()
    else:
        s = _LABEL_TRAILING_ENUM_RE.sub("", s).strip()
        if _LABEL_LEADING_ENUM_RE.match(s):
            pairs = _LABEL_ENUM_PAIR_RE.findall(s)
            if len(pairs) >= 2:
                labels = [lbl.strip() for _, lbl in pairs if lbl.strip()]
                s = "/".join(labels) if (2 <= len(labels) <= 3 and sum(len(x) for x in labels) <= 12) else ""
    s = _LABEL_SPACES_RE.sub(" ", s).strip()
    s = _LABEL_REMOTE_CMD_RE.sub("遥控指令", s)
    s = _LABEL_PPC_FILTER_RE.sub("PPC复合滤芯剩余寿命", s)
    s = _LABEL_RO_FILTER_RE.sub("RO反渗透滤芯剩余寿命", s)
    if s != orig:
        s = s.strip(" \t\r\n:：,，;；")
    return s
@lru_cache(maxsize=1)
def _user_agent() -> str:
    """Resolve package version dynamically for HTTP requests."""
    try:
        from . import __version__ as pkg_ver  # type: ignore[attr-defined]

        if pkg_ver:
            return f"esphome-xiaomi-mesh/{pkg_ver}"
    except ImportError:
        pass
    here = Path(__file__).resolve().parent
    for manifest in (here.parent / "manifest.json", here / "manifest.json"):
        if manifest.is_file():
            try:
                ver = _json_loads(manifest.read_text(encoding="utf-8")).get("version")
                if ver:
                    return f"esphome-xiaomi-mesh/{ver}"
            except (OSError, ValueError):
                pass
    return "esphome-xiaomi-mesh/0.12.7"
_SLEEPY_KEYWORDS = (
    "sensor",
    "remote",
    "button",
    "knob",
    "wireless",
    "magnet",
    "motion",
    "occupancy",
    "contact",
    "water",
    "leak",
    "smoke",
    "gas",
    "lock",
    "door",
    "doorbell",
    "cateye",
    "weather",
    "temp",
    "hum",
)
_MAINS_OCCUPANCY_MODELS = frozenset({
    "090615.sensor_occupy.mw",
    "090615.sensor_occupy.xw",
    "ainice.sensor_occupy.rd",
    "izq.sensor_occupy.24",
    "izq.sensor_occupy.24n",
    "lemesh.sensor_occupy.s3",
    "linp.sensor_occupy.es4b",
    "linp.sensor_occupy.hb01",
    "lumi.motion.ac01",
    "lumi.sensor_occupy.acn01",
    "lumi.sensor_occupy.agl1",
    "lxun.sensor_occupy.cz01",
    "merryt.sensor_occupy.m1",
    "mipin.sensor_occupy.mc2",
    "mirsz.sensor_occupy.h01",
    "qjiang.sensor_occupy.qj",
    "rhj.sensor_occupy.l730",
    "rhj.sensor_occupy.l730a",
    "xhuan.sensor_occupy.s01",
    "xiaomi.sensor_occupy.p1",
    "yeelink.sensor_occupy.1",
    "yeelink.sensor_occupy.a",
    "zywjw.sensor_occupy.c01",
})
_MAINS_OCCUPANCY_PREFIXES: tuple[str, ...] = ()
_MAINS_KEYWORDS = (
    "light",
    "lamp",
    "bulb",
    "ceil",
    "panel",
    "strip",
    "wall",
    "outlet",
    "plug",
    "socket",
    "curtain",
    "motor",
    "relay",
    "switch",
)
