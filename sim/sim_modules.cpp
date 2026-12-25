// =============================================================================
// sim_modules.cpp - simulator replacements for the clock modules that talk to
// hardware or the network directly (NTP, Wi-Fi, the diagnostic log, locks).
// Everything else - calendar, messages, drawing, settings - is the clock's
// own code, compiled unchanged. See sim/README.md.
// =============================================================================

#include <Arduino.h>
#include <atomic>
#include "NTPManager.h"
#include "WiFiManager.h"
#include "Storage.h"
#include "Location.h"
#include "Texts.h"
#include "DiagnosticLog.h"
#include "EventsLock.h"
#include "DisplayLock.h"
#include "NTPLock.h"
#include "DebugTime.h"
#include "sim_platform.h"
#include "sim_disk_call.h"

// The ESP32's memory and restart (stubs/Arduino.h): fixed numbers here; the
// full simulator (sim_clock_main.cpp) has the clock's own.
uint32_t EspClass::getFreeHeap() { return 250000; }
uint32_t EspClass::getMaxAllocHeap() { return 150000; }
uint32_t EspClass::getMinFreeHeap() { return 200000; }
uint32_t EspClass::getPsramSize() { return 8u * 1024u * 1024u; }
uint32_t EspClass::getFreePsram() { return 7u * 1024u * 1024u; }
void EspClass::restart() { std::exit(0); }

// Version.h (on the clock: src/Version.cpp, written by scripts/gen_version.py).
#include "Version.h"
const char FIRMWARE_VERSION[] = "sim";

// DebugTime.h's globals (normally in NTPManager.cpp).
std::atomic<int64_t> g_debugTimeOffsetSec{0};
std::atomic<bool> g_timeSyncedThisBoot{false};

// ── NTP: like the clock, no time until the first sync (Sim::ntpSyncMs after
//    "power on"); from then on Sim::setUtc() + elapsed ────────────────────────
static time_t g_utcAtZero = 0;          // UTC when simulated millis() was 0
// 64-bit seconds (2026-12-21): millis() wraps at 49.7 days and took the simulated date back to the start in a
// 2600-hour run (sim/test_health_record.py's cap case) - the real clock's time does not wrap.
void Sim::setUtc(time_t utc) { g_utcAtZero = utc - (time_t)(Sim::uptimeMs() / 1000); }
time_t Sim::utcNow() { return g_utcAtZero + (time_t)(Sim::uptimeMs() / 1000); }

time_t sim_time(time_t* out) {
    time_t t = millis() >= Sim::ntpSyncMs ? Sim::utcNow() : (time_t)(millis() / 1000);
    if (out) *out = t;
    return t;
}

namespace NTPManager {
static bool synced() {
    bool s = millis() >= Sim::ntpSyncMs;
    if (s) g_timeSyncedThisBoot = true;
    return s;
}
void begin(const char* const*, int, const char* tzPOSIX) { Sim::setTimezone(tzPOSIX ? tzPOSIX : "UTC0"); }
void setServers(const char* const*, int) {}
void testStart(const char*) {}
void testResult(int& state, String& server, String& detail) { state = 0; server = ""; detail = ""; }
String currentServer() { return NTP_SERVER_1; }
void loop() { synced(); }
void setTimezone(const char* tzPOSIX) { Sim::setTimezone(tzPOSIX); }
void setDebugOffset(int64_t offset) { g_debugTimeOffsetSec = offset; }
// Before the first sync the clock's own time counts from 1970 at power on.
time_t getTime() { return synced() ? Sim::utcNow() + g_debugTimeOffsetSec.load() : (time_t)(millis() / 1000); }
bool getDateTime(DateTime& out) {
    if (!synced()) return false;
    time_t t = getTime();
    struct tm info;
    localtime_r(&t, &info);
    out.year = info.tm_year + 1900; out.month = info.tm_mon + 1; out.day = info.tm_mday;
    out.hour = info.tm_hour; out.minute = info.tm_min; out.second = info.tm_sec;
    out.isDST = info.tm_isdst > 0;
    return true;
}
time_t getLocalEpoch() { time_t t = getTime(); return t + Sim::utcOffsetAt(t); }// One moment per pass (NTPManager.h): here simulated time moves only between passes
// (Sim::advanceMillis() after endPass()) - a pass is one moment already.
void beginPass() {}
void endPass() {}
bool isSynced() { return synced(); }
int64_t msSinceSync() { return Sim::ntpSilentMs; }
void serviceTimeSeen() {}
void serviceTroubleFile() {}
int troubleList(TroubleInfo*, int) { return 0; }
bool hasRefusedServer() { return false; }
void setCountryPool(const char*) {}
} // namespace NTPManager

// ── Wi-Fi: connected from Sim::wifiUpMs (see WiFi.h). Like the clock, its
//    own access point starts together with the connection; no setup portal,
//    so nothing of its own to report on screen ──────────────────────────────
static const AppConfig* s_wifiCfg = nullptr;
void WiFiManager::begin(AppConfig& cfg) { s_wifiCfg = &cfg; }
void WiFiManager::loop() {}
// --setup-mode: the clock's setup screen (no network known, its setup access
// point) - the same line as WiFiManager.cpp's AP_PORTAL case.
bool g_simSetupMode = false;
String WiFiManager::getStatusMessage() {
    if (!g_simSetupMode) return String();
    return Texts::fill(Texts::screenSetupJoinWifiAndOpenAddress, String(AP_SSID_PREFIX) + "Setup", WiFiManager::apPassword());
}
// The first known network, as if it were the strongest (no scan simulated).
String WiFiManager::joiningSsid() {
    for (int i = 0; s_wifiCfg && i < WIFI_NETWORKS; i++) if (wifiSsidAt(*s_wifiCfg, i)[0]) return wifiSsidAt(*s_wifiCfg, i);
    return String();
}
bool WiFiManager::isApActive() { return millis() >= Sim::wifiUpMs; }
int64_t WiFiManager::offlineForMs() { return millis() >= Sim::wifiUpMs ? 0 : (int64_t)millis(); }
uint32_t WiFiManager::getDisconnectCount() { return 0; }
uint32_t WiFiManager::getReconnectCount() { return 0; }
uint32_t WiFiManager::getApRebuildCount() { return 0; }
uint32_t WiFiManager::getLastReconnectChainMs() { return 0; }
// No network switching simulated: the place stays the one in the settings
// the simulator was given (the clock's active place).
int WiFiManager::connectedSlot() { return -1; }
String WiFiManager::ownWifiName() { return s_wifiCfg ? String(s_wifiCfg->projectName).substring(0, 32) : String(); }
// As the clock's (WiFiManager.cpp): the one in its settings; none there - the build's, else one of its
// own (a fixed stand-in here: the real one is random and saved, the screen simulator saves nothing).
const char* WiFiManager::apPassword() {
    if (s_wifiCfg && !Storage::apPasswordProblem(s_wifiCfg->apPassword).length()) return s_wifiCfg->apPassword;
    return AP_PASSWORD_DEFAULT[0] ? AP_PASSWORD_DEFAULT : "abcd2345";
}

// ── Location: no lookups or place searches in the simulator (no network) ─────
namespace Location {
void loop(AppConfig&) {}
bool applyLookup(AppConfig&, int, const String&, uint32_t, String*) { return false; }
uint32_t userSets(int) { return 0; }
bool searchToStart(String&) { return false; }
void searchStarted() {}
bool searchDone(int, const String&, String*) { return false; }
String searchUrl(const String&) { return String(); }
// The clock's rule (Location.cpp), through the same LocalCustoms::cityOf(). jcsim joins no network (loop() above):
// the place in use is the one of the network it was on last.
const LocalCustoms::City* localCustoms(const AppConfig& cfg) {
    int slot = cfg.wifiLastNetwork;
    if (slot < 0 || slot >= WIFI_NETWORKS) return nullptr;
    return LocalCustoms::cityOf(cfg.places[slot]);
}
}

// ── Diagnostic log: printed (unless quiet), not stored ────────────────────────
void DiagnosticLog::begin() {}
void DiagnosticLog::vrecord(const char* category, const char* fmt, va_list ap) {
    if (Sim::quiet) return;
    char buf[512];
    vsnprintf(buf, sizeof(buf), fmt, ap);
    SimDiskCall disk("console write");   // stderr = the clock's run.log (sim_disk_call.h)
    fprintf(stderr, "[DiagnosticLog] [%s] %s\n", category, buf);
}
void DiagnosticLog::record(const char* category, const char* fmt, ...) {
    va_list ap; va_start(ap, fmt); vrecord(category, fmt, ap); va_end(ap);
}
void DiagnosticLog::sendTo(AsyncWebServerRequest*, bool) {}
size_t DiagnosticLog::growthLeft() { return 0; }
void DiagnosticLog::loop() {}
void DiagnosticLog::discardPending() {}
// Streak, recordOnce, duration: the clock's own (src/LogTools.cpp, in build.py's CLOCK_SOURCES).

// ── Locks: the simulator's main loop is the only drawer; the download task ────
//    touches nothing these locks protect.
void EventsLock::begin() {} void EventsLock::take(const char*, int) {} void EventsLock::give() {}
EventsLock::SaveTurn::SaveTurn(const char*, int) {} EventsLock::SaveTurn::~SaveTurn() {}
void EventsLock::closeForReset() {} bool EventsLock::closed() { return false; }
void DisplayLock::begin() {} void DisplayLock::take(const char*, int) {} void DisplayLock::give() {}
void NTPLock::begin() {} void NTPLock::take(const char*, int) {} void NTPLock::give() {}

// Updater isn't in the screen simulator: no update ever failed here.
#include "Updater.h"
String Updater::failedUpdate() { return ""; }
String Updater::failedUpdateOnScreen() { return ""; }
// OnlineUpdate isn't in the screen simulator: nothing to fetch.
#include "OnlineUpdate.h"
#include "Texts.h"
void OnlineUpdate::runInTask() {}
// UpdateMail isn't in the screen simulator: no mail service asked here (web_ui update_emails tests it).
#include "UpdateMail.h"
void UpdateMail::runInTask() {}
bool OnlineUpdate::feedMissingOnScreen() { return false; }   // no feed asked here (web_ui online_update tests it)
// The problems Settings lists (Problems.h) are the clock's own code here too (build.py): none happen in these runs
// but a file set aside or a text too long - what the clock itself would say.

// The chip's NVS (ClockNvs.h): kept in memory here - this simulator starts each run as a new clock, and its
// runs never restart (the full simulator's Preferences stand-in keeps a file, as the chip keeps its NVS).
#include "ClockNvs.h"
#include <map>
#include <mutex>
static std::map<std::string, std::string>& simNvs() { static std::map<std::string, std::string> m; return m; }
static std::mutex s_simNvsLock;
String ClockNvs::getString(const char* key) {
    std::lock_guard<std::mutex> g(s_simNvsLock);
    auto it = simNvs().find(key);
    return it == simNvs().end() ? String() : String(it->second.c_str());
}
bool ClockNvs::putString(const char* key, const String& value) {
    std::lock_guard<std::mutex> g(s_simNvsLock);
    simNvs()[key] = value.c_str();
    return true;
}
bool ClockNvs::remove(const char* key) {
    std::lock_guard<std::mutex> g(s_simNvsLock);
    simNvs().erase(key);
    return true;
}

// NetProbe (the internet check's ping and name question, 2026-12-14): the screen simulator has no network of its
// own - the internet as its downloads see it (Sim::internetUp; there unless a test says otherwise), answered at once.
// The full simulator (jcclock) compiles the clock's own NetProbe.cpp on lwIP stand-ins (sim_net.cpp).
#include "NetProbe.h"
#include "Config.h"
static bool simInternet() { return !Sim::internetUp || Sim::internetUp(); }
int NetProbe::pingAddressCount() { static const char* const a[] = INTERNET_PING_ADDRESSES; return (int)(sizeof a / sizeof a[0]); }
const char* NetProbe::pingAddress(int i) {
    static const char* const a[] = INTERNET_PING_ADDRESSES;
    return i >= 0 && i < pingAddressCount() ? a[i] : "";
}
int NetProbe::pingRound(int64_t, int& err) { err = 0; return simInternet() ? 0 : -1; }
NetProbe::Asked NetProbe::askName(const char*, int64_t, int& err, int64_t& tookMs) {
    err = 0;
    tookMs = 0;
    return simInternet() ? Asked::ADDRESS : Asked::NONE;
}
void NetProbe::addBackupNameServers() {}   // no name servers here: every name answers while the internet is there
