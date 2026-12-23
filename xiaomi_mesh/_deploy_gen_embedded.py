"""Embedded ESP32 C++/Python component sources for `xiaomi_mesh_adv`."""
from __future__ import annotations

_EMBEDDED_INIT_PY = '''"""Optional ESPHome external component for raw SIG BLE Mesh AD Type 0x2A (Mesh Message) TX."""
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
'''

_EMBEDDED_HEADER_H = r'''#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <string>
#include "esphome/core/component.h"
#if defined(__has_include) && __has_include("esphome/core/string_ref.h")
#include "esphome/core/string_ref.h"
#define XIAOMI_MESH_ADV_HAS_STRING_REF 1
#endif

#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
#include "xiaomi_mesh_adv_rust_ffi.h"
#endif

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

#ifndef USE_XIAOMI_MESH_ADV_RUST_FFI
struct AdvFrame {
  static constexpr size_t MAX_PDU_LEN = 29;
  uint8_t data[MAX_PDU_LEN]{};
  uint8_t len{0};
  uint16_t duration_ms{0};  // 0 = use tx_duration_ms_
};

/// Zero-heap-allocation fixed circular queue for raw AD Type 0x2A Mesh PDUs.
template <typename T, uint8_t N>
class StaticRingQueue {
 public:
  bool push_overwrite(const T &item) {
    uint8_t slot;
    bool clean = true;
    if (this->count_ >= N) {
      slot = this->head_;
      this->head_ = static_cast<uint8_t>((this->head_ + 1U) % N);
      this->dropped_++;
      clean = false;
    } else {
      slot = static_cast<uint8_t>((this->head_ + this->count_) % N);
      this->count_++;
    }
    this->slots_[slot] = item;
    return clean;
  }

  const T *peek() const { return (this->count_ == 0) ? nullptr : &this->slots_[this->head_]; }

  void pop() {
    if (this->count_ == 0)
      return;
    this->head_ = static_cast<uint8_t>((this->head_ + 1U) % N);
    this->count_--;
  }

  void clear() {
    this->head_ = 0;
    this->count_ = 0;
  }

  void record_drop() { this->dropped_++; }

  uint8_t size() const { return this->count_; }
  bool empty() const { return this->count_ == 0; }
  uint32_t dropped_count() const { return this->dropped_; }

 private:
  T slots_[N]{};
  uint8_t head_{0};
  uint8_t count_{0};
  uint32_t dropped_{0};
};
#endif

/// Transmits pre-encrypted SIG BLE Mesh Network PDUs as raw `AD Type 0x2A`
/// (Mesh Message) non-connectable BLE advertisements (`ADV_NONCONN_IND`) on ESP32
/// using an event-driven Bluedroid GAP state machine so back-to-back multi-PDU bursts
/// never collide and `loop()` never performs heap allocation.
class XiaomiMeshAdvComponent : public Component
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED) && !defined(USE_XIAOMI_MESH_ADV_STATIC_GAP_CB)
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

  void set_tx_duration_ms(uint16_t ms) {
    this->tx_duration_ms_ = (ms < 20) ? 20 : (ms > 500 ? 500 : ms);
  }
  void set_repeat_count(uint8_t repeats) {
    this->repeat_count_ = (repeats < 1) ? 1 : (repeats > 5 ? 5 : repeats);
  }

  /// Decode one hex PDU or whitespace/comma/semicolon-separated batch and enqueue AD Type 0x2A bursts.
  bool send_mesh_pdu_hex(const char *pdu_hex, size_t len, uint16_t duration_ms = 0, uint8_t repeats = 0);
#ifdef XIAOMI_MESH_ADV_HAS_STRING_REF
  bool send_mesh_pdu_hex(StringRef pdu_hex) { return this->send_mesh_pdu_hex(pdu_hex.c_str(), pdu_hex.size(), 0, 0); }
  bool send_mesh_pdu_hex(StringRef pdu_hex, uint16_t duration_ms, uint8_t repeats) {
    return this->send_mesh_pdu_hex(pdu_hex.c_str(), pdu_hex.size(), duration_ms, repeats);
  }
#endif
  bool send_mesh_pdu_hex(const std::string &pdu_hex) {
    return this->send_mesh_pdu_hex(pdu_hex.data(), pdu_hex.size(), 0, 0);
  }
  bool send_mesh_pdu_hex(const std::string &pdu_hex, uint16_t duration_ms, uint8_t repeats) {
    return this->send_mesh_pdu_hex(pdu_hex.data(), pdu_hex.size(), duration_ms, repeats);
  }

#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
#if defined(USE_XIAOMI_MESH_ADV_STATIC_GAP_CB)
  void gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param);
#else
  void gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) override;
#endif
#endif

 protected:
  static constexpr uint8_t MAX_QUEUE_LEN = 16;
  static constexpr size_t MAX_MESH_PDU_LEN = 29;  // 31-byte BLE ADV cap minus [len][0x2A]

  bool enqueue_pdu_(const uint8_t *data, size_t len, uint16_t duration_ms = 0);
  void clear_queue_() {
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
    xm_adv_init(&this->rust_ctx_, this->tx_duration_ms_);
#else
    this->queue_.clear();
#endif
    this->config_retry_count_ = 0;
  }
  void reset_idle_state_();
  void handle_pre_adv_failure_(const char *reason, int code);
  bool start_next_tx_();
  void stop_current_tx_();

  uint16_t tx_duration_ms_{120};
  uint16_t active_duration_ms_{120};
  uint8_t repeat_count_{1};
  AdvTxState state_{AdvTxState::IDLE};
  uint8_t config_retry_count_{0};
  uint32_t state_deadline_ms_{0};
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
  XmAdvContext rust_ctx_{};
#else
  StaticRingQueue<AdvFrame, MAX_QUEUE_LEN> queue_{};
#endif
};

}  // namespace xiaomi_mesh_adv
}  // namespace esphome
'''
_EMBEDDED_CPP = r'''#include "xiaomi_mesh_adv.h"
#include <algorithm>
#include <cinttypes>
#include <cstring>
#include "esphome/core/hal.h"
#include "esphome/core/log.h"

namespace esphome {
namespace xiaomi_mesh_adv {

static const char *const TAG = "xiaomi_mesh_adv";
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
static constexpr uint32_t GAP_OP_WATCHDOG_MS = 300;
static constexpr uint8_t ADAPTIVE_BURST_QUEUE_THRESHOLD = 4;

static constexpr esp_ble_adv_params_t make_adv_params() {
  esp_ble_adv_params_t params{};
  params.adv_int_min = 0x0020;  // 20 ms
  params.adv_int_max = 0x0020;  // 20 ms
  params.adv_type = ADV_TYPE_NONCONN_IND;
  params.own_addr_type = BLE_ADDR_TYPE_PUBLIC;
  params.channel_map = ADV_CHNL_ALL;
  params.adv_filter_policy = ADV_FILTER_ALLOW_SCAN_ANY_CON_ANY;
  return params;
}

static constexpr esp_ble_adv_params_t ADV_PARAMS = make_adv_params();
#endif

static int hex_nibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return 10 + (c - 'a');
  if (c >= 'A' && c <= 'F') return 10 + (c - 'A');
  return -1;
}

static bool is_pdu_sep(char c) {
  return c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == ',' || c == ';';
}

void XiaomiMeshAdvComponent::setup() {
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
  xm_adv_init(&this->rust_ctx_, this->tx_duration_ms_);
#endif
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
#if !defined(USE_XIAOMI_MESH_ADV_STATIC_GAP_CB)
  esp32_ble::global_ble->register_gap_event_handler(this);
#endif
#else
  ESP_LOGE(TAG, "CONFIG_BT_BLUEDROID_ENABLED is not enabled; 0x2A Mesh ADV TX is unavailable");
#endif
  this->disable_loop();
}

void XiaomiMeshAdvComponent::reset_idle_state_() {
  this->state_ = AdvTxState::IDLE;
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
  xm_adv_on_stopped(&this->rust_ctx_, millis(), nullptr);
#endif
}

void XiaomiMeshAdvComponent::handle_pre_adv_failure_(const char *reason, int code) {
  this->state_ = AdvTxState::IDLE;
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
  if (xm_adv_on_failed(&this->rust_ctx_)) {
    this->enable_loop();
    ESP_LOGW(TAG, "%s (%d), retaining PDU for retry", reason, code);
  } else {
    ESP_LOGW(TAG, "%s (%d), dropping PDU after retry", reason, code);
  }
#else
  if (!this->queue_.empty()) {
    if (this->config_retry_count_ < 1) {
      this->config_retry_count_++;
      this->enable_loop();
      ESP_LOGW(TAG, "%s (%d), retaining PDU for retry", reason, code);
    } else {
      this->config_retry_count_ = 0;
      this->queue_.pop();
      this->queue_.record_drop();
      ESP_LOGW(TAG, "%s (%d), dropping PDU after retry", reason, code);
    }
  }
#endif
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
  ESP_LOGCONFIG(TAG, "  Burst duration: %" PRIu32 " ms (adaptive 60 ms at depth >= 4)",
                static_cast<uint32_t>(this->tx_duration_ms_));
  ESP_LOGCONFIG(TAG, "  Repeat count: %u", static_cast<unsigned>(this->repeat_count_));
  ESP_LOGCONFIG(TAG, "  Queue capacity: %u frames (zero-heap ring)", static_cast<unsigned>(MAX_QUEUE_LEN));
}

bool XiaomiMeshAdvComponent::enqueue_pdu_(const uint8_t *data, size_t len, uint16_t duration_ms) {
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
  if (!xm_adv_validate_pdu(data, len)) {
    ESP_LOGW(TAG, "Mesh PDU length out of bounds: %u", static_cast<unsigned>(len));
    return false;
  }
  if (!xm_adv_enqueue(&this->rust_ctx_, data, len, duration_ms, 1)) {
    ESP_LOGW(TAG, "Mesh ADV TX queue full (%u), overwriting oldest PDU", static_cast<unsigned>(MAX_QUEUE_LEN));
    this->config_retry_count_ = 0;
  }
#else
  if (data == nullptr || len < 14 || len > MAX_MESH_PDU_LEN) {
    ESP_LOGW(TAG, "Mesh PDU length out of bounds: %u", static_cast<unsigned>(len));
    return false;
  }
  AdvFrame frame{};
  std::memcpy(frame.data, data, len);
  frame.len = static_cast<uint8_t>(len);
  frame.duration_ms = duration_ms;
  if (!this->queue_.push_overwrite(frame)) {
    ESP_LOGW(TAG, "Mesh ADV TX queue full (%u), overwriting oldest PDU", static_cast<unsigned>(MAX_QUEUE_LEN));
    this->config_retry_count_ = 0;
  }
#endif
  this->enable_loop();
  return true;
}

bool XiaomiMeshAdvComponent::send_mesh_pdu_hex(const char *pdu_hex, size_t n, uint16_t duration_ms, uint8_t repeats) {
  if (pdu_hex == nullptr) {
    ESP_LOGW(TAG, "Null Mesh PDU hex input");
    return false;
  }
  // Pass 1: Zero-buffer validation & token counting (eliminates 480-byte stack array on ESP32)
  size_t pos = 0;
  size_t token_count = 0;
  bool truncated_tokens = false;
  while (pos < n) {
    while (pos < n && is_pdu_sep(pdu_hex[pos]))
      pos++;
    if (pos >= n)
      break;
    const size_t start = pos;
    while (pos < n && !is_pdu_sep(pdu_hex[pos])) {
      if (hex_nibble(pdu_hex[pos]) < 0) {
        ESP_LOGW(TAG, "Invalid hex character in Mesh PDU");
        return false;
      }
      pos++;
    }
    const size_t tok_len = pos - start;
    if (tok_len < 28 || (tok_len % 2) != 0 || tok_len > MAX_MESH_PDU_LEN * 2) {
      ESP_LOGW(TAG, "Invalid Mesh PDU hex length: %u", static_cast<unsigned>(tok_len));
      return false;
    }
    if (token_count >= MAX_QUEUE_LEN) {
      truncated_tokens = true;
      continue;
    }
    token_count++;
  }
  if (truncated_tokens) {
    ESP_LOGW(TAG, "Batch exceeded %u PDUs; truncated extra tokens", static_cast<unsigned>(MAX_QUEUE_LEN));
  }
  if (token_count == 0) {
    ESP_LOGW(TAG, "Empty Mesh PDU hex input");
    return false;
  }

  const uint16_t eff_duration =
      (duration_ms == 0) ? 0 : (duration_ms < 20 ? 20 : (duration_ms > 500 ? 500 : duration_ms));
  uint8_t eff_repeats = (repeats == 0) ? this->repeat_count_ : (repeats > 5 ? 5 : repeats);
  const size_t max_reps = std::max<size_t>(1, MAX_QUEUE_LEN / token_count);
  if (eff_repeats > max_reps) {
    eff_repeats = static_cast<uint8_t>(max_reps);
    ESP_LOGW(TAG, "Capped repeats to %u so batch fits %u-slot queue", static_cast<unsigned>(eff_repeats),
             static_cast<unsigned>(MAX_QUEUE_LEN));
  }

  // Pass 2: Stream-decode each validated token using a single 29-byte stack buffer
  uint8_t pdu_buf[MAX_MESH_PDU_LEN]{};
  for (uint8_t rep = 0; rep < eff_repeats; rep++) {
    size_t scan = 0;
    size_t emitted = 0;
    while (scan < n && emitted < token_count) {
      while (scan < n && is_pdu_sep(pdu_hex[scan]))
        scan++;
      if (scan >= n)
        break;
      const size_t start = scan;
      while (scan < n && !is_pdu_sep(pdu_hex[scan]))
        scan++;
      const size_t raw_len = (scan - start) / 2;
      for (size_t i = 0; i < raw_len; i++) {
        const int hi = hex_nibble(pdu_hex[start + i * 2]);
        const int lo = hex_nibble(pdu_hex[start + i * 2 + 1]);
        pdu_buf[i] = static_cast<uint8_t>((hi << 4) | lo);
      }
      if (!this->enqueue_pdu_(pdu_buf, raw_len, eff_duration)) {
        return false;
      }
      emitted++;
    }
  }
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
  if (this->state_ == AdvTxState::IDLE && xm_adv_queue_len(&this->rust_ctx_) > 0) {
#else
  if (this->state_ == AdvTxState::IDLE && !this->queue_.empty()) {
#endif
    this->start_next_tx_();
  }
  return true;
#else
  return this->start_next_tx_();
#endif
}

#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
void XiaomiMeshAdvComponent::gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) {
  switch (event) {
    case ESP_GAP_BLE_ADV_DATA_RAW_SET_COMPLETE_EVT: {
      if (this->state_ != AdvTxState::CONFIGURING_DATA)
        return;
      if (param != nullptr && param->adv_data_raw_cmpl.status != ESP_BT_STATUS_SUCCESS) {
        this->handle_pre_adv_failure_("GAP raw adv data set failed",
                                      static_cast<int>(param->adv_data_raw_cmpl.status));
        return;
      }
      esp_err_t err = esp_ble_gap_start_advertising(const_cast<esp_ble_adv_params_t *>(&ADV_PARAMS));
      if (err != ESP_OK) {
        this->handle_pre_adv_failure_("esp_ble_gap_start_advertising failed", static_cast<int>(err));
        return;
      }
      this->state_ = AdvTxState::STARTING;
      this->state_deadline_ms_ = millis() + GAP_OP_WATCHDOG_MS;
      break;
    }
    case ESP_GAP_BLE_ADV_START_COMPLETE_EVT: {
      if (this->state_ != AdvTxState::STARTING) {
        if (this->state_ != AdvTxState::STOPPING && param != nullptr &&
            param->adv_start_cmpl.status == ESP_BT_STATUS_SUCCESS) {
          esp_ble_gap_stop_advertising();
        }
        return;
      }
      if (param != nullptr && param->adv_start_cmpl.status != ESP_BT_STATUS_SUCCESS) {
        this->handle_pre_adv_failure_("GAP adv start failed",
                                      static_cast<int>(param->adv_start_cmpl.status));
        return;
      }
      const uint32_t now = millis();
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
      xm_adv_on_started(&this->rust_ctx_, now);
#else
      this->queue_.pop();
      this->config_retry_count_ = 0;
#endif
      this->state_ = AdvTxState::ADVERTISING;
      this->state_deadline_ms_ = now + this->active_duration_ms_;
      break;
    }
    case ESP_GAP_BLE_ADV_STOP_COMPLETE_EVT: {
      if (this->state_ != AdvTxState::STOPPING)
        return;
      if (param != nullptr && param->adv_stop_cmpl.status != ESP_BT_STATUS_SUCCESS) {
        ESP_LOGW(TAG, "GAP adv stop completed with status=%d", static_cast<int>(param->adv_stop_cmpl.status));
      }
      this->reset_idle_state_();
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
      if (xm_adv_queue_len(&this->rust_ctx_) > 0) {
#else
      if (!this->queue_.empty()) {
#endif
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
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  if (this->state_ != AdvTxState::IDLE &&
      (esp32_ble::global_ble == nullptr || !esp32_ble::global_ble->is_active())) {
    this->reset_idle_state_();
    return;
  }
#endif
  const uint32_t now = millis();
  switch (this->state_) {
    case AdvTxState::ADVERTISING:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        this->stop_current_tx_();
      }
      return;
    case AdvTxState::STARTING:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        this->handle_pre_adv_failure_("GAP TX state STARTING watchdog timeout", -1);
        this->stop_current_tx_();
      }
      return;
    case AdvTxState::CONFIGURING_DATA:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        this->handle_pre_adv_failure_("GAP TX state CONFIGURING_DATA watchdog timeout", -1);
      }
      return;
    case AdvTxState::STOPPING:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        ESP_LOGW(TAG, "GAP TX state STOPPING watchdog timeout, resetting to IDLE");
        this->reset_idle_state_();
      }
      return;
    case AdvTxState::IDLE:
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
      if (xm_adv_queue_len(&this->rust_ctx_) > 0) {
#else
      if (!this->queue_.empty()) {
#endif
        this->start_next_tx_();
      } else {
        this->disable_loop();
      }
      return;
  }
}

bool XiaomiMeshAdvComponent::start_next_tx_() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  if (esp32_ble::global_ble == nullptr || !esp32_ble::global_ble->is_active()) {
    return false;
  }
#ifdef USE_XIAOMI_MESH_ADV_RUST_FFI
  XmAdvTickOut tick_out{};
  if (xm_adv_tick(&this->rust_ctx_, millis(), &tick_out) != 1 || tick_out.adv_len == 0) {
    return false;
  }
  const uint16_t eff_duration_ms = tick_out.duration_ms;
  this->active_duration_ms_ = eff_duration_ms;
  this->state_ = AdvTxState::CONFIGURING_DATA;
  this->state_deadline_ms_ = millis() + GAP_OP_WATCHDOG_MS;
  esp_err_t err = esp_ble_gap_config_adv_data_raw(tick_out.adv_raw, tick_out.adv_len);
  if (err != ESP_OK) {
    this->handle_pre_adv_failure_("esp_ble_gap_config_adv_data_raw failed", static_cast<int>(err));
    return false;
  }
  return true;
#else
  const AdvFrame *entry = this->queue_.peek();
  if (entry == nullptr) {
    return false;
  }

  uint8_t adv_raw[31];
  adv_raw[0] = static_cast<uint8_t>(1 + entry->len);
  adv_raw[1] = 0x2A;
  std::memcpy(&adv_raw[2], entry->data, entry->len);
  const uint32_t adv_len = static_cast<uint32_t>(2 + entry->len);
  uint16_t eff_duration_ms = entry->duration_ms;
  if (eff_duration_ms == 0) {
    eff_duration_ms = this->tx_duration_ms_;
    if (this->queue_.size() >= ADAPTIVE_BURST_QUEUE_THRESHOLD && eff_duration_ms > 60) {
      const uint16_t half = static_cast<uint16_t>(eff_duration_ms / 2);
      eff_duration_ms = (half < 55) ? 55 : (half > 70 ? 70 : half);
    }
  }

  this->active_duration_ms_ = eff_duration_ms;
  this->state_ = AdvTxState::CONFIGURING_DATA;
  this->state_deadline_ms_ = millis() + GAP_OP_WATCHDOG_MS;
  esp_err_t err = esp_ble_gap_config_adv_data_raw(adv_raw, adv_len);
  if (err != ESP_OK) {
    this->handle_pre_adv_failure_("esp_ble_gap_config_adv_data_raw failed", static_cast<int>(err));
    return false;
  }

  ESP_LOGD(TAG, "Configuring 0x2A Mesh Message PDU (%u bytes, %" PRIu32 " ms)", static_cast<unsigned>(entry->len),
           static_cast<uint32_t>(eff_duration_ms));
  return true;
#endif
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
    ESP_LOGW(TAG, "esp_ble_gap_stop_advertising failed: %d", static_cast<int>(err));
    this->reset_idle_state_();
  }
#else
  this->reset_idle_state_();
#endif
}

}  // namespace xiaomi_mesh_adv
}  // namespace esphome
'''
