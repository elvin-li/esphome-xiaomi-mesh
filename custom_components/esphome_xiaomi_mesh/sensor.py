"""Sensor entities for Xiaomi MiBeacon (0xFE95), BLE Mesh sensors & proxy status."""
from __future__ import annotations

def _load_split_part(_part: str, _g: dict) -> None:
    import pathlib as _pl
    _base = _pl.Path(_g.get("__xiaomi_mesh_dir__") or _g["__file__"]).resolve()
    if _base.is_file():
        _base = _base.parent
    _p = (_base / "core" / f"{_part}.py") if not (_base / f"{_part}.py").is_file() else (_base / f"{_part}.py")
    _prev = _g.get("__load_split_active__")
    _g["__load_split_active__"] = True
    try:
        exec(compile(_p.read_bytes(), str(_p), "exec"), _g)
    finally:
        if _prev is None:
            _g.pop("__load_split_active__", None)
        else:
            _g["__load_split_active__"] = _prev


import asyncio
import math
import time
from typing import Any

from homeassistant.components import sensor as ha_sensor
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    CONCENTRATION_MICROGRAMS_PER_CUBIC_METER,
    CONCENTRATION_MILLIGRAMS_PER_CUBIC_METER,
    LIGHT_LUX,
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    UnitOfConductivity,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfLength,
    UnitOfMass,
    UnitOfPower,
    UnitOfPressure,
    UnitOfRatio,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .core import (
    XiaomiMeshConfigEntry,
    XiaomiMeshCoordinator,
    entity_unique_id,
    hub_device_info,
    mesh_device_info,
    mibeacon_device_info,
    parse_restored_number,
    prune_unexposed_keys,
)
from .core._entity_base import (
    _DIAG_SENSOR_COALESCE_S,
    _NUMERIC_SENSOR_COALESCE_S,
    _UNSET,
    XiaomiMeshEntityMixin,
    XiaomiMiBeaconEntityMixin,
    async_setup_mesh_platform,
    collect_new_spec_entities,
    entity_category_from_spec,
    typed_state_snapshot,
)
from .mesh import MeshDevice, MiotSpecProperty, is_occupancy_sensor_device
from .mesh._miot_spec import clean_float
_load_split_part('_sensor_part_1', globals())
_load_split_part('_sensor_part_2', globals())


class XiaomiMeshProxyStatusSensor(SensorEntity):
    """Shows currently connected Xiaomi Mesh GATT Proxy node MAC & compact link summary."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "active_proxy"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:bluetooth-connect"
    _unrecorded_attributes = frozenset(
        {
            "rx_adv_pdus",
            "nearby_unprov_xiaomi_macs",
            "mismatched_network_ids",
            "last_gatt_error",
            "direct_proxies_online",
            "subscription_conflicts",
            "discovered_count",
            "adv_tx_proxies",
            "proxy_assignments_count",
            "avg_ack_ms",
            "gatt_sessions_count",
            "cluster_epoch",
        }
    )

    def __init__(self, coordinator: XiaomiMeshCoordinator, entry_id: str) -> None:
        self._coordinator = coordinator
        self._last_snapshot: Any = None
        self._last_core_snapshot: Any = None
        self._last_emitted_snapshot: Any = None
        self._coalesce_handle: asyncio.TimerHandle | None = None
        self._last_write_ts: float | None = None
        self._removed: bool = False
        self._attr_unique_id = f"{DOMAIN}_{entry_id}_active_proxy"
        self._attr_device_info = hub_device_info(entry_id)

    def _can_write_state(self) -> bool:
        if self._removed or (hasattr(self, "hass") and getattr(self, "hass", None) is None):
            return False
        if getattr(self, "enabled", True) is False:
            return False
        reg_entry = getattr(self, "registry_entry", None)
        if reg_entry is not None and (
            getattr(reg_entry, "disabled", False)
            or getattr(reg_entry, "disabled_by", None) is not None
        ):
            return False
        return True

    async def async_will_remove_from_hass(self) -> None:
        self._removed = True
        self._cancel_coalesce()
        parent = getattr(super(), "async_will_remove_from_hass", None)
        if callable(parent):
            res = parent()
            if asyncio.iscoroutine(res):
                await res

    @callback
    def add_to_platform_abort(self) -> None:
        self._removed = True
        self._cancel_coalesce()
        parent = getattr(super(), "add_to_platform_abort", None)
        if callable(parent):
            parent()

    def _cancel_coalesce(self) -> None:
        handle = self._coalesce_handle
        if handle is not None:
            handle.cancel()
            self._coalesce_handle = None

    def _link_telemetry(self) -> tuple[str, int, list[str], int, float | None, dict[str, Any]]:
        coord = self._coordinator
        has_gatt = coord._has_any_gatt()
        has_adv = coord.has_adv_tx_ready
        if has_gatt and has_adv:
            tx_mode = "gatt_and_adv_0x2a"
        elif has_gatt:
            tx_mode = "gatt"
        elif has_adv:
            tx_mode = "adv_0x2a"
        else:
            tx_mode = "none"
        gatt_sessions_count = (1 if coord._has_ha_bleak_gatt() else 0) + len(coord.pool.active_sessions)
        adv_tx_proxies = sorted(set(coord.pool.adv_tx_proxy_keys) | set(coord._ha_esphome_adv_services()))
        proxy_assignments_count = len(coord.pool._device_affinity) + len(coord._ha_adv_affinity)
        avg_ack_ms = round(coord.avg_ack_ms, 1) if coord.avg_ack_ms is not None else None
        cluster = coord.cluster_summary
        return tx_mode, gatt_sessions_count, adv_tx_proxies, proxy_assignments_count, avg_ack_ms, cluster

    @property
    def native_value(self) -> str:
        if self._coordinator.active_proxy_mac:
            return self._coordinator.active_proxy_mac
        if self._coordinator.has_adv_tx_ready:
            return "adv_0x2a_ready"
        return "disconnected"

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        mesh = self._coordinator.mesh
        last_err = self._coordinator.last_gatt_error or self._coordinator.pool.last_gatt_error
        tx_mode, gatt_sessions_count, adv_tx_proxies, proxy_assignments_count, avg_ack_ms, cluster = (
            self._link_telemetry()
        )
        return {
            "keys_ready": mesh.keys_ready,
            "network_id": mesh.network_id.hex() if mesh.keys_ready else "",
            "unicast_address": f"0x{mesh.unicast_address:04X}",
            "active_proxy_source": self._coordinator.active_proxy_source or "none",
            "tx_mode": tx_mode,
            "gatt_sessions_count": gatt_sessions_count,
            "adv_tx_proxies": adv_tx_proxies,
            "proxy_assignments_count": proxy_assignments_count,
            "avg_ack_ms": avg_ack_ms,
            "cluster_primary": str(cluster.get("primary") or ""),
            "cluster_secondary": str(cluster.get("secondary") or ""),
            "cluster_epoch": int(cluster.get("epoch") or 0),
            "direct_proxies_online": self._coordinator.direct_proxies_online,
            "subscription_conflicts": self._coordinator.pool.subscription_conflicts,
            "auto_discover": self._coordinator.auto_discover,
            "mesh_device_count": len(mesh.devices_by_did),
            "mibeacon_device_count": len(self._coordinator.mibeacon_keys),
            "discovered_count": len(self._coordinator.discovered_unsaved_devices),
            "nearby_unprov_xiaomi_macs": sorted(self._coordinator.all_nearby_unprov_xiaomi.keys())[:8],
            "mismatched_network_ids": sorted(self._coordinator.all_mismatched_network_ids)[:6],
            "rx_adv_pdus": mesh.rx_adv_pdus,
            "last_gatt_error": last_err,
        }

    def _snapshot(self) -> tuple[tuple[object, ...], tuple[object, ...]]:
        mesh = self._coordinator.mesh
        last_err = self._coordinator.last_gatt_error or self._coordinator.pool.last_gatt_error
        tx_mode, gatt_sessions_count, adv_tx_proxies, proxy_assignments_count, avg_ack_ms, cluster = (
            self._link_telemetry()
        )
        core = (
            self.native_value,
            mesh.keys_ready,
            mesh.network_id if mesh.keys_ready else b"",
            mesh.unicast_address,
            self._coordinator.active_proxy_source,
            tx_mode,
            gatt_sessions_count,
            tuple(adv_tx_proxies),
            tuple(self._coordinator.direct_proxies_online),
            tuple(self._coordinator.pool.subscription_conflicts),
            self._coordinator.auto_discover,
            len(mesh.devices_by_did),
            len(self._coordinator.mibeacon_keys),
            len(self._coordinator.discovered_unsaved_devices),
            tuple(sorted(self._coordinator.all_mismatched_network_ids)[:6]),
            str(cluster.get("primary") or ""),
            str(cluster.get("secondary") or ""),
        )
        volatile = (
            proxy_assignments_count,
            avg_ack_ms,
            len(self._coordinator.all_nearby_unprov_xiaomi),
            last_err,
            int(cluster.get("epoch") or 0),
        )
        return (core, volatile)

    def _emit_snapshot_now(self, snap: tuple[tuple[object, ...], tuple[object, ...]]) -> None:
        self._cancel_coalesce()
        if not self._can_write_state():
            return
        self._last_write_ts = time.monotonic()
        self._last_emitted_snapshot = snap
        self._last_core_snapshot = snap[0]
        self.async_write_ha_state()

    def _flush_coalesced_write(self) -> None:
        self._coalesce_handle = None
        if not self._can_write_state() or getattr(self, "hass", None) is None:
            return
        snap = self._snapshot()
        self._last_snapshot = snap
        self._last_core_snapshot = snap[0]
        if snap == self._last_emitted_snapshot:
            return
        self._last_write_ts = time.monotonic()
        self._last_emitted_snapshot = snap
        self.async_write_ha_state()

    @callback
    def _on_update(self) -> None:
        if not self._can_write_state():
            return
        snap = self._snapshot()
        if snap == self._last_snapshot:
            return
        core_changed = snap[0] != self._last_core_snapshot
        self._last_snapshot = snap
        last_ts = self._last_write_ts
        if core_changed or last_ts is None:
            self._emit_snapshot_now(snap)
            return
        now = time.monotonic()
        elapsed = now - last_ts
        if elapsed >= _DIAG_SENSOR_COALESCE_S:
            self._emit_snapshot_now(snap)
            return
        if self._coalesce_handle is None:
            loop = getattr(getattr(self, "hass", None), "loop", None)
            call_later = getattr(loop, "call_later", None)
            if callable(call_later):
                self._coalesce_handle = call_later(
                    max(0.0, _DIAG_SENSOR_COALESCE_S - elapsed),
                    self._flush_coalesced_write,
                )
            else:
                self._emit_snapshot_now(snap)

    async def async_added_to_hass(self) -> None:
        self._removed = False
        snap = self._snapshot()
        self._last_snapshot = snap
        self._last_core_snapshot = snap[0]
        self._last_emitted_snapshot = snap
        self.async_on_remove(self._cancel_coalesce)
        add_disc = getattr(
            self._coordinator,
            "async_add_discovery_listener",
            self._coordinator.async_add_listener,
        )
        self.async_on_remove(add_disc(self._on_update))


class XiaomiMiBeaconSensor(XiaomiMiBeaconEntityMixin, RestoreEntity, SensorEntity):
    """Passive MiBeacon 0xFE95 sensor entity fed via ESPHome proxies."""

    _coalesce_window_s = _NUMERIC_SENSOR_COALESCE_S
    _unrecorded_attributes = XiaomiMiBeaconEntityMixin._unrecorded_attributes | frozenset({"full_value"})

    def __init__(
        self,
        coordinator: XiaomiMeshCoordinator,
        mac: str,
        dev_name: str,
        description: SensorEntityDescription,
        *,
        unique_id: str | None = None,
        model: str = "",
    ) -> None:
        self._coordinator = coordinator
        self._mac = mac
        self.entity_description = description
        self._restored: object = None
        if description.key == "action":
            self._attr_force_update = True
        self._attr_unique_id = unique_id or entity_unique_id(
            coordinator, f"{mac.replace(':', '').lower()}_{description.key}"
        )
        room = str((coordinator.mibeacon_keys.get(mac) or {}).get("room") or "")
        self._attr_device_info = mibeacon_device_info(mac, dev_name, model=model, suggested_area=room)

    def _raw_value(self) -> Any:
        val = self._coordinator.mibeacon_states.get(self._mac, {}).get(self.entity_description.key)
        if val is not None:
            self._restored = None
            return val
        return self._restored

    @property
    def native_value(self) -> Any:
        val = self._raw_value()
        if isinstance(val, float) and not math.isfinite(val):
            return None
        return _truncate_state(clean_float(val))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        val = self._raw_value()
        if isinstance(val, str) and len(val) > _MAX_STATE_LEN:
            return {"full_value": val}
        return None

    def _state_snapshot(self) -> Any:
        if self.entity_description.key == "action":
            # Always emit action updates so repeated button presses are never suppressed
            return _UNSET
        return typed_state_snapshot(self.available, self.native_value)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.entity_description.key != "action":
            last = await self.async_get_last_state()
            if last is not None and last.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
                self._restored = parse_restored_number(str(last.attributes.get("full_value") or last.state))
        self._subscribe_mibeacon_updates()
