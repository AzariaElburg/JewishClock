// =============================================================================
// HealthSources.cpp - what the hourly health record reads on the clock (HealthRecord.h). Every reader is cheap
// (a counter, a number the module keeps, a call into the chip) and takes no lock: it runs from the main loop's
// pass, and a lock there is a stall (or, in the log's path, a deadlock). The list, the units and why each is
// there: docs/health_record.md.
//
// On the simulator (JC_FULL_SIM) a value that does not exist there is not available - never a made-up number:
// the chip's memory (the stand-in returns fixed numbers), its temperature, the flash counters (nothing is wrapped
// there). Free PSRAM and the file system are the stand-ins' own accounting of what the code really allocated /
// wrote, so they are read.
// =============================================================================
#include "HealthSources.h"
#include "AmbientLight.h"
#include "BrightnessManager.h"
#include "Calendar.h"
#include "Config.h"
#include "DiagnosticLog.h"
#include "Display.h"
#include "FlashStats.h"
#include "HealthRecord.h"
#include "NTPManager.h"
#include "WebUI.h"
#include "WiFiManager.h"
#include <LittleFS.h>
#include <WiFi.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

namespace {

#ifdef JC_FULL_SIM
constexpr bool ON_SIMULATOR = true;
#else
constexpr bool ON_SIMULATOR = false;
#endif

// A task's least free stack since it started, in bytes. Not available: no such task (or the simulator, which has none).
bool stackOf(const char* task, int64_t& v) {
    TaskHandle_t t = xTaskGetHandle(task);   // by name; never nullptr into the call - that means "this task"
    if (!t) return false;
    UBaseType_t n = uxTaskGetStackHighWaterMark(t);
    if (!n) return false;
    v = (int64_t)n;
    return true;
}

// ── Gauges ────────────────────────────────────────────────────────────────────
bool heapFree(int64_t& v)      { if (ON_SIMULATOR) return false; v = (int64_t)ESP.getFreeHeap(); return true; }
bool heapLargest(int64_t& v)   { if (ON_SIMULATOR) return false; v = (int64_t)ESP.getMaxAllocHeap(); return true; }
bool heapMinEver(int64_t& v)   { if (ON_SIMULATOR) return false; v = (int64_t)ESP.getMinFreeHeap(); return true; }
bool psramFree(int64_t& v)     { v = (int64_t)ESP.getFreePsram(); return true; }
bool fsUsedBytes(int64_t& v)   { v = (int64_t)LittleFS.usedBytes(); return true; }
bool fsTotalBytes(int64_t& v)  { v = (int64_t)LittleFS.totalBytes(); return true; }
bool logBytes(int64_t& v)      { v = (int64_t)DiagnosticLog::fileBytes(); return true; }
bool wifiRssi(int64_t& v) {
    if (WiFi.status() != WL_CONNECTED) return false;   // asked when not joined, the driver answers 0 - not a signal
    v = (int64_t)WiFi.RSSI();
    return true;
}
bool stackLoop(int64_t& v)     { return stackOf("loopTask", v); }
bool stackAsyncTcp(int64_t& v) { return stackOf("async_tcp", v); }
bool stackCalFetch(int64_t& v) { return stackOf("calFetch", v); }
bool chipTemp(int64_t& v) {   // tenths of a degree C, the chip's own sensor
#ifdef JC_FULL_SIM
    (void)v;
    return false;   // no chip sensor on the simulator (the Arduino call doesn't exist there)
#else
    v = (int64_t)lroundf(temperatureRead() * 10.0f);
    return true;
#endif
}
bool lightTenthLux(int64_t& v) {   // the smoothed reading, tenths of a lux; not while the sensor is missing or can't be believed
    if (!AmbientLight::isSensorAvailable() || AmbientLight::fault() != AmbientLight::Fault::None) return false;
    v = (int64_t)lroundf(AmbientLight::readLux() * 10.0f);
    return true;
}
bool backlightDuty(int64_t& v) { v = (int64_t)BrightnessManager::currentDuty(); return true; }

// ── Counters (totals since the start) ─────────────────────────────────────────
bool hitches(int64_t& v)       { v = (int64_t)DisplayManager::getHitches(false); return true; }
bool bigHitches(int64_t& v)    { v = (int64_t)DisplayManager::getHitches(true); return true; }
bool webRequests(int64_t& v)   { v = (int64_t)WebUI::requestsHandled(); return true; }
bool wifiDiscon(int64_t& v)    { v = (int64_t)WiFiManager::getDisconnectCount(); return true; }
bool wifiRecon(int64_t& v)     { v = (int64_t)WiFiManager::getReconnectCount(); return true; }
bool apRebuilds(int64_t& v)    { v = (int64_t)WiFiManager::getApRebuildCount(); return true; }
bool ntpReplies(int64_t& v)    { v = (int64_t)NTPManager::repliesUsedCount(); return true; }
bool ntpCorrect(int64_t& v)    { v = (int64_t)NTPManager::correctionCount(); return true; }
bool calOk(int64_t& v)         { v = (int64_t)Calendar::downloadCounts().ok; return true; }
bool calFailed(int64_t& v)     { v = (int64_t)Calendar::downloadCounts().failed; return true; }
// (The log writes' number and times are the record's own stream "logWriteUs" - DiagnosticLog::writeStats() takes the log's file lock.)
bool logLostLines(int64_t& v)  { v = (int64_t)DiagnosticLog::lostLines(); return true; }
bool flashWrites(int64_t& v)   { if (ON_SIMULATOR) return false; v = (int64_t)FlashStats::totals().count[FlashStats::WRITE]; return true; }
bool flashWriteUs(int64_t& v)  { if (ON_SIMULATOR) return false; v = (int64_t)FlashStats::totals().us[FlashStats::WRITE]; return true; }
bool flashErases(int64_t& v)   { if (ON_SIMULATOR) return false; v = (int64_t)FlashStats::totals().count[FlashStats::ERASE]; return true; }

}  // namespace

void HealthSources::registerAll() {
    HealthRecord::addGauge("heapFree", heapFree);
    HealthRecord::addGauge("heapLargest", heapLargest);
    HealthRecord::addGauge("heapMinEver", heapMinEver);
    HealthRecord::addGauge("psramFree", psramFree);
    HealthRecord::addGauge("fsUsedBytes", fsUsedBytes);
    HealthRecord::addGauge("fsTotalBytes", fsTotalBytes);
    HealthRecord::addGauge("logBytes", logBytes);
    HealthRecord::addGauge("wifiRssi", wifiRssi);
    HealthRecord::addGauge("stackLoop", stackLoop);
    HealthRecord::addGauge("stackAsyncTcp", stackAsyncTcp);
    HealthRecord::addGauge("stackCalFetch", stackCalFetch);
    HealthRecord::addGauge("chipTempTenthC", chipTemp);
    HealthRecord::addGauge("lightTenthLux", lightTenthLux);
    HealthRecord::addGauge("backlightDuty", backlightDuty);

    HealthRecord::addCounter("hitches", hitches);
    HealthRecord::addCounter("bigHitches", bigHitches);
    HealthRecord::addCounter("webRequests", webRequests);
    HealthRecord::addCounter("wifiDiscon", wifiDiscon);
    HealthRecord::addCounter("wifiRecon", wifiRecon);
    HealthRecord::addCounter("apRebuilds", apRebuilds);
    HealthRecord::addCounter("ntpReplies", ntpReplies);
    HealthRecord::addCounter("ntpCorrect", ntpCorrect);
    HealthRecord::addCounter("calOk", calOk);
    HealthRecord::addCounter("calFailed", calFailed);
    HealthRecord::addCounter("logLostLines", logLostLines);
    HealthRecord::addCounter("flashWrites", flashWrites);
    HealthRecord::addCounter("flashWriteUs", flashWriteUs);
    HealthRecord::addCounter("flashErases", flashErases);
}
