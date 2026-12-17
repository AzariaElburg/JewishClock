#pragma once
// PC stand-ins for small ESP-IDF headers (the full simulator, jcclock).
typedef int esp_err_t;
#define ESP_OK   0
#define ESP_FAIL (-1)
#define ESP_ERR_NOT_FOUND 0x105   // as ESP-IDF's esp_err.h
// As ESP-IDF's: the code's name; one it doesn't know: "UNKNOWN ERROR".
inline const char* esp_err_to_name(esp_err_t e) {
    return e == ESP_OK ? "ESP_OK" : e == ESP_FAIL ? "ESP_FAIL" : e == ESP_ERR_NOT_FOUND ? "ESP_ERR_NOT_FOUND" : "UNKNOWN ERROR";
}
