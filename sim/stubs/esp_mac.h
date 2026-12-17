#pragma once
// PC stand-in (simulator only) for ESP-IDF's esp_mac.h: the chip's factory address. Each simulated
// clock has one of its own that stays the same across its restarts, as a chip's does - made from its
// flash folder (sim_platform.cpp), a locally administered address (never a real vendor's).
#include <cstdint>
typedef int esp_err_t;
esp_err_t esp_efuse_mac_get_default(uint8_t* mac);
