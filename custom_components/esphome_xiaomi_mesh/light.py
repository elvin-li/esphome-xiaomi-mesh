"""Light entities for Xiaomi BLE Mesh lights, dimmers & CCT ceiling lamps."""
from __future__ import annotations

import math
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ColorMode,
    LightEntity,
)
from homeassistant.const import STATE_OFF, STATE_ON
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


def _is_group_device(dev: MeshDevice) -> bool:
    return bool(getattr(dev, "is_group", False) or (0xC000 <= int(dev.pri_address or 0) <= 0xFEFF))


def _to_ha_brightness(raw: float, lo: int, hi: int) -> int:
    if hi <= lo:
        return 255 if raw > 0 else 0
    clamped = max(0.0, min(float(hi), raw))
    if clamped <= 0:
        return 0
    if lo <= 1:
        return max(1, min(255, int(round(clamped * 255.0 / hi))))
    return max(1, min(255, int(round(1.0 + (max(float(lo), clamped) - lo) * 254.0 / (hi - lo)))))


def _from_ha_brightness(ha_bri: float, lo: int, hi: int) -> int:
    b = max(1, min(255, int(round(ha_bri))))
    if hi <= lo:
        return max(1, hi)
    if lo <= 1:
        return max(max(1, lo), min(hi, int(round(b * hi / 255.0))))
    return max(lo, min(hi, int(round(lo + (b - 1) * (hi - lo) / 254.0))))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XiaomiMeshConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    created: set[str] = set()

    def _collect_lights() -> list[XiaomiMeshLight]:
        prune_unexposed_keys(coordinator, created, lambda did: did)
        new_entities: list[XiaomiMeshLight] = []
        for dev in list(coordinator.mesh.devices_by_did.values()):
            if not coordinator.is_device_exposed(dev) or dev.category not in ("light", "dimmer", "cct_light"):
                continue
            if dev.did in created:
                continue
            created.add(dev.did)
            new_entities.append(XiaomiMeshLight(coordinator, dev))
        return new_entities

    async_setup_mesh_platform(entry, async_add_entities, _collect_lights)


class XiaomiMeshLight(XiaomiMeshEntityMixin, RestoreEntity, LightEntity):
    """Xiaomi BLE Mesh Light / Dimmer / CCT Light entity."""

    _attr_name = None

    def __init__(self, coordinator: XiaomiMeshCoordinator, dev: MeshDevice) -> None:
        self._coordinator = coordinator
        self._did = dev.did
        self._label = dev.name or dev.did
        self._attr_unique_id = f"{DOMAIN}_{dev.did}_light"
        spec = dev.spec
        self._bri_min, self._bri_max = spec.light_brightness_range() if spec is not None else (1, 100)
        self._ct_mode = "kelvin"
        self._ct_raw_range: tuple[int, int] = (2700, 6500)
        self._attr_min_color_temp_kelvin = 2700
        self._attr_max_color_temp_kelvin = 6500

        if dev.category == "cct_light":
            self._attr_supported_color_modes = {ColorMode.COLOR_TEMP}
            self._attr_color_mode = ColorMode.COLOR_TEMP
            ct_lo, ct_hi = spec.light_color_temp_range() if spec is not None else (2700, 6500)
            ct_prop = spec.get_property(2, 3) if spec is not None else None
            ct_unit = (ct_prop.unit or "").strip().lower() if ct_prop is not None else ""
            if ct_unit in ("%", "percentage") or (ct_unit not in ("mired", "mireds") and ct_lo < 50 and ct_hi <= 200):
                self._ct_mode = "percent"
                self._ct_raw_range = (ct_lo, max(ct_lo + 1, ct_hi))
                self._attr_min_color_temp_kelvin = 2700
                self._attr_max_color_temp_kelvin = 6500
            elif ct_unit in ("mired", "mireds") or ct_hi <= 1000:
                self._ct_mode = "mired"
                lo_m = max(1, ct_lo)
                hi_m = max(lo_m, ct_hi)
                self._ct_raw_range = (lo_m, hi_m)
                self._attr_min_color_temp_kelvin = round(1_000_000 / hi_m)
                self._attr_max_color_temp_kelvin = round(1_000_000 / lo_m)
            else:
                self._ct_mode = "kelvin"
                self._ct_raw_range = (ct_lo, max(ct_lo, ct_hi))
                self._attr_min_color_temp_kelvin = ct_lo
                self._attr_max_color_temp_kelvin = max(ct_lo, ct_hi)
        else:
            self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
            self._attr_color_mode = ColorMode.BRIGHTNESS
        if _is_group_device(dev):
            self._attr_assumed_state = True
        self._attr_device_info = mesh_device_info(dev)

    def _raw_to_kelvin(self, raw_val: float) -> int | None:
        if not math.isfinite(raw_val):
            return None
        lo_k = self._attr_min_color_temp_kelvin
        hi_k = self._attr_max_color_temp_kelvin
        if self._ct_mode == "percent":
            r_lo, r_hi = self._ct_raw_range
            clamped = max(float(r_lo), min(float(r_hi), raw_val))
            k = lo_k + (clamped - r_lo) * (hi_k - lo_k) / max(1, r_hi - r_lo)
            return max(lo_k, min(hi_k, int(round(k))))
        n = int(round(raw_val))
        if self._ct_mode == "mired":
            if n <= 0:
                return None
            return max(lo_k, min(hi_k, int(round(1_000_000 / n))))
        return max(lo_k, min(hi_k, n))

    def _kelvin_to_raw(self, kelvin: float) -> int:
        lo_k = self._attr_min_color_temp_kelvin
        hi_k = self._attr_max_color_temp_kelvin
        k = max(lo_k, min(hi_k, int(round(kelvin))))
        if self._ct_mode == "percent":
            r_lo, r_hi = self._ct_raw_range
            if hi_k <= lo_k:
                return r_lo
            raw = r_lo + (k - lo_k) * (r_hi - r_lo) / (hi_k - lo_k)
            return max(r_lo, min(r_hi, int(round(raw))))
        if self._ct_mode == "mired":
            r_lo, r_hi = self._ct_raw_range
            return max(r_lo, min(r_hi, int(round(1_000_000 / max(1, k)))))
        return k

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
            raw = float(dev.last_values[(2, 2)])  # type: ignore[arg-type]
        except (ValueError, TypeError):
            return None
        if not math.isfinite(raw):
            return None
        return _to_ha_brightness(raw, self._bri_min, self._bri_max)

    @property
    def color_temp_kelvin(self) -> int | None:
        if self._attr_color_mode != ColorMode.COLOR_TEMP:
            return None
        dev = self._dev
        if dev is None or (2, 3) not in dev.last_values:
            return None
        try:
            raw = float(dev.last_values[(2, 3)])  # type: ignore[arg-type]
        except (ValueError, TypeError):
            return None
        return self._raw_to_kelvin(raw)

    def _state_snapshot(self) -> tuple[bool, bool | None, int | None, int | None]:
        return (self.available, self.is_on, self.brightness, self.color_temp_kelvin)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        dev = self._dev
        if dev is not None:
            need_on = (2, 1) not in dev.last_values
            need_bri = (2, 2) not in dev.last_values
            need_ct = self._attr_color_mode == ColorMode.COLOR_TEMP and (2, 3) not in dev.last_values
            if need_on or need_bri or need_ct:
                last = await self.async_get_last_state()
                if last is not None and last.state in (STATE_ON, STATE_OFF):
                    if need_on:
                        dev.last_values[(2, 1)] = last.state == STATE_ON
                    if need_bri:
                        bri = last.attributes.get(ATTR_BRIGHTNESS)
                        if bri is not None:
                            try:
                                dev.last_values[(2, 2)] = _from_ha_brightness(
                                    float(bri), self._bri_min, self._bri_max
                                )
                            except (ValueError, TypeError):
                                pass
                    if need_ct:
                        ct = last.attributes.get(ATTR_COLOR_TEMP_KELVIN)
                        if ct is not None:
                            try:
                                dev.last_values[(2, 3)] = self._kelvin_to_raw(float(ct))
                            except (ValueError, TypeError):
                                pass
        self._subscribe_mesh_updates()

    async def async_turn_on(self, **kwargs: Any) -> None:
        sent_attr = False
        if ATTR_BRIGHTNESS in kwargs:
            raw_bri = _from_ha_brightness(float(kwargs[ATTR_BRIGHTNESS]), self._bri_min, self._bri_max)
            ok, reason = await self._coordinator.async_set_property_detailed(self._did, 2, 2, raw_bri)
            if not ok:
                raise HomeAssistantError(f"Failed to set brightness on {self._label}: {reason}")
            sent_attr = True
        if ATTR_COLOR_TEMP_KELVIN in kwargs and self._attr_color_mode == ColorMode.COLOR_TEMP:
            raw_ct = self._kelvin_to_raw(float(kwargs[ATTR_COLOR_TEMP_KELVIN]))
            ok, reason = await self._coordinator.async_set_property_detailed(self._did, 2, 3, raw_ct)
            if not ok:
                raise HomeAssistantError(f"Failed to set color temp on {self._label}: {reason}")
            sent_attr = True
        if not sent_attr or self.is_on is not True:
            ok, reason = await self._coordinator.async_set_property_detailed(self._did, 2, 1, True)
            if not ok:
                raise HomeAssistantError(f"Failed to turn on {self._label}: {reason}")

    async def async_turn_off(self, **kwargs: Any) -> None:
        ok, reason = await self._coordinator.async_set_property_detailed(self._did, 2, 1, False)
        if not ok:
            raise HomeAssistantError(f"Failed to turn off {self._label}: {reason}")
