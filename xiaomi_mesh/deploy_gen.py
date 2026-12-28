"""ESPHome `xiaomi_mesh_adv` firmware YAML generator, offline ZIP bundler, and Docker proxy generator."""
from __future__ import annotations

import base64
import io
import re
import secrets
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_NODE_NAME_RE = re.compile(r"[^a-z0-9-]+")
_B64_32_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")
_SECRET_REF_RE = re.compile(r"^!secret[ \t]+[A-Za-z0-9_.-]+$")
_SAFE_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")


@dataclass(frozen=True, slots=True)
class BoardProfile:
    """Hardware profile for generating an ESPHome `xiaomi_mesh_adv` node configuration."""

    key: str
    label: str
    board: str
    variant: str
    network: str = "wifi"
    ethernet_block: str = ""


BOARD_PROFILES: dict[str, BoardProfile] = {
    "esp32dev": BoardProfile(
        key="esp32dev",
        label="ESP32 通用开发板 (ESP32-WROOM / esp32dev)",
        board="esp32dev",
        variant="esp32",
    ),
    "esp32c3": BoardProfile(
        key="esp32c3",
        label="ESP32-C3 SuperMini / DevKitM (esp32-c3-devkitm-1)",
        board="esp32-c3-devkitm-1",
        variant="esp32c3",
    ),
    "esp32s3": BoardProfile(
        key="esp32s3",
        label="ESP32-S3 DevKitC (esp32-s3-devkitc-1)",
        board="esp32-s3-devkitc-1",
        variant="esp32s3",
    ),
    "esp32c6": BoardProfile(
        key="esp32c6",
        label="ESP32-C6 DevKitC (esp32-c6-devkitc-1)",
        board="esp32-c6-devkitc-1",
        variant="esp32c6",
    ),
    "xiao_esp32c3": BoardProfile(
        key="xiao_esp32c3",
        label="Seeed Studio XIAO ESP32-C3",
        board="seeed_xiao_esp32c3",
        variant="esp32c3",
    ),
    "xiao_esp32s3": BoardProfile(
        key="xiao_esp32s3",
        label="Seeed Studio XIAO ESP32-S3",
        board="seeed_xiao_esp32s3",
        variant="esp32s3",
    ),
    "m5stack_atom": BoardProfile(
        key="m5stack_atom",
        label="M5Stack Atom Lite / Matrix (m5stack-atom)",
        board="m5stack-atom",
        variant="esp32",
    ),
    "wt32_eth01": BoardProfile(
        key="wt32_eth01",
        label="WT32-ETH01 有线以太网 + ESP32 蓝牙代理",
        board="wt32-eth01",
        variant="esp32",
        network="ethernet",
        ethernet_block=(
            "ethernet:\n"
            "  type: LAN8720\n"
            "  mdc_pin: GPIO23\n"
            "  mdio_pin: GPIO18\n"
            "  clk:\n"
            "    pin: GPIO0\n"
            "    mode: CLK_EXT_IN\n"
            "  phy_addr: 1\n"
            "  power_pin: GPIO16\n"
        ),
    ),
    "olimex_poe": BoardProfile(
        key="olimex_poe",
        label="Olimex ESP32-POE-ISO 有线 PoE 蓝牙代理",
        board="esp32-poe-iso",
        variant="esp32",
        network="ethernet",
        ethernet_block=(
            "ethernet:\n"
            "  type: LAN8720\n"
            "  mdc_pin: GPIO23\n"
            "  mdio_pin: GPIO18\n"
            "  clk:\n"
            "    pin: GPIO17\n"
            "    mode: CLK_OUT\n"
            "  phy_addr: 0\n"
            "  power_pin: GPIO12\n"
        ),
    ),
}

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
    # Enable Bluedroid BLE 4.2 raw advertising APIs across ESP-IDF 5.x / 6.x
    esp32.add_idf_sdkconfig_option("CONFIG_BT_BLE_42_ADV_EN", True)
'''

_EMBEDDED_HEADER_H = r'''#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <string>
#include "esphome/core/component.h"
#if defined(__has_include) && __has_include("esphome/core/string_ref.h")
#include "esphome/core/string_ref.h"
#define XIAOMI_MESH_ADV_HAS_STRING_REF 1
#endif

#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
#include "esphome/components/esp32_ble/ble.h"
#include <esp_gap_ble_api.h>
#endif

#ifdef ESP_PLATFORM
#include <freertos/FreeRTOS.h>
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

using BackgroundAdvActiveFn = bool (*)(void *ctx);
using BackgroundAdvResumeFn = void (*)(void *ctx);
using BackgroundAdvPreemptFn = bool (*)(void *ctx);

/// Transmits pre-encrypted SIG BLE Mesh Network PDUs as raw `AD Type 0x2A`
/// (Mesh Message) non-connectable BLE advertisements (`ADV_NONCONN_IND`) on ESP32
/// using a dual-core-safe Bluedroid GAP state machine so back-to-back multi-PDU bursts
/// (e.g., SIG+MIoT dual fallback or segmented PDUs) never collide or race across tasks.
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

  /// True while a P0 0x2A Mesh PDU is queued or actively using the Bluedroid GAP advertiser.
  bool is_busy() const {
    this->enter_lock_();
    const bool busy = (this->state_ != AdvTxState::IDLE || this->queue_count_ > 0);
    this->exit_lock_();
    return busy;
  }

  /// Register a lower-priority (P1) background advertiser (e.g. MiBeacon sensor sync)
  /// so P0 cleanly stops active P1 advertising before 0x2A TX and yields GAP back on IDLE.
  void set_background_advertiser(void *ctx, BackgroundAdvActiveFn is_active_fn,
                                 BackgroundAdvResumeFn on_idle_resume_fn,
                                 BackgroundAdvPreemptFn on_preempt_fn = nullptr) {
    this->enter_lock_();
    this->bg_adv_ctx_ = ctx;
    this->bg_adv_is_active_fn_ = is_active_fn;
    this->bg_adv_resume_fn_ = on_idle_resume_fn;
    this->bg_adv_preempt_fn_ = on_preempt_fn;
    this->exit_lock_();
  }

  /// Decode one hex PDU or whitespace/comma/semicolon-separated batch and enqueue AD Type 0x2A bursts.
  bool send_mesh_pdu_hex(const char *pdu_hex, size_t len, uint16_t duration_ms = 0, uint8_t repeats = 0);
#ifdef XIAOMI_MESH_ADV_HAS_STRING_REF
  bool send_mesh_pdu_hex(StringRef pdu_hex) { return this->send_mesh_pdu_hex(pdu_hex.c_str(), pdu_hex.size(), 0, 0); }
  bool send_mesh_pdu_hex(StringRef pdu_hex, uint16_t duration_ms, uint8_t repeats) {
    return this->send_mesh_pdu_hex(pdu_hex.c_str(), pdu_hex.size(), duration_ms, repeats);
  }
#endif
  bool send_mesh_pdu_hex(const char *pdu_hex) {
    return this->send_mesh_pdu_hex(pdu_hex, pdu_hex != nullptr ? std::strlen(pdu_hex) : 0, 0, 0);
  }
  bool send_mesh_pdu_hex(const char *pdu_hex, uint16_t duration_ms, uint8_t repeats) {
    return this->send_mesh_pdu_hex(pdu_hex, pdu_hex != nullptr ? std::strlen(pdu_hex) : 0, duration_ms, repeats);
  }
  bool send_mesh_pdu_hex(const std::string &pdu_hex) {
    return this->send_mesh_pdu_hex(pdu_hex.data(), pdu_hex.size(), 0, 0);
  }
  bool send_mesh_pdu_hex(const std::string &pdu_hex, uint16_t duration_ms, uint8_t repeats) {
    return this->send_mesh_pdu_hex(pdu_hex.data(), pdu_hex.size(), duration_ms, repeats);
  }

  /// Decode one raw 3..31-byte BLE ADV frame or pipe/whitespace/comma/semicolon-separated burst
  /// (e.g. Midea HomLux 0x06A8 "ctrl_hex|end_hex") and transmit verbatim via the shared GAP arbiter.
  bool send_raw_adv_hex(const char *hex_data, size_t len, uint16_t duration_ms = 180, uint8_t repeats = 1);
#ifdef XIAOMI_MESH_ADV_HAS_STRING_REF
  bool send_raw_adv_hex(StringRef hex_data) {
    return this->send_raw_adv_hex(hex_data.c_str(), hex_data.size(), 180, 1);
  }
  bool send_raw_adv_hex(StringRef hex_data, uint16_t duration_ms, uint8_t repeats) {
    return this->send_raw_adv_hex(hex_data.c_str(), hex_data.size(), duration_ms, repeats);
  }
#endif
  bool send_raw_adv_hex(const char *hex_data) {
    return this->send_raw_adv_hex(hex_data, hex_data != nullptr ? std::strlen(hex_data) : 0, 180, 1);
  }
  bool send_raw_adv_hex(const char *hex_data, uint16_t duration_ms, uint8_t repeats) {
    return this->send_raw_adv_hex(hex_data, hex_data != nullptr ? std::strlen(hex_data) : 0, duration_ms, repeats);
  }
  bool send_raw_adv_hex(const std::string &hex_data) {
    return this->send_raw_adv_hex(hex_data.data(), hex_data.size(), 180, 1);
  }
  bool send_raw_adv_hex(const std::string &hex_data, uint16_t duration_ms, uint8_t repeats) {
    return this->send_raw_adv_hex(hex_data.data(), hex_data.size(), duration_ms, repeats);
  }

#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
#if defined(USE_XIAOMI_MESH_ADV_STATIC_GAP_CB)
  void gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param);
#else
  void gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) override;
#endif
#endif

 protected:
  static constexpr uint8_t MAX_QUEUE_LEN = 32;
  static constexpr size_t MAX_MESH_PDU_LEN = 29;  // 31-byte BLE ADV cap minus [len][0x2A]
  static constexpr size_t MAX_RAW_ADV_LEN = 31;   // Full 31-byte BLE legacy ADV payload
  static constexpr uint8_t MAX_TX_RETRIES = 2;    // up to 3 total attempts per PDU

  struct PduEntry {
    uint8_t data[MAX_RAW_ADV_LEN];
    uint8_t len{0};
    bool is_raw_adv{false};
    uint16_t duration_ms{0};  // 0 = use tx_duration_ms_
  };

  inline void enter_lock_() const {
#ifdef ESP_PLATFORM
    portENTER_CRITICAL(&this->lock_);
#endif
  }
  inline void exit_lock_() const {
#ifdef ESP_PLATFORM
    portEXIT_CRITICAL(&this->lock_);
#endif
  }

  bool enqueue_pdu_(const uint8_t *data, size_t len, uint16_t duration_ms = 0, bool is_raw_adv = false);
  void clear_queue_locked_() {
    this->queue_head_ = 0;
    this->queue_count_ = 0;
    this->tx_retry_count_ = 0;
  }
  void pop_queue_head_locked_();
  void fail_current_tx_();
  bool start_next_tx_();
  void stop_current_tx_();
  void notify_idle_if_drained_();

#ifdef ESP_PLATFORM
  mutable portMUX_TYPE lock_ = portMUX_INITIALIZER_UNLOCKED;
#endif
  uint16_t tx_duration_ms_{120};
  uint16_t active_duration_ms_{120};
  uint8_t repeat_count_{1};
  AdvTxState state_{AdvTxState::IDLE};
  bool preempt_stopping_{false};
  bool awaiting_stale_start_stop_{false};
  bool pending_fail_on_stop_{false};
  uint8_t stale_cfg_ignores_{0};
  uint8_t queue_head_{0};
  uint8_t queue_count_{0};
  uint8_t tx_retry_count_{0};
  uint32_t state_deadline_ms_{0};
  uint32_t stale_start_guard_until_ms_{0};
  void *bg_adv_ctx_{nullptr};
  BackgroundAdvActiveFn bg_adv_is_active_fn_{nullptr};
  BackgroundAdvResumeFn bg_adv_resume_fn_{nullptr};
  BackgroundAdvPreemptFn bg_adv_preempt_fn_{nullptr};
  std::array<PduEntry, MAX_QUEUE_LEN> queue_{};
};

}  // namespace xiaomi_mesh_adv
}  // namespace esphome
'''
_EMBEDDED_CPP = r'''#include "xiaomi_mesh_adv.h"
#include <algorithm>
#include <cinttypes>
#include <cstring>
#include "esphome/core/application.h"
#include "esphome/core/hal.h"
#include "esphome/core/log.h"

namespace esphome {
namespace xiaomi_mesh_adv {

static const char *const TAG = "xiaomi_mesh_adv";
static constexpr uint32_t STALE_START_GUARD_MS = 2000;
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
static constexpr uint32_t GAP_OP_WATCHDOG_MS = 300;
static constexpr uint8_t ADAPTIVE_BURST_QUEUE_THRESHOLD = 2;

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

static bool is_raw_adv_sep(char c) {
  return is_pdu_sep(c) || c == '|';
}

static bool validate_raw_ble_adv_ltv(const uint8_t *data, size_t len) {
  if (data == nullptr || len < 3 || len > 31)
    return false;
  size_t pos = 0;
  bool saw_non_empty = false;
  while (pos < len) {
    const uint8_t ad_len = data[pos];
    if (ad_len == 0) {
      ++pos;
      continue;
    }
    if (pos + 1U + static_cast<size_t>(ad_len) > len)
      return false;
    saw_non_empty = true;
    pos += 1U + static_cast<size_t>(ad_len);
  }
  return saw_non_empty;
}

void XiaomiMeshAdvComponent::setup() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
#if !defined(USE_XIAOMI_MESH_ADV_STATIC_GAP_CB)
  if (esp32_ble::global_ble != nullptr) {
    esp32_ble::global_ble->register_gap_event_handler(this);
  }
#endif
#else
  ESP_LOGE(TAG, "CONFIG_BT_BLUEDROID_ENABLED is not enabled; 0x2A Mesh ADV TX is unavailable");
#endif
  this->disable_loop();
}

void XiaomiMeshAdvComponent::on_shutdown() {
  bool should_stop = false;
  this->enter_lock_();
  should_stop = (this->state_ == AdvTxState::ADVERTISING || this->state_ == AdvTxState::STARTING);
  if (this->state_ == AdvTxState::CONFIGURING_DATA && this->stale_cfg_ignores_ < 0xFF) {
    this->stale_cfg_ignores_++;
  }
  this->state_ = AdvTxState::IDLE;
  this->preempt_stopping_ = false;
  this->awaiting_stale_start_stop_ = false;
  this->pending_fail_on_stop_ = false;
  this->state_deadline_ms_ = 0;
  this->stale_start_guard_until_ms_ = 0;
  this->clear_queue_locked_();
  this->exit_lock_();

#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  if (should_stop) {
    esp_ble_gap_stop_advertising();
  }
#else
  (void) should_stop;
#endif
  this->disable_loop();
}

void XiaomiMeshAdvComponent::dump_config() {
  ESP_LOGCONFIG(TAG, "Xiaomi Mesh ADV-Bearer TX (AD Type 0x2A Mesh Message):");
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  ESP_LOGCONFIG(TAG, "  Burst duration: %" PRIu32 " ms (adaptive 60 ms at depth >= %u)",
                static_cast<uint32_t>(this->tx_duration_ms_),
                static_cast<unsigned>(ADAPTIVE_BURST_QUEUE_THRESHOLD));
#else
  ESP_LOGCONFIG(TAG, "  Burst duration: %" PRIu32 " ms", static_cast<uint32_t>(this->tx_duration_ms_));
#endif
  ESP_LOGCONFIG(TAG, "  Repeat count: %u", static_cast<unsigned>(this->repeat_count_));
  ESP_LOGCONFIG(TAG, "  Queue capacity: %u frames (zero-heap ring)", static_cast<unsigned>(MAX_QUEUE_LEN));
}

void XiaomiMeshAdvComponent::notify_idle_if_drained_() {
  BackgroundAdvResumeFn resume_fn = nullptr;
  void *resume_ctx = nullptr;
  this->enter_lock_();
  this->preempt_stopping_ = false;
  if (this->state_ == AdvTxState::IDLE && this->queue_count_ == 0 && this->bg_adv_resume_fn_ != nullptr) {
    resume_fn = this->bg_adv_resume_fn_;
    resume_ctx = this->bg_adv_ctx_;
  }
  this->exit_lock_();

  if (resume_fn != nullptr) {
    ESP_LOGI(TAG, "0x2A Mesh burst complete -> resuming background BLE advertiser");
    resume_fn(resume_ctx);
  }
}

bool XiaomiMeshAdvComponent::enqueue_pdu_(const uint8_t *data, size_t len, uint16_t duration_ms, bool is_raw_adv) {
  if (is_raw_adv) {
    if (!validate_raw_ble_adv_ltv(data, len)) {
      ESP_LOGW(TAG, "Raw BLE ADV frame invalid or out of bounds: %u", static_cast<unsigned>(len));
      return false;
    }
  } else if (data == nullptr || len < 14 || len > MAX_MESH_PDU_LEN) {
    ESP_LOGW(TAG, "Mesh PDU length out of bounds: %u", static_cast<unsigned>(len));
    return false;
  }

  uint8_t evict_kind = 0;  // 0 = none, 1 = evicted queued slot, 2 = overwrote head
  this->enter_lock_();
  uint8_t slot;
  if (this->queue_count_ >= MAX_QUEUE_LEN) {
    if (this->state_ == AdvTxState::CONFIGURING_DATA || this->state_ == AdvTxState::STARTING ||
        this->preempt_stopping_ || this->pending_fail_on_stop_) {
      evict_kind = 1;
      for (uint8_t i = 1; i < MAX_QUEUE_LEN - 1; i++) {
        const uint8_t dst = static_cast<uint8_t>((this->queue_head_ + i) % MAX_QUEUE_LEN);
        const uint8_t src = static_cast<uint8_t>((this->queue_head_ + i + 1U) % MAX_QUEUE_LEN);
        this->queue_[dst] = this->queue_[src];
      }
      slot = static_cast<uint8_t>((this->queue_head_ + MAX_QUEUE_LEN - 1U) % MAX_QUEUE_LEN);
    } else {
      evict_kind = 2;
      slot = this->queue_head_;
      this->queue_head_ = static_cast<uint8_t>((this->queue_head_ + 1U) % MAX_QUEUE_LEN);
      if (this->state_ == AdvTxState::IDLE) {
        this->tx_retry_count_ = 0;
      }
    }
  } else {
    slot = static_cast<uint8_t>((this->queue_head_ + this->queue_count_) % MAX_QUEUE_LEN);
    this->queue_count_++;
  }
  std::memcpy(this->queue_[slot].data, data, len);
  this->queue_[slot].len = static_cast<uint8_t>(len);
  this->queue_[slot].is_raw_adv = is_raw_adv;
  this->queue_[slot].duration_ms = duration_ms;
  this->exit_lock_();

  if (evict_kind == 1) {
    ESP_LOGW(TAG, "Mesh ADV TX queue full (%u) while TX in flight, dropping oldest queued PDU",
             static_cast<unsigned>(MAX_QUEUE_LEN));
  } else if (evict_kind == 2) {
    ESP_LOGW(TAG, "Mesh ADV TX queue full (%u), overwriting oldest PDU", static_cast<unsigned>(MAX_QUEUE_LEN));
  }
  this->enable_loop();
  return true;
}

bool XiaomiMeshAdvComponent::send_mesh_pdu_hex(const char *pdu_hex, size_t n, uint16_t duration_ms, uint8_t repeats) {
  if (pdu_hex == nullptr) {
    ESP_LOGW(TAG, "Null Mesh PDU hex input");
    return false;
  }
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

  this->enter_lock_();
  const uint8_t cur_q = this->queue_count_;
  this->exit_lock_();

  const size_t avail_slots = (cur_q < MAX_QUEUE_LEN) ? static_cast<size_t>(MAX_QUEUE_LEN - cur_q) : 1U;
  const size_t max_reps = std::max<size_t>(1, avail_slots / token_count);
  if (eff_repeats > max_reps) {
    eff_repeats = static_cast<uint8_t>(max_reps);
    ESP_LOGW(TAG, "Capped repeats to %u so batch fits available queue capacity (%u/%u free)",
             static_cast<unsigned>(eff_repeats), static_cast<unsigned>(MAX_QUEUE_LEN - std::min(cur_q, MAX_QUEUE_LEN)),
             static_cast<unsigned>(MAX_QUEUE_LEN));
  }

  uint8_t raw[MAX_MESH_PDU_LEN];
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
        raw[i] = static_cast<uint8_t>((hi << 4) | lo);
      }
      if (!this->enqueue_pdu_(raw, raw_len, eff_duration)) {
        return false;
      }
      emitted++;
    }
  }

  this->enter_lock_();
  const uint8_t q_after = this->queue_count_;
  const bool should_start = (this->state_ == AdvTxState::IDLE && q_after > 0);
  this->exit_lock_();

  ESP_LOGI(TAG, "Queued 0x2A Mesh burst: %u PDU(s) x %u repeat(s) (queue=%u)",
           static_cast<unsigned>(token_count), static_cast<unsigned>(eff_repeats),
           static_cast<unsigned>(q_after));
  if (should_start) {
    this->start_next_tx_();
  }
  return true;
}

bool XiaomiMeshAdvComponent::send_raw_adv_hex(const char *hex_data, size_t n, uint16_t duration_ms, uint8_t repeats) {
  if (hex_data == nullptr) {
    ESP_LOGW(TAG, "Null raw BLE ADV hex input");
    return false;
  }
  size_t pos = 0;
  size_t token_count = 0;
  bool truncated_tokens = false;
  uint8_t probe_raw[MAX_RAW_ADV_LEN];
  while (pos < n) {
    while (pos < n && is_raw_adv_sep(hex_data[pos]))
      pos++;
    if (pos >= n)
      break;
    const size_t start = pos;
    while (pos < n && !is_raw_adv_sep(hex_data[pos])) {
      if (hex_nibble(hex_data[pos]) < 0) {
        ESP_LOGW(TAG, "Invalid hex character in raw BLE ADV");
        return false;
      }
      pos++;
    }
    const size_t tok_len = pos - start;
    if (tok_len < 6 || (tok_len % 2) != 0 || tok_len > MAX_RAW_ADV_LEN * 2) {
      ESP_LOGW(TAG, "Invalid raw BLE ADV hex length: %u", static_cast<unsigned>(tok_len));
      return false;
    }
    const size_t raw_len = tok_len / 2;
    for (size_t i = 0; i < raw_len; i++) {
      const int hi = hex_nibble(hex_data[start + i * 2]);
      const int lo = hex_nibble(hex_data[start + i * 2 + 1]);
      probe_raw[i] = static_cast<uint8_t>((hi << 4) | lo);
    }
    if (!validate_raw_ble_adv_ltv(probe_raw, raw_len)) {
      ESP_LOGW(TAG, "Invalid BLE LTV framing in raw ADV payload");
      return false;
    }
    if (token_count >= MAX_QUEUE_LEN) {
      truncated_tokens = true;
      continue;
    }
    token_count++;
  }
  if (truncated_tokens) {
    ESP_LOGW(TAG, "Raw ADV batch exceeded %u frames; truncated extra tokens", static_cast<unsigned>(MAX_QUEUE_LEN));
  }
  if (token_count == 0) {
    ESP_LOGW(TAG, "Empty raw BLE ADV hex input");
    return false;
  }

  const uint16_t eff_duration =
      (duration_ms == 0) ? 180 : (duration_ms < 20 ? 20 : (duration_ms > 500 ? 500 : duration_ms));
  uint8_t eff_repeats = (repeats == 0) ? 1 : (repeats > 5 ? 5 : repeats);

  this->enter_lock_();
  const uint8_t cur_q = this->queue_count_;
  this->exit_lock_();

  const size_t avail_slots = (cur_q < MAX_QUEUE_LEN) ? static_cast<size_t>(MAX_QUEUE_LEN - cur_q) : 1U;
  const size_t max_reps = std::max<size_t>(1, avail_slots / token_count);
  if (eff_repeats > max_reps) {
    eff_repeats = static_cast<uint8_t>(max_reps);
  }

  uint8_t raw[MAX_RAW_ADV_LEN];
  for (uint8_t rep = 0; rep < eff_repeats; rep++) {
    size_t scan = 0;
    size_t emitted = 0;
    while (scan < n && emitted < token_count) {
      while (scan < n && is_raw_adv_sep(hex_data[scan]))
        scan++;
      if (scan >= n)
        break;
      const size_t start = scan;
      while (scan < n && !is_raw_adv_sep(hex_data[scan]))
        scan++;
      const size_t raw_len = (scan - start) / 2;
      for (size_t i = 0; i < raw_len; i++) {
        const int hi = hex_nibble(hex_data[start + i * 2]);
        const int lo = hex_nibble(hex_data[start + i * 2 + 1]);
        raw[i] = static_cast<uint8_t>((hi << 4) | lo);
      }
      if (!this->enqueue_pdu_(raw, raw_len, eff_duration, true)) {
        return false;
      }
      emitted++;
    }
  }

  this->enter_lock_();
  const uint8_t q_after = this->queue_count_;
  const bool should_start = (this->state_ == AdvTxState::IDLE && q_after > 0);
  this->exit_lock_();

  ESP_LOGI(TAG, "Queued raw BLE ADV burst: %u frame(s) x %u repeat(s) (queue=%u)",
           static_cast<unsigned>(token_count), static_cast<unsigned>(eff_repeats),
           static_cast<unsigned>(q_after));
  if (should_start) {
    this->start_next_tx_();
  }
  return true;
}

#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
void XiaomiMeshAdvComponent::gap_event_handler(esp_gap_ble_cb_event_t event, esp_ble_gap_cb_param_t *param) {
  const uint32_t now = millis();
  switch (event) {
    case ESP_GAP_BLE_ADV_DATA_RAW_SET_COMPLETE_EVT: {
      const int status = (param != nullptr) ? static_cast<int>(param->adv_data_raw_cmpl.status) : -1;
      const bool ok = (param != nullptr && param->adv_data_raw_cmpl.status == ESP_BT_STATUS_SUCCESS);

      this->enter_lock_();
      if (this->stale_cfg_ignores_ > 0) {
        this->stale_cfg_ignores_--;
        this->exit_lock_();
        return;
      }
      if (this->state_ != AdvTxState::CONFIGURING_DATA) {
        this->exit_lock_();
        return;
      }
      if (!ok) {
        this->state_ = AdvTxState::IDLE;
        this->state_deadline_ms_ = 0;
        this->exit_lock_();
        ESP_LOGW(TAG, "GAP raw adv data set failed: status=%d", status);
        this->fail_current_tx_();
        App.wake_loop_threadsafe();
        return;
      }
      this->awaiting_stale_start_stop_ = false;
      this->stale_start_guard_until_ms_ = 0;
      this->state_ = AdvTxState::STARTING;
      this->state_deadline_ms_ = now + GAP_OP_WATCHDOG_MS;
      this->exit_lock_();

      // ESP-IDF takes a non-const pointer even though parameters are read-only
      esp_err_t err = esp_ble_gap_start_advertising(const_cast<esp_ble_adv_params_t *>(&ADV_PARAMS));
      if (err != ESP_OK) {
        this->enter_lock_();
        if (this->state_ == AdvTxState::STARTING) {
          this->state_ = AdvTxState::IDLE;
          this->state_deadline_ms_ = 0;
        }
        this->exit_lock_();
        ESP_LOGW(TAG, "esp_ble_gap_start_advertising failed: %d", static_cast<int>(err));
        this->fail_current_tx_();
        App.wake_loop_threadsafe();
      }
      break;
    }
    case ESP_GAP_BLE_ADV_START_COMPLETE_EVT: {
      const int status = (param != nullptr) ? static_cast<int>(param->adv_start_cmpl.status) : -1;
      const bool ok = (param != nullptr && param->adv_start_cmpl.status == ESP_BT_STATUS_SUCCESS);

      this->enter_lock_();
      if (this->awaiting_stale_start_stop_ &&
          static_cast<int32_t>(now - this->stale_start_guard_until_ms_) >= 0) {
        this->awaiting_stale_start_stop_ = false;
        this->stale_start_guard_until_ms_ = 0;
      }
      if (this->state_ != AdvTxState::STARTING) {
        // Positive ownership tracking: only stop an advertisement if THIS component previously
        // abandoned an in-flight STARTING request on watchdog timeout; never kill foreign/P1 adv!
        bool need_stop = false;
        bool transitioned_stopping = false;
        if (this->awaiting_stale_start_stop_) {
          this->awaiting_stale_start_stop_ = false;
          this->stale_start_guard_until_ms_ = 0;
          if (this->state_ != AdvTxState::STOPPING && ok) {
            need_stop = true;
            if (this->state_ == AdvTxState::IDLE || this->state_ == AdvTxState::CONFIGURING_DATA) {
              if (this->state_ == AdvTxState::CONFIGURING_DATA && this->stale_cfg_ignores_ < 0xFF) {
                this->stale_cfg_ignores_++;
              }
              this->state_ = AdvTxState::STOPPING;
              this->state_deadline_ms_ = now + GAP_OP_WATCHDOG_MS;
              transitioned_stopping = true;
            }
          }
        }
        this->exit_lock_();
        if (need_stop) {
          if (esp_ble_gap_stop_advertising() != ESP_OK && transitioned_stopping) {
            this->enter_lock_();
            if (this->state_ == AdvTxState::STOPPING) {
              this->state_ = AdvTxState::IDLE;
              this->state_deadline_ms_ = 0;
            }
            this->exit_lock_();
          }
          App.wake_loop_threadsafe();
        }
        return;
      }
      if (!ok) {
        this->state_ = AdvTxState::IDLE;
        this->state_deadline_ms_ = 0;
        this->exit_lock_();
        ESP_LOGW(TAG, "GAP adv start failed: status=%d", status);
        this->fail_current_tx_();
        App.wake_loop_threadsafe();
        return;
      }
      this->pop_queue_head_locked_();
      this->state_ = AdvTxState::ADVERTISING;
      this->state_deadline_ms_ = now + this->active_duration_ms_;
      this->exit_lock_();
      App.wake_loop_threadsafe();
      break;
    }
    case ESP_GAP_BLE_ADV_STOP_COMPLETE_EVT: {
      this->enter_lock_();
      if (this->state_ != AdvTxState::STOPPING) {
        this->exit_lock_();
        return;
      }
      this->state_ = AdvTxState::IDLE;
      this->state_deadline_ms_ = 0;
      this->preempt_stopping_ = false;
      const bool do_fail = this->pending_fail_on_stop_;
      this->pending_fail_on_stop_ = false;
      const bool has_more = (this->queue_count_ > 0);
      this->exit_lock_();

      if (do_fail) {
        this->fail_current_tx_();
        this->start_next_tx_();
        App.wake_loop_threadsafe();
        return;
      }
      // Chain the next queued PDU immediately instead of waiting for the next loop() tick
      if (has_more) {
        this->start_next_tx_();
      } else {
        this->notify_idle_if_drained_();
      }
      App.wake_loop_threadsafe();
      break;
    }
    default:
      break;
  }
}
#endif

void XiaomiMeshAdvComponent::loop() {
  const uint32_t now = millis();
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  if (esp32_ble::global_ble == nullptr || !esp32_ble::global_ble->is_active()) {
    this->enter_lock_();
    if (this->state_ != AdvTxState::IDLE) {
      this->state_ = AdvTxState::IDLE;
      this->preempt_stopping_ = false;
      this->awaiting_stale_start_stop_ = false;
      this->pending_fail_on_stop_ = false;
      this->state_deadline_ms_ = 0;
      this->stale_start_guard_until_ms_ = 0;
    }
    this->exit_lock_();
    return;
  }
#endif

  enum class LoopAction : uint8_t {
    NONE = 0,
    STOP_ADV_EXPIRED,
    TIMEOUT_STARTING,
    TIMEOUT_CONFIGURING,
    TIMEOUT_STOPPING_FAIL,
    TIMEOUT_STOPPING_DRAINED,
    START_NEXT,
    DISABLE_LOOP,
  };

  LoopAction action = LoopAction::NONE;
  this->enter_lock_();
  if (this->awaiting_stale_start_stop_ &&
      static_cast<int32_t>(now - this->stale_start_guard_until_ms_) >= 0) {
    this->awaiting_stale_start_stop_ = false;
    this->stale_start_guard_until_ms_ = 0;
  }
  switch (this->state_) {
    case AdvTxState::ADVERTISING:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        action = LoopAction::STOP_ADV_EXPIRED;
      }
      break;
    case AdvTxState::STARTING:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        this->awaiting_stale_start_stop_ = true;
        this->stale_start_guard_until_ms_ = now + STALE_START_GUARD_MS;
        this->pending_fail_on_stop_ = true;
        action = LoopAction::TIMEOUT_STARTING;
      }
      break;
    case AdvTxState::CONFIGURING_DATA:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        if (this->stale_cfg_ignores_ < 0xFF) {
          this->stale_cfg_ignores_++;
        }
        this->state_ = AdvTxState::IDLE;
        this->state_deadline_ms_ = 0;
        action = LoopAction::TIMEOUT_CONFIGURING;
      }
      break;
    case AdvTxState::STOPPING:
      if (static_cast<int32_t>(now - this->state_deadline_ms_) >= 0) {
        // Keep awaiting_stale_start_stop_ armed up to stale_start_guard_until_ms_ (2s)
        // so a late ADV_START_COMPLETE_EVT arriving after STOPPING timeout is still stopped.
        this->state_ = AdvTxState::IDLE;
        this->state_deadline_ms_ = 0;
        this->preempt_stopping_ = false;
        if (this->pending_fail_on_stop_) {
          this->pending_fail_on_stop_ = false;
          action = LoopAction::TIMEOUT_STOPPING_FAIL;
        } else if (this->queue_count_ == 0) {
          action = LoopAction::TIMEOUT_STOPPING_DRAINED;
        } else {
          action = LoopAction::START_NEXT;
        }
      }
      break;
    case AdvTxState::IDLE:
      if (this->queue_count_ > 0) {
        action = LoopAction::START_NEXT;
      } else {
        action = LoopAction::DISABLE_LOOP;
      }
      break;
  }
  this->exit_lock_();

  switch (action) {
    case LoopAction::NONE:
      return;
    case LoopAction::STOP_ADV_EXPIRED:
      this->stop_current_tx_();
      return;
    case LoopAction::TIMEOUT_STARTING:
      ESP_LOGW(TAG, "GAP TX state STARTING watchdog timeout, stopping before retry");
      this->stop_current_tx_();
      return;
    case LoopAction::TIMEOUT_CONFIGURING:
      ESP_LOGW(TAG, "GAP TX state CONFIGURING_DATA watchdog timeout, resetting to IDLE");
      this->fail_current_tx_();
      return;
    case LoopAction::TIMEOUT_STOPPING_FAIL:
      ESP_LOGW(TAG, "GAP TX state STOPPING watchdog timeout, resetting to IDLE");
      this->fail_current_tx_();
      return;
    case LoopAction::TIMEOUT_STOPPING_DRAINED:
      ESP_LOGW(TAG, "GAP TX state STOPPING watchdog timeout, resetting to IDLE");
      this->notify_idle_if_drained_();
      return;
    case LoopAction::START_NEXT:
      this->start_next_tx_();
      return;
    case LoopAction::DISABLE_LOOP:
      this->disable_loop();
      return;
  }
}

void XiaomiMeshAdvComponent::pop_queue_head_locked_() {
  if (this->queue_count_ == 0) {
    this->tx_retry_count_ = 0;
    return;
  }
  this->queue_head_ = static_cast<uint8_t>((this->queue_head_ + 1U) % MAX_QUEUE_LEN);
  this->queue_count_--;
  this->tx_retry_count_ = 0;
}

void XiaomiMeshAdvComponent::fail_current_tx_() {
  uint8_t outcome = 0;  // 0 = empty, 1 = scheduled retry, 2 = dropped & more queued, 3 = dropped & idle
  uint8_t retry_num = 0;
  uint8_t q_rem = 0;

  this->enter_lock_();
  if (this->queue_count_ == 0) {
    this->tx_retry_count_ = 0;
    outcome = 0;
  } else if (this->tx_retry_count_ < MAX_TX_RETRIES) {
    this->tx_retry_count_++;
    retry_num = this->tx_retry_count_;
    q_rem = this->queue_count_;
    outcome = 1;
  } else {
    this->pop_queue_head_locked_();
    q_rem = this->queue_count_;
    outcome = (this->queue_count_ > 0) ? 2 : ((this->state_ == AdvTxState::IDLE) ? 3 : 4);
  }
  this->exit_lock_();

  if (outcome == 0) {
    this->notify_idle_if_drained_();
    return;
  }
  if (outcome == 1) {
    this->enable_loop();
    ESP_LOGW(TAG, "Mesh ADV TX failed, scheduling retry %u/%u (queue=%u)",
             static_cast<unsigned>(retry_num), static_cast<unsigned>(MAX_TX_RETRIES),
             static_cast<unsigned>(q_rem));
    return;
  }
  ESP_LOGW(TAG, "Mesh ADV TX failed after %u attempts, dropping PDU (queue=%u)",
           static_cast<unsigned>(MAX_TX_RETRIES + 1U), static_cast<unsigned>(q_rem));
  if (outcome == 2) {
    this->enable_loop();
  } else if (outcome == 3) {
    this->notify_idle_if_drained_();
  }
}

bool XiaomiMeshAdvComponent::start_next_tx_() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  if (esp32_ble::global_ble == nullptr || !esp32_ble::global_ble->is_active()) {
    return false;
  }

  BackgroundAdvPreemptFn preempt_fn = nullptr;
  void *preempt_ctx = nullptr;
  this->enter_lock_();
  if (this->state_ != AdvTxState::IDLE || this->queue_count_ == 0) {
    this->exit_lock_();
    return false;
  }
  if (!this->preempt_stopping_ && this->bg_adv_preempt_fn_ != nullptr) {
    preempt_fn = this->bg_adv_preempt_fn_;
    preempt_ctx = this->bg_adv_ctx_;
  }
  this->exit_lock_();

  // Cleanly stop active P1 background advertising before switching controller adv_type / raw payload
  if (preempt_fn != nullptr && preempt_fn(preempt_ctx)) {
    bool transitioned = false;
    this->enter_lock_();
    if (this->state_ == AdvTxState::IDLE && this->queue_count_ > 0) {
      this->preempt_stopping_ = true;
      this->state_ = AdvTxState::STOPPING;
      this->state_deadline_ms_ = millis() + GAP_OP_WATCHDOG_MS;
      transitioned = true;
    }
    this->exit_lock_();
    if (transitioned) {
      if (esp_ble_gap_stop_advertising() == ESP_OK) {
        return true;
      }
      this->enter_lock_();
      this->preempt_stopping_ = false;
      if (this->state_ == AdvTxState::STOPPING) {
        this->state_ = AdvTxState::IDLE;
        this->state_deadline_ms_ = 0;
      }
      this->exit_lock_();
    }
  }

  PduEntry entry{};
  uint16_t eff_duration_ms = 0;
  uint8_t attempt_num = 1;
  this->enter_lock_();
  if (this->state_ != AdvTxState::IDLE || this->queue_count_ == 0) {
    this->exit_lock_();
    return false;
  }
  this->preempt_stopping_ = false;
  entry = this->queue_[this->queue_head_];
  eff_duration_ms = entry.duration_ms;
  if (eff_duration_ms == 0) {
    eff_duration_ms = this->tx_duration_ms_;
    if (!entry.is_raw_adv && this->queue_count_ >= ADAPTIVE_BURST_QUEUE_THRESHOLD && eff_duration_ms > 60) {
      const uint16_t half = static_cast<uint16_t>(eff_duration_ms / 2);
      eff_duration_ms = (half < 55) ? 55 : (half > 70 ? 70 : half);
    }
  }
  this->active_duration_ms_ = eff_duration_ms;
  this->state_ = AdvTxState::CONFIGURING_DATA;
  this->state_deadline_ms_ = millis() + GAP_OP_WATCHDOG_MS;
  attempt_num = static_cast<uint8_t>(this->tx_retry_count_ + 1U);
  this->exit_lock_();

  uint8_t adv_raw[31];
  uint32_t adv_len = 0;
  if (entry.is_raw_adv) {
    std::memcpy(adv_raw, entry.data, entry.len);
    adv_len = static_cast<uint32_t>(entry.len);
  } else {
    // Build BLE Advertising LTV structure: [len = 1 + entry.len][0x2A (SIG Mesh Message)][net_pdu...]
    adv_raw[0] = static_cast<uint8_t>(1 + entry.len);
    adv_raw[1] = 0x2A;
    std::memcpy(&adv_raw[2], entry.data, entry.len);
    adv_len = static_cast<uint32_t>(2 + entry.len);
  }

  esp_err_t err = esp_ble_gap_config_adv_data_raw(adv_raw, adv_len);
  if (err != ESP_OK) {
    this->enter_lock_();
    if (this->state_ == AdvTxState::CONFIGURING_DATA) {
      this->state_ = AdvTxState::IDLE;
      this->state_deadline_ms_ = 0;
    }
    this->exit_lock_();
    ESP_LOGW(TAG, "esp_ble_gap_config_adv_data_raw failed: %d", static_cast<int>(err));
    this->fail_current_tx_();
    return false;
  }

  // Keep entry at queue_head_ until ESP_GAP_BLE_ADV_START_COMPLETE_EVT succeeds
  ESP_LOGD(TAG, "Configuring 0x2A Mesh Message PDU (%u bytes, %" PRIu32 " ms, attempt %u/%u)",
           static_cast<unsigned>(entry.len), static_cast<uint32_t>(eff_duration_ms),
           static_cast<unsigned>(attempt_num), static_cast<unsigned>(MAX_TX_RETRIES + 1U));
  return true;
#else
  ESP_LOGE(TAG, "Cannot transmit 0x2A Mesh PDU: CONFIG_BT_BLUEDROID_ENABLED is not enabled");
  this->enter_lock_();
  this->clear_queue_locked_();
  this->exit_lock_();
  this->disable_loop();
  return false;
#endif
}

void XiaomiMeshAdvComponent::stop_current_tx_() {
#if defined(USE_ESP32) && defined(CONFIG_BT_BLUEDROID_ENABLED)
  this->enter_lock_();
  this->state_ = AdvTxState::STOPPING;
  this->state_deadline_ms_ = millis() + GAP_OP_WATCHDOG_MS;
  this->exit_lock_();

  esp_err_t err = esp_ble_gap_stop_advertising();
  if (err != ESP_OK) {
    bool do_fail = false;
    bool has_more = false;
    this->enter_lock_();
    if (this->state_ == AdvTxState::STOPPING) {
      this->state_ = AdvTxState::IDLE;
      this->state_deadline_ms_ = 0;
    }
    this->preempt_stopping_ = false;
    this->awaiting_stale_start_stop_ = false;
    this->stale_start_guard_until_ms_ = 0;
    do_fail = this->pending_fail_on_stop_;
    this->pending_fail_on_stop_ = false;
    has_more = (this->queue_count_ > 0);
    this->exit_lock_();
    if (do_fail) {
      this->fail_current_tx_();
      this->start_next_tx_();
    } else if (has_more) {
      this->start_next_tx_();
    } else {
      this->notify_idle_if_drained_();
    }
  }
#else
  bool do_fail = false;
  bool has_more = false;
  this->enter_lock_();
  this->state_ = AdvTxState::IDLE;
  this->state_deadline_ms_ = 0;
  this->preempt_stopping_ = false;
  this->awaiting_stale_start_stop_ = false;
  this->stale_start_guard_until_ms_ = 0;
  do_fail = this->pending_fail_on_stop_;
  this->pending_fail_on_stop_ = false;
  has_more = (this->queue_count_ > 0);
  this->exit_lock_();
  if (do_fail) {
    this->fail_current_tx_();
    this->start_next_tx_();
  } else if (has_more) {
    this->start_next_tx_();
  } else {
    this->notify_idle_if_drained_();
  }
#endif
}

}  // namespace xiaomi_mesh_adv
}  // namespace esphome
'''
_EMBEDDED_COMPONENT_FILES: dict[str, str] = {
    "__init__.py": _EMBEDDED_INIT_PY,
    "xiaomi_mesh_adv.h": _EMBEDDED_HEADER_H,
    "xiaomi_mesh_adv.cpp": _EMBEDDED_CPP,
}


def generate_noise_psk() -> str:
    """Generate a random 32-byte base64 Noise encryption key for ESPHome `api.encryption.key`."""
    return base64.b64encode(secrets.token_bytes(32)).decode("ascii")


def _sanitize_node_name(raw: str) -> str:
    cleaned = _NODE_NAME_RE.sub("-", (raw or "").strip().lower()).strip("-")
    if not cleaned:
        return "xiaomi-mesh-adv-proxy"
    return cleaned[:31].rstrip("-") or "xiaomi-mesh-adv-proxy"


def _yaml_scalar(value: str, *, escape_esphome_dollar: bool = False) -> str:
    """Format a safe single-line double-quoted YAML scalar."""
    out: list[str] = ['"']
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\x{code:02x}")
        elif escape_esphome_dollar and ch == "$":
            out.append("$$")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _yaml_secret_or_scalar(value: str, default_secret: str) -> str:
    stripped = (value or "").strip()
    if not stripped:
        return default_secret
    if _SECRET_REF_RE.fullmatch(stripped):
        return stripped
    return _yaml_scalar(stripped, escape_esphome_dollar=True)


def _safe_int(value: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return default
        value = stripped
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, parsed))


def _load_component_files() -> dict[str, str]:
    repo_comp = Path(__file__).resolve().parent.parent / "esphome" / "components" / "xiaomi_mesh_adv"
    if repo_comp.is_dir():
        loaded: dict[str, str] = {}
        for fname in _EMBEDDED_COMPONENT_FILES:
            fpath = repo_comp / fname
            if fpath.is_file():
                loaded[fname] = fpath.read_text(encoding="utf-8")
        if len(loaded) == len(_EMBEDDED_COMPONENT_FILES):
            return loaded
    return dict(_EMBEDDED_COMPONENT_FILES)


def generate_esphome_adv_yaml(
    *,
    board_profile: str = "esp32dev",
    node_name: str = "xiaomi-mesh-adv-proxy",
    friendly_name: str = "Xiaomi Mesh ADV Proxy",
    mode: str = "full",
    source_mode: str = "github",
    api_syntax: str = "actions",
    wifi_ssid: str = "",
    wifi_password: str = "",
    api_key: str = "",
    ota_password: str = "",
    tx_duration_ms: int = 120,
    repeat_count: int = 1,
    active_scan: bool = True,
) -> dict[str, Any]:
    """Build ESPHome YAML (full node config or minimal snippet) with Noise key generation."""
    prof = BOARD_PROFILES.get(board_profile, BOARD_PROFILES["esp32dev"])
    safe_name = _sanitize_node_name(node_name)
    safe_friendly = (friendly_name or "").strip() or "Xiaomi Mesh ADV Proxy"
    eff_mode = "snippet" if str(mode).strip().lower() == "snippet" else "full"
    eff_source = "offline_local" if str(source_mode).strip().lower() in ("offline_local", "local", "offline") else "github"
    eff_syntax = "services" if str(api_syntax).strip().lower() == "services" else "actions"
    dur = _safe_int(tx_duration_ms, 120, 20, 500)
    reps = _safe_int(repeat_count, 1, 1, 5)

    resolved_key = (api_key or "").strip()
    if resolved_key and not _B64_32_RE.fullmatch(resolved_key) and not _SECRET_REF_RE.fullmatch(resolved_key):
        resolved_key = ""
    if eff_mode == "full" and not resolved_key:
        resolved_key = generate_noise_psk()

    if eff_source == "offline_local":
        ext_block = (
            "external_components:\n"
            "  - source:\n"
            "      type: local\n"
            "      path: my_components\n"
            "    components: [xiaomi_mesh_adv]\n"
        )
    else:
        ext_block = (
            "external_components:\n"
            "  - source: github://elvin-li/esphome-xiaomi-mesh@main\n"
            "    components: [xiaomi_mesh_adv]\n"
        )

    if eff_syntax == "services":
        api_block = (
            "  # 经典格式 (api.services)，适用于较早版本的 ESPHome 编译环境\n"
            "  services:\n"
            "    - service: send_mesh_pdu\n"
            "      variables:\n"
            "        pdu_hex: string\n"
            "      then:\n"
            "        - lambda: |-\n"
            "            id(xiaomi_mesh_adv_tx).send_mesh_pdu_hex(pdu_hex);\n"
            "    - service: send_raw_hex\n"
            "      variables:\n"
            "        hex_data: string\n"
            "      then:\n"
            "        - lambda: |-\n"
            "            id(xiaomi_mesh_adv_tx).send_raw_adv_hex(hex_data);\n"
        )
    else:
        api_block = (
            "  # ESPHome 2025/2026 标准 actions 写法\n"
            "  actions:\n"
            "    - action: send_mesh_pdu\n"
            "      variables:\n"
            "        pdu_hex: string\n"
            "      then:\n"
            "        - lambda: |-\n"
            "            id(xiaomi_mesh_adv_tx).send_mesh_pdu_hex(pdu_hex);\n"
            "    - action: send_raw_hex\n"
            "      variables:\n"
            "        hex_data: string\n"
            "      then:\n"
            "        - lambda: |-\n"
            "            id(xiaomi_mesh_adv_tx).send_raw_adv_hex(hex_data);\n"
        )

    adv_block = (
        "xiaomi_mesh_adv:\n"
        "  id: xiaomi_mesh_adv_tx\n"
        f"  tx_duration_ms: {dur}\n"
        f"  repeat_count: {reps}\n"
    )

    if eff_mode == "snippet":
        yaml_text = (
            "# 将以下片段合并到现有 ESP32 YAML（确保 esp32.framework.type 为 esp-idf）\n"
            "esp32:\n"
            f"  board: {prof.board}\n"
            "  framework:\n"
            "    type: esp-idf\n"
            "    sdkconfig_options:\n"
            "      CONFIG_BTDM_SCAN_DUPL_TYPE_DATA_DEVICE: \"y\"\n"
            "      CONFIG_BTDM_SCAN_DUPL_CACHE_REFRESH_PERIOD: \"3\"\n"
            "      CONFIG_BTDM_BLE_MESH_SCAN_DUPL_EN: \"n\"\n\n"
            "api:\n"
            f"{api_block}\n"
            f"{ext_block}\n"
            "esp32_ble_tracker:\n"
            "  scan_parameters:\n"
            f"    active: {'true' if active_scan else 'false'}\n"
            "    interval: 320ms\n"
            "    window: 160ms\n\n"
            "bluetooth_proxy:\n"
            "  active: true\n\n"
            f"{adv_block}"
        )
    else:
        if prof.network == "ethernet" and prof.ethernet_block:
            net_block = prof.ethernet_block
        else:
            ssid_val = _yaml_secret_or_scalar(wifi_ssid, "!secret wifi_ssid")
            pwd_val = _yaml_secret_or_scalar(wifi_password, "!secret wifi_password")
            net_block = f"wifi:\n  ssid: {ssid_val}\n  password: {pwd_val}\n"
        key_val = resolved_key if _SECRET_REF_RE.fullmatch(resolved_key) else _yaml_scalar(resolved_key)
        ota_val = _yaml_secret_or_scalar(ota_password, "!secret ota_password")

        yaml_text = (
            "# ESPHome Xiaomi BLE Mesh 发射代理固件（支持 0x2A 广播直发与标准 bluetooth_proxy）\n"
            "substitutions:\n"
            f"  name: {safe_name}\n"
            f"  friendly_name: {_yaml_scalar(safe_friendly, escape_esphome_dollar=True)}\n\n"
            "esphome:\n"
            "  name: ${name}\n"
            "  friendly_name: ${friendly_name}\n\n"
            "esp32:\n"
            f"  board: {prof.board}\n"
            "  framework:\n"
            "    type: esp-idf\n"
            "    sdkconfig_options:\n"
            "      CONFIG_BTDM_SCAN_DUPL_TYPE_DATA_DEVICE: \"y\"\n"
            "      CONFIG_BTDM_SCAN_DUPL_CACHE_REFRESH_PERIOD: \"3\"\n"
            "      CONFIG_BTDM_BLE_MESH_SCAN_DUPL_EN: \"n\"\n\n"
            f"{net_block}\n"
            "logger:\n\n"
            "api:\n"
            "  encryption:\n"
            f"    key: {key_val}\n"
            f"{api_block}\n"
            "ota:\n"
            "  - platform: esphome\n"
            f"    password: {ota_val}\n\n"
            f"{ext_block}\n"
            "esp32_ble_tracker:\n"
            "  scan_parameters:\n"
            f"    active: {'true' if active_scan else 'false'}\n"
            "    interval: 320ms\n"
            "    window: 160ms\n\n"
            "bluetooth_proxy:\n"
            "  active: true\n\n"
            f"{adv_block}"
        )

    return {
        "ok": True,
        "node_name": safe_name,
        "board_profile": prof.key,
        "board": prof.board,
        "variant": prof.variant,
        "network": prof.network,
        "mode": eff_mode,
        "source_mode": eff_source,
        "api_syntax": eff_syntax,
        "api_key": resolved_key,
        "yaml": yaml_text,
    }


def build_offline_component_zip(
    *,
    yaml_content: str = "",
    node_name: str = "xiaomi-mesh-adv-proxy",
) -> bytes:
    """Build an in-memory offline ZIP containing `my_components/xiaomi_mesh_adv/` and README."""
    comp_files = _load_component_files()
    safe_name = _sanitize_node_name(node_name)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, content in comp_files.items():
            zf.writestr(f"my_components/xiaomi_mesh_adv/{fname}", content)
        readme = (
            "ESPHome 离线组件部署说明 (xiaomi_mesh_adv)\n"
            "====================================\n\n"
            "1. 将压缩包内的 `my_components/` 目录上传到 ESPHome 配置根目录（例如 `/config/esphome/my_components/`）。\n"
            "2. 在节点 YAML 中配置本地组件源：\n\n"
            "   external_components:\n"
            "     - source:\n"
            "         type: local\n"
            "         path: my_components\n"
            "       components: [xiaomi_mesh_adv]\n\n"
            "3. 保存后点击 Install 编译烧录（framework.type 必须为 esp-idf）。\n"
        )
        zf.writestr("README.txt", readme)
        if yaml_content.strip():
            zf.writestr(f"{safe_name}.yaml", yaml_content)
    return buf.getvalue()


def generate_docker_proxy_compose(
    *,
    proxy_name: str = "N1-BLE-Proxy",
    adapter: str = "hci0",
    port: int = 6053,
    psk: str = "",
    tx_duration_ms: int = 120,
    image: str = "ghcr.io/elvin-li/esphome-xiaomi-mesh:ble",
) -> dict[str, Any]:
    """Generate a ready-to-run `docker-compose.proxy.yml` snippet for Linux/N1 hosts."""
    safe_port = _safe_int(port, 6053, 1, 65535)
    safe_tx = _safe_int(tx_duration_ms, 120, 20, 500)
    raw_psk = (psk or "").strip()
    if raw_psk and not _B64_32_RE.fullmatch(raw_psk):
        eff_psk = generate_noise_psk()
    else:
        eff_psk = raw_psk or generate_noise_psk()
    safe_adapter = (adapter or "hci0").strip() or "hci0"
    safe_name = (proxy_name or "Linux-BLE-Proxy").strip() or "Linux-BLE-Proxy"
    slug_name = _NODE_NAME_RE.sub("-", safe_name.lower()).strip("-")[:32].rstrip("-")
    container_name = (
        f"xiaomi-mesh-ble-proxy-{slug_name}"
        if slug_name and slug_name not in ("linux-ble-proxy", "n1-ble-proxy", "ble-proxy", "xiaomi-mesh-ble-proxy")
        else "xiaomi-mesh-ble-proxy"
    )
    eff_image = (image or "ghcr.io/elvin-li/esphome-xiaomi-mesh:ble").strip() or "ghcr.io/elvin-li/esphome-xiaomi-mesh:ble"
    if not _SAFE_IMAGE_RE.fullmatch(eff_image):
        eff_image = "ghcr.io/elvin-li/esphome-xiaomi-mesh:ble"

    compose_yaml = (
        "services:\n"
        "  xiaomi-mesh-ble-proxy:\n"
        f"    image: {eff_image}\n"
        f"    container_name: {container_name}\n"
        "    restart: unless-stopped\n"
        "    network_mode: host\n"
        "    cap_add:\n"
        "      - NET_RAW\n"
        "      - NET_ADMIN\n"
        "    volumes:\n"
        "      - /run/dbus:/run/dbus:ro\n"
        "    environment:\n"
        "      EXM_MODE: proxy\n"
        f"      EXM_PROXY_HOST: 0.0.0.0\n"
        f"      EXM_PROXY_PORT: \"{safe_port}\"\n"
        f"      EXM_PROXY_NAME: {_yaml_scalar(safe_name, escape_esphome_dollar=True)}\n"
        f"      EXM_PROXY_PSK: {_yaml_scalar(eff_psk, escape_esphome_dollar=True)}\n"
        f"      EXM_BLE_ADAPTER: {_yaml_scalar(safe_adapter, escape_esphome_dollar=True)}\n"
        f"      EXM_PROXY_TX_MS: \"{safe_tx}\"\n"
        "      EXM_PROXY_MDNS: \"true\"\n"
    )
    return {
        "ok": True,
        "proxy_name": safe_name,
        "port": safe_port,
        "psk": eff_psk,
        "adapter": safe_adapter,
        "tx_duration_ms": safe_tx,
        "yaml": compose_yaml,
    }
