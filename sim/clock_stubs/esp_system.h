#pragma once
#include <cstdint>
// PC stand-in (jcclock): the reset reason is what the supervisor started this
// run for (sim_clock_main.cpp) - power on, restart, crash, watchdog.
uint32_t esp_random();
#include <cstddef>
inline void esp_fill_random(void* buf, size_t len) {   // as ESP-IDF's: esp_random() word by word
    uint8_t* p = (uint8_t*)buf;
    for (size_t i = 0; i < len; i += 4) { uint32_t r = esp_random(); for (size_t j = 0; j < 4 && i + j < len; j++) p[i + j] = (uint8_t)(r >> (8 * j)); }
}
typedef enum { ESP_RST_UNKNOWN = 0, ESP_RST_POWERON = 1, ESP_RST_EXT = 2, ESP_RST_SW = 3, ESP_RST_PANIC = 4,
               ESP_RST_INT_WDT = 5, ESP_RST_TASK_WDT = 6, ESP_RST_WDT = 7 } esp_reset_reason_t;
esp_reset_reason_t esp_reset_reason();
