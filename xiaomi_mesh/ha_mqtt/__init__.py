"""Zero-dependency Home Assistant MQTT Auto-Discovery & local Mesh command bridge.

Pure Python 3 stdlib MQTT v3.1.1 over TCP/TLS (QoS 0, CleanSession, LWT).
"""
from __future__ import annotations

from .bridge import HaMqttBridge
from .discovery import (
    _META,
    _MIBEACON_DYNAMIC_SPECS,
    _base_discovery_doc,
    _climate_specs_for_dev,
    _curtain_spec_for_dev,
    _curtain_specs_for_dev,
    _default_curtain_spec,
    _light_ranges,
    _light_specs_for_dev,
    _mesh_device_obj,
    base_discovery_doc,
    climate_specs_for_dev,
    curtain_spec_for_dev,
    curtain_specs_for_dev,
    default_curtain_spec,
    light_ranges,
    light_specs_for_dev,
    mesh_device_obj,
)
from .wire import (
    MqttConfig,
    build_mqtt_connect,
    build_mqtt_publish,
    build_mqtt_subscribe,
    node_id_for_did,
    parse_mqtt_packets,
)

__all__ = [
    "_META",
    "_MIBEACON_DYNAMIC_SPECS",
    "HaMqttBridge",
    "MqttConfig",
    "_base_discovery_doc",
    "_climate_specs_for_dev",
    "_curtain_spec_for_dev",
    "_curtain_specs_for_dev",
    "_default_curtain_spec",
    "_light_ranges",
    "_light_specs_for_dev",
    "_mesh_device_obj",
    "base_discovery_doc",
    "build_mqtt_connect",
    "build_mqtt_publish",
    "build_mqtt_subscribe",
    "climate_specs_for_dev",
    "curtain_spec_for_dev",
    "curtain_specs_for_dev",
    "default_curtain_spec",
    "light_ranges",
    "light_specs_for_dev",
    "mesh_device_obj",
    "node_id_for_did",
    "parse_mqtt_packets",
]
