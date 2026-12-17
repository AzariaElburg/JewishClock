#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// Every restart the clock makes on purpose goes through here (2026-11-21). Lines
// waiting for the log file (DiagnosticLog: written while the screen stands still)
// are written first: they would be kept in RTC memory, but the version that starts
// next may be an older one (a failed trial goes back) that doesn't read them - the
// night's numbers run lost the "failed its trial" line that way, the one line worth
// having after the fact. scripts/check_rules.py stops a build with ESP.restart() /
// esp_restart() / the rollback reboot anywhere else.
// Each says why (2026-12-02): a line "restarting: <why>" is the last before the next BOOT line.
// ─────────────────────────────────────────────────────────────────────────────
#include <Arduino.h>
#include <esp_ota_ops.h>
#include <esp_err.h>
#include "DiagnosticLog.h"
#include "Texts.h"
#include "Uptime.h"
#include "WritesUnderWay.h"

namespace Restart {

// Writes the clock makes by itself wait for a still screen (Display.h goodMomentToWrite) - and a restart
// came first: only the log was written before one, so a page change already answered "Saved", a problem
// for Settings, the time last seen were lost at an online update's restart (2026-12-13, the proxy audit:
// one module's fix not spread to the others with the same need). Every module with such a waiting write
// registers its "write it now" here once at start (main.cpp setup()); every restart runs them all first.
// A new waiting write: register it - check_rules.py stops a build with goodMomentToWrite() in a file
// that registers nothing.
// === TUNABLES ===
static const int RESTART_WAITING_WRITES_MAX = 8;   // modules with a waiting write (today 6, main.cpp)
using WaitingWrite = void (*)();
using IsWaiting = bool (*)();   // true while that module has something waiting to be written (2026-12-16)
inline WaitingWrite g_waitingWrites[RESTART_WAITING_WRITES_MAX] = {};
inline IsWaiting g_waitingChecks[RESTART_WAITING_WRITES_MAX] = {};
inline const char* g_waitingNames[RESTART_WAITING_WRITES_MAX] = {};
inline int g_waitingWriteCount = 0;
// `waiting` reads the same flag `write` acts on; `name` is a code identifier (shown only in /api/status writesWaiting).
inline void writeBeforeRestart(WaitingWrite write, IsWaiting waiting, const char* name) {
    if (g_waitingWriteCount < RESTART_WAITING_WRITES_MAX) {
        g_waitingWrites[g_waitingWriteCount] = write;
        g_waitingChecks[g_waitingWriteCount] = waiting;
        g_waitingNames[g_waitingWriteCount] = name;
        g_waitingWriteCount++;
    }
    else DiagnosticLog::record("RESTART", Texts::logRestartWaitingWritesListFull, RESTART_WAITING_WRITES_MAX);
}

// The modules that have something waiting for a still screen, comma-joined; "" = nothing waits (a hard reset
// now loses nothing). Tests wait for "" before pressing the reset button. A write under way counts too
// (WritesUnderWay.h - read after the flags: a write marks itself before it clears its flag).
inline String waitingWrites() {
    String s;
    for (int i = 0; i < g_waitingWriteCount; i++) {
        if (!g_waitingChecks[i] || !g_waitingChecks[i]()) continue;
        if (s.length()) s += ",";
        s += g_waitingNames[i];
    }
    if (WritesUnderWay::any()) {
        if (s.length()) s += ",";
        s += "WritesUnderWay";
    }
    return s;
}

// Restart now. `why`: who asked and what for - one of Texts.h's why* (2026-12-04: tests ask the clock for
// these words; a literal here was a text the words run found tests copying).
inline void now(const char* why) {
    for (int i = 0; i < g_waitingWriteCount; i++) g_waitingWrites[i]();
    DiagnosticLog::record("RESTART", Texts::logRestarting, why, DiagnosticLog::duration(Uptime::ms()).c_str(), (unsigned)ESP.getFreeHeap());
    DiagnosticLog::flushNow();
    ESP.restart();
}

// A restart after the clock's files were erased (factory reset): nothing waiting may be written back.
inline void afterErase(const char* why) {
    DiagnosticLog::record("RESTART", Texts::logRestarting, why, DiagnosticLog::duration(Uptime::ms()).c_str(), (unsigned)ESP.getFreeHeap());
    DiagnosticLog::flushNow();
    ESP.restart();
}

// A firmware on trial that failed it: back to the previous version. Returns only
// if there is none - logged with ESP-IDF's reason.
inline void rollback(const char* why) {
    for (int i = 0; i < g_waitingWriteCount; i++) g_waitingWrites[i]();
    DiagnosticLog::record("RESTART", Texts::logGoingBackToPreviousFirmware, why);
    DiagnosticLog::flushNow();
    esp_err_t e = esp_ota_mark_app_invalid_rollback_and_reboot();
    DiagnosticLog::record("RESTART", Texts::logCouldNotGoBackToPreviousFirmware, esp_err_to_name(e));
}

}  // namespace Restart
