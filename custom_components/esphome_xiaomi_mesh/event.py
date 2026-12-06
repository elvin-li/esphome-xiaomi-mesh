"""Event entities for MIoT-Spec wireless button, motion & doorbell events."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .core import (
    XiaomiMeshConfigEntry,
    XiaomiMeshCoordinator,
    mesh_device_info,
    prune_unexposed_keys,
)
from .core._entity_base import XiaomiMeshEntityMixin, async_setup_mesh_platform
from .mesh import MeshDevice, MiotEventGroup

_IGNORED_EVENT_TYPES = frozenset({"", "na", "n_a", "n/a"})


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XiaomiMeshConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    created: set[tuple[str, int]] = set()

    def _collect_events() -> list[XiaomiMeshEventEntity]:
        prune_unexposed_keys(coordinator, created, lambda k: k[0])
        new_entities: list[XiaomiMeshEventEntity] = []
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev) or dev.spec is None:
                continue
            for grp in dev.spec.event_groups:
                key = (dev.did, grp.siid)
                if key in created:
                    continue
                created.add(key)
                new_entities.append(XiaomiMeshEventEntity(coordinator, dev, grp))
        return new_entities

    async_setup_mesh_platform(entry, async_add_entities, _collect_events)


class XiaomiMeshEventEntity(XiaomiMeshEntityMixin, EventEntity):
    """Home Assistant `event` entity triggered on incoming MIoT `0xC8`/`0xCB` events."""

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        dev: MeshDevice,
        group: MiotEventGroup,
    ) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._group = group
        self._eiid_to_event = {
            ev.eiid: ev
            for ev in group.events
            if ev.slug.strip().lower() not in _IGNORED_EVENT_TYPES
        }
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_ev_{group.siid}"
        self._attr_name = group.name
        self._attr_event_types = [
            et for et in group.event_types if et.strip().lower() not in _IGNORED_EVENT_TYPES
        ]
        dc_name = getattr(group, "device_class", "")
        if not dc_name:
            for ev in group.events:
                if getattr(ev, "event_device_class", ""):
                    dc_name = ev.event_device_class
                    break
        if dc_name:
            dc = getattr(EventDeviceClass, dc_name.upper(), None)
            if dc is not None:
                self._attr_device_class = dc
        elif group.service_type in ("switch-sensor", "switch", "gateway"):
            self._attr_device_class = EventDeviceClass.BUTTON
        self._attr_device_info = mesh_device_info(dev)

    @callback
    def _on_mesh_event(self, did: str, siid: int, eiid: int, ev_out: dict[str, Any]) -> None:
        if did != self._did or siid != self._group.siid:
            return
        ev_spec = self._eiid_to_event.get(eiid)
        if ev_spec is None:
            return
        attrs: dict[str, Any] = {
            "siid": siid,
            "eiid": eiid,
            "data_hex": str(ev_out.get("data_hex") or ""),
            "received_at": datetime.now(UTC).isoformat(),
        }
        raw_args = ev_out.get("arguments") or ev_out.get("args")
        if isinstance(raw_args, dict):
            for k, v in raw_args.items():
                attrs[f"arg_{k}"] = v
        elif isinstance(raw_args, (list, tuple)):
            for idx, item in enumerate(raw_args):
                if isinstance(item, dict) and "piid" in item and "value" in item:
                    attrs[f"arg_{item['piid']}"] = item["value"]
                elif idx < len(ev_spec.arguments):
                    attrs[f"arg_{ev_spec.arguments[idx]}"] = item
        self._trigger_event(ev_spec.slug, attrs)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._coordinator.async_add_event_listener(self._on_mesh_event))
