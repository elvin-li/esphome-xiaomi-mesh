#include "xiaomi_mesh_adv.h"
#include "esphome/core/hal.h"
#include "esphome/core/log.h"

namespace esphome {
namespace xiaomi_mesh_adv {

static const char *const TAG = "xiaomi_mesh_adv";
static constexpr size_t MAX_QUEUE_LEN = 16;
static constexpr size_t MAX_MESH_PDU_LEN = 29;  // 31-byte BLE ADV cap minus [len][0x2A]
static constexpr uint32_t GAP_OP_WATCHDOG_MS = 300;

static int hex_nibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return 10 + (c - 'a');
  if (c >= 'A' && c <= 'F') return 10 + (c - 'A');
  return -1;
}

void XiaomiMeshAdvComponent::setup() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  esp32_ble::global_ble->register_gap_event_handler(this);
#endif
}

void XiaomiMeshAdvComponent::on_shutdown() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  if (this->state_ == AdvTxState::ADVERTISING || this->state_ == AdvTxState::STARTING) {
    esp_ble_gap_stop_advertising();
  }
#endif
  this->state_ = AdvTxState::IDLE;
  this->queue_.clear();
}

void XiaomiMeshAdvComponent::dump_config() {
  ESP_LOGCONFIG(TAG, "Xiaomi Mesh ADV-Bearer TX (AD Type 0x2A Mesh Message):");
  ESP_LOGCONFIG(TAG, "  Burst duration: %u ms", this->tx_duration_ms_);
}

bool XiaomiMeshAdvComponent::send_mesh_pdu_hex(const std::string &pdu_hex) {
  if (pdu_hex.size() < 28 || (pdu_hex.size() % 2) != 0 || pdu_hex.size() > MAX_MESH_PDU_LEN * 2) {
    ESP_LOGW(TAG, "Invalid Mesh PDU hex length: %u", static_cast<unsigned>(pdu_hex.size()));
    return false;
  }
  std::vector<uint8_t> raw;
  raw.reserve(pdu_hex.size() / 2);
  for (size_t i = 0; i < pdu_hex.size(); i += 2) {
    int hi = hex_nibble(pdu_hex[i]);
    int lo = hex_nibble(pdu_hex[i + 1]);
    if (hi < 0 || lo < 0) {
      ESP_LOGW(TAG, "Invalid hex character in Mesh PDU");
      return false;
    }
    raw.push_back(static_cast<uint8_t>((hi << 4) | lo));
  }
  return this->send_mesh_pdu(raw);
}

bool XiaomiMeshAdvComponent::send_mesh_pdu(const std::vector<uint8_t> &net_pdu) {
  if (net_pdu.size() < 14 || net_pdu.size() > MAX_MESH_PDU_LEN) {
    ESP_LOGW(TAG, "Mesh PDU length out of bounds: %u", static_cast<unsigned>(net_pdu.size()));
    return false;
  }
  if (this->queue_.size() >= MAX_QUEUE_LEN) {
    this->queue_.erase(this->queue_.begin());
  }
  this->queue_.push_back(net_pdu);
  return true;
}

#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
void XiaomiMeshAdvComponent::gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) {
  switch (event) {
    case ESP_GAP_BLE_ADV_DATA_RAW_SET_COMPLETE_EVT: {
      if (this->state_ != AdvTxState::CONFIGURING_DATA)
        return;
      if (param != nullptr && param->adv_data_raw_cmpl.status != ESP_BT_STATUS_SUCCESS) {
        ESP_LOGW(TAG, "GAP raw adv data set failed: status=%d", param->adv_data_raw_cmpl.status);
        this->state_ = AdvTxState::IDLE;
        return;
      }
      esp_ble_adv_params_t params{};
      params.adv_int_min = 0x0020;  // 20 ms
      params.adv_int_max = 0x0020;  // 20 ms
      params.adv_type = ADV_TYPE_NONCONN_IND;
      params.own_addr_type = BLE_ADDR_TYPE_PUBLIC;
      params.channel_map = ADV_CHNL_ALL;
      params.adv_filter_policy = ADV_FILTER_ALLOW_SCAN_ANY_CON_ANY;

      esp_err_t err = esp_ble_gap_start_advertising(&params);
      if (err != ESP_OK) {
        ESP_LOGW(TAG, "esp_ble_gap_start_advertising failed: %d", err);
        this->state_ = AdvTxState::IDLE;
        return;
      }
      this->state_ = AdvTxState::STARTING;
      this->state_deadline_ms_ = millis() + GAP_OP_WATCHDOG_MS;
      break;
    }
    case ESP_GAP_BLE_ADV_START_COMPLETE_EVT: {
      if (this->state_ != AdvTxState::STARTING)
        return;
      if (param != nullptr && param->adv_start_cmpl.status != ESP_BT_STATUS_SUCCESS) {
        ESP_LOGW(TAG, "GAP adv start failed: status=%d", param->adv_start_cmpl.status);
        this->state_ = AdvTxState::IDLE;
        return;
      }
      this->state_ = AdvTxState::ADVERTISING;
      this->state_deadline_ms_ = millis() + this->tx_duration_ms_;
      break;
    }
    case ESP_GAP_BLE_ADV_STOP_COMPLETE_EVT: {
      if (this->state_ != AdvTxState::STOPPING)
        return;
      this->state_ = AdvTxState::IDLE;
      break;
    }
    default:
      break;
  }
}
#endif

void XiaomiMeshAdvComponent::loop() {
  const uint32_t now = millis();
  switch (this->state_) {
    case AdvTxState::ADVERTISING:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        this->stop_current_tx_();
      }
      return;
    case AdvTxState::CONFIGURING_DATA:
    case AdvTxState::STARTING:
    case AdvTxState::STOPPING:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        ESP_LOGW(TAG, "GAP TX state %u watchdog timeout, resetting to IDLE", static_cast<unsigned>(this->state_));
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
        if (this->state_ == AdvTxState::STARTING) {
          esp_ble_gap_stop_advertising();
        }
#endif
        this->state_ = AdvTxState::IDLE;
      }
      return;
    case AdvTxState::IDLE:
      if (!this->queue_.empty()) {
        this->start_next_tx_();
      }
      return;
  }
}

bool XiaomiMeshAdvComponent::start_next_tx_() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  if (esp32_ble::global_ble == nullptr || !esp32_ble::global_ble->is_active()) {
    return false;
  }
  auto pdu = std::move(this->queue_.front());
  this->queue_.erase(this->queue_.begin());

  // Build BLE Advertising LTV structure: [len = 1 + pdu.size()][0x2A (SIG Mesh Message)][net_pdu...]
  uint8_t adv_raw[31];
  adv_raw[0] = static_cast<uint8_t>(1 + pdu.size());
  adv_raw[1] = 0x2A;
  for (size_t i = 0; i < pdu.size(); i++) {
    adv_raw[2 + i] = pdu[i];
  }
  const uint32_t adv_len = static_cast<uint32_t>(2 + pdu.size());

  this->state_ = AdvTxState::CONFIGURING_DATA;
  this->state_deadline_ms_ = millis() + GAP_OP_WATCHDOG_MS;
  esp_err_t err = esp_ble_gap_config_adv_data_raw(adv_raw, adv_len);
  if (err != ESP_OK) {
    ESP_LOGW(TAG, "esp_ble_gap_config_adv_data_raw failed: %d", err);
    this->state_ = AdvTxState::IDLE;
    return false;
  }

  ESP_LOGD(TAG, "Queued 0x2A Mesh Message PDU (%u bytes, %u ms)", static_cast<unsigned>(pdu.size()),
           this->tx_duration_ms_);
  return true;
#else
  this->queue_.clear();
  return false;
#endif
}

void XiaomiMeshAdvComponent::stop_current_tx_() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  this->state_ = AdvTxState::STOPPING;
  this->state_deadline_ms_ = millis() + GAP_OP_WATCHDOG_MS;
  esp_err_t err = esp_ble_gap_stop_advertising();
  if (err != ESP_OK) {
    this->state_ = AdvTxState::IDLE;
  }
#else
  this->state_ = AdvTxState::IDLE;
#endif
}

}  // namespace xiaomi_mesh_adv
}  // namespace esphome
