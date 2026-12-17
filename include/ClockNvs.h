#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// The chip's NVS (its own flash area, Config.h CLOCK_NVS_NAMESPACE): for a value that must outlive what LittleFS
// does not - a factory reset, an update, uploadfs - or that a backup must never carry. One open, read or write,
// close per call; a failure is logged here (which key, which step). Small values only, rarely written.
// (Access and UpdateMail open it themselves - older, with their own steps logged; a new user: through this.)
// ─────────────────────────────────────────────────────────────────────────────
#include <Arduino.h>

namespace ClockNvs {
    String getString(const char* key);                     // "" if none (or NVS unusable - logged)
    bool   putString(const char* key, const String& value);
    bool   remove(const char* key);                        // true also when it wasn't there
}
