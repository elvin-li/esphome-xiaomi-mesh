"""Select entities for MIoT-Spec enum settings (switch mode, power-on state, sensitivity, backlight, etc.)."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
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
    def _discover_selects() -> None:
        prune_unexposed_keys(coordinator, created, lambda k: k[0])
        new_entities: list[XiaomiMeshSpecSelect] = []
        for dev, prop in iter_spec_properties(coordinator, "select"):
            key = (dev.did, prop.siid, prop.piid)
            if key in created:
                continue
            created.add(key)
            new_entities.append(XiaomiMeshSpecSelect(coordinator, dev, prop))
        if new_entities:
            async_add_entities(new_entities)

    _discover_selects()
    entry.async_on_unload(coordinator.async_add_listener(_discover_selects))


class XiaomiMeshSpecSelect(RestoreEntity, SelectEntity):
    """Writable MIoT-Spec enum property exposed as a Home Assistant `select` entity."""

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
        self._restored: str | None = None
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_spec_sel_{prop.siid}_{prop.piid}"
        self._attr_name = f"{dev.name or dev.did} {prop.name}"
        self._attr_options = prop.option_labels()
        self._attr_entity_category = config_entity_category(prop.is_config)
        self._attr_device_info = mesh_device_info(dev)

    @property
    def available(self) -> bool:
        return self._coordinator.mesh.devices_by_did.get(self._did) is not None

    @property
    def current_option(self) -> str | None:
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        key = (self._prop.siid, self._prop.piid)
        if dev is not None and key in dev.last_values:
            return self._prop.label_for_value(dev.last_values[key])
        return self._restored

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
            if last.state in self._attr_options:
                self._restored = last.state
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))

    async def async_select_option(self, option: str) -> None:
        raw_val = self._prop.value_for_label(option)
        if raw_val is None:
            raise HomeAssistantError(f"Unsupported option {option!r} for {self._attr_name}")
        ok, reason = await self._coordinator.async_set_property_detailed(
            self._did,
            self._prop.siid,
            self._prop.piid,
            raw_val,
        )
        if not ok:
            raise HomeAssistantError(f"Failed to set {self._attr_name} to {option}: {reason}")
