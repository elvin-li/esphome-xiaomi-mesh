"""Switch & plug entities for Xiaomi BLE Mesh 1..N gang switches."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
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
    entities: list[XiaomiMeshSwitch] = []
    for dev in coordinator.mesh.devices_by_did.values():
        if dev.category in ("switch", "plug"):
            channels = dev.switch_siids()
            for idx, siid in enumerate(channels):
                entities.append(XiaomiMeshSwitch(coordinator, dev, idx, siid, len(channels)))
    async_add_entities(entities)


class XiaomiMeshSwitch(SwitchEntity):
    """Single channel of a Xiaomi BLE Mesh switch or smart plug."""

    _attr_should_poll = False

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        dev: MeshDevice,
        elem_idx: int,
        siid: int | None = None,
        total_channels: int | None = None,
    ) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._siid = siid if siid is not None else (2 + elem_idx)
        total = total_channels if total_channels is not None else max(1, dev.ele_num)
        suffix = f" Ch{elem_idx + 1}" if total > 1 else ""
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_ch{self._siid}"
        self._attr_name = f"{dev.name or dev.did}{suffix}"
        self._attr_device_class = SwitchDeviceClass.OUTLET if dev.category == "plug" else SwitchDeviceClass.SWITCH
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, dev.did)},
            name=dev.name or dev.did,
            manufacturer="Xiaomi",
            model=dev.model or f"BLE Mesh ({dev.category})",
        )

    @property
    def is_on(self) -> bool | None:
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        if dev is None or (self._siid, 1) not in dev.last_values:
            return None
        return bool(dev.last_values[(self._siid, 1)])

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._coordinator.async_set_property(self._did, self._siid, 1, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._coordinator.async_set_property(self._did, self._siid, 1, False)
