"""Single-thread stdlib MQTT runtime bridge for Home Assistant Auto-Discovery & Mesh commands."""
from __future__ import annotations

def _load_split_part(_part: str, _g: dict) -> None:
    import pathlib as _pl
    _base = _pl.Path(_g.get("__xiaomi_mesh_dir__") or _g["__file__"]).resolve()
    if _base.is_file():
        _base = _base.parent
    _p = _base / f"{_part}.py"
    _prev = _g.get("__load_split_active__")
    _g["__load_split_active__"] = True
    try:
        exec(compile(_p.read_bytes(), str(_p), "exec"), _g)
    finally:
        if _prev is None:
            _g.pop("__load_split_active__", None)
        else:
            _g["__load_split_active__"] = _prev


import collections
import contextlib
import itertools
import json
import logging
import math
import os
import re
import selectors
import socket
import ssl
import struct
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from .._native_loader import load_native
from ..mesh_crypto import MeshDevice, is_group_address
from ..miot_spec import infer_brand_manufacturer
from .discovery import (
    _BASE_BLE_BUTTON_EVENTS,
    _MIBEACON_DYNAMIC_SPECS,
    _NUMBER_DEVICE_CLASSES,
    _UNITLESS_SENSOR_CLASSES,
    base_discovery_doc,
    ble_action_trigger_meta,
    climate_specs_for_dev,
    curtain_specs_for_dev,
    default_curtain_spec,
    encode_discovery_doc,
    event_group_device_class,
    light_specs_for_dev,
    lookup_label_for_val,
    lookup_val_for_label,
    mesh_device_obj,
    prop_binary_device_class,
    prop_entity_category,
    prop_number_mode,
    prop_state_class,
    rescale_mqtt_brightness,
)
from .wire import (
    KEEPALIVE_S,
    PING_INTERVAL_S,
    RECONNECT_S,
    MqttConfig,
    build_mqtt_connect,
    build_mqtt_publish,
    build_mqtt_subscribe,
    node_id_for_did,
    parse_mqtt_packets,
)

_LOGGER = logging.getLogger(__name__)
_ST_U16_BE = struct.Struct(">H")
_NATIVE_TELEMETRY_GATE = getattr(load_native(), "TelemetryGate", None)
_DEFAULT_TELEMETRY_KEYS = frozenset(
    {
        "temperature",
        "humidity",
        "illuminance",
        "battery",
        "pressure",
        "power",
        "voltage",
        "current",
        "co2",
        "pm25",
        "pm10",
        "voc",
        "tvoc",
        "distance",
        "occupancy_distance_m",
        "soil_moisture",
        "moisture",
        "conductivity",
    }
)


_load_split_part('_bridge_hamqttbridge_1_1', globals())
_load_split_part('_bridge_hamqttbridge_2_2', globals())
_load_split_part('_bridge_hamqttbridge_3_3', globals())
_load_split_part('_bridge_hamqttbridge_4_4', globals())
class HaMqttBridge(_HaMqttBridgeSplitMixin1, _HaMqttBridgeSplitMixin2, _HaMqttBridgeSplitMixin3, _HaMqttBridgeSplitMixin4):
    """Single-thread stdlib MQTT client publishing HA Auto-Discovery & receiving Mesh commands."""
    def __init__(
        self,
        config: Mapping[str, Any] | MqttConfig,
        *,
        on_mesh_command: Callable[[str, int, int, object], None] | None = None,
        on_connect: Callable[[], None] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._cfg: dict[str, Any] = MqttConfig.from_mapping(config).to_dict() if isinstance(config, MqttConfig) else dict(config)
        self._on_mesh_command = on_mesh_command
        self._on_connect = on_connect
        self._queue: collections.deque[tuple[str, bytes, bool]] = collections.deque(maxlen=512)
        # Dedicated discovery stores immune to state queue maxlen eviction:
        #   _discovered: (node, ent_key) -> cfg_topic
        #   _discovery_docs: cfg_topic -> payload_bytes
        #   _pending_discovery: cfg_topic -> payload_bytes (empty bytes clears retained config in HA)
        self._discovered: dict[tuple[str, str], str] = {}
        self._discovery_docs: dict[str, bytes] = {}
        self._pending_discovery: collections.OrderedDict[str, bytes] = collections.OrderedDict()
        self._last_retained_state: collections.OrderedDict[str, bytes] = collections.OrderedDict()
        self._ble_nodes_lru: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._node_to_did: dict[str, str] = {}
        self._node_spec_props: dict[tuple[str, int, int], object] = {}
        self._node_curtain_specs: dict[str, list[dict[str, Any]]] = {}
        self._node_light_specs: dict[str, list[dict[str, Any]]] = {}
        self._node_climate_specs: dict[str, list[dict[str, Any]]] = {}
        self._node_climate_on: dict[tuple[str, int], bool] = {}
        self._node_ble_event_types: dict[str, list[str]] = {}
        self._node_ble_room: dict[str, str] = {}
        self._node_disc_sig: dict[str, tuple] = {}
        self._telemetry_gate = _NATIVE_TELEMETRY_GATE(1024, 60.0) if _NATIVE_TELEMETRY_GATE is not None else None
        self._stop = threading.Event()
        self._wake_w: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self.connected: bool = False
        self.published: int = 0
        self.commands_rx: int = 0
        self.last_error: str = ""
