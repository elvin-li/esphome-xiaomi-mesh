#include "xiaomi_mesh_adv.h"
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
