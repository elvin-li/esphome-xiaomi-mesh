"""Optional ESPHome external component for raw SIG BLE Mesh AD Type 0x2A (Mesh Message) TX."""
import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.components import esp32
from esphome.const import CONF_ID

DEPENDENCIES = ["esp32_ble"]
CONFLICTS_WITH = ["esp32_ble_beacon", "esp32_ble_server", "esp32_improv"]
CODEOWNERS = ["@elvin-li"]

CONF_TX_DURATION_MS = "tx_duration_ms"

xiaomi_mesh_adv_ns = cg.esphome_ns.namespace("xiaomi_mesh_adv")
XiaomiMeshAdvComponent = xiaomi_mesh_adv_ns.class_("XiaomiMeshAdvComponent", cg.Component)

CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(XiaomiMeshAdvComponent),
            cv.Optional(CONF_TX_DURATION_MS, default=120): cv.int_range(min=20, max=500),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    cv.only_on_esp32,
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    cg.add(var.set_tx_duration_ms(config[CONF_TX_DURATION_MS]))
    # Ensure Bluedroid legacy BLE 4.2 raw advertising APIs are compiled on ESP-IDF 5.x (C3/S3/C6)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_BLE_42_FEATURES_SUPPORTED", True)
    esp32.add_idf_sdkconfig_option("CONFIG_BT_BLE_42_ADV_EN", True)
