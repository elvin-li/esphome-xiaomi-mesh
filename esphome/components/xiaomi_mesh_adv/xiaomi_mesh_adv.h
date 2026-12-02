#pragma once

#include <cstdint>
#include <string>
#include <vector>
#include "esphome/core/component.h"

namespace esphome {
namespace xiaomi_mesh_adv {

/// Transmits pre-encrypted SIG BLE Mesh Network PDUs as raw `AD Type 0x2A`
/// (Mesh Message) non-connectable BLE advertisements (`ADV_NONCONN_IND`) on ESP32 (ESP-IDF).
class XiaomiMeshAdvComponent : public Component {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::AFTER_BLUETOOTH; }

  void set_tx_duration_ms(uint32_t ms) { this->tx_duration_ms_ = ms; }

  /// Decode hex string and enqueue an AD Type 0x2A Mesh Message broadcast burst.
  bool send_mesh_pdu_hex(const std::string &pdu_hex);

  /// Enqueue raw SIG Mesh Network PDU bytes (14..29 bytes).
  bool send_mesh_pdu(const std::vector<uint8_t> &net_pdu);

 protected:
  bool start_next_tx_();
  void stop_current_tx_();

  uint32_t tx_duration_ms_{120};
  bool tx_active_{false};
  uint32_t tx_stop_at_ms_{0};
  std::vector<std::vector<uint8_t>> queue_;
};

}  // namespace xiaomi_mesh_adv
}  // namespace esphome
