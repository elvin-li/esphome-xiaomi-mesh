"""Number entities for MIoT-Spec numeric settings (indicator brightness, radar distance, timers, etc.)."""
from __future__ import annotations

import math

from homeassistant.components import number as ha_number
from homeassistant.components.number import NumberEntity
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .core import XiaomiMeshConfigEntry, XiaomiMeshCoordinator, mesh_device_info
from .core._entity_base import (
    XiaomiMeshEntityMixin,
    async_setup_mesh_platform,
    collect_new_spec_entities,
    entity_category_from_spec,
)
from .mesh import MeshDevice, MiotSpecProperty


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XiaomiMeshConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    created: set[tuple[str, int, int]] = set()
    async_setup_mesh_platform(
        entry,
        async_add_entities,
        lambda: collect_new_spec_entities(coordinator, "number", created, XiaomiMeshSpecNumber),
    )


class XiaomiMeshSpecNumber(XiaomiMeshEntityMixin, RestoreEntity, NumberEntity):
    """Writable MIoT-Spec numeric property exposed as a Home Assistant `number` entity."""

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        dev: MeshDevice,
        prop: MiotSpecProperty,
    ) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._prop = prop
        self._restored: float | None = None
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_spec_num_{prop.siid}_{prop.piid}"
        self._attr_name = prop.name
        if prop.value_range is not None:
            self._attr_native_min_value = prop.value_range[0]
            self._attr_native_max_value = prop.value_range[1]
            self._attr_native_step = prop.value_range[2]
        if prop.unit:
            self._attr_native_unit_of_measurement = prop.unit
        dc_enum = getattr(ha_number, "NumberDeviceClass", None)
        if prop.device_class and dc_enum is not None:
            dc = getattr(dc_enum, prop.device_class.upper(), None)
            dc_units = getattr(ha_number, "DEVICE_CLASS_UNITS", None)
            if dc is not None and dc_units and dc in dc_units:
                allowed = {str(x) if x is not None else None for x in dc_units[dc]}
                if (prop.unit or None) not in allowed:
                    dc = None
            if dc is not None:
                self._attr_device_class = dc
        mode_enum = getattr(ha_number, "NumberMode", None)
        if prop.number_mode and mode_enum is not None:
            mode = getattr(mode_enum, prop.number_mode.upper(), None)
            if mode is not None:
                self._attr_mode = mode
        self._attr_entity_category = entity_category_from_spec(prop)
        if prop.icon:
            self._attr_icon = prop.icon
        self._attr_device_info = mesh_device_info(dev)

    @property
    def native_value(self) -> float | None:
        dev = self._dev
        key = (self._prop.siid, self._prop.piid)
        if dev is not None and key in dev.last_values:
            self._restored = None
            try:
                val = float(dev.last_values[key])  # type: ignore[arg-type]
                return val if math.isfinite(val) else None
            except (ValueError, TypeError):
                return None
        return self._restored

    def _state_snapshot(self) -> tuple[bool, float | None]:
        return (self.available, self.native_value)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            try:
                val = float(last.state)
                if math.isfinite(val):
                    self._restored = val
            except ValueError:
                pass
        self._subscribe_mesh_updates()

    async def async_set_native_value(self, value: float) -> None:
        try:
            wire_val = self._prop.clamp_value(value)
        except (ValueError, TypeError) as exc:
            raise HomeAssistantError(f"Invalid value {value!r} for {self._attr_name}: {exc}") from exc
        ok, reason = await self._coordinator.async_set_property_detailed(
            self._did,
            self._prop.siid,
            self._prop.piid,
            wire_val,
        )
        if not ok:
            raise HomeAssistantError(f"Failed to set {self._attr_name} to {wire_val}: {reason}")
