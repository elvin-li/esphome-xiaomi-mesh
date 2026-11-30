"""Light entities for Xiaomi BLE Mesh lights, dimmers & CCT ceiling lamps."""
from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from ._mesh_crypto import MeshDevice
from .const import DOMAIN
from .coordinator import XiaomiMeshCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: XiaomiMeshCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [
        XiaomiMeshLight(coordinator, dev)
        for dev in coordinator.mesh.devices_by_did.values()
        if dev.category in ("light", "dimmer", "cct_light")
    ]
    async_add_entities(entities)


class XiaomiMeshLight(LightEntity):
    """Xiaomi BLE Mesh Light / Dimmer / CCT Light entity."""

    _attr_should_poll = False
    _attr_min_color_temp_kelvin = 2700
    _attr_max_color_temp_kelvin = 6500

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_light"
        self._attr_name = dev.name or dev.did
        if dev.category == "cct_light":
            self._attr_supported_color_modes = {ColorMode.COLOR_TEMP}
            self._attr_color_mode = ColorMode.COLOR_TEMP
        else:
            self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
            self._attr_color_mode = ColorMode.BRIGHTNESS
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.did)},
            name=dev.name or dev.did,
            manufacturer="Xiaomi",
            model=dev.model or f"BLE Mesh ({dev.category})",
        )

    @property
    def _dev(self) -> MeshDevice | None:
        return self._coordinator.mesh.devices_by_did.get(self._did)

    @property
    def is_on(self) -> bool | None:
        dev = self._dev
        if dev is None or (2, 1) not in dev.last_values:
            return None
        return bool(dev.last_values[(2, 1)])

    @property
    def brightness(self) -> int | None:
        dev = self._dev
        if dev is None or (2, 2) not in dev.last_values:
            return None
        pct = max(0, min(100, int(dev.last_values[(2, 2)])))  # type: ignore[arg-type]
        return int(round(pct * 255 / 100))

    @property
    def color_temp_kelvin(self) -> int | None:
        dev = self._dev
        if dev is None or (2, 3) not in dev.last_values:
            return None
        return int(dev.last_values[(2, 3)])  # type: ignore[arg-type]

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))

    async def async_turn_on(self, **kwargs: Any) -> None:
        if ATTR_BRIGHTNESS in kwargs:
            pct = max(1, min(100, int(round(int(kwargs[ATTR_BRIGHTNESS]) * 100 / 255))))
            await self._coordinator.async_set_property(self._did, 2, 2, pct)
        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            await self._coordinator.async_set_property(self._did, 2, 3, int(kwargs[ATTR_COLOR_TEMP_KELVIN]))
        await self._coordinator.async_set_property(self._did, 2, 1, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._coordinator.async_set_property(self._did, 2, 1, False)
