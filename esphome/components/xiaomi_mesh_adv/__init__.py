"""Optional ESPHome external component for raw SIG BLE Mesh AD Type 0x2A (Mesh Message) TX."""
import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.const import CONF_ID

DEPENDENCIES = ["esp32_ble"]
CODEOWNERS = ["@elvin-li"]

CONF_TX_DURATION_MS = "tx_duration_ms"

xiaomi_mesh_adv_ns = cg.esphome_ns.namespace("xiaomi_mesh_adv")
XiaomiMeshAdvComponent = xiaomi_mesh_adv_ns.class_("XiaomiMeshAdvComponent", cg.Component)

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(XiaomiMeshAdvComponent),
        cv.Optional(CONF_TX_DURATION_MS, default=120): cv.int_range(min=20, max=500),
    }
).extend(cv.COMPONENT_SCHEMA)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    cg.add(var.set_tx_duration_ms(config[CONF_TX_DURATION_MS]))
