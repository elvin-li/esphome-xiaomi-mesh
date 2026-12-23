from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('..sensor', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_MAX_STATE_LEN = 255
PARALLEL_UPDATES = 0
_SENSOR_DC_UNITS_SRC: Any = None
_SENSOR_DC_UNITS_CACHE: dict[Any, set[str | None]] = {}
def _allowed_sensor_units(dc: SensorDeviceClass) -> set[str | None] | None:
    global _SENSOR_DC_UNITS_SRC, _SENSOR_DC_UNITS_CACHE
    dc_map = ha_sensor.DEVICE_CLASS_UNITS
    if dc_map is not _SENSOR_DC_UNITS_SRC:
        _SENSOR_DC_UNITS_SRC = dc_map
        _SENSOR_DC_UNITS_CACHE = {
            key: {str(x) if x is not None else None for x in vals}
            for key, vals in dc_map.items()
        }
    return _SENSOR_DC_UNITS_CACHE.get(dc)
_UNIT_NORMALIZATIONS: dict[str, str] = {
    "ug/m3": CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
    "µg/m³": CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
    "µS/cm": "μS/cm",
    "uS/cm": "μS/cm",
}
_MIBEACON_SENSOR_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="temperature",
        translation_key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="humidity",
        translation_key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="battery",
        translation_key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="illuminance",
        translation_key="illuminance",
        device_class=SensorDeviceClass.ILLUMINANCE,
        native_unit_of_measurement=LIGHT_LUX,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="no_motion_seconds",
        translation_key="no_motion_seconds",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="action",
        translation_key="action",
    ),
)
_DYNAMIC_MIBEACON_SENSOR_DESCRIPTIONS: tuple[tuple[SensorEntityDescription, str], ...] = (
    (
        SensorEntityDescription(
            key="co2",
            translation_key="co2",
            device_class=SensorDeviceClass.CO2,
            native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        "co2",
    ),
    (
        SensorEntityDescription(
            key="pressure",
            translation_key="pressure",
            device_class=SensorDeviceClass.ATMOSPHERIC_PRESSURE,
            native_unit_of_measurement=UnitOfPressure.HPA,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
        ),
        "pressure",
    ),
    (
        SensorEntityDescription(
            key="pm25",
            translation_key="pm25",
            device_class=SensorDeviceClass.PM25,
            native_unit_of_measurement=CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        "pm25",
    ),
    (
        SensorEntityDescription(
            key="pm10",
            translation_key="pm10",
            device_class=SensorDeviceClass.PM10,
            native_unit_of_measurement=CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        "pm10",
    ),
    (
        SensorEntityDescription(
            key="voltage",
            translation_key="voltage",
            device_class=SensorDeviceClass.VOLTAGE,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=3,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        "voltage",
    ),
    (
        SensorEntityDescription(
            key="occupancy_distance_m",
            translation_key="distance",
            device_class=SensorDeviceClass.DISTANCE,
            native_unit_of_measurement=UnitOfLength.METERS,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
        ),
        "distance",
    ),
    (
        SensorEntityDescription(
            key="has_someone_seconds",
            translation_key="has_someone_seconds",
            device_class=SensorDeviceClass.DURATION,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        "has_someone_seconds",
    ),
    (
        SensorEntityDescription(
            key="lock_action",
            translation_key="lock_action",
        ),
        "lock_action",
    ),
    (
        SensorEntityDescription(
            key="lock_method",
            translation_key="lock_method",
        ),
        "lock_method",
    ),
    (
        SensorEntityDescription(
            key="lock_key_id",
            translation_key="lock_key_id",
        ),
        "lock_key_id",
    ),
    (
        SensorEntityDescription(
            key="lock_position",
            translation_key="lock_position",
            icon="mdi:door",
        ),
        "lock_position",
    ),
    (
        SensorEntityDescription(
            key="lock_error",
            translation_key="lock_error",
            icon="mdi:lock-alert",
        ),
        "lock_error",
    ),
    (
        SensorEntityDescription(
            key="weight",
            translation_key="weight",
            device_class=SensorDeviceClass.WEIGHT,
            native_unit_of_measurement=UnitOfMass.KILOGRAMS,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
        ),
        "weight",
    ),
    (
        SensorEntityDescription(
            key="weight_non_stabilized",
            translation_key="weight_non_stabilized",
            device_class=SensorDeviceClass.WEIGHT,
            native_unit_of_measurement=UnitOfMass.KILOGRAMS,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        "weight_non_stabilized",
    ),
    (
        SensorEntityDescription(
            key="impedance",
            translation_key="impedance",
            native_unit_of_measurement="Ω",
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
            icon="mdi:omega",
        ),
        "impedance",
    ),
    (
        SensorEntityDescription(
            key="heart_rate",
            translation_key="heart_rate",
            native_unit_of_measurement="bpm",
            state_class=SensorStateClass.MEASUREMENT,
            icon="mdi:heart-pulse",
        ),
        "heart_rate",
    ),
    (
        SensorEntityDescription(
            key="soil_moisture",
            translation_key="soil_moisture",
            device_class=SensorDeviceClass.MOISTURE,
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        "soil_moisture",
    ),
    (
        SensorEntityDescription(
            key="conductivity",
            translation_key="conductivity",
            device_class=SensorDeviceClass.CONDUCTIVITY,
            native_unit_of_measurement=UnitOfConductivity.MICROSIEMENS_PER_CM,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        "conductivity",
    ),
    (
        SensorEntityDescription(
            key="consumable",
            translation_key="consumable",
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            icon="mdi:percent",
        ),
        "consumable",
    ),
    (
        SensorEntityDescription(
            key="formaldehyde",
            translation_key="formaldehyde",
            native_unit_of_measurement=CONCENTRATION_MILLIGRAMS_PER_CUBIC_METER,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=3,
            icon="mdi:molecule",
        ),
        "formaldehyde",
    ),
    (
        SensorEntityDescription(
            key="toothbrush_score",
            translation_key="toothbrush_score",
            state_class=SensorStateClass.MEASUREMENT,
            icon="mdi:star-outline",
        ),
        "toothbrush_score",
    ),
    (
        SensorEntityDescription(
            key="toothbrush_counter",
            translation_key="toothbrush_counter",
            state_class=SensorStateClass.TOTAL_INCREASING,
            icon="mdi:counter",
        ),
        "toothbrush_counter",
    ),
    (
        SensorEntityDescription(
            key="power",
            translation_key="power",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
        ),
        "power",
    ),
    (
        SensorEntityDescription(
            key="energy",
            translation_key="energy",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            state_class=SensorStateClass.TOTAL_INCREASING,
            suggested_display_precision=3,
        ),
        "energy",
    ),
    (
        SensorEntityDescription(
            key="tvoc",
            translation_key="tvoc",
            device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS,
            native_unit_of_measurement=CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        "tvoc",
    ),
    (
        SensorEntityDescription(
            key="dewpoint",
            translation_key="dewpoint",
            device_class=SensorDeviceClass.TEMPERATURE,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
        ),
        "dewpoint",
    ),
)
_DEFAULT_MESH_SENSOR_PROPS: tuple[tuple[int, int, str], ...] = (
    (2, 2, "Prop 2:2"),
    (2, 3, "Prop 2:3"),
    (2, 4, "Prop 2:4"),
    (3, 1, "Prop 3:1"),
)
def _truncate_state(val: Any) -> Any:
    if isinstance(val, str) and len(val) > _MAX_STATE_LEN:
        return val[: _MAX_STATE_LEN - 3] + "..."
    return val
async def async_setup_entry(
    hass: HomeAssistant,
    entry: XiaomiMeshConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    created_mesh_events: set[str] = set()
    created_mesh_props: set[tuple[str, int, int]] = set()
    created_spec_sensors: set[tuple[str, int, int]] = set()
    created_dyn_mibeacon: set[tuple[str, str]] = set()

    initial: list[SensorEntity] = [XiaomiMeshProxyStatusSensor(coordinator, entry.entry_id)]

    def _collect_mesh_sensors() -> list[SensorEntity]:
        prune_unexposed_keys(coordinator, created_mesh_events, lambda did: did)
        prune_unexposed_keys(coordinator, created_mesh_props, lambda k: k[0])
        target: list[SensorEntity] = []
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev):
                continue
            has_spec_events = bool(dev.spec is not None and dev.spec.event_groups)
            if (dev.category == "sensor" or has_spec_events or dev.last_event) and dev.did not in created_mesh_events:
                created_mesh_events.add(dev.did)
                target.append(XiaomiMeshEventSensor(coordinator, dev))
            if dev.category != "sensor":
                continue
            spec_prop_keys = (
                {(p.siid, p.piid) for p in dev.spec.extended_properties}
                if dev.spec is not None
                else set()
            )
            if dev.spec is None:
                for siid, piid, label in _DEFAULT_MESH_SENSOR_PROPS:
                    if (dev.did, siid, piid) not in created_mesh_props:
                        created_mesh_props.add((dev.did, siid, piid))
                        target.append(XiaomiMeshPropertySensor(coordinator, dev, siid, piid, label))
            is_occ_dev = is_occupancy_sensor_device(model=dev.model, urn=dev.urn, spec=dev.spec)
            for siid, piid in list(dev.last_values.keys()):
                if (
                    ((siid, piid) == (2, 1) and is_occ_dev)
                    or (siid, piid) in spec_prop_keys
                    or (dev.did, siid, piid) in created_mesh_props
                ):
                    continue
                created_mesh_props.add((dev.did, siid, piid))
                target.append(XiaomiMeshPropertySensor(coordinator, dev, siid, piid, f"Prop {siid}:{piid}"))

        target.extend(
            collect_new_spec_entities(coordinator, "sensor", created_spec_sensors, XiaomiMeshSpecSensor)
        )
        for key in list(created_dyn_mibeacon):
            if key[0] not in coordinator.mibeacon_keys:
                created_dyn_mibeacon.discard(key)
        for mac, meta in list(coordinator.mibeacon_keys.items()):
            dev_name = str(meta.get("name") or f"MiBeacon {mac[-5:]}")
            dev_model = str(meta.get("model") or "")
            mac_flat = mac.replace(":", "").lower()
            for desc in _MIBEACON_SENSOR_DESCRIPTIONS:
                if not coordinator.mibeacon_has_key(mac, desc.key):
                    continue
                dkey = (mac, desc.key)
                if dkey in created_dyn_mibeacon:
                    continue
                created_dyn_mibeacon.add(dkey)
                target.append(
                    XiaomiMiBeaconSensor(
                        coordinator,
                        mac,
                        dev_name,
                        desc,
                        model=dev_model,
                    )
                )
            for desc, uid_suffix in _DYNAMIC_MIBEACON_SENSOR_DESCRIPTIONS:
                if not coordinator.mibeacon_has_key(mac, desc.key):
                    continue
                dkey = (mac, desc.key)
                if dkey in created_dyn_mibeacon:
                    continue
                created_dyn_mibeacon.add(dkey)
                target.append(
                    XiaomiMiBeaconSensor(
                        coordinator,
                        mac,
                        dev_name,
                        desc,
                        unique_id=entity_unique_id(coordinator, f"mb_{mac_flat}_{uid_suffix}"),
                        model=dev_model,
                    )
                )
        return target

    async_setup_mesh_platform(entry, async_add_entities, _collect_mesh_sensors, initial_entities=initial)
class XiaomiMeshEventSensor(XiaomiMeshEntityMixin, RestoreEntity, SensorEntity):
    """Exposes BLE Mesh MIoT events (`0xC8`/`0xCB`) and recent `siid:piid` readings."""

    _attr_force_update = True
    _attr_translation_key = "event"
    _attr_icon = "mdi:radar"
    _unrecorded_attributes = XiaomiMeshEntityMixin._unrecorded_attributes | frozenset(
        {"values", "address", "mac", "full_value"}
    )

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._restored: str | None = None
        self._attr_unique_id = entity_unique_id(coordinator, f"{dev.did}_event")
        self._attr_device_info = mesh_device_info(dev, default_model="BLE Mesh Sensor")

    def _raw_event(self) -> str | None:
        dev = self._dev
        if dev is not None and dev.last_event:
            self._restored = None
            return dev.last_event
        return self._restored

    @property
    def native_value(self) -> str | None:
        raw = self._raw_event()
        return _truncate_state(raw) if raw is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        dev = self._dev
        if dev is None:
            return {}
        attrs: dict[str, object] = {
            "values": {f"{s}:{p}": v for (s, p), v in dev.last_values.items()},
            "address": f"0x{dev.pri_address:04X}",
            "mac": dev.mac,
        }
        raw = self._raw_event()
        if isinstance(raw, str) and len(raw) > _MAX_STATE_LEN:
            attrs["full_value"] = raw
        return attrs

    def _state_snapshot(self) -> tuple[bool, str | None]:
        return (self.available, self.native_value)

    @callback
    def _on_mesh_event(self, did: str, _siid: int, _eiid: int, _evt: dict) -> None:
        if did == self._did and self._can_write_state():
            self._last_snapshot = self._state_snapshot()
            self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            self._restored = str(last.attributes.get("full_value") or last.state)
        self._subscribe_mesh_updates()
        self.async_on_remove(
            self._coordinator.async_add_event_listener(self._on_mesh_event, did=self._did)
        )
class XiaomiMeshPropertySensor(XiaomiMeshEntityMixin, RestoreEntity, SensorEntity):
    """Numeric/raw MIoT `siid:piid` property sensor for BLE Mesh sensors without a bundled spec."""

    _coalesce_window_s = _NUMERIC_SENSOR_COALESCE_S
    _unrecorded_attributes = XiaomiMeshEntityMixin._unrecorded_attributes | frozenset({"full_value"})

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice, siid: int, piid: int, label: str) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._siid = siid
        self._piid = piid
        self._restored: object = None
        self._attr_unique_id = entity_unique_id(coordinator, f"{dev.did}_p_{siid}_{piid}")
        self._attr_name = label
        self._attr_device_info = mesh_device_info(dev, default_model="BLE Mesh Sensor")

    def _raw_value(self) -> Any:
        dev = self._dev
        if dev is not None and (self._siid, self._piid) in dev.last_values:
            self._restored = None
            return dev.last_values[(self._siid, self._piid)]
        return self._restored

    @property
    def native_value(self) -> Any:
        val = self._raw_value()
        if isinstance(val, float) and not math.isfinite(val):
            return None
        return _truncate_state(clean_float(val))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        val = self._raw_value()
        if isinstance(val, str) and len(val) > _MAX_STATE_LEN:
            return {"full_value": val}
        return None

    def _state_snapshot(self) -> Any:
        return typed_state_snapshot(self.available, self.native_value)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            self._restored = parse_restored_number(str(last.attributes.get("full_value") or last.state))
        self._subscribe_mesh_updates()
