"""Number entities for MIoT-Spec numeric settings (indicator brightness, radar distance, timers, etc.)."""
from __future__ import annotations

from homeassistant.components.number import NumberEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from ._entity_base import (
    config_entity_category,
    iter_spec_properties,
    mesh_device_info,
    prune_unexposed_keys,
)
from ._mesh_crypto import MeshDevice
from ._miot_spec import MiotSpecProperty
from .const import DOMAIN
from .coordinator import XiaomiMeshCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: XiaomiMeshCoordinator = hass.data[DOMAIN][entry.entry_id]
    created: set[tuple[str, int, int]] = set()

    @callback
    def _discover_numbers() -> None:
        prune_unexposed_keys(coordinator, created, lambda k: k[0])
        new_entities: list[XiaomiMeshSpecNumber] = []
        for dev, prop in iter_spec_properties(coordinator, "number"):
            key = (dev.did, prop.siid, prop.piid)
            if key in created:
                continue
            created.add(key)
            new_entities.append(XiaomiMeshSpecNumber(coordinator, dev, prop))
        if new_entities:
            async_add_entities(new_entities)

    _discover_numbers()
    entry.async_on_unload(coordinator.async_add_listener(_discover_numbers))


class XiaomiMeshSpecNumber(RestoreEntity, NumberEntity):
    """Writable MIoT-Spec numeric property exposed as a Home Assistant `number` entity."""

    _attr_should_poll = False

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
        self._attr_name = f"{dev.name or dev.did} {prop.name}"
        if prop.value_range is not None:
            self._attr_native_min_value = prop.value_range[0]
            self._attr_native_max_value = prop.value_range[1]
            self._attr_native_step = prop.value_range[2]
        if prop.unit:
            self._attr_native_unit_of_measurement = prop.unit
        self._attr_entity_category = config_entity_category(prop.is_config)
        self._attr_device_info = mesh_device_info(dev)

    @property
    def available(self) -> bool:
        return self._coordinator.mesh.devices_by_did.get(self._did) is not None

    @property
    def native_value(self) -> float | None:
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        key = (self._prop.siid, self._prop.piid)
        if dev is not None and key in dev.last_values:
            try:
                return float(dev.last_values[key])  # type: ignore[arg-type]
            except (ValueError, TypeError):
                return None
        return self._restored

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            try:
                self._restored = float(last.state)
            except ValueError:
                pass
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))

    async def async_set_native_value(self, value: float) -> None:
        wire_val: int | float = float(value) if self._prop.fmt == "float" else int(round(value))
        ok, reason = await self._coordinator.async_set_property_detailed(
            self._did,
            self._prop.siid,
            self._prop.piid,
            wire_val,
        )
        if not ok:
            raise HomeAssistantError(f"Failed to set {self._attr_name} to {wire_val}: {reason}")
