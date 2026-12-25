// =============================================================================
// sim_main.cpp - JewishClock on the PC: the clock's own calendar, message and
// drawing code, driven on simulated time, writing the screen as images.
// Startup and loop follow src/main.cpp (keep in step with it). See sim/README.md.
//
//   jcsim --fs DIR --time "2026-10-16 12:00" [--seconds 90] --out DIR
//         [--live] [--speed 1] [--verbose] [--http-cache DIR]
//         [--epoch UTC_SECONDS] [--match DIR] [--print-epoch]
//         [--seed N] [--timing NAME=MS,...] [--instant-boot] [--demo-at SECONDS]
//         [--calibration content|pattern] [--setup-mode] [--every-message]
//
// --frame-diff FILE: per new frame, what changed in the window since the
// previous one: "changed rows<TAB>first..last row span<TAB>pixels from each
// row's first to last change<TAB>1 if a picture is on screen".
//
// --health-test SECONDS [--health-feed N,N,... --health-counter --health-never --health-pass US,US,...
//   --health-busy-ms MS --health-step-s S --health-clean-end --health-hold-open-s S --health-watch-size]: the hourly health record alone, hours of simulated time in a moment,
//   with made-up readings (sim/test_health_record.py). Simulator only.
//
// --every-message: a slides.txt line for every new message, also when its
// text is the same as before (e.g. a status line starting over).
//
// --setup-mode: the clock's setup screen (as with no Wi-Fi known).
//
// --calibration: the clock's calibration mode (Settings > Advanced) - the
// window frame on the normal content, or on the numbered test pattern.
//
// --time/--epoch is the moment of POWER ON. Like the clock, the simulator
// then connects, syncs its time and downloads, each taking a random time
// within the ranges measured on the real clock (sim_platform.cpp). Every
// value is printed by name ("timing main#1 = 3912 ms"): --seed repeats the
// whole run, --timing pins chosen values (setup, wifi, ntp, geo#N, main#N,
// zmanim#N; without #N: every one of that kind) to recreate one situation.
// --instant-boot: all zero, for checks of content only.
//
// Default mode: runs --seconds of simulated time and saves one BMP per slide
// shown (out/NNN.bmp) plus out/slides.txt ("NNN <local time> <scrollX> <text>").
// --live: runs in real time (x --speed), keeping out/latest.bmp + latest.txt
// current, for sim/viewer.py.
// =============================================================================

#include "Tunables.h"
#include <Arduino.h>
#include <string>
#include <vector>
#include <thread>
#include <chrono>
#include <filesystem>
#include "Config.h"
#include "NetHealth.h"
#include "Storage.h"
#include "Problems.h"
#include "Display.h"
#include "Calendar.h"
#include "MessageAggregator.h"
#include "NTPManager.h"
#include "WiFiManager.h"
#include "Location.h"
#include "LogLevel.h"
#include "Font.h"
#include "OnScreenElement.h"
#include "sim_platform.h"
#include "Texts.h"
#include "HealthRecord.h"
#include <LittleFS.h>
#include "DebugTime.h"
#include "Uptime.h"
#include <cstdint>

namespace stdfs = std::filesystem;
// sim_win.cpp: replaces a file even while the viewer reads it (a refused one: that frame skipped, the next comes)
bool simRenameReplace(const std::string& from, const std::string& to, std::string& err);

static AppConfig g_cfg;
static EventList g_events;

static const unsigned long STEP_MS = 16;   // Display::update()'s own frame interval

static std::string elementsText(const std::vector<OnScreenElement>& els) {
    std::string t;
    for (size_t i = 0; i < els.size(); i++) {
        if (i) t += " | ";
        t += els[i].type == OnScreenElementType::TEXT ? std::string(els[i].content.c_str()) : "[" + std::string(els[i].content.c_str()) + "]";
    }
    return t;
}

// Same BMP layout as the clock's /api/debug/screenshot (24-bit, bottom-up).
static bool writeBmp(const std::string& path, const uint16_t* fb) {
    const int W = TFT_WIDTH, H = TFT_HEIGHT, ROW = W * 3;
    const uint32_t total = 54 + ROW * H;
    std::vector<uint8_t> out(total, 0);
    auto put32 = [&out](int at, uint32_t v) { for (int k = 0; k < 4; k++) out[at + k] = (uint8_t)(v >> (8 * k)); };
    out[0] = 'B'; out[1] = 'M'; put32(2, total); put32(10, 54); put32(14, 40); put32(18, W); put32(22, H);
    out[26] = 1; out[28] = 24; put32(34, ROW * H);
    for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
        uint16_t c = fb[y * W + x];
        uint8_t* px = &out[54 + (H - 1 - y) * ROW + x * 3];
        px[0] = (uint8_t)((c & 0x1F) << 3); px[1] = (uint8_t)(((c >> 5) & 0x3F) << 2); px[2] = (uint8_t)(((c >> 11) & 0x1F) << 3);
    }
    std::string tmp = path + ".tmp";
    FILE* f = fopen(tmp.c_str(), "wb");
    if (!f) return false;
    fwrite(out.data(), 1, out.size(), f);
    fclose(f);
    std::string err;
    return simRenameReplace(tmp, path, err);
}

// Reads a 24-bit BMP written by writeBmp() or the clock's screenshot into
// top-down RGB rows (3 bytes per pixel).
static bool readBmp(const std::string& path, std::vector<uint8_t>& rgb) {
    FILE* f = fopen(path.c_str(), "rb");
    if (!f) return false;
    std::vector<uint8_t> in;
    uint8_t buf[65536]; size_t n;
    while ((n = fread(buf, 1, sizeof(buf), f)) > 0) in.insert(in.end(), buf, buf + n);
    fclose(f);
    const int W = TFT_WIDTH, H = TFT_HEIGHT, ROW = W * 3;
    if (in.size() < 54 + (size_t)ROW * H || in[0] != 'B' || in[1] != 'M') return false;
    uint32_t off = in[10] | in[11] << 8 | in[12] << 16 | (uint32_t)in[13] << 24;
    rgb.assign((size_t)ROW * H, 0);
    for (int y = 0; y < H; y++) memcpy(&rgb[(size_t)y * ROW], &in[off + (size_t)(H - 1 - y) * ROW], ROW);
    return true;
}

// Only the calibrated window counts: outside it (behind the box's frame) the
// panel keeps whatever startup screens left there - white on the clock, gold
// in the simulator for one run (2026-11-02: 3 pixels at x=0 failed every
// screenshot of a moment).
static int pixelDiff(const std::vector<uint8_t>& rgb, const uint16_t* fb) {
    int diff = 0;
    int x0 = std::max(0, g_cfg.calibX), y0 = std::max(0, g_cfg.calibY);
    int x1 = std::min<int>(TFT_WIDTH, g_cfg.calibX + g_cfg.calibW), y1 = std::min<int>(TFT_HEIGHT, g_cfg.calibY + g_cfg.calibH);
    for (int y = y0; y < y1; y++) {
        for (int x = x0; x < x1; x++) {
            int i = y * TFT_WIDTH + x;
            uint16_t c = fb[i];
            const uint8_t* p = &rgb[(size_t)i * 3];   // R, G, B in BMP order B, G, R
            if (p[0] != (uint8_t)((c & 0x1F) << 3) || p[1] != (uint8_t)(((c >> 5) & 0x3F) << 2) || p[2] != (uint8_t)(((c >> 11) & 0x1F) << 3)) diff++;
        }
    }
    return diff;
}

// --match DIR: DIR/index.txt lists the clock's screenshots, one per line:
// "<file>\t<scrollX>\t<screen text>". Every simulated frame showing the same
// text at the same scroll position is compared pixel by pixel; the result
// goes to DIR/match.txt ("<file>\t<result>\t<best different pixels>\t...")
// and the closest simulated frame to DIR/sim_<file>.
struct MatchTarget {
    std::string file, text; int scrollX = 0;
    std::vector<uint8_t> rgb;
    int best = -1;                 // fewest different pixels so far (-1 = never compared)
    bool textSeen = false; int nearestScroll = 1 << 30;
    std::vector<uint16_t> bestFrame;
};

static std::vector<MatchTarget> loadTargets(const std::string& dir) {
    std::vector<MatchTarget> out;
    FILE* f = fopen((dir + "/index.txt").c_str(), "rb");
    if (!f) { fprintf(stderr, "no %s/index.txt\n", dir.c_str()); std::exit(2); }
    char line[2048];
    while (fgets(line, sizeof(line), f)) {
        std::string s(line);
        while (!s.empty() && (s.back() == '\n' || s.back() == '\r')) s.pop_back();
        size_t a = s.find('\t'), b = a == std::string::npos ? a : s.find('\t', a + 1);
        if (b == std::string::npos) continue;
        MatchTarget t;
        t.file = s.substr(0, a); t.scrollX = atoi(s.substr(a + 1, b - a - 1).c_str()); t.text = s.substr(b + 1);
        if (!readBmp(dir + "/" + t.file, t.rgb)) { fprintf(stderr, "cannot read %s\n", t.file.c_str()); continue; }
        out.push_back(std::move(t));
    }
    fclose(f);
    return out;
}

static std::string localStamp() {
    time_t t = NTPManager::getTime();
    struct tm tm; localtime_r(&t, &tm);
    char b[32]; strftime(b, sizeof(b), "%Y-%m-%d %H:%M:%S", &tm);
    return b;
}

// ── The hourly health record's test values (--health-feed / --health-counter / --health-pass / --health-test; sim/test_health_record.py) ──
// The clock registers real readers (src/HealthSources.cpp); the screen simulator has no chip to read, so a test says what to read.
// None of these exists in the clock: only here, in the simulator.
static std::vector<int64_t> g_healthFeed;      // gauge "testFeed": the next of these at each reading, round and round
static bool     g_healthCounter = false;       // counter "testCount": 7 more at each reading
static std::vector<uint32_t> g_healthPass;     // each simulated second of --health-test: notePass() with each of these
static int64_t  g_healthBusyMs = 0;            // --health-busy-ms: the screen counts as still only this long after a write began waiting
static bool     g_healthTest = false, g_healthCleanEnd = false;
static double   g_healthTestSeconds = 0;
static bool healthFeedRead(int64_t& v) {
    static size_t reads = 0;
    if (g_healthFeed.empty()) return false;
    v = g_healthFeed[reads++ % g_healthFeed.size()];
    return true;
}
static bool healthCounterRead(int64_t& v) {
    static int64_t total = 0;
    total += 7;
    v = total;
    return true;
}
static int64_t g_healthStepMs = 1000;          // --health-step-s: simulated time per step of --health-test
static bool g_healthNever = false;            // gauge "testNever": a value that does not exist here - must come out as "not available"
static bool healthNeverRead(int64_t&) { return false; }
static bool healthBusyStill(int64_t waitingSinceMs) { return Uptime::ms() - waitingSinceMs >= g_healthBusyMs; }
static std::vector<int64_t> parseNumbers(const std::string& list) {
    std::vector<int64_t> out;
    size_t pos = 0;
    while (pos < list.size()) {
        size_t end = list.find(',', pos);
        if (end == std::string::npos) end = list.size();
        out.push_back(atoll(list.substr(pos, end - pos).c_str()));
        pos = end + 1;
    }
    return out;
}

static void setupLikeTheClock() {   // src/main.cpp setup(), minus hardware
    Storage::begin();
    if (!g_healthFeed.empty()) HealthRecord::addGauge("testFeed", healthFeedRead);
    if (g_healthNever) HealthRecord::addGauge("testNever", healthNeverRead);
    if (g_healthCounter) HealthRecord::addCounter("testCount", healthCounterRead);
    HealthRecord::begin("sim", "SIMULATED");   // as main.cpp: after the file system (no chip readers here - HealthSources.cpp is the clock's)
    Storage::loadConfig(g_cfg);
    Logging::setLevel(Logging::parseLevelName(g_cfg.logLevel, LogLevel::INFO));
    NTPManager::setDebugOffset(0);   // the simulator sets "now" itself (--time)
    Storage::loadEvents(g_events);
    DisplayManager::begin();
    DisplayManager::setWindow(g_cfg.calibX, g_cfg.calibY, g_cfg.calibW, g_cfg.calibH);
    DisplayManager::setTearUs(g_cfg.calibTearUs);
    DisplayManager::preloadImages();
    DisplayManager::setScrollSpeed(g_cfg.scrollSpeed);
    fontSetSpacing((uint8_t)g_cfg.fontCharGapPx, (uint8_t)g_cfg.fontWordGapPx);
    fontSetWidthScale((uint8_t)g_cfg.fontWidthScalePct);
    {
        const char* ntp[NTP_SERVER_SLOTS];
        for (int i = 0; i < NTP_SERVER_SLOTS; i++) ntp[i] = g_cfg.ntpServers[i];
        NTPManager::begin(ntp, NTP_SERVER_SLOTS, g_cfg.tzPOSIX);   // as main.cpp
    }
    Calendar::begin(g_cfg);
    MessageAggregator::begin(g_cfg, g_events);
    WiFiManager::begin(g_cfg);
    // The clock's setup() takes ~3.9 s (display, file system, Wi-Fi start);
    // the simulator's takes none - so wait out the clock's, drawn like the
    // other startup times (Sim::setupTime, sim_platform.cpp).
    Sim::advanceMillis(Sim::setupMs);
}

static uint32_t g_lastMessageId = 0;
static long g_demoAtMs = -1;   // --demo-at: press the web page's Demo button at this simulated ms
static int  g_calibration = 0; // --calibration: 0 off, 1 content, 2 pattern
static bool g_everyMessage = false; // --every-message
static std::string g_frameDiffPath; // --frame-diff FILE
static void loopLikeTheClock() {    // src/main.cpp loop(), minus hardware
    NTPManager::beginPass();
    NTPManager::loop();
    WiFiManager::loop();
    Location::loop(g_cfg);
    bool hasTime = NTPManager::isSynced() || Calendar::getToday().hYear != 0;
    bool showOverlay = (millis() < MessageAggregator::BOOT_OVERLAY_MS) || (!hasTime && WiFiManager::isApActive());
    if (g_demoAtMs >= 0 && (long)millis() >= g_demoAtMs) { MessageAggregator::requestDemo(true); g_demoAtMs = -1; }
    Calendar::update(g_cfg, g_events);
    NetHealth::loop(WiFiManager::offlineForMs() == 0 && WiFiManager::connectedSlot() >= 0);   // as src/main.cpp
    Sim::waitForTasks();             // the download task is idle, or asleep until its answer is due
    MessageAggregator::loop(g_cfg, showOverlay);
    DisplayManager::setScrollSpeed(g_cfg.scrollSpeed);   // night-mode factor not simulated
    uint32_t msgId = MessageAggregator::getCurrentMessageId();
    if (msgId != g_lastMessageId) {
        DisplayManager::setMessage(MessageAggregator::getMessageElements(), MessageAggregator::getCurrentColor(), g_cfg);
        g_lastMessageId = msgId;
    }
    DisplayManager::update(g_cfg);
    DisplayManager::retryPassingFailures();   // as main.cpp
    Storage::loop(g_cfg);
    Problems::loop();   // as main.cpp (its file: in this simulator's memory flash)
    HealthRecord::loop();   // as main.cpp: nothing is registered here unless a test says so (--health-*)
    NTPManager::endPass();
    Sim::advanceMillis(STEP_MS);
}

static time_t parseLocalTime(const std::string& s, bool utc) {
    struct tm tm{}; int sec = 0;
    if (sscanf(s.c_str(), "%d-%d-%d %d:%d:%d", &tm.tm_year, &tm.tm_mon, &tm.tm_mday, &tm.tm_hour, &tm.tm_min, &sec) < 5) {
        fprintf(stderr, "bad --time \"%s\" (expected \"YYYY-MM-DD HH:MM[:SS]\")\n", s.c_str()); std::exit(2);
    }
    tm.tm_year -= 1900; tm.tm_mon -= 1; tm.tm_sec = sec;
    time_t wall = sim_timegm(&tm);
    if (utc) return wall;
    // Local -> UTC: two passes handle the DST edge correctly.
    time_t guess = wall - Sim::utcOffsetAt(wall);
    return wall - Sim::utcOffsetAt(guess);
}

// --health-test SECONDS: the hourly health record alone (no calendar, no screen), a second of simulated time per step -
// hours in a moment. Each step: the time server's state, the --health-pass numbers, then the record's own step. Prints
// "health-event <uptime ms> <unix s> waiting=<0|1>" whenever a closed hour starts or stops waiting for its write
// (sim/test_health_record.py), "health-clean <unix s> <local HH:MM>" whenever the record's file was rewritten (the daily clean-up or
// the size cap's trim), and "health-end ..." at the end. --health-clean-end: ends as a restart the clock makes does.
// --health-hold-open-s S: the record's file is held open (as a request reading it slowly would) for the first S seconds -
// a rewrite cannot rename over it meanwhile (the flash stand-in refuses as the chip's file system does).
static int64_t g_healthHoldOpenS = 0;
static bool g_healthWatchSize = false;   // --health-watch-size: every step the two files' total is looked at; "health-size most=N" at the end
static void runHealthTest() {
    const int64_t endMs = Uptime::ms() + (int64_t)(g_healthTestSeconds * 1000);   // 64-bit: millis() would wrap in a long run
    const int64_t startMs = Uptime::ms();
    bool waiting = false;
    uint32_t rewrites = 0, runs = 0;
    size_t mostBytes = 0;
    File held;
    if (g_healthHoldOpenS > 0) held = LittleFS.open(HEALTH_RECORD_PATH, "r");
    while (Uptime::ms() < endMs) {
        NTPManager::loop();   // the simulator's time server: synced from Sim::ntpSyncMs
        if (held && Uptime::ms() - startMs >= g_healthHoldOpenS * 1000) held.close();
        for (uint32_t us : g_healthPass) HealthRecord::notePass(us);
        HealthRecord::step(Uptime::ms(), (int64_t)debugAdjustedNow(), g_healthBusyMs > 0 ? healthBusyStill : nullptr);
        if (HealthRecord::writeIsWaiting() != waiting) {
            waiting = !waiting;
            fprintf(stderr, "health-event %lld %lld waiting=%d\n", (long long)Uptime::ms(), (long long)debugAdjustedNow(), waiting ? 1 : 0);
        }
        if (HealthRecord::cleanRuns() != runs) {
            runs = HealthRecord::cleanRuns();
            time_t t = (time_t)HealthRecord::lastCleanRunAt();
            struct tm lt; localtime_r(&t, &lt);
            fprintf(stderr, "health-run %lld %02d:%02d\n", (long long)t, lt.tm_hour, lt.tm_min);
        }
        if (g_healthWatchSize) {   // the two files together, the most they ever held (sim/test_health_record.py: the cap)
            size_t total = 0;
            for (const char* p : { HEALTH_RECORD_PATH, HEALTH_RECORD_OLD_PATH }) { File f = LittleFS.open(p, "r"); if (f) { total += f.size(); f.close(); } }
            if (total > mostBytes) mostBytes = total;
        }
        if (HealthRecord::cleanRewrites() != rewrites) {
            rewrites = HealthRecord::cleanRewrites();
            time_t t = (time_t)HealthRecord::lastCleanedAt();
            struct tm lt; localtime_r(&t, &lt);
            fprintf(stderr, "health-clean %lld %02d:%02d\n", (long long)t, lt.tm_hour, lt.tm_min);
        }
        Sim::advanceMillis((unsigned long)g_healthStepMs);
    }
    if (held) held.close();
    if (g_healthWatchSize) fprintf(stderr, "health-size most=%zu\n", mostBytes);
    if (g_healthCleanEnd) HealthRecord::writeWaiting();
    fprintf(stderr, "health-end %lld %lld waiting=%d growth=%zu\n", (long long)Uptime::ms(), (long long)debugAdjustedNow(), HealthRecord::writeIsWaiting() ? 1 : 0, HealthRecord::growthLeft());
    // The end of the run is a power cut (or the restart's own writes are done): nothing is closed or destroyed - a clean-up
    // still under way leaves its copy behind, as it would on the chip, and the next start removes it. (Destroying its open
    // files after the flash stand-in's own lock is gone crashed the program on the way out.)
    fflush(stderr);
    fflush(stdout);
    std::_Exit(0);
}

extern "C" __declspec(dllimport) int __stdcall SetConsoleOutputCP(unsigned int);   // windows.h clashes with the stubs
void simInstallCrashReport(const char* threadName);   // sim_win.cpp: a crash says where (stack)

int main(int argc, char** argv) {
    SetConsoleOutputCP(65001);   // the log is UTF-8 (Hebrew): without this a console shows it as code page 437
    simInstallCrashReport("main");
    std::string fsDir = "sim_fs", outDir = "sim_out", when, cacheDir, matchDir;
    double seconds = 90, speed = 1; bool live = false, utc = false, printEpoch = false; long long epoch = -1;
    uint32_t seed = 0; bool seedGiven = false;
    std::string measureFile;   // --measure FILE: each line's width in pixels (UTF-8 file - Windows turns Hebrew arguments into "?")
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto next = [&]() -> std::string { if (i + 1 >= argc) { fprintf(stderr, "%s needs a value\n", a.c_str()); std::exit(2); } return argv[++i]; };
        if (a == "--fs") fsDir = next();
        else if (a == "--out") outDir = next();
        else if (a == "--time") when = next();
        else if (a == "--utc") utc = true;
        else if (a == "--seconds") seconds = atof(next().c_str());
        else if (a == "--live") live = true;
        else if (a == "--speed") speed = atof(next().c_str());
        else if (a == "--verbose") Sim::quiet = false;
        else if (a == "--http-cache") cacheDir = next();
        else if (a == "--epoch") epoch = atoll(next().c_str());
        else if (a == "--match") matchDir = next();
        else if (a == "--print-epoch") printEpoch = true;
        else if (a == "--seed") { seed = (uint32_t)strtoul(next().c_str(), nullptr, 10); seedGiven = true; }
        else if (a == "--timing") {   // "main#1=6000,zmanim=7400,wifi=12000" - pin these values
            std::string list = next();
            size_t pos = 0;
            while (pos < list.size()) {
                size_t end = list.find(',', pos); if (end == std::string::npos) end = list.size();
                std::string item = list.substr(pos, end - pos);
                size_t eq = item.find('=');
                if (eq == std::string::npos) { fprintf(stderr, "--timing: expected name=ms, got \"%s\"\n", item.c_str()); return 2; }
                Sim::pinTiming(item.substr(0, eq), strtoul(item.c_str() + eq + 1, nullptr, 10));
                pos = end + 1;
            }
        }
        else if (a == "--demo-at") g_demoAtMs = (long)(atof(next().c_str()) * 1000);
        else if (a == "--every-message") g_everyMessage = true;
        else if (a == "--ntp-silent-hours") Sim::ntpSilentMs = (int64_t)(atof(next().c_str()) * 3600000.0);
        else if (a == "--frame-diff") g_frameDiffPath = next();
        else if (a == "--measure") measureFile = next();
        else if (a == "--setup-mode") { extern bool g_simSetupMode; g_simSetupMode = true; }
        else if (a == "--calibration") {
            std::string m = next();
            if (m == "content") g_calibration = 1; else if (m == "pattern") g_calibration = 2;
            else { fprintf(stderr, "--calibration: content or pattern\n"); return 2; }
        }
        else if (a == "--down") {   // "hebcal.com@60-7200": downloads whose address contains the text fail
            // (5 s connect timeout) from 60 s to 7200 s after power-on (simulated); without @: all along.
            // Each download is then listed on stderr: "download <millis> ok|down <url>" (sim/test_retry.py).
            static std::string text; static unsigned long fromMs = 0, untilMs = ~0UL;
            std::string v = next();
            size_t at = v.find('@');
            text = v.substr(0, at);
            if (at != std::string::npos) {
                double f = 0, u = 0;
                if (sscanf(v.c_str() + at + 1, "%lf-%lf", &f, &u) != 2) { fprintf(stderr, "--down: TEXT[@FROM-UNTIL seconds]\n"); return 2; }
                fromMs = (unsigned long)(f * 1000); untilMs = (unsigned long)(u * 1000);
            }
            Sim::urlBlocked = [](const std::string& url) {
                unsigned long t = millis();
                return url.find(text) != std::string::npos && t >= fromMs && t < untilMs;
            };
        }
        else if (a == "--texts") {   // the screen's system messages (Texts.h), as /api/texts gives them
            JsonDocument d; Texts::toJson(d);
            std::vector<char> buf(measureJson(d) + 1); serializeJson(d, buf.data(), buf.size()); puts(buf.data()); return 0;   // sized to the answer: a fixed buffer cut the growing list off
        }
        else if (a == "--tunables") {   // the tunables tests depend on (Tunables.h), as /api/tunables gives them
            JsonDocument d; Tunables::toJson(d);
            std::vector<char> buf(measureJson(d) + 1); serializeJson(d, buf.data(), buf.size()); puts(buf.data()); return 0;   // sized to the answer: a fixed buffer cut the growing list off
        }
        else if (a == "--health-feed") { for (int64_t v : parseNumbers(next())) g_healthFeed.push_back(v); }   // gauge testFeed's readings
        else if (a == "--health-step-s") g_healthStepMs = (int64_t)(atof(next().c_str()) * 1000);
        else if (a == "--health-never") g_healthNever = true;  // gauge testNever, never readable
        else if (a == "--health-counter") g_healthCounter = true;                                       // counter testCount
        else if (a == "--health-pass") { for (int64_t v : parseNumbers(next())) g_healthPass.push_back((uint32_t)v); }   // notePass() values
        else if (a == "--health-busy-ms") g_healthBusyMs = atoll(next().c_str());
        else if (a == "--health-clean-end") g_healthCleanEnd = true;   // ends as a restart the clock makes does: writeWaiting()
        else if (a == "--health-hold-open-s") g_healthHoldOpenS = atoll(next().c_str());   // see runHealthTest()
        else if (a == "--health-watch-size") g_healthWatchSize = true;
        else if (a == "--health-test") { g_healthTest = true; g_healthTestSeconds = atof(next().c_str()); }   // see runHealthTest()
        else if (a == "--instant-boot") Sim::setupTime = Sim::wifiUp = Sim::ntpAfterWifi = Sim::netMain = Sim::netZmanim = Sim::netGeo = {0, 0};
        else { fprintf(stderr, "unknown option %s\n", a.c_str()); return 2; }
    }
    if (!seedGiven) seed = (uint32_t)std::chrono::steady_clock::now().time_since_epoch().count();
    if (!printEpoch) fprintf(stderr, "timing: --seed %u\n", seed);
    Sim::startTiming(seed);
    Sim::fsRoot = fsDir;
    Sim::httpCacheDir = cacheDir.empty() ? fsDir + "/../http_cache" : cacheDir;
    Sim::urlIsNetCheck = [](const std::string& url) { return url == CONNECTIVITY_CHECK_URL; };   // answered here (sim_platform.cpp)
    std::error_code ec;
    stdfs::create_directories(outDir, ec);

    // The time zone must be known before --time can be read as local time.
    Storage::begin();
    { AppConfig probe; Storage::loadConfig(probe); Sim::setTimezone(probe.tzPOSIX); }
    // (time)(...): the PC's real clock - plain time() is the simulated ESP32 one (sim_force.h)
    Sim::setUtc(epoch >= 0 ? (time_t)epoch : when.empty() ? (time)(nullptr) : parseLocalTime(when, utc));
    if (printEpoch) {   // --time read in the clock's own time zone, as UTC seconds
        printf("%lld\n", (long long)Sim::utcNow());
        return 0;
    }
    setupLikeTheClock();
    if (!measureFile.empty()) {   // does a wording stand still? It must fit the window (calibW)
        FILE* f = fopen(measureFile.c_str(), "rb");
        if (!f) { fprintf(stderr, "cannot read %s\n", measureFile.c_str()); return 2; }
        char line[512];
        while (fgets(line, sizeof(line), f)) {
            std::string m(line);
            while (!m.empty() && (m.back() == '\n' || m.back() == '\r')) m.pop_back();
            if (!m.empty()) printf("%d\t%d\t%s\n", DisplayManager::measureString(m.c_str()), g_cfg.calibW, m.c_str());
        }
        fclose(f);
        return 0;
    }
    if (g_healthTest) { runHealthTest(); return 0; }
    if (g_calibration) {   // as the web page's Calibrate switch does
        DisplayManager::setCalibrationPattern(g_calibration == 2);
        DisplayManager::setMode(DisplayMode::Calibration);
    }

    uint16_t* fb = nullptr;
    std::vector<uint16_t> frame((size_t)TFT_WIDTH * TFT_HEIGHT);
    if (live) {
        auto start = std::chrono::steady_clock::now();
        auto lastWrite = start - std::chrono::seconds(1);
        unsigned long simStart = millis();
        for (;;) {
            loopLikeTheClock();
            auto nowReal = std::chrono::steady_clock::now();
            if (nowReal - lastWrite >= std::chrono::milliseconds(50) && DisplayManager::copyFrame(frame.data())) {   // ~20 pictures a second is plenty for the viewer
                lastWrite = nowReal;
                writeBmp(outDir + "/latest.bmp", frame.data());
                FILE* t = fopen((outDir + "/latest.txt.tmp").c_str(), "wb");
                if (t) {
                    std::string line = localStamp() + "\n" + elementsText(DisplayManager::getCurrentMessageElements()) + "\n";
                    fwrite(line.data(), 1, line.size(), t); fclose(t);
                    std::string err;
                    simRenameReplace(outDir + "/latest.txt.tmp", outDir + "/latest.txt", err);
                }
            }
            double simElapsed = (millis() - simStart) / 1000.0;
            auto target = start + std::chrono::duration<double>(simElapsed / speed);
            std::this_thread::sleep_until(target);
        }
    }

    std::vector<MatchTarget> targets;
    if (!matchDir.empty()) targets = loadTargets(matchDir);
    FILE* list = fopen((outDir + "/slides.txt").c_str(), "wb");
    std::string lastText; int n = 0; uint32_t lastId = 0;
    FILE* diffOut = g_frameDiffPath.empty() ? nullptr : fopen(g_frameDiffPath.c_str(), "wb");
    std::vector<uint16_t> prevFrame;
    unsigned long endMs = millis() + (unsigned long)(seconds * 1000);
    while (millis() < endMs) {
        loopLikeTheClock();
        std::vector<OnScreenElement> shown; int scrollX = 0;
        if (!DisplayManager::copyFrame(frame.data(), &shown, &scrollX)) continue;
        std::string text = elementsText(shown);
        for (auto& t : targets) {
            if (t.best == 0 || t.text != text) continue;
            t.textSeen = true;
            if (abs(scrollX - t.scrollX) < abs(t.nearestScroll - t.scrollX)) t.nearestScroll = scrollX;
            if (scrollX != t.scrollX) continue;
            int d = pixelDiff(t.rgb, frame.data());
            if (t.best < 0 || d < t.best) { t.best = d; t.bestFrame = frame; }
        }
        if (diffOut) {   // --frame-diff: what changed in the window since the previous frame
            if (!prevFrame.empty() && prevFrame != frame) {
                int x0 = std::max(0, g_cfg.calibX), y0 = std::max(0, g_cfg.calibY);
                int x1 = std::min<int>(TFT_WIDTH, g_cfg.calibX + g_cfg.calibW), y1 = std::min<int>(TFT_HEIGHT, g_cfg.calibY + g_cfg.calibH);
                int rows = 0, first = -1, last = -1; long px = 0;
                for (int y = y0; y < y1; y++) {
                    const uint16_t* a = &frame[(size_t)y * TFT_WIDTH]; const uint16_t* b = &prevFrame[(size_t)y * TFT_WIDTH];
                    int l = -1, r = -1;
                    for (int x = x0; x < x1; x++) if (a[x] != b[x]) { if (l < 0) l = x; r = x; }
                    if (l < 0) continue;
                    rows++; px += r - l + 1; if (first < 0) first = y; last = y;
                }
                bool image = false;
                for (auto& e : shown) image |= e.type != OnScreenElementType::TEXT;
                if (rows) fprintf(diffOut, "%d\t%d\t%ld\t%d\n", rows, last - first + 1, px, image ? 1 : 0);
            }
            prevFrame = frame;
        }
        uint32_t id = MessageAggregator::getCurrentMessageId();
        if (text != lastText || (g_everyMessage && id != lastId)) {   // a new slide is on screen: save its first frame
            lastText = text; lastId = id;
            char name[32]; snprintf(name, sizeof(name), "%03d.bmp", n);
            writeBmp(outDir + "/" + name, frame.data());
            fprintf(list, "%03d\t%s\t%d\t%s\n", n, localStamp().c_str(), scrollX, text.c_str());
            fflush(list);
            n++;
        }
    }
    fclose(list);
    if (diffOut) fclose(diffOut);
    (void)fb;
    printf("%d slide(s) -> %s/slides.txt\n", n, outDir.c_str());
    if (!targets.empty()) {
        FILE* m = fopen((matchDir + "/match.txt").c_str(), "wb");
        int same = 0;
        for (auto& t : targets) {
            const char* result = t.best == 0 ? "SAME" : t.best > 0 ? "DIFFERENT" : t.textSeen ? "NO-FRAME-AT-SCROLL" : "TEXT-NEVER-SHOWN";
            if (t.best == 0) same++;
            fprintf(m, "%s\t%s\t%d\t%d\t%d\t%s\n", t.file.c_str(), result, t.best, t.scrollX,
                    t.textSeen ? t.nearestScroll : 0, t.text.c_str());
            if (t.best > 0) writeBmp(matchDir + "/sim_" + t.file, t.bestFrame.data());
        }
        fclose(m);
        printf("match: %d of %zu screenshots identical -> %s/match.txt\n", same, targets.size(), matchDir.c_str());
    }
    return 0;
}
