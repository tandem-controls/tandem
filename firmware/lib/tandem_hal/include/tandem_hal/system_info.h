// SPDX-License-Identifier: GPL-3.0-only
#pragma once

#if defined(ARDUINO_ARCH_ESP32)

#include <esp_idf_version.h>
#include <esp_system.h>

namespace tandem::hal {

/// Returns a short symbolic name for the ESP32 reset reason.
inline const char* reset_reason_name(esp_reset_reason_t reason = esp_reset_reason()) noexcept {
  switch (reason) {
    case ESP_RST_POWERON:
      return "POWERON";
    case ESP_RST_EXT:
      return "EXT";
    case ESP_RST_SW:
      return "SW";
    case ESP_RST_PANIC:
      return "PANIC";
    case ESP_RST_INT_WDT:
      return "INT_WDT";
    case ESP_RST_TASK_WDT:
      return "TASK_WDT";
    case ESP_RST_WDT:
      return "WDT";
    case ESP_RST_DEEPSLEEP:
      return "DEEPSLEEP";
    case ESP_RST_BROWNOUT:
      return "BROWNOUT";
    case ESP_RST_SDIO:
      return "SDIO";
#if defined(ESP_IDF_VERSION_MAJOR) && ESP_IDF_VERSION_MAJOR >= 5
    case ESP_RST_USB:
      return "USB";
    case ESP_RST_JTAG:
      return "JTAG";
#endif
    default:
      return "UNKNOWN";
  }
}

}  // namespace tandem::hal

#endif  // ARDUINO_ARCH_ESP32
