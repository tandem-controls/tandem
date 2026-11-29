// SPDX-License-Identifier: GPL-3.0-only
#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>

#include "boards/board_config.h"
#include "stick_transport.h"
#include "tandem/hid_config_transport.h"
#include "tandem/hid_report.h"
#include "tandem_hal/hid_config_endpoint.h"

#if TANDEM_CAP_BLE

namespace tandem::stick {

class BleHidTransport final : public StickTransport {
 public:
  uint32_t interval_us() const noexcept override { return 20000; }  // 50 Hz BLE HID (dual-stick safe)
  bool is_active() const noexcept override { return active_; }
  bool start() noexcept override;
  void stop() noexcept override;
  void poll() noexcept override;
  void fill_telemetry(tandem::config::TelemetrySnapshot& out) const noexcept override;
  bool send(tandem::StickId stick_id, const tandem::StickState& state) noexcept override;
  void format_stats(char* out, size_t out_len) const noexcept override;
  const char* device_name() const noexcept override { return (device_name_[0] != '\0') ? device_name_ : nullptr; }

  bool connected() const noexcept;
  uint16_t negotiated_mtu() const noexcept { return negotiated_mtu_; }
  bool config_single_chunk_live() const noexcept {
    return active_config_tx_bytes_ >= (tandem::config::kHidLiveBinaryBytes + tandem::config::kHidConfigChunkOverheadBytes);
  }

  template <typename Handler>
  void drain_config_commands(Handler&& on_command) noexcept {
    config_endpoint_.drain_commands(on_command);
  }
  bool send_config_response(uint8_t seq, const char* data, size_t len) noexcept;
  bool send_config_live(const uint8_t* data, size_t len) noexcept;
  bool poll_config_tx(uint32_t now_ms, bool& stalled_out) noexcept;
  bool consume_config_heartbeat() noexcept { return config_endpoint_.consume_heartbeat(); }
  void reset_config_tx() noexcept;

  static void on_connect_cb() noexcept;
  static void on_disconnect_cb() noexcept;
  static void on_config_write_cb(const uint8_t* data, size_t len) noexcept;

 private:
  bool init_ble_stack() noexcept;
  void reset_config_state() noexcept;
  void sync_config_tx_report_bytes() noexcept;

  static std::atomic<bool> ble_connected_;
  static std::atomic<bool> ble_restart_adv_;
  static BleHidTransport* active_instance_;

  bool stack_initialized_{false};
  bool active_{false};
  uint32_t sent_{0};
  tandem::HidJoystickReport last_report_{};
  bool has_last_report_{false};
  int64_t last_notify_us_{0};
  uint32_t last_config_tx_ms_{0};
  uint16_t negotiated_mtu_{23U};
  size_t active_config_tx_bytes_{tandem::config::kHidConfigBleMinReportBytes};
  tandem::hal::HidConfigEndpoint config_endpoint_{tandem::config::kHidConfigBleMinReportBytes};
  char device_name_[32]{};
};

}  // namespace tandem::stick

#endif  // TANDEM_CAP_BLE
