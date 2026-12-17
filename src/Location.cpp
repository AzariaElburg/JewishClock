#include "Location.h"
#include <ArduinoJson.h>
#include <LittleFS.h>
#include <atomic>
#include <cerrno>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include "Storage.h"
#include "Calendar.h"
#include "WiFiManager.h"
#include "NTPManager.h"
#include "StringTools.h"
#include "DiagnosticLog.h"
#include "LogLevel.h"
#include "Texts.h"
#include "NetHealth.h"

namespace Location {

static int s_activeSlot = -1;              // the network whose place is active (-1: none yet this boot)
// A place chosen in the page, waiting for loop() (queuePlace() runs on the
// web server's task). One at a time; the mutex covers the copy.
static SemaphoreHandle_t s_queueMutex = nullptr;
// One waiting place per network (2026-12-11, a code review: one for all - a second network's choice before
// loop() took the first overwrote it). Under s_queueMutex.
static Place s_queued[WIFI_NETWORKS];
static uint32_t s_queuedMask = 0;
static std::atomic<uint32_t> s_forgetMask{0};   // bit i: forget network i's place
static std::atomic<uint32_t> s_userSets[WIFI_NETWORKS];   // userSets(): places the user set or confirmed

uint32_t userSets(int slot) { return slot >= 0 && slot < WIFI_NETWORKS ? s_userSets[slot].load() : 0; }

void forgetPlace(int slot) { if (slot >= 0 && slot < WIFI_NETWORKS) s_forgetMask |= (1u << slot); }

bool isIsrael(const Place& p) {
    return strcmp(p.country, "Israel") == 0 || strcmp(p.tzid, "Asia/Jerusalem") == 0;
}

// "" = no rule: the place's clock runs on its fixed offset, without summer time (ruleFor()) - said in
// the log once per zone (2026-12-02: silent until then, an hour off half the year). Israel: its
// built-in rule, never the table's (not said).
String posixFor(const char* tzid) {
    if (!tzid || !*tzid) return "";
    File f = LittleFS.open(FS_TZ_TABLE, "r");
    if (!f) {
        DiagnosticLog::recordOnce(Texts::logTimeZoneTableTitle, "Location", "the time zone table %s could not be opened (errno %d) - places abroad "
                                  "get a fixed offset, no summer time", FS_TZ_TABLE, errno);
        return "";
    }
    String want = String(tzid) + "\t";
    while (f.available()) {
        String line = f.readStringUntil('\n');
        if (line.startsWith(want)) { f.close(); line.trim(); return line.substring(want.length()); }
    }
    f.close();
    if (strcmp(tzid, "Asia/Jerusalem") != 0)
        DiagnosticLog::recordOnce((String(Texts::logTimeZoneTitle) + tzid).c_str(), "Location", "time zone \"%s\" is not in %s (it has no fixed rule, "
                                  "or the table is old) - a fixed offset, no summer time", tzid, FS_TZ_TABLE);
    return "";
}

// The rule the clock's time runs on for place p: Israel's built-in one (the
// table can't express "Friday before the last Sunday"), the table's, or -
// for a zone not in the table - its fixed offset (no summer time).
static void ruleFor(const Place& p, char* out, size_t n) {
    if (isIsrael(p)) { StringTools::utf8Cut(out, n, DEFAULT_TZ_POSIX, n - 1); return; }
    if (p.tzPOSIX[0]) { StringTools::utf8Cut(out, n, p.tzPOSIX, n - 1); return; }
    int w = -p.offsetSec, a = abs(w), h = a / 3600, m = (a % 3600) / 60;   // POSIX offsets are west-positive
    int e = p.offsetSec, ea = abs(e);
    snprintf(out, n, "<%c%02d%02d>%s%d%s", e < 0 ? '-' : '+', ea / 3600, (ea % 3600) / 60, w < 0 ? "-" : "", h,
             m ? (String(":") + (m < 10 ? "0" : "") + String(m)).c_str() : "");
}

// Makes place `slot` the active one. Saves and re-downloads the calendar only
// when something actually changed (normally: never, on a reconnect). True =
// changed (and saved). byUser false: the clock's own doing - saved when the
// screen stands still (Storage::saveConfigSoon()).
static bool activate(AppConfig& cfg, int slot, bool byUser) {
    const Place& p = cfg.places[slot];
    // Always update the country pool - s_countryPool starts "" each boot, so this
    // runs even when the city/timezone are already correct (the most common restart case).
    NTPManager::setCountryPool(p.countryCode);
    char rule[sizeof(cfg.tzPOSIX)];
    ruleFor(p, rule, sizeof(rule));
    bool moved = strcmp(cfg.locationCity, p.city) || strcmp(cfg.locationCountry, p.country) ||
                 cfg.latitude != p.lat || cfg.longitude != p.lon || strcmp(cfg.tzid, p.tzid);
    bool newRule = strcmp(cfg.tzPOSIX, rule) != 0;
    if (!moved && !newRule) return false;
    {
        SettingsLock::Guard g;
        StringTools::utf8Copy(cfg.locationCity, p.city);
        StringTools::utf8Copy(cfg.locationCountry, p.country);
        cfg.latitude = p.lat;
        cfg.longitude = p.lon;
        StringTools::utf8Copy(cfg.tzid, p.tzid);
        StringTools::utf8Copy(cfg.tzPOSIX, rule);
        cfg.inIsrael = isIsrael(p);
    }
    if (newRule) NTPManager::setTimezone(cfg.tzPOSIX);
    if (byUser) Storage::saveConfig(cfg); else Storage::saveConfigSoon();
    if (moved) Calendar::forceRefresh();   // another place: other times, maybe other holidays
    DiagnosticLog::record("Location", Texts::logNetworkPlaceSet, slot + 1, p.city, p.country, p.tzid, cfg.tzPOSIX);
    return true;
}

bool applyLookup(AppConfig& cfg, int slot, const String& payload, uint32_t asked, String* why) {
    String unused;
    String& w = why ? *why : unused;
    if (slot < 0 || slot >= WIFI_NETWORKS) { w = Texts::answerNoSuchNetworkLowercase; return false; }
    if (s_userSets[slot] != asked) {   // set or confirmed by the user while it was looked up: theirs stays
        DiagnosticLog::record("Location", Texts::logNetworkLookupCameAfterPlaceWasSetPlaceKept, slot + 1);
        return true;
    }
    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, payload);
    if (err) { w = NetHealth::describeAnswer((String(Texts::answerNotReadable) + err.c_str()).c_str(), payload); return false; }
    if (!doc["status"].is<const char*>()) {   // not ip-api's answer at all (2026-12-06: said 'the service said "?"')
        w = NetHealth::describeAnswer(Texts::answerNoStatusInAnswer, payload);
        return false;
    }
    if (doc["status"] != "success") {   // ip-api: {"status":"fail","message":"private range" | "reserved range" | ...}
        w = String(Texts::logServiceSaid) + doc["status"].as<const char*>() + "\": " + (doc["message"] | Texts::logNoMessageFromService);
        return false;
    }
    Place p = {};
    p.set = true;
    p.confirmed = false;
    StringTools::utf8Copy(p.city,        doc["city"]        | "");
    StringTools::utf8Copy(p.country,     doc["country"]     | "");
    StringTools::utf8Copy(p.countryCode, doc["countryCode"] | "");
    for (char* c = p.countryCode; *c; c++) *c = StringTools::asciiToLower(*c);
    StringTools::utf8Copy(p.tzid,        doc["timezone"]    | "");
    p.lat = doc["lat"] | 0.0f;
    p.lon = doc["lon"] | 0.0f;
    p.offsetSec = doc["offset"] | 0;
    StringTools::utf8Copy(p.tzPOSIX, posixFor(p.tzid).c_str());
    if (!p.city[0] || !p.tzid[0]) { w = NetHealth::describeAnswer(Texts::answerNoCityOrTimeZoneInIt, payload); return false; }
    if (!doc["lat"].is<float>() || !doc["lon"].is<float>() || !coordinatesValid(p.lat, p.lon)) {
        w = NetHealth::describeAnswer(Texts::answerNoPlaceOnEarthInIt, payload); return false;
    }
    { SettingsLock::Guard g; cfg.places[slot] = p; }
    DiagnosticLog::record("Location", Texts::logPlaceLookedUpForNetwork, slot + 1, p.city, p.country, p.tzid);
    if (slot != s_activeSlot || !activate(cfg, slot, false)) Storage::saveConfigSoon();   // one save (see loop())
    return true;
}

bool queuePlace(int slot, const Place& in, String& error) {
    if (slot < 0 || slot >= WIFI_NETWORKS) { error = Texts::answerNoSuchNetwork; return false; }
    if (!in.city[0] || !in.tzid[0] || !coordinatesValid(in.lat, in.lon)) { error = Texts::answerIncompletePlace; return false; }
    Place p = in;
    p.set = true;
    p.confirmed = true;
    StringTools::utf8Copy(p.tzPOSIX, posixFor(p.tzid).c_str());
    if (!s_queueMutex) s_queueMutex = xSemaphoreCreateMutex();
    xSemaphoreTake(s_queueMutex, portMAX_DELAY);
    s_queued[slot] = p;
    s_queuedMask |= 1u << slot;
    s_userSets[slot]++;   // a lookup asked before this no longer counts (applyLookup)
    xSemaphoreGive(s_queueMutex);
    return true;
}

// ── Place search ──
enum class Search { Idle, Waiting, Running, Done, Error };
static SemaphoreHandle_t s_searchMutex = xSemaphoreCreateMutex();
static Search s_search = Search::Idle;
static String s_searchQuery, s_searchResults = "[]";
static String s_searchFailed;   // the page's words for a failed search, with its reason (2026-12-06: it said only "failed")
// Which search an answer belongs to (2026-12-13, the proxy audit: a search asked while another ran got the first
// one's results, and never started - a place picked from the wrong list). Numbered from 1; the state and results
// are those of s_searchAsk; an answer for an older one is dropped and the newer one starts.
static uint32_t s_searchAsk = 0;       // the newest search asked
static uint32_t s_searchRunning = 0;   // the one the running request is for

uint32_t requestSearch(const String& query) {
    xSemaphoreTake(s_searchMutex, portMAX_DELAY);
    s_searchQuery = query;
    s_searchResults = "[]";
    s_searchFailed = "";
    s_search = Search::Waiting;
    const uint32_t ask = ++s_searchAsk;
    xSemaphoreGive(s_searchMutex);
    return ask;
}

String searchStatus() {
    static const char* names[] = { "idle", "waiting", "waiting", "done", "error" };
    xSemaphoreTake(s_searchMutex, portMAX_DELAY);
    JsonDocument t;
    t.set(s_searchFailed);
    String text;
    serializeJson(t, text);   // a JSON string, escaped
    String out = String("{\"ask\":") + s_searchAsk + ",\"state\":\"" + names[(int)s_search] + "\",\"results\":" + s_searchResults + ",\"text\":" + text + "}";
    xSemaphoreGive(s_searchMutex);
    return out;
}

bool searchToStart(String& query) {
    xSemaphoreTake(s_searchMutex, portMAX_DELAY);
    bool waiting = s_search == Search::Waiting;
    if (waiting) { query = s_searchQuery; s_searchRunning = s_searchAsk; }
    xSemaphoreGive(s_searchMutex);
    return waiting;
}

void searchStarted() {
    xSemaphoreTake(s_searchMutex, portMAX_DELAY);
    if (s_search == Search::Waiting && s_searchRunning == s_searchAsk) s_search = Search::Running;   // not a newer one asked since
    xSemaphoreGive(s_searchMutex);
}

String searchUrl(const String& query) {
    String q;
    bool hebrew = false;
    for (size_t i = 0; i < query.length(); i++) {   // URL-encode (UTF-8 bytes as %XX)
        uint8_t c = query[i];
        if (c == 0xD7) hebrew = true;               // the lead byte of every Hebrew letter (U+05C0..U+05FF)
        if (StringTools::asciiAlnum((char)c) || c == '-' || c == '.' || c == '_') q += (char)c;
        else { char b[4]; snprintf(b, sizeof(b), "%%%02X", c); q += b; }
    }
    // The service finds a name only in the language it is asked in: "תל אביב" with language=en
    // found nothing - a city typed in Hebrew was always "Not found" (2026-11-18). Hebrew: asked in
    // Hebrew (the names come back in Hebrew).
    return String("https://geocoding-api.open-meteo.com/v1/search?count=8&language=") + (hebrew ? "he" : "en") +
           "&format=json&name=" + q;
}

// The service's answer -> a short list for the page: name, region, country,
// coordinates, zone.
// why: on a failure, why (a failed request's comes in already: the download task's).
bool searchDone(int httpCode, const String& payload, String* why) {
    String list = "[]";
    bool ok = false;
    if (httpCode == 200) {
        JsonDocument in;
        DeserializationError err = deserializeJson(in, payload);
        if (err && why) *why = NetHealth::describeAnswer((String(Texts::answerNotReadable) + err.c_str()).c_str(), payload);
        if (!err) {
            JsonDocument out;
            JsonArray arr = out.to<JsonArray>();
            for (JsonObject r : in["results"].as<JsonArray>()) {
                JsonObject o = arr.add<JsonObject>();
                o["name"] = r["name"]; o["region"] = r["admin1"]; o["country"] = r["country"];
                o["lat"] = r["latitude"]; o["lon"] = r["longitude"]; o["tzid"] = r["timezone"];
            }
            list = "";
            serializeJson(out, list);
            ok = true;
        }
    }
    String failed = ok ? String() : Texts::fill(Texts::answerPlaceSearchFailedTryAgain, why && why->length() ? why->c_str() : String(httpCode).c_str());
    xSemaphoreTake(s_searchMutex, portMAX_DELAY);
    if (s_searchRunning != s_searchAsk) {   // a newer search was asked meanwhile: not its answer - it starts next
        xSemaphoreGive(s_searchMutex);
        return ok;
    }
    s_searchResults = list;
    s_searchFailed = failed;
    s_search = ok ? Search::Done : Search::Error;
    xSemaphoreGive(s_searchMutex);
    return ok;
}

void loop(AppConfig& cfg) {
    uint32_t forget = s_forgetMask.exchange(0);
    if (forget) {
        for (int i = 0; i < WIFI_NETWORKS; i++) {
            if (!(forget & (1u << i)) || !cfg.places[i].set) continue;
            { SettingsLock::Guard g; memset(&cfg.places[i], 0, sizeof(Place)); }
            if (i == s_activeSlot) s_activeSlot = -1;   // re-decided when (re)joined
            DiagnosticLog::record("Location", Texts::logNetworkPlaceForgottenNetworkChanged, i + 1);
        }
        Storage::saveConfig(cfg);
    }

    uint32_t mask = 0;
    Place queued[WIFI_NETWORKS];
    if (s_queueMutex) {
        xSemaphoreTake(s_queueMutex, portMAX_DELAY);
        mask = s_queuedMask;
        s_queuedMask = 0;
        for (int i = 0; i < WIFI_NETWORKS; i++) if (mask & (1u << i)) queued[i] = s_queued[i];
        xSemaphoreGive(s_queueMutex);
    }
    for (int q = 0; q < WIFI_NETWORKS; q++) {
        if (!(mask & (1u << q))) continue;
        const LocalCustoms::City* customsBefore = q == s_activeSlot ? localCustoms(cfg) : nullptr;
        { SettingsLock::Guard g; cfg.places[q] = queued[q]; }   // not inside the queue's lock: one lock at a time
        DiagnosticLog::record("Location", Texts::logNetworkPlaceSetTo, q + 1, cfg.places[q].city, cfg.places[q].country, cfg.places[q].tzid);
        // One save: activate() saves when the active place changes (a flash
        // write pauses the screen - once is enough).
        if (q != s_activeSlot || !activate(cfg, q, true)) {
            Storage::saveConfig(cfg);
            // taken as the same place, but its customs differ (a city's edge): the calendar asked again
            if (q == s_activeSlot && localCustoms(cfg) != customsBefore) Calendar::forceRefresh();
        }
    }

    // Keep the place while disconnected; act when a network is joined.
    int slot = WiFiManager::connectedSlot();
    if (slot < 0 || slot == s_activeSlot) return;
    s_activeSlot = slot;
    if (cfg.places[slot].set) activate(cfg, slot, false);
    else Calendar::requestLookup(slot);
}

const LocalCustoms::City* localCustoms(const AppConfig& cfg) {
    if (s_activeSlot < 0 || s_activeSlot >= WIFI_NETWORKS) return nullptr;   // no network's place active
    // set, approved or only looked up alike (the user, 2026-12-12: "a clock's location is where it is, and according
    // to it it displays things - all things")
    return LocalCustoms::cityOf(cfg.places[s_activeSlot]);
}

} // namespace Location
