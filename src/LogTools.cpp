// =============================================================================
// LogTools.cpp - the parts of the diagnostic log both the clock and the screen simulator (jcsim)
// use: retry streaks, lines once per start, lengths of time. On DiagnosticLog::record()/vrecord(),
// which each program has its own of (DiagnosticLog.cpp writes the file; jcsim prints).
// One copy (2026-12-02): jcsim had its own copy of the streak logic.
// =============================================================================
#include "DiagnosticLog.h"
#include "Uptime.h"
#include "Texts.h"
#include "StringTools.h"

#include <cstdarg>
#include <cstring>
#include <mutex>

// === TUNABLES ===  (rule: see Config.h header)
// A duration is written in seconds below this, then in minutes up to DURATION_IN_MINUTES_UNTIL_HOURS, then in hours up to
// DURATION_IN_HOURS_UNTIL_HOURS (duration()).
static const int64_t DURATION_IN_SECONDS_UNTIL_MS    = 120000;   // 2 minutes
static const int64_t DURATION_IN_MINUTES_UNTIL_HOURS = 2;
static const int64_t DURATION_IN_HOURS_UNTIL_HOURS   = 48;
// A streak whose reason changes: a line saying so, at most this often (an outage that keeps
// changing its face would otherwise fill the log).
static const int64_t STREAK_CHANGE_MIN_MS = 60LL * 60 * 1000;
// recordOnce(): this many different keys per start; more are not written (a table of hashes).
static const int RECORD_ONCE_KEYS = 48;
// recordLimited(): this many keys followed at once; a new one takes the place of the one quiet longest.
static const int RECORD_LIMITED_KEYS = 32;

static uint32_t keyHash(const char* key) {   // FNV-1a; 0 is never a key's
    uint32_t h = 2166136261u;
    for (const char* p = key; *p; p++) h = (h ^ (uint8_t)*p) * 16777619u;
    return h ? h : 1;
}

String DiagnosticLog::duration(int64_t ms) {
    char b[24];
    if (ms < 0) ms = 0;
    if (ms < DURATION_IN_SECONDS_UNTIL_MS) snprintf(b, sizeof b, Texts::logDurationSeconds, (long long)(ms / 1000));
    else if (ms < DURATION_IN_MINUTES_UNTIL_HOURS * 3600000LL) snprintf(b, sizeof b, Texts::logDurationMinutes, (long long)(ms / 60000));
    else if (ms < DURATION_IN_HOURS_UNTIL_HOURS * 3600000LL) snprintf(b, sizeof b, Texts::logDurationHours, ms / 3600000.0);
    else snprintf(b, sizeof b, Texts::logDurationDays, ms / 86400000.0);
    return String(b);
}

void DiagnosticLog::Streak::fail(const char* category, const char* what, const char* detail) {
    if (!detail) detail = "";
    int64_t now = Uptime::ms();
    if (++failed == 1) sinceMs = now;
    // said = the start of the reason written last (utf8Copy may stop a letter early): a reason that
    // begins with it is the same one
    bool changed = said[0] ? strncmp(said, detail, strlen(said)) != 0 : detail[0] != '\0';
    if (failed == after) {
        record(category, Texts::logOperationFailing, what, detail);
    } else if (failed > after && changed && now - lastLineMs >= STREAK_CHANGE_MIN_MS) {
        record(category, Texts::logOperationStillFailing, what, (unsigned long long)failed, detail);
    } else {
        return;
    }
    lastLineMs = now;
    StringTools::utf8Copy(said, detail);
}

void DiagnosticLog::Streak::ok(const char* category, const char* what) {
    if (failed >= after)
        record(category, Texts::logOperationWorksAgainAfterFailedAttempts, what, (unsigned long long)failed, duration(Uptime::ms() - sinceMs).c_str());
    failed = 0;
    said[0] = '\0';
}

void DiagnosticLog::recordOnce(const char* key, const char* category, const char* fmt, ...) {
    static std::mutex lock;
    static uint32_t seen[RECORD_ONCE_KEYS];
    static int count = 0;
    uint32_t h = keyHash(key);
    {
        std::lock_guard<std::mutex> g(lock);
        for (int i = 0; i < count; i++) if (seen[i] == h) return;
        if (count >= RECORD_ONCE_KEYS) return;
        seen[count++] = h;
    }
    va_list ap;
    va_start(ap, fmt);
    vrecord(category, fmt, ap);
    va_end(ap);
}

void DiagnosticLog::recordLimited(const char* key, int64_t gapMs, const char* category, const char* fmt, ...) {
    struct Seen { uint32_t hash; int64_t lastMs; uint32_t held; };
    static std::mutex lock;
    static Seen seen[RECORD_LIMITED_KEYS] = {};
    uint32_t h = keyHash(key), held = 0;
    int64_t now = Uptime::ms(), since = 0;
    {
        std::lock_guard<std::mutex> g(lock);
        Seen* s = nullptr;
        for (Seen& e : seen) if (e.hash == h) { s = &e; break; }
        if (s && now - s->lastMs < gapMs) { s->held++; return; }
        if (!s) {   // a new key: the free place, else the one quiet longest
            s = &seen[0];
            for (Seen& e : seen) if (!e.hash || e.lastMs < s->lastMs) { s = &e; if (!e.hash) break; }
            *s = Seen{ h, now, 0 };
        }
        held = s->held; since = now - s->lastMs;
        s->held = 0; s->lastMs = now;
    }
    char msg[200];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof msg, fmt, ap);
    va_end(ap);
    if (held) record(category, Texts::logRepeatedLineCount, msg, (unsigned)held, duration(since).c_str());
    else record(category, "%s", msg);
}
