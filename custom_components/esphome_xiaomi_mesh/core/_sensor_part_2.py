from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module('..sensor', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class XiaomiMeshSpecSensor(XiaomiMeshEntityMixin, RestoreEntity, SensorEntity):
    """Read-only MIoT-Spec telemetry/enum sensor with HA-validated unit, device & state classes."""

    _coalesce_window_s = _NUMERIC_SENSOR_COALESCE_S
    _unrecorded_attributes = XiaomiMeshEntityMixin._unrecorded_attributes | frozenset({"full_value"})

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        dev: MeshDevice,
        prop: MiotSpecProperty,
    ) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._prop = prop
        self._is_enum = bool(prop.value_list)
        self._restored: object = None
        self._attr_unique_id = entity_unique_id(
            coordinator, f"{dev.did}_spec_s_{prop.siid}_{prop.piid}"
        )
        self._attr_name = prop.name
        self._attr_entity_category = entity_category_from_spec(prop)
        if prop.icon:
            self._attr_icon = prop.icon

        if self._is_enum:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = prop.option_labels()
            self._attr_native_unit_of_measurement = None
            self._attr_state_class = None
        else:
            raw_unit = prop.unit or None
            unit = _UNIT_NORMALIZATIONS.get(raw_unit, raw_unit) if raw_unit is not None else None
            dc = getattr(SensorDeviceClass, prop.device_class.upper(), None) if prop.device_class else None
            if dc is not None:
                allowed = _allowed_sensor_units(dc)
                if allowed is not None and unit not in allowed:
                    dc = None
            self._attr_device_class = dc
            self._attr_native_unit_of_measurement = unit
            if prop.suggested_display_precision is not None:
                self._attr_suggested_display_precision = prop.suggested_display_precision
            if prop.state_class and prop.device_class not in ("date", "timestamp", "enum"):
                sc = getattr(SensorStateClass, prop.state_class.upper(), None)
                if sc is not None:
                    self._attr_state_class = sc

        self._attr_device_info = mesh_device_info(
            dev, default_model="BLE Mesh Sensor" if dev.category == "sensor" else None
        )

    def _raw_live(self) -> tuple[bool, Any]:
        dev = self._dev
        key = (self._prop.siid, self._prop.piid)
        if dev is not None and key in dev.last_values:
            self._restored = None
            return True, dev.last_values[key]
        return False, None

    @property
    def native_value(self) -> Any:
        has_live, raw = self._raw_live()
        if not has_live:
            return self._restored
        if self._is_enum:
            # Return None for unmapped raw ints so HA Core ENUM validation never raises ValueError
            return self._prop.label_for_value(raw)
        if isinstance(raw, float) and not math.isfinite(raw):
            return None
        scaled = self._prop.apply_scale(raw)
        cleaned = clean_float(
            scaled,
            precision=self._prop.suggested_display_precision,
            device_class=self._prop.device_class,
        )
        return _truncate_state(cleaned)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        has_live, raw = self._raw_live()
        val = raw if has_live else self._restored
        if isinstance(val, str) and len(val) > _MAX_STATE_LEN:
            return {"full_value": val}
        return None

    def _state_snapshot(self) -> Any:
        return typed_state_snapshot(self.available, self.native_value)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            if self._is_enum:
                opts = getattr(self, "_attr_options", None) or self._prop.option_labels()
                if last.state in opts:
                    self._restored = last.state
            else:
                parsed = parse_restored_number(str(last.attributes.get("full_value") or last.state))
                if getattr(self, "_attr_state_class", None) is not None:
                    if isinstance(parsed, (int, float)) and not isinstance(parsed, bool) and math.isfinite(float(parsed)):
                        self._restored = clean_float(
                            parsed,
                            precision=self._prop.suggested_display_precision,
                            device_class=self._prop.device_class,
                        )
                else:
                    self._restored = parsed
        self._subscribe_mesh_updates()
