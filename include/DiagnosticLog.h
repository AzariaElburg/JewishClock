#pragma once

#include <Arduino.h>
#include <cstdarg>

class AsyncWebServerRequest; // fwd decl only - keeps ESPAsyncWebServer out of this header

// Small, bounded, persistent event log for things worth correlating after the
// fact (WiFi reconnects, mDNS reinit attempts, boot events, etc.) - NOT a
// replacement for CLOCK_LOG. record() always does both: prints live via
// CLOCK_LOG and appends a line to LittleFS, so the live serial view and the
// persisted history never diverge. Generic by design - not tied to any one
// subsystem; category is just a short tag ("WIFI", "MDNS", "BOOT", "NOTE").
//
// Survives reboots, but NOT `pio run -t uploadfs` (that replaces the whole
// LittleFS partition - see CLAUDE.md's Build & Flash section for the
// mandatory fetch-before/restore-after procedure).
namespace DiagnosticLog {

    // One log file's size: at this size it becomes the previous file (.old)
    // and a new one starts - so up to twice this on flash. Here, not in the
    // .cpp: ImageLibrary keeps room for the log to reach it (2026-11-07).
    constexpr size_t MAX_FILE_BYTES = 128 * 1024;

    // How much more flash the log may still take before it stops growing
    // (both files at MAX_FILE_BYTES, plus a batch of waiting lines).
    size_t growthLeft();
    // The two files' sizes together, as the log itself keeps count (no lock, no flash read) - for the hourly health record.
    size_t fileBytes();
    // Lines the log could not keep since the start (also in writeStats(), which takes the file lock - this one doesn't).
    uint32_t lostLines();

    // Call once after LittleFS is mounted (see Storage::begin()).
    void begin();

    // Appends one line: "uptime=<ms> clock=<local time|unsynced> [category] message"
    // Also prints the same line to Serial via CLOCK_LOG.
    // printf-style, checked by the compiler (2026-12-06: a line with one value fewer than its text's %s read
    // whatever came next as a text - "in (null)", on the clock a possible crash). The texts are constexpr
    // (Texts.h), so Clang (the simulators' compiler) checks every call against its text; a build with a
    // mismatch stops (sim/build.py: -Werror=format).
    void record(const char* category, const char* fmt, ...) __attribute__((format(printf, 2, 3)));
    void vrecord(const char* category, const char* fmt, va_list args) __attribute__((format(printf, 2, 0)));

    // Something that is retried while it fails (a download, a lookup): one
    // line when it starts failing, one when it works again with the number
    // of failed attempts - not a line per retry, which would fill the log in
    // hours. One Streak per kind of failure, used from one task only.
    // `after`: log only from that many failures in a row (a single lost UDP
    // reply is normal, not news).
    // Its reason changing (a 503 that became "no connection") is a line too, at most one per
    // STREAK_CHANGE_MIN_MS (DiagnosticLog.cpp); "works again" says how long it failed (2026-12-02).
    struct Streak {
        uint32_t after  = 1;
        uint64_t failed = 0;   // 64-bit: a retry every 5 s fills 32 bits in 680 years
        int64_t  sinceMs = 0, lastLineMs = 0;   // Uptime::ms() of the first failure / of the last line
        char     said[48] = "";                 // the reason last written (its start)
        void fail(const char* category, const char* what, const char* detail);
        void ok(const char* category, const char* what);
    };

    // A line for something that stays wrong and is met again and again (a picture file that can't
    // be shown, a time zone not in the table): once per `key` per start - a few dozen keys at most.
    void recordOnce(const char* key, const char* category, const char* fmt, ...) __attribute__((format(printf, 3, 4)));

    // A line for something that may come in floods (refused web requests: a page polling without a
    // login, a scanner): the first per `key`, then at most one per `gapMs`, saying how many like it
    // were not written in between ("+N like it in <time>").
    void recordLimited(const char* key, int64_t gapMs, const char* category, const char* fmt, ...) __attribute__((format(printf, 4, 5)));

    // What the clock was doing when it last stopped, kept in RTC memory like the waiting lines: the
    // main loop's step running (main.cpp TIMED_STEP) and the uptime of its last pass. recordBoot()
    // writes the BOOT line with it, the reset's name and the memory/flash state (2026-12-02: a
    // watchdog reset said only "reset_reason=6").
    void stepStarted(const char* label);
    void stepEnded();
    void recordBoot(const char* firmware);
    const char* resetReasonName(int reason);   // ESP-IDF's esp_reset_reason_t by name

    // "45 s", "12 min", "3.5 h", "2.1 days" - a length of time in a log line.
    String duration(int64_t ms);

    // Streams the current log file straight from LittleFS in small chunks -
    // deliberately NOT a String-returning readAll(): this log can reach tens
    // of KB, and building/copying that much into RAM for one HTTP response
    // crashed the device live (heap exhaustion) the one time it was tried.
    // The current file; with old=true the previous one (rotated .old) -
    // each streamed from flash on its own, so never both in RAM. The page
    // asks for both and shows them as one log (2026-11-07: the .old part
    // was never shown anywhere).
    void sendTo(AsyncWebServerRequest* req, bool old = false);

    // Lines wait and are written together while the screen stands still, by
    // loop() (DiagnosticLog.cpp, s_pending). A restart or crash keeps waiting
    // lines (begin() writes them).
    void loop();
    // Drops the waiting lines (factory reset: the new log starts empty).
    void discardPending();
    // Writes every waiting line now - before a restart the clock makes itself (Restart.h).
    void flushNow();

    // Batch writes to flash since boot, and how long they took - for
    // /api/status. Written from the main loop, the screen waits for them.
    // lostLines/lostBytes: lines the log could not keep since boot (a write that failed, the waiting
    // room full while it did) - said in the log itself at its next good write (Texts::logLogLostLines).
    struct WriteStats {
        uint32_t writes = 0, over50ms = 0, over100ms = 0, maxUs = 0;
        uint32_t lostLines = 0, lostBytes = 0, cutLines = 0;
    };
    WriteStats writeStats();

} // namespace DiagnosticLog
