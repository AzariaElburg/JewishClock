// =============================================================================
// WebUI.cpp
// JewishClock - Async web server: REST API + static file serving.
//
// All endpoints are available in BOTH STA mode and AP setup mode, because
// the same AsyncWebServer instance handles requests regardless of Wi-Fi mode.
// This means backup restore works in AP mode: upload a backup to restore
// Wi-Fi credentials + settings without typing anything.
// =============================================================================

#include "FileTools.h"
#include "WebUI.h"
#include "LoginPage.h"
#include "Uptime.h"
#include <mutex>
#include "DateRules.h"
#include "OnlineUpdate.h"
#include "Problems.h"
#include "UpdateMail.h"
#include "UpdateKeyState.h"
#include "Tunables.h"
#include <algorithm>
#include <vector>
#include "Config.h"
#include "Version.h"
#include "VersionRule.h"
#include "Storage.h"
#include "Display.h"
#include "JewishDateEngine.h"
#include "OnScreenElement.h"
#include "Calendar.h"
#include "GeolocationService.h"
#include "NTPManager.h"
#include "WiFiManager.h"
#include <esp_timer.h>
#include <esp_system.h>   // esp_random (startId)
#include "Location.h"
#include "MessageAggregator.h"
#include "StringTools.h"
#include "AmbientLight.h"
#include "BrightnessManager.h"
#include "DiagnosticLog.h"
#include "FlashStats.h"
#include "HealthRecord.h"
#include "LogLevel.h"
#include "EventsLock.h"
#include "Updater.h"
#include "ImageLibrary.h"
#include "Texts.h"
#include "Restart.h"
#include <esp_heap_caps.h>
#include <map>

#include <ESPAsyncWebServer.h>
#include <ESPmDNS.h>
#include <LittleFS.h>
#include <ArduinoJson.h>
#include <Update.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <atomic>
#include "mdns.h"  // ESP-IDF direct access for removeService


// === TUNABLES ===  (rule: see Config.h header)
static const size_t  RESPONSE_RESERVE_BYTES = 2048;   // room reserved for a built answer text
static const size_t  PICTURE_NAME_LIMIT_BYTES = 32;    // a picture's name is at most this long
static const int     SLOW_FLASH_OPERATIONS_LISTED_COUNT = 32;   // the slowest flash operations listed in the status
static const float   MISSING_COORDINATE_MARKER_DEGREES = 999.0f;   // a place's latitude/longitude not given
static const int64_t MDNS_RECHECK_DELAY_MS = 500;      // the name service is looked at again after this
static const uint32_t RESTART_PAUSE_MS = 200;          // a short pause so the answer leaves before the restart
static const int64_t BACKUP_FILES_CLEANUP_GAP_MS = 60 * 1000;   // a sent backup's file is looked for this often until gone

// A refused request's log line (WebUI::refuse): the first of a route and code, then at most one per
// this long, saying how many were not written (a page polling without a login, a scanner).
static const int64_t REFUSAL_LOG_GAP_MS = 10LL * 60 * 1000;

// mDNS tiered upkeep - see the Tier 1 / Tier 2 blocks in WebUI::loop().
static const int64_t MDNS_REFRESH_MS        = 20UL * 60UL * 1000UL;  // Tier 1 keep-alive
static const int64_t MDNS_STALE_GRACE_MS    = 6UL * 60UL * 1000UL;
static const int64_t MDNS_STALE_MS          = MDNS_REFRESH_MS + MDNS_STALE_GRACE_MS; // Tier 1 presumed failed -> Tier 2
static const int64_t MDNS_WATCHDOG_CHECK_MS = 60UL * 1000UL;         // Tier 2 health check
static const uint8_t       MDNS_FORCE_RETRY_ATTEMPTS = 3;                  // see g_mdnsInitAttempts
static const int64_t MDNS_RESTART_PAUSE_MS  = 250;                   // MDNS.end() -> begin(), see performMdnsInit()

// The recycle bin keeps the last this many deleted events (oldest dropped).
static const int MAX_DELETED_EVENTS = 200;
static_assert(MAX_DELETED_EVENTS <= MAX_EVENTS, "the recycle bin may not hold more than the event list");

// Diagnostic heartbeat line in the DiagnosticLog.
static const int64_t HEARTBEAT_LOG_MS = 30UL * 60UL * 1000UL;

// Weak-signal episodes - see that block in WebUI::loop().
static const int           WIFI_RSSI_WEAK_DBM      = -85;
static const int           WIFI_RSSI_RECOVERED_DBM = -80;
static const int64_t WIFI_RSSI_SAMPLE_MS     = 5000;
TUNABLE_SHARED(WIFI_RSSI_WEAK_DBM) TUNABLE_SHARED(WIFI_RSSI_RECOVERED_DBM) TUNABLE_SHARED(WIFI_RSSI_SAMPLE_MS)
static_assert(WIFI_RSSI_RECOVERED_DBM > WIFI_RSSI_WEAK_DBM, "recovered must be a stronger signal than weak - else an episode never ends");

// /api/status's own serial summary line, at most this often.
static const int64_t STATUS_LOG_INTERVAL_MS = 60UL * 1000UL;

// Dev helper: re-read the front end's build time this often.
static const int64_t FE_BUILD_TIME_REFRESH_MS = 60UL * 1000UL;

// Delay between a handler's reply and the restart it requested, so the
// reply is actually sent first (see scheduleRestart()).
static const uint32_t RESTART_AFTER_REPLY_MS = 1500;

// Before a restart the clock makes (a factory reset, a restart asked for): requests under way finish and their
// answers leave first - a save that waited for the reset's turn answers "not saved, being reset" instead of
// silence (2026-12-12, the user: every save gets its answer). At most this long, then the restart goes on.
static const int64_t ANSWERS_LEAVE_MAX_MS = 10000;

// Settings changes apply immediately (in RAM) but are written to flash only
// once nothing has changed for this long - see markConfigChanged().
static const uint32_t CONFIG_SAVE_QUIET_MS = 2000;
TUNABLE_SHARED(CONFIG_SAVE_QUIET_MS)

// Free-PSRAM limits for adding events (the real operational limit - see
// MAX_EVENTS in Config.h). PSRAM is shared with everything else on the
// device, so something unrelated eating into it should throttle new events
// just as much as events themselves would. Round, conservative numbers, not
// derived from a measurement - revisit if they turn out to bite in practice.
static const float EVENTS_PSRAM_WARN_PCT   = 20.0f;  // new events still accepted, but flagged
static const float EVENTS_PSRAM_REFUSE_PCT = 10.0f;  // new events rejected outright

// Largest picture file accepted at all - a sanity limit only; what really
// decides is the free space (ImageLibrary::hasRoomFor()). The page makes a
// still picture as tall as the window, 3:4 (73x97 now, ~14 KB) - at most
// the screen's height (the assert: a taller screen must not start refusing them).
static constexpr size_t IMAGE_MAX_BYTES = 64 * 1024;
static_assert(IMAGE_MAX_BYTES >= (size_t)(TFT_HEIGHT * 3 / 4) * TFT_HEIGHT * 2 + 66, "IMAGE_MAX_BYTES below the largest event picture");
// All replacements for the clock's own pictures together (they may be short
// animations - 2-4 of them; the user, 2026-10-21) - at least one full-screen still.
static constexpr size_t CUSTOM_IMAGES_MAX_BYTES = 800 * 1024;
static_assert(CUSTOM_IMAGES_MAX_BYTES >= (size_t)TFT_WIDTH * TFT_HEIGHT * 2 + 66, "CUSTOM_IMAGES_MAX_BYTES below one full-screen icon");


// ─── Static State ─────────────────────────────────────────────────────────────

AsyncWebServer *WebUI::g_server = nullptr;
static AppConfig *g_cfg = nullptr;

// A number drawn once per start (never 0), in /api/status and /api/limits: the
// pages know the clock restarted by a DIFFERENT number - not by the uptime going
// down or by a request failing (proxies: a busy clock fails requests too).
static uint32_t startId()
{
    static const uint32_t id = esp_random() | 1u;
    return id;
}
static EventList *g_events = nullptr;
static bool g_serverStarted = false;
static String g_feBuildTime = "Unknown";

// Restart requested by a handler, performed by loop() on the main task. A
// handler that called delay()+ESP.restart() itself blocked the AsyncTCP task
// that sends its queued reply, so the client never got the response and the
// Settings page reported "could not reach the device" even though the
// restore/forget had worked. 0 = nothing pending.
static std::atomic<int64_t>  g_restartAtMs{0};   // Uptime::ms()
static std::atomic<const char*> g_restartWhy{Texts::logRestartReasonAsked};   // one of Texts.h's why* (the RESTART line)
// An older version installed with "erase": everything of the clock's own erased (Wi-Fi kept) right before
// that restart, by the main loop - Storage::factoryReset() is main loop only (2026-12-11, a code review:
// it ran in the upload's request handler, on the web server's task).
static std::atomic<bool> g_eraseBeforeRestart{false};
static void scheduleRestart(int64_t afterMs, const char* why) {
    g_restartWhy = why;
    g_restartAtMs = Uptime::ms() + afterMs;   // never 0 (0 = nothing pending)
}

// Settings page changes are "live": each one is applied to g_cfg at once,
// but writing config.json on every change would mean dozens of flash writes
// per slider drag. So a change only marks the config dirty; loop() writes it
// once there's been CONFIG_SAVE_QUIET_MS of quiet, and anything that needs
// the file current (a restart, a backup download) flushes first. Cost: a
// power cut within those 2 s loses the last change.
static std::atomic<bool>     g_cfgDirty{false};
static std::atomic<int64_t>  g_cfgChangedAtMs{0};   // Uptime::ms()
static std::atomic<uint32_t> g_cfgChangesPending{0};
// Names of the settings changed since the last write, for the log line.
// Written on the AsyncTCP task, read+cleared on the main loop -> spinlock.
static char        g_cfgChangedKeys[120] = "";
static portMUX_TYPE g_cfgKeysMux = portMUX_INITIALIZER_UNLOCKED;
static void markConfigChanged(JsonObjectConst changed) {
    portENTER_CRITICAL(&g_cfgKeysMux);
    for (JsonPairConst kv : changed) {
        const char* k = kv.key().c_str();
        if (strstr(g_cfgChangedKeys, k)) continue;   // close enough for a log line
        size_t len = strlen(g_cfgChangedKeys);
        snprintf(g_cfgChangedKeys + len, sizeof(g_cfgChangedKeys) - len, "%s%s", len ? ", " : "", k);
    }
    portEXIT_CRITICAL(&g_cfgKeysMux);
    g_cfgChangedAtMs = Uptime::ms();
    g_cfgChangesPending++;
    g_cfgDirty = true;   // last: a concurrent flush that already started re-marks nothing it hasn't seen
}
// One flush at a time, whole length (2026-12-16, loops 7/9/33: a backup asked while the quiet-period save was writing
// found nothing dirty, returned at once and read the OLD config.json - the backup lacked the last change). A caller
// that finds a save under way now waits for it to be on flash: "flushConfigSave() returned" = the file is current.
// Taken before the settings' own save turn (Storage::saveConfig) - never the other way round.
static std::mutex g_cfgFlushLock;
static void flushConfigSave(const char* why) {
    std::lock_guard<std::mutex> flushing(g_cfgFlushLock);
    WritesUnderWay::Writing writing;   // g_cfgDirty is cleared here, before Storage writes the file
    if (!g_cfgDirty.exchange(false)) return;
    uint32_t n = g_cfgChangesPending.exchange(0);
    char keys[sizeof(g_cfgChangedKeys)];
    portENTER_CRITICAL(&g_cfgKeysMux);
    StringTools::utf8Copy(keys, g_cfgChangedKeys);
    g_cfgChangedKeys[0] = 0;
    portEXIT_CRITICAL(&g_cfgKeysMux);
    // Failed: the reason is logged, and Storage tries again until it works (Settings says so meanwhile)
    if (Storage::saveConfig(*g_cfg)) DiagnosticLog::record("CONFIG", Texts::logSavedChanges, keys, (unsigned)n, why);
}
// Restart.h runs this before any restart: page changes still waiting for their quiet moment are saved
void WebUI::writeWaiting() { flushConfigSave(Texts::logRestartReasonBeforeRestart); }
bool WebUI::writeIsWaiting() { return g_cfgDirty; }

// mDNS Lifecycle State
static bool g_mdnsRunning = false;
static int64_t g_lastMdnsAliveAt = 0;   // Timestamp of last confirmed activity
static int64_t g_lastTier1Refresh = 0;  // Last lightweight keep-alive
static int64_t g_lastMdnsHealthCheckMs = 0; // Last Tier 2 mDNS health check (every MDNS_WATCHDOG_CHECK_MS) - not the ESP task watchdog
static int64_t g_lastTier2At = 0;       // Timestamp of last full restart

// Deferred mDNS (re)init request - see startServer()'s comment and the
// "Reconnect-triggered fast path" block in loop(). 0 = nothing pending.
static int64_t g_mdnsRecheckAtMs = 0;
static String        g_pendingMdnsHost;
// performMdnsInit() stopped mDNS; MDNS.begin() is due at this time (0 = not).
static int64_t g_mdnsBeginAtMs = 0;
static String        g_mdnsBeginHost;

// How many times performMdnsInit() has actually run this boot. Used to force
// a real reinit on the first few attempts even when g_mdnsRunning claims
// true - MDNS.begin() can report success while not actually answering real
// network queries (see scheduleMdnsRecheck()'s comment), and this is the
// only way found so far to self-heal that without trusting a flag that's
// been observed to lie. Capped retries, not unconditional every time, so
// this can't reintroduce the original reconnect-storm thrashing under
// sustained poor signal once mDNS has had a genuine chance to settle
// (MDNS_FORCE_RETRY_ATTEMPTS).
static uint8_t g_mdnsInitAttempts = 0;

// ── Read-only diagnostic counters (networking-reliability investigation) ────
static uint32_t g_diagMdnsTier2FromServer   = 0; // performMdnsInit() calls from the reconnect fast path
static uint32_t g_diagMdnsTier2FromWatchdog = 0; // performMdnsInit() calls from the 60s Tier 2 health check (name kept: matches the /api JSON key)

// ─── mDNS Tiered Strategy ─────────────────────────────────────────────────────

/**
 * Tier 2 — Full recovery. Emergency-only path.
 * Tears down and rebuilds the entire mDNS daemon.
 * Only called on initial startup or when the Tier 2 health check confirms the daemon is dead.
 * NOT called during routine maintenance — doing so causes goodbye packet broadcast,
 * heap fragmentation, and a downtime window on every cycle.
 */
static void performMdnsInit(const char* mdnsHost) {
    CLOCK_LOGF("WebUI", Texts::logMdnsDiagInitEnter,
              mdnsHost, WiFi.localIP().toString().c_str(), WiFi.softAPIP().toString().c_str(),
              (int)WiFi.getMode(), g_mdnsInitAttempts + 1);
    if (WiFi.localIP() == IPAddress(0,0,0,0)) {
        CLOCK_LOGF("WebUI", Texts::logMdnsDiagSkippingInitWifiAddressZero);
        return;
    }
    if (g_mdnsInitAttempts < 255) g_mdnsInitAttempts++;
    MDNS.end();
    g_mdnsRunning = false;
    // The pause before begin() (stack stabilization) is waited out by loop(),
    // not here: a delay() here froze the screen ~310 ms on every connect
    // (2026-10-25, "SLOW STEP: WebUI::loop").
    g_mdnsBeginHost = mdnsHost;
    g_mdnsBeginAtMs = Uptime::ms() + MDNS_RESTART_PAUSE_MS;   // never 0 (0 = none)
}

// The second half of performMdnsInit(), MDNS_RESTART_PAUSE_MS later.
static void finishMdnsInit() {
    const char* mdnsHost = g_mdnsBeginHost.c_str();
    if (WiFi.localIP() == IPAddress(0,0,0,0)) return;   // the watchdog tries again
    if (MDNS.begin(mdnsHost)) {
        // Explicitly set the instance name to ensure discovery across all OS types
        MDNS.setInstanceName(mdnsHost);
        MDNS.addService("http", "tcp", 80);
        g_mdnsRunning = true;
        g_lastMdnsAliveAt = Uptime::ms();
        g_lastTier2At = Uptime::ms();
        CLOCK_LOG("WebUI", "[MdnsDiag] MDNS.begin() OK -> http://%s.local (IP: %s)",
                  mdnsHost, WiFi.localIP().toString().c_str());
        DiagnosticLog::record("MDNS", Texts::logMdnsReinitOk, mdnsHost, g_mdnsInitAttempts);
    } else {
        g_mdnsRunning = false;
        CLOCK_LOGF("WebUI", Texts::logMdnsDiagBeginFailed);
        DiagnosticLog::record("MDNS", Texts::logMdnsReinitFailed, mdnsHost,
                              g_mdnsInitAttempts, WiFi.localIP().toString().c_str(), WiFi.softAPIP().toString().c_str(),
                              (int)WiFi.getMode(), (unsigned)ESP.getFreeHeap());
    }
}

/**
 * Tier 1 — Lightweight keep-alive.
 * Updates a TXT record to force a gratuitous mDNS announcement. 
 * This refreshes network caches WITHOUT tearing down the daemon or tasks.
 */
static void refreshMdnsServices() {
    if (!g_mdnsRunning) {
        return;
    }
    DiagnosticLog::record("MDNS", Texts::logMdnsTierOneRefreshFired);

    // Tier 1: Update the "refresh" TXT record.
    // This replaces the existing value for the key "refresh" (it does not add new ones).
    // The update forces a gratuitous mDNS announcement to the network.
    MDNS.addServiceTxt("http", "tcp", "refresh", String((unsigned long)Uptime::ms()).c_str());   // only has to change (low 32 bits) //
    // Update the alive timestamp so Tier 2 knows the system called the daemon.
    g_lastMdnsAliveAt = Uptime::ms();
}

// ─── Helpers ──────────────────────────────────────────────────────────────────

// A page file as stored: plain, or gzipped (utils/web_files.py - the
// library's send() serves "<path>.gz" when "<path>" is missing). "" = neither.
static String webFilePath(const char* path)
{
    if (LittleFS.exists(path)) return path;
    String gz = String(path) + ".gz";
    return LittleFS.exists(gz) ? gz : String();
}

// Sends a page file. Gzipped: with an ETag (the gzip's CRC, as the library
// makes it), and an unchanged file answered 304 without a body. Not the
// library's send(LittleFS, path) for that: its 304 queued the headers
// without sending them - they left only at the network's next flush, 40-580
// ms later, slower than sending the whole file (measured 2026-11-04). The
// ETag is read once per file and kept until the files change: uploadfs
// restarts the clock, an update calls webFilesChanged() (2026-11-10).
static std::atomic<uint32_t> s_webFilesGen{0};
void WebUI::webFilesChanged() { s_webFilesGen++; }
static void sendWebFile(AsyncWebServerRequest* req, const char* path, const char* contentType)
{
    // An update is putting new page files in place this moment (well under a second).
    if (Updater::movingWebFiles()) {
        AsyncWebServerResponse* r = req->beginResponse(503, "text/plain", Texts::answerClockUpdatingPagesReloadInAMoment);
        WebUI::logRefusal(req, 503, Texts::answerPageFilesBeingReplacedByUpdate);
        r->addHeader("Retry-After", "2");
        req->send(r);
        return;
    }
    struct Known { String gz, etag; };
    static std::map<String, Known> known;   // handlers all run on the one web task
    static uint32_t knownGen = 0;
    if (knownGen != s_webFilesGen) { known.clear(); knownGen = s_webFilesGen; }
    auto it = known.find(path);
    if (it == known.end()) {
        Known k;
        String gz = String(path) + ".gz";
        if (!LittleFS.exists(path) && LittleFS.exists(gz)) {
            File f = LittleFS.open(gz, "r");
            uint32_t crc = 0;
            if (f && f.size() > 8 && f.seek(f.size() - 8) && f.read((uint8_t*)&crc, 4) == 4) {
                char etag[12];
                snprintf(etag, sizeof(etag), "\"%08X\"", (unsigned)crc);
                k.gz = gz; k.etag = etag;
            }
            if (f) f.close();
        }
        it = known.emplace(path, k).first;
    }
    const Known& k = it->second;
    if (!k.gz.length()) { req->send(LittleFS, path, contentType); return; }   // plain (or missing: 404)
    AsyncWebServerResponse* r;
    if (req->hasHeader("If-None-Match") && req->getHeader("If-None-Match")->value() == k.etag) {
        r = req->beginResponse(304, contentType, (const uint8_t*)"", 0);   // sent at once, unlike send(304)
    } else {
        r = req->beginResponse(LittleFS, k.gz, contentType);
        r->addHeader("Content-Encoding", "gzip");
    }
    r->addHeader("ETag", k.etag);
    r->addHeader("Cache-Control", "no-cache");
    req->send(r);
}

static void refreshFeBuildTime()
{
    String page = webFilePath("/index.html");
    if (page.length())
    {
        File f = LittleFS.open(page, "r");
        if (f) {
            time_t t = f.getLastWrite();
            f.close();
            if (t > 0) {
                struct tm ltm;
                gmtime_r(&t, &ltm);
                char buf[32];
                strftime(buf, sizeof(buf), "%Y-%m-%d %H:%M:%S", &ltm);
                g_feBuildTime = String(buf);
            }
        }
    } else {
        CLOCK_LOG("WebUI", "ERROR: /index.html is MISSING from the file system!");
    }
}

// Counts JSON API responses sent (not a raw TCP/socket count - lwIP's actual
// connection list is in a private header not meant for application code).
// This is a simple, safe proxy for API request volume: divide by uptime to
// see the actual rate the device is being polled at, to sanity-check client-
// side polling intervals against what the device is really seeing.
static uint32_t g_jsonResponsesSent = 0;

void WebUI::sendJson(AsyncWebServerRequest *req, const JsonDocument &doc)
{
    // Members lost to a failed allocation: refused, never sent as if whole (2026-12-11, a code review)
    if (doc.overflowed()) { WebUI::refuse(req, 500, Texts::answerRanOutOfMemoryPuttingAnswerTogether); return; }
    String out;
    out.reserve(RESPONSE_RESERVE_BYTES);
    serializeJson(doc, out);
    // Explicit charset - without it, some HTTP clients (confirmed:
    // PowerShell 5.1's Invoke-RestMethod, used by Data/tools/Import-Events.ps1)
    // fall back to a non-UTF-8 default when decoding the response body,
    // silently corrupting any Hebrew text in it before it ever reaches the
    // JSON parser - found via a real event ending up with jMonth="Unknown"
    // after round-tripping through /api/calendar/convert.
    // This send() overload builds an AsyncBasicResponse, which unconditionally
    // adds "Connection: close" (library default, WebResponses.cpp) - every
    // JSON response here forces the client to open a fresh TCP connection
    // for its next request instead of reusing this one. Not fixed now: only
    // matters when something fires many requests back-to-back (the one
    // confirmed case, fetchHebrewOnlyAges()'s N+1 pattern, is gone as of
    // this comment - see /api/events/list). Revisit if a future feature
    // reintroduces a request burst and connection reuse would meaningfully
    // help.
    req->send(200, "application/json; charset=utf-8", out);
    g_jsonResponsesSent++;
}

uint32_t WebUI::getJsonResponsesSent() { return g_jsonResponsesSent; }

// Normalizes a client-provided event type to the exact lowercase value the
// Settings page's dropdown uses (see Data/index.html's #ev-type) - a type
// that drifted in from an older file, a hand-edited import, or a direct API
// call bypassing the UI's closed dropdown would otherwise silently desync
// from what that <select> can actually show (it'd save fine, then display
// as blank every time that event is opened to edit again). Anything
// unrecognized becomes "", which every reader of this field already
// defaults to "birthday" for - same behavior as a type that was never set.
// The event types and each one's default icon - here only: the page gets
// them from /api/limits ("eventTypes"; 2026-11-07, it kept a copy). The
// last one is what an unknown type shows. The icon matters server-side too:
// an Excel import never carries one (deliberately no icon column there:
// Excel can't preview the icons, so asking for one blind pushes a decision
// nobody is equipped to make). It can be changed in the event's dialog.
// The types and their icons: Storage::eventTypes().

// True for "" or whitespace-only - an event with no real name shows up on
// the clock as a reminder for nobody.
static bool isBlankName(const char* s)
{
    for (; s && *s; s++) {
        if (!StringTools::asciiSpace(*s)) return false;
    }
    return true;
}


// Every problem of a list of events (Storage::eventProblems), each with its
// place in the list - for /api/events/import (refused, all or nothing) and
// /api/events/check (the page asks before it imports: its Excel rows).
static void eventListProblems(JsonArrayConst arr, int count, JsonArray problems, String& blankRows)
{
    // More events than the clock holds: said, on the first one that doesn't fit - never cut
    // silently (2026-11-20, found by resilience events_many: 5001 imported as "saved", 5000 kept).
    if ((int)arr.size() > MAX_EVENTS) {
        JsonObject o = problems.add<JsonObject>();
        o["index"] = MAX_EVENTS;
        o["text"] = Texts::fill(Texts::answerEventsTooManyForClock, String(MAX_EVENTS), String((int)arr.size()));
        o["field"] = ""; o["detail"] = "";
    }
    for (int i = 0; i < count; i++) {
        const char* nm = arr[i]["name"] | "";
        if (isBlankName(nm)) blankRows += (blankRows.length() ? ", " : "") + String(i + 1);
        std::vector<Storage::TextNote> found;
        Storage::eventProblems(arr[i].as<JsonObjectConst>(), i + 1, Storage::TextMode::Change, found);
        for (const auto& n : found) {
            JsonObject o = problems.add<JsonObject>();
            o["index"] = i; o["text"] = n.text; o["field"] = n.field; o["detail"] = n.detail;
        }
    }
}

// Shared by the single-event upsert and bulk-import handlers below, so the
// JSON field mapping only exists once. Does not touch `id` - callers decide
// that separately, since the two differ on where an id comes from.
static PersonalEvent parseEventFields(JsonObject in)
{
    PersonalEvent ev;
    Storage::eventFromJson(in, ev, Storage::EventJson::Page);   // its texts were checked first (Storage::eventProblems)
    ev.id[0] = '\0';   // the callers decide the id
    return ev;
}

// If both calendars are flagged on but one side's actual date fields were
// never given, computes them from the other side - which must carry a
// year, since without one there's no single day to compute (a Gregorian
// month/day's Hebrew equivalent drifts every year; there's no "perpetual"
// Both). Runs BEFORE validateHebrewGregorianCombination() so there's
// something concrete for it to check; a "Both" row that's genuinely
// hand-filled on both sides (however inconsistently) is left untouched for
// that function to validate as usual. Shared by the single-event upsert
// and bulk-import handlers - this is also what the settings page's Excel upload's
// "Both, only one side filled in" rows rely on, rather than computing the
// missing side itself over HTTP.
//
// "Empty" is judged from day alone, not month: the Web UI's month fields
// are <select> dropdowns, which always have *some* option selected even
// when that calendar was never checked/intended (confirmed live - the
// Hebrew month shows a leftover value while its checkbox sits unchecked),
// so a zero month proves nothing. The day field is a plain input that the
// UI reliably clears to empty whenever that side isn't in use (both for a
// new event and when editing one with that side unchecked) - that's the
// only field worth trusting as a real "nothing here" signal.
static void autoFillMissingCalendarSide(PersonalEvent& ev)
{
    if (!ev.hasGregorian || !ev.hasJewish) return;

    bool gEmpty = (ev.gDay == 0);
    bool hEmpty = (ev.jDay == 0);

    if (gEmpty && !hEmpty && ev.jYear > 0) {
        // Gregorian side missing; Hebrew side given, with a year - compute Gregorian from it.
        HebrewDate h = { ev.jYear, ev.jMonth, ev.jDay };
        GregorianDate g = JewishDateEngine::calculateGregorian(h);
        ev.gYear = g.year; ev.gMonth = g.month; ev.gDay = g.day;
    } else if (hEmpty && !gEmpty && ev.gYear > 0) {
        // Hebrew side missing; Gregorian side given, with a year - compute Hebrew from it.
        GregorianDate g = { ev.gYear, ev.gMonth, ev.gDay, ev.afterSunset };
        HebrewDate h = JewishDateEngine::calculateHebrew(g);
        ev.jYear = h.year; ev.jMonth = h.month; ev.jDay = h.day;
    }
}

static bool validateHebrewGregorianCombination(PersonalEvent &ev, String &err)
{
    if (!ev.hasGregorian || !ev.hasJewish) return true;

    GregorianDate g = { ev.gYear, ev.gMonth, ev.gDay, ev.afterSunset };
    HebrewDate h    = { ev.jYear, ev.jMonth, ev.jDay };
    // The messages name both dates as typed and what the other one really is,
    // so a flagged Excel row can be fixed (the user, 2026-11-07).
    const String gTyped = String(ev.gDay) + "/" + String(ev.gMonth) + (ev.gYear > 0 ? "/" + String(ev.gYear) : String(""));
    const String hTyped = JewishDateEngine::formatHebrewDate(h, ev.jYear > 0);
    auto matched = [&](bool as) {
        if (as != ev.afterSunset) {
            ev.afterSunset = as;
            CLOCK_LOGF("WebUI", Texts::logEventAfterSunsetSetSoDatesMatch, ev.name, as ? "true" : "false");
        }
        return true;
    };

    // One year only: that side fixes the day exactly (as the event dialog checks).
    if (ev.gYear > 0 && ev.jYear <= 0) {
        for (bool as : { ev.afterSunset, !ev.afterSunset }) {
            HebrewDate x = JewishDateEngine::calculateHebrew({ ev.gYear, ev.gMonth, ev.gDay, as });
            if (x.month == ev.jMonth && x.day == ev.jDay) return matched(as);
        }
        HebrewDate x = JewishDateEngine::calculateHebrew(g);
        err = Texts::fill(Texts::answerDateMismatchGregorianVersusHebrew, gTyped + (ev.afterSunset ? Texts::answerAfterSunsetSuffix : ""),
                          JewishDateEngine::formatHebrewDate(x, true), hTyped);
        return false;
    }
    if (ev.jYear > 0 && ev.gYear <= 0) {
        GregorianDate x = JewishDateEngine::calculateGregorian(h);
        for (bool as : { ev.afterSunset, !ev.afterSunset })
            for (int y = x.year - 1; y <= x.year + 1; y++) {
                HebrewDate back = JewishDateEngine::calculateHebrew({ y, ev.gMonth, ev.gDay, as });
                if (back.year == ev.jYear && back.month == ev.jMonth && back.day == ev.jDay) return matched(as);
            }
        err = Texts::fill(Texts::answerDateMismatchHebrewVersusGregorian, hTyped, String(x.day) + "/" + String(x.month) + "/" + String(x.year), gTyped);
        return false;
    }

    if (!JewishDateEngine::isValidCombination(g, h, err)) {
        // Legacy Recovery: Check if toggling 'afterSunset' fixes the mismatch.
        GregorianDate altG = g;
        altG.isAfterSunset = !g.isAfterSunset;
        String dummyErr;
        if (JewishDateEngine::isValidCombination(altG, h, dummyErr)) {
            ev.afterSunset = altG.isAfterSunset;
            CLOCK_LOGF("WebUI", Texts::logRecoveredEventByTogglingAfterSunset,
                      ev.name, ev.afterSunset ? "TRUE" : "FALSE");
            return true;
        }

        if (ev.gYear <= 0 && ev.jYear <= 0) {
            // No year: the 19-year check found no year where the two meet
            // (e.g. January and Nisan).
            err = Texts::fill(Texts::answerDateMismatchNeverSameDay, gTyped, hTyped);
            return false;
        }
        HebrewDate expected = JewishDateEngine::calculateHebrew(g);
        err = Texts::fill(Texts::answerDateMismatchGregorianVersusHebrew, gTyped + (ev.afterSunset ? Texts::answerAfterSunsetSuffix : ""),
                          JewishDateEngine::formatHebrewDate(expected, true), hTyped);
        return false;
    }
    return true;
}

// Room on the flash for `path` to be saved again, checked when asked (the user, 2026-11-18: check
// first, then save - "storage full" instead of "Saved"): its size in 4 KB blocks plus one spare
// (the save writes a whole temp copy first - FileTools.h). True = refused, the answer sent. The
// save itself may come seconds later (settings are written in a batch, on a still screen); the
// pictures' reserve and the log's cap leave nothing else that fills the flash meanwhile.
static bool refusedForRoom(AsyncWebServerRequest* req, const char* path, const char* path2 = nullptr) {
    size_t need = 0;
    for (const char* p : { path, path2 }) {
        if (!p) continue;
        size_t now = 0;
        File f = LittleFS.open(p, "r");
        if (f) { now = f.size(); f.close(); }
        need += ((now + 4095) / 4096 + 1) * 4096;
    }
    size_t free = Storage::freeBytes();
    if (free >= need) return false;
    DiagnosticLog::record("Storage", Texts::logSaveRefusedBeforeItBeganNotEnoughRoom, (unsigned)need, (unsigned)free);
    WebUI::refuse(req, 507, Texts::answerNotSavedStorageFull);
    return true;
}

// A save someone waits on that failed (2026-12-02, the user: the reason as found, never a guessed
// "storage full"): "Not saved: <why>" - FileTools' words for what went wrong.
void WebUI::logRefusal(AsyncWebServerRequest* req, int code, const String& why) {
    char key[80];
    snprintf(key, sizeof key, Texts::logWebRequestRefusalCodeAndRoute, code, req->url().c_str());
    String type = req->contentType();
    DiagnosticLog::recordLimited(key, REFUSAL_LOG_GAP_MS, "WEB", Texts::logWebRequestRefused, code, req->methodToString(), req->url().c_str(),
                                 req->client()->remoteIP().toString().c_str(), why.c_str(), (unsigned)req->contentLength(),
                                 type.length() ? type.c_str() : Texts::logRefusalNoType);
}

void WebUI::refuse(AsyncWebServerRequest* req, int code, const String& why, const char* type) {
    logRefusal(req, code, why);
    req->send(code, type, why);
}

static void sendNotSaved(AsyncWebServerRequest* req, const String& why) {
    WebUI::refuse(req, 500, Texts::fill(Texts::answerNotSavedBecause, why));
}
// Storage::changeAndSave() for a request: true = saved, else the answer sent.
static bool changeAndSave(AsyncWebServerRequest* req, const std::function<void(AppConfig&)>& change) {
    String failed = Storage::changeAndSave(*g_cfg, change);
    if (failed.length()) WebUI::refuse(req, 500, failed);
    return !failed.length();
}

static bool getBody(AsyncWebServerRequest *req, String &out)
{
    if (req->hasParam("body", true))
    {
        out = req->getParam("body", true)->value();
        return true;
    }
    return false;
}

// ─── Uploads: each its own state (2026-12-04) ────────────────────────────────
// The picture and icon uploads kept one file, one checksum and one temp file in statics: two uploads at
// once (two phones) had their pieces mixed into one file - a wrong or broken picture, no error. Each now
// has a slot of its own, found by its request; every piece and the end run on the web server's one task,
// so no lock. A slot whose upload stopped halfway (no end ever comes) is taken back after UPLOAD_STALE_MS.
static const int     UPLOAD_SLOTS = 4;
static const int64_t UPLOAD_STALE_MS = 60 * 1000;
static const char*   UPLOAD_BUSY = Texts::answerSeveralUploadsAtOnceTryAgain;
struct UploadSlot {
    AsyncWebServerRequest* req = nullptr;
    File file;
    uint32_t crc = 0;
    String refused, name, tmp;
    int64_t lastMs = 0;
};
class Uploads {
public:
    explicit Uploads(const char* tmpBase) : base_(tmpBase) {}
    // The first piece: a slot for this request (nullptr: all taken - the end says so).
    UploadSlot* start(AsyncWebServerRequest* req) {
        int64_t now = Uptime::ms();
        UploadSlot* pick = nullptr;
        for (int i = 0; i < UPLOAD_SLOTS && !pick; i++)
            if (slots_[i].req == req || !slots_[i].req || now - slots_[i].lastMs > UPLOAD_STALE_MS) pick = &slots_[i];
        if (!pick) return nullptr;
        clear(*pick);
        pick->req = req;
        pick->lastMs = now;
        pick->tmp = String(base_) + "-" + String((int)(pick - slots_)) + ".tmp";
        return pick;
    }
    UploadSlot* find(AsyncWebServerRequest* req) {
        for (auto& s : slots_) if (s.req == req) { s.lastMs = Uptime::ms(); return &s; }
        return nullptr;
    }
    void finish(UploadSlot* s) { if (s) clear(*s); }
    // A request at its end without a slot: every slot busy with another upload, or no file came with it.
    const char* noSlotWhy() const {
        int64_t now = Uptime::ms();
        for (const auto& s : slots_) if (!s.req || now - s.lastMs > UPLOAD_STALE_MS) return Texts::answerNoPictureWasSent;
        return UPLOAD_BUSY;
    }
private:
    static void clear(UploadSlot& s) {
        if (s.file) s.file.close();
        if (s.tmp.length() && LittleFS.exists(s.tmp)) FileTools::remove(s.tmp);   // gone already once put in place
        s = UploadSlot();
    }
    const char* base_;
    UploadSlot slots_[UPLOAD_SLOTS];
};
// An upload's temp file, unless already refused. Not opened: refused with that - it read "not a picture the
// clock can show" (2026-12-11, a code review); the refusal logs it.
static void openUploadFile(UploadSlot& up) {
    if (up.refused.length()) return;
    up.file = LittleFS.open(up.tmp, "w");
    if (!up.file) up.refused = Texts::answerClockCouldNotStoreThePicture;
}
// ─── Event pictures (ImageLibrary.h) ─────────────────────────────────────────

static Uploads s_imageUploads(FS_IMAGE_UPLOAD_TMP_BASE);

// What a picture file is, if the screen can show it: a 16-bit BMP whose
// frames (biXPelsPerMeter, as Display.cpp reads it) fit the screen.
struct ImageInfo { int width = 0, height = 0, frames = 1, frameMs = 0; size_t bytes = 0; };
static bool readImageInfo(const char* path, ImageInfo& info) {
    File f = LittleFS.open(path, "r");
    if (!f) return false;
    uint8_t h[46];
    bool ok = f.read(h, sizeof(h)) == sizeof(h) && h[0] == 'B' && h[1] == 'M';
    info.bytes = f.size();
    f.close();
    if (!ok) return false;
    int32_t w, ht, xPels, yPels; uint16_t bpp;
    memcpy(&w, h + 18, 4); memcpy(&ht, h + 22, 4); memcpy(&bpp, h + 28, 2);
    memcpy(&xPels, h + 38, 4); memcpy(&yPels, h + 42, 4);
    int frames = bmpFrameCount(w, ht, xPels);
    info.width = w / frames; info.height = ht; info.frames = frames;
    info.frameMs = (frames > 1 && inRange(PICTURE_FRAME_MS_RANGE, yPels)) ? yPels : 0;
    return bpp == 16 && w > 0 && info.width <= TFT_WIDTH && ht > 0 && ht <= TFT_HEIGHT &&
           info.bytes >= (size_t)w * ht * 2;
}

// ─── Replacements for the clock's own pictures (FS_CUSTOM_DIR, Config.h) ─────

static Uploads s_customUploads(FS_CUSTOM_UPLOAD_TMP_BASE);

// A name of one of the clock's own pictures ("Candles" for /IMG/Candles.bmp).
static bool isBuiltinName(const String& name) {
    if (!name.length() || name.length() > PICTURE_NAME_LIMIT_BYTES) return false;
    for (size_t i = 0; i < name.length(); i++) if (!StringTools::asciiAlnum(name[i])) return false;
    String path = String("/IMG/") + name + ".bmp";
    DisplayManager::ImageFile inMemory;   // asked first: no flash read (see imageResponse())
    return DisplayManager::imageFile(path.c_str(), inMemory) || LittleFS.exists(path);
}

// A picture file for download: from the screen's memory when it has it
// (DisplayManager::imageFile() - the same bytes, but no flash read, which
// would pause the screen), else from flash. nullptr if there's no such file.
// ?fromFile=1 forces flash - only to compare the two (displayHitches in
// /api/status), nothing in the page uses it.
static AsyncWebServerResponse* imageResponse(AsyncWebServerRequest* req, const String& path) {
    auto file = std::make_shared<DisplayManager::ImageFile>();
    if (!req->hasParam("fromFile") && DisplayManager::imageFile(path.c_str(), *file)) {
        return req->beginResponse("image/bmp", file->size,
            [file](uint8_t* buf, size_t maxLen, size_t index) -> size_t { return file->read(buf, maxLen, index); });
    }
    if (!LittleFS.exists(path)) return nullptr;
    return req->beginResponse(LittleFS, path, "image/bmp");
}

// The backup answer files of earlier backups (/api/backup), but `keep`: removed unless one is still being sent
// (that one is removed next time) - nothing waited for. An older version's single file too.
// True = none left but `keep`.
// Held while a backup's file is written and its answer opens it, and by the main loop's cleanup
// (WebUI::loop, try only): the cleanup never removes a file whose answer hasn't opened it yet.
static std::mutex s_backupFilesLock;
static std::atomic<bool> s_backupFilesLeft{true};   // true at start: a file from before the restart is removed too
static bool removeOldBackupFiles(const String& keep) {
    bool allGone = true;
    std::vector<String> old;
    const String prefix = String(FS_BACKUP_TMP_BASE) + "-";
    File root = LittleFS.open("/");
    for (File f = root.openNextFile(); f; f = root.openNextFile()) {
        String p = f.path();
        f.close();
        if (p.startsWith(prefix) && p != keep) old.push_back(p);
    }
    root.close();
    old.push_back(FS_BACKUP_TMP_BASE ".json");
    for (const String& p : old) allGone &= FileTools::removeIfUnused(p.c_str());
    return allGone;
}

// Bytes all replacements take now, leaving out `except` (the one being replaced).
static size_t customImagesBytes(const char* except) {
    size_t sum = 0;
    File dir = LittleFS.open(FS_CUSTOM_DIR);
    if (!dir || !dir.isDirectory()) return 0;
    for (File f = dir.openNextFile(); f; f = dir.openNextFile()) {
        String n = f.name();
        if (!except || n != String(except) + ".bmp") sum += f.size();
        f.close();
    }
    dir.close();
    return sum;
}

// Pictures no event uses any more (e.g. after deleting the last event that
// showed it). Not after an Excel import: its Undo puts back events whose
// pictures must still be there - the next restart cleans up instead.
// Under the save turn, not EventsLock: it reads the list and the recycle bin and removes files - nothing
// changes either meanwhile, and the screen doesn't wait for the flash (EventsLock.h SaveTurn).
static void removeUnusedImages() {
    EventsLock::SaveTurn turn;
    ImageLibrary::removeUnused(*g_events);
}

// ── Changing the event list (2026-12-05) ─────────────────────────────────────
// The one way the web routes change g_events and its files. Under the save turn (one change at a time,
// in order, for its whole length - EventsLock.h SaveTurn): a copy of the list is changed, its files are
// written, and only then is the copy swapped in, EventsLock held for the swap alone. Until then every
// route wrote events.json holding EventsLock - the screen's next round and the calendar waited for the
// flash (up to 1.3 s seen in test runs) - and changed the live list first, putting it back if the save
// failed. Now the live list never holds what its file doesn't, and a failed save has nothing to undo.
//   fromLive: start from a copy of the live list (an import starts empty and brings its own).
//   change(list): changes the copy; false = nothing to save (it has noted its own answer).
//   save(list, why): writes the files; false = nothing saved (it puts back any file it wrote).
enum class EventsChange { Saved, Unchanged, NotSaved, NoMemory, Resetting };

template <class Change, class Save>
static EventsChange changeEvents(bool fromLive, Change change, Save save, String& why) {
    EventsLock::SaveTurn turn;
    if (EventsLock::closed()) return EventsChange::Resetting;
    EventList next;
    try {
        if (fromLive) next = *g_events;   // read without EventsLock: only the turn's holder changes it
        if (!change(next)) return EventsChange::Unchanged;
    } catch (const std::bad_alloc&) {
        return EventsChange::NoMemory;    // the live list untouched
    }
    if (!save(next, why)) return EventsChange::NotSaved;
    {
        EventsLock::Guard guard;
        g_events->swap(next);             // instant: the lists trade their storage
    }
    return EventsChange::Saved;           // the old list is freed here, no lock held
}

static bool saveEventsFile(const EventList& list, String& why) {
    return Storage::saveEvents(list, FS_EVENTS_PATH, &why);
}

// The answer for a change that didn't save (Unchanged: the route answers itself). noMemoryCode: what the
// route answered for a full PSRAM before (507, or 400 for upsert - the page tells them apart by text).
static void answerEventsNotChanged(AsyncWebServerRequest* req, EventsChange r, const String& why, int noMemoryCode) {
    if (r == EventsChange::NotSaved) sendNotSaved(req, why);
    else if (r == EventsChange::NoMemory) WebUI::refuse(req, noMemoryCode, Texts::answerNotSavedExtraMemoryRanOut);
    else if (r == EventsChange::Resetting) WebUI::refuse(req, 503, Texts::answerEventsNotSavedClockBeingReset);
}

// ESPAsyncWebServer's own ON_STA_FILTER (WebServer.cpp) checks that THIS
// request's destination IP exactly equals WiFi.localIP() (the STA IP) -
// true only for traffic arriving on the STA interface, false for anything
// arriving via the synchronized AP (WiFiManager::startAP(), 192.168.4.1),
// even once STA is connected. Every route below was filtered with that
// before the synchronized AP existed - its whole purpose is reaching the
// full app without the home network, so AP-arriving traffic needs the same
// access STA traffic gets, not none at all. Without this fix "/" itself
// rejects AP traffic, onNotFound redirects right back to "/", and the
// browser sees an infinite redirect loop (confirmed live 2026-10-15).
// Checking WiFi.status() instead of the specific interface preserves the
// original behavior during pure AP-only setup mode (WiFiManager::
// startAPPortal(), before Wi-Fi has ever been configured) - STA is never
// WL_CONNECTED there either way, so these routes still return nothing
// until setup completes, exactly as before.
// The synchronized AP counts on its own too (2026-11-06): it stays up when
// the home network goes away (router off, password changed), and at the
// parents' it is the only way to the page - with only WiFi.status() checked,
// every route redirected to "/" and "/" to itself (found on the simulator:
// all networks gone -> the page unreachable until the router came back).
// Setup mode's own AP is not the synchronized one: there this stays false.
static bool ON_STA_OR_SYNCED_AP_FILTER(AsyncWebServerRequest *req) {
    return WiFi.status() == WL_CONNECTED || WiFiManager::syncedApUp();
}

// The few routes a restore from the setup page needs (factory-new clock, no
// Wi-Fi known yet: only its setup access point, which has a password - the
// same trust as setting the Wi-Fi there). Everything else stays closed in
// setup mode, as above.
static bool ON_ANY_INCL_SETUP_FILTER(AsyncWebServerRequest *req) { return true; }

// Factory reset asked for (POST /api/factory-reset): done by loop() on the
// main task, after the reply has gone out.
static std::atomic<bool> g_factoryResetRequested{false};

// ─── Every route (Access.h) ──────────────────────────────────────────────────

// Request handlers running now (any task): a restart the clock makes waits for them - letAnswersLeave(), below
static std::atomic<int> g_handlersRunning{0};
static std::atomic<uint64_t> g_requestsHandled{0};   // WebUI::requestsHandled(): route()'s wrapper counts every one
uint64_t WebUI::requestsHandled() { return g_requestsHandled.load(); }
struct HandlerRunning {
    HandlerRunning() { g_handlersRunning++; }
    ~HandlerRunning() { g_handlersRunning--; }
};

// Main loop, just before a restart it makes: every request under way finished, then a moment for their answers to
// leave (ANSWERS_LEAVE_MAX_MS at most - a restart is never held up for good)
static void letAnswersLeave() {
    const int64_t until = Uptime::ms() + ANSWERS_LEAVE_MAX_MS;
    while (g_handlersRunning > 0 && Uptime::ms() < until) delay(10);
    if (g_handlersRunning > 0) DiagnosticLog::record("Web", Texts::logRestartRequestsStillRunning, (int)g_handlersRunning, (long long)ANSWERS_LEAVE_MAX_MS);
    delay(RESTART_PAUSE_MS);
}

AsyncCallbackWebHandler& WebUI::route(Access::Need need, const char* uri, WebRequestMethodComposite method,
                                      ArRequestHandlerFunction onRequest, ArUploadHandlerFunction onUpload,
                                      ArBodyHandlerFunction onBody) {
    AsyncWebServer* srv = getAsyncServer();
    ArRequestHandlerFunction gated = [need, onRequest](AsyncWebServerRequest* req) {
        HandlerRunning running;
        g_requestsHandled++;
        if (!Access::allowed(req, need)) { Access::refuse(req, need); return; }
        onRequest(req);
    };
    if (!onUpload && !onBody) return srv->on(uri, method, gated);   // ROUTE_ITSELF
    ArUploadHandlerFunction up = nullptr;
    ArBodyHandlerFunction body = nullptr;
    if (onUpload)   // checked for every piece: before the handler, the library hands the pieces over as they come
        up = [need, onUpload](AsyncWebServerRequest* req, String fn, size_t index, uint8_t* data, size_t len, bool final) {
            if (Access::allowed(req, need)) onUpload(req, fn, index, data, len, final);
        };
    if (onBody)
        body = [need, onBody](AsyncWebServerRequest* req, uint8_t* data, size_t len, size_t index, size_t total) {
            if (Access::allowed(req, need)) onBody(req, data, len, index, total);
        };
    return srv->on(uri, method, gated, up, body);   // ROUTE_ITSELF
}

void WebUI::notFound(ArRequestHandlerFunction fn) {
    getAsyncServer()->onNotFound([fn](AsyncWebServerRequest* req) {   // ROUTE_ITSELF
        HandlerRunning running;
        if (!Access::allowed(req, Access::Need::Page)) { Access::refuse(req, Access::Need::Page); return; }
        fn(req);
    });
}

// ─── begin() ─────────────────────────────────────────────────────────────────

void WebUI::begin(AppConfig &cfg, EventList &events)
{
    g_cfg = &cfg;
    g_events = &events;

    static bool initialized = false;
    if (initialized) return;

    refreshFeBuildTime();

    g_server = getAsyncServer();

    // ── Static files ──────────────────────────────────────────────────────────

    route(Access::Need::Page, "/", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        CLOCK_LOGF("WebUI", Texts::logDebugRequestForRootPageFromAddress, req->client()->remoteIP().toString().c_str());

        if (!NTPManager::isSynced() && Calendar::todayCopy().hYear == 0) {
            String loadingHtml = "<html><head><meta http-equiv='refresh' content='3'></head><body style='background:#000;color:#fff;text-align:center;padding-top:100px;font-family:sans-serif;'>";
            loadingHtml += "<h1>" + Texts::fill(Texts::answerClockInitializing, StringTools::formatProjectName(g_cfg->projectName)) + "</h1><p>" +
                           Texts::answerClockSynchronizingTimeAndCalendarWait + "</p></body></html>";
            req->send(200, "text/html", loadingHtml);
            return;
        }

        // No template callback: PROJECT_NAME/BE_BUILD/FE_BUILD used to be
        // substituted here on every request via a %TOKEN% scan - removed in
        // favor of the client reading them from /api/status (projectNameText,
        // beBuild, feBuild), which it already polls. Lets index.html serve as
        // a genuinely static file again - no more %%-escaping CSS/JS percent
        // signs to survive the scanner (see CLAUDE.md, now removed there too).
        sendWebFile(req, "/index.html", "text/html");
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    route(Access::Need::Page, "/update.html", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
                     if (webFilePath("/update.html").length()) sendWebFile(req, "/update.html", "text/html");
                     else req->send(200, "text/html", Updater::EMERGENCY_UPDATE_PAGE);
                 }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    route(Access::Need::Page, "/sortable.min.js", HTTP_GET, [](AsyncWebServerRequest *req)
                 { sendWebFile(req, "/sortable.min.js", "application/javascript"); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // Third-party licenses (utils/make_licenses.py) - streamed from the file, ~100 KB.
    route(Access::Need::Page, "/licenses.txt", HTTP_GET, [](AsyncWebServerRequest *req)
                 { sendWebFile(req, "/licenses.txt", "text/plain; charset=utf-8"); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // The start guide (English + Hebrew, printable) and the full manual - in
    // every update package, so they match the version (2026-11-04).
    route(Access::Need::Page, "/start.html", HTTP_GET, [](AsyncWebServerRequest *req)
                 { sendWebFile(req, "/start.html", "text/html"); }).setFilter(ON_ANY_INCL_SETUP_FILTER);
    route(Access::Need::Page, "/manual.html", HTTP_GET, [](AsyncWebServerRequest *req)
                 { sendWebFile(req, "/manual.html", "text/html"); }).setFilter(ON_ANY_INCL_SETUP_FILTER);
    route(Access::Need::Page, "/whats_new.html", HTTP_GET, [](AsyncWebServerRequest *req)
                 { sendWebFile(req, "/whats_new.html", "text/html"); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // The page in restore-only view (it checks its own address): "Restore
    // from backup" on the setup page links here - a factory-new clock, put
    // back in one step from an Excel backup (settings incl. Wi-Fi, events,
    // pictures). Reachable in setup mode.
    route(Access::Need::Page, "/restore", HTTP_GET, [](AsyncWebServerRequest *req)
                 { sendWebFile(req, "/index.html", "text/html"); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // ── /api/factory-reset (POST) ─────────────────────────────────────────────
    // Everything of the clock's own goes (Storage::factoryReset()), then it
    // restarts into setup mode. Done by loop() after this reply.
    route(Access::Need::Screen, "/api/factory-reset", HTTP_POST, [](AsyncWebServerRequest *req)
                 {
        DiagnosticLog::record("FACTORY", Texts::logFactoryResetRequestedFromPage);
        g_factoryResetRequested = true;
        req->send(200, "text/plain", Texts::answerResettingClockRestartsAsNew); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/status ───────────────────────────────────────────────────────────

    route(Access::Need::Page, "/api/status", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        JsonDocument doc;
        doc["firmware"]   = FIRMWARE_VERSION;
        doc["ssid"]       = WiFi.SSID();
        doc["rssi"]       = WiFi.RSSI();
        doc["ip"]         = WiFi.localIP().toString();
        doc["synced"]     = NTPManager::isSynced();
        doc["use24Hour"]  = g_cfg->use24Hour;
        doc["beBuild"]    = StringTools::getBuildTimestamp();
        doc["feBuild"]    = g_feBuildTime;
        // Also in /api/config, but that's only fetched once on page load -
        // this one is polled every second, so a rename (saveName() posts to
        // /api/config directly, without re-fetching it) still shows up in
        // the page's title/header within a second instead of needing a
        // manual reload.
        doc["projectNameText"] = StringTools::formatProjectName(g_cfg->projectName);
        // The clock's own Wi-Fi's name (WiFiManager: the AP is named projectName)
        // - the pages tell the user to choose it again after a restart.
        doc["apSsid"] = WiFiManager::ownWifiName();   // what the radio broadcasts now - not the setting (2026-11-20: it said the
                                                      // clock's name while the radio still said "...-Setup")
        doc["ntpRoundTripMs"] = NTPManager::lastRoundTripMs();   // the clock's time is right within half of it
        doc["ntpServer"] = NTPManager::currentServer();   // the time server asked last
        {   // the last calendar download a person asked for (Refresh now, the debug time): done, or why not
            Calendar::DownloadResult d = Calendar::downloadResult();
            JsonObject o = doc["calendarDownload"].to<JsonObject>();
            o["ask"] = d.ask;
            o["ok"] = d.ok;
            o["why"] = d.why;
        }
        {   // the last "Connect" pressed for a network: on it, or why not (its ask: /api/wifi/connect's X-Work-Ask)
            WiFiManager::ConnectResult c = WiFiManager::connectResult();
            JsonObject o = doc["wifiConnect"].to<JsonObject>();
            o["ask"] = c.ask;
            o["ok"] = c.ok;
            o["why"] = c.why;
        }
        {   // time servers "not recommended" (failed with the internet there), shown beside each in Settings
            NTPManager::TroubleInfo tr[NTP_SERVER_SLOTS];
            int n = NTPManager::troubleList(tr, NTP_SERVER_SLOTS);
            JsonArray a = doc["ntpTrouble"].to<JsonArray>();
            for (int i = 0; i < n; i++) {
                JsonObject o = a.add<JsonObject>();
                o["server"] = tr[i].server;
                o["why"] = tr[i].why;
                o["since"] = tr[i].sinceUnix;   // UTC s, 0 = before the first sync
                o["refused"] = tr[i].refused;
                o["goodDays"] = tr[i].goodDays;
                o["needDays"] = tr[i].needDays;
            }
        }
        // Did THIS request come over the clock's own Wi-Fi (it arrived at the
        // AP's address)? Only then does a restart take the page's phone or
        // computer off its network - the pages say "choose it again" only then
        // (2026-11-09).
        const IPAddress apIp = WiFi.softAPIP();
        doc["viaAp"] = apIp != IPAddress(0, 0, 0, 0) && req->client()->localIP() == apIp;

        // Today's Hebrew date as the CLOCK sees it (sunset/tzeit rollover
        // applied) - the page's Hebrew-view "today" highlight uses this
        // instead of converting the browser's civil date, which only ever
        // switched at midnight and only once per page load.
        const DayInfo hToday = Calendar::todayCopy();   // (web task: a copy - Calendar.h)
        if (hToday.hYear > 0) {
            doc["todayHDay"]   = hToday.hDay;
            doc["todayHMonth"] = (hToday.hMonth == 13 || hToday.hMonth == 6) ? "אדר" : JewishDateEngine::getMonthName(hToday.hMonth);
        }

        time_t utcSec = NTPManager::getTime();
        doc["utcTime"]    = (int64_t)utcSec;
        // The offset the clock's time runs on right now (its time-zone rule,
        // summer time included) - not a stored number.
        long utcOffsetSec = utcSec ? (long)(NTPManager::getLocalEpoch() - utcSec) : 0;
        doc["utcOffsetSec"] = utcOffsetSec;
        doc["tzOffset"]   = StringTools::formatOffsetHours(utcOffsetSec);
        doc["tzRule"]     = g_cfg->tzPOSIX;

        doc["msSinceMdnsAlive"] = Uptime::ms() - g_lastMdnsAliveAt;
        doc["msSinceTier2"] = Uptime::ms() - g_lastTier2At;

        // ── Read-only diagnostic fields (networking-reliability investigation) ──
        doc["freeHeap"]        = ESP.getFreeHeap();
        doc["maxAllocHeap"]    = ESP.getMaxAllocHeap();
        doc["minFreeHeapEver"] = ESP.getMinFreeHeap();
        doc["uptimeMs"]        = Uptime::ms();   // 64-bit (Uptime.h)
        doc["startId"]         = startId();
        doc["wifiDisconnects"] = WiFiManager::getDisconnectCount();
        doc["wifiReconnects"]  = WiFiManager::getReconnectCount();
        doc["apRebuilds"]      = WiFiManager::getApRebuildCount();
        doc["lastGeoSyncMs"]       = GeolocationService::getLastSyncDurationMs();
        doc["lastReconnectChainMs"] = WiFiManager::getLastReconnectChainMs();
        doc["mdnsTier2FromServer"]   = g_diagMdnsTier2FromServer;
        doc["mdnsTier2FromWatchdog"] = g_diagMdnsTier2FromWatchdog;
        doc["wifiMode"] = (int)WiFi.getMode(); // 0=NULL 1=STA 2=AP 3=AP_STA
        doc["logLevel"] = Logging::levelName(Logging::getLevel());
        // How long it holds: "restart" (not saved), "always", or "until" logLevelUntil.
        // (Info with no end is the normal state: shown as "until restart".)
        const bool savedIsLive = !strcmp(g_cfg->logLevel, Logging::levelName(Logging::getLevel()));
        const bool plainInfo = !strcmp(g_cfg->logLevel, "info") && g_cfg->logLevelUntil == 0;
        doc["logLevelKeep"] = !savedIsLive || plainInfo ? "restart" : g_cfg->logLevelUntil > 0 ? "until" : "always";
        doc["logLevelUntil"] = g_cfg->logLevelUntil;

        // Light sensor and backlight now - shown next to the brightness settings.
        doc["lightSensorAvailable"] = AmbientLight::isSensorAvailable();
        doc["lightSensorLux"]       = AmbientLight::readLux();
        doc["brightnessPct"]        = BrightnessManager::currentPct();
        doc["roomPct"]              = roundf(BrightnessManager::lightPct(AmbientLight::readLux()) * 10) / 10;
        doc["roomDarkPct"]          = roundf(g_cfg->roomDarkPct * 10) / 10;    // learning moves them
        doc["roomLightPct"]         = roundf(g_cfg->roomLightPct * 10) / 10;
        doc["brightnessDuty"]       = BrightnessManager::currentDuty();
        doc["displaySpiHz"]         = TFT_SPI_HZ;
        doc["displayFrozen"]        = DisplayManager::isFrozen();
        doc["demo"]                 = MessageAggregator::isDemoActive();
        doc["displayBlitUs"]        = DisplayManager::getLastBlitUs();
        doc["displayHitches"]       = DisplayManager::getHitches(false);
        doc["displayBigHitches"]    = DisplayManager::getHitches(true);
        // The least free stack each task has had since boot, in bytes (2026-11-14):
        // the web server's task has 8 KB (pioarduino.ini) and runs imports, Excel,
        // JSON - an overflow reboots the clock. Read it on the real clock; the
        // simulator can't measure it (no keys there).
        {
            JsonObject st = doc["stackFreeMin"].to<JsonObject>();
            auto put = [&st](const char* key, TaskHandle_t t) { UBaseType_t n = uxTaskGetStackHighWaterMark(t); if (n) st[key] = n; };
            put("web", nullptr);   // this handler's own task (async_tcp)
            if (TaskHandle_t t = xTaskGetHandle("loopTask")) put("loop", t);
            if (TaskHandle_t t = xTaskGetHandle("calFetch")) put("calFetch", t);
        }
        doc["screenStill"]          = DisplayManager::goodMomentToWrite(Uptime::ms());   // a flash write now would be unseen
        // Which modules still hold a write waiting for a still screen, comma-joined; "" = nothing (Restart.h). A hard
        // reset is only safe at "" - tests wait for it first (2026-12-16).
        doc["writesWaiting"]        = Restart::waitingWrites();
        doc["tePeriodUs"]           = DisplayManager::getTePeriodUs();   // 0 = no TE: frames not timed
        doc["updateState"]          = Updater::stateName();   // "trial" | "installing" | "ok" - see Updater.h
        doc["updateFailed"]         = Updater::failedUpdate();   // "" or the version that went back by itself
        doc["updateKeyId"]          = UpdateKeyState::id();       // "" = none: no update is installed until one is pasted
        {   // update emails (UpdateMail.h): a request out, and the last result in the clock's words
            UpdateMail::Status m = UpdateMail::status();
            JsonObject o = doc["mail"].to<JsonObject>();
            o["state"] = m.state; o["message"] = m.message; o["ok"] = m.ok;
            o["questionPending"] = UpdateMail::questionPending();   // a request out or the clock's own about to go (UpdateMail.h)
            String stopped = UpdateMail::stopped();   // stopped elsewhere (an email's link): the mail line says it too
            if (stopped.length()) o["stopped"] = stopped;
        }
        // What the clock found wrong by itself (Problems.h): each with its count, times, reasons and the number its
        // "OK, seen" names; the texts too long with their notes (fields marked), refreshed with the rest
        Problems::toJson(doc["problems"].to<JsonArray>());
        {
            JsonArray notes = doc["textNotes"].to<JsonArray>();
            for (const auto& n : Storage::textNotes()) { JsonObject o = notes.add<JsonObject>(); o["key"] = n.key; o["text"] = n.text; }
        }
        {   // new versions from the internet (OnlineUpdate.h)
            OnlineUpdate::Status u = OnlineUpdate::status();
            JsonObject o = doc["online"].to<JsonObject>();
            o["state"] = u.state.length() ? u.state : String("idle");
            o["available"] = u.available; o["lastCheck"] = u.lastCheck; o["message"] = u.message;
            o["installsFailed"] = u.installsFailed;
            // The feed not there since (local date) - the check's line in red; Settings' problems list it (Problems.h)
            long since = OnlineUpdate::feedMissingSince();
            if (since > 0) {
                time_t t = (time_t)since * 86400;
                struct tm tm;
                gmtime_r(&t, &tm);
                char b[40];   // any year the numbers can hold (2026-12-11: 12 fitted 4-digit years only)
                snprintf(b, sizeof(b), "%04d-%02d-%02d", tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday);
                o["feedMissingSince"] = b;
            }
        }
        doc["jsonResponsesSent"]    = WebUI::getJsonResponsesSent();
        {
            DiagnosticLog::WriteStats ls = DiagnosticLog::writeStats();
            JsonObject lw = doc["logWrites"].to<JsonObject>();
            lw["count"] = ls.writes; lw["over50ms"] = ls.over50ms; lw["over100ms"] = ls.over100ms;
            lw["maxUs"] = ls.maxUs;
            lw["lostLines"] = ls.lostLines; lw["lostBytes"] = ls.lostBytes; lw["cutLines"] = ls.cutLines;
        }

        NTPManager::DateTime dt;
        if (NTPManager::getDateTime(dt)) {
            char dateBuf[32];
            snprintf(dateBuf, sizeof(dateBuf), "%04d-%02d-%02d", dt.year, dt.month, dt.day);
            doc["date"] = dateBuf;
            // its local time of day with it (HH:MM, debug time included): "did the day move" is the clock's to say,
            // never the PC's clock (2026-12-13)
            snprintf(dateBuf, sizeof(dateBuf), "%02d:%02d", dt.hour, dt.minute);
            doc["time"] = dateBuf;
        } else {
            doc["date"] = "";
            doc["time"] = "";
        }

        doc["hebrewDate"] = Calendar::formatUserHebrewDate(Calendar::todayCopy().hebrewDateStr);   // (web task: a copy)

        static int64_t lastStatusLog = 0;
        if (Uptime::ms() - lastStatusLog > STATUS_LOG_INTERVAL_MS) {
            const char* ssid   = doc["ssid"].as<const char*>();
            const char* offset = doc["tzOffset"].as<const char*>();
            const char* hdate  = doc["hebrewDate"].as<const char*>();
            CLOCK_LOGF("WebUI", Texts::logDebugStatusNetworkSyncedOffsetHebrewDate,
                      ssid ? ssid : "?",
                      doc["synced"].as<bool>() ? "YES" : "NO",
                      offset ? offset : "0",
                      hdate ? hdate : "?");
            lastStatusLog = Uptime::ms();
        }

        sendJson(req, doc); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/calendar/convert (POST) ──────────────────────────────────────────

    route(Access::Need::Page, "/api/calendar/convert", HTTP_POST, [](AsyncWebServerRequest *req)
                 {
        String body;
        if (!getBody(req, body)) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }
        JsonDocument doc;
        if (deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        const char* from = doc["from"] | "g";

        int y = doc["y"] | 0;
        int d = doc["d"] | 0;
        int m = 0;
        bool adarA = false;   // Adar I by name: no date in a common year (DateRules::adarAProblem)

        if (strcmp(from, "h") == 0) {
            m = JewishDateEngine::getMonthFromName(doc["month"]);
            if ((doc["isAdarII"] | false) || strcmp(doc["month"] | "", "אדר ב׳") == 0) m = 13;
            else if ((doc["isAdarI"] | false) || strcmp(doc["month"] | "", "אדר א׳") == 0) { m = HebrewMonths::ADAR; adarA = true; }
        } else {
            m = doc["m"] | 0;
        }
        // Only a real date in a year the clock can convert (DateRules.h; 2026-11-14:
        // anything went straight into the date arithmetic - month 40 read past its tables).
        {
            bool heb = strcmp(from, "g") != 0;   // as computed below: anything but "g" is read as Hebrew
            static constexpr IntRange YEARS = { 1, 9999 };   // the arithmetic's own bounds, not an event's LIMITS
            String why = !inRange(YEARS, y) ? Texts::fill(Texts::answerYearRange, String(YEARS.lo), String(YEARS.hi))
                       : heb ? DateRules::hebrewProblem(y, m, d, nullptr, adarA) : DateRules::gregorianProblem(y, m, d);
            if (why.length()) { WebUI::refuse(req, 400, Texts::fill(Texts::answerNotADate, why)); return; }
        }

        JsonDocument resp;
        if (strcmp(from, "g") == 0) {
            GregorianDate g = { y, m, d, doc["afterSunset"] | false };
            HebrewDate h    = JewishDateEngine::calculateHebrew(g);
            resp["y"] = h.year;
            if (h.month == 13 || h.month == 6) {
                resp["month"] = "אדר";
                resp["isAdarII"] = (h.month == 13);
            } else {
                resp["month"] = JewishDateEngine::getMonthName(h.month);
                resp["isAdarII"] = false;
            }
            resp["d"] = h.day;
        } else {
            HebrewDate h    = { y, m, d };
            GregorianDate g = JewishDateEngine::calculateGregorian(h);
            resp["y"] = g.year;
            resp["m"] = g.month;
            resp["d"] = g.day;
        }
        WebUI::sendJson(req, resp); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/config (GET) ─────────────────────────────────────────────────────

    route(Access::Need::Page, "/api/config", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        // The answer is made from a copy taken under the settings lock (SettingsLock.h): this name stands
        // for the copy inside this handler, so a change made meanwhile can't give it half a text.
        std::unique_ptr<AppConfig> settingsCopy = SettingsLock::copy(*::g_cfg);
        AppConfig* g_cfg = settingsCopy.get();
        JsonDocument doc;

        doc["projectName"]     = g_cfg->projectName;
        doc["projectNameText"] = StringTools::formatProjectName(g_cfg->projectName);
        // This clock's own Wi-Fi password, when it made its own (Config.h
        // AP_PASSWORD_DEFAULT ""): Settings shows it. A fixed one isn't sent.
        doc["apPassword"] = WiFiManager::apPassword();   // shown in Settings, over either network (the user, 2026-11-14)
        // Update emails (UpdateMail.h): the confirmed address and one waiting for its code - never the key
        doc["mailTo"] = g_cfg->mailTo;
        doc["mailPending"] = g_cfg->mailPending;
        // Texts too long in the clock's own files (older version, edited by
        // hand): the page lists them and marks the fields (Storage.h) - "seen" and their count: /api/status "problems"
        JsonArray notes = doc["textNotes"].to<JsonArray>();
        for (const Storage::TextNote& n : Storage::textNotes()) {
            JsonObject o = notes.add<JsonObject>();
            o["key"] = n.key;
            o["text"] = n.text;
        }

        for (int i = 0; i < WIFI_NETWORKS; i++) {   // "wifiSSID", "wifiSSID2", ...
            doc[wifiConfigKey("wifiSSID", i)]     = wifiSsidAt(*g_cfg, i);
            doc[wifiConfigKey("wifiPassword", i)] = wifiPasswordAt(*g_cfg, i)[0] ? "********" : "";
        }

        // The active place (the connected network's), and each network's.
        doc["country"]      = g_cfg->locationCountry;
        doc["city"]         = g_cfg->locationCity;
        doc["rolloverMode"] = static_cast<int>(g_cfg->rolloverMode);
        doc["lat"]          = g_cfg->latitude;
        doc["lon"]          = g_cfg->longitude;
        doc["inIsrael"]     = g_cfg->inIsrael;
        doc["tzid"]         = g_cfg->tzid;
        doc["tzPOSIX"]      = g_cfg->tzPOSIX;
        doc["connectedSlot"] = WiFiManager::connectedSlot();
        JsonArray placesArr = doc["places"].to<JsonArray>();
        for (int i = 0; i < WIFI_NETWORKS; i++) {
            const Place& p = g_cfg->places[i];
            JsonObject o = placesArr.add<JsonObject>();
            o["set"] = p.set; o["confirmed"] = p.confirmed;
            o["city"] = p.city; o["country"] = p.country; o["lat"] = p.lat; o["lon"] = p.lon;
            o["tzid"] = p.tzid; o["ruleKnown"] = p.tzPOSIX[0] != '\0' || Location::isIsrael(p);
        }

        doc["use24Hour"]      = g_cfg->use24Hour;
        doc["autoUpdate"]     = g_cfg->autoUpdate;
        doc["ntpServerCount"] = g_cfg->ntpServerCount;
        JsonArray ntp = doc["ntpServers"].to<JsonArray>();
        for (int i = 0; i < g_cfg->ntpServerCount; i++)
            ntp.add(g_cfg->ntpServers[i]);

        doc["language"] = g_cfg->language;

        doc["debugTimeOffset"] = g_cfg->debugTimeOffset;
        doc["rotationMode"]    = static_cast<int>(g_cfg->rotationMode);
        doc["messageDwellSec"] = g_cfg->messageDwellSec;
        doc["separator"]       = g_cfg->messageSeparator;
        doc["scrollSpeed"]     = g_cfg->scrollSpeed;
        doc["fontCharGapPx"]   = g_cfg->fontCharGapPx;
        doc["fontWordGapPx"]   = g_cfg->fontWordGapPx;
        doc["fontWidthScalePct"] = g_cfg->fontWidthScalePct;

        doc["brightPct"]        = g_cfg->brightPct;
        doc["useLightSensor"]   = g_cfg->useLightSensor;
        doc["nightPct"]         = g_cfg->nightPct;
        doc["dayPct"]           = g_cfg->dayPct;
        doc["roomDarkPct"]      = roundf(g_cfg->roomDarkPct * 10) / 10;
        doc["roomLightPct"]     = roundf(g_cfg->roomLightPct * 10) / 10;
        doc["learnRoomLight"]   = g_cfg->learnRoomLight;

        doc["calibX"] = g_cfg->calibX;
        doc["calibY"] = g_cfg->calibY;
        doc["calibW"] = g_cfg->calibW;
        doc["calibH"] = g_cfg->calibH;
        doc["calibTearUs"] = g_cfg->calibTearUs;

        doc["showHebrewYear"]     = g_cfg->showHebrewYear;
        doc["showShabbatShalom"]  = g_cfg->showShabbatShalom;
        doc["showRoshChodesh"]    = g_cfg->showRoshChodesh;
        doc["showFasts"]          = g_cfg->showFasts;
        doc["omerMode"]           = static_cast<int>(g_cfg->omerMode);
        doc["showSpecialShabbat"] = g_cfg->showSpecialShabbat;
        doc["showLiturgical"]     = g_cfg->showLiturgical;
        doc["showSwitchover"]     = g_cfg->showSwitchoverPhrases;
        doc["prayerSwitchDays"]   = g_cfg->switchoverWindowDays;
        doc["nusach"]             = static_cast<int>(g_cfg->nusach);
        doc["eventDayChange"]     = static_cast<int>(g_cfg->eventDayChange);
        doc["adarYahrzeit"]       = static_cast<int>(g_cfg->adarYahrzeit);
        Storage::writeShowWindows(doc.as<JsonObject>(), *g_cfg);

        JsonArray orderArr = doc["contentOrder"].to<JsonArray>();
        for (int i = 0; i < (int)ContentType::COUNT; i++) orderArr.add(CONTENT_TYPE_KEYS[g_cfg->contentOrder[i]]);
        JsonObject freqObj = doc["contentFrequency"].to<JsonObject>();
        for (int t = 0; t < (int)ContentType::COUNT; t++) freqObj[CONTENT_TYPE_KEYS[t]] = g_cfg->contentFrequency[t];


        sendJson(req, doc); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/config (POST) ────────────────────────────────────────────────────

    route(Access::Need::Page, "/api/config", HTTP_POST, [](AsyncWebServerRequest *req)
                 {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;   // room first (refusedForRoom())
        String body;
        if (!getBody(req, body)) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }

        JsonDocument doc;
        if (deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }

        // Time servers first: a wrong list refuses the whole change, nothing applied
        // (the page shows the reason beside the box). Whether a server answers is the
        // page's check before it sends (/api/ntp/test); already saved ones may stay.
        // The settings as they are now (SettingsLock.h: read from a copy, changed under the lock below)
        std::unique_ptr<AppConfig> now = SettingsLock::copy(*g_cfg);
        bool ntpChanged = false;
        std::unique_ptr<AppConfig> probe;   // the new list, put in use only after every check below passed
        if (doc["ntpServers"].is<JsonArrayConst>()) {
            probe = SettingsLock::copy(*g_cfg);
            String why = Storage::readNtpServers(doc["ntpServers"].as<JsonArrayConst>(), *probe);
            if (why.length()) { WebUI::refuse(req, 400, Texts::fill(Texts::answerNotSavedBecause, why)); return; }
            ntpChanged = memcmp(probe->ntpServers, now->ntpServers, sizeof(probe->ntpServers)) != 0;
        }

        // Texts too long (Config.h LIMITS): refused, nothing applied - never cut.
        {
            String why = Storage::checkTexts(doc.as<JsonObjectConst>(), *now);
            if (why.length()) { WebUI::refuse(req, 400, Texts::fill(Texts::answerNotSavedBecause, why)); return; }
        }
        // A new name (its letters checked above): not one another Wi-Fi network nearby has (WiFiManager::nameProblem() - two clocks
        // pretending to be one, the user 2026-11-28). Refused, nothing applied; a scan still on its way =
        // 503 + Retry-After (the page asks again then by itself).
        if (doc["projectName"].is<const char*>()) {
            String norm = StringTools::normalize(doc["projectName"] | "");
            int retryS = 0;
            String why = norm != now->projectName ? WiFiManager::nameProblem(norm, retryS) : String();
            if (why.length()) {
                AsyncWebServerResponse* r = req->beginResponse(retryS > 0 ? 503 : 409, "text/plain", why);
                WebUI::logRefusal(req, retryS > 0 ? 503 : 409, why);
                if (retryS > 0) r->addHeader("Retry-After", String(retryS));
                req->send(r);
                return;
            }
        }
        {
            // A note goes when its text is saved within its limit (a long one kept
            // from before and sent back unchanged keeps its note).
            auto stillLong = Storage::configTextProblems(doc.as<JsonObjectConst>(), nullptr, Storage::TextMode::Change);
            for (JsonPairConst kv : doc.as<JsonObjectConst>()) {
                bool longNow = false;
                for (const auto& n : stillLong) longNow |= n.key == kv.key().c_str();
                if (!longNow) Storage::clearTextNote(kv.key().c_str());
            }
        }

        // A new name is the name of its own Wi-Fi and .local too - the radio takes it only when it
        // starts, so a rename restarts the clock (below; found by the clock_name chain 2026-11-15:
        // the radio kept the old name while Settings and the screen said the new one).
        bool renamed = false;
        bool feedChanged = false, offsetChanged = false;
        String corrected;
        {   // Every change under the settings lock - no other module's lock and no flash write inside
            // (SettingsLock.h); what other modules must hear goes after it.
        SettingsLock::Guard settingsLock;
        if (doc["projectName"]) {
            String norm = StringTools::normalize(doc["projectName"] | "");
            renamed = norm != g_cfg->projectName;
            StringTools::utf8Copy(g_cfg->projectName, norm.c_str());
        }

        // Known networks: a name ("" = remove that network) and/or a password
        // ("" or "********" = keep the saved one - unless the name changed:
        // then the old password belonged to another network and is dropped,
        // which also covers open networks). Used from the next connection on;
        // the current one is not dropped.
        for (int i = 0; i < WIFI_NETWORKS; i++) {
            const char* pwd = doc[wifiConfigKey("wifiPassword", i)];
            bool newPwd = pwd && pwd[0] && strcmp(pwd, "********") != 0;
            JsonVariant ssid = doc[wifiConfigKey("wifiSSID", i)];
            if (ssid.is<const char*>()) {
                const char* s = ssid.as<const char*>();
                if (strcmp(s, wifiSsidAt(*g_cfg, i)) != 0) {
                    if (!newPwd) wifiPasswordAt(*g_cfg, i)[0] = '\0';
                    Location::forgetPlace(i);   // another network: its place is unknown
                }
                StringTools::utf8Cut(wifiSsidAt(*g_cfg, i), sizeof(g_cfg->wifiSSID), s, sizeof(g_cfg->wifiSSID) - 1);
            }
            if (newPwd) StringTools::utf8Cut(wifiPasswordAt(*g_cfg, i), sizeof(g_cfg->wifiPassword), pwd, sizeof(g_cfg->wifiPassword) - 1);
        }

        // (The place isn't set here - it follows the network: /api/location/place.)
        if (doc["rolloverMode"].is<int>()) g_cfg->rolloverMode = static_cast<RolloverMode>(doc["rolloverMode"].as<int>());

        if (doc["use24Hour"].is<bool>()) g_cfg->use24Hour = doc["use24Hour"];
        if (doc["autoUpdate"].is<bool>()) g_cfg->autoUpdate = doc["autoUpdate"];
        if (doc["updateFeed"].is<const char*>()) {   // tests; not on the page - in use at once (a Check right after used the old one)
            StringTools::utf8Copy(g_cfg->updateFeed, doc["updateFeed"].as<const char*>());
            feedChanged = true;   // OnlineUpdate::useFeed(), after the lock
        }
        if (doc["mailService"].is<const char*>())   // tests; not on the page (UpdateMail.h: "" = UPDATE_MAIL_URL)
            StringTools::utf8Copy(g_cfg->mailService, doc["mailService"].as<const char*>());
        if (probe) {   // checked at the top; applied here, after the last refusal (2026-12-11, a code review)
            memcpy(g_cfg->ntpServers, probe->ntpServers, sizeof(probe->ntpServers));
            g_cfg->ntpServerCount = NTP_SERVER_SLOTS;
        }

        if (doc["language"])              StringTools::utf8Copy(g_cfg->language, doc["language"] | "en");
        if (doc["debugTimeOffset"].is<int64_t>()) {
            g_cfg->debugTimeOffset = doc["debugTimeOffset"];
            offsetChanged = true;   // in use at once, without a full re-init - after the lock (NTPLock)
        }
        if (doc["rotationMode"].is<int>()) g_cfg->rotationMode = static_cast<RotationMode>(doc["rotationMode"].as<int>());
        if (doc["messageDwellSec"].is<int>()) g_cfg->messageDwellSec = doc["messageDwellSec"];
        if (doc["separator"].is<const char*>()) StringTools::utf8Copy(g_cfg->messageSeparator, doc["separator"]);
        if (doc["scrollSpeed"].is<int>()) g_cfg->scrollSpeed = doc["scrollSpeed"];
        if (doc["fontCharGapPx"].is<int>()) g_cfg->fontCharGapPx = doc["fontCharGapPx"];
        if (doc["fontWordGapPx"].is<int>()) g_cfg->fontWordGapPx = doc["fontWordGapPx"];
        if (doc["fontWidthScalePct"].is<int>()) g_cfg->fontWidthScalePct = doc["fontWidthScalePct"];

        if (doc["brightPct"].is<int>()) g_cfg->brightPct = doc["brightPct"];
        if (doc["useLightSensor"].is<bool>()) g_cfg->useLightSensor = doc["useLightSensor"];
        // Night/Day: the clock shows the new level for a few seconds, so it
        // can be set by eye in the room itself.
        if (doc["nightPct"].is<float>()) { g_cfg->nightPct = doc["nightPct"]; Storage::clampConfig(*g_cfg); BrightnessManager::preview(g_cfg->nightPct); }
        if (doc["dayPct"].is<float>())   { g_cfg->dayPct   = doc["dayPct"];   Storage::clampConfig(*g_cfg); BrightnessManager::preview(g_cfg->dayPct); }
        // The room's edges: set by the user; learning goes on from there.
        if (doc["roomDarkPct"].is<float>())  { g_cfg->roomDarkPct  = doc["roomDarkPct"];  BrightnessManager::edgesChangedByUser(); }
        if (doc["roomLightPct"].is<float>()) { g_cfg->roomLightPct = doc["roomLightPct"]; BrightnessManager::edgesChangedByUser(); }
        if (doc["learnRoomLight"].is<bool>()) { g_cfg->learnRoomLight = doc["learnRoomLight"]; BrightnessManager::edgesChangedByUser(); }

        if (doc["calibX"].is<int>()) g_cfg->calibX = doc["calibX"];
        if (doc["calibY"].is<int>()) g_cfg->calibY = doc["calibY"];
        if (doc["calibW"].is<int>()) g_cfg->calibW = doc["calibW"];
        if (doc["calibH"].is<int>()) g_cfg->calibH = doc["calibH"];
        if (doc["calibTearUs"].is<int>()) g_cfg->calibTearUs = doc["calibTearUs"];

        if (doc["showHebrewYear"].is<bool>())      g_cfg->showHebrewYear        = doc["showHebrewYear"];
        if (doc["showShabbatShalom"].is<bool>())  g_cfg->showShabbatShalom     = doc["showShabbatShalom"];
        if (doc["showRoshChodesh"].is<bool>())     g_cfg->showRoshChodesh       = doc["showRoshChodesh"];
        if (doc["showFasts"].is<bool>())           g_cfg->showFasts             = doc["showFasts"];
        if (doc["omerMode"].is<int>())             g_cfg->omerMode              = static_cast<OmerMode>(doc["omerMode"].as<int>());
        if (doc["showSpecialShabbat"].is<bool>())  g_cfg->showSpecialShabbat    = doc["showSpecialShabbat"];
        if (doc["showLiturgical"].is<bool>())      g_cfg->showLiturgical        = doc["showLiturgical"];
        if (doc["showSwitchover"].is<bool>())      g_cfg->showSwitchoverPhrases = doc["showSwitchover"];
        if (doc["prayerSwitchDays"].is<int>())     g_cfg->switchoverWindowDays  = doc["prayerSwitchDays"].as<int>();
        if (doc["nusach"].is<int>())               g_cfg->nusach                = doc["nusach"].as<int>() == 1 ? Nusach::Sefard : Nusach::Ashkenaz;
        if (doc["eventDayChange"].is<int>())       g_cfg->eventDayChange        = doc["eventDayChange"].as<int>() == 1 ? EventDayChange::Midnight : EventDayChange::WithHebrewDay;
        if (doc["adarYahrzeit"].is<int>())         g_cfg->adarYahrzeit          = adarYahrzeitOf(doc["adarYahrzeit"].as<int>());
        Storage::readShowWindows(doc.as<JsonVariantConst>(), *g_cfg);

        Storage::readContent(doc.as<JsonVariantConst>(), *g_cfg);

        // Whatever was sent: the clock runs only on values inside its LIMITS (Config.h)
        Storage::clampConfig(*g_cfg, &corrected);
        }   // the settings lock
        if (corrected.length()) DiagnosticLog::record("Config", Texts::logSettingOutsideLimitsCorrected, corrected.c_str());
        std::unique_ptr<AppConfig> after = SettingsLock::copy(*g_cfg);
        if (feedChanged) OnlineUpdate::useFeed(after->updateFeed);
        if (offsetChanged) NTPManager::setDebugOffset(after->debugTimeOffset);
        if (ntpChanged) {
            const char* ntp[NTP_SERVER_SLOTS];
            for (int i = 0; i < NTP_SERVER_SLOTS; i++) ntp[i] = after->ntpServers[i];
            NTPManager::setServers(ntp, NTP_SERVER_SLOTS);   // takes NTPLock - outside the settings lock
        }

        // Written to flash after a short quiet period, not on every change -
        // see markConfigChanged(). Time servers are in use at once (setServers above).
        markConfigChanged(doc.as<JsonObjectConst>());

        // Apply any display changes immediately
        DisplayManager::setWindow(after->calibX, after->calibY, after->calibW, after->calibH);
        DisplayManager::setTearUs(after->calibTearUs);

        if (renamed) {   // saved now, then the restart: its own Wi-Fi and .local come back with the new name
            String why;
            if (!Storage::saveConfig(*g_cfg, &why)) {   // no restart (it would come back with the old name); kept trying
                WebUI::refuse(req, 500, Texts::fill(Texts::answerNotSavedYetClockKeepsTrying, why));
                return;
            }
            DiagnosticLog::record("WIFI", Texts::logClockRenamedInSettingsRestarting, after->projectName);
            AsyncWebServerResponse* r = req->beginResponse(200, "text/plain", Texts::answerSavedClockRestartsWithNewName);
            r->addHeader("X-Clock-Restarts", "1");   // the page acts on this, never on the words
            req->send(r);
            scheduleRestart(RESTART_AFTER_REPLY_MS, Texts::logRestartReasonClockRenamed);
            return;
        }
        req->send(200, "text/plain", "Saved"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/debug/time (POST) ────────────────────────────────────────────────

    route(Access::Need::Page, "/api/debug/time", HTTP_POST, [](AsyncWebServerRequest *req) {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;   // room first (refusedForRoom())
        String body;
        if (!getBody(req, body)) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }
        JsonDocument doc;
        if (deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }

        // The offset is "wanted time minus the clock's own time" - meaningless
        // before the first NTP sync (the clock still counts from 1970): taken
        // then, real time + offset later overflowed and the clock jumped to
        // 1948 (seen 2026-10-18, a request sent while it was still starting).
        if (!NTPManager::isSynced()) { WebUI::refuse(req, 409, Texts::answerClockTimeNotSyncedYetTryAgain); return; }
        // Three ways to say it (2026-10-21) - whichever comes replaces what
        // was set, as the clock keeps just one offset: "offset" = shift by
        // seconds (0 = real time), "local" = "YYYY-MM-DDTHH:MM" in the clock's
        // own time zone (the page's "Set to"), "timestamp" = UTC seconds
        // (scripts, sim/moments.py). Either way the clock runs on from there.
        int64_t realNow = (int64_t)time(nullptr), offset = 0;
        int Y, M, D, h, mi;
        if (doc["offset"].is<int64_t>()) {
            offset = doc["offset"].as<int64_t>();
        } else if (doc["local"].is<const char*>()) {
            int sec;
            if (!DateRules::parseIsoDateTime(doc["local"].as<const char*>(), Y, M, D, h, mi, sec)) {   // 31 Feb: not 3 Mar
                WebUI::refuse(req, 400, Texts::fill(Texts::answerNotADateAndTime, String(doc["local"].as<const char*>())));
                return;
            }
            struct tm t = {};
            t.tm_year = Y - 1900; t.tm_mon = M - 1; t.tm_mday = D; t.tm_hour = h; t.tm_min = mi; t.tm_isdst = -1;
            offset = (int64_t)mktime(&t) - realNow;   // mktime: the clock's time zone (TZ, set by NTPManager)
        } else if (doc["timestamp"].is<int64_t>()) {
            offset = doc["timestamp"].as<int64_t>() - realNow;
        } else {
            WebUI::refuse(req, 400, Texts::answerDebugTimeExpectedOffsetLocalOrTimestamp);
            return;
        }
        // Only dates the clock was checked at (DEBUG_TIME_YEAR_RANGE): a year
        // typed "פז" read as 5087 jumped it to 1970 (2026-11-07).
        // The offset's own bound first: realNow + a huge offset would overflow.
        if (offset < -DEBUG_TIME_OFFSET_MAX_S || offset > DEBUG_TIME_OFFSET_MAX_S ||
            realNow + offset < DEBUG_TIME_MIN_S || realNow + offset >= DEBUG_TIME_MAX_S) {
            WebUI::refuse(req, 400, Texts::fill(Texts::answerDebugTimeChooseDateBetweenYears, String(DEBUG_TIME_YEAR_RANGE.lo), String(DEBUG_TIME_YEAR_RANGE.hi)));
            return;
        }
        if (!changeAndSave(req, [&](AppConfig& c) { c.debugTimeOffset = offset; })) return;   // not saved: the clock stays at its time
        NTPManager::setDebugOffset(offset);
        // The calendar for the new date right away if it isn't saved - no
        // restart, no waiting out the 5-minute spacing between downloads.
        const uint32_t ask = Calendar::timeJumped();   // its answer: /api/status "calendarDownload"
        DiagnosticLog::record("Debug", offset ? Texts::logTimeShiftedBySeconds : Texts::logBackToRealTime, (long long)offset);
        NTPManager::DateTime dt;
        char now[24] = "";
        if (NTPManager::getDateTime(dt)) snprintf(now, sizeof(now), "%04d-%02d-%02d %02d:%02d", dt.year, dt.month, dt.day, dt.hour, dt.minute);
        req->send(200, "application/json", String("{\"offset\":") + String((long long)offset) + ",\"now\":\"" + now
                                           + "\",\"calendarAsk\":" + String((unsigned long)ask) + "}");
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/debug/screenshot (GET) ───────────────────────────────────────────
    // What the screen shows right now, as a 24-bit BMP (480x128, ~180 KB):
    // lets the PC simulator be checked against the real clock pixel for
    // pixel, and layout be checked without anyone looking at the clock. What
    // the frame is showing (as text): /api/preview. The frame is copied once
    // into a fixed PSRAM buffer and streamed from there in small chunks -
    // never built as one big response in RAM (see the DiagnosticLog gotcha
    // in CLAUDE.md). One screenshot at a time; a second overlapping request
    // simply gets the newer frame.
    route(Access::Need::Page, "/api/debug/screenshot", HTTP_GET, [](AsyncWebServerRequest *req) {
        static uint16_t* frame = nullptr;
        if (!frame) frame = (uint16_t*)heap_caps_malloc((size_t)TFT_WIDTH * TFT_HEIGHT * sizeof(uint16_t), MALLOC_CAP_SPIRAM);
        std::vector<OnScreenElement> shown;
        int scrollX = 0;
        if (!frame || !DisplayManager::copyFrame(frame, &shown, &scrollX)) { WebUI::refuse(req, 503, Texts::answerNoFrameAvailable); return; }
        static const size_t HEADER = 54, ROW = TFT_WIDTH * 3, TOTAL = HEADER + ROW * TFT_HEIGHT;
        AsyncWebServerResponse *res = req->beginResponse("image/bmp", TOTAL, [](uint8_t *buf, size_t maxLen, size_t index) -> size_t {
            size_t n = 0;
            for (; n < maxLen && index + n < TOTAL; n++) {
                size_t pos = index + n;
                if (pos < HEADER) {
                    // BITMAPFILEHEADER + BITMAPINFOHEADER, 24 bpp, bottom-up rows.
                    uint8_t h[HEADER] = {'B', 'M'};
                    auto put32 = [&h](int at, uint32_t v) { for (int k = 0; k < 4; k++) h[at + k] = (uint8_t)(v >> (8 * k)); };
                    put32(2, TOTAL); put32(10, HEADER); put32(14, 40);
                    put32(18, TFT_WIDTH); put32(22, TFT_HEIGHT);
                    h[26] = 1; h[28] = 24; put32(34, ROW * TFT_HEIGHT);
                    buf[n] = h[pos];
                    continue;
                }
                size_t p = pos - HEADER;
                int row = TFT_HEIGHT - 1 - (int)(p / ROW), col = (int)((p % ROW) / 3), ch = (int)((p % ROW) % 3);
                uint16_t c = frame[row * TFT_WIDTH + col];   // RGB565
                buf[n] = ch == 0 ? (uint8_t)((c & 0x1F) << 3)            // blue
                       : ch == 1 ? (uint8_t)(((c >> 5) & 0x3F) << 2)     // green
                                 : (uint8_t)(((c >> 11) & 0x1F) << 3);   // red
            }
            return n;
        });
        // What this frame shows, from the same instant (headers are ASCII, so
        // the text is percent-encoded UTF-8): elements joined by " | ",
        // images as [path].
        String text;
        for (size_t i = 0; i < shown.size(); i++) {
            if (i) text += " | ";
            text += shown[i].type == OnScreenElementType::TEXT ? shown[i].content : "[" + shown[i].content + "]";
        }
        String enc;
        static const char* HEX_DIGITS = "0123456789ABCDEF";
        for (size_t i = 0; i < text.length(); i++) {
            uint8_t ch = (uint8_t)text[i];
            if (StringTools::asciiAlnum((char)ch) || ch == '-' || ch == '_' || ch == '.' || ch == '~') enc += (char)ch;
            else { enc += '%'; enc += HEX_DIGITS[ch >> 4]; enc += HEX_DIGITS[ch & 15]; }
        }
        res->addHeader("X-Screen-Text", enc);
        res->addHeader("X-Scroll-X", String(scrollX));
        // Scrolling or an animation now: the calibration view asks for the next
        // picture sooner (index.html MIRROR_*_MS).
        res->addHeader("X-Screen-Moving", DisplayManager::screenMoving() ? "1" : "0");
        req->send(res);
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/debug/diagnostic-log (GET / POST .../note) ──────────────────────

    route(Access::Need::Page, "/api/debug/diagnostic-log", HTTP_GET, [](AsyncWebServerRequest *req) {
        // ?part=old: the previous file (the page joins both)
        DiagnosticLog::sendTo(req, req->hasParam("part") && req->getParam("part")->value() == "old");
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // The hourly health record (HealthRecord.h): its file straight from flash, as the log is (never built in RAM).
    // ?part=old: the previous file; the page / the sync script join them. No file yet: the first hour's line is
    // written when the hour ends.
    route(Access::Need::Page, "/api/debug/health", HTTP_GET, [](AsyncWebServerRequest *req) {
        const bool old = req->hasParam("part") && req->getParam("part")->value() == "old";
        const char* path = HealthRecord::pathIfThere(old);
        if (!path) {
            if (old) req->send(200, "text/plain", "");
            else req->send(200, "text/plain", Texts::answerNoHealthRecordYet);
            return;
        }
        req->send(LittleFS, path, "text/plain");
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // Every flash operation since boot, counted and timed (FlashStats.h).
    route(Access::Need::Page, "/api/debug/flash", HTTP_GET, [](AsyncWebServerRequest *req) {
        static const char* NAMES[FlashStats::OPS] = { "read", "write", "erase" };
        FlashStats::Totals t = FlashStats::totals();
        JsonDocument doc;
        for (int i = 0; i < FlashStats::OPS; i++) {
            JsonObject o = doc[NAMES[i]].to<JsonObject>();
            o["count"] = t.count[i]; o["bytes"] = t.bytes[i]; o["us"] = t.us[i]; o["maxUs"] = t.maxUs[i];
        }
        FlashStats::SlowOp slow[SLOW_FLASH_OPERATIONS_LISTED_COUNT];
        int n = FlashStats::slowOps(slow, SLOW_FLASH_OPERATIONS_LISTED_COUNT);
        JsonArray arr = doc["slow"].to<JsonArray>();
        for (int i = 0; i < n; i++) {
            JsonObject o = arr.add<JsonObject>();
            o["atMs"] = slow[i].atMs; o["op"] = NAMES[slow[i].op]; o["us"] = slow[i].us;
            o["bytes"] = slow[i].bytes; o["task"] = slow[i].task;
        }
        doc["uptimeMs"] = Uptime::ms();   // 64-bit, as /api/status
        sendJson(req, doc);
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    route(Access::Need::Page, "/api/debug/diagnostic-log/note", HTTP_POST, [](AsyncWebServerRequest *req) {
        String msg = req->hasParam("msg", true) ? req->getParam("msg", true)->value()
                   : req->hasParam("msg")        ? req->getParam("msg")->value()
                   : "";
        if (msg.isEmpty()) { WebUI::refuse(req, 400, Texts::answerMissingMessage); return; }
        DiagnosticLog::record("NOTE", "%s", msg.c_str());
        req->send(200, "text/plain", "Noted");
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/location/detect (GET) ────────────────────────────────────────────

    // ── /api/location/... - each Wi-Fi network's place (Location.h) ──────────
    // Nothing on the bare "/api/location" (see the routing gotcha in CLAUDE.md).
    // All of them only queue work for the main loop - none blocks or changes
    // the configuration from this task.

    // detect (GET): one lookup (ip-api) for the network the clock is on.
    route(Access::Need::Page, "/api/location/detect", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        int slot = WiFiManager::connectedSlot();
        uint32_t ask = slot >= 0 ? Calendar::requestLookup(slot) : 0;
        JsonDocument resp;
        resp["started"] = slot >= 0;
        resp["slot"] = slot;
        resp["ask"] = ask;   // its result: detect-result once its "ask" reaches this
        WebUI::sendJson(req, resp);
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // detect-result (GET): the last finished lookup (Calendar::lookupResult()) - "ask" the newest ask it
    // answered, "ok", and if not: "text", why and when the clock tries again (2026-12-06: a failed Detect
    // said nothing, the page waited 40 s and went blank).
    route(Access::Need::Page, "/api/location/detect-result", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        Calendar::LookupResult r = Calendar::lookupResult();
        JsonDocument resp;
        resp["ask"] = r.ask;
        resp["slot"] = r.slot;
        resp["ok"] = r.ok;
        if (r.ask && !r.ok) {
            long minutes = (long)((r.retryInMs + 59999) / 60000);
            resp["text"] = Texts::fill(Texts::answerPlaceLookupFailedTriesAgain, r.why, String(minutes < 1 ? 1 : minutes));
        }
        WebUI::sendJson(req, resp);
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // place (POST {slot, city, country, lat, lon, tzid, offsetSec}): the place
    // chosen in the page for network `slot` (1-based in the page, 0-based here).
    route(Access::Need::Page, "/api/location/place", HTTP_POST, [](AsyncWebServerRequest *req)
                 {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;   // room first (refusedForRoom())
        String body;
        if (!getBody(req, body)) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }
        JsonDocument doc;
        if (deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        Place p = {};
        StringTools::utf8Copy(p.city,    doc["city"]    | "");
        StringTools::utf8Copy(p.country, doc["country"] | "");
        StringTools::utf8Copy(p.tzid,    doc["tzid"]    | "");
        p.lat = doc["lat"] | MISSING_COORDINATE_MARKER_DEGREES;
        p.lon = doc["lon"] | MISSING_COORDINATE_MARKER_DEGREES;
        p.offsetSec = doc["offsetSec"] | 0;
        String error;
        if (!Location::queuePlace(doc["slot"] | -1, p, error)) { WebUI::refuse(req, 400, error); return; }
        Storage::clearTextNotes("places." + String((doc["slot"] | -1) + 1));
        for (const char* k : {"city", "country", "tzid", "tzPOSIX"}) Storage::clearTextNote(k);
        req->send(200, "text/plain", "Saved"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // search (POST {q}) / search-result (GET): a place by name, looked up by
    // the clock (the browser may have no internet - the clock's own Wi-Fi).
    route(Access::Need::Page, "/api/location/search", HTTP_POST, [](AsyncWebServerRequest *req)
                 {
        String body;
        if (!getBody(req, body)) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }
        JsonDocument doc;
        if (deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        String q = doc["q"] | "";
        q.trim();
        // Each case its own reason (2026-12-20: a 1000-letter search was told "at least 2 letters"); limits: Config.h LIMITS
        if (StringTools::utf8Letters(q.c_str()) < PLACE_SEARCH_MIN_LETTERS) {
            WebUI::refuse(req, 400, Texts::fill(Texts::answerPlaceSearchTooShort, String(PLACE_SEARCH_MIN_LETTERS)));
            return;
        }
        if (q.length() > (unsigned)PLACE_SEARCH_MAX_BYTES) {
            WebUI::refuse(req, 400, Texts::fill(Texts::answerPlaceSearchTooLong, Storage::textLimitText(PLACE_SEARCH_MAX_BYTES, true)));
            return;
        }
        JsonDocument resp;
        resp["ask"] = Location::requestSearch(q);   // its result: search-result once its "ask" is this one
        WebUI::sendJson(req, resp); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    route(Access::Need::Page, "/api/location/search-result", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        req->send(200, "application/json", Location::searchStatus()); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/calibration/start & /stop ────────────────────────────────────────
    //
    // Deliberately no handler on the bare "/api/calibration" path - see the
    // ESPAsyncWebServer routing gotcha in CLAUDE.md. There used to be one
    // here (saving calibX/Y/W/H from "x"/"y"/"w"/"h" keys), but /api/config
    // already does the exact same job (same fields, same DisplayManager::
    // setWindow() call - see saveAdvanced() in index.html, which is the only
    // thing that ever actually sent calibration coordinates). With nothing
    // live ever POSTing to the bare path with its expected keys, its only
    // real effect was silently swallowing every request to the two routes
    // below, since "/api/calibration" prefix-matches "/api/calibration/start"
    // and "/api/calibration/stop" - removed rather than renamed, since it
    // had no caller left to preserve.

    // start (POST {pattern: bool}): the window frame on the live content
    // (false) or on the numbered test pattern (true) - see Display.cpp.
    route(Access::Need::Page, "/api/calibration/start", HTTP_POST, [](AsyncWebServerRequest *req)
                 {
        String body;
        JsonDocument doc;
        bool pattern = getBody(req, body) && !deserializeJson(doc, body) && (doc["pattern"] | false);
        DisplayManager::setCalibrationPattern(pattern);
        DisplayManager::setMode(DisplayMode::Calibration);
        req->send(200, "text/plain", pattern ? Texts::answerCalibrationTestPattern : Texts::answerCalibrationContent); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    route(Access::Need::Page, "/api/calibration/stop", HTTP_POST, [](AsyncWebServerRequest *req)
                 {
        DisplayManager::setCalibrationPattern(false);
        DisplayManager::setMode(DisplayMode::Normal);
        req->send(200, "text/plain", Texts::answerCalibrationOff); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/calendar (GET) ───────────────────────────────────────────────────
    // No UI client calls this anymore (2026-10-08 - was the status-popup's
    // Hebrew date/parasha/holiday fields, removed with the popup). Kept as a
    // standalone, curl-able diagnostic endpoint - and the tests' view of the
    // clock's day ("gregorianDate": which day this is, 2026-11-20 - right after
    // a date change it was the old day's for a moment, unsaid).

    route(Access::Need::Page, "/api/calendar", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        JsonDocument doc;
        const DayInfo today = Calendar::todayCopy();   // (web task: a copy - Calendar.h)
        doc["gregorianDate"] = today.gregorianDate;   // the day these are for (YYYY-MM-DD)
        doc["forPlace"]     = Calendar::placeCopy();   // ... and the place (its stamp - Calendar.h placeCopy())
        doc["hebrewDate"]   = Calendar::formatUserHebrewDate(today.hebrewDateStr);
        doc["parasha"]      = today.parashaHebrew;
        doc["holiday"]      = today.holidayHebrew;
        doc["candleTime"]   = today.candleLightStr;
        doc["havdalahTime"] = today.havdalahStr;
        doc["omerHebrew"]   = today.omerHebrew;
        doc["dafYomi"]      = today.dafYomi;
        doc["mishnaYomit"]  = today.mishnaYomit;
        doc["sunset"]       = today.sunset;
        doc["tzeit"]        = today.tzeit;
        doc["isFast"]       = today.isFast;

        CLOCK_LOGF("WebUI", Texts::logDataTraceCalendarHebrewDateParashaDafMishna,
                  today.hebrewDateStr,
                  today.parashaHebrew[0] ? today.parashaHebrew : "empty",
                  today.dafYomi[0]       ? today.dafYomi       : "empty",
                  today.mishnaYomit[0]   ? today.mishnaYomit   : "empty");
        WebUI::sendJson(req, doc); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/calendar/refresh (POST) ──────────────────────────────────────────

    // Answers the number of this ask; whether it was done (or why not): /api/status "calendarDownload" (2026-12-12)
    route(Access::Need::Page, "/api/calendar/refresh", HTTP_POST, [](AsyncWebServerRequest *req) {
        const uint32_t ask = Calendar::forceRefresh();
        req->send(200, "application/json", String("{\"calendarAsk\":") + String((unsigned long)ask) + "}");
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/calendar/clear-cache (POST) ──────────────────────────────────────

    // Answers the number of its download ask, as refresh does - followed on /api/status "calendarDownload" (2026-12-13:
    // the page reloaded after a fixed 1.5 s and never learnt whether the download came)
    route(Access::Need::Page, "/api/calendar/clear-cache", HTTP_POST, [](AsyncWebServerRequest *req) {
        const uint32_t ask = Calendar::clearCacheAndRefresh();
        req->send(200, "application/json", String("{\"calendarAsk\":") + String((unsigned long)ask) + "}");
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/debug/display-link (POST) ────────────────────────────────────────
    // Live display test from Advanced settings: freeze. Not saved. Current
    // state is in /api/status (displayFrozen / displayBlitUs). (A live SPI
    // speed switch was here; it never took effect - removed 2026-10-26.)

    route(Access::Need::Page, "/api/debug/display-link", HTTP_POST, [](AsyncWebServerRequest *req) {
        String body;
        if (!getBody(req, body)) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }
        JsonDocument doc;
        if (deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        if (doc["frozen"].is<bool>()) DisplayManager::setFrozen(doc["frozen"].as<bool>());
        req->send(200, "text/plain", Texts::answerAppliedUntilRestart);
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/demo (POST) ──────────────────────────────────────────────────────
    // Advanced settings' Demo button: {"on": true} plays one pass of sample
    // slides, {"on": false} stops it. Not saved. State: /api/status "demo".
    route(Access::Need::Page, "/api/demo", HTTP_POST, [](AsyncWebServerRequest *req) {
        String body;
        if (!getBody(req, body)) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }
        JsonDocument doc;
        if (deserializeJson(doc, body) || !doc["on"].is<bool>()) { WebUI::refuse(req, 400, Texts::answerExpectedOnTrueOrFalse); return; }
        bool on = doc["on"];
        MessageAggregator::requestDemo(on);
        req->send(200, "text/plain", on ? Texts::answerDemoStarted : Texts::answerDemoStopped);
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/ntp/test: does a time server answer? (2026-11-13) ────────────────
    // The page asks before saving a server the user typed (the user: junk must be
    // refused at once, not saved). POST {"server": NAME} starts it on the main loop
    // (NTPManager::testStart - its own lookup and port); GET polls:
    // {"state": "running"|"answered"|"failed"|"none", "server", "detail"}.
    route(Access::Need::Page, "/api/ntp/test", HTTP_POST, [](AsyncWebServerRequest *req) {
        String body;
        if (!getBody(req, body)) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }
        JsonDocument doc;
        if (deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        String s = doc["server"] | "";
        s.trim();
        if (!NTPManager::serverNameValid(s.c_str())) {
            WebUI::refuse(req, 400, Texts::fill(Texts::answerTimeServerNameInvalid, s, String(NTP_SERVER_MAX_CHARS)));
            return;
        }
        NTPManager::testStart(s.c_str());
        req->send(200, "text/plain", "Checking");
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);
    route(Access::Need::Page, "/api/ntp/test", HTTP_GET, [](AsyncWebServerRequest *req) {
        int st; String server, detail;
        NTPManager::testResult(st, server, detail);
        JsonDocument doc;
        static const char* const NAMES[] = { "none", "running", "answered", "failed" };
        doc["state"] = NAMES[st];
        doc["server"] = server;
        doc["detail"] = detail;
        sendJson(req, doc);
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/limits (GET) ─────────────────────────────────────────────────────
    // What the clock allows (Config.h LIMITS and the limits beside the code
    // that enforces them), for the page's sliders, boxes and checks and for
    // the tests - so neither keeps copies (2026-11-07). Reachable in setup
    // mode too (the restore page). "ranges": {key: [lo, hi]}, keys as in
    // /api/config. pictureMaxH follows the window (calibH) - fetched again
    // when that changes.
    route(Access::Need::Page, "/api/limits", HTTP_GET, [](AsyncWebServerRequest *req) {
        JsonDocument doc;
        doc["startId"] = startId();
        doc["screenW"] = TFT_WIDTH;
        doc["screenH"] = TFT_HEIGHT;
        doc["pictureMaxH"] = DisplayManager::pictureMaxH();
        doc["pictureMaxFrames"] = PICTURE_MAX_FRAMES;
        doc["eventPictureMaxBytes"] = IMAGE_MAX_BYTES;
        doc["iconsMaxBytes"] = CUSTOM_IMAGES_MAX_BYTES;
        doc["logFileMaxBytes"] = DiagnosticLog::MAX_FILE_BYTES;
        doc["maxEvents"] = MAX_EVENTS;
        doc["maxDeletedEvents"] = MAX_DELETED_EVENTS;
        doc["wifiNetworks"] = WIFI_NETWORKS;
        doc["iconMaxChars"] = EVENT_ICON_MAX_CHARS;
        doc["ntpServerSlots"] = NTP_SERVER_SLOTS;
        doc["ntpServerMaxChars"] = NTP_SERVER_MAX_CHARS;
        // Texts, in bytes of UTF-8 (the page counts the same way: data-limit-bytes).
        JsonObject tb = doc["textBytes"].to<JsonObject>();
        tb["name"] = EVENT_NAME_MAX_BYTES;
        tb["projectName"] = PROJECT_NAME_MAX_CHARS;
        tb["wifiSSID"] = WIFI_SSID_MAX_BYTES;
        tb["wifiPassword"] = WIFI_PASSWORD_MAX_CHARS;
        tb["separator"] = SEPARATOR_MAX_BYTES;
        tb["placeSearch"] = PLACE_SEARCH_MAX_BYTES;   // the city search's box
        // What a text already in the clock's files keeps when longer than its limit: as much as its
        // field holds (Storage.cpp Checker, OnClock) - a size of its own, not the limit (2026-11-20, the
        // numbers run: a test took one for the other).
        JsonObject fb = doc["fieldBytes"].to<JsonObject>();
        fb["name"] = (int)sizeof(PersonalEvent::name) - 1;
        fb["separator"] = (int)sizeof(AppConfig::messageSeparator) - 1;
        doc["apPasswordMinChars"] = AP_PASSWORD_MIN_CHARS;
        doc["apPasswordMaxChars"] = AP_PASSWORD_MAX_CHARS;
        doc["mailAddressMaxChars"] = MAIL_ADDRESS_MAX_CHARS;   // update emails (UpdateMail.h)
        doc["mailCodeDigits"] = MAIL_CODE_DIGITS;
        doc["pagePasswordMinChars"] = PAGE_PASSWORD_MIN_CHARS;   // Access.h
        doc["pagePasswordMaxChars"] = PAGE_PASSWORD_MAX_CHARS;
        doc["apOwnPasswordChars"] = AP_OWN_PASSWORD_CHARS;       // a password the clock makes itself
        doc["apOwnPasswordLetters"] = AP_OWN_PASSWORD_LETTERS;
        JsonObject r = doc["ranges"].to<JsonObject>();
        auto put = [&r](const char* key, IntRange v) { JsonArray a = r[key].to<JsonArray>(); a.add(v.lo); a.add(v.hi); };
        for (const char* k : { "brightPct", "nightPct", "dayPct", "roomDarkPct", "roomLightPct" }) put(k, PERCENT_RANGE);
        put("messageDwellSec", MESSAGE_DWELL_SEC_RANGE);
        put("scrollSpeed", SCROLL_SPEED_RANGE);
        put("calibX", CALIB_X_RANGE); put("calibY", CALIB_Y_RANGE);
        put("calibW", CALIB_W_RANGE); put("calibH", CALIB_H_RANGE);
        put("calibTearUs", CALIB_TEAR_US_RANGE);
        put("prayerSwitchDays", PRAYER_SWITCH_DAYS_RANGE);
        put("contentFrequency", CONTENT_FREQUENCY_RANGE);
        put("fontCharGapPx", FONT_CHAR_GAP_RANGE); put("fontWordGapPx", FONT_WORD_GAP_RANGE); put("fontWidthScalePct", FONT_WIDTH_SCALE_RANGE);
        put("warn", EVENT_WARN_DAYS_RANGE);
        put("gYear", EVENT_GREG_YEAR_RANGE); put("hYear", EVENT_HEB_YEAR_RANGE);
        put("debugYear", DEBUG_TIME_YEAR_RANGE);
        put("frameMs", PICTURE_FRAME_MS_RANGE);
        JsonArray types = doc["eventTypes"].to<JsonArray>();
        size_t nTypes;
        const Storage::EventType* et = Storage::eventTypes(nTypes);
        for (size_t k = 0; k < nTypes; k++) { JsonObject o = types.add<JsonObject>(); o["type"] = et[k].type; o["icon"] = et[k].icon; }
        // The Hebrew months as the clock names them (1..12, then Adar II) - the
        // page's calendar grid keeps its own list, checked against this one (sim/web_ui.py).
        JsonArray months = doc["hebrewMonths"].to<JsonArray>();
        for (int m = 1; m <= 13; m++) months.add(JewishDateEngine::getMonthName(m));
        sendJson(req, doc);
    }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // ── /api/texts (GET) ──────────────────────────────────────────────────────
    // Every system message the screen can show, by situation (Texts.h - the one
    // list the screen code uses): tests ask, never copy (the user, 2026-11-20).
    route(Access::Need::Page, "/api/texts", HTTP_GET, [](AsyncWebServerRequest *req) {
        JsonDocument doc;
        Texts::toJson(doc);
        sendJson(req, doc);
    }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // ── /api/tunables (GET) ───────────────────────────────────────────────────
    // The tunables a test or script depends on (Tunables.h: each file marks its
    // own with TUNABLE_SHARED), by their code names - asked, never copied (the
    // user, 2026-11-19). Read only; setup mode too, like /api/limits.
    route(Access::Need::Page, "/api/tunables", HTTP_GET, [](AsyncWebServerRequest *req) {
        JsonDocument doc;
        Tunables::toJson(doc);
        sendJson(req, doc);
    }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // ── /api/debug/log-level (POST) ───────────────────────────────────────────
    // Single enumerated verbosity dial (see LogLevel.h) rather than the
    // earlier one-off Hebcal-only toggle this replaces - deliberately not
    // per-area flags, which would be more to remember and more to get
    // wrong than the benefit is worth for a project this size.

    route(Access::Need::Page, "/api/debug/log-level", HTTP_POST, [](AsyncWebServerRequest *req) {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;   // room first (refusedForRoom())
        // The Settings UI's apiPost() always wraps its payload as a single
        // JSON "body" param (see getBody()/the other /api/* POST handlers
        // above) - NOT individual top-level form fields. A plain
        // req->getParam("level", true) would silently never match anything
        // posted from the browser (only from a raw curl -d "level=..."),
        // so this reads the same way every other JSON-bodied endpoint does.
        String body;
        String level;
        bool persist = false;
        int hours = 0;   // > 0: for this long, then back to info (2026-11-07)
        if (getBody(req, body)) {
            JsonDocument doc;
            if (!deserializeJson(doc, body)) {
                level = doc["level"] | "";
                // doc["persist"] | "0" yields a const char* - comparing that
                // with == "1" compares pointer addresses, not string content,
                // and is never true. Wrap in String first for a real compare.
                persist = String(doc["persist"] | "0") == "1";
                hours = String(doc["hours"] | "0").toInt();
            }
        }
        // A timed level needs the real time: its end is a moment, kept across restarts.
        if (hours > 0 && !NTPManager::isSynced()) {
            WebUI::refuse(req, 409, Texts::answerClockDoesNotKnowTimeYetTryInAMinute);
            return;
        }
        Logging::setLevel(Logging::parseLevelName(level.c_str(), Logging::getLevel()));
        if (hours > 0) persist = true;

        // "persist" is opt-in: without it this only changes the live RAM
        // value, same as always - self-heals back to the saved default on
        // any reboot, including an unplanned one mid-investigation. Only an
        // explicit persist=1 writes it into config.json, so it survives on
        // purpose, not by accident.
        if (persist) {   // not saved: the level stays live until the clock restarts (as without persist)
            const char* name = Logging::levelName(Logging::getLevel());
            int64_t until = hours > 0 ? (int64_t)time(nullptr) + (int64_t)hours * 3600 : 0;
            if (!changeAndSave(req, [&](AppConfig& c) { StringTools::utf8Copy(c.logLevel, name); c.logLevelUntil = until; })) return;
        }
        DiagnosticLog::record("Log", Texts::logLogLevelChangedForDuration, Logging::levelName(Logging::getLevel()),
                              hours > 0 ? (String(Texts::logDurationForPrefix) + hours + " h").c_str() : persist ? "always" : Texts::logDurationUntilRestart);
        req->send(200, "text/plain", String(Texts::answerLogLevelPrefix) + Logging::levelName(Logging::getLevel()) +
                  (hours > 0 ? String(Texts::answerLogLevelCommaFor) + hours + (hours == 1 ? Texts::answerLogLevelHourSingular : Texts::answerLogLevelHoursPlural) : persist ? String(Texts::answerLogLevelCommaAlways) : String(Texts::answerLogLevelCommaUntilClockRestarts)));
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/preview (GET) ────────────────────────────────────────────────────
    // No UI client calls this anymore (2026-10-08 - was the status-popup's
    // "on display now" preview, removed with the popup). Kept as a
    // standalone, curl-able diagnostic endpoint - may be useful again for
    // debugging or a future feature.

    route(Access::Need::Page, "/api/preview", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        JsonDocument doc;
        const auto elements = DisplayManager::getCurrentMessageElements(); // now an independent copy, not a reference into shared state
        String fullMessage;
        for (size_t i = 0; i < elements.size(); ++i) {
            const auto& p = elements[i];
            if (p.type == OnScreenElementType::TEXT) {
                fullMessage += p.content;
            } else {
                fullMessage += "[" + p.content + "]";
            }
            if (i < elements.size() - 1) {
                fullMessage += " * "; // Use a separator for readability
            }
        }
        doc["displayString"] = fullMessage;
        WebUI::sendJson(req, doc); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/events/excel-template (GET) ─────────────────────────────────────
    //
    // The blank events spreadsheet. The settings page's "Download events as
    // Excel" fetches it and writes the current events into it in the browser
    // (keeping its Instructions tab, dropdowns and formatting); "Upload Excel
    // file" reads an edited copy back, also in the browser, and posts the
    // result to /api/events/import. Replaced the PowerShell import/export
    // scripts (2026-10-17) - no scripts, works on any device with a browser.
    route(Access::Need::Page, "/api/events/excel-template", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        req->send(LittleFS, "/tools/JewishClock_Events_Template.xlsx",
                  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/events/list (GET) ────────────────────────────────────────────────
    //
    // Its own named sub-path rather than plain "/api/events", for the same
    // reason as "/api/events/upsert" below - see that comment, and the
    // ESPAsyncWebServer routing gotcha in CLAUDE.md, for why a bare
    // "/api/events" handler of any method is avoided here on purpose.
    route(Access::Need::Page, "/api/events/list", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        JsonDocument doc;
        JsonArray arr = doc.to<JsonArray>();
        // Under the save turn, not EventsLock (2026-12-11, a code review): only the turn's holder changes the
        // list (changeEvents()), so it stands still - and the screen, which reads under EventsLock, doesn't wait
        // for this answer's building (thousands of events, a date conversion each). Saves wait their turn.
        EventsLock::SaveTurn turn;
        for (const auto& e : *g_events) {
            JsonObject ev = arr.add<JsonObject>();
            Storage::eventToJson(e, ev, Storage::EventJson::Page);

            // Hebrew-only events need a Gregorian equivalent for the UI's
            // age display (computeAge() in index.html only knows Gregorian
            // math). Computed here, once, server-side, using the same
            // JewishDateEngine call /api/calendar/convert uses - NOT left
            // to the client to fetch per-event. That was the original
            // design (fetchHebrewOnlyAges() in index.html, one POST per
            // Hebrew-only event) and it measurably stalled page load: with
            // ~26 such events it fired ~26 separate requests, and since
            // every response here carries "Connection: close" (see
            // WebUI::sendJson()), each one paid a fresh TCP handshake,
            // piling up behind Chrome's 6-connections-per-origin limit -
            // a HAR capture showed onLoad at ~2.58s, almost all of it this.
            if (e.hasJewish && !e.hasGregorian && e.jYear > 0 && e.jDay > 0) {
                HebrewDate h = { e.jYear, e.jMonth, e.jDay };
                GregorianDate g = JewishDateEngine::calculateGregorian(h);
                ev["gAgeY"] = g.year;
                ev["gAgeM"] = g.month;
                ev["gAgeD"] = g.day;
            }
        }
        sendJson(req, doc); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/events/delete and /api/events/import ─────────────────────────────
    //
    // Originally these were silently swallowed by a plain "/api/events" POST
    // handler registered earlier - ESPAsyncWebServer treats a registered URI
    // as matching that path OR any deeper sub-path, dispatching to whichever
    // matching handler was registered first, so "/api/events/delete" and
    // "/api/events/import" both got routed into the plain handler instead of
    // their own code (surfaced live as both returning its "Missing body"
    // error). Fixed for good by giving the single-event upsert handler its
    // own name instead - see "/api/events/upsert" below - so there's no
    // longer a plain "/api/events" POST handler for anything here to collide
    // with. Registration order among delete/import/upsert no longer matters;
    // kept in this relative position for readability, not correctness.

    route(Access::Need::Page, "/api/events/delete", HTTP_POST, [&](AsyncWebServerRequest *req)
                 {
        if (refusedForRoom(req, FS_EVENTS_PATH, FS_DELETED_EVENTS_PATH)) return;   // room first (refusedForRoom())
        String id = req->hasParam("id", true) ? req->getParam("id", true)->value()
                  : req->hasParam("id")        ? req->getParam("id")->value()
                  : "";
        if (id.isEmpty()) { WebUI::refuse(req, 400, Texts::answerMissingId); return; }
        // (its text note goes once the delete is saved - below; 2026-12-11, a code review)

        // Into the recycle bin first (2026-11-07: a wrong tap lost an event for
        // good) - restorable with Undo or from the bin until it's emptied.
        EventList bin;
        bool notFound = false, binFull = false;
        String why;
        EventsChange r = changeEvents(true, [&](EventList& list) {
            int idx = -1;
            for (size_t i = 0; i < list.size(); i++) {
                if (strcmp(list[i].id, id.c_str()) == 0) { idx = (int)i; break; }
            }
            if (idx < 0) { notFound = true; return false; }
            Storage::loadEvents(bin, FS_DELETED_EVENTS_PATH);
            if (!psramPushBack(bin, list[idx])) { binFull = true; return false; }   // PSRAM full: nothing deleted (PsramVector.h)
            if ((int)bin.size() > MAX_DELETED_EVENTS) bin.erase(bin.begin(), bin.begin() + (bin.size() - MAX_DELETED_EVENTS));
            list.erase(list.begin() + idx);
            return true;
        }, [&](const EventList& list, String& reason) {   // reason: the `why` above, handed over by changeEvents()
            if (!Storage::saveEvents(bin, FS_DELETED_EVENTS_PATH, &reason)) return false;   // nothing deleted
            if (Storage::saveEvents(list, FS_EVENTS_PATH, &reason)) return true;
            bin.pop_back();   // still in the file: out of the bin again (2026-11-18, see the import)
            Storage::saveEvents(bin, FS_DELETED_EVENTS_PATH);   // failed too: in the bin AND the list - a Restore gives it a new id
            return false;
        }, why);
        if (notFound) { WebUI::refuse(req, 404, Texts::answerEventNotFound); return; }
        if (binFull) r = EventsChange::NoMemory;
        if (r != EventsChange::Saved) { answerEventsNotChanged(req, r, why, 507); return; }
        Storage::clearTextNote("event:" + id);
        removeUnusedImages();
        req->send(200, "text/plain", "Deleted"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── The recycle bin: /api/events/deleted (GET), /api/events/restore,
    //    /api/events/empty-bin (POST) ─────────────────────────────────────────
    // Oldest first, as deleted. Sent from a copy in PSRAM (at most MAX_DELETED_EVENTS - tens of KB), not from
    // the file (2026-12-05): a slow page kept the file open, and a delete meanwhile - its bin saved over it -
    // was refused (EBUSY after FileTools' wait). No room for the copy: from the file, as before.
    route(Access::Need::Page, "/api/events/deleted", HTTP_GET, [](AsyncWebServerRequest *req) {
        if (!Storage::exists(FS_DELETED_EVENTS_PATH)) { req->send(200, "application/json", "[]"); return; }
        File f = LittleFS.open(FS_DELETED_EVENTS_PATH, "r");
        const size_t n = f ? f.size() : 0;
        std::shared_ptr<uint8_t> copy(n ? (uint8_t*)heap_caps_malloc(n, MALLOC_CAP_SPIRAM) : nullptr, heap_caps_free);
        const bool whole = copy && f.read(copy.get(), n) == n;
        if (f) f.close();
        if (!whole) { req->send(LittleFS, FS_DELETED_EVENTS_PATH, "application/json"); return; }
        req->send(req->beginResponse("application/json", n, [copy, n](uint8_t* buf, size_t max, size_t index) -> size_t {
            size_t k = index < n ? std::min(max, n - index) : 0;
            memcpy(buf, copy.get() + index, k);
            return k;
        })); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // id = one event's id, or several separated by commas (Restore selected /
    // Restore all): one save of each file for all of them.
    route(Access::Need::Page, "/api/events/restore", HTTP_POST, [](AsyncWebServerRequest *req) {
        if (refusedForRoom(req, FS_EVENTS_PATH, FS_DELETED_EVENTS_PATH)) return;   // room first (refusedForRoom())
        String ids = req->hasParam("id", true) ? req->getParam("id", true)->value() : "";
        if (ids.isEmpty()) { WebUI::refuse(req, 400, Texts::answerMissingId); return; }
        EventList bin;
        bool full = false, noMemory = false;
        int restored = 0;
        std::vector<int> taken;   // bin indexes restored
        String why;
        EventsChange r = changeEvents(true, [&](EventList& list) {
            Storage::loadEvents(bin, FS_DELETED_EVENTS_PATH);
            const size_t before = list.size();
            for (int start = 0; start <= (int)ids.length(); ) {
                int comma = ids.indexOf(',', start);
                if (comma < 0) comma = ids.length();
                String id = ids.substring(start, comma);
                id.trim();
                start = comma + 1;
                if (id.isEmpty()) continue;
                int idx = -1;
                for (int i = (int)bin.size() - 1; i >= 0; i--)
                    if (strcmp(bin[i].id, id.c_str()) == 0 && std::find(taken.begin(), taken.end(), i) == taken.end()) { idx = i; break; }
                if (idx < 0) continue;
                if ((int)list.size() >= MAX_EVENTS) { full = true; break; }
                PersonalEvent ev = bin[idx];
                for (const auto& e : list) if (strcmp(e.id, ev.id) == 0) {   // its id taken meanwhile (an import)
                    StringTools::utf8Copy(ev.id, Storage::generateEventId(list).c_str());
                    break;
                }
                if (!psramPushBack(list, ev)) { noMemory = true; return false; }   // PSRAM full: none restored (PsramVector.h)
                taken.push_back(idx);
            }
            restored = (int)(list.size() - before);
            return restored > 0;
        }, [&](const EventList& list, String& reason) {   // reason: the `why` above, handed over by changeEvents()
            if (!saveEventsFile(list, reason)) return false;
            std::sort(taken.begin(), taken.end());
            for (int i = (int)taken.size() - 1; i >= 0; i--) bin.erase(bin.begin() + taken[i]);
            Storage::saveEvents(bin, FS_DELETED_EVENTS_PATH);
            return true;
        }, why);
        if (noMemory) r = EventsChange::NoMemory;
        if (r == EventsChange::Unchanged) {
            if (full) WebUI::refuse(req, 507, Texts::answerEventListIsFull);
            else WebUI::refuse(req, 404, Texts::answerEventNotInRecycleBin);
            return;
        }
        if (r != EventsChange::Saved) { answerEventsNotChanged(req, r, why, 507); return; }
        DiagnosticLog::record("Events", Texts::logEventsRestoredFromRecycleBin, restored);
        req->send(200, "text/plain", full ? Texts::fill(Texts::answerRestoredEventListFull, String(restored))
                                          : restored > 1 ? Texts::fill(Texts::answerRestoredEventCount, String(restored)) : String(Texts::answerRestored));
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    route(Access::Need::Page, "/api/events/empty-bin", HTTP_POST, [](AsyncWebServerRequest *req) {
        EventList bin;
        bool ok;
        {
            EventsLock::SaveTurn turn;   // the bin is one of the events' files (EventsLock.h SaveTurn)
            Storage::loadEvents(bin, FS_DELETED_EVENTS_PATH);
            ok = !Storage::exists(FS_DELETED_EVENTS_PATH) || Storage::remove(FS_DELETED_EVENTS_PATH);
        }
        if (!ok) { WebUI::refuse(req, 500, Texts::answerCouldNotEmptyRecycleBin); return; }
        removeUnusedImages();   // their pictures, if no event uses them
        DiagnosticLog::record("Events", Texts::logRecycleBinEmptied, (int)bin.size());
        req->send(200, "text/plain", "Emptied"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/images/upload, /api/images/list, /api/images/get ────────────────
    // The picture library (ImageLibrary.h). Each under its own sub-path, none
    // on a bare "/api/images" (see the routing gotcha in CLAUDE.md).
    //
    // upload (POST, one file): the event form makes the BMP in the browser;
    // the clock checks it, names it by its CRC-32 and keeps one copy of each
    // picture - uploading one that is already there just returns its id.
    // Refused up front if it wouldn't fit while leaving room for updates.
    // Written to a temp file and renamed once checked. Replies {"id": "..."};
    // the event then refers to that id (upsert / import "image").
    route(Access::Need::Page, "/api/images/upload", HTTP_POST,
        [](AsyncWebServerRequest *req) {
            UploadSlot* up = s_imageUploads.find(req);
            if (up && up->file) up->file.close();
            ImageInfo info;
            String error = !up ? String(s_imageUploads.noSlotWhy()) : up->refused;
            if (!error.length() && !readImageInfo(up->tmp.c_str(), info)) error = Texts::answerNotAPictureClockCanShow;
            // One still picture only (2026-10-21): animations take too much of the clock's space.
            if (!error.length() && info.frames > 1) error = Texts::answerOnlyStillPictureAnimationsTakeTooMuchRoom;
            String id = ImageLibrary::idFromCrc(up ? up->crc : 0), path = imagePath(id.c_str());
            bool existed = false;
            if (!error.length()) {
                LittleFS.mkdir(FS_IMAGE_DIR);
                existed = LittleFS.exists(path);
                if (!existed && !FileTools::rename(up->tmp, path)) error = Texts::answerCouldNotSaveThePicture;
            }
            s_imageUploads.finish(up);
            if (error.length()) { WebUI::refuse(req, 400, error); return; }
            ImageLibrary::uploaded(id);   // not "unused" before its event is saved (ImageLibrary.h)
            // Into memory now: the list and downloads come from there. A "missing"
            // the screen noted while the file was gone (the same picture removed and
            // added again - an own icon after delete + import, 2026-11-10) goes first.
            if (!DisplayManager::hasImage(path.c_str())) DisplayManager::forgetImage(path.c_str());
            DisplayManager::isImageUsable(path.c_str());
            DiagnosticLog::record("Images", Texts::logPictureStoredWithSizeDetails, id.c_str(),
                                  existed ? Texts::logPictureAlreadyThere : "added", info.width, info.height, info.frames, (unsigned)info.bytes);
            req->send(200, "application/json", "{\"id\":\"" + id + "\",\"existed\":" + (existed ? "true" : "false") + "}");
        },
        [](AsyncWebServerRequest *req, String filename, size_t index, uint8_t *data, size_t len, bool final) {
            UploadSlot* up = !index ? s_imageUploads.start(req) : s_imageUploads.find(req);
            if (!up) return;   // all slots taken: the end refuses it (UPLOAD_BUSY)
            if (!index) {
                if (req->contentLength() > IMAGE_MAX_BYTES) up->refused = Texts::answerPictureFileTooBig;
                else ImageLibrary::hasRoomFor(req->contentLength(), &up->refused);
                openUploadFile(*up);
            }
            if (up->file) {
                if (up->file.write(data, len) != len) { up->refused = Texts::answerClockCouldNotStoreThePicture; up->file.close(); }
                up->crc = ImageLibrary::crc32(up->crc, data, len);
            }
            if (final && up->file) up->file.close();
        }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // list (GET): every picture, for the event form's "from the clock" choice.
    // From the screen's memory, not the files (see /api/builtin/list).
    route(Access::Need::Page, "/api/images/list", HTTP_GET, [](AsyncWebServerRequest *req) {
        JsonDocument doc;
        JsonArray arr = doc.to<JsonArray>();
        const String dirPrefix = FS_IMAGE_DIR "/";
        for (const auto& im : DisplayManager::imagesIn(dirPrefix.c_str())) {
            String id = im.path.substring(dirPrefix.length(), im.path.length() - 4);   // "/images/1a2b3c4d.bmp" -> "1a2b3c4d"
            if (!ImageLibrary::isValidId(id.c_str())) continue;
            JsonObject o = arr.add<JsonObject>();
            o["id"] = id; o["w"] = im.frameWidth; o["h"] = im.height;
            o["frames"] = im.frames; o["frameMs"] = im.frameMs; o["bytes"] = im.fileSize;
            int users = 0;
            EventsLock::take();
            for (const auto& e : *g_events) if (id == e.image || id == e.iconImage) users++;
            EventsLock::give();
            o["usedBy"] = users;
        }
        sendJson(req, doc); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // room (GET): bytes of pictures that still fit (ImageLibrary::roomLeft()).
    route(Access::Need::Page, "/api/images/room", HTTP_GET, [](AsyncWebServerRequest *req) {
        req->send(200, "application/json", "{\"leftBytes\":" + String((unsigned)ImageLibrary::roomLeft()) + "}");
    }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // get (GET ?id=): the picture file itself.
    route(Access::Need::Page, "/api/images/get", HTTP_GET, [](AsyncWebServerRequest *req) {
        String id = req->hasParam("id") ? req->getParam("id")->value() : "";
        AsyncWebServerResponse* res = ImageLibrary::isValidId(id.c_str()) ? imageResponse(req, imagePath(id.c_str())) : nullptr;
        if (!res) { WebUI::refuse(req, 404, Texts::answerNoSuchPicture); return; }
        res->addHeader("Cache-Control", "max-age=31536000, immutable");   // an id is a content checksum: never changes
        req->send(res); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);


    // ── /api/builtin/list, /get, /upload, /reset ──────────────────────────────
    // The clock's own pictures (/IMG: candles, Havdalah, parasha, Mishna, the
    // event icons) and the family's replacements for them (FS_CUSTOM_DIR,
    // Settings > Pictures, 2026-10-21). A replacement may be a short animation;
    // all of them together up to CUSTOM_IMAGES_MAX_BYTES. ?name= is the
    // picture's name ("Candles"), checked against /IMG.
    route(Access::Need::Page, "/api/builtin/list", HTTP_GET, [](AsyncWebServerRequest *req) {
        // From the screen's memory, which holds every one of these pictures
        // (DisplayManager::imagesIn()) - reading the 28 files' headers took
        // 0.9 s and froze the screen meanwhile (2026-10-22).
        JsonDocument doc;
        JsonObject root = doc.to<JsonObject>();
        auto defaults = DisplayManager::imagesIn("/IMG/");
        auto customs  = DisplayManager::imagesIn(FS_CUSTOM_DIR "/");
        size_t used = 0;
        for (const auto& c : customs) used += c.fileSize;
        root["maxBytes"] = CUSTOM_IMAGES_MAX_BYTES;
        root["usedBytes"] = used;
        JsonArray arr = root["pictures"].to<JsonArray>();
        for (const auto& d : defaults) {
            String n = d.path.substring(5, d.path.length() - 4);   // "/IMG/Candles.bmp" -> "Candles"
            JsonObject o = arr.add<JsonObject>();
            o["name"] = n; o["w"] = d.frameWidth; o["h"] = d.height; o["frames"] = d.frames;
            for (const auto& c : customs) {
                if (c.path != customImagePath(n.c_str())) continue;
                o["custom"] = true; o["customFrames"] = c.frames; o["customBytes"] = c.fileSize;
            }
        }
        sendJson(req, doc); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // get (GET ?name=&which=default|custom): the picture file.
    route(Access::Need::Page, "/api/builtin/get", HTTP_GET, [](AsyncWebServerRequest *req) {
        String name = req->hasParam("name") ? req->getParam("name")->value() : "";
        bool custom = req->hasParam("which") && req->getParam("which")->value() == "custom";
        AsyncWebServerResponse* res = isBuiltinName(name)
            ? imageResponse(req, custom ? customImagePath(name.c_str()) : String("/IMG/") + name + ".bmp") : nullptr;
        if (!res) { WebUI::refuse(req, 404, Texts::answerNoSuchPicture); return; }
        req->send(res); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // upload (POST ?name=, one file): checked, then put in place of the
    // previous replacement (temp file + rename).
    route(Access::Need::Page, "/api/builtin/upload", HTTP_POST,
        [](AsyncWebServerRequest *req) {
            UploadSlot* up = s_customUploads.find(req);   // none: no file came with it, or every slot busy
            if (up && up->file) up->file.close();
            ImageInfo info;
            String error = !up ? String(s_customUploads.noSlotWhy()) : up->refused;
            if (!error.length() && !readImageInfo(up->tmp.c_str(), info)) error = Texts::answerNotAPictureClockCanShow;
            String name = up ? up->name : String();
            String path = customImagePath(name.c_str());
            if (!error.length()) {
                LittleFS.mkdir(FS_CUSTOM_DIR);
                FileTools::remove(path);
                if (!FileTools::rename(up->tmp, path)) error = Texts::answerCouldNotSaveThePicture;
            }
            s_customUploads.finish(up);
            if (error.length()) { WebUI::refuse(req, 400, error); return; }
            DisplayManager::forgetImage(path.c_str());
            DisplayManager::isImageUsable(path.c_str());   // the new one into memory now: the lists come from there
            // A slide showing it measured again: the new one may be wider or narrower (2026-12-11, a code review:
            // the old width stayed until the slide's text changed)
            MessageAggregator::forceRefresh();
            DiagnosticLog::record("Images", Texts::logIconReplacedWithSizeDetails, name.c_str(),
                                  info.width, info.height, info.frames, (unsigned)info.bytes);
            req->send(200, "text/plain", Texts::answerIconReplaced);
        },
        [](AsyncWebServerRequest *req, String filename, size_t index, uint8_t *data, size_t len, bool final) {
            UploadSlot* up = !index ? s_customUploads.start(req) : s_customUploads.find(req);
            if (!up) return;   // all slots taken: the end refuses it (UPLOAD_BUSY)
            if (!index) {
                up->name = req->hasParam("name") ? req->getParam("name")->value() : "";
                size_t size = req->contentLength();
                size_t others = customImagesBytes(up->name.c_str());
                if (!isBuiltinName(up->name)) up->refused = Texts::answerNoSuchPicture;
                else if (others + size > CUSTOM_IMAGES_MAX_BYTES)
                    up->refused = Texts::fill(Texts::answerReplacedIconsTooBig, String(CUSTOM_IMAGES_MAX_BYTES / 1024),
                                              String((CUSTOM_IMAGES_MAX_BYTES - others) / 1024));
                else ImageLibrary::hasRoomFor(size, &up->refused);
                openUploadFile(*up);
            }
            if (up->file && up->file.write(data, len) != len) { up->refused = Texts::answerClockCouldNotStoreThePicture; up->file.close(); }
            if (final && up->file) up->file.close();
        }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // reset (POST ?name=): back to the clock's own picture.
    route(Access::Need::Page, "/api/builtin/reset", HTTP_POST, [](AsyncWebServerRequest *req) {
        String name = req->hasParam("name") ? req->getParam("name")->value() : "";
        if (!isBuiltinName(name)) { WebUI::refuse(req, 404, Texts::answerNoSuchPicture); return; }
        String path = customImagePath(name.c_str());
        // not removed (logged by FileTools): said, never "back to the clock's own" (2026-12-11, a code review)
        if (LittleFS.exists(path) && !FileTools::remove(path)) { WebUI::refuse(req, 500, Texts::answerReplacedIconCouldNotBeRemovedTryAgain); return; }
        DisplayManager::forgetImage(path.c_str());
        MessageAggregator::forceRefresh();   // a slide with it measured again: the clock's own may be wider or narrower
        DiagnosticLog::record("Images", Texts::logIconBackToClocksOwnPicture, name.c_str());
        req->send(200, "text/plain", Texts::answerBackToClocksOwnIcon); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);
    // Backs the UI's "Import Events" button, kept separate from the
    // single-event upsert below because it's a different operation: that
    // button replaces the WHOLE list from a file (matching what "Export
    // Events" produces), not one record. Builds the full replacement list
    // before touching *g_events at all, for the same reason as upsert - a
    // bad file must never leave a half-replaced list.
    // ── /api/update/check and /api/update/install (POST): Settings' "Check now" / "Install now"
    route(Access::Need::Page, "/api/update/check", HTTP_POST, [](AsyncWebServerRequest *req)
                 {
        // The feed asked to wait (GitHub's 429 / rate limit): a press doesn't ask it anyway (2026-12-11, a code review)
        if (long waitS = OnlineUpdate::feedHoldS()) {
            String why = Texts::fill(Texts::answerUpdateFeedAsksToWaitTryAgainInMinutes, String((waitS + 59) / 60));
            AsyncWebServerResponse* r = req->beginResponse(429, "text/plain", why);
            WebUI::logRefusal(req, 429, why);
            r->addHeader("Retry-After", String(waitS));
            req->send(r);
            return;
        }
        OnlineUpdate::checkNow(); req->send(200, "text/plain", "OK"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);
    route(Access::Need::Page, "/api/update/install", HTTP_POST, [](AsyncWebServerRequest *req) {
        if (!OnlineUpdate::status().available.length()) { WebUI::refuse(req, 400, Texts::answerNoNewerVersionKnownCheckFirst); return; }
        OnlineUpdate::installNow();
        req->send(200, "text/plain", "OK"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/update/key-set (POST {"key": HEX}): Settings' "Paste a key" - a new signing key
    // (UpdateKeyState.h); replaces the one there, its id shown on the page first
    route(Access::Need::Screen, "/api/update/key-set", HTTP_POST, [](AsyncWebServerRequest *req) {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;   // room first (refusedForRoom())
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        String was = UpdateKeyState::id();
        String hex = UpdateKeyState::canonical(doc["key"] | "");
        String id = UpdateKeyState::idOfHex(hex.c_str());
        if (!id.length() || hex.length() >= sizeof(g_cfg->updateKey)) { WebUI::refuse(req, 400, Texts::answerNotAnUpdateKey); return; }
        // Saved before "OK" (2026-12-11, a code review: a save later on a still screen could be lost, the
        // page having said OK); not saved = the key in use stays
        if (!changeAndSave(req, [&](AppConfig& c) { StringTools::utf8Copy(c.updateKey, hex.c_str()); })) return;
        UpdateKeyState::use(hex.c_str());
        DiagnosticLog::record("OTA", Texts::logUpdateKeyPastedInSettings, id.c_str(), was.length() ? was.c_str() : "none");
        req->send(200, "text/plain", "OK"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);
    // ── /api/update/key-id (POST {"key": HEX}): the short id of a key being pasted in Settings ("" = not a key)
    route(Access::Need::Page, "/api/update/key-id", HTTP_POST, [](AsyncWebServerRequest *req) {
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        req->send(200, "text/plain", UpdateKeyState::idOfHex(doc["key"] | "")); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // ── Update emails (UpdateMail.h): /api/mail/code {"address"} sends a code there, /api/mail/confirm
    // {"code"} confirms it, /api/mail/stop ends them. 400 + the reason in the clock's words; the
    // service's answer comes in /api/status "mail" (the page shows its message).
    route(Access::Need::Page, "/api/mail/code", HTTP_POST, [](AsyncWebServerRequest *req) {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;   // room first (refusedForRoom())
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        String why = UpdateMail::startCode(*g_cfg, doc["address"] | "");
        if (why.length()) { WebUI::refuse(req, 400, why); return; }
        req->send(200, "text/plain", "OK"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);
    route(Access::Need::Page, "/api/mail/confirm", HTTP_POST, [](AsyncWebServerRequest *req) {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        String why = UpdateMail::confirm(*g_cfg, doc["code"] | "");
        if (why.length()) { WebUI::refuse(req, 400, why); return; }
        req->send(200, "text/plain", "OK"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);
    route(Access::Need::Page, "/api/mail/stop", HTTP_POST, [](AsyncWebServerRequest *req) {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;
        String failed = UpdateMail::stop(*g_cfg);
        if (failed.length()) { WebUI::refuse(req, 500, failed); return; }   // not saved: nothing stopped, the page says why
        req->send(200, "text/plain", "OK"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/update/failed-seen (POST): "OK, seen" under a failed update's notice - the
    // screen and Settings stop saying it (Updater::failedUpdateSeen())
    route(Access::Need::Page, "/api/update/failed-seen", HTTP_POST, [](AsyncWebServerRequest *req)
                 { Updater::failedUpdateSeen(); req->send(200, "text/plain", "OK"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/problems/seen (POST {"which": Problems::key(), "tag"}): Settings' "OK, seen" (or "OK, seen all") under one
    // problem the clock found by itself - every occurrence the page showed; off the screen; the screen's "Error - see
    // Settings" goes once every problem is seen or put right (the user, 2026-11-15). Settings lists a lasting one until
    // put right (Problems.h).
    route(Access::Need::Page, "/api/problems/seen", HTTP_POST, [](AsyncWebServerRequest *req) {
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        Problems::Kind kind;
        if (!Problems::kindOf(doc["which"] | "", kind)) { WebUI::refuse(req, 400, Texts::answerUnknownProblem); return; }
        // the occurrences the page showed (their number): one that happened since, or a problem gone, is refused,
        // and the page shows the problems again (2026-12-06: Tuesday's page marked Wednesday's)
        if (!Problems::seen(kind, doc["tag"] | 0u)) { WebUI::refuse(req, 409, Texts::answerProblemChangedSinceShown); return; }
        if (kind == Problems::Kind::Lost) Storage::lostNoteSeen();   // its NVS note goes with it
        req->send(200, "text/plain", "OK"); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/events/check (POST): what an import of these events would say - nothing changes
    route(Access::Need::Page, "/api/events/check", HTTP_POST, [](AsyncWebServerRequest *req)
                 {
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body) || !doc.is<JsonArray>()) { WebUI::refuse(req, 400, Texts::answerInvalidJsonArray); return; }
        JsonArrayConst arr = doc.as<JsonArrayConst>();
        JsonDocument resp;
        String blankRows;
        eventListProblems(arr, min((int)arr.size(), MAX_EVENTS), resp["problems"].to<JsonArray>(), blankRows);
        sendJson(req, resp); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // readable (GET ?madeBy=): can this version read a file made by that version? {"problem": ""}
    // = yes. The page asks before offering an import or restore; both refuse by themselves too.
    route(Access::Need::Page, "/api/data/readable", HTTP_GET, [](AsyncWebServerRequest *req) {
        JsonDocument d;
        d["version"] = FIRMWARE_VERSION;
        d["problem"] = VersionRule::dataProblem(FIRMWARE_VERSION, req->hasParam("madeBy") ? req->getParam("madeBy")->value() : String(), Texts::answerThisFileSubject);
        sendJson(req, d); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    route(Access::Need::Screen, "/api/events/import", HTTP_POST, [&](AsyncWebServerRequest *req)
                 {
        if (refusedForRoom(req, FS_EVENTS_PATH)) return;   // room first (refusedForRoom())
        const AsyncWebParameter* p = req->getParam("body", true);
        if (!p) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }
        // ?madeBy=: the version that made the Excel file (the page reads it from the file) - VersionRule.h
        String tooNew = VersionRule::dataProblem(FIRMWARE_VERSION, req->hasParam("madeBy") ? req->getParam("madeBy")->value() : String(), Texts::answerThisFileSubject);
        if (tooNew.length()) { WebUI::refuse(req, 400, Texts::answerNotImportedNothingChangedThenReasons + tooNew + "."); return; }

        JsonDocument doc;
        if (deserializeJson(doc, p->value()) || !doc.is<JsonArray>()) {
            WebUI::refuse(req, 400, Texts::answerInvalidJsonArray);
            return;
        }

        JsonArray arr = doc.as<JsonArray>();
        int count = min((int)arr.size(), MAX_EVENTS);

        // All-or-nothing like the rest of import: a nameless row rejects the
        // whole file, with every offending row listed, before anything changes.
        String blankRows;
        JsonDocument refusal;   // every problem, each with its place in the list (the page: its Excel row and columns)
        JsonArray problems = refusal["problems"].to<JsonArray>();
        eventListProblems(arr, count, problems, blankRows);
        if (blankRows.length()) {
            WebUI::refuse(req, 400, Texts::fill(Texts::answerImportRefusedEventsHaveNoName, blankRows));
            return;
        }
        if (problems.size()) {   // same as a nameless row: all or nothing, every problem said (2026-11-13; dates 2026-11-14)
            refusal["saved"] = false;
            refusal["error"] = Texts::answerNotImportedNothingChanged;
            String out;
            serializeJson(refusal, out);
            WebUI::refuse(req, 400, out, "application/json");
            return;
        }
        size_t freeSpiram  = heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
        size_t totalSpiram = heap_caps_get_total_size(MALLOC_CAP_SPIRAM);
        float freePct = totalSpiram ? (100.0f * freeSpiram / totalSpiram) : 100.0f;
        if (freePct < EVENTS_PSRAM_REFUSE_PCT) {
            WebUI::refuse(req, 400, Texts::fill(Texts::answerImportRefusedExtraMemoryLow, String(freePct, 1), String(EVENTS_PSRAM_REFUSE_PCT, 0)));
            return;
        }

        EventList imported;
        JsonDocument respDoc;
        JsonArray warnings = respDoc["warnings"].to<JsonArray>();

        // The percentage-free check above is a point-in-time heuristic, not
        // a hard guarantee against PSRAM fragmentation - PsramAllocator
        // (PsramVector.h) still throws std::bad_alloc if growth genuinely
        // fails despite it passing. Caught here instead of crashing: on
        // failure the real event list (g_events, untouched until after this
        // whole block succeeds) is unaffected either way.
        try {
            imported.reserve(count);
            for (int i = 0; i < count; i++) {
                JsonObject in = arr[i];
                PersonalEvent ev = parseEventFields(in);
                autoFillMissingCalendarSide(ev);

                // Always mint a fresh id, ignoring any "id" in the input - this
                // is import's whole point: it's meant for hand-merged/handcrafted
                // files (export current, combine with other records in a text
                // editor, reimport), and trusting a hand-edited id risks two
                // distinct records sharing one by accident (e.g. a copy-pasted
                // event whose id never got changed) - import never treats two
                // records as "the same event" by id, only loadEvents() does.
                StringTools::utf8Copy(ev.id, Storage::generateEventId(imported).c_str());

                const char* name = ev.name[0] ? ev.name : Texts::answerUnnamedEvent;
                String detail;
                if (!validateHebrewGregorianCombination(ev, detail)) {
                    JsonObject w = warnings.add<JsonObject>();
                    w["name"] = name;
                    w["detail"] = detail;
                    w["index"] = i;   // its place in the list sent: the page knows its Excel row
                }
                imported.push_back(ev);
            }
        } catch (const std::bad_alloc&) {
            WebUI::refuse(req, 400, Texts::answerNotImportedRanOutOfExtraMemoryExistingEventsUnchanged);
            return;
        }

        int savedCount = 0, replaced = 0;
        String why;
        // Pictures come along by id ("image"; the page uploads the file's
        // pictures first). Unused ones are NOT removed here - Undo may need
        // them; see removeUnusedImages().
        // Moved in, not copied (no third list in PSRAM); the live list is replaced only once the file
        // has the new one - the clock never shows events its file doesn't have (2026-11-18: it did,
        // until the next restart, after a failed save on a full flash).
        EventsChange r = changeEvents(false, [&](EventList& list) {
            replaced = (int)g_events->size();   // read under the save turn: nothing changes it meanwhile
            list.swap(imported);
            savedCount = (int)list.size();
            return true;
        }, saveEventsFile, why);
        if (r != EventsChange::Saved) { answerEventsNotChanged(req, r, why, 507); return; }
        Storage::clearTextNotes("event:");   // the whole list was replaced - once saved (2026-12-11, a code review)
        respDoc["saved"] = true;
        respDoc["count"] = savedCount;
        // In the log for good: an import replaces every event (2026-12-02; logged nothing before)
        DiagnosticLog::record("WEB", Texts::logExcelImportDone,
                              req->client()->remoteIP().toString().c_str(), savedCount, replaced, (unsigned)warnings.size(),
                              req->hasParam("madeBy") ? req->getParam("madeBy")->value().c_str() : Texts::logAnUnnamedVersion);
        sendJson(req, respDoc); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // ── /api/events/upsert (POST) - upsert a single event ────────────────────
    //
    // Deliberately its own sub-path, not plain "/api/events" - with every
    // POST handler under "/api/events/" living on a distinct segment, no
    // handler's URI is ever a strict prefix of another's, which is what
    // actually caused the delete/import routing bug the registration-order
    // comments above describe. (Registering a plain "/api/events" POST
    // handler would still collide with "/api/events/delete" etc. regardless
    // of order - the fix here is giving upsert its own name, not just
    // ordering around the collision.)
    //
    // The client sends one event object (optionally carrying an "id" from a
    // prior GET, when editing). This builds and validates the candidate
    // record FIRST, entirely separately from the live vector - only once
    // it's known good does it either replace an existing entry in place (by
    // index, preserving display order) or append a new one. That ordering
    // means a bad request can never leave an existing event half-replaced,
    // and a failed validation can never lose data.
    route(Access::Need::Page, "/api/events/upsert", HTTP_POST, [&](AsyncWebServerRequest *req)
                 {
        if (refusedForRoom(req, FS_EVENTS_PATH)) return;   // room first (refusedForRoom())
        const AsyncWebParameter* p = req->getParam("body", true);
        if (!p) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }

        JsonDocument doc;
        if (deserializeJson(doc, p->value())) {
            WebUI::refuse(req, 400, Texts::answerInvalidJson);
            return;
        }
        JsonObject in = doc.as<JsonObject>();
        if (isBlankName(in["name"] | "")) {
            // The Settings page blocks this itself; this is the backstop for
            // any other client. The page shows this text in its toast.
            WebUI::refuse(req, 400, Texts::answerEventNeedsName);
            return;
        }
        {   // the page stops typing at the limits; a backstop for other clients
            std::vector<Storage::TextNote> tooLong;
            Storage::eventProblems(in, 0, Storage::TextMode::Change, tooLong);
            if (!tooLong.empty()) { WebUI::refuse(req, 400, Storage::joinTexts(tooLong)); return; }   // the page says "Not saved: "
        }
        PersonalEvent ev = parseEventFields(in);
        autoFillMissingCalendarSide(ev);
        const char* name = ev.name;

        JsonDocument respDoc;
        JsonArray warnings = respDoc["warnings"].to<JsonArray>();

        // (A Hebrew date without its month: refused by eventProblems() above - web_ui refusals.)

        // Two dates that never meet are refused, not saved with a warning
        // (2026-11-07: "Saved." plus a cryptic note left a wrong event behind).
        // The page checks dates with a year itself; this catches the rest,
        // e.g. 5 January + 5 Nisan without years. Excel import still saves and
        // warns: its result lists the flagged rows, with Undo.
        String detail;
        if (!validateHebrewGregorianCombination(ev, detail)) {
            WebUI::refuse(req, 400, detail);
            return;
        }

        // A client-provided id that no longer matches any live event (e.g.
        // it was deleted elsewhere since the edit form was opened) is NOT
        // silently treated the same as "no id" - idNotFound tells the
        // caller their edit was saved as a new event rather than
        // overwriting what they thought they were editing.
        String clientId = in["id"] | "";
        bool idNotFound = false, psramRefused = false;
        // A new event (or a stale/unknown id) grows the list in PSRAM, which -
        // unlike MAX_EVENTS - is a real, shared, finite resource (see its
        // threshold comments in Config.h), so it's checked before the growth.
        // Measured before the change's copy of the list exists: the copy is
        // gone again when the request ends, the thresholds are about what stays.
        size_t freeSpiram  = heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
        size_t totalSpiram = heap_caps_get_total_size(MALLOC_CAP_SPIRAM);
        const float freePct = totalSpiram ? (100.0f * freeSpiram / totalSpiram) : 100.0f;

        String why;
        EventsChange r = changeEvents(true, [&](EventList& list) {
            int existingIdx = -1;
            if (clientId.length()) {
                for (size_t i = 0; i < list.size(); i++) {
                    if (strcmp(list[i].id, clientId.c_str()) == 0) { existingIdx = (int)i; break; }
                }
            }
            idNotFound = clientId.length() > 0 && existingIdx < 0;
            if (existingIdx >= 0) {
                StringTools::utf8Copy(ev.id, clientId.c_str());
                list[existingIdx] = ev;
                return true;
            }
            if (freePct < EVENTS_PSRAM_REFUSE_PCT) { psramRefused = true; return false; }
            if (freePct < EVENTS_PSRAM_WARN_PCT) {
                JsonObject w = warnings.add<JsonObject>();
                w["name"] = name;
                w["detail"] = Texts::fill(Texts::answerSavedButExtraMemoryLow, String(freePct, 1));
            }
            StringTools::utf8Copy(ev.id, Storage::generateEventId(list).c_str());
            // The PSRAM_REFUSE_PCT check above is a point-in-time heuristic,
            // not a hard guarantee against fragmentation - PsramAllocator
            // (PsramVector.h) still throws std::bad_alloc if growth genuinely
            // fails despite it passing (changeEvents(): NoMemory, nothing changed).
            if (!psramPushBack(list, ev)) throw std::bad_alloc();
            return true;
        }, saveEventsFile, why);
        if (psramRefused) {
            JsonObject w = warnings.add<JsonObject>();
            w["name"] = name;
            w["detail"] = Texts::fill(Texts::answerEventNotSavedExtraMemoryLow, String(freePct, 1), String(EVENTS_PSRAM_REFUSE_PCT, 0));
            respDoc["saved"] = false;
            sendJson(req, respDoc);
            return;
        }
        if (r != EventsChange::Saved) { answerEventsNotChanged(req, r, why, 400); return; }
        // Saved again, its texts checked above: its note goes - once saved (2026-12-11, a code review)
        if (clientId.length() && !idNotFound) Storage::clearTextNote("event:" + clientId);
        removeUnusedImages();   // the picture this event had before, if nothing else uses it
        respDoc["saved"] = true;
        respDoc["id"] = ev.id;
        respDoc["idNotFound"] = idNotFound;
        sendJson(req, respDoc); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/wifi/connect (POST {"network": 1..3}) ───────────────────────────
    // "Connect" on the page: join that known network now (it then becomes
    // the one tried first). The reply goes out before the move; if it's
    // another network, the page loses the clock until it's on that one too.

    route(Access::Need::Page, "/api/wifi/connect", HTTP_POST, [](AsyncWebServerRequest *req) {
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }
        int slot = (doc["network"] | 0) - 1;
        if (slot < 0 || slot >= WIFI_NETWORKS || !wifiSsidAt(*g_cfg, slot)[0]) { WebUI::refuse(req, 400, Texts::answerNoSuchNetwork); return; }
        // The ask's number in X-Work-Ask: its answer is /api/status "wifiConnect" (on that network, or why not)
        const uint32_t ask = WiFiManager::requestConnect(slot);
        AsyncWebServerResponse* r = req->beginResponse(200, "text/plain", String(Texts::answerConnectingToNetworkPrefix) + wifiSsidAt(*g_cfg, slot) + "\"...");
        r->addHeader("X-Work-Ask", String(ask));
        req->send(r); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/wifi/networks (GET, ?rescan=1) ──────────────────────────────────
    // Networks heard on the air, for "Add/Change network": {"status":
    // "scanning"} until a list is ready (ask again), then {"status":"done",
    // "networks":[{ssid,rssi,secure}...]}, strongest first. See
    // WiFiManager::heardNetworks().

    route(Access::Need::Page, "/api/wifi/networks", HTTP_GET, [](AsyncWebServerRequest *req) {
        std::vector<WiFiManager::HeardNetwork> heard;
        JsonDocument doc;
        if (!WiFiManager::heardNetworks(heard, req->hasParam("rescan"))) {
            doc["status"] = "scanning";
        } else {
            doc["status"] = "done";
            JsonArray arr = doc["networks"].to<JsonArray>();
            for (const auto& h : heard) {
                JsonObject o = arr.add<JsonObject>();
                o["ssid"] = h.ssid;
                o["rssi"] = h.rssi;
                o["secure"] = h.secure;
            }
        }
        sendJson(req, doc); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/wifi/forget (POST) ───────────────────────────────────────────────

    route(Access::Need::Page, "/api/wifi/forget", HTTP_POST, [&](AsyncWebServerRequest *req)
                 {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;   // room first (refusedForRoom())
        CLOCK_LOGF("WebUI", Texts::logForgettingAllWifiCredentialsAndRebooting);
        bool saved = changeAndSave(req, [](AppConfig& c) {
            for (int i = 0; i < WIFI_NETWORKS; i++) {
                wifiSsidAt(c, i)[0]     = '\0';
                wifiPasswordAt(c, i)[0] = '\0';
            }
            c.wifiLastNetwork = -1;
            // Their places too. Directly, not via Location::forgetPlace(): the
            // clock restarts right after this reply, before the main loop would.
            memset(c.places, 0, sizeof(c.places));
        });
        if (!saved) return;   // not saved: networks as they were, no restart
        DiagnosticLog::record("WIFI", Texts::logEveryNetworkForgottenInSettingsRestartingIntoSetupMode);
        req->send(200, "text/plain", Texts::answerWifiCredentialsClearedRebootingIntoSetupMode);
        scheduleRestart(RESTART_AFTER_REPLY_MS, Texts::logRestartReasonWifiNetworksForgotten); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/ap-password (POST {"password": "..."}): Settings' Change of the clock's own Wi-Fi
    // password (the user, 2026-11-15) - checked (Storage::apPasswordProblem), saved at once,
    // then a restart: its own Wi-Fi comes back with it (the page follows the restart)
    route(Access::Need::Screen, "/api/ap-password", HTTP_POST, [](AsyncWebServerRequest *req) {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;   // room first (refusedForRoom())
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        const char* pw = doc["password"] | "";
        String why = Storage::apPasswordProblem(pw);
        if (why.length()) { WebUI::refuse(req, 400, Texts::fill(Texts::answerClocksOwnWifiPasswordNotChanged, why)); return; }
        if (strcmp(pw, WiFiManager::apPassword()) == 0) { WebUI::refuse(req, 400, Texts::answerClocksOwnWifiPasswordSameAsCurrent); return; }
        if (!changeAndSave(req, [&](AppConfig& c) { StringTools::utf8Copy(c.apPassword, pw); })) return;   // not saved: the old password stays (no restart into one nobody knows)
        DiagnosticLog::record("WIFI", Texts::logClocksOwnWifiPasswordChangedRestarting);
        req->send(200, "text/plain", "OK");
        scheduleRestart(RESTART_AFTER_REPLY_MS, Texts::logRestartReasonClocksOwnWifiPasswordChanged); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/backup (GET) ─────────────────────────────────────────────────────

    route(Access::Need::Screen, "/api/backup", HTTP_GET, [](AsyncWebServerRequest *req)
                 {
        CLOCK_LOGF("WebUI", Texts::logServingBackupFile);
        flushConfigSave(Texts::logRestartReasonBeforeBackup);   // the backup reads config.json from flash
        Storage::writeWaiting(*g_cfg);   // and the clock's own waiting save too (a network's place, last network) - 2026-12-16
        // Write to a LittleFS temp file and stream that, instead of handing a
        // String to beginResponse() - see the DiagnosticLog NUL-truncation
        // gotcha in CLAUDE.md. Same bug class, same fix shape: File::print(String)
        // writes String::length() bytes (not strlen), so an embedded NUL in any
        // config/event field survives intact instead of silently truncating the
        // download. Also avoids holding the backup as a 4th/5th in-RAM copy.
        // Each backup its own file (2026-12-05): two at once (two Excel exports) shared one - the second's
        // rename over the one still being sent was refused (EBUSY), "Backup not made". The ones before it
        // removed once no longer being sent (a file of up to ~1.5 MB - RAM is why it is a file at all).
        static std::atomic<uint32_t> s_backupN{0};
        const String tmpPath = String(FS_BACKUP_TMP_BASE) + "-" + String((unsigned)s_backupN++) + ".json";
        String backup, why;
        if (!Storage::exportBackup(backup, why)) { WebUI::refuse(req, 500, Texts::answerBackupNotMadePrefix + why); return; }
        // Whole backups hold every password: its file goes once sent (2026-12-11, a code review: the last
        // one stayed on the flash until the next backup) - by the main loop, s_backupFilesLock above.
        AsyncWebServerResponse *res;
        {
            std::lock_guard<std::mutex> files(s_backupFilesLock);
            removeOldBackupFiles(tmpPath);
            s_backupFilesLeft = true;
            // Whole or not at all (FileTools.h): a cut-off temp file would download as a broken backup.
            if (!FileTools::writeTextAtomic(tmpPath.c_str(), backup, &why)) { WebUI::refuse(req, 500, Texts::answerBackupNotMadePrefix + why); return; }
            res = req->beginResponse(LittleFS, tmpPath, "application/json; charset=utf-8");
        }
        res->addHeader("Content-Disposition", "attachment; filename=\"jewishclock-backup.json\"");
        req->send(res); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── /api/name/check (GET ?name=[&rescan]): may this clock be called that? rescan = against a new scan {"name": as it would be kept,
    // "problem": "" = yes, else why not; "retryS": > 0 = a scan is on its way, ask again then}
    // (WiFiManager::nameProblem() - asked by the page before a restore renames the clock)
    route(Access::Need::Page, "/api/name/check", HTTP_GET, [](AsyncWebServerRequest *req) {
        String name = StringTools::normalize(req->hasParam("name") ? req->getParam("name")->value() : String());
        int retryS = 0;
        JsonDocument d;
        d["name"] = name;
        d["problem"] = WiFiManager::nameProblem(name, retryS, req->hasParam("rescan"));
        d["retryS"] = retryS;
        sendJson(req, d); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // ── /api/restore (POST) ───────────────────────────────────────────────────

    route(Access::Need::Screen, "/api/restore", HTTP_POST, [](AsyncWebServerRequest *req)
                 {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;   // room first (refusedForRoom())
        String body;
        if (!getBody(req, body)) { WebUI::refuse(req, 400, Texts::answerMissingBody); return; }
        // In the log for good: a restore replaces every setting (2026-12-02; was a live-only line)
        DiagnosticLog::record("WEB", Texts::logRestoreAskedBy, req->client()->remoteIP().toString().c_str(), (unsigned)body.length());

        // Its clock name: not one another Wi-Fi network nearby has (the user, 2026-11-28: a backup of clock A
        // restored on clock B next to it). Checked even when it is this clock's own name (two new clocks have
        // the same one); the page asks first (/api/name/check) and lets the user pick another.
        {
            JsonDocument filter, d;
            filter["config"]["projectName"] = true;
            if (!deserializeJson(d, body, DeserializationOption::Filter(filter)) && d["config"]["projectName"].is<const char*>()) {
                int retryS = 0;
                String why = WiFiManager::nameProblem(StringTools::normalize(d["config"]["projectName"] | ""), retryS);
                if (why.length()) {
                    AsyncWebServerResponse* r = req->beginResponse(retryS > 0 ? 503 : 409, "text/plain", why);
                    WebUI::logRefusal(req, retryS > 0 ? 503 : 409, why);
                    if (retryS > 0) r->addHeader("Retry-After", String(retryS));
                    req->send(r);
                    return;
                }
            }
        }
        String why;
        if (!Storage::importBackup(body, why)) {
            WebUI::refuse(req, 400, why);
            return;
        }
        req->send(200, "text/plain", Texts::answerBackupRestoredRebooting);
        scheduleRestart(RESTART_AFTER_REPLY_MS, Texts::logRestartReasonBackupRestored); }).setFilter(ON_ANY_INCL_SETUP_FILTER);

    // ── OTA ───────────────────────────────────────────────────────────────────
    // Reachable from the synchronized AP too, same as every other route here
    // (ON_STA_OR_SYNCED_AP_FILTER) - gated by the AP password, same trust
    // boundary as the home Wi-Fi itself. The actual isolation boundary for
    // the pure setup-only portal (before Wi-Fi is configured at all) is
    // ON_AP_FILTER's usage in the portal routes, not this.

    route(Access::Need::Screen, 
        "/update", HTTP_POST,
        [](AsyncWebServerRequest *req)
        {
            // A signed .jcupdate package - see Updater.h.
            // not the upload received: another was (409), or this one stopped and another took its turn (400)
            bool busy = false;
            if (const char* why = Updater::uploadEndedEarly(req, &busy)) {
                WebUI::refuse(req, busy ? 409 : 400, Texts::fill(Texts::answerUpdateFailedWithReason, why));
                return;
            }
            bool ok = Updater::uploadEnd();
            if (ok && Updater::eraseWanted()) {   // an older version: its data can't be read - erased now (Wi-Fi kept)
                DiagnosticLog::record("OTA", Texts::logOlderVersionInstalledWithEraseEverythingButWifiErased);
                g_eraseBeforeRestart = true;   // done by WebUI::loop, before the restart below
            }
            const String msg = Updater::uploadMessage(), version = Updater::uploadVersion();
            AsyncWebServerResponse* r = req->beginResponse(ok ? 200 : 400, "text/plain", msg.c_str());
            if (!ok) WebUI::logRefusal(req, 400, msg);   // (Updater's own "update rejected" line has the details)
            if (version.length()) r->addHeader("X-Update-Version", version.c_str());
            if (Updater::uploadRefusedOlder()) r->addHeader("X-Update-Refused", "older");   // the page offers erase
            req->send(r);
            if (ok) scheduleRestart(RESTART_AFTER_REPLY_MS, Texts::logRestartReasonUpdateReceived); // not delay()+restart here: see scheduleRestart()
        },
        [](AsyncWebServerRequest *req, String filename,
           size_t index, uint8_t *data, size_t len, bool final)
        {
            // ?erase=1: an older version, everything of the clock's own erased (but Wi-Fi)
            if (!index) Updater::uploadBegin(req, filename, req->contentLength(), req->hasParam("erase"));
            Updater::uploadChunk(req, data, len);   // (refused at its start: ignored)
        }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── Who may use the pages (Access.h): the login page and its requests are open; the rest needs a login
    // while the page password is on. 401 + X-Access on a refusal, 429 + Retry-After for "wait".
    route(Access::Need::Open, "/login", HTTP_GET, [](AsyncWebServerRequest *req) {
        if (!Access::passwordOn() || Access::allowed(req, Access::Need::Page)) { req->redirect("/"); return; }
        AsyncWebServerResponse* res = req->beginResponse(200, "text/html", LOGIN_PAGE);
        res->addHeader("Cache-Control", "no-store");
        req->send(res); }).setFilter(ON_ANY_INCL_SETUP_FILTER);
    route(Access::Need::Open, "/api/login", HTTP_POST, [](AsyncWebServerRequest *req) {
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        int waitS = 0;
        bool untried = false;
        String why = Access::login(doc["password"] | "", waitS, untried);
        AsyncWebServerResponse* res = req->beginResponse(why.length() ? (untried ? 429 : 403) : 200, "text/plain; charset=utf-8",
                                                         why.length() ? why : String("OK"));
        if (waitS) res->addHeader("Retry-After", String(waitS));
        if (why.length()) WebUI::logRefusal(req, untried ? 429 : 403, why);   // who guessed, from where (limited per route)
        if (!why.length()) Access::addLoginCookie(res);
        res->addHeader("Cache-Control", "no-store");
        req->send(res); }).setFilter(ON_ANY_INCL_SETUP_FILTER);
    route(Access::Need::Open, "/api/logout", HTTP_POST, [](AsyncWebServerRequest *req) {
        AsyncWebServerResponse* res = req->beginResponse(200, "text/plain", "OK");
        Access::addLogoutCookie(res);
        req->send(res); }).setFilter(ON_ANY_INCL_SETUP_FILTER);
    route(Access::Need::Open, "/api/access", HTTP_GET, [](AsyncWebServerRequest *req) {
        JsonDocument doc;
        Access::stateJson(doc.to<JsonObject>(), req);
        sendJson(req, doc); }).setFilter(ON_ANY_INCL_SETUP_FILTER);
    // A code on the clock's screen: {"purpose": "recover" | "screen"}; typed in: /api/access/check {"code"}
    route(Access::Need::Open, "/api/access/code", HTTP_POST, [](AsyncWebServerRequest *req) {
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        int waitS = 0;
        String why = Access::showCode(doc["purpose"] | "", waitS);
        AsyncWebServerResponse* res = req->beginResponse(why.length() ? (waitS ? 429 : 400) : 200, "text/plain; charset=utf-8",
                                                         why.length() ? why : String("OK"));
        if (waitS) res->addHeader("Retry-After", String(waitS));
        if (why.length()) WebUI::logRefusal(req, waitS ? 429 : 400, why);
        req->send(res); }).setFilter(ON_ANY_INCL_SETUP_FILTER);
    route(Access::Need::Open, "/api/access/check", HTTP_POST, [](AsyncWebServerRequest *req) {
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        AsyncWebServerResponse* res = req->beginResponse(200, "text/plain", "OK");
        String why = Access::checkCode(doc["code"] | "", res);
        if (why.length()) { delete res; WebUI::refuse(req, 403, why, "text/plain; charset=utf-8"); return; }
        req->send(res); }).setFilter(ON_ANY_INCL_SETUP_FILTER);
    // The two settings: {"lock": "off" | "ap" | "own", "password"?} and/or {"screenCode": bool} - the screen
    // code's actions (Need::Screen), so turning either off needs someone at the clock when the code is on
    route(Access::Need::Screen, "/api/access/settings", HTTP_POST, [](AsyncWebServerRequest *req) {
        if (refusedForRoom(req, FS_CONFIG_PATH)) return;
        String body;
        JsonDocument doc;
        if (!getBody(req, body) || deserializeJson(doc, body)) { WebUI::refuse(req, 400, Texts::answerInvalidJson); return; }
        String why;
        // The password first: it is the one that can be refused (too short...) - refused, the screen-code
        // switch is left as it was too, never half the request applied (2026-12-11, a code review)
        if (doc["lock"].is<const char*>()) why = Access::setPassword(doc["lock"].as<const char*>(), doc["password"] | "");
        if (!why.length() && doc["screenCode"].is<bool>()) why = Access::setScreenCode(doc["screenCode"].as<bool>());
        if (why.length()) { WebUI::refuse(req, 400, why, "text/plain; charset=utf-8"); return; }
        AsyncWebServerResponse* res = req->beginResponse(200, "text/plain", "Saved");
        if (Access::passwordOn()) Access::addLoginCookie(res);   // the browser that set it stays logged in
        req->send(res); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // Built-in fallback update page (compiled into the firmware), so an update
    // can always be installed even if the web files on the clock are broken.
    route(Access::Need::Page, "/update-safe", HTTP_GET, [](AsyncWebServerRequest *req)
                 { req->send(200, "text/html", Updater::EMERGENCY_UPDATE_PAGE); }).setFilter(ON_STA_OR_SYNCED_AP_FILTER);

    // ── Catch-all (MUST BE LAST) ──────────────────────────────────────────────

    notFound([](AsyncWebServerRequest *req)
                         {
        // Once Wi-Fi is up (STA or the synchronized AP - see ON_STA_OR_SYNCED_AP_FILTER
        // above), return 404 for unknown API calls instead of redirecting them into the
        // SPA-routing fallback below; everything else (including the bare "/" itself)
        // falls through to that fallback.
        if (req->url().startsWith("/api/") && ON_STA_OR_SYNCED_AP_FILTER(req)) {
            WebUI::refuse(req, 404, Texts::answerApiEndpointNotFound);
        } else {
            req->redirect("/");
        } });

    initialized = true;
    CLOCK_LOGF("WebUI", Texts::logRoutesRegistered);
}

// ─── Lifecycle Control ────────────────────────────────────────────────────────

AsyncWebServer* WebUI::getAsyncServer()
{
    if (g_server == nullptr)
        g_server = new AsyncWebServer(80);
    return g_server;
}

// Binds the HTTP listener - nothing else. Called from WiFiManager's
// startAP() (once per boot - it's a no-op on later reconnects, see
// if (g_apActive) return there) and startAPPortal() (pure AP setup mode).
// Deliberately knows nothing about mDNS: mDNS is purely an STA-side concern
// (see scheduleMdnsRecheck()), and coupling it to this AP/listener-startup
// function used to make the trigger timing follow AP lifecycle instead of
// STA lifecycle, which is what caused a real regression - see
// scheduleMdnsRecheck()'s comment.
//
// Used to unconditionally tear the listener down and rebuild it (via
// stopServer()) on every single call, which under frequent reconnects
// (poor signal) stacked into a multi-step synchronous chain that closed the
// HTTP socket for a real window - traced during the 2026-09-30
// networking-reliability investigation to progressively worsening
// responses and eventual complete unresponsiveness. Fixed by making this
// idempotent: a cheap no-op past the first call.
void WebUI::startServer(AppConfig &cfg)
{
    g_cfg = &cfg;
    // begin() (which needs the events list too, not just cfg) always runs
    // before this - see main.cpp's module init order comment - so routes
    // already exist by now. This is just a trip-wire for that invariant
    // ever breaking, not a real recovery path.
    if (g_server == nullptr) {
        CLOCK_LOGF("WebUI", Texts::logErrorStartServerBeforeBeginRoutesNotRegistered);
        return;
    }

    // Bind the HTTP listener exactly once. The AP interface keeps the server
    // reachable regardless of STA state, so there's no functional reason to
    // bounce the socket just because STA reconnected.
    if (!g_serverStarted) {
        g_server->begin();
        g_serverStarted = true;
        CLOCK_LOGF("WebUI", Texts::logHttpServerStarted);
    }
}

// Investigated 2026-10-08: MDNS.begin() can report success while the
// responder still doesn't actually answer real network queries (observed
// directly - a fresh boot logged "MDNS.begin() OK" yet jewishclock.local
// stayed unresolvable from another machine on the same network for the
// rest of that boot). The pre-2026-10-07 code self-healed this by brute
// force: it called performMdnsInit() unconditionally on every single STA
// reconnect. That got removed as part of fixing the reconnect-storm bug
// above, but nothing replaced its self-healing property - and because this
// function is only ever reached once per boot (see startServer()'s
// comment), a bad first attempt now had no way to ever get retried short of
// the Tier 2 watchdog's MDNS_STALE_MS heartbeat-stale window. Fix: call this
// directly from WiFiManager's STA_CONNECTED case (every reconnect, not just
// the first), independent of startAP()'s once-per-boot gate. This keeps
// today's real fix (never block the hot path, never thrash indefinitely
// under sustained poor signal - see MDNS_FORCE_RETRY_ATTEMPTS, which bounds
// how many times a reconnect can force a real reinit regardless of what
// g_mdnsRunning claims) while restoring a genuine retry opportunity on each
// of the first few reconnects, matching the old code's reliability for the
// case that actually broke, without reintroducing unconditional-forever
// reinit on every single reconnect.
void WebUI::scheduleMdnsRecheck(const String &mdnsHost)
{
    bool hasStaConnection = (WiFi.getMode() == WIFI_STA || WiFi.getMode() == WIFI_AP_STA)
        && WiFi.status() == WL_CONNECTED && WiFi.localIP() != IPAddress(0,0,0,0);

    if (hasStaConnection && (!g_mdnsRunning || g_mdnsInitAttempts < MDNS_FORCE_RETRY_ATTEMPTS)) {
        g_pendingMdnsHost = mdnsHost;
        g_mdnsRecheckAtMs = Uptime::ms() + MDNS_RECHECK_DELAY_MS;
        CLOCK_LOGF("WebUI", Texts::logMdnsDiagRecheckScheduled, mdnsHost.c_str(), g_mdnsInitAttempts);
    } else {
        CLOCK_LOGF("WebUI", Texts::logMdnsDiagRecheckNotScheduled, hasStaConnection, g_mdnsRunning, g_mdnsInitAttempts);
    }
    // Pure AP mode (WIFI_AP, no STA): mDNS is intentionally never started -
    // unchanged from previous behavior.
}

// ─── loop() ──────────────────────────────────────────────────────────────────

void WebUI::loop()
{
    int64_t now = Uptime::ms();

    static int64_t factoryResetAt = 0;
    if (g_factoryResetRequested.exchange(false)) factoryResetAt = now + RESTART_AFTER_REPLY_MS;
    if (factoryResetAt && now >= factoryResetAt) {
        g_cfgDirty = false;   // the old settings must not be written back
        Storage::factoryReset();
        letAnswersLeave();             // saves that waited for its turn: their "being reset" out before the Wi-Fi goes
        WiFi.disconnect(true, true);   // the Wi-Fi driver's own stored network too
        delay(RESTART_PAUSE_MS);
        Restart::afterErase(Texts::logRestartReasonFactoryReset);
    }

    int64_t restartAt = g_restartAtMs;
    if (restartAt && now >= restartAt) {
        if (g_eraseBeforeRestart) {
            g_cfgDirty = false;   // the old settings must not be written back
            Storage::factoryReset(g_cfg, true);
        } else {
            flushConfigSave(Texts::logRestartReasonBeforeRestart);
        }
        letAnswersLeave();
        if (g_eraseBeforeRestart) Restart::afterErase(g_restartWhy.load());
        else Restart::now(g_restartWhy.load());
    }

    if (g_cfgDirty && now - g_cfgChangedAtMs >= CONFIG_SAVE_QUIET_MS) flushConfigSave(Texts::logRestartReasonAfterQuietPeriod);

    // A sent backup's file (every password in it) removed once no answer reads it - on a still
    // screen like the clock's other writes; a backup being written meanwhile: next time.
    static Timer backupCleanup;
    if (s_backupFilesLeft && (!backupCleanup.running() || backupCleanup.passed(BACKUP_FILES_CLEANUP_GAP_MS))) {
        static int64_t waitingSince = 0;
        if (!waitingSince) waitingSince = now;
        std::unique_lock<std::mutex> files(s_backupFilesLock, std::try_to_lock);
        if (files.owns_lock() && DisplayManager::goodMomentToWrite(waitingSince)) {
            backupCleanup.start();
            waitingSince = 0;
            if (removeOldBackupFiles(String())) s_backupFilesLeft = false;
        }
    }

    // ── Diagnostic heartbeat (HEARTBEAT_LOG_MS, regardless of connection state) ──
    static int64_t lastHeartbeat = 0;
    if (lastHeartbeat == 0 || now - lastHeartbeat >= HEARTBEAT_LOG_MS) {
        lastHeartbeat = now;
        DiagnosticLog::record("HEARTBEAT",
            Texts::logWifiStateSummaryNumbers,
            (int)WiFi.getMode(), WiFi.RSSI(), (unsigned)ESP.getFreeHeap(),
            (unsigned)WiFiManager::getDisconnectCount(), (unsigned)WiFiManager::getReconnectCount(),
            (unsigned)WiFiManager::getApRebuildCount(), g_mdnsRunning ? 1 : 0);
    }

    // ── Weak-signal episodes ─────────────────────────────────────────────────
    // Signal strength is set by placement and the router, not firmware, so
    // the useful thing to do is record WHEN it's weak and for how long. Logs
    // once when the signal drops below WEAK and once when it recovers above
    // RECOVERED (the gap avoids a log line per flicker around one threshold),
    // with the duration and the lowest reading. Sampled every WIFI_RSSI_SAMPLE_MS.
    static int64_t lastRssiCheck = 0;
    static bool weakSignal = false;
    static int64_t weakSince = 0;
    static int weakLowest = 0;
    if (now - lastRssiCheck >= WIFI_RSSI_SAMPLE_MS) {
        lastRssiCheck = now;
        if (WiFi.status() == WL_CONNECTED) {
            int rssi = WiFi.RSSI();
            if (!weakSignal && rssi < WIFI_RSSI_WEAK_DBM) {
                weakSignal = true;
                weakSince = now;
                weakLowest = rssi;
                DiagnosticLog::record("WIFI", Texts::logWifiSignalWeak, rssi);
            } else if (weakSignal) {
                if (rssi < weakLowest) weakLowest = rssi;
                if (rssi > WIFI_RSSI_RECOVERED_DBM) {
                    weakSignal = false;
                    DiagnosticLog::record("WIFI", Texts::logWifiSignalRecovered,
                                          rssi, (unsigned long)((now - weakSince) / 1000), weakLowest);
                }
            }
        }
    }

    // CLOCK_LOG("WebUI", "WebUI::loop: WiFi status = %d", WiFi.status());
    if (WiFi.status() == WL_CONNECTED) {

        if (g_mdnsBeginAtMs != 0 && now >= g_mdnsBeginAtMs) {
            g_mdnsBeginAtMs = 0;
            finishMdnsInit();
        }

        // ── Reconnect-triggered fast path ─────────────────────────────────────
        // Services the deferred request scheduleMdnsRecheck() makes on every
        // (re)connect (see its comment, and WiFiManager's STA_CONNECTED case).
        // Runs at most ~500ms after the request, on a loop() tick separate
        // from whichever tick actually handled the reconnect - so the
        // ~250ms+ MDNS.end()/begin() cost here can never stack onto the same
        // synchronous chain as the AP rebuild and HTTP server (re)bind.
        if (g_mdnsRecheckAtMs != 0 && now >= g_mdnsRecheckAtMs) {
            g_mdnsRecheckAtMs = 0;
            if (!g_mdnsRunning || g_mdnsInitAttempts < MDNS_FORCE_RETRY_ATTEMPTS) {
                g_diagMdnsTier2FromServer++;
                performMdnsInit(g_pendingMdnsHost.c_str());
            }
        }

        // ── Tier 2: Recovery health check (every MDNS_WATCHDOG_CHECK_MS) ──────
        // Checks two conditions that each justify a full restart:
        //   a) Daemon not running at all (initial failure or crash)
        //   b) Tier 1 alive-timestamp older than MDNS_STALE_MS (the Tier 1
        //      refresh interval + a grace period), meaning Tier 1 silently failed.
        if (g_mdnsBeginAtMs == 0 && now - g_lastMdnsHealthCheckMs >= MDNS_WATCHDOG_CHECK_MS) {
            g_lastMdnsHealthCheckMs = now;
            // CLOCK_LOG("WebUI", "mDNS Watchdog: Performing check. g_mdnsRunning=%d, lastMdnsAliveAt=%lu", g_mdnsRunning, g_lastMdnsAliveAt);

            bool daemonDead  = !g_mdnsRunning;
            bool heartbeatStale = g_mdnsRunning && (now - g_lastMdnsAliveAt > MDNS_STALE_MS);

            // CLOCK_LOG("WebUI", "mDNS Watchdog: daemonDead=%d, heartbeatStale=%d", daemonDead, heartbeatStale);

            if (daemonDead || heartbeatStale) {
                // CLOCK_LOG("WebUI", "mDNS Watchdog: %s — invoking Tier 2 recovery",
                //           daemonDead ? "daemon dead" : "heartbeat stale");
                g_diagMdnsTier2FromWatchdog++;
                performMdnsInit(StringTools::makeMdnsHostname(g_cfg->projectName).c_str());
                g_lastTier1Refresh = now; // Sync heartbeat timer to avoid immediate Tier 1
            }
        }

        // ── Tier 1: Lightweight Keep-alive (every MDNS_REFRESH_MS) ───────────
        // Only runs when daemon is confirmed healthy.
        // Refreshes network caches without goodbye packets or task teardown.
        if (g_mdnsRunning && (now - g_lastTier1Refresh >= MDNS_REFRESH_MS)) {
            // CLOCK_LOG("WebUI", "mDNS Tier 1: Triggering refresh");
            g_lastTier1Refresh = now;
            refreshMdnsServices();
        }

    } else {
        // WiFi disconnected — mark daemon dead and reset all timers.
        // performMdnsInit guards against 0.0.0.0 anyway, but being explicit
        // here ensures the Tier 2 health check triggers a clean restart on reconnect.
        if (g_mdnsRunning) {
            MDNS.end();
            g_mdnsRunning = false;
            // CLOCK_LOG("WebUI", "mDNS: WiFi lost — daemon stopped, will recover on reconnect");
        }
        g_lastMdnsAliveAt   = 0;
        g_lastTier1Refresh  = 0;
        g_lastMdnsHealthCheckMs = 0;
    }

    // ── Dev helper: keep FE build time metadata current ──────────────────────
    static int64_t lastFeRefresh = 0;
    if (now - lastFeRefresh >= FE_BUILD_TIME_REFRESH_MS) {
        lastFeRefresh = now;
        refreshFeBuildTime();
    }
}