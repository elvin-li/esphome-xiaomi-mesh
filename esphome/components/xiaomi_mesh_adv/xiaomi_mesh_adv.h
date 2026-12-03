#pragma once

#include <cstdint>
#include <string>
#include <vector>
#include "esphome/core/component.h"

#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
#include "esphome/components/esp32_ble/ble.h"
#include <esp_gap_ble_api.h>
#endif

namespace esphome {
namespace xiaomi_mesh_adv {

enum class AdvTxState : uint8_t {
  IDLE = 0,
  CONFIGURING_DATA,
  STARTING,
  ADVERTISING,
  STOPPING,
};

/// Transmits pre-encrypted SIG BLE Mesh Network PDUs as raw `AD Type 0x2A`
/// (Mesh Message) non-connectable BLE advertisements (`ADV_NONCONN_IND`) on ESP32
/// using an event-driven Bluedroid GAP state machine so back-to-back multi-PDU bursts
/// (e.g., SIG+MIoT dual fallback or segmented PDUs) never collide.
class XiaomiMeshAdvComponent : public Component
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
    ,
                               public esp32_ble::GAPEventHandler
#endif
{
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  void on_shutdown() override;
  float get_setup_priority() const override { return setup_priority::AFTER_BLUETOOTH; }

  void set_tx_duration_ms(uint32_t ms) { this->tx_duration_ms_ = ms; }

  /// Decode hex string and enqueue an AD Type 0x2A Mesh Message broadcast burst.
  bool send_mesh_pdu_hex(const std::string &pdu_hex);

  /// Enqueue raw SIG Mesh Network PDU bytes (14..29 bytes).
  bool send_mesh_pdu(const std::vector<uint8_t> &net_pdu);

#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  void gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) override;
#endif

 protected:
  bool start_next_tx_();
  void stop_current_tx_();

  uint32_t tx_duration_ms_{120};
  AdvTxState state_{AdvTxState::IDLE};
  uint32_t state_deadline_ms_{0};
  std::vector<std::vector<uint8_t>> queue_;
};

}  // namespace xiaomi_mesh_adv
}  // namespace esphome
