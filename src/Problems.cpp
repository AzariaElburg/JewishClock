// Problems - see include/Problems.h.
#include "Problems.h"
#include "WritesUnderWay.h"
#include "Config.h"
#include "Display.h"
#include "DiagnosticLog.h"
#include "FileTools.h"
#include "DebugTime.h"
#include "StringTools.h"
#include "Texts.h"
#include "Tunables.h"
#include "Uptime.h"
#include <LittleFS.h>
#include <esp_system.h>
#if __has_include(<esp_random.h>)
#include <esp_random.h>   // esp_random() - its own header since ESP-IDF 5 (the simulators': esp_system.h)
#endif
#include <algorithm>
#include <atomic>
#include <mutex>
#include <vector>

// === TUNABLES ===
static const size_t PROBLEM_REASONS_MAX = 8;             // different reasons kept per problem; past it the one seen longest ago gives way
TUNABLE_SHARED(PROBLEM_REASONS_MAX)
static const size_t PROBLEM_REASON_MAX_BYTES = 400;      // a reason's text, whole letters (the longest of Texts.h's is ~260)

namespace Problems {
namespace {

const char* const KEYS[(int)Kind::Count] = { "feed", "install", "mail", "name", "save", "lost", "unreadable", "texts", "calendar", "light" };

struct Reason {
    String   text;
    uint64_t count = 0;
    String   last;        // local time text of its last occurrence ("" = the time wasn't known)
    uint64_t order = 0;   // the record's occurrence number of its last one (newest first in Settings)
};
struct Record {
    bool     listed = false;   // there is something to say
    bool     active = false;   // still there (a lasting problem not put right)
    bool     seen = false;
    bool     reached = false;  // was on the screen (a problem put right stays there until seen, if it had been)
    uint32_t tag = 0;          // the occurrences shown: new at each occurrence and each start (never 0)
    uint64_t count = 0;        // occurrences since the last "OK, seen"
    String   first, last, fixed;   // local time texts ("" = not known then)
    bool     putRight = false; // gone() before "OK, seen": listed with "put right at" (fixed)
    String   current;          // the latest reason
    std::vector<Reason> reasons;
};

std::mutex s_lock;
// One write at a time, from the copy to the file: "OK, seen" writes from the web task, the main loop's waiting
// changes from there - without it an older copy could reach the file last. Order: s_writeLock, then s_lock.
std::mutex s_writeLock;
Record     s_rec[(int)Kind::Count];
bool       s_loaded = false;
bool       s_closed = false;                // a factory reset: nothing written again before the restart
std::atomic<bool>    s_dirty{false};
int64_t    s_waitingSinceMs = 0;             // main loop only

// The local time now, as the log's lines have it (DebugTime.h: no lock - the modules report while holding their own,
// WiFiLock among them; NTPManager's getters take NTPLock), "" before the first sync this boot.
String nowText() {
    time_t now = debugAdjustedNow();
    if (!now) return "";
    struct tm lt;
    localtime_r(&now, &lt);
    char b[24];
    strftime(b, sizeof b, "%Y-%m-%d %H:%M", &lt);
    return b;
}

uint32_t nextTag() {
    static std::atomic<uint32_t> s_last{esp_random()};   // a random start at each start: a page from before a restart names none of now
    uint32_t t;
    do t = ++s_last; while (t == 0);
    return t;
}

String cut(const String& s) {
    char b[PROBLEM_REASON_MAX_BYTES + 1];
    StringTools::utf8Cut(b, sizeof b, s.c_str(), PROBLEM_REASON_MAX_BYTES);
    return b;
}

// One occurrence of `reason` (s_lock held). After "OK, seen" the count starts again.
void occur(Record& r, const String& reason, const String& now) {
    if (r.listed && r.seen) { r = Record(); }
    if (!r.listed) { r.listed = true; r.first = now; }
    r.seen = false;
    r.fixed = "";
    r.putRight = false;
    r.count++;
    r.last = now;
    r.current = reason;
    r.tag = nextTag();
    auto it = std::find_if(r.reasons.begin(), r.reasons.end(), [&](const Reason& x) { return x.text == reason; });
    if (it == r.reasons.end()) {
        if (r.reasons.size() >= PROBLEM_REASONS_MAX) {
            r.reasons.erase(std::min_element(r.reasons.begin(), r.reasons.end(), [](const Reason& a, const Reason& b) { return a.order < b.order; }));
        }
        r.reasons.push_back(Reason());
        it = r.reasons.end() - 1;
        it->text = reason;
    }
    it->count++;
    it->last = now;
    it->order = r.count;
    s_dirty = true;
}

void load() {   // s_lock NOT held: a file that can't be read is set aside, which reports through happened()
    File f = LittleFS.open(PROBLEMS_PATH, "r");
    if (!f) return;
    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, f);
    f.close();
    if (err || !doc["problems"].is<JsonArrayConst>()) {
        FileTools::setAside(PROBLEMS_PATH, err ? err.c_str() : "no list");
        return;
    }
    std::lock_guard<std::mutex> g(s_lock);
    for (JsonObjectConst o : doc["problems"].as<JsonArrayConst>()) {
        Kind k;
        if (!kindOf(o["which"] | "", k)) continue;   // a kind this version doesn't know (a newer one's): left out
        Record& r = s_rec[(int)k];
        r = Record();
        r.listed = true;
        r.active = o["active"] | false;
        r.seen = o["seen"] | false;
        r.reached = o["reached"] | false;
        r.count = o["count"] | (uint64_t)0;
        r.first = cut(o["first"] | "");
        r.last = cut(o["last"] | "");
        r.fixed = cut(o["fixed"] | "");
        r.putRight = o["putRight"] | false;
        r.current = cut(o["text"] | "");
        for (JsonObjectConst x : o["reasons"].as<JsonArrayConst>()) {
            if (r.reasons.size() >= PROBLEM_REASONS_MAX) break;
            Reason rs;
            rs.text = cut(x["text"] | "");
            rs.count = x["count"] | (uint64_t)0;
            rs.last = cut(x["last"] | "");
            rs.order = x["order"] | (uint64_t)0;
            if (rs.text.length()) r.reasons.push_back(rs);
        }
        r.tag = nextTag();   // a page from before the restart names another number
        if (!r.current.length() && !r.reasons.empty()) r.current = r.reasons.back().text;
        if (!r.current.length() || (r.seen && !r.active)) r = Record();   // nothing to say
    }
}

void ensureLoaded() {
    {
        std::lock_guard<std::mutex> g(s_lock);
        if (s_loaded) return;
        s_loaded = true;
    }
    load();
}

void writeNow() {   // main loop on a still screen; "OK, seen" at once (the web task)
    std::lock_guard<std::mutex> w(s_writeLock);
    WritesUnderWay::Writing writing;   // s_dirty is cleared below, before the file is written
    JsonDocument doc;
    {
        std::lock_guard<std::mutex> g(s_lock);
        if (s_closed) return;
        s_dirty = false;
        JsonArray a = doc["problems"].to<JsonArray>();
        for (int i = 0; i < (int)Kind::Count; i++) {
            const Record& r = s_rec[i];
            if (!r.listed) continue;
            JsonObject o = a.add<JsonObject>();
            o["which"] = KEYS[i];
            o["active"] = r.active; o["seen"] = r.seen; o["reached"] = r.reached; o["count"] = r.count;
            o["first"] = r.first; o["last"] = r.last; o["fixed"] = r.fixed; o["putRight"] = r.putRight; o["text"] = r.current;
            JsonArray rs = o["reasons"].to<JsonArray>();
            for (const Reason& x : r.reasons) {
                JsonObject e = rs.add<JsonObject>();
                e["text"] = x.text; e["count"] = x.count; e["last"] = x.last; e["order"] = x.order;
            }
        }
    }
    if (doc["problems"].as<JsonArrayConst>().size() == 0) {
        // not removed (logged by it): tried again later - else the old records came back at the next start
        if (LittleFS.exists(PROBLEMS_PATH) && !FileTools::remove(PROBLEMS_PATH)) s_dirty = true;
        return;
    }
    if (!FileTools::writeJsonAtomic(PROBLEMS_PATH, doc)) s_dirty = true;   // failed: logged by it; tried again later
}

}  // namespace

const char* key(Kind k) { return (int)k < (int)Kind::Count ? KEYS[(int)k] : ""; }

bool kindOf(const String& name, Kind& out) {
    for (int i = 0; i < (int)Kind::Count; i++) if (name == KEYS[i]) { out = (Kind)i; return true; }
    return false;
}

void begin() { ensureLoaded(); }

void writeWaiting() { if (s_dirty) writeNow(); }
bool writeIsWaiting() { return s_dirty; }

void loop() {
    if (!s_dirty) { s_waitingSinceMs = 0; return; }
    if (!s_waitingSinceMs) s_waitingSinceMs = Uptime::ms();
    if (!DisplayManager::goodMomentToWrite(s_waitingSinceMs)) return;
    s_waitingSinceMs = 0;
    writeNow();
}

void present(Kind k, const String& reason) {
    ensureLoaded();
    String now = nowText(), why = cut(reason);   // before the lock: nothing else is called under it
    std::lock_guard<std::mutex> g(s_lock);
    Record& r = s_rec[(int)k];
    if (r.listed && r.active && r.current == why) return;   // the same occurrence still there
    occur(r, why, now);
    r.active = true;
}

void happened(Kind k, const String& reason, bool lasting) {
    ensureLoaded();
    String now = nowText(), why = cut(reason);
    std::lock_guard<std::mutex> g(s_lock);
    Record& r = s_rec[(int)k];
    occur(r, why, now);
    if (lasting) r.active = true;
}

void gone(Kind k) {
    ensureLoaded();
    String now = nowText();
    uint64_t count = 0;
    {
        std::lock_guard<std::mutex> g(s_lock);
        Record& r = s_rec[(int)k];
        if (!r.listed || !r.active) return;
        r.active = false;
        if (r.seen) { r = Record(); s_dirty = true; return; }
        r.fixed = now;
        r.putRight = true;
        count = r.count;
        s_dirty = true;
    }
    DiagnosticLog::record("PROBLEM", Texts::logProblemPutRightNotSeenYet, key(k), (unsigned long long)count);
}

void forget(Kind k) {
    ensureLoaded();
    {
        std::lock_guard<std::mutex> g(s_lock);
        if (!s_rec[(int)k].listed) return;
        s_rec[(int)k] = Record();
        s_dirty = true;
    }
    // Written now, like "OK, seen": the person put it right (or another problem says it now). On a still screen it
    // waited, and a power cut 2 s after the update emails' address was confirmed again brought "stopped" back
    // (web_ui storage_problems after update_emails, night loop 2026-12-06)
    writeNow();
}

void carriedOver(Kind k, const String& reason, bool seenBefore, bool lasting) {
    ensureLoaded();
    String now = nowText(), why = cut(reason);
    std::lock_guard<std::mutex> g(s_lock);
    Record& r = s_rec[(int)k];
    if (r.listed || (seenBefore && !lasting)) return;
    occur(r, why, now);
    r.active = lasting;
    r.seen = seenBefore;
}

bool seen(Kind k, uint32_t tag) {
    ensureLoaded();
    uint64_t count;
    unsigned reasons;
    {
        std::lock_guard<std::mutex> g(s_lock);
        Record& r = s_rec[(int)k];
        if (!r.listed || !tag || tag != r.tag) return false;   // not the occurrences the page showed
        if (r.seen) return true;
        count = r.count;
        reasons = (unsigned)r.reasons.size();
        if (r.active) r.seen = true; else r = Record();   // put right already: nothing left to say
        s_dirty = true;
    }
    DiagnosticLog::record("PROBLEM", Texts::logProblemOkSeenInSettings, key(k), (unsigned long long)count, reasons);
    // Asked for by someone, so written now, not on a still screen (CLAUDE.md: writes the user asked for go at
    // once) - a power cut right after "OK, seen" put the problem back unseen (web_ui online_update, 2026-12-06)
    writeNow();
    return true;
}

bool onScreen(Kind k, bool wants) {
    ensureLoaded();
    std::lock_guard<std::mutex> g(s_lock);
    Record& r = s_rec[(int)k];
    if (!r.listed || r.seen) return false;
    return r.active ? wants : (wants || r.reached);
}

void shownOnScreen(Kind k) {
    ensureLoaded();
    std::lock_guard<std::mutex> g(s_lock);
    Record& r = s_rec[(int)k];
    if (r.listed && !r.seen && r.active && !r.reached) { r.reached = true; s_dirty = true; }
}

bool unseen(Kind k) {
    ensureLoaded();
    std::lock_guard<std::mutex> g(s_lock);
    return s_rec[(int)k].listed && !s_rec[(int)k].seen;
}

bool listed(Kind k) {
    ensureLoaded();
    std::lock_guard<std::mutex> g(s_lock);
    return s_rec[(int)k].listed;
}

String reason(Kind k) {
    ensureLoaded();
    std::lock_guard<std::mutex> g(s_lock);
    return s_rec[(int)k].listed ? s_rec[(int)k].current : String();
}

void toJson(JsonArray out) {
    ensureLoaded();
    std::lock_guard<std::mutex> g(s_lock);
    for (int i = 0; i < (int)Kind::Count; i++) {
        const Record& r = s_rec[i];
        if (!r.listed) continue;
        JsonObject o = out.add<JsonObject>();
        o["which"] = KEYS[i];
        o["tag"] = r.tag;
        o["seen"] = r.seen;
        o["active"] = r.active;
        o["count"] = r.count;
        o["first"] = r.first;
        o["last"] = r.last;
        o["fixed"] = r.fixed;
        o["putRight"] = r.putRight;
        o["text"] = r.current;
        std::vector<const Reason*> by;
        for (const Reason& x : r.reasons) by.push_back(&x);
        std::sort(by.begin(), by.end(), [](const Reason* a, const Reason* b) { return a->order > b->order; });   // newest first
        JsonArray rs = o["reasons"].to<JsonArray>();
        for (const Reason* x : by) { JsonObject e = rs.add<JsonObject>(); e["text"] = x->text; e["count"] = x->count; e["last"] = x->last; }
    }
}

void forgetAll() {
    // A write already under way finishes first (s_writeLock, same order as writeNow()): written after the
    // reset removed the file, it brought the old records back (2026-12-11, a code review).
    std::lock_guard<std::mutex> w(s_writeLock);
    std::lock_guard<std::mutex> g(s_lock);
    for (Record& r : s_rec) r = Record();
    s_loaded = true;
    s_closed = true;
    s_dirty = false;
}

}  // namespace Problems
