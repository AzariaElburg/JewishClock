#include "ServerWaits.h"
#include "WritesUnderWay.h"
#include "Config.h"
#include "DebugTime.h"
#include "DiagnosticLog.h"
#include "Display.h"
#include "FileTools.h"
#include "StringTools.h"
#include "Texts.h"
#include "Uptime.h"
#include <ArduinoJson.h>
#include <LittleFS.h>
#include <atomic>
#include <mutex>
#include <time.h>

// === TUNABLES ===  (rule: see Config.h header)
static const int     WAIT_SLOTS_COUNT = 16;   // waits kept at once: a few hosts, the feed, the mail service, two per time server
static const size_t  WAIT_KEY_MAX_BYTES = 80;   // "ntp-refused:" + a time server's name (NTP_SERVER_MAX_CHARS)
// (The longest wait taken from the file: ServerWaits.h KEPT_MAX_MS.)

namespace {
struct Wait {
    char    key[WAIT_KEY_MAX_BYTES];   // "" = free
    int64_t untilMs;                   // uptime it ends
    int64_t endUnix;                   // UTC s it ends, once the clock knows the time (0: not yet)
};
Wait                 s_waits[WAIT_SLOTS_COUNT] = {};
std::mutex           s_lock;           // any task may hold or ask; nothing else is called while it is held
std::atomic<bool>    s_dirty{false};
int64_t              s_writeWaitMs = 0;   // the main loop only: Uptime::ms() a write began waiting for a still screen

bool timeKnown() { return g_timeSyncedThisBoot.load(); }

// The wait's end by the clock's time, once it has one: a wait made unsynced gets its end now; one with an end
// ends then (the time the clock was off counted - read from the file, its uptime only began at this start).
void settle(Wait& w, int64_t now) {
    if (!w.key[0] || !timeKnown()) return;
    const int64_t unixNow = (int64_t)time(nullptr);
    if (!w.endUnix) {
        w.endUnix = unixNow + (w.untilMs - now + 999) / 1000;
        s_dirty = true;
        return;
    }
    int64_t byTime = now + (w.endUnix - unixNow) * 1000;
    if (byTime < w.untilMs) w.untilMs = byTime;
}

Wait* find(const String& key) {
    for (auto& w : s_waits) if (w.key[0] && key.equalsIgnoreCase(w.key)) return &w;
    return nullptr;
}
}  // namespace

namespace ServerWaits {

void begin() {
    File f = LittleFS.open(SERVER_WAITS_PATH, "r");
    if (!f) return;
    JsonDocument doc;
    DeserializationError e = deserializeJson(doc, f);
    f.close();
    if (e || !doc["waits"].is<JsonArray>()) { DiagnosticLog::record("Net", Texts::logServerWaitsFileUnreadable, SERVER_WAITS_PATH); return; }
    const int64_t now = Uptime::ms();
    Wait got[WAIT_SLOTS_COUNT] = {};
    int n = 0;
    for (JsonObject o : doc["waits"].as<JsonArray>()) {
        // Never assume the file holds only what this code wrote: each value checked
        const char* key = o["key"] | "";
        int64_t left = o["leftMs"] | (int64_t)0, end = o["endUnix"] | (int64_t)0;
        if (!key[0] || strlen(key) >= WAIT_KEY_MAX_BYTES || left <= 0 || n >= WAIT_SLOTS_COUNT) continue;
        Wait& w = got[n++];
        StringTools::utf8Copy(w.key, key);
        w.untilMs = now + (left < KEPT_MAX_MS ? left : KEPT_MAX_MS);
        w.endUnix = end > 0 ? end : 0;
    }
    {
        std::lock_guard<std::mutex> g(s_lock);
        for (int i = 0; i < n; i++) s_waits[i] = got[i];
    }
    for (int i = 0; i < n; i++)   // said after the lock is let go (nothing is called while it is held)
        DiagnosticLog::record("Net", Texts::logServerWaitKeptAcrossRestart, got[i].key, (long long)((got[i].untilMs - now + 999) / 1000));
}

void hold(const String& key, int64_t untilMs) {
    const int64_t now = Uptime::ms();
    if (untilMs <= now || key.length() == 0 || key.length() >= WAIT_KEY_MAX_BYTES) return;
    std::lock_guard<std::mutex> g(s_lock);
    Wait* w = find(key);
    if (w) {
        settle(*w, now);
        if (w->untilMs >= untilMs) return;   // asked to wait longer already
    } else {
        // a free slot, else one already over, else the one ending first makes room
        for (auto& c : s_waits) if (!c.key[0]) { w = &c; break; }
        if (!w) for (auto& c : s_waits) if (c.untilMs <= now) { w = &c; break; }
        if (!w) { w = &s_waits[0]; for (auto& c : s_waits) if (c.untilMs < w->untilMs) w = &c; }
        StringTools::utf8Copy(w->key, key.c_str());
    }
    w->untilMs = untilMs;
    w->endUnix = timeKnown() ? (int64_t)time(nullptr) + (untilMs - now + 999) / 1000 : 0;
    s_dirty = true;
}

int64_t untilMs(const String& key) {
    const int64_t now = Uptime::ms();
    std::lock_guard<std::mutex> g(s_lock);
    Wait* w = find(key);
    if (!w) return 0;
    settle(*w, now);
    if (w->untilMs > now) return w->untilMs;
    *w = Wait();   // over: leaves the file
    s_dirty = true;
    return 0;
}

void clear(const String& key) {
    std::lock_guard<std::mutex> g(s_lock);
    Wait* w = find(key);
    if (!w) return;
    *w = Wait();
    s_dirty = true;
}

bool writeIsWaiting() { return s_dirty; }

void service(bool now) {
    if (!s_dirty) { s_writeWaitMs = 0; return; }
    if (!s_writeWaitMs) s_writeWaitMs = Uptime::ms();
    if (!now && !DisplayManager::goodMomentToWrite(s_writeWaitMs)) return;
    WritesUnderWay::Writing writing;   // s_dirty is cleared below, before the file is written
    JsonDocument doc;
    JsonArray a = doc["waits"].to<JsonArray>();
    {
        std::lock_guard<std::mutex> g(s_lock);   // a copy taken; the flash written after it is let go
        const int64_t t = Uptime::ms();
        for (auto& w : s_waits) {
            if (!w.key[0]) continue;
            settle(w, t);
            if (w.untilMs <= t) { w = Wait(); continue; }
            JsonObject o = a.add<JsonObject>();
            o["key"] = w.key;
            o["leftMs"] = w.untilMs - t;
            o["endUnix"] = w.endUnix;
        }
        s_dirty = false;   // after settle(): what it filled in is in this copy - no second write for it
    }
    if (a.size()) FileTools::writeJsonAtomic(SERVER_WAITS_PATH, doc);   // failed: logged, written with the next change
    else if (LittleFS.exists(SERVER_WAITS_PATH)) FileTools::remove(SERVER_WAITS_PATH);
    s_writeWaitMs = 0;
}

}  // namespace ServerWaits
