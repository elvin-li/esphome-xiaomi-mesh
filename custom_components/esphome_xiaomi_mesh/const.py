"""Constants for the ESPHome Xiaomi BLE Mesh Home Assistant integration."""
from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "esphome_xiaomi_mesh"

CONF_NET_KEY = "net_key"
CONF_APP_KEY = "app_key"
CONF_IV_INDEX = "iv_index"
CONF_UNICAST_ADDRESS = "unicast_address"
CONF_SEQ = "seq"
CONF_DEVICES = "devices"
CONF_MIBEACON_DEVICES = "mibeacon_devices"
CONF_IMPORT_JSON = "import_json"
CONF_PROXIES = "proxies"
CONF_AUTO_DISCOVER = "auto_discover"
CONF_AUTO_DISCOVER_BLE = "auto_discover_ble"
CONF_AUTO_ASSIGN_ROOM = "auto_assign_room"
CONF_AUTO_SELF_HEAL = "auto_self_heal"
CONF_MESH_GATEWAYS = "mesh_gateways"
CONF_COMMAND_VERIFY = "command_verify"
CONF_COMMAND_RETRIES = "command_retries"

SERVICE_SEND_GROUP_COMMAND = "send_group_command"

PLATFORMS: list[Platform] = [
    Platform.LIGHT,
    Platform.SWITCH,
    Platform.COVER,
    Platform.CLIMATE,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SELECT,
    Platform.NUMBER,
    Platform.EVENT,
]
