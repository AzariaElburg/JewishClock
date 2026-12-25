// =============================================================================
// sim_platform.cpp - the PC side of the stand-ins in sim/stubs (simulator only).
// Simulated time, files, downloads, the one background task, time zones.
// See sim/README.md.
// =============================================================================

#include <Arduino.h>
#include <LittleFS.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <esp_system.h>
#include <esp_mac.h>
#include <soc/spi_struct.h>
#include <freertos/task.h>
#include <Arduino_GFX_Library.h>
#include "sim_platform.h"
#include "sim_disk_call.h"

// === TUNABLES ===
static const uint64_t LOCAL_NET_CHECK_ANSWER_MS = 40;   // the internet check answered locally: about a near server's round trip
#include "Tunables.h"
TUNABLE_SHARED_AS(HTTPCLIENT_DEFAULT_TCP_TIMEOUT, HTTPCLIENT_DEFAULT_TCP_TIMEOUT)   // the stand-in's connect timeout (tests)

#include <process.h>   // _getpid
#include <filesystem>
#include <chrono>
#include <thread>
#include <mutex>
#include <condition_variable>
#include <string>
#include <atomic>
#include <map>
#include <random>

namespace stdfs = std::filesystem;

std::string simWhoHolds(const std::string& path);   // sim_win.cpp
int simRun(const std::string& cmd);                  // sim_win.cpp: a helper program, without the clock's open files
// sim_win.cpp: curl watched for the library's "no data for that long" (see there); idleKill = ended for that
int simRunWatched(const std::string& cmd, const std::vector<std::string>& progressFiles, int connectMs, int idleMs,
                  bool& idleKill, bool& markerSeen, long long times[4]);
int Sim::httpWatcherFallbacks = 0;
Sim::HttpWatched Sim::httpWatched;
bool simRenameReplace(const std::string& from, const std::string& to, std::string& err);   // sim_win.cpp

// ── Simulated time ────────────────────────────────────────────────────────────
// Simulated time since start, 64-bit - like the ESP32's esp_timer, which the
// system time runs on. millis() is its low 32 bits (unsigned long is 32-bit here
// as on the ESP32), so it wraps after 49.7 days exactly as on the clock.
// JC_UPTIME_START_MS (2026-11-14, read by sim_clock_main.cpp - jcsim's own
// simulated-time loop isn't made for it): the clock's uptime starts there instead of 0
// - esp_timer (Uptime::ms(), the firmware's only clock since 2026-11-14) and millis()
// alike: e.g. a few minutes before 24.8 / 49.7 days, or 1000 years (sim/run_all_tests.py
// --uptime-start). The simulator's own timing (Sim::uptimeMs) and the system time are
// not moved by it.
static std::atomic<uint64_t> g_simMs{0};
static std::atomic<uint64_t> g_msStart{0};   // Sim::setUptimeStart() - the full simulator only
void Sim::setUptimeStart(uint64_t ms) { g_msStart = ms; }
// The full simulator runs in real time: its uptime follows the PC's clock continuously, to the
// microsecond, as the ESP32's timer does (Sim::followRealTime()). Until 2026-11-20 it moved
// only between loop passes - standing still during one, then jumping: everything read during a
// pass got a stale time (the web server's answers, NTP's stamp of a reply's arrival - a
// "stand-in behaving like a shortcut", found by resilience ntp). It may still run ahead of the
// PC (a delay() in the clock's code); jcsim's simulated time (no followRealTime) is unchanged.
static std::atomic<int64_t> g_realStartUs{-1};
static int64_t steadyUs() {
    return std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
void Sim::followRealTime() { g_realStartUs = steadyUs() - (int64_t)g_simMs.load() * 1000; }
static uint64_t nowUs() {
    uint64_t s = g_simMs.load() * 1000ULL;
    int64_t r = g_realStartUs.load();
    if (r >= 0) {
        int64_t e = steadyUs() - r;
        if (e > (int64_t)s) return (uint64_t)e;
    }
    return s;
}
unsigned long millis() { return (unsigned long)((g_msStart * 1000ULL + nowUs()) / 1000ULL); }
unsigned long micros() { return (unsigned long)(g_msStart * 1000ULL + nowUs()); }
int64_t simUptimeUs() { return (int64_t)(g_msStart * 1000ULL + nowUs()); }
uint64_t Sim::uptimeMs() { return g_simMs; }
// In real time (the full simulator) a delay really waits, as on the ESP32 (2026-11-20: it only
// moved the counter on - the uptime then stood still until real time caught up, and the first
// NTP time, taken right after the clock's own Wi-Fi started (its delay(100)), was set during that
// standstill: the clock ended up ~65 ms behind, its round trip read as -1 ms). jcsim: moves on.
void delay(unsigned long ms) {
    if (g_realStartUs.load() >= 0) {
        std::this_thread::sleep_for(std::chrono::milliseconds(ms));
        uint64_t now = nowUs() / 1000ULL;
        if (now > g_simMs.load()) g_simMs = now;
        return;
    }
    g_simMs = nowUs() / 1000ULL + ms;
}
// Sim::advanceMillis: below, with the background task it has to wait for.

// ── Startup and network timing, as measured on the real clock ─────────────────
// Each run draws its times at random within these ranges: the shortest and
// longest seen on the clock (2026-10-18: 11-12 restarts, its own log over
// USB - sim/measure_boot.py), widened by 30% down and 50% up, to cover
// plausible times not seen yet.
//                        seen on the clock      range used
//   setup() done         3.86 - 4.33 s          2.7 - 6.5 s   (saved calendar loaded; 4.33 since images preload, 2026-10-18)
//   Wi-Fi up             9.8 - 13.5 s           6.9 - 20.2 s
//   time sync after it   0.5 - 5.2 s            0.35 - 7.8 s  (~0.6 or ~5.1: one retry)
//   location lookup      0.08 - 2.1 s           0.06 - 3.2 s
//   main Hebcal download 1.9 - 4.0 s            1.4 - 6.1 s
//   Hebcal zmanim        3.85 - 4.9 s           2.7 - 7.4 s
//
// Each value is computed from (seed, what it is for, which occurrence) -
// e.g. "the 2nd zmanim download" - not taken from one running sequence, so
// a run's values don't shift when the code makes one more or one fewer
// download somewhere. Names: setup, wifi, ntp, geo#N, main#N, zmanim#N.
// Every value used is printed; --seed repeats them all, --timing pins any
// of them (Sim::pinTiming).
Sim::Range Sim::setupTime{2700, 6500}, Sim::wifiUp{6900, 20200}, Sim::ntpAfterWifi{350, 7800};
Sim::Range Sim::netMain{1400, 6100}, Sim::netZmanim{2700, 7400}, Sim::netGeo{60, 3200};
unsigned long Sim::setupMs = 0, Sim::wifiUpMs = 0, Sim::ntpSyncMs = 0;
int64_t Sim::ntpSilentMs = 0;
static uint32_t g_seed = 0;
static std::map<std::string, unsigned long> g_pinned;      // "main#2" -> ms, or "main" -> ms for every one
static std::map<std::string, int> g_occurrences;
static std::mutex g_drawLock;
static uint64_t mix64(uint64_t x) {   // splitmix64 finalizer
    x += 0x9E3779B97F4A7C15ULL;
    x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ULL;
    x = (x ^ (x >> 27)) * 0x94D049BB133111EBULL;
    return x ^ (x >> 31);
}
static unsigned long draw(const Sim::Range& r, const std::string& kind) {
    std::lock_guard<std::mutex> lk(g_drawLock);
    bool counted = kind == "geo" || kind == "main" || kind == "zmanim";
    std::string name = counted ? kind + "#" + std::to_string(++g_occurrences[kind]) : kind;
    unsigned long v;
    auto pin = g_pinned.find(name);
    if (pin == g_pinned.end()) pin = g_pinned.find(kind);
    if (pin != g_pinned.end()) v = pin->second;
    else {
        uint64_t h = mix64(g_seed);
        for (char c : name) h = mix64(h ^ (uint8_t)c);
        v = r.hi <= r.lo ? r.lo : r.lo + (unsigned long)(h % (r.hi - r.lo + 1));
    }
    fprintf(stderr, "timing %s = %lu ms%s\n", name.c_str(), v, pin != g_pinned.end() ? " (pinned)" : "");
    return v;
}
void Sim::pinTiming(const std::string& name, unsigned long ms) { g_pinned[name] = ms; }
unsigned long Sim::drawTiming(const Range& r, const std::string& kind) { return draw(r, kind); }
bool (*Sim::internetUp)() = nullptr;
bool (*Sim::urlBlocked)(const std::string&) = nullptr;
bool (*Sim::urlIsNetCheck)(const std::string&) = nullptr;
bool (*Sim::nameLookup)(const std::string&, uint64_t&) = nullptr;
bool (*Sim::urlFake)(const std::string&, std::string&) = nullptr;
int  (*Sim::urlFakeStatus)(const std::string&) = nullptr;
bool (*Sim::urlFakeHdr)(const std::string&, const std::string&, std::string&) = nullptr;
bool Sim::liveNetwork = false;
float Sim::roomLux = 120.0f;
bool Sim::lightSensorPresent = true;
bool Sim::lightSensorFails = false;
void Sim::startTiming(uint32_t seed) {
    g_seed = seed;
    setupMs   = draw(setupTime, "setup");
    wifiUpMs  = std::max(draw(wifiUp, "wifi"), setupMs);   // Wi-Fi starts in setup(), can't be up before it ends
    ntpSyncMs = wifiUpMs + draw(ntpAfterWifi, "ntp");      // "ntp": time from Wi-Fi up to the first sync
}
static unsigned long latencyFor(const std::string& url) {
    if (url.find("hebcal.com/zmanim") != std::string::npos) return draw(Sim::netZmanim, "zmanim");
    if (url.find("hebcal.com") != std::string::npos)        return draw(Sim::netMain, "main");
    return draw(Sim::netGeo, "geo");
}

// ── Globals the clock's code expects ──────────────────────────────────────────
HardwareSerial Serial;
EspClass ESP;
WiFiClass WiFi;     // the screen simulator's (stubs/WiFi.h) or the full one's (clock_stubs/WiFi.h, sim_wifi.cpp)
spi_dev_t GPSPI2, GPSPI3;
bool Sim::quiet = true;
bool Sim::realTiming = false;   // jcclock turns it on (sim_clock_main.cpp)
void Sim::espDelay(double typicalMs, double ceilingMs, double rareMin, double rareMax) {
    if (!realTiming || typicalMs <= 0) return;
    // one generator per thread (the clock's tasks run side by side), seeded from the run's seed and the thread
    thread_local std::mt19937 rng([] {
        const char* s = getenv("JC_TEST_SEED");
        return (uint32_t)((s ? strtoul(s, nullptr, 10) : 1u) * 2654435761u
                          ^ (uint32_t)std::hash<std::thread::id>()(std::this_thread::get_id()));
    }());
    std::uniform_real_distribution<double> u(0.0, 1.0);
    double f = 0.7 + 0.6 * u(rng);                       // the usual spread
    if (u(rng) < 0.02) f = rareMin + (rareMax - rareMin) * u(rng);   // now and then: a few times longer
    double ms = typicalMs * f;
    if (ms > ceilingMs) ms = ceilingMs;
    std::this_thread::sleep_for(std::chrono::microseconds((long long)(ms * 1000)));
}

// The console's write is the PC's disk (stderr = the clock's run.log): a call the PC holds is marked (sim_disk_call.h)
size_t HardwareSerial::write(uint8_t c) { if (!Sim::quiet) { SimDiskCall disk("console write"); fputc(c, stderr); } return 1; }
size_t HardwareSerial::write(const uint8_t* buf, size_t n) { if (!Sim::quiet) { SimDiskCall disk("console write"); fwrite(buf, 1, n, stderr); } return n; }

// Deterministic in the screen simulator: event ids etc. repeat run to run.
// The full one seeds it at every start, as the clock's hardware random does
// differ (ids made after a restart must not repeat earlier ones).
uint32_t& sim_random_seed() { static uint32_t x = 0x9E3779B9u; return x; }
uint32_t esp_random() {
    uint32_t& x = sim_random_seed();
    if (!x) x = 0x9E3779B9u;
    x ^= x << 13; x ^= x >> 17; x ^= x << 5;
    return x;
}

// ── Graphics: the library's own line/rectangle algorithms (Arduino_GFX.cpp) ──
void Arduino_GFX::drawRect(int16_t x, int16_t y, int16_t w, int16_t h, uint16_t color) {
    drawLine(x, y, x + w - 1, y, color);
    drawLine(x, y + h - 1, x + w - 1, y + h - 1, color);
    drawLine(x, y, x, y + h - 1, color);
    drawLine(x + w - 1, y, x + w - 1, y + h - 1, color);
}
void Arduino_GFX::drawLine(int16_t x0, int16_t y0, int16_t x1, int16_t y1, uint16_t color) {
    if (x0 == x1) { if (y0 > y1) std::swap(y0, y1); for (int y = y0; y <= y1; y++) drawPixel(x0, (int16_t)y, color); return; }
    if (y0 == y1) { if (x0 > x1) std::swap(x0, x1); for (int x = x0; x <= x1; x++) drawPixel((int16_t)x, y0, color); return; }
    // writeSlashLine: Bresenham, exactly as the library does it.
    bool steep = std::abs(y1 - y0) > std::abs(x1 - x0);
    if (steep) { std::swap(x0, y0); std::swap(x1, y1); }
    if (x0 > x1) { std::swap(x0, x1); std::swap(y0, y1); }
    int16_t dx = x1 - x0, dy = (int16_t)std::abs(y1 - y0), err = dx >> 1, step = (y0 < y1) ? 1 : -1;
    for (; x0 <= x1; x0++) {
        if (steep) drawPixel(y0, x0, color); else drawPixel(x0, y0, color);
        err -= dy;
        if (err < 0) { y0 += step; err += dx; }
    }
}


// ── The chip's factory address (esp_mac.h): one per simulated clock, the same across its restarts ──
// (its flash folder is the clock), locally administered and unicast (first byte's two low bits 10).
esp_err_t esp_efuse_mac_get_default(uint8_t* mac) {
    std::error_code ec;
    std::string root = stdfs::absolute(Sim::fsRoot, ec).string();
    uint64_t h = 1469598103934665603ULL;   // FNV-1a of the folder
    for (unsigned char c : root) { h ^= c; h *= 1099511628211ULL; }
    for (int i = 0; i < 6; i++) mac[i] = (uint8_t)(h >> (8 * i));
    mac[0] = (uint8_t)((mac[0] & 0xFC) | 0x02);
    return 0;
}

// The client's roots (WiFiClientSecure::setCACert) as a file for curl: only a chain up to them is
// believed, as on the clock (Windows' curl, Schannel, checks against only that file - tried 2026-11-28).
std::string HTTPClient::caArg() {
    if (!ca_ || strncmp(url_.c_str(), "https://", 8) != 0) return std::string();
    uint64_t h = 1469598103934665603ULL;
    for (const char* c = ca_; *c; c++) { h ^= (unsigned char)*c; h *= 1099511628211ULL; }
    std::error_code ec;
    stdfs::create_directories(Sim::httpCacheDir, ec);
    std::string path = Sim::httpCacheDir + "/ca_" + std::to_string(h) + ".pem";
    if (!stdfs::exists(path, ec)) {
        std::string tmp = path + "." + std::to_string(_getpid());
        if (FILE* f = fopen(tmp.c_str(), "wb")) { fputs(ca_, f); fclose(f); }
        std::string err;
        if (!simRenameReplace(tmp, path, err)) stdfs::remove(tmp, ec);   // refused: another one's same roots are there
    }
    return "--cacert \"" + path + "\" ";
}

// The library's two timeouts as curl's (2026-12-19; the stand-in used fixed totals, -m 60 / -m 300, and a server that
// accepted and never answered held the clock's one download task 84 s where the real clock gives up after its own
// setTimeout - 20 s for the update emails):
//  - the connect timeout (HTTPClient.cpp connect(host, port, _connectTimeout)) = --connect-timeout, exact;
//  - _tcpTimeout, "no data for that long" (handleHeaderResponse / readStringUntil): N ms after the request was sent
//    (a POST: after its body) or after the last byte of the answer. NOT curl's --speed-limit/--speed-time (used here
//    until 2026-12-21): that averages the bytes of both directions over several seconds - a POST of 3 bytes to a silent
//    server with setTimeout(1000) gave up after 4.1 s, of 30 bytes after 8.1 s, a GET after 1.1-2.1 s (measured). A
//    watcher (sim_win.cpp simRunWatched) ends curl N ms after the last data instead, within Sim::HTTP_WATCH_PRECISION_MS
//    - an interval it measures itself (Sim::httpWatched), which tests judge instead of a call's wall time.
//    The library has no total limit, so there is none here either (a download of any length goes on while data comes).
// The library's code: no connection in time = -1 (HTTPC_ERROR_CONNECTION_REFUSED), connected but no data in time = -11
// (HTTPC_ERROR_READ_TIMEOUT) - told apart by curl's time_connect (0 = never connected), written to infoFile - or, when
// the watcher ended curl, by that (curl writes nothing then; the watcher only ends a connected curl).
// -v: curl's verbose lines go to the watcher's pipe (never a file - they hold the request's headers); -N: curl writes
// every piece of the answer at once, so the watcher sees it.
std::string HTTPClient::timeoutArgs(const std::string& infoFile) {
    const int32_t connectMs = connectTimeoutMs_ > 0 ? connectTimeoutMs_ : 1;
    char buf[64];
    snprintf(buf, sizeof(buf), "%.3f", connectMs / 1000.0);
    return "-v -N --connect-timeout " + std::string(buf) + " -w \"%output{" + infoFile + "}%{time_connect}\" ";
}
int HTTPClient::runCurl(const std::string& cmd, const std::vector<std::string>& progressFiles, bool& idleKill) {
    bool markerSeen = false;
    long long times[4];
    int rc = simRunWatched(cmd, progressFiles, connectTimeoutMs_ > 0 ? connectTimeoutMs_ : 1, tcpTimeoutMs_ > 0 ? tcpTimeoutMs_ : 1,
                           idleKill, markerSeen, times);
    Sim::httpWatched.runs++;
    if (idleKill) Sim::httpWatched.killed++;
    Sim::httpWatched.startupUs += times[0]; Sim::httpWatched.serverUs += times[1];
    Sim::httpWatched.watchedUs += times[2]; Sim::httpWatched.tailUs += times[3];
    if (idleKill && !markerSeen) {
        Sim::httpWatcherFallbacks++;
        fprintf(stderr, "[sim] the HTTP watcher never saw curl say its request was sent - its clock started at the connect timeout (curl's wording changed?)\n");
    }
    return rc;
}
int HTTPClient::failureCode(int curlExit, const std::string& infoFile, bool idleKill) {
    double connectedAfter = 0;
    if (FILE* f = fopen(infoFile.c_str(), "rb")) { if (fscanf(f, "%lf", &connectedAfter) != 1) connectedAfter = 0; fclose(f); }
    std::error_code ec;
    stdfs::remove(infoFile, ec);
    return (idleKill || (curlExit == 28 && connectedAfter > 0)) ? HTTPC_ERROR_READ_TIMEOUT : HTTPC_ERROR_CONNECTION_REFUSED;
}

// ── POST (the update emails' service): as GET's live path below, with a body. Redirects followed as the core's
// HTTPClient follows them (see HTTPClient.h POST()), one curl request per step. Only jcclock talks to services.
static void simSleepUntil(uint64_t targetMs);   // below, with the task (Sim::uptimeMs())
int HTTPClient::sendOnce(const std::string& url, const char* method, const std::string* body,
                         const std::vector<std::string>& headers, std::string& data,
                         std::vector<std::pair<std::string, std::string>>& answerHeaders) {
    data.clear();
    answerHeaders.clear();
    std::error_code ec;
    stdfs::create_directories(Sim::httpCacheDir, ec);
    std::string base = Sim::httpCacheDir + "/post_" + std::to_string(_getpid()) + "_" + std::to_string((uintptr_t)this);
    std::string in = base + ".in", out = base + ".out", hdr = base + ".hdr";
    const std::string info = base + ".info";
    std::string cmd = "curl.exe -s " + timeoutArgs(info) + "-X " + std::string(method) + " " + caArg();
    if (!ua_.empty()) cmd += "-A \"" + ua_ + "\" ";
    for (const std::string& h : headers) cmd += "-H \"" + h + "\" ";
    if (body) {
        if (FILE* f = fopen(in.c_str(), "wb")) { fwrite(body->data(), 1, body->size(), f); fclose(f); }
        cmd += "--data-binary \"@" + in + "\" ";
    }
    cmd += "-D \"" + hdr + "\" -o \"" + out + "\" \"" + url + "\"";
    bool idleKill = false;
    int rc = runCurl(cmd, { hdr, out }, idleKill);
    int status = rc == 0 ? -1 : failureCode(rc, info, idleKill);
    if (rc == 0) { std::error_code ec2; stdfs::remove(info, ec2); }
    if (FILE* hf = rc == 0 ? fopen(hdr.c_str(), "rb") : nullptr) {
        char line[512];
        while (fgets(line, sizeof(line), hf)) {
            int c;
            if (!strncmp(line, "HTTP/", 5) && sscanf(strchr(line, ' ') ? strchr(line, ' ') : line, "%d", &c) == 1) { status = c; answerHeaders.clear(); }
            else if (const char* colon = strchr(line, ':')) {
                std::string name(line, colon - line), value(colon + 1);
                while (!value.empty() && (value.back() == '\r' || value.back() == '\n' || value.back() == ' ')) value.pop_back();
                while (!value.empty() && value.front() == ' ') value.erase(0, 1);
                answerHeaders.emplace_back(name, value);
            }
        }
        fclose(hf);
    }
    if (FILE* fp = status > 0 ? fopen(out.c_str(), "rb") : nullptr) {
        char buf[8192]; size_t n;
        while ((n = fread(buf, 1, sizeof(buf), fp)) > 0) data.append(buf, n);
        fclose(fp);
    }
    stdfs::remove(in, ec); stdfs::remove(out, ec); stdfs::remove(hdr, ec);
    return status;
}

int HTTPClient::POST(const String& payload) {
    body_ = String();
    raw_.clear();
    got_.clear();
    std::string url = url_.c_str();
    if (url.empty() || !Sim::liveNetwork) return -1;
    if (Sim::internetUp && !Sim::internetUp()) return -1;
    if (Sim::urlBlocked && Sim::urlBlocked(url)) {
        simSleepUntil(Sim::uptimeMs() + (uint64_t)connectTimeoutMs_);   // the library waits its connect timeout
        return -1;
    }
    std::string body(payload.c_str(), payload.length());
    std::string method = "POST";
    bool withBody = true;
    std::vector<std::string> headers = headers_;
    if (!body.empty()) headers.push_back("Content-Length: " + std::to_string(body.size()));   // the library's, kept on every step
    std::string data;
    std::vector<std::pair<std::string, std::string>> answer;
    int status = -1;
    const int REDIRECT_LIMIT = 10;   // the library's _redirectLimit default (HTTPClient.h 3.3.x)
    for (int step = 0; step <= REDIRECT_LIMIT; step++) {
        uint64_t lookupMs = 0;   // each step's host looked up first, through lwIP's name servers (Sim::nameLookup)
        const bool named = !Sim::nameLookup || Sim::nameLookup(url, lookupMs);
        if (lookupMs) simSleepUntil(Sim::uptimeMs() + lookupMs);
        if (!named) { status = -1; break; }
        status = sendOnce(url, method.c_str(), withBody ? &body : nullptr, headers, data, answer);
        std::string location;
        for (auto& kv : answer) if (_stricmp(kv.first.c_str(), "Location") == 0) location = kv.second;
        if (!follow_ || location.empty() || step == REDIRECT_LIMIT) break;
        if (location[0] == '/') {   // a path on the same host
            size_t scheme = url.find("://"), pathAt = scheme == std::string::npos ? std::string::npos : url.find('/', scheme + 3);
            location = (pathAt == std::string::npos ? url : url.substr(0, pathAt)) + location;
        }
        if (status == 302 || status == 303) { method = "GET"; withBody = false; }
        else if (!((status == 301 || status == 307) && (mode_ == HTTPC_FORCE_FOLLOW_REDIRECTS || method == "GET"))) break;
        url = location;
    }
    for (auto& kv : answer)
        for (const std::string& w : want_) if (_stricmp(w.c_str(), kv.first.c_str()) == 0) got_.emplace_back(kv.first, kv.second);
    if (status <= 0) return status < 0 ? status : -1;   // the library's code of the step that failed (-1 / -11)
    raw_ = data;
    body_ = String(data.c_str());
    return status;
}

// ── Downloads: curl.exe, cached on disk by URL ────────────────────────────────
std::string Sim::httpCacheDir = "sim_http_cache";
static void simSleepUntil(uint64_t targetMs);   // below, with the task (Sim::uptimeMs())
int HTTPClient::GET() {
    const uint64_t startMs = Sim::uptimeMs();
    struct Done { uint64_t at; ~Done() { simSleepUntil(at); } } done{0};   // answer arrives after the clock's measured time
    body_ = String();
    raw_.clear();
    std::string url = url_.c_str();
    if (url.empty()) return -1;
    if (Sim::liveNetwork) {   // jcclock: the real download, now, as the clock makes it
        if (Sim::internetUp && !Sim::internetUp()) return -1;
        // The host's name looked up first, through lwIP's name servers (2026-12-18): no address = no connection,
        // once lwIP gave up; the connection starts after the lookup (silent servers before the one that answered).
        uint64_t lookupMs = 0;
        const bool named = !Sim::nameLookup || Sim::nameLookup(url, lookupMs);
        const uint64_t t0 = startMs + lookupMs;
        if (!named) { done.at = t0; return -1; }
        if (lookupMs) simSleepUntil(t0);
        if (Sim::urlBlocked && Sim::urlBlocked(url)) {   // the service is down: no connection
            done.at = t0 + (uint64_t)connectTimeoutMs_;   // the clock's own connect timeout (setConnectTimeout, else the library's)
            return -1;
        }
        std::string fake;
        if (Sim::urlFake && Sim::urlFake(url, fake)) {   // fake answer (the world's keywords: garbage, emptyjson, ratelimit, retry429...)
            done.at = t0 + 300;
            raw_ = fake;
            body_ = String(fake.c_str());
            int sc = Sim::urlFakeStatus ? Sim::urlFakeStatus(url) : 200;
            for (const std::string& w : want_) {
                std::string val;
                if (Sim::urlFakeHdr && Sim::urlFakeHdr(url, w, val))
                    got_.emplace_back(w, val);
            }
            return sc;
        }
        // Test clocks (JC_NET_CHECK_LOCAL, set with the time relay - sim/time_relay.py): the internet check is
        // answered here from the simulated world - there unless the world says otherwise (the lines above:
        // no internet, the service blocked) - not by Google through this PC's own connection (2026-12-05: a real
        // miss under a full pass's load made a time-server drill meet an outage it had not set up).
        static const bool localNetCheck = getenv("JC_NET_CHECK_LOCAL") != nullptr;
        if (localNetCheck && Sim::urlIsNetCheck && Sim::urlIsNetCheck(url)) {
            done.at = t0 + LOCAL_NET_CHECK_ANSWER_MS;
            return 204;   // generate_204's answer: no body
        }
        // Test clocks (JC_PLACE_STAND_IN, set with the time relay): the place lookup (ip-api.com) and the city search
        // (open-meteo's geocoding) answered by the run's stand-in on the PC (sim/place_stand_in.py: real answers
        // recorded once, a made-up place for "this PC") - not the real services (2026-12-06: ip-api silent for a few
        // minutes stopped a QA loop). The world's blocks and fake answers (above) still come first.
        // Hebcal (JC_HEBCAL_STAND_IN, 2026-12-10) the same way: sim/hebcal_stand_in.py - Hebcal's own answers, each
        // question asked of it once and kept (2026-12-07: a few minutes of Hebcal refusing failed a QA loop).
        static const char* placeStandIn = getenv("JC_PLACE_STAND_IN");
        static const char* hebcalStandIn = getenv("JC_HEBCAL_STAND_IN");
        const struct { const char* host; const char* port; } standIns[] = {
            { "ip-api.com", placeStandIn }, { "geocoding-api.open-meteo.com", placeStandIn }, { "www.hebcal.com", hebcalStandIn },
        };
        {
            size_t scheme = url.find("://");
            std::string rest = scheme == std::string::npos ? url : url.substr(scheme + 3);
            for (const auto& s : standIns) {
                if (!s.port || !*s.port) continue;
                size_t n = strlen(s.host);
                if (rest.compare(0, n, s.host) == 0 && (rest.size() == n || rest[n] == '/' || rest[n] == '?')) {
                    url = "http://127.0.0.1:" + std::string(s.port) + "/" + rest;
                    break;
                }
            }
        }
        std::error_code ec;
        stdfs::create_directories(Sim::httpCacheDir, ec);
        // The process id too: several clocks share this folder (drills side by side, 2026-11-11),
        // and the object's address alone can be the same in two of them.
        std::string file = Sim::httpCacheDir + "/live_" + std::to_string(_getpid()) + "_" + std::to_string((uintptr_t)this) + ".txt";
        // As the clock's HTTPClient: its headers and user agent; redirects only when asked
        // (setFollowRedirects - GitHub's release downloads redirect). An update download is
        // a few MB: the time limit is the clock's own read time, not 30 s.
        // Any answer's own status code, as HTTPClient::GET() returns it (404, 500, ...); negative
        // only when no answer came (2026-11-15: with curl -f every error answer read as "no
        // connection" - the clock's messages for a feed's 500 / a download's 404 never showed).
        std::string hdr = file + ".hdr";
        // The time limits are the client's own (timeoutArgs); no total (-m 300 until 2026-12-19) - the library has none.
        const std::string info = file + ".info";
        std::string cmd = "curl.exe -s " + timeoutArgs(info) + std::string(follow_ ? "-L " : "") + caArg();
        if (!ua_.empty()) cmd += "-A \"" + ua_ + "\" ";
        for (const std::string& h : headers_) cmd += "-H \"" + h + "\" ";
        cmd += "-D \"" + hdr + "\" -o \"" + file + "\" \"" + url + "\"";
        bool idleKill = false;
        int rc = runCurl(cmd, { hdr, file }, idleKill);
        int status = rc == 0 ? -1 : failureCode(rc, info, idleKill);
        if (rc == 0) stdfs::remove(info, ec);
        got_.clear();
        if (FILE* hf = rc == 0 ? fopen(hdr.c_str(), "rb") : nullptr) {
            char line[512];
            while (fgets(line, sizeof(line), hf)) {   // the last status line: the answer after any redirects
                int c;
                if (!strncmp(line, "HTTP/", 5) && sscanf(strchr(line, ' ') ? strchr(line, ' ') : line, "%d", &c) == 1) { status = c; got_.clear(); }
                else if (const char* colon = strchr(line, ':')) {   // a header of that answer - kept if asked for
                    std::string name(line, colon - line), value(colon + 1);
                    while (!value.empty() && (value.back() == '\r' || value.back() == '\n' || value.back() == ' ')) value.pop_back();
                    while (!value.empty() && value.front() == ' ') value.erase(0, 1);
                    for (const std::string& w : want_) if (_stricmp(w.c_str(), name.c_str()) == 0) got_.emplace_back(name, value);
                }
            }
            fclose(hf);
        }
        stdfs::remove(hdr, ec);
        FILE* fp = status > 0 ? fopen(file.c_str(), "rb") : nullptr;
        std::string data; char buf[8192]; size_t n;
        if (fp) { while ((n = fread(buf, 1, sizeof(buf), fp)) > 0) data.append(buf, n); fclose(fp); }
        stdfs::remove(file, ec);
        if (status <= 0) return status < 0 ? status : -1;   // the library's code: -1 no connection, -11 no data in time
        raw_ = data;
        body_ = String(data);
        return status;
    }
    // jcsim: the internet check (NetHealth - a failed download asks it since 2026-12-06) answered by the simulated
    // world, never through this PC's internet: there, as the internet always is in jcsim (--down blocks a service)
    if (Sim::urlIsNetCheck && Sim::urlIsNetCheck(url)) {
        done.at = startMs + LOCAL_NET_CHECK_ANSWER_MS;
        return 204;   // generate_204's answer: no body
    }
    // jcsim --down: the service out of reach for a while - the same connect timeout as jcclock's.
    if (Sim::urlBlocked && Sim::urlBlocked(url)) {
        done.at = startMs + (uint64_t)connectTimeoutMs_;
        fprintf(stderr, "download %llu down %s\n", (unsigned long long)startMs, url.substr(0, 60).c_str());
        return -1;
    }
    if (Sim::urlBlocked) fprintf(stderr, "download %llu ok %s\n", (unsigned long long)startMs, url.substr(0, 60).c_str());
    done.at = startMs + latencyFor(url);
    uint64_t h = 1469598103934665603ULL;   // FNV-1a of the URL = cache file name
    for (unsigned char c : url) { h ^= c; h *= 1099511628211ULL; }
    char name[32]; snprintf(name, sizeof(name), "%016llx.txt", (unsigned long long)h);
    std::error_code ec;
    stdfs::create_directories(Sim::httpCacheDir, ec);
    std::string file = Sim::httpCacheDir + "/" + name;
    if (!stdfs::exists(file, ec) || stdfs::file_size(file, ec) == 0) {
        // Into a file of its own, then renamed: simulators side by side (2026-11-11) may
        // fetch the same address at once - never one reading another's half-written file.
        std::string tmp = file + "." + std::to_string(_getpid()) + ".part";
        // jcsim only (the screen simulator, simulated time): a one-time fill of the answer cache, not a model of the
        // clock's connection - the clock's timeouts do not apply (its time here is latencyFor's), the 30 s total is
        // only a safety net so a dead network cannot hold a screen test.
        std::string cmd = "curl.exe -s -f -m 30 -o \"" + tmp + "\" \"" + url + "\"";
        if (simRun(cmd) != 0) { stdfs::remove(tmp, ec); return -1; }
        std::string err;
        if (!simRenameReplace(tmp, file, err)) stdfs::remove(tmp, ec);   // refused: another got there first, same content
        FILE* idx = fopen((Sim::httpCacheDir + "/index.txt").c_str(), "ab");
        if (idx) { fprintf(idx, "%s %s\n", name, url.c_str()); fclose(idx); }
    }
    FILE* fp = fopen(file.c_str(), "rb");
    if (!fp) return -1;
    std::string data; char buf[8192]; size_t n;
    while ((n = fread(buf, 1, sizeof(buf), fp)) > 0) data.append(buf, n);
    fclose(fp);
    raw_ = data;
    body_ = String(data);
    return 200;
}

// ── The one background task (Calendar's downloads) ────────────────────────────
// A download takes the clock's measured time in SIMULATED time (latencyFor),
// however long the PC really needs: the task sleeps until the simulated
// clock reaches its finish time. The main loop never runs alongside the task
// otherwise - it waits until the task is idle or asleep (Sim::waitForTasks),
// and when a sleep ends (Sim::advanceMillis) until the task has finished its
// work - so every run is repeatable, whatever the network does.
namespace {
struct SimTask {
    std::mutex m; std::condition_variable cv;
    int notifications = 0; bool busy = false;
    bool sleeping = false; uint64_t wakeAt = 0;
};
SimTask g_task;
thread_local bool t_isTask = false;
bool taskSettled() {   // idle, or asleep until a later simulated moment
    return (!g_task.busy && g_task.notifications == 0) || (g_task.sleeping && g_task.wakeAt > g_simMs);
}
}
static void simSleepUntil(uint64_t targetMs) {
    if (!t_isTask) return;   // only the background task can wait for simulated time
    std::unique_lock<std::mutex> lk(g_task.m);
    if (g_simMs >= targetMs) return;
    g_task.sleeping = true; g_task.wakeAt = targetMs;
    g_task.cv.notify_all();
    g_task.cv.wait(lk, [targetMs] { return g_simMs >= targetMs; });
    g_task.sleeping = false;
}
void vTaskDelay(TickType_t ticks) { simSleepUntil(g_simMs + ticks); }   // pdMS_TO_TICKS: 1 tick = 1 ms
void Sim::advanceMillis(unsigned long ms) {
    std::unique_lock<std::mutex> lk(g_task.m);
    g_simMs += ms;
    g_task.cv.notify_all();
    // The full simulator: the task runs alongside the main loop, as on the clock.
    if (!Sim::liveNetwork) g_task.cv.wait(lk, [] { return taskSettled(); });   // a woken download finishes first
}
void simSetThreadName(const char* name);   // sim_win.cpp: named in a crash report
BaseType_t xTaskCreatePinnedToCore(TaskFunction_t fn, const char* name, uint32_t, void* param, UBaseType_t, TaskHandle_t* handle, BaseType_t) {
    if (handle) *handle = &g_task;
    std::thread([fn, param, name] { t_isTask = true; simSetThreadName(name ? name : "task"); fn(param); }).detach();
    return pdPASS;
}
uint32_t ulTaskNotifyTake(BaseType_t, TickType_t) {
    std::unique_lock<std::mutex> lk(g_task.m);
    g_task.busy = false;
    g_task.cv.notify_all();
    g_task.cv.wait(lk, [] { return g_task.notifications > 0; });
    g_task.notifications = 0;
    g_task.busy = true;
    return 1;
}
void xTaskNotifyGive(TaskHandle_t) {
    std::lock_guard<std::mutex> lk(g_task.m);
    g_task.notifications++;
    g_task.busy = true;
    g_task.cv.notify_all();
}
void Sim::waitForTasks() {
    std::unique_lock<std::mutex> lk(g_task.m);
    g_task.cv.wait(lk, [] { return taskSettled(); });
}

// ── Time zones: POSIX TZ strings, e.g. "IST-2IDT,M3.4.4/26,M10.5.0" ───────────
namespace {
struct TzRule { int month = 0, week = 0, wday = 0; long secs = 7200; };
struct Tz { long stdOff = 0, dstOff = 0; bool hasDst = false; TzRule start, end; } g_tz;   // offsets: seconds EAST of UTC

long parseOffset(const char*& p) {   // POSIX: "-2" means 2 hours EAST of UTC
    int sign = 1;
    if (*p == '+') p++; else if (*p == '-') { sign = -1; p++; }
    long h = strtol(p, (char**)&p, 10), m = 0, s = 0;
    if (*p == ':') { p++; m = strtol(p, (char**)&p, 10); if (*p == ':') { p++; s = strtol(p, (char**)&p, 10); } }
    return -sign * (h * 3600 + m * 60 + s);
}
void skipName(const char*& p) {
    if (*p == '<') { while (*p && *p != '>') p++; if (*p) p++; return; }
    while (*p && isalpha((unsigned char)*p)) p++;
}
bool parseRule(const char*& p, TzRule& r) {
    if (*p != 'M') return false;
    p++;
    r.month = (int)strtol(p, (char**)&p, 10); if (*p++ != '.') return false;
    r.week  = (int)strtol(p, (char**)&p, 10); if (*p++ != '.') return false;
    r.wday  = (int)strtol(p, (char**)&p, 10);
    r.secs = 7200;
    if (*p == '/') { p++; r.secs = -parseOffset(p); }   // a time, not an offset: undo the sign flip
    return true;
}
long daysFromCivil(long y, unsigned m, unsigned d) {   // days since 1970-01-01
    y -= m <= 2; long era = (y >= 0 ? y : y - 399) / 400; unsigned yoe = (unsigned)(y - era * 400);
    unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1; unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return era * 146097 + (long)doe - 719468;
}
void civilFromDays(long z, int& y, int& m, int& d) {
    z += 719468; long era = (z >= 0 ? z : z - 146096) / 146097; unsigned doe = (unsigned)(z - era * 146097);
    unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365; long yy = (long)yoe + era * 400;
    unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100); unsigned mp = (5 * doy + 2) / 153;
    d = (int)(doy - (153 * mp + 2) / 5 + 1); m = (int)(mp < 10 ? mp + 3 : mp - 9); y = (int)(yy + (m <= 2));
}
int daysInMonth(int y, int m) {
    static const int dm[] = {31,28,31,30,31,30,31,31,30,31,30,31};
    return dm[m - 1] + (m == 2 && ((y % 4 == 0 && y % 100 != 0) || y % 400 == 0));
}
// Local wall-clock moment the rule fires in year y, as seconds since epoch "as if UTC".
// int64_t, not long: long is 32-bit on Windows, and these seconds pass 2^31
// in 2038 - the simulator itself had a year-2038 bug (wrong summer time in
// 2100, found comparing with the 64-bit clock, 2026-10-18).
int64_t ruleLocal(const TzRule& r, int y) {
    long first = daysFromCivil(y, r.month, 1);
    int firstWday = (int)(((first % 7) + 7 + 4) % 7);   // 1970-01-01 was a Thursday (4)
    int day = 1 + (r.wday - firstWday + 7) % 7 + (r.week - 1) * 7;
    while (day > daysInMonth(y, r.month)) day -= 7;     // week 5 = last
    return (int64_t)daysFromCivil(y, r.month, day) * 86400 + r.secs;
}
bool isDst(time_t utc) {
    if (!g_tz.hasDst) return false;
    int y, m, d; civilFromDays((long)((utc + g_tz.stdOff) / 86400), y, m, d);
    int64_t startUtc = ruleLocal(g_tz.start, y) - g_tz.stdOff;   // starts on standard time
    int64_t endUtc   = ruleLocal(g_tz.end, y) - g_tz.dstOff;     // ends on daylight time
    return startUtc < endUtc ? (utc >= startUtc && utc < endUtc) : !(utc >= endUtc && utc < startUtc);
}
}

void Sim::setTimezone(const char* posix) {
    g_tz = Tz();
    if (!posix || !*posix) return;
    const char* p = posix;
    skipName(p);
    g_tz.stdOff = parseOffset(p);
    if (!*p) return;
    skipName(p);
    g_tz.hasDst = true;
    g_tz.dstOff = g_tz.stdOff + 3600;
    if (*p && *p != ',') g_tz.dstOff = parseOffset(p);
    if (*p == ',') { p++; parseRule(p, g_tz.start); }
    if (*p == ',') { p++; parseRule(p, g_tz.end); }
}
long Sim::utcOffsetAt(time_t utc) { return isDst(utc) ? g_tz.dstOff : g_tz.stdOff; }

struct tm* sim_gmtime_r(const time_t* t, struct tm* out) {
    long days = (long)(*t / 86400), rem = (long)(*t % 86400);
    if (rem < 0) { rem += 86400; days--; }
    int y, m, d; civilFromDays(days, y, m, d);
    memset(out, 0, sizeof(*out));
    out->tm_year = y - 1900; out->tm_mon = m - 1; out->tm_mday = d;
    out->tm_hour = (int)(rem / 3600); out->tm_min = (int)(rem % 3600 / 60); out->tm_sec = (int)(rem % 60);
    out->tm_wday = (int)(((days % 7) + 7 + 4) % 7);
    out->tm_yday = (int)(days - daysFromCivil(y, 1, 1));
    return out;
}
struct tm* sim_localtime_r(const time_t* t, struct tm* out) {
    bool dst = isDst(*t);
    time_t local = *t + (dst ? g_tz.dstOff : g_tz.stdOff);
    sim_gmtime_r(&local, out);
    out->tm_isdst = dst ? 1 : 0;
    return out;
}
time_t sim_timegm(struct tm* tm) {
    return (time_t)daysFromCivil(tm->tm_year + 1900, (unsigned)(tm->tm_mon + 1), (unsigned)tm->tm_mday) * 86400
         + tm->tm_hour * 3600 + tm->tm_min * 60 + tm->tm_sec;
}
int sim_setenv(const char* name, const char* value, int) {
    if (name && strcmp(name, "TZ") == 0) Sim::setTimezone(value);
    return 0;
}
