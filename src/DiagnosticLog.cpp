#include "DiagnosticLog.h"
#include "Uptime.h"
#include "Config.h"
#include "StringTools.h"
#include "DebugTime.h"
#include "Display.h"
#include "Texts.h"
#include "FileTools.h"
#include "HealthRecord.h"

#include <LittleFS.h>
#include <esp_system.h>
#include <cerrno>
#include <ESPAsyncWebServer.h>
#include <cstdarg>
#include <algorithm>
#include <atomic>
#include <esp_attr.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/task.h>

namespace {

const char* LOG_PATH       = FS_LOG_DIR "/diagnostic_log.txt";
const char* LOG_OLD_PATH   = FS_LOG_DIR "/diagnostic_log.old.txt";

// === TUNABLES ===  (rule: see Config.h header)
const uint32_t LOG_WRITE_SLOW_US      = 50000;    // a log write longer than this is counted as slow (over50ms)
const uint32_t LOG_WRITE_VERY_SLOW_US = 100000;   // ... and longer than this as very slow (over100ms)
const size_t   MAX_LOG_BYTES        = DiagnosticLog::MAX_FILE_BYTES;   // per file (DiagnosticLog.h)
const size_t   MESSAGE_MAX_BYTES    = 208;     // one line's message at most (longer: cut, "~" at its end)
// The line's own start, at its longest: "uptime=" + 19 digits + " clock=" + 19 + " [" + a category of up to 20
// + "] ", then "~\r\n" and the end mark (2026-12-11: sized for today's uptime, a long message lost its end at 1000
// years of uptime - the start grew by 8 digits; a message is now cut by its own limit only, at any uptime).
const size_t   LINE_START_MAX_BYTES = 7 + 19 + 7 + 19 + 2 + 20 + 2 + 3 + 1;
const size_t   LINE_MAX_BYTES       = MESSAGE_MAX_BYTES + LINE_START_MAX_BYTES;   // one log line at most
const size_t   PENDING_BYTES        = 3072;    // lines waiting for the file (RTC memory, see s_pending)
const size_t   PENDING_FLUSH_BYTES  = 2048;    // written out at once from this much waiting
// A line fits the waiting room many times; the waiting
// room is written out before it's full; a file holds many writes.
static_assert(LINE_MAX_BYTES * 4 < PENDING_FLUSH_BYTES && PENDING_FLUSH_BYTES < PENDING_BYTES && PENDING_BYTES * 8 < DiagnosticLog::MAX_FILE_BYTES,
              "log buffer sizes out of proportion");

// Lines wait here, and are written to the file together when the screen
// stands still (loop(), DisplayManager::goodMomentToWrite() - which also
// says how long at most). Each write to flash is a short screen pause (up
// to ~90 ms measured per append, 287 ms with open/close per line,
// 2026-10-25, /api/status logWrites) - unseen on a still screen, and one
// per batch instead of one per line.
// In RTC memory, which a restart, crash or watchdog reset leaves alone:
// begin() writes what's left to the file first thing. Only a power cut
// loses the lines still waiting.
struct Pending {
    uint32_t magic;
    uint32_t len;
    uint32_t sum;        // of data[0..len) - RTC memory holds noise after power-on
    char     data[PENDING_BYTES];
};
RTC_NOINIT_ATTR Pending s_pending;
const uint32_t PENDING_MAGIC = 0x4C4F4731;   // "LOG1"
// Uptime::ms() of the oldest waiting line, 0 = none this boot. Atomic: loop() reads it without s_mutex
// (64 bits are two reads on this CPU - a torn one after 49.7 days; 2026-12-11, a code review).
std::atomic<int64_t> s_oldestPendingMs{0};

uint32_t pendingSum() {
    uint32_t s = 0;
    for (uint32_t i = 0; i < s_pending.len; i++) s = s * 31 + (uint8_t)s_pending.data[i];
    return s;
}
bool pendingValid() {
    return s_pending.magic == PENDING_MAGIC && s_pending.len <= PENDING_BYTES && s_pending.sum == pendingSum();
}
void pendingClear() { s_pending.len = 0; s_pending.sum = pendingSum(); s_pending.magic = PENDING_MAGIC; s_oldestPendingMs = 0; }

// record()/sendTo() are called from three independent FreeRTOS tasks: the
// main loop() task, the WiFi event task (WiFiManager's WiFi.onEvent), and
// the AsyncTCP task (every WebUI.cpp HTTP handler). s_mutex guards s_pending
// (held only for a memcpy); s_fileMutex the log files - two tasks racing on
// the same file corrupt LittleFS's internal state silently (open() just
// starts failing, no crash) - this is what got the log stuck right after the
// one single-threaded BOOT line written before WiFi/AsyncTCP existed.
SemaphoreHandle_t s_mutex = nullptr;
SemaphoreHandle_t s_fileMutex = nullptr;
DiagnosticLog::WriteStats s_stats;   // under s_fileMutex

// The log's own losses (2026-12-02: a write that failed dropped its whole batch without a trace).
// Lines not kept - a failed write, or the waiting room full meanwhile - are counted here and said
// in the log at its next good write (Texts::logLogLostLines), and in /api/status. Under s_fileMutex,
// but dropped lines (record(), under s_mutex only) count in s_dropped (atomic-free: s_mutex).
struct Unsaid { uint32_t lines = 0, bytes = 0; char why[72] = ""; };
Unsaid   s_unsaid;                 // under s_fileMutex
uint32_t s_dropped = 0, s_droppedBytes = 0;   // under s_mutex
bool     s_rotateSaid = false;     // the failed rotation said once per start

uint32_t linesIn(const char* p, size_t n) { uint32_t c = 0; for (size_t i = 0; i < n; i++) c += p[i] == '\n'; return c; }

// The whole line: "uptime=<ms> clock=<local time|unsynced> [category] message\r\n" (cut: "~" at its end).
int formatLine(char* line, size_t cap, const char* category, const char* msg, bool msgCut) {
    // Both uptime and wall-clock on every line (even pre-sync) so any later
    // synced line lets you back-calculate the real time of an earlier one.
    //
    // Lock-free (DebugTime.h), NOT NTPManager::isSynced()/getDateTime(): those
    // take NTPLock, and NTPManager logs while already holding it - a DNS
    // failure logged from inside NTPManager::loop() self-deadlocked the main
    // loop until the task watchdog rebooted the clock, every ~25 s for as long
    // as DNS kept failing (found 2026-10-16). Still the time the firmware acts
    // on, debug offset included - same source as CLOCK_LOG's timestamp.
    char clockBuf[24] = "unsynced";
    time_t now = debugAdjustedNow();
    if (now != 0) {
        struct tm tmLocal;
        localtime_r(&now, &tmLocal);
        strftime(clockBuf, sizeof(clockBuf), "%Y-%m-%d %H:%M:%S", &tmLocal);
    }
    int n = snprintf(line, cap, Texts::logDiagnosticLineFormat,
                     (long long)Uptime::ms(), clockBuf, category, msg, msgCut ? "~" : "");
    if (n < 0) return -1;
    if (n >= (int)cap) { n = cap - 1; line[n - 3] = '~'; line[n - 2] = '\r'; line[n - 1] = '\n'; }
    return n;
}

// The two files' sizes as the log itself knows them (DiagnosticLog::fileBytes() for the hourly health record: read
// without a lock and without touching the flash). Set where a flush looks at the file anyway.
std::atomic<size_t> s_curBytes{0}, s_oldBytes{0};
std::atomic<uint32_t> s_lostLinesTotal{0};   // lines not kept since the start, also lock-free (lostLines())

// "" when the log's file was started anew or had room; else why it couldn't be.
String rotateIfNeeded() {
    File f = LittleFS.open(LOG_PATH, "r");
    size_t sz = f ? f.size() : 0;
    if (f) f.close();
    s_curBytes = sz;
    if (sz < MAX_LOG_BYTES) return String();

    if (LittleFS.exists(LOG_OLD_PATH) && !FileTools::remove(LOG_OLD_PATH))
        return String(Texts::logRemovingPreviousFileFailedErrorNumber) + errno;
    if (!FileTools::rename(LOG_PATH, LOG_OLD_PATH))
        return String(Texts::logRenamingFileFailedErrorNumber) + errno;
    s_oldBytes = sz;
    s_curBytes = 0;
    return String();
}

// Writes the waiting note about lost lines (and a failed rotation) as the file's next line(s).
// False: not written (it stays waiting).
bool writeNotes(File& f, const String& rotateWhy) {
    char msg[MESSAGE_MAX_BYTES], line[LINE_MAX_BYTES];
    if (rotateWhy.length() && !s_rotateSaid) {
        snprintf(msg, sizeof msg, Texts::logLogFileCouldNotBeStartedAnewKeepsGrowing, rotateWhy.c_str());
        int n = formatLine(line, sizeof line, "Log", msg, false);
        if (n > 0 && f.write((const uint8_t*)line, n) == (size_t)n) s_rotateSaid = true;
    }
    xSemaphoreTake(s_mutex, portMAX_DELAY);
    s_unsaid.lines += s_dropped; s_unsaid.bytes += s_droppedBytes;
    if (s_dropped && !s_unsaid.why[0]) snprintf(s_unsaid.why, sizeof s_unsaid.why, Texts::logWaitingRoomFullWhileFileCouldNotBeWritten);
    s_dropped = s_droppedBytes = 0;
    xSemaphoreGive(s_mutex);
    if (!s_unsaid.lines) return true;
    snprintf(msg, sizeof msg, Texts::logLogLostLines, (unsigned)s_unsaid.lines, (unsigned)s_unsaid.bytes, s_unsaid.why);
    int n = formatLine(line, sizeof line, "Log", msg, false);
    if (n <= 0 || f.write((const uint8_t*)line, n) != (size_t)n) return false;
    s_unsaid = Unsaid();
    return true;
}

// Moves every waiting line into the file, as one append.
void flush() {
    if (!s_mutex) return;
    // A line logged by this very flush (a rename that had to wait logs it): its lines stay waiting - taking
    // s_fileMutex again on the same task would wait for ever (2026-12-11, a code review).
    if (xSemaphoreGetMutexHolder(s_fileMutex) == xTaskGetCurrentTaskHandle()) return;
    static char batch[PENDING_BYTES];
    xSemaphoreTake(s_fileMutex, portMAX_DELAY);   // first: one flush at a time (batch is shared)
    xSemaphoreTake(s_mutex, portMAX_DELAY);
    uint32_t len = s_pending.len;
    memcpy(batch, s_pending.data, len);
    pendingClear();
    xSemaphoreGive(s_mutex);
    if (len) {
        int64_t t0 = Uptime::us();
        String rotateWhy = rotateIfNeeded();
        File f = LittleFS.open(LOG_PATH, "a");
        size_t wrote = 0;
        bool opened = (bool)f;   // (after close() f reads false: asked once, here)
        int err = errno;
        if (opened) {
            writeNotes(f, rotateWhy);
            wrote = f.write((const uint8_t*)batch, len);
            err = errno;
            f.close();
            s_curBytes += wrote;
        }
        if (wrote < len) {   // kept count of, said at the next good write
            uint32_t lines = linesIn(batch + wrote, len - wrote);   // a line cut part-way counts: its end is there
            s_unsaid.lines += lines;
            s_unsaid.bytes += len - wrote;
            if (!s_unsaid.why[0])
                snprintf(s_unsaid.why, sizeof s_unsaid.why, Texts::logOperationFailedErrorAndFlashFree,
                         opened ? "writing" : Texts::logOpeningTheFile, err, (unsigned)FileTools::freeBytes());
            s_stats.lostLines += lines;
            s_lostLinesTotal += lines;
            s_stats.lostBytes += len - wrote;
        }
        uint32_t us = (uint32_t)(Uptime::us() - t0);
        HealthRecord::noteLogWrite(us);   // lock-free: the hourly health record's timing of log writes
        s_stats.writes++;
        if (us > LOG_WRITE_SLOW_US)  s_stats.over50ms++;
        if (us > LOG_WRITE_VERY_SLOW_US) s_stats.over100ms++;
        s_stats.maxUs = std::max(s_stats.maxUs, us);
    }
    xSemaphoreGive(s_fileMutex);
}

// What the clock was doing when it stopped (stepStarted()/recordBoot()) - RTC memory, kept by a
// restart, crash or watchdog reset; after a power-on it holds noise (magic + reset reason decide).
struct BootNotes {
    uint32_t magic;
    char     step[40];     // the main loop's step running, "" between steps
    int64_t  uptimeMs;     // at the last step started
};
RTC_NOINIT_ATTR BootNotes s_notes;
const uint32_t NOTES_MAGIC = 0x424E5431;   // "BNT1"

} // namespace

void DiagnosticLog::begin() {
    s_mutex = xSemaphoreCreateMutex();
    s_fileMutex = xSemaphoreCreateMutex();
    if (!LittleFS.exists(FS_LOG_DIR)) LittleFS.mkdir(FS_LOG_DIR);
    if (!pendingValid()) pendingClear();   // power-on: noise, not lines
    for (int old = 0; old < 2; old++) {    // the files' sizes, for fileBytes()
        File f = LittleFS.open(old ? LOG_OLD_PATH : LOG_PATH, "r");
        (old ? s_oldBytes : s_curBytes) = f ? f.size() : 0;
        if (f) f.close();
    }
    flush();                               // lines from before a restart/crash
}

size_t DiagnosticLog::fileBytes() { return s_curBytes.load() + s_oldBytes.load(); }
uint32_t DiagnosticLog::lostLines() { return s_lostLinesTotal.load(); }

size_t DiagnosticLog::growthLeft() {
    size_t used = 0;
    if (s_fileMutex) xSemaphoreTake(s_fileMutex, portMAX_DELAY);
    for (const char* p : { LOG_PATH, LOG_OLD_PATH }) {
        File f = LittleFS.open(p, "r");
        if (f) { used += f.size(); f.close(); }
    }
    if (s_fileMutex) xSemaphoreGive(s_fileMutex);
    const size_t most = 2 * MAX_LOG_BYTES + PENDING_BYTES;
    return used < most ? most - used : 0;
}

void DiagnosticLog::loop() {
    int64_t oldest = s_oldestPendingMs;
    if (oldest && DisplayManager::goodMomentToWrite(oldest)) flush();
}


void DiagnosticLog::flushNow() { flush(); }

void DiagnosticLog::discardPending() {
    if (!s_mutex) return;
    xSemaphoreTake(s_mutex, portMAX_DELAY);
    pendingClear();
    xSemaphoreGive(s_mutex);
}

void DiagnosticLog::record(const char* category, const char* fmt, ...) {
    va_list args;
    va_start(args, fmt);
    vrecord(category, fmt, args);
    va_end(args);
}

void DiagnosticLog::vrecord(const char* category, const char* fmt, va_list args) {
    char msgBuf[MESSAGE_MAX_BYTES];   // the message: the line minus its "uptime=... clock=... [category] " start
    int want = vsnprintf(msgBuf, sizeof(msgBuf), fmt, args);
    bool msgCut = want >= (int)sizeof(msgBuf);

    char line[LINE_MAX_BYTES];
    int n = formatLine(line, sizeof line, category, msgBuf, msgCut);
    if (n < 0) return;
    bool cut = msgCut || line[n - 3] == '~';

    CLOCK_LOG("DiagnosticLog", "%.*s", n - 2, line);

    if (!s_mutex) return;
    xSemaphoreTake(s_mutex, portMAX_DELAY);
    if (cut) s_stats.cutLines++;
    bool full = s_pending.len + n > PENDING_BYTES;
    xSemaphoreGive(s_mutex);
    if (full) flush();
    xSemaphoreTake(s_mutex, portMAX_DELAY);
    int64_t nowMs = Uptime::ms();
    if (s_pending.len + n <= PENDING_BYTES) {
        memcpy(s_pending.data + s_pending.len, line, n);
        s_pending.len += n;
        s_pending.sum = pendingSum();
        if (!s_oldestPendingMs) s_oldestPendingMs = nowMs | 1;
    } else {   // the file could not take the waiting lines: this one is lost - counted, said later
        s_dropped++;
        s_lostLinesTotal++;
        s_droppedBytes += n;
    }
    bool due = s_pending.len >= PENDING_FLUSH_BYTES;   // else loop() writes them
    xSemaphoreGive(s_mutex);
    if (due) flush();
}

void DiagnosticLog::stepStarted(const char* label) {
    s_notes.magic = NOTES_MAGIC;
    StringTools::utf8Copy(s_notes.step, label);
    s_notes.uptimeMs = Uptime::ms();
}

void DiagnosticLog::stepEnded() { s_notes.step[0] = '\0'; }

const char* DiagnosticLog::resetReasonName(int r) {
    switch (r) {   // ESP-IDF esp_reset_reason_t
        case 0: return "UNKNOWN";   case 1: return "POWERON";   case 2: return "EXT";
        case 3: return "SW";        case 4: return "PANIC";     case 5: return "INT_WDT";
        case 6: return "TASK_WDT";  case 7: return "WDT";       case 8: return "DEEPSLEEP";
        case 9: return "BROWNOUT";  case 10: return "SDIO";     case 11: return "USB";
        case 12: return "JTAG";     case 13: return "EFUSE";    case 14: return "PWR_GLITCH";
        case 15: return "CPU_LOCKUP";
        default: return "?";
    }
}

void DiagnosticLog::recordBoot(const char* firmware) {
    int reason = (int)esp_reset_reason();
    // After a power-on RTC memory holds noise; otherwise what the last start left (a restart, crash,
    // watchdog or brownout reset).
    bool kept = reason != 1 && s_notes.magic == NOTES_MAGIC && memchr(s_notes.step, '\0', sizeof s_notes.step);
    char before[96];
    if (!kept) snprintf(before, sizeof before, "%s", Texts::logBootBeforeNothingKnownPowerOn);
    else if (s_notes.step[0]) snprintf(before, sizeof before, Texts::logBootBeforeUpInStep, duration(s_notes.uptimeMs).c_str(), s_notes.step);
    else snprintf(before, sizeof before, Texts::logBootBeforeUpBetweenSteps, duration(s_notes.uptimeMs).c_str());
    s_notes.magic = NOTES_MAGIC;   // this start's own notes from here on
    s_notes.step[0] = '\0';
    s_notes.uptimeMs = 0;
    record("BOOT", Texts::logBootSummary, firmware, resetReasonName(reason), reason, before,
           (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getFreePsram(),
           (unsigned)FileTools::freeBytes(), (unsigned)LittleFS.totalBytes());
}

DiagnosticLog::WriteStats DiagnosticLog::writeStats() {
    if (!s_fileMutex) return WriteStats();
    xSemaphoreTake(s_fileMutex, portMAX_DELAY);
    WriteStats s = s_stats;
    xSemaphoreGive(s_fileMutex);
    return s;
}

void DiagnosticLog::sendTo(AsyncWebServerRequest* req, bool old) {
    // Deliberately streams straight from LittleFS (ESPAsyncWebServer's own
    // AsyncFileResponse, which reads in small chunks on demand) instead of
    // building a String and handing that to send(). The previous version
    // did exactly that - and the very first time the log was large enough
    // for it to matter (tens of KB, no longer silently truncated by the
    // NUL-byte bug this replaced), it crashed the live device: building the
    // combined old+current content into one String, then copying THAT into
    // the response's own buffer, held two full copies in RAM at once and
    // exhausted the heap. The two files go as two requests (old = the
    // rotated .old one), each streamed - never both in RAM.
    flush();   // the waiting lines too
    const char* path = old ? LOG_OLD_PATH : LOG_PATH;
    xSemaphoreTake(s_fileMutex, portMAX_DELAY);
    bool exists = LittleFS.exists(path);
    xSemaphoreGive(s_fileMutex);

    if (!exists) {
        if (old) req->send(200, "text/plain", "");
        else req->send(200, "text/plain", Texts::answerNoDiagnosticLogEntriesYet);
        return;
    }
    req->send(LittleFS, path, "text/plain");
}
