"""Switch & plug entities for Xiaomi BLE Mesh 1..N gang switches."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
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
    created: set[tuple[str, int]] = set()

    @callback
    def _discover_switches() -> None:
        for did, siid in list(created):
            dev_cur = coordinator.mesh.devices_by_did.get(did)
            if dev_cur is None or not coordinator.is_device_exposed(dev_cur):
                created.discard((did, siid))
        new_entities: list[XiaomiMeshSwitch] = []
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev) or dev.category not in ("switch", "plug"):
                continue
            channels = dev.switch_siids()
            for idx, siid in enumerate(channels):
                key = (dev.did, siid)
                if key in created:
                    continue
                created.add(key)
                new_entities.append(XiaomiMeshSwitch(coordinator, dev, idx, siid, len(channels)))
        if new_entities:
            async_add_entities(new_entities)

    _discover_switches()
    entry.async_on_unload(coordinator.async_add_listener(_discover_switches))


class XiaomiMeshSwitch(RestoreEntity, SwitchEntity):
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
    def available(self) -> bool:
        return self._coordinator.mesh.devices_by_did.get(self._did) is not None

    @property
    def is_on(self) -> bool | None:
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        if dev is None or (self._siid, 1) not in dev.last_values:
            return None
        return bool(dev.last_values[(self._siid, 1)])

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        dev = self._coordinator.mesh.devices_by_did.get(self._did)
        if dev is not None and (self._siid, 1) not in dev.last_values:
            last = await self.async_get_last_state()
            if last is not None and last.state in (STATE_ON, STATE_OFF):
                dev.last_values[(self._siid, 1)] = last.state == STATE_ON
        self.async_on_remove(self._coordinator.async_add_listener(self.async_write_ha_state))

    async def async_turn_on(self, **kwargs: Any) -> None:
        ok, reason = await self._coordinator.async_set_property_detailed(self._did, self._siid, 1, True)
        if not ok:
            raise HomeAssistantError(f"Failed to turn on {self._attr_name}: {reason}")

    async def async_turn_off(self, **kwargs: Any) -> None:
        ok, reason = await self._coordinator.async_set_property_detailed(self._did, self._siid, 1, False)
        if not ok:
            raise HomeAssistantError(f"Failed to turn off {self._attr_name}: {reason}")
