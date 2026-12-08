#include "xiaomi_mesh_adv.h"
#include <cinttypes>
#include <cstring>
#include "esphome/core/hal.h"
#include "esphome/core/log.h"

namespace esphome {
namespace xiaomi_mesh_adv {

static const char *const TAG = "xiaomi_mesh_adv";
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
static constexpr uint32_t GAP_OP_WATCHDOG_MS = 300;

static esp_ble_adv_params_t make_adv_params() {
  esp_ble_adv_params_t params{};
  params.adv_int_min = 0x0020;  // 20 ms
  params.adv_int_max = 0x0020;  // 20 ms
  params.adv_type = ADV_TYPE_NONCONN_IND;
  params.own_addr_type = BLE_ADDR_TYPE_PUBLIC;
  params.channel_map = ADV_CHNL_ALL;
  params.adv_filter_policy = ADV_FILTER_ALLOW_SCAN_ANY_CON_ANY;
  return params;
}

static const esp_ble_adv_params_t ADV_PARAMS = make_adv_params();
#endif

static int hex_nibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return 10 + (c - 'a');
  if (c >= 'A' && c <= 'F') return 10 + (c - 'A');
  return -1;
}

void XiaomiMeshAdvComponent::setup() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
#if !defined(USE_XIAOMI_MESH_ADV_STATIC_GAP_CB)
  esp32_ble::global_ble->register_gap_event_handler(this);
#endif
#else
  ESP_LOGE(TAG, "CONFIG_BT_BLUEDROID_ENABLED is not enabled; 0x2A Mesh ADV TX is unavailable");
#endif
  this->disable_loop();
}

void XiaomiMeshAdvComponent::on_shutdown() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  if (this->state_ == AdvTxState::ADVERTISING || this->state_ == AdvTxState::STARTING) {
    esp_ble_gap_stop_advertising();
  }
#endif
  this->state_ = AdvTxState::IDLE;
  this->clear_queue_();
  this->disable_loop();
}

void XiaomiMeshAdvComponent::dump_config() {
  ESP_LOGCONFIG(TAG, "Xiaomi Mesh ADV-Bearer TX (AD Type 0x2A Mesh Message):");
  ESP_LOGCONFIG(TAG, "  Burst duration: %" PRIu32 " ms", static_cast<uint32_t>(this->tx_duration_ms_));
}

bool XiaomiMeshAdvComponent::enqueue_pdu_(const uint8_t *data, size_t len) {
  if (data == nullptr || len < 14 || len > MAX_MESH_PDU_LEN) {
    ESP_LOGW(TAG, "Mesh PDU length out of bounds: %u", static_cast<unsigned>(len));
    return false;
  }
  uint8_t slot;
  if (this->queue_count_ >= MAX_QUEUE_LEN) {
    ESP_LOGW(TAG, "Mesh ADV TX queue full (%u), overwriting oldest PDU", static_cast<unsigned>(MAX_QUEUE_LEN));
    slot = this->queue_head_;
    this->queue_head_ = static_cast<uint8_t>((this->queue_head_ + 1U) % MAX_QUEUE_LEN);
  } else {
    slot = static_cast<uint8_t>((this->queue_head_ + this->queue_count_) % MAX_QUEUE_LEN);
    this->queue_count_++;
  }
  std::memcpy(this->queue_[slot].data, data, len);
  this->queue_[slot].len = static_cast<uint8_t>(len);
  this->enable_loop();
  return true;
}

bool XiaomiMeshAdvComponent::send_mesh_pdu_hex(const std::string &pdu_hex) {
  if (pdu_hex.size() < 28 || (pdu_hex.size() % 2) != 0 || pdu_hex.size() > MAX_MESH_PDU_LEN * 2) {
    ESP_LOGW(TAG, "Invalid Mesh PDU hex length: %u", static_cast<unsigned>(pdu_hex.size()));
    return false;
  }
  uint8_t raw[MAX_MESH_PDU_LEN];
  const size_t raw_len = pdu_hex.size() / 2;
  for (size_t i = 0; i < raw_len; i++) {
    int hi = hex_nibble(pdu_hex[i * 2]);
    int lo = hex_nibble(pdu_hex[i * 2 + 1]);
    if (hi < 0 || lo < 0) {
      ESP_LOGW(TAG, "Invalid hex character in Mesh PDU");
      return false;
    }
    raw[i] = static_cast<uint8_t>((hi << 4) | lo);
  }
  return this->enqueue_pdu_(raw, raw_len);
}

#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
void XiaomiMeshAdvComponent::gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) {
  switch (event) {
    case ESP_GAP_BLE_ADV_DATA_RAW_SET_COMPLETE_EVT: {
      if (this->state_ != AdvTxState::CONFIGURING_DATA)
        return;
      if (param != nullptr && param->adv_data_raw_cmpl.status != ESP_BT_STATUS_SUCCESS) {
        ESP_LOGW(TAG, "GAP raw adv data set failed: status=%d", static_cast<int>(param->adv_data_raw_cmpl.status));
        this->state_ = AdvTxState::IDLE;
        return;
      }
      // ESP-IDF takes a non-const pointer even though parameters are read-only
      esp_err_t err = esp_ble_gap_start_advertising(const_cast<esp_ble_adv_params_t *>(&ADV_PARAMS));
      if (err != ESP_OK) {
        ESP_LOGW(TAG, "esp_ble_gap_start_advertising failed: %d", static_cast<int>(err));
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
        ESP_LOGW(TAG, "GAP adv start failed: status=%d", static_cast<int>(param->adv_start_cmpl.status));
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
      // Chain the next queued PDU immediately instead of waiting for the next loop() tick
      if (this->queue_count_ > 0) {
        this->start_next_tx_();
      }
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
    case AdvTxState::STARTING:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        ESP_LOGW(TAG, "GAP TX state STARTING watchdog timeout, transitioning to STOPPING");
        this->stop_current_tx_();
      }
      return;
    case AdvTxState::CONFIGURING_DATA:
    case AdvTxState::STOPPING:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        ESP_LOGW(TAG, "GAP TX state %u watchdog timeout, resetting to IDLE", static_cast<unsigned>(this->state_));
        this->state_ = AdvTxState::IDLE;
      }
      return;
    case AdvTxState::IDLE:
      if (this->queue_count_ > 0) {
        this->start_next_tx_();
      } else {
        this->disable_loop();
      }
      return;
  }
}

bool XiaomiMeshAdvComponent::start_next_tx_() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  if (esp32_ble::global_ble == nullptr || !esp32_ble::global_ble->is_active() || this->queue_count_ == 0) {
    return false;
  }
  const PduEntry &entry = this->queue_[this->queue_head_];

  // Build BLE Advertising LTV structure: [len = 1 + entry.len][0x2A (SIG Mesh Message)][net_pdu...]
  uint8_t adv_raw[31];
  adv_raw[0] = static_cast<uint8_t>(1 + entry.len);
  adv_raw[1] = 0x2A;
  std::memcpy(&adv_raw[2], entry.data, entry.len);
  const uint32_t adv_len = static_cast<uint32_t>(2 + entry.len);

  this->queue_head_ = static_cast<uint8_t>((this->queue_head_ + 1U) % MAX_QUEUE_LEN);
  this->queue_count_--;

  this->state_ = AdvTxState::CONFIGURING_DATA;
  this->state_deadline_ms_ = millis() + GAP_OP_WATCHDOG_MS;
  esp_err_t err = esp_ble_gap_config_adv_data_raw(adv_raw, adv_len);
  if (err != ESP_OK) {
    ESP_LOGW(TAG, "esp_ble_gap_config_adv_data_raw failed: %d", static_cast<int>(err));
    this->state_ = AdvTxState::IDLE;
    return false;
  }

  ESP_LOGD(TAG, "Queued 0x2A Mesh Message PDU (%u bytes, %" PRIu32 " ms)", static_cast<unsigned>(entry.len),
           static_cast<uint32_t>(this->tx_duration_ms_));
  return true;
#else
  ESP_LOGE(TAG, "Cannot transmit 0x2A Mesh PDU: CONFIG_BT_BLUEDROID_ENABLED is not enabled");
  this->clear_queue_();
  this->disable_loop();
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
