// SPDX-License-Identifier: GPL-3.0-only
#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>

#if !ARDUINO_USB_CDC_ON_BOOT
#include <USBCDC.h>
namespace {
USBCDC g_usb_serial;
}  // namespace
#ifdef Serial
#undef Serial
#endif
#define Serial g_usb_serial
#endif

#include <atomic>
#include <cstdint>
#include <cstdio>

#include "boards/board_config.h"
#include "tandem/config_protocol.h"
#include "tandem/config_storage.h"
#include "tandem/core_info.h"
#include "tandem/espnow_packet.h"
#include "tandem/failsafe.h"
#include "tandem/stick_combiner.h"
#include "tandem/types.h"
#include "tandem_hal/boot_button.h"
#include "tandem_hal/config_nvs.h"
#include "tandem_hal/system_info.h"
#include "usb_hid_bridge.h"

static_assert(tandem::board::kHasNativeUsb, "base_station requires native USB support");
static_assert(tandem::board::kHasEspNow, "base_station requires ESP-NOW support");

#ifndef TANDEM_ESPNOW_CHANNEL
#define TANDEM_ESPNOW_CHANNEL 1
#endif

#ifndef TANDEM_FAILSAFE_TIMEOUT_MS
#define TANDEM_FAILSAFE_TIMEOUT_MS 200
#endif

namespace {

constexpr uint8_t kEspNowChannel = static_cast<uint8_t>(TANDEM_ESPNOW_CHANNEL);
constexpr uint32_t kFailsafeTimeoutMs = static_cast<uint32_t>(TANDEM_FAILSAFE_TIMEOUT_MS);
constexpr uint32_t kUsbPollIntervalUs = 1000;  // 1000 Hz USB HID target
constexpr uint32_t kStatusIntervalMs = 2000;
constexpr uint32_t kLiveStreamIntervalMs = 33;
constexpr uint32_t kLedConnectedIntervalMs = 250;
constexpr uint32_t kLedIdleIntervalMs = 1000;
constexpr uint32_t kUsbSerialWaitMs = 1500;
constexpr uint32_t kRebootGraceMs = 200;
constexpr uint32_t kRebootMaxWaitMs = 1000;

struct RxStickSnapshot {
  tandem::StickState state{tandem::make_centered_state(tandem::kStateFlagFailsafe)};
  uint16_t seq{0};
  int8_t rssi{0};
  bool pending{false};
};

portMUX_TYPE g_rx_mux = portMUX_INITIALIZER_UNLOCKED;
RxStickSnapshot g_rx_snapshots[2]{};
tandem::EspNowLinkStats g_link_stats[2]{};
std::atomic<uint32_t> g_decode_errors{0};

void on_espnow_recv(const esp_now_recv_info_t* esp_now_info, const uint8_t* data, int data_len) {
  if (data == nullptr || data_len <= 0) {
    g_decode_errors.fetch_add(1, std::memory_order_relaxed);
    return;
  }

  tandem::DecodedEspNowPacket decoded{};
  if (tandem::decode_espnow_packet(data, static_cast<size_t>(data_len), decoded) != tandem::PacketDecodeResult::Ok) {
    g_decode_errors.fetch_add(1, std::memory_order_relaxed);
    return;
  }

  const size_t idx = (decoded.stick_id == tandem::StickId::Left) ? 0U : 1U;
  const int8_t rssi = (esp_now_info != nullptr && esp_now_info->rx_ctrl != nullptr) ? static_cast<int8_t>(esp_now_info->rx_ctrl->rssi) : 0;

  portENTER_CRITICAL(&g_rx_mux);
  if (g_link_stats[idx].record_seq(decoded.seq) == tandem::EspNowSeqStatus::Fresh) {
    g_rx_snapshots[idx].state = decoded.state;
    g_rx_snapshots[idx].seq = decoded.seq;
    g_rx_snapshots[idx].rssi = rssi;
    g_rx_snapshots[idx].pending = true;
  }
  portEXIT_CRITICAL(&g_rx_mux);
}

tandem::FailsafeMonitor g_monitors[2]{};
tandem::StickCombineConfig g_combine_config = tandem::make_default_combine_config();
tandem::hal::BootButton g_boot_button;
tandem::DeviceSettings g_device_settings{};

uint32_t g_last_usb_us = 0;
uint32_t g_last_status_ms = 0;
uint32_t g_last_live_ms = 0;
uint32_t g_last_led_ms = 0;
uint32_t g_rate_window_ms = 0;
uint32_t g_rx_pkt_count = 0;
uint32_t g_tx_report_count = 0;
uint16_t g_measured_rx_hz = 0;
uint16_t g_measured_tx_hz = 0;
bool g_led_state = false;
bool g_live_serial = false;
bool g_live_webhid = false;
bool g_pending_reboot = false;
bool g_reboot_tx_drained = false;
uint32_t g_pending_reboot_start_ms = 0;
uint32_t g_reboot_drained_ms = 0;
uint32_t g_usb_sent = 0;
uint32_t g_usb_dropped = 0;
size_t g_next_dual_idx = 0;
int8_t g_last_rssi[2]{0, 0};
char g_peer_status_buf[32]{"L:DISC R:DISC"};
char g_cmd_buf[tandem::config::kMaxCommandLength]{};
size_t g_cmd_len = 0;
bool g_cmd_reading_line = false;

tandem::DeviceSettings make_default_device_settings() noexcept {
  tandem::DeviceSettings defaults{};
  defaults.transport_mode = tandem::StickTransportMode::UsbHid;
  defaults.stick_id = tandem::StickId::Left;
  defaults.base_mode = tandem::base_usb::kDefaultCombinedMode ? tandem::BaseOutputMode::Combined : tandem::BaseOutputMode::Dual;
  return defaults;
}

void schedule_reboot() noexcept {
  g_pending_reboot = true;
  g_reboot_tx_drained = false;
  g_pending_reboot_start_ms = millis();
  g_live_webhid = false;
  g_live_serial = false;
}

bool request_base_mode(tandem::BaseOutputMode target, bool& reboot_required) noexcept {
  g_device_settings.base_mode = target;
  if (!tandem::hal::save_device_settings(g_device_settings)) {
    return false;
  }
  const bool target_combined = (target == tandem::BaseOutputMode::Combined);
  reboot_required = (target_combined != tandem::base_usb::is_combined_mode());
  if (reboot_required) {
    schedule_reboot();
  }
  return true;
}

const char* link_status_str(tandem::LinkStatus status) noexcept {
  switch (status) {
    case tandem::LinkStatus::Connected:
      return "CONN";
    case tandem::LinkStatus::TimedOut:
      return "TOUT";
    case tandem::LinkStatus::Disconnected:
    default:
      return "DISC";
  }
}

tandem::config::TelemetrySnapshot build_base_telemetry() noexcept {
  std::snprintf(g_peer_status_buf, sizeof(g_peer_status_buf), "L:%s R:%s", link_status_str(g_monitors[0].status()),
                link_status_str(g_monitors[1].status()));

  tandem::EspNowLinkStats stats_copy[2]{};
  portENTER_CRITICAL(&g_rx_mux);
  stats_copy[0] = g_link_stats[0];
  stats_copy[1] = g_link_stats[1];
  portEXIT_CRITICAL(&g_rx_mux);

  tandem::config::TelemetrySnapshot tlm{};
  tlm.has_sample_hz = true;
  tlm.sample_hz = g_measured_rx_hz;
  tlm.has_tx_hz = true;
  tlm.tx_hz = g_measured_tx_hz;
  tlm.has_dropped = true;
  tlm.dropped_packets = stats_copy[0].dropped_packets + stats_copy[1].dropped_packets + g_decode_errors.load(std::memory_order_relaxed);

  const bool left_conn = g_monitors[0].is_connected();
  const bool right_conn = g_monitors[1].is_connected();
  tlm.has_failsafe = true;
  tlm.failsafe_active = (!left_conn && !right_conn) || (g_monitors[0].status() == tandem::LinkStatus::TimedOut) ||
                        (g_monitors[1].status() == tandem::LinkStatus::TimedOut);

  if (left_conn || right_conn) {
    tlm.has_rssi = true;
    tlm.rssi_dbm = left_conn ? g_last_rssi[0] : g_last_rssi[1];
  }
  tlm.has_peer_status = true;
  tlm.peer_status = g_peer_status_buf;
  return tlm;
}

tandem::config::DeviceCapabilities build_base_capabilities() noexcept {
  const tandem::config::TelemetrySnapshot tlm = build_base_telemetry();
  tandem::config::DeviceCapabilities caps{};
  caps.board = tandem::board::kBoardName;
  caps.stick_id = tandem::StickId::Unknown;
  caps.is_base_station = true;
  caps.has_config = false;
  caps.transport_mode = tandem::base_usb::is_combined_mode() ? "ESPNOW_RX_COMBINED" : "ESPNOW_RX_DUAL";
  caps.synthetic = false;
  caps.axes_mask = 0xFFU;
  caps.buttons_mask = 0xFFFFFFFFUL;
  caps.has_hat = true;
  caps.adc_max = tandem::kDefaultAxisMax;
  caps.transports_mask = tandem::config::kTransportMaskEspNowRx | tandem::config::kTransportMaskUsbHid | tandem::config::kTransportMaskUsbSerial |
                         tandem::config::kTransportMaskWebHid;
  caps.fw_version = tandem::core_version();
  caps.git_commit = tandem::core_git_commit();
  caps.peer_status = tlm.peer_status;
  return caps;
}

void handle_config_line(const char* line, bool via_webhid = false, uint8_t seq = 0) noexcept {
  struct CallbackContext {
    bool via_webhid;
  } cb_ctx{via_webhid};

  tandem::config::ConfigCallbacks cbs{};
  cbs.ctx = &cb_ctx;
  cbs.on_live_changed = [](void* ctx, bool enabled) {
    const bool from_webhid = (ctx != nullptr) && static_cast<const CallbackContext*>(ctx)->via_webhid;
    if (from_webhid) {
      g_live_webhid = enabled;
    } else {
      g_live_serial = enabled;
    }
    g_last_live_ms = millis();
  };
  cbs.on_get_telemetry = [](void*, tandem::config::TelemetrySnapshot& out) -> bool {
    out = build_base_telemetry();
    return true;
  };
  cbs.on_save = [](void*) -> bool { return tandem::hal::save_device_settings(g_device_settings); };
  cbs.on_reset = [](void*, bool& reboot_required) -> bool {
    const tandem::DeviceSettings defaults = make_default_device_settings();
    g_device_settings = defaults;
    const bool ok = tandem::hal::reset_device_settings();
    reboot_required = (tandem::base_usb::kDefaultCombinedMode != tandem::base_usb::is_combined_mode());
    if (reboot_required) {
      schedule_reboot();
    }
    return ok;
  };
  cbs.on_set_base_mode = [](void*, tandem::BaseOutputMode mode, bool& reboot_required) -> bool { return request_base_mode(mode, reboot_required); };
  char resp[tandem::config::kMaxResponseLength]{};
  tandem::StickInputConfig unused_cfg{};
  const size_t n = tandem::config::process_command(line, build_base_capabilities(), unused_cfg, cbs, resp, sizeof(resp));
  if (n > 0) {
    if (via_webhid) {
      tandem::base_usb::send_config_response(seq, resp, n);
    } else {
      Serial.print(resp);
    }
  }
}

bool setup_espnow_rx() {
  WiFi.mode(WIFI_STA);
  WiFi.disconnect(false, true);
  esp_wifi_set_ps(WIFI_PS_NONE);
  esp_wifi_set_channel(kEspNowChannel, WIFI_SECOND_CHAN_NONE);

  if (esp_now_init() != ESP_OK) {
    return false;
  }
  return esp_now_register_recv_cb(on_espnow_recv) == ESP_OK;
}

void apply_serial_base_mode(tandem::BaseOutputMode target) noexcept {
  bool reboot_required = false;
  if (!request_base_mode(target, reboot_required)) {
    Serial.println("[base] ERROR: failed to save mode to NVS");
    return;
  }
  const char* label = (target == tandem::BaseOutputMode::Combined) ? "Combined (1x)" : "Dual (2x)";
  if (reboot_required) {
    Serial.printf("[base] mode -> %s (rebooting to re-enumerate USB...)\n", label);
  } else {
    Serial.printf("[base] already in %s mode\n", label);
  }
}

void poll_controls(uint32_t now_ms) noexcept {
  while (Serial.available() > 0) {
    const int ch = Serial.read();
    if (g_cmd_reading_line) {
      if (ch == '\r' || ch == '\n') {
        g_cmd_buf[g_cmd_len] = '\0';
        g_cmd_reading_line = false;
        g_cmd_len = 0;
        handle_config_line(g_cmd_buf, false);
      } else if (g_cmd_len + 1 < sizeof(g_cmd_buf)) {
        g_cmd_buf[g_cmd_len++] = static_cast<char>(ch);
      } else {
        g_cmd_reading_line = false;
        g_cmd_len = 0;
        Serial.printf("%s{\"v\":%u,\"cmd\":\"unknown\",\"ok\":false,\"err\":\"line_too_long\"}\n", tandem::config::kResponsePrefix,
                      static_cast<unsigned>(tandem::config::kProtocolVersion));
      }
      continue;
    }

    if (ch == '$') {
      g_cmd_reading_line = true;
      g_cmd_buf[0] = '$';
      g_cmd_len = 1;
    } else if (ch == 'm' || ch == 'M') {
      const tandem::BaseOutputMode next_mode = tandem::base_usb::is_combined_mode() ? tandem::BaseOutputMode::Dual : tandem::BaseOutputMode::Combined;
      apply_serial_base_mode(next_mode);
    } else if (ch == '1') {
      apply_serial_base_mode(tandem::BaseOutputMode::Dual);
    } else if (ch == '2') {
      apply_serial_base_mode(tandem::BaseOutputMode::Combined);
    } else if (ch != '\r' && ch != '\n') {
      Serial.printf("[base] ERROR: unknown command '%c' (use m/1/2)\n", (ch >= 32 && ch < 127) ? static_cast<char>(ch) : '?');
    }
  }

  if (g_boot_button.poll(now_ms) == tandem::hal::ButtonEvent::LongPress) {
    const tandem::BaseOutputMode next_mode = tandem::base_usb::is_combined_mode() ? tandem::BaseOutputMode::Dual : tandem::BaseOutputMode::Combined;
    apply_serial_base_mode(next_mode);
  }
}

}  // namespace

void setup() {
  if constexpr (tandem::board::kPinStatusLed >= 0) {
    pinMode(tandem::board::kPinStatusLed, OUTPUT);
    digitalWrite(tandem::board::kPinStatusLed, LOW);
  }

  g_boot_button.init(tandem::board::kPinBootButton);

  tandem::FailsafeConfig fs_cfg{};
  fs_cfg.timeout_ms = kFailsafeTimeoutMs;
  fs_cfg.failsafe_state = tandem::make_centered_state(tandem::kStateFlagFailsafe);
  g_monitors[0].set_config(fs_cfg);
  g_monitors[1].set_config(fs_cfg);

  const tandem::DeviceSettings default_dev = make_default_device_settings();
  g_device_settings = default_dev;
  const tandem::hal::NvsLoadStatus dev_nvs_status = tandem::hal::load_device_settings(g_device_settings);
  g_device_settings = tandem::clamp_device_settings(g_device_settings, tandem::BoardTransportCaps{true, false, true}, default_dev);

  tandem::base_usb::begin(g_device_settings.base_mode == tandem::BaseOutputMode::Combined);

  const bool espnow_ok = setup_espnow_rx();
  uint8_t local_mac[6]{};
  esp_wifi_get_mac(WIFI_IF_STA, local_mac);

  Serial.begin(115200);
  const uint32_t wait_start_ms = millis();
  while (!Serial && static_cast<uint32_t>(millis() - wait_start_ms) < kUsbSerialWaitMs) {
    delay(10);
  }
  delay(100);

  Serial.println();
  Serial.println("=== T.A.N.D.E.M. ESP-NOW USB Base Station (Mode B) ===");
  Serial.printf("Board      : %s\n", tandem::board::kBoardName);
  Serial.printf("Firmware   : v%s (%s) | reset=%s\n", tandem::core_version(), tandem::core_git_commit(), tandem::hal::reset_reason_name());
  Serial.printf("Base MAC   : %02X:%02X:%02X:%02X:%02X:%02X (ch=%u)\n", local_mac[0], local_mac[1], local_mac[2], local_mac[3], local_mac[4],
                local_mac[5], static_cast<unsigned>(kEspNowChannel));
  Serial.printf("ESP-NOW    : %s (failsafe=%lu ms)\n", espnow_ok ? "READY" : "INIT FAILED", static_cast<unsigned long>(kFailsafeTimeoutMs));
  Serial.printf("USB HID    : %s (VID=0x%04X PID=0x%04X, %s, %u-byte desc)\n", tandem::base_usb::hid_interface_name(),
                static_cast<unsigned>(tandem::base_usb::kUsbVid), static_cast<unsigned>(tandem::base_usb::usb_pid()),
                tandem::base_usb::is_combined_mode() ? "Combined 1x" : "Dual 2x", static_cast<unsigned>(tandem::base_usb::report_descriptor_bytes()));
  Serial.printf("Dev NVS    : %s\n", tandem::hal::nvs_load_status_name(dev_nvs_status));
  Serial.println("Controls   : 'm'/BOOT-long = Dual<->Combined | '1' = Dual | '2' = Combined");

  const uint32_t now_ms = millis();
  g_last_usb_us = micros();
  g_last_status_ms = now_ms;
  g_last_led_ms = now_ms;
  g_rate_window_ms = now_ms;
  // Bound USB CDC TX blocking to 20 ms so multi-packet @TANDEM JSON responses flush cleanly
  // without stalling loop() for the 250 ms default if a host stops reading.
  Serial.setTxTimeoutMs(20);
}

void loop() {
  const uint32_t now_ms = millis();
  poll_controls(now_ms);
  tandem::base_usb::drain_config_commands([](const char* hid_cmd, uint8_t hid_seq) { handle_config_line(hid_cmd, true, hid_seq); });
  const uint32_t now_us = micros();

  if (static_cast<uint32_t>(now_us - g_last_usb_us) >= kUsbPollIntervalUs) {
    g_last_usb_us = now_us;

    RxStickSnapshot local_snap[2]{};
    portENTER_CRITICAL(&g_rx_mux);
    for (size_t i = 0; i < 2U; ++i) {
      if (g_rx_snapshots[i].pending) {
        local_snap[i] = g_rx_snapshots[i];
        g_rx_snapshots[i].pending = false;
      }
    }
    portEXIT_CRITICAL(&g_rx_mux);

    for (size_t i = 0; i < 2U; ++i) {
      if (local_snap[i].pending) {
        const bool was_connected = g_monitors[i].is_connected();
        g_monitors[i].on_packet(local_snap[i].state, now_ms);
        g_last_rssi[i] = local_snap[i].rssi;
        ++g_rx_pkt_count;
        if (!was_connected && g_monitors[i].is_connected()) {
          portENTER_CRITICAL(&g_rx_mux);
          g_link_stats[i].reset();
          g_link_stats[i].record_seq(local_snap[i].seq);
          portEXIT_CRITICAL(&g_rx_mux);
        }
      }
      const bool was_connected_before_update = g_monitors[i].is_connected();
      g_monitors[i].update(now_ms);
      if (was_connected_before_update && !g_monitors[i].is_connected()) {
        portENTER_CRITICAL(&g_rx_mux);
        g_link_stats[i].reset_sequence();
        portEXIT_CRITICAL(&g_rx_mux);
      }
    }

    if (!g_pending_reboot) {
      if (tandem::base_usb::is_combined_mode()) {
        const tandem::StickState combined = tandem::combine_sticks(g_monitors[0].state(), g_monitors[1].state(), g_combine_config);
        if (tandem::base_usb::send_joystick(tandem::base_usb::kReportIdLeft, combined)) {
          ++g_usb_sent;
          ++g_tx_report_count;
        } else {
          ++g_usb_dropped;
        }
      } else {
        const uint8_t report_ids[2] = {tandem::base_usb::kReportIdLeft, tandem::base_usb::kReportIdRight};
        if (tandem::base_usb::send_joystick(report_ids[g_next_dual_idx], g_monitors[g_next_dual_idx].state())) {
          ++g_usb_sent;
          ++g_tx_report_count;
          g_next_dual_idx ^= 1U;
        } else {
          ++g_usb_dropped;
        }
      }
    }
  }

  const uint32_t rate_elapsed_ms = static_cast<uint32_t>(now_ms - g_rate_window_ms);
  if (rate_elapsed_ms >= 1000U) {
    g_measured_rx_hz = static_cast<uint16_t>((g_rx_pkt_count * 1000UL) / rate_elapsed_ms);
    g_measured_tx_hz = static_cast<uint16_t>((g_tx_report_count * 1000UL) / rate_elapsed_ms);
    g_rx_pkt_count = 0;
    g_tx_report_count = 0;
    g_rate_window_ms = now_ms;
  }

  const bool any_connected = g_monitors[0].is_connected() || g_monitors[1].is_connected();
  const uint32_t led_interval = any_connected ? kLedConnectedIntervalMs : kLedIdleIntervalMs;
  if constexpr (tandem::board::kPinStatusLed >= 0) {
    if (static_cast<uint32_t>(now_ms - g_last_led_ms) >= led_interval) {
      g_last_led_ms = now_ms;
      g_led_state = !g_led_state;
      digitalWrite(tandem::board::kPinStatusLed, g_led_state ? HIGH : LOW);
    }
  }

  if (g_live_serial || g_live_webhid) {
    if (static_cast<uint32_t>(now_ms - g_last_live_ms) >= kLiveStreamIntervalMs) {
      g_last_live_ms = now_ms;
      const tandem::RawStickInput raw_zero{};
      const tandem::StickState active_state =
          tandem::base_usb::is_combined_mode()
              ? tandem::combine_sticks(g_monitors[0].state(), g_monitors[1].state(), g_combine_config)
              : ((g_monitors[0].is_connected() || !g_monitors[1].is_connected()) ? g_monitors[0].state() : g_monitors[1].state());
      char resp[tandem::config::kMaxResponseLength]{};
      const size_t n = tandem::config::format_live_response(raw_zero, active_state, false, build_base_telemetry(), resp, sizeof(resp));
      if (n > 0) {
        if (g_live_serial) {
          Serial.print(resp);
        }
        if (g_live_webhid) {
          tandem::base_usb::send_config_live(resp, n);
        }
      }
    }
  } else if (static_cast<uint32_t>(now_ms - g_last_status_ms) >= kStatusIntervalMs) {
    g_last_status_ms = now_ms;

    tandem::EspNowLinkStats stats_copy[2]{};
    portENTER_CRITICAL(&g_rx_mux);
    stats_copy[0] = g_link_stats[0];
    stats_copy[1] = g_link_stats[1];
    portEXIT_CRITICAL(&g_rx_mux);

    Serial.printf(
        "[%lu ms] L:%s(rx=%lu drop=%lu dup=%lu ooo=%lu rssi=%d x=%d) R:%s(rx=%lu drop=%lu dup=%lu ooo=%lu rssi=%d x=%d) | heap=%lu err=%lu "
        "usb=%lu/%lu\n",
        static_cast<unsigned long>(now_ms), link_status_str(g_monitors[0].status()), static_cast<unsigned long>(stats_copy[0].rx_packets),
        static_cast<unsigned long>(stats_copy[0].dropped_packets), static_cast<unsigned long>(stats_copy[0].dup_packets),
        static_cast<unsigned long>(stats_copy[0].out_of_order_packets), static_cast<int>(g_last_rssi[0]),
        static_cast<int>(g_monitors[0].state().axes[0]), link_status_str(g_monitors[1].status()),
        static_cast<unsigned long>(stats_copy[1].rx_packets), static_cast<unsigned long>(stats_copy[1].dropped_packets),
        static_cast<unsigned long>(stats_copy[1].dup_packets), static_cast<unsigned long>(stats_copy[1].out_of_order_packets),
        static_cast<int>(g_last_rssi[1]), static_cast<int>(g_monitors[1].state().axes[0]), static_cast<unsigned long>(ESP.getFreeHeap()),
        static_cast<unsigned long>(g_decode_errors.load(std::memory_order_relaxed)), static_cast<unsigned long>(g_usb_sent),
        static_cast<unsigned long>(g_usb_dropped));
  }

  bool webhid_stalled = false;
  tandem::base_usb::poll_config_tx(now_ms, webhid_stalled);
  if (webhid_stalled) {
    g_live_webhid = false;
  }

  if (g_pending_reboot) {
    if (!g_reboot_tx_drained && !tandem::base_usb::has_config_tx_pending()) {
      g_reboot_tx_drained = true;
      g_reboot_drained_ms = now_ms;
    }
    const bool grace_elapsed = g_reboot_tx_drained && static_cast<uint32_t>(now_ms - g_reboot_drained_ms) >= kRebootGraceMs;
    const bool max_wait_elapsed = static_cast<uint32_t>(now_ms - g_pending_reboot_start_ms) >= kRebootMaxWaitMs;
    if (grace_elapsed || max_wait_elapsed) {
      Serial.flush();
      delay(20);
      ESP.restart();
    }
  }
}
