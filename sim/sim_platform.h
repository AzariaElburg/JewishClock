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
    // The HTTPClient stand-in's documented precision (2026-12-21, rebuilt 2026-12-23, sim_win.cpp simRunWatched). What the
    // stand-in controls is ONE interval: from the last data the watcher saw (curl's "request completely sent off" line, or
    // the last byte of the answer) to the moment it ends curl - N ms (setTimeout), never less, and at most
    // HTTP_WATCH_PRECISION_MS more. The stand-in measures that interval itself (httpWatched below) and tests judge it,
    // never the wall time of a call: that holds the PC's time to start curl and connect (measured 0.05-0.19 s on an idle
    // PC, 0.13-0.42 s in a test pass, 1-4 s with the PC at 60-87% of its cores - the first bounds of 400 and then 1000 ms
    // on the wall time both failed there, with nothing wrong in the timeout).
    // How it was measured (sim/http_watch_load.py: the test program's measuring mode, one silent POST of 24 bytes with
    // setTimeout 1000 ms, again and again, started BELOW_NORMAL as run_all_tests.py starts a display step, beside
    // sim/cpu_burner.py busy loops on this 8-core PC; the interval minus N, per run, 2026-12-23):
    //                                   old watcher (a 15 ms poll at the priority it inherited)     this one
    //   idle                            200 runs: median 4.6, max 17.9 ms                              200: median 1.0, max 1.7 ms
    //   4 normal burners                200: median 12.1, max 70.5                                     200: median 0.4, max 1.0
    //   6 normal                        200: median 10.5, max 30.4                                     200: median 0.4, max 0.8
    //   8 below-normal                  200: median 7.8, max 28.0                                      200: median 0.4, max 0.7
    //   16 below-normal                 200: median 7.9, max 32.7                                      200: median 0.4, max 0.8
    //   3 normal + 8 below-normal       200: median 10.6, max 92.7                                     200: median 0.4, max 0.8
    //   4 normal + 16 below-normal      131: median 22.0, max 2368 (10 over 115 ms)                    136: median 0.4, max 0.7
    // (the last: the test program and curl got a few % of the PC - curl took up to 8.5 s to start; every pass of the loops
    // stays far above that). The old watcher is the one that failed in loop 4 pass 4 (1166 ms for N = 1000) and twice on
    // 2026-12-21: a below-normal thread behind busier ones. The largest of all new runs is 1.7 ms; 6 is ~3x, rounded up.
    constexpr int HTTP_WATCH_PRECISION_MS = 6;
    // How often the files curl writes (headers, body) are looked at - handles kept open, a size read each look. Data seen
    // there is stamped when SEEN, so it can be up to this much older than its stamp: the honest lateness against the data
    // itself is PRECISION + POLL (11 ms; was 115, the poll and a starved thread included).
    constexpr int HTTP_WATCH_POLL_MS = 5;
    // Allowance for the part of a call that is neither startup, the server's pace nor the watched interval: ending curl
    // after the watcher decided (TerminateProcess + its exit - measured 3 ms at most since the killed curl is given HIGH
    // priority; 6.3 s without it on the busiest condition) and the HTTPClient's own bookkeeping around the run (the test
    // program's own threads at below normal: 7-19 ms idle, 3-146 ms under the loads above; only where the test program
    // itself gets a few % of the PC more - 3 s). 250 stays: ~1.7x the largest of the loads a pass has, and a half-second-late end trips it.
    constexpr int HTTP_CALL_OUTSIDE_MS = 250;
    extern int httpWatcherFallbacks;   // times the watcher never saw curl say "sent" and started its clock at the connect timeout (a test fails on any)
    // What the stand-in measured of the curl runs since httpWatchReset() (microseconds; one steady clock, summing to the runs' whole length):
    struct HttpWatched {
        int runs = 0;             // curl runs
        int killed = 0;           // of them ended by the watcher (the clock's -11) - not by curl itself
        long long startupUs = 0;  // the call to curl's first "sent" line (a run without one: all of it) - the PC's, not the stand-in's
        long long serverUs = 0;   // that line to the last data seen - the server's own pace
        long long watchedUs = 0;  // the last data seen to the watcher ending curl - THE interval the stand-in controls (0 if curl ended itself)
        long long tailUs = 0;     // from there to curl gone
    };
    extern HttpWatched httpWatched;
    inline void httpWatchReset() { httpWatched = HttpWatched(); }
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
    // jcclock (2026-12-18): a download's name lookup, through lwIP's name servers - false = no address (no connection,
    // after tookMs: lwIP's tries); true = looked up after tookMs (silent servers before the one that answered)
    extern bool (*nameLookup)(const std::string& url, uint64_t& tookMs);
    extern bool liveNetwork;        // downloads for real, uncached, at their real speed (not the measured simulated one)
    extern bool fsFull;             // file writes fail when LittleFS's 4 MB is full (counted as LittleFS counts)
    extern float roomLux;           // what the light sensor reads
    extern bool lightSensorPresent; // false: not found, as without a sensor (asked for again by the clock)
    extern bool lightSensorFails;   // true: every read fails, as on an I2C error
}
