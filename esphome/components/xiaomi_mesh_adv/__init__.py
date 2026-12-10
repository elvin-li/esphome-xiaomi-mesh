"""Optional ESPHome external component for raw SIG BLE Mesh AD Type 0x2A (Mesh Message) TX."""
import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import esp32, esp32_ble
from esphome.const import CONF_ID

DEPENDENCIES = ["esp32_ble"]
CONFLICTS_WITH = ["esp32_ble_beacon", "esp32_ble_server", "esp32_improv"]
CODEOWNERS = ["@elvin-li"]

CONF_TX_DURATION_MS = "tx_duration_ms"
CONF_REPEAT_COUNT = "repeat_count"
CONF_BLE_ID = getattr(esp32_ble, "CONF_BLE_ID", "ble_id")

xiaomi_mesh_adv_ns = cg.esphome_ns.namespace("xiaomi_mesh_adv")
XiaomiMeshAdvComponent = xiaomi_mesh_adv_ns.class_("XiaomiMeshAdvComponent", cg.Component)

CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(XiaomiMeshAdvComponent),
            cv.GenerateID(CONF_BLE_ID): cv.use_id(esp32_ble.ESP32BLE),
            cv.Optional(CONF_TX_DURATION_MS, default=120): cv.int_range(min=20, max=500),
            cv.Optional(CONF_REPEAT_COUNT, default=1): cv.int_range(min=1, max=5),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    cv.only_on_esp32,
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    cg.add(var.set_tx_duration_ms(config[CONF_TX_DURATION_MS]))
    cg.add(var.set_repeat_count(config[CONF_REPEAT_COUNT]))
    if hasattr(esp32_ble, "register_gap_event_handler"):
        # ESPHome 2026.x+ registers GAP callbacks via static slot codegen (no virtual GAPEventHandler)
        parent = await cg.get_variable(config[CONF_BLE_ID])
        esp32_ble.register_gap_event_handler(parent, var)
        cg.add_define("USE_XIAOMI_MESH_ADV_STATIC_GAP_CB")
    # Enable Bluedroid BLE 4.2 raw advertising APIs on ESP-IDF 5.x (C3/S3/C6)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_BLE_42_FEATURES_SUPPORTED", True)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_BLE_42_ADV_EN", True)
