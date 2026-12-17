#pragma once
// Simulator controls (simulator only - see sim/README.md).
#include <string>
#include <ctime>
#include <cstdint>

namespace Sim {
    extern bool quiet;              // true = the clock's own log lines are not printed
    // The ESP32's own durations (2026-11-30, the user: "realistic plus some randomized variance - some small
    // increases, a few rare largeish ones; not absurd"): the full simulator (jcclock) spends, in real time,
    // about what the chip spends on flash, the panel and Wi-Fi - so code that only works on a PC's speed fails
    // here too. Off in the screen simulator (jcsim: simulated time) and with JC_REAL_TIMING=0.
    extern bool realTiming;
    // Waits `typicalMs` scaled by a random factor: mostly 0.7-1.3, about 1 in 50 times 3-5x, never past
    // `ceilingMs`. Seeded from JC_TEST_SEED (the same run repeats). Nothing if realTiming is off.
    // rareMin..rareMax: the rare case's factor (Wi-Fi's spikes are far larger than flash's).
    void espDelay(double typicalMs, double ceilingMs, double rareMin = 3, double rareMax = 5);
    extern std::string fsRoot;      // PC folder playing the clock's file system
    extern std::string httpCacheDir;
    void advanceMillis(unsigned long ms);
    uint64_t uptimeMs();
    void followRealTime();                   // the full simulator: uptime follows the PC's clock continuously
    void setUptimeStart(uint64_t ms);        // the clock's uptime at start (default 0) - JC_UPTIME_START_MS            // simulated ms since start, 64-bit (never wraps; millis() does)
    void waitForTasks();            // let a running download finish (in zero simulated time)
    void setTimezone(const char* posix);
    long utcOffsetAt(time_t utc);   // seconds east of UTC, DST included
    void setUtc(time_t utc);        // the simulated "now" (sim_modules.cpp)
    time_t utcNow();
    // Startup and download timing in simulated ms: random within ranges
    // measured on the clock (see sim_platform.cpp). startTiming() draws this
    // run's Wi-Fi-up and time-sync moments; each download draws its own.
    struct Range { unsigned long lo, hi; };
    extern Range setupTime, wifiUp, ntpAfterWifi, netMain, netZmanim, netGeo;
    extern unsigned long setupMs, wifiUpMs, ntpSyncMs;
    extern int64_t ntpSilentMs;   // --ntp-silent-hours: the last time sync that long ago (NTPManager::msSinceSync())
    void startTiming(uint32_t seed);
    void pinTiming(const std::string& name, unsigned long ms);   // "main#2" (2nd main download) or "main" (all)
    unsigned long drawTiming(const Range& r, const std::string& kind);   // one more value, by name (printed)
    // The full simulator (jcclock) only - the screen one leaves them alone:
    extern bool (*internetUp)();    // downloads fail when this says no (no network, or one without internet)
    extern bool (*urlFake)(const std::string& url, std::string& body);         // jcclock: the world's fake keywords - answers with this body
    extern int  (*urlFakeStatus)(const std::string& url);                      // jcclock: status code for a fake answer (default 200)
    extern bool (*urlFakeHdr)(const std::string& url, const std::string& name, std::string& value);  // jcclock: headers for a fake answer
    extern bool (*urlBlocked)(const std::string& url);   // ... or when this says the service is out of reach (jcclock: the world's "blocked")
    extern bool (*urlIsNetCheck)(const std::string& url);   // jcclock: the clock's internet check (Config.h CONNECTIVITY_CHECK_URL)
    extern bool liveNetwork;        // downloads for real, uncached, at their real speed (not the measured simulated one)
    extern bool fsFull;             // file writes fail when LittleFS's 4 MB is full (counted as LittleFS counts)
    extern float roomLux;           // what the light sensor reads
    extern bool lightSensorPresent; // false: not found, as without a sensor (asked for again by the clock)
    extern bool lightSensorFails;   // true: every read fails, as on an I2C error
}
