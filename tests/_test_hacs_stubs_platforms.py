from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('.test_hacs_integration', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def _install_ha_entity_platform_stubs(_ns: dict) -> None:
    _reg, ha, ha_helpers, RestoreEntity = _ns['_reg'], _ns['ha'], _ns['ha_helpers'], _ns['RestoreEntity']
    ha_er = _reg("homeassistant.helpers.entity_registry", types.ModuleType("homeassistant.helpers.entity_registry"))

    class _FakeEntityRegistry:
        def __init__(self) -> None:
            self.entries: list[Any] = []

        def async_entries_for_device(self, device_id: str) -> list[Any]:
            return [e for e in self.entries if getattr(e, "device_id", "") == device_id]

        def async_entries_for_config_entry(self, config_entry_id: str) -> list[Any]:
            return [e for e in self.entries if getattr(e, "config_entry_id", "") == config_entry_id]

        def async_remove(self, entity_id: str) -> None:
            self.entries = [e for e in self.entries if getattr(e, "entity_id", "") != entity_id]

        def async_get_entity_id(self, domain: str, platform: str, unique_id: str) -> str | None:
            for e in self.entries:
                e_domain = getattr(e, "domain", "") or str(getattr(e, "entity_id", "")).split(".", 1)[0]
                e_plat = getattr(e, "platform", platform)
                if e_domain == domain and e_plat == platform and getattr(e, "unique_id", None) == unique_id:
                    return str(e.entity_id)
            return None

        def async_update_entity(self, entity_id: str, **kwargs: Any) -> Any:
            for e in self.entries:
                if getattr(e, "entity_id", "") == entity_id:
                    if "new_unique_id" in kwargs:
                        e.unique_id = kwargs["new_unique_id"]
                    if "name" in kwargs:
                        e.name = kwargs["name"]
                    if "icon" in kwargs:
                        e.icon = kwargs["icon"]
                    return e
            return None

        def async_validate_entity_ids(self, val: Any) -> list[str]:
            items = val if isinstance(val, (list, tuple)) else [val]
            by_id = {e.id: e.entity_id for e in self.entries if getattr(e, "id", None)}
            return [by_id.get(str(x), str(x)) for x in items]

    _fake_er = _FakeEntityRegistry()
    ha_er.RegistryEntry = object  # type: ignore[attr-defined]
    ha_er.async_get = lambda _hass: _fake_er  # type: ignore[attr-defined]
    ha_er.async_entries_for_device = lambda reg, dev_id: reg.async_entries_for_device(dev_id)  # type: ignore[attr-defined]
    ha_er.async_entries_for_config_entry = lambda reg, ce_id: reg.async_entries_for_config_entry(ce_id)  # type: ignore[attr-defined]
    ha_er.async_validate_entity_ids = lambda reg, val: reg.async_validate_entity_ids(val)  # type: ignore[attr-defined]
    ha_helpers.entity_registry = ha_er  # type: ignore[attr-defined]

    ha_hev = _reg("homeassistant.helpers.event", types.ModuleType("homeassistant.helpers.event"))
    state_listeners: dict[str, list[Any]] = {}

    def _track_state_change(_hass: Any, entity_ids: list[str], action_cb: Any) -> Any:
        for eid in entity_ids:
            state_listeners.setdefault(eid, []).append(action_cb)

        def _unsub() -> None:
            for eid in entity_ids:
                cbs = state_listeners.get(eid, [])
                if action_cb in cbs:
                    cbs.remove(action_cb)

        return _unsub

    ha_hev.async_track_state_change_event = _track_state_change  # type: ignore[attr-defined]
    ha_hev._listeners = state_listeners  # type: ignore[attr-defined]
    ha_helpers.event = ha_hev  # type: ignore[attr-defined]

    ha_trig = _reg("homeassistant.helpers.trigger", types.ModuleType("homeassistant.helpers.trigger"))
    ha_trig.TriggerActionType = Any  # type: ignore[attr-defined]
    ha_trig.TriggerInfo = dict  # type: ignore[attr-defined]
    ha_helpers.trigger = ha_trig  # type: ignore[attr-defined]

    ha_typ = _reg("homeassistant.helpers.typing", types.ModuleType("homeassistant.helpers.typing"))
    ha_typ.ConfigType = dict  # type: ignore[attr-defined]
    ha_helpers.typing = ha_typ  # type: ignore[attr-defined]

    ha_loader = _reg("homeassistant.loader", types.ModuleType("homeassistant.loader"))

    async def _async_get_integration(_hass: Any, _domain: str) -> Any:
        return SimpleNamespace(version="0.9.0")

    ha_loader.async_get_integration = _async_get_integration  # type: ignore[attr-defined]

    # homeassistant.components.*
    ha_comp = _reg("homeassistant.components", types.ModuleType("homeassistant.components"))
    ha_bt = _reg("homeassistant.components.bluetooth", types.ModuleType("homeassistant.components.bluetooth"))
    ha_bt.BluetoothServiceInfoBleak = object  # type: ignore[attr-defined]
    ha_bt.BluetoothChange = object  # type: ignore[attr-defined]
    ha_bt.BluetoothCallbackMatcher = lambda **kw: kw  # type: ignore[attr-defined]
    ha_bt.BluetoothScanningMode = SimpleNamespace(PASSIVE="passive")  # type: ignore[attr-defined]
    ha_bt.async_register_callback = lambda _hass, _cb, _m, _mode: (lambda: None)  # type: ignore[attr-defined]
    ha_bt.async_register_advertisement_callback = lambda _hass, _cb, _addr: (lambda: None)  # type: ignore[attr-defined]
    ha_bt.async_discovered_service_info = lambda _hass, connectable=True: ()  # type: ignore[attr-defined]
    ha_bt.async_scanner_count = lambda _hass, connectable=True: 1  # type: ignore[attr-defined]
    ha_bt.async_ble_device_from_address = lambda _hass, _mac, connectable=True: None  # type: ignore[attr-defined]
    ha_comp.bluetooth = ha_bt  # type: ignore[attr-defined]

    class _FakeBleakClient:
        pass

    bleak_mod = _reg("bleak", types.ModuleType("bleak"))
    bleak_mod.BleakClient = _FakeBleakClient  # type: ignore[attr-defined]

    brc_mod = _reg("bleak_retry_connector", types.ModuleType("bleak_retry_connector"))

    async def _default_establish_connection(_cls: Any, ble_dev: Any, _name: str, disconnected_callback: Any = None):
        raise RuntimeError(f"no stub BLE connection configured for {ble_dev}")

    brc_mod.establish_connection = _default_establish_connection  # type: ignore[attr-defined]
    brc_mod.BleakClientWithServiceCache = _FakeBleakClient  # type: ignore[attr-defined]

    class _BaseEntity:
        def async_on_remove(self, _fn: Any) -> None:
            return None

        def async_write_ha_state(self) -> None:
            return None

    ha_sw = _reg("homeassistant.components.switch", types.ModuleType("homeassistant.components.switch"))
    ha_sw.SwitchDeviceClass = SimpleNamespace(OUTLET="outlet", SWITCH="switch")  # type: ignore[attr-defined]
    ha_sw.SwitchEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_lt = _reg("homeassistant.components.light", types.ModuleType("homeassistant.components.light"))
    ha_lt.ATTR_BRIGHTNESS = "brightness"  # type: ignore[attr-defined]
    ha_lt.ATTR_COLOR_TEMP_KELVIN = "color_temp_kelvin"  # type: ignore[attr-defined]
    ha_lt.ATTR_COLOR_MODE = "color_mode"  # type: ignore[attr-defined]
    ha_lt.ATTR_EFFECT = "effect"  # type: ignore[attr-defined]
    ha_lt.ATTR_HS_COLOR = "hs_color"  # type: ignore[attr-defined]
    ha_lt.ATTR_RGB_COLOR = "rgb_color"  # type: ignore[attr-defined]

    class LightEntityFeature(IntFlag):
        EFFECT = 4
        FLASH = 8
        TRANSITION = 32

    class ColorMode(StrEnum):
        UNKNOWN = "unknown"
        ONOFF = "onoff"
        BRIGHTNESS = "brightness"
        COLOR_TEMP = "color_temp"
        HS = "hs"
        RGB = "rgb"

    ha_lt.LightEntityFeature = LightEntityFeature  # type: ignore[attr-defined]
    ha_lt.ColorMode = ColorMode  # type: ignore[attr-defined]
    ha_lt.LightEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_cl = _reg("homeassistant.components.climate", types.ModuleType("homeassistant.components.climate"))
    ha_cl.ATTR_CURRENT_TEMPERATURE = "current_temperature"  # type: ignore[attr-defined]
    ha_cl.ATTR_FAN_MODE = "fan_mode"  # type: ignore[attr-defined]
    ha_cl.ATTR_HVAC_MODE = "hvac_mode"  # type: ignore[attr-defined]

    class ClimateEntityFeature(IntFlag):
        TARGET_TEMPERATURE = 1
        FAN_MODE = 8
        TURN_OFF = 128
        TURN_ON = 256

    class HVACMode(StrEnum):
        OFF = "off"
        HEAT = "heat"
        COOL = "cool"
        HEAT_COOL = "heat_cool"
        AUTO = "auto"
        DRY = "dry"
        FAN_ONLY = "fan_only"

    ha_cl.ClimateEntityFeature = ClimateEntityFeature  # type: ignore[attr-defined]
    ha_cl.HVACMode = HVACMode  # type: ignore[attr-defined]
    ha_cl.ClimateEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_da = _reg("homeassistant.components.device_automation", types.ModuleType("homeassistant.components.device_automation"))

    class _TriggerSchemaBase:
        def __init__(self, schema: dict[str, Any] | None = None) -> None:
            self.schema = dict(schema or {})

        def extend(self, extra: dict[Any, Any]) -> Any:
            return sys.modules["voluptuous"].Schema({**self.schema, **extra})

        def __call__(self, data: Any) -> Any:
            return data

    ha_da.DEVICE_TRIGGER_BASE_SCHEMA = _TriggerSchemaBase()  # type: ignore[attr-defined]
    ha_comp.device_automation = ha_da  # type: ignore[attr-defined]

    ha_cv = _reg("homeassistant.components.cover", types.ModuleType("homeassistant.components.cover"))
    ha_cv.ATTR_CURRENT_POSITION = "current_position"  # type: ignore[attr-defined]
    ha_cv.ATTR_POSITION = "position"  # type: ignore[attr-defined]
    ha_cv.CoverDeviceClass = SimpleNamespace(CURTAIN="curtain", WINDOW="window", BLIND="blind", SHADE="shade")  # type: ignore[attr-defined]

    class CoverEntityFeature(IntFlag):
        OPEN = 1
        CLOSE = 2
        SET_POSITION = 4
        STOP = 8

    ha_cv.CoverEntityFeature = CoverEntityFeature  # type: ignore[attr-defined]
    ha_cv.CoverEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_sn = _reg("homeassistant.components.sensor", types.ModuleType("homeassistant.components.sensor"))
    ha_sn.SensorDeviceClass = SimpleNamespace(
        TEMPERATURE="temperature",
        HUMIDITY="humidity",
        BATTERY="battery",
        ILLUMINANCE="illuminance",
        DURATION="duration",
        DISTANCE="distance",
        CO2="carbon_dioxide",
        PM25="pm25",
        PM10="pm10",
        ATMOSPHERIC_PRESSURE="atmospheric_pressure",
        PRESSURE="pressure",
        POWER="power",
        VOLTAGE="voltage",
        ENERGY="energy",
        CURRENT="current",
        WEIGHT="weight",
        MOISTURE="moisture",
        CONDUCTIVITY="conductivity",
        VOLATILE_ORGANIC_COMPOUNDS="volatile_organic_compounds",
        VOLATILE_ORGANIC_COMPOUNDS_PARTS="volatile_organic_compounds_parts",
        ENUM="enum",
    )  # type: ignore[attr-defined]
    ha_sn.DEVICE_CLASS_UNITS = {  # type: ignore[attr-defined]
        "temperature": {"°C", "°F", "K"},
        "humidity": {"%"},
        "battery": {"%"},
        "illuminance": {"lx"},
        "duration": {"s", "min", "h"},
        "distance": {"m", "cm", "mm"},
        "carbon_dioxide": {"ppm"},
        "pm25": {"μg/m³"},
        "pm10": {"μg/m³"},
        "atmospheric_pressure": {"hPa", "Pa", "kPa", "bar"},
        "pressure": {"hPa", "Pa", "kPa", "bar"},
        "power": {"W", "kW"},
        "voltage": {"V", "mV"},
        "energy": {"Wh", "kWh"},
        "current": {"A", "mA"},
        "weight": {"kg", "g", "lb", "oz"},
        "moisture": {"%"},
        "conductivity": {"µS/cm", "μS/cm", "mS/cm"},
        "volatile_organic_compounds": {"μg/m³", "mg/m³"},
        "volatile_organic_compounds_parts": {"ppb", "ppm"},
    }
    ha_sn.SensorStateClass = SimpleNamespace(
        MEASUREMENT="measurement",
        TOTAL_INCREASING="total_increasing",
    )  # type: ignore[attr-defined]
    @dataclass(frozen=True)
    class SensorEntityDescription:
        key: str
        translation_key: str | None = None
        device_class: Any = None
        native_unit_of_measurement: str | None = None
        state_class: Any = None
        suggested_display_precision: int | None = None
        entity_category: Any = None
        icon: str | None = None

    ha_sn.SensorEntityDescription = SensorEntityDescription  # type: ignore[attr-defined]
    ha_sn.SensorEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_bs = _reg("homeassistant.components.binary_sensor", types.ModuleType("homeassistant.components.binary_sensor"))
    ha_bs.BinarySensorDeviceClass = SimpleNamespace(
        OCCUPANCY="occupancy",
        DOOR="door",
        LIGHT="light",
        LOCK="lock",
        MOISTURE="moisture",
        PROBLEM="problem",
        SMOKE="smoke",
        TAMPER="tamper",
        VIBRATION="vibration",
        GAS="gas",
        BATTERY="battery",
        POWER="power",
        RUNNING="running",
    )  # type: ignore[attr-defined]

    @dataclass(frozen=True)
    class BinarySensorEntityDescription:
        key: str
        translation_key: str | None = None
        device_class: Any = None
        entity_category: Any = None
        icon: str | None = None

    ha_bs.BinarySensorEntityDescription = BinarySensorEntityDescription  # type: ignore[attr-defined]
    ha_bs.BinarySensorEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_sel = _reg("homeassistant.components.select", types.ModuleType("homeassistant.components.select"))
    ha_sel.SelectEntity = _BaseEntity  # type: ignore[attr-defined]

    ha_num = _reg("homeassistant.components.number", types.ModuleType("homeassistant.components.number"))
    ha_num.NumberEntity = _BaseEntity  # type: ignore[attr-defined]
    ha_num.NumberDeviceClass = SimpleNamespace(
        DURATION="duration",
        DISTANCE="distance",
        TEMPERATURE="temperature",
        ILLUMINANCE="illuminance",
        POWER="power",
        VOLTAGE="voltage",
        CURRENT="current",
        ENERGY="energy",
        BATTERY="battery",
        HUMIDITY="humidity",
    )  # type: ignore[attr-defined]
    ha_num.NumberMode = SimpleNamespace(AUTO="auto", BOX="box", SLIDER="slider")  # type: ignore[attr-defined]
    ha_num.DEVICE_CLASS_UNITS = dict(ha_sn.DEVICE_CLASS_UNITS)  # type: ignore[attr-defined]

    ha_diag = _reg("homeassistant.components.diagnostics", types.ModuleType("homeassistant.components.diagnostics"))
    ha_diag.REDACTED = "**REDACTED**"  # type: ignore[attr-defined]

    def _stub_redact(data: Any, to_redact: Any) -> Any:
        if isinstance(data, dict):
            return {
                k: ("**REDACTED**" if (k in to_redact and v not in (None, "", [], {})) else _stub_redact(v, to_redact))
                for k, v in data.items()
            }
        if isinstance(data, list):
            return [_stub_redact(x, to_redact) for x in data]
        return data

    ha_diag.async_redact_data = _stub_redact  # type: ignore[attr-defined]
    ha_comp.diagnostics = ha_diag  # type: ignore[attr-defined]

    ha_sh = _reg("homeassistant.components.system_health", types.ModuleType("homeassistant.components.system_health"))
    ha_sh.SystemHealthRegistration = object  # type: ignore[attr-defined]
    ha_comp.system_health = ha_sh  # type: ignore[attr-defined]

    ha_ev = _reg("homeassistant.components.event", types.ModuleType("homeassistant.components.event"))

    class _FakeEventEntity(_BaseEntity):
        async def async_added_to_hass(self) -> None:
            return None

        def _trigger_event(self, event_type: str, event_attributes: dict[str, Any] | None = None) -> None:
            triggered = getattr(self, "triggered_events", None)
            if triggered is None:
                triggered = []
                self.triggered_events = triggered
            triggered.append((event_type, dict(event_attributes or {})))

    ha_ev.ATTR_EVENT_TYPE = "event_type"  # type: ignore[attr-defined]
    ha_ev.ATTR_EVENT_TYPES = "event_types"  # type: ignore[attr-defined]
    ha_ev.EventDeviceClass = SimpleNamespace(
        BUTTON="button",
        DOORBELL="doorbell",
        MOTION="motion",
    )  # type: ignore[attr-defined]
    ha_ev.EventEntity = _FakeEventEntity  # type: ignore[attr-defined]

