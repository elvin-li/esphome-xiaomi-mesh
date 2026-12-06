"""Cover entities for Xiaomi BLE Mesh curtains, window openers, and motor controllers."""
from __future__ import annotations

import math
from typing import Any

from homeassistant.components.cover import (
    ATTR_CURRENT_POSITION,
    ATTR_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .core import (
    XiaomiMeshConfigEntry,
    XiaomiMeshCoordinator,
    mesh_device_info,
    prune_unexposed_keys,
)
from .core._entity_base import XiaomiMeshEntityMixin, async_setup_mesh_platform
from .mesh import MeshDevice
from .mesh._miot_spec import MiotCurtainSpec

_DEFAULT_CURTAIN_SPEC = MiotCurtainSpec()


def _is_group_device(dev: MeshDevice) -> bool:
    return bool(getattr(dev, "is_group", False) or (0xC000 <= int(dev.pri_address or 0) <= 0xFEFF))


def _resolve_curtain_spec(dev: MeshDevice) -> MiotCurtainSpec:
    if dev.spec is not None:
        cspec = dev.spec.curtain_spec()
        if cspec is not None:
            return cspec
    return _DEFAULT_CURTAIN_SPEC


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XiaomiMeshConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    created: set[str] = set()

    def _collect_covers() -> list[XiaomiMeshCover]:
        prune_unexposed_keys(coordinator, created, lambda did: did)
        new_entities: list[XiaomiMeshCover] = []
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev) or dev.category != "curtain":
                continue
            if dev.did in created:
                continue
            created.add(dev.did)
            new_entities.append(XiaomiMeshCover(coordinator, dev))
        return new_entities

    async_setup_mesh_platform(entry, async_add_entities, _collect_covers)


class XiaomiMeshCover(XiaomiMeshEntityMixin, RestoreEntity, CoverEntity):
    """Xiaomi BLE Mesh curtain / window-opener / motor-controller cover entity."""

    _attr_name = None

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._label = dev.name or dev.did
        self._restored_position: int | None = None
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_cover"

        cspec = _resolve_curtain_spec(dev)
        self._attr_device_class = (
            CoverDeviceClass.WINDOW if cspec.device_class == "window" else CoverDeviceClass.CURTAIN
        )
        features = CoverEntityFeature(0)
        if cspec.motor_control_piid is not None:
            features |= CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
        if cspec.target_position_piid is not None:
            features |= CoverEntityFeature.SET_POSITION | CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
        self._attr_supported_features = features
        if _is_group_device(dev):
            self._attr_assumed_state = True
        self._attr_device_info = mesh_device_info(dev, default_model="BLE Mesh Curtain")

    def _curtain_spec(self, dev: MeshDevice) -> MiotCurtainSpec:
        return _resolve_curtain_spec(dev)

    @property
    def current_cover_position(self) -> int | None:
        dev = self._dev
        if dev is None:
            return None
        cspec = self._curtain_spec(dev)
        raw: object = None
        if cspec.current_position_piid is not None and (cspec.siid, cspec.current_position_piid) in dev.last_values:
            raw = dev.last_values[(cspec.siid, cspec.current_position_piid)]
        elif cspec.target_position_piid is not None and (cspec.siid, cspec.target_position_piid) in dev.last_values:
            raw = dev.last_values[(cspec.siid, cspec.target_position_piid)]
        if raw is not None:
            self._restored_position = None
            try:
                val = float(raw)  # type: ignore[arg-type]
                if math.isfinite(val):
                    return max(0, min(100, int(round(val))))
            except (ValueError, TypeError):
                return None
        return self._restored_position

    @property
    def is_closed(self) -> bool | None:
        pos = self.current_cover_position
        if pos is None:
            return None
        return pos == 0

    def _status_code(self, dev: MeshDevice, cspec: MiotCurtainSpec) -> int | None:
        if cspec.status_piid is None:
            return None
        raw = dev.last_values.get((cspec.siid, cspec.status_piid))
        if raw is None or isinstance(raw, bool):
            return None
        try:
            fv = float(raw)  # type: ignore[arg-type]
            return int(round(fv)) if math.isfinite(fv) else None
        except (ValueError, TypeError):
            return None

    @property
    def is_opening(self) -> bool | None:
        dev = self._dev
        if dev is None:
            return None
        cspec = self._curtain_spec(dev)
        st = self._status_code(dev, cspec)
        return None if st is None else (st == cspec.opening_val)

    @property
    def is_closing(self) -> bool | None:
        dev = self._dev
        if dev is None:
            return None
        cspec = self._curtain_spec(dev)
        st = self._status_code(dev, cspec)
        return None if st is None else (st == cspec.closing_val)

    def _state_snapshot(self) -> tuple[bool, int | None, bool | None, bool | None]:
        return (self.available, self.current_cover_position, self.is_opening, self.is_closing)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None:
            raw_pos = last.attributes.get(ATTR_CURRENT_POSITION)
            if raw_pos is not None and not isinstance(raw_pos, bool):
                try:
                    fv = float(raw_pos)
                    if math.isfinite(fv):
                        self._restored_position = max(0, min(100, int(round(fv))))
                except (ValueError, TypeError):
                    pass
        self._subscribe_mesh_updates()

    async def _async_send_curtain_prop(self, siid: int, piid: int, value: int, action: str) -> None:
        ok, reason = await self._coordinator.async_send_miot_set(self._did, siid, piid, value)
        if not ok:
            raise HomeAssistantError(f"Failed to {action} {self._label}: {reason}")

    async def async_open_cover(self, **kwargs: Any) -> None:
        dev = self._dev
        cspec = self._curtain_spec(dev) if dev is not None else _DEFAULT_CURTAIN_SPEC
        if cspec.motor_control_piid is not None:
            await self._async_send_curtain_prop(cspec.siid, cspec.motor_control_piid, cspec.open_val, "open")
        elif cspec.target_position_piid is not None:
            await self._async_send_curtain_prop(cspec.siid, cspec.target_position_piid, 100, "open")
        else:
            raise HomeAssistantError(f"{self._label} has no open control property")

    async def async_close_cover(self, **kwargs: Any) -> None:
        dev = self._dev
        cspec = self._curtain_spec(dev) if dev is not None else _DEFAULT_CURTAIN_SPEC
        if cspec.motor_control_piid is not None:
            await self._async_send_curtain_prop(cspec.siid, cspec.motor_control_piid, cspec.close_val, "close")
        elif cspec.target_position_piid is not None:
            await self._async_send_curtain_prop(cspec.siid, cspec.target_position_piid, 0, "close")
        else:
            raise HomeAssistantError(f"{self._label} has no close control property")

    async def async_stop_cover(self, **kwargs: Any) -> None:
        dev = self._dev
        cspec = self._curtain_spec(dev) if dev is not None else _DEFAULT_CURTAIN_SPEC
        if cspec.motor_control_piid is None:
            raise HomeAssistantError(f"{self._label} does not support stop")
        await self._async_send_curtain_prop(cspec.siid, cspec.motor_control_piid, cspec.stop_val, "stop")

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        dev = self._dev
        cspec = self._curtain_spec(dev) if dev is not None else _DEFAULT_CURTAIN_SPEC
        if cspec.target_position_piid is None:
            raise HomeAssistantError(f"{self._label} does not support target position")
        raw_pos = kwargs.get(ATTR_POSITION)
        if raw_pos is None or isinstance(raw_pos, bool):
            raise HomeAssistantError(f"Missing target position for {self._label}")
        try:
            fv = float(raw_pos)
        except (ValueError, TypeError) as exc:
            raise HomeAssistantError(f"Invalid target position {raw_pos!r} for {self._label}") from exc
        if not math.isfinite(fv):
            raise HomeAssistantError(f"Non-finite target position {raw_pos!r} for {self._label}")
        pos = max(0, min(100, int(round(fv))))
        await self._async_send_curtain_prop(cspec.siid, cspec.target_position_piid, pos, f"set position to {pos}%")
