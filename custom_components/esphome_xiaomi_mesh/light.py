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
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from ._mesh_crypto import MeshDevice
from .const import DOMAIN
from .coordinator import XiaomiMeshCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: XiaomiMeshCoordinator = hass.data[DOMAIN][entry.entry_id]
    created: set[str] = set()

    @callback
    def _discover_lights() -> None:
        for did in list(created):
            dev_cur = coordinator.mesh.devices_by_did.get(did)
            if dev_cur is None or not coordinator.is_device_exposed(dev_cur):
                created.discard(did)
        new_entities: list[XiaomiMeshLight] = []
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev) or dev.category not in ("light", "dimmer", "cct_light"):
                continue
            if dev.did in created:
                continue
            created.add(dev.did)
            new_entities.append(XiaomiMeshLight(coordinator, dev))
        if new_entities:
            async_add_entities(new_entities)

    _discover_lights()
    entry.async_on_unload(coordinator.async_add_listener(_discover_lights))


class XiaomiMeshLight(RestoreEntity, LightEntity):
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
    def available(self) -> bool:
        return self._dev is not None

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
        try:
            pct = max(0, min(100, int(round(float(dev.last_values[(2, 2)])))))  # type: ignore[arg-type]
        except (ValueError, TypeError):
            return None
        return int(round(pct * 255 / 100))

    @property
    def color_temp_kelvin(self) -> int | None:
        if self._attr_color_mode != ColorMode.COLOR_TEMP:
            return None
        dev = self._dev
        if dev is None or (2, 3) not in dev.last_values:
            return None
        try:
            return max(2700, min(6500, int(round(float(dev.last_values[(2, 3)])))))  # type: ignore[arg-type]
        except (ValueError, TypeError):
            return None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        dev = self._dev
        if dev is not None and (2, 1) not in dev.last_values:
            last = await self.async_get_last_state()
            if last is not None and last.state in (STATE_ON, STATE_OFF):
                dev.last_values[(2, 1)] = last.state == STATE_ON
                bri = last.attributes.get(ATTR_BRIGHTNESS)
                if bri is not None and (2, 2) not in dev.last_values:
                    try:
                        dev.last_values[(2, 2)] = max(1, min(100, int(round(int(bri) * 100 / 255))))
                    except (ValueError, TypeError):
                        pass
                ct = last.attributes.get(ATTR_COLOR_TEMP_KELVIN)
                if self._attr_color_mode == ColorMode.COLOR_TEMP and ct is not None and (2, 3) not in dev.last_values:
                    try:
                        dev.last_values[(2, 3)] = max(2700, min(6500, int(round(float(ct)))))
                    except (ValueError, TypeError):
                        pass
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))

    async def async_turn_on(self, **kwargs: Any) -> None:
        if ATTR_BRIGHTNESS in kwargs:
            pct = max(1, min(100, int(round(int(kwargs[ATTR_BRIGHTNESS]) * 100 / 255))))
            ok, reason = await self._coordinator.async_set_property_detailed(self._did, 2, 2, pct)
            if not ok:
                raise HomeAssistantError(f"Failed to set brightness on {self._attr_name}: {reason}")
        if ATTR_COLOR_TEMP_KELVIN in kwargs and self._attr_color_mode == ColorMode.COLOR_TEMP:
            ok, reason = await self._coordinator.async_set_property_detailed(
                self._did, 2, 3, int(kwargs[ATTR_COLOR_TEMP_KELVIN])
            )
            if not ok:
                raise HomeAssistantError(f"Failed to set color temp on {self._attr_name}: {reason}")
        ok, reason = await self._coordinator.async_set_property_detailed(self._did, 2, 1, True)
        if not ok:
            raise HomeAssistantError(f"Failed to turn on {self._attr_name}: {reason}")

    async def async_turn_off(self, **kwargs: Any) -> None:
        ok, reason = await self._coordinator.async_set_property_detailed(self._did, 2, 1, False)
        if not ok:
            raise HomeAssistantError(f"Failed to turn off {self._attr_name}: {reason}")
