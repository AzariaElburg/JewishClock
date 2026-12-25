// =============================================================================
// sim_clock_main.cpp - the full simulator (jcclock): the clock's whole program
// (src/*.cpp unchanged, main.cpp's setup()/loop() included) on the PC, in real
// time, with its web pages, Wi-Fi, updates, backups, factory reset, restarts.
// See sim/README.md.
//
//   jcclock --fs DIR [--state DIR] [--home-port 18080] [--ap-port 18081]
//           [--control-port 18090] [--work-clock] [--verbose]
//   (each clock's ports: sim/sim_ports.py; --work-clock: only sim/start_clock.py dev - port 80, home network)
//
// Two processes, as on the clock two layers:
//  - the SUPERVISOR (this program as started) plays the power supply and the
//    bootloader: which firmware slot to run (rolling back one that restarted
//    while still on trial), which build that is (the version in the slot:
//    C:/pio3/jc_clean/sim/versions/<version>/jcclock.exe, else this one if it is
//    that version), and starting it again after a restart, crash or watchdog
//    reset with the matching reset reason;
//  - the CHILD is the simulated clock: setup(), then loop() for ever.
// The control port (127.0.0.1, child) is for tests, not part of the clock:
//   GET /state  POST /power-cut  POST /reset  POST /stop
//   POST /hold-next-disk-call?ms=N  /hold-next-fs-call-elsewhere?ms=N  /hold-probe?ms=N  /panel-stuck?ms=N
//     (faults for sim/test_watchdog_freeze.py: the PC holding a call / a hung step)
//   GET|POST /world (sim_wifi.cpp)  POST /light?lux=N[&sensor=0|1]
// =============================================================================

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define NOCOLOR   // winuser.h's COLOR_* (COLOR_BACKGROUND): the clock's Display.h has its own
#include <vector>
#include <winsock2.h>
#include <windows.h>
#include <Arduino.h>
#include <LittleFS.h>
#include <esp_task_wdt.h>
#include <esp_system.h>
#include <freertos/semphr.h>
#include <freertos/task.h>
#include <Wire.h>
#include <ESPmDNS.h>
#include <ESPAsyncWebServer.h>
#include <ArduinoJson.h>
#include <atomic>
#include <chrono>
#include <thread>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <map>
#include <random>
#include "Tunables.h"
#include "Texts.h"
#include "Config.h"
#include "Storage.h"
#include "Version.h"
#include "Display.h"
#include "MessageAggregator.h"
#include "NTPManager.h"
#include <driver/ledc.h>   // the stand-in's backlight duty
#include <Arduino_GFX_Library.h>   // the panel stand-in's last window (g_simPanelWindow)
#include "OnScreenElement.h"
#include "sim_clock.h"
#include "sim_disk_call.h"

namespace stdfs = std::filesystem;
void setup();
void loop();

// Exit codes child -> supervisor.
enum : int { EXIT_STOP = 0, EXIT_RESTART = 3, EXIT_POWER_CUT = 40, EXIT_WDT = 41, EXIT_EXT_RESET = 42 };

std::string Sim::stateDir;
std::string Sim::firmwareVersion = FIRMWARE_VERSION;
static int g_controlPort = 18090;   // none given: no clock's (sim_web.cpp, the web ports)
TwoWire Wire;
MDNSResponder MDNS;

// ── The main loop's lock, and the web server's task's own (sim_clock.h) ───────
std::recursive_mutex& Sim::clockLock() { static std::recursive_mutex m; return m; }
std::recursive_mutex& Sim::webTaskLock() { static std::recursive_mutex m; return m; }

// ── FreeRTOS locks that really lock (clock_stubs/freertos/semphr.h) ───────────
namespace {
struct SimMutex { std::recursive_timed_mutex m; std::atomic<void*> owner{nullptr}; int depth = 0; };
thread_local int t_taskId = 0;
std::atomic<int> g_nextTaskId{1};
std::mutex g_critical;
}
TaskHandle_t xTaskGetCurrentTaskHandle() {
    if (!t_taskId) t_taskId = g_nextTaskId++;
    return (TaskHandle_t)(intptr_t)t_taskId;
}
static std::thread::id g_mainThread;
const char* pcTaskGetName(TaskHandle_t) { return std::this_thread::get_id() == g_mainThread ? "loopTask" : "async_tcp"; }
SemaphoreHandle_t xSemaphoreCreateMutex() { return new SimMutex(); }
SemaphoreHandle_t xSemaphoreCreateRecursiveMutex() { return new SimMutex(); }
BaseType_t xSemaphoreTake(SemaphoreHandle_t h, TickType_t wait) {
    auto* s = (SimMutex*)h;
    bool ok = wait == portMAX_DELAY ? (s->m.lock(), true) : s->m.try_lock_for(std::chrono::milliseconds(wait));
    if (!ok) return pdFALSE;
    s->owner = xTaskGetCurrentTaskHandle(); s->depth++;
    return pdTRUE;
}
BaseType_t xSemaphoreGive(SemaphoreHandle_t h) {
    auto* s = (SimMutex*)h;
    if (--s->depth == 0) s->owner = nullptr;
    s->m.unlock();
    return pdTRUE;
}
BaseType_t xSemaphoreTakeRecursive(SemaphoreHandle_t h, TickType_t w) { return xSemaphoreTake(h, w); }
BaseType_t xSemaphoreGiveRecursive(SemaphoreHandle_t h) { return xSemaphoreGive(h); }
TaskHandle_t xSemaphoreGetMutexHolder(SemaphoreHandle_t h) { return ((SimMutex*)h)->owner.load(); }
void sim_enter_critical() { g_critical.lock(); }
void sim_exit_critical() { g_critical.unlock(); }

// ── Memory, as the clock reports it ───────────────────────────────────────────
// Internal RAM: the clock's own numbers (/api/status, 2026-11-05, 2.4 h up).
// PSRAM: counted (esp_heap_caps.h in clock_stubs) against the clock's 8 MB,
// minus what its system takes, and refused a little earlier than the clock
// would (SIM_PSRAM_MARGIN) - so the simulator runs out first.
uint32_t EspClass::getFreeHeap() { return 172088; }
uint32_t EspClass::getMaxAllocHeap() { return 90100; }
uint32_t EspClass::getMinFreeHeap() { return 118408; }
size_t sim_psram_used();   // sim_heap.cpp, with getFreePsram()
void sim_psram_hog(double freePct);   // sim_heap.cpp: PSRAM taken until freePct % is free (< 0: given back)
uint32_t EspClass::getPsramSize() { return 8u * 1024u * 1024u; }

// ── RTC memory: kept through a restart, not a power cut (esp_attr.h) ─────────
__attribute__((section(".rtcni$a"))) volatile char g_rtcStart[16] = {1};
__attribute__((section(".rtcni$c"))) volatile char g_rtcEnd[16] = {1};
static std::string rtcFile() { return Sim::stateDir + "/rtc.bin"; }
static void saveRtc() {
    const char* a = (const char*)g_rtcStart + sizeof(g_rtcStart);
    const char* b = (const char*)g_rtcEnd;
    if (b <= a) return;
    std::ofstream f(rtcFile(), std::ios::binary); f.write(a, b - a);
}
static void loadRtc() {
    char* a = (char*)g_rtcStart + sizeof(g_rtcStart);
    char* b = (char*)g_rtcEnd;
    std::ifstream f(rtcFile(), std::ios::binary);
    if (!f || b <= a) return;
    std::string s((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    if (s.size() == (size_t)(b - a)) memcpy(a, s.data(), s.size());
}

// ── Restarts ──────────────────────────────────────────────────────────────────
static esp_reset_reason_t g_resetReason = ESP_RST_POWERON;
esp_reset_reason_t esp_reset_reason() { return g_resetReason; }
void simCovFlush();                          // sim_coverage.cpp: the coverage build's counts, before any _exit()
bool simCovDump(const std::string& name);
void simRestart(int) { saveRtc(); fflush(stderr); simCovFlush(); _exit(EXIT_RESTART); }
void EspClass::restart() { simRestart(ESP_RST_SW); for (;;) {} }

// ── The loop watchdog (main.cpp arms it: WDT_TIMEOUT_SEC) ─────────────────────
static std::atomic<long long> g_lastFeedMs{0};
static std::atomic<uint32_t> g_wdtTimeoutMs{0};
double simPcUtcMs();   // sim_win.cpp: the PC's precise time, UTC ms
static long long realMs() { return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
esp_err_t esp_task_wdt_reconfigure(const esp_task_wdt_config_t* c) { g_wdtTimeoutMs = c->timeout_ms; return ESP_OK; }
esp_err_t esp_task_wdt_add(void*) { g_lastFeedMs = realMs(); return ESP_OK; }
esp_err_t esp_task_wdt_reset() { g_lastFeedMs = realMs(); return ESP_OK; }
// The PC's freezes: Windows' shadow-copy snapshots - its own at 02:00, the backup's, System Restore's scheduled
// points and Windows Update's, at many hours (2026-12-14: 22:09, 23:11, 00:15, 02:10, 03:15, 03:52, 04:32 seen) - hold
// every disk write on the PC for seconds to a minute, and now and then stop the whole program (9.7 s, 2026-12-13
// 23:11). The clock's loop (its log, its flash stand-in) waits for them; a chip is never frozen by its surroundings.
// So the time the PC held this program is not counted against loop() - found by the freeze itself, never by the hour
// (the user, 2026-12-14: decide by the real marker). Until then two windows of the hour were excused, read from the
// CLOCK's own time (sim_force.h's time()): a clock without the time (1 Jan 1970, 02:00 in Israel) was excused, and the
// 23:11 restore point restarted two drill clocks.
// 2026-12-19, the user: "make sure it doesn't allow too much, so it keeps catching any real issue - only real known
// freezes may be excused". Two flaws were found by the 02:00 snapshot of that night (ap_own_password): loop() stopped
// printing at 02:00:11.7 while the probe's own tiny file was held only from 02:00:23 - the loop sat in a disk/console
// call the probe's file did not show (too little excused: the clock was restarted); and "the probe sees a hold" excused
// ANY stall meanwhile, so a real hang of loop() during a snapshot would have passed (too much). Now only these are
// excused, each said in the log with how long it lasted:
//  - the main loop is INSIDE a call to the PC's disk or console (sim_disk_call.h: every file call of the flash
//    stand-in, the console's write - what loop() is in is marked by the call itself), that one call under way
//    SIM_WRITE_HELD_MS or more (a chip's flash call never takes that long; the simulator's does only when the PC holds it);
//  - the same through the flash stand-in's lock: loop() waits for it while ANOTHER task's disk call, holding it, has been
//    under way SIM_WRITE_HELD_MS or more;
//  - the program stopped: the watchdog's own sleep SIM_FROZEN_MS or more late.
// The probe (one byte written to its own file every SIM_PROBE_EVERY_MS, one under way SIM_WRITE_HELD_MS or more = the PC
// holds writes) only SAYS so now, for the people reading the log - it excuses nothing. Any other hang, in or out of a
// freeze, still restarts the clock after its full timeout (the time of a freeze is added to it, nothing more).
// Evidence: every "not counted" line and every restart says what loop() was inside (kind and target, how long).
static const long long SIM_WATCHDOG_STEP_MS = 500;
static const long long SIM_FROZEN_MS = 3000;       // the watchdog's own sleep this much late: the program was stopped
static const long long SIM_PROBE_EVERY_MS = 250;   // the probe's write, this often
static const long long SIM_WRITE_HELD_MS = SIM_HELD_CALL_MS;   // a disk call under way this long: held (a one-byte write takes a few ms) - one value, sim_disk_call.h
static std::atomic<long long> g_probeWriteSince{0};   // the probe's write under way since (realMs()), 0 = none (said only)
static std::atomic<long long> g_touchFlashUntilMs{0};   // a test's fault (/touch-flash): loop() uses the flash every pass until then
static std::string pcClockNow() {   // the PC's own time of day, for a reader matching a freeze to a failure
    SYSTEMTIME st;
    GetLocalTime(&st);   // Windows' clock - time() here is the simulated clock's (sim_force.h)
    char b[16];
    snprintf(b, sizeof b, "%02u:%02u:%02u", st.wHour, st.wMinute, st.wSecond);
    return b;
}
// The clock's own big file as the freeze indicator (the user, 2026-12-19): any disk/console call of any thread that took
// SIM_WRITE_HELD_MS or more, said right after it returns in the probe's line (readers: night_loop.py FREEZE_LINE reads
// the front of it) with the call that was held. Evidence and recognition only - the watchdog's excuses are its own rule.
static void reportHeldCall(long long ms, const char* what) {
    fprintf(stderr, "[sim] the PC held disk writes for %lld ms (until %s, PC time) - the clock's %s\n", ms, pcClockNow().c_str(), what);
}
static void freezeProbeThread() {
    const std::string path = Sim::stateDir + "/freeze_probe.tmp";
    for (;;) {
        std::this_thread::sleep_for(std::chrono::milliseconds(SIM_PROBE_EVERY_MS));
        const long long t0 = realMs();
        g_probeWriteSince = t0;
        if (long long hold = g_holdProbeMs.exchange(0)) std::this_thread::sleep_for(std::chrono::milliseconds(hold));   // a test's fault (/hold-probe)
        if (FILE* f = fopen(path.c_str(), "wb")) { fputc('.', f); fflush(f); fclose(f); }
        const long long took = realMs() - t0;
        g_probeWriteSince = 0;
        if (took >= SIM_WRITE_HELD_MS)
            fprintf(stderr, "[sim] the PC held disk writes for %lld ms (until %s, PC time)\n", took, pcClockNow().c_str());
    }
}
// What the main loop is inside right now (the marks of sim_disk_call.h): said in the log as evidence, and its two
// "held" flags are the only markers (besides a stopped program) that excuse time.
struct WhatLoopIsIn { bool callHeld = false, lockHeld = false; std::string text; };
static std::string callText(const char* what, long long since, long long now) {
    char w[112]; memcpy(w, what, sizeof w); w[sizeof w - 1] = 0;   // read from another thread: evidence, may be cut
    return std::string(w) + ", under way " + std::to_string(now - since) + " ms";
}
static WhatLoopIsIn loopState(long long now) {
    WhatLoopIsIn r;
    const long long call = g_loopDiskCallSince, wait = g_loopWaitsForFsSince, fs = g_fsDiskCallSince;
    if (call) {
        r.text = "inside a disk/console call: " + callText(g_loopDiskCallWhat, call, now);
        r.callHeld = now - call >= SIM_WRITE_HELD_MS;
    } else if (wait) {
        r.text = "waiting " + std::to_string(now - wait) + " ms for the flash lock, " +
                 (fs ? "its holder inside a disk call: " + callText(g_fsDiskCallWhat, fs, now) : std::string("its holder in no disk call"));
        r.lockHeld = fs && now - fs >= SIM_WRITE_HELD_MS;
    } else {
        r.text = "not inside any disk or console call";
    }
    return r;
}
static void watchdogThread() {
    long long lastWake = realMs(), feedSeen = 0, excused = 0;   // excused: ms of the PC's freezes since the last feed
    bool said = false;   // this stall's "not counted" said once
    std::string why = "-";   // the last marker that excused a step of this stall
    for (;;) {
        std::this_thread::sleep_for(std::chrono::milliseconds(SIM_WATCHDOG_STEP_MS));
        const long long now = realMs(), step = now - lastWake, late = step - SIM_WATCHDOG_STEP_MS;
        lastWake = now;
        if (late >= SIM_FROZEN_MS)
            fprintf(stderr, "[sim] the PC froze this program for %lld ms (until %s, PC time)\n", late, pcClockNow().c_str());
        const long long feed = g_lastFeedMs;
        if (feed != feedSeen) { feedSeen = feed; excused = 0; said = false; why = "-"; }
        // The real markers only (see above): loop() inside a held disk/console call, or waiting for the flash lock whose
        // holder is inside one, or the whole program stopped. The probe's write decides nothing.
        const WhatLoopIsIn in = loopState(now);
        if (late >= SIM_FROZEN_MS) { excused += step; why = "the PC stopped this program"; }   // the whole step: loop() could not run meanwhile
        else if (in.callHeld) { excused += step; why = "the PC held the clock's own disk/console call"; }
        else if (in.lockHeld) { excused += step; why = "the PC held a disk call the clock waits behind"; }
        const uint32_t t = g_wdtTimeoutMs;
        if (!t || !feed) continue;
        const long long stalled = now - feed;
        // evidence only: the probe's own state (it excuses nothing), beside what loop() is inside
        const long long probe = g_probeWriteSince;
        const std::string probeText = probe ? "the freeze probe's write has been under way " + std::to_string(now - probe) + " ms" : std::string("the freeze probe's write is not held");
        if (stalled - excused > (long long)t) {
            fprintf(stderr, "[sim] task watchdog: loop() did not come back within %u s - restarting (loop() was %s; %s)\n", t / 1000, in.text.c_str(), probeText.c_str());
            saveRtc(); fflush(stderr); simCovFlush(); _exit(EXIT_WDT);
        }
        if (stalled > (long long)t && !said) {
            said = true;
            fprintf(stderr, "[sim] task watchdog: loop() not back within %u s, %lld ms of it not counted (%s); loop() is %s; %s\n",
                    t / 1000, excused, why.c_str(), in.text.c_str(), probeText.c_str());
        }
    }
}
void simCrashReport(EXCEPTION_POINTERS* e, const char* threadName);   // sim_win.cpp: what, where, the stack
void simSetThreadName(const char* name);                              // sim_win.cpp: named in a crash report
static LONG WINAPI onCrash(EXCEPTION_POINTERS* e) {
    fprintf(stderr, "[sim] crash (exception 0x%08lX) - restarting, as the clock's panic handler does\n", e->ExceptionRecord->ExceptionCode);
    simCrashReport(e, std::this_thread::get_id() == g_mainThread ? "main loop" : nullptr);
    saveRtc(); fflush(stderr);
    return EXCEPTION_CONTINUE_SEARCH;   // the supervisor sees the crash code
}

// ── The control port (tests only) ─────────────────────────────────────────────
float sim_parse_float(const std::string& q, const char* key, float def) {
    size_t p = q.find(std::string(key) + "=");
    return p == std::string::npos ? def : (float)atof(q.c_str() + p + strlen(key) + 1);
}
bool simOtaStateJson(std::string& out);
// A slide as text, as the screen simulator writes it (sim_main.cpp elementsText): "a | b | [icon]".
static std::string screenText(const std::vector<OnScreenElement>& els) {
    std::string t;
    for (const auto& e : els) {
        if (!t.empty()) t += " | ";
        t += e.type == OnScreenElementType::TEXT ? std::string(e.content.c_str()) : "[" + std::string(e.content.c_str()) + "]";
    }
    return t;
}
// Every slide the screen showed, with the round it was in (2026-11-28): /state?shownRound=K lists
// round K's. A test polling "screen" could miss a slide while it was busy elsewhere (a night run
// under load: the round's first slide not seen) - this is seen on every main-loop pass.
static std::vector<std::pair<long long, std::string>> s_shown;
static void recordShown() {
    long long r = (long long)MessageAggregator::roundsDone();
    std::string t = screenText(DisplayManager::getCurrentMessageElements());
    if (t.empty() || (!s_shown.empty() && s_shown.back().first == r && s_shown.back().second == t)) return;
    s_shown.emplace_back(r, t);
    if (s_shown.size() > 400) s_shown.erase(s_shown.begin(), s_shown.begin() + 100);
}
// The clock's plan for its next round, taken at the moment that round starts (2026-11-29, the user: a test
// asking from outside raced every change in time - the startup minutes' end, nightfall, candle lighting, a
// "days before" slide starting...). /state?armPlan=1 arms it; then before every main-loop pass the next
// round is planned (MessageAggregator::upcomingRounds, the screen's own code) and, in the pass that starts
// that round, kept: /state "plannedRound" {round, slides}. Nothing comes between the plan and the round but
// that pass. Disarmed once kept.
static bool s_planArmed = false;
static long long s_planBefore = -1, s_plannedRound = -1;
static std::vector<std::string> s_planLast, s_planned;
static void planBeforePass() {
    if (!s_planArmed) return;
    s_planBefore = (long long)MessageAggregator::roundsDone();
    s_planLast.clear();
    auto rounds = MessageAggregator::upcomingRounds(1);
    if (!rounds.empty())
        for (const auto& slide : rounds[0]) s_planLast.push_back(screenText(slide));
}
static void planAfterPass() {
    if (!s_planArmed || (long long)MessageAggregator::roundsDone() <= s_planBefore) return;
    s_planned = s_planLast;
    s_plannedRound = (long long)MessageAggregator::roundsDone();
    s_planArmed = false;
    // Alternating: the clock's own plan, taken by the round's builder at that very moment
    // (MessageAggregator::armPlanAtNextRound) - exact; the one from before the pass only for Single-scroll
    uint32_t r = 0; std::vector<std::vector<OnScreenElement>> slides;
    if (MessageAggregator::plannedAtRound(r, slides) && (long long)r == s_plannedRound) {
        s_planned.clear();
        for (const auto& slide : slides) s_planned.push_back(screenText(slide));
    }
}

static std::string controlAnswer(const std::string& method, const std::string& path, const std::string& query, const std::string& body, int& code) {
    code = 200;
    std::lock_guard<std::recursive_mutex> lk(Sim::clockLock());
    if (path == "/state") {
        JsonDocument d;
        d["version"] = Sim::firmwareVersion; d["millis"] = millis(); d["resetReason"] = (int)g_resetReason;
        d["wifi"] = WiFi.status(); d["sta"] = Sim::staUp(); d["ip"] = Sim::staIpString(); d["ssid"] = WiFi.SSID();
        d["ap"] = Sim::apUp(); d["apSsid"] = Sim::apSsid(); d["apPass"] = Sim::apPass(); d["internet"] = Sim::wifiInternet(); d["lux"] = Sim::roomLux;
        d["psramUsed"] = sim_psram_used();
        d["screen"] = screenText(DisplayManager::getCurrentMessageElements());   // what the display shows now
        d["still"] = DisplayManager::stillText().c_str();   // a still message over it ("Updating...", a screen code), "" = none
        d["rounds"] = MessageAggregator::roundsDone();
        d["sinceStartMs"] = (long long)Sim::uptimeMs();   // since this start (JC_UPTIME_START_MS doesn't move it)
        d["slidesSkipped"] = MessageAggregator::slidesSkipped();   // decided, not shown (emptied by its turn / the slide just shown)
        d["utcMs"] = NTPManager::utcMs();   // the clock's time by its model, ms (0 = not synced)
        d["ntpLocalPort"] = Sim::localNtpPort.load();   // where 127.x port 123 goes now (0 = nowhere): a drill checks its start gave it
        // the PC's time at the same instant (sim_win.cpp) - tests: clock minus true time. Whole us: ArduinoJson
        // writes a double with ~9 digits - 13-digit ms came out rounded to seconds
        d["pcUtcUs"] = (long long)(simPcUtcMs() * 1000.0);
        d["backlight"] = (double)g_simLedcDutyOut / ((1u << g_simLedcBits) - 1);   // 0..1 of full light (the PWM output)
        JsonArray pw = d["panelWindow"].to<JsonArray>();   // where the last frame went on the panel (x, y, w, h)
        for (int16_t v : g_simPanelWindow) pw.add(v);
        // ?rounds=N: the next N rounds as the clock would show them now, each a list of slides in
        // the "screen" form (MessageAggregator::upcomingRounds - the screen's own code; 2026-11-15)
        int n = (int)sim_parse_float(query, "rounds", 0);
        if (n > 0) {
            JsonArray rs = d["nextRounds"].to<JsonArray>();
            for (const auto& round : MessageAggregator::upcomingRounds(n > 10 ? 10 : n)) {
                JsonArray ra = rs.add<JsonArray>();
                for (const auto& slide : round) ra.add(screenText(slide));
            }
        }
        if (query.find("armPlan=1") != std::string::npos) {
            s_planArmed = true;
            MessageAggregator::armPlanAtNextRound();
            s_plannedRound = -1;
            s_planned.clear();
        }
        if (s_plannedRound >= 0) {
            JsonObject pr = d["plannedRound"].to<JsonObject>();
            pr["round"] = s_plannedRound;
            JsonArray ps = pr["slides"].to<JsonArray>();
            for (const auto& s : s_planned) ps.add(s);
        }
        if (query.find("shownRound=") != std::string::npos) {
            long long k = (long long)sim_parse_float(query, "shownRound", -1);
            JsonArray sa = d["shown"].to<JsonArray>();
            for (const auto& e : s_shown) if (e.first == k) sa.add(e.second);
        }
        std::string ota; if (simOtaStateJson(ota)) d["ota"] = serialized(ota);
        std::string s; serializeJson(d, s); return s;
    }
    // The tests' unscrambled Wi-Fi passwords (web_ui put_back): in their own file, which only the private
    // project has - read its head before touching it. Without it (the public copy): 404 like any unknown path.
    // JC_NO_SIM_SECRETS (build_clock.py --rescue): the USB rescue tool's build, which leaves this PC - never it.
#if __has_include("sim_secrets.inc") && !defined(JC_NO_SIM_SECRETS)
#include "sim_secrets.inc"
#endif
    // the tests' time server: its port is given at the start (JC_NTP_LOCAL_PORT, sim_net.cpp); this changes it while running (0 = none)
    if (path == "/ntp-port") { Sim::localNtpPort = (int)sim_parse_float(query, "port", 0); return "ok"; }
    // ask the time server now (not in 6 h): "taken", or "busy" while a question is open (its answer is the sync)
    if (path == "/ntp-sync") return NTPManager::forceSync() ? "taken" : "busy";
    if (path == "/psram-hog") { sim_psram_hog(sim_parse_float(query, "free_pct", -1)); return "ok"; }   // low memory, for a test
    if (path == "/world" && method == "GET") return Sim::worldJson();
    if (path == "/world" && method == "POST") { std::string err; if (!Sim::setWorldJson(body, err)) { code = 400; return err; } return "ok"; }
    if (path == "/light") {   // lux=N; sensor=0|1 (not found / found again); fail=1|0 (every read fails / reads again)
        Sim::roomLux = sim_parse_float(query, "lux", Sim::roomLux);
        if (query.find("sensor=0") != std::string::npos) Sim::lightSensorPresent = false;
        if (query.find("sensor=1") != std::string::npos) Sim::lightSensorPresent = true;
        if (query.find("fail=1") != std::string::npos) Sim::lightSensorFails = true;
        if (query.find("fail=0") != std::string::npos) Sim::lightSensorFails = false;
        return "ok";
    }
    if (path == "/panel-stuck") { g_simPanelStuckMs = (long long)sim_parse_float(query, "ms", 0); return "ok"; }   // a hung step, for a test
    // Faults for sim/test_watchdog_freeze.py (never in the firmware: this file is the simulator's) - stand-ins for the PC
    // holding a call, to prove the watchdog excuses a held disk/console call and nothing else (sim_disk_call.h):
    if (path == "/hold-next-disk-call") { g_holdNextDiskCallMs = (long long)sim_parse_float(query, "ms", 0); return "ok"; }   // the main loop's next one sleeps INSIDE its mark
    if (path == "/hold-next-fs-call-elsewhere") { g_holdNextFsCallElsewhereMs = (long long)sim_parse_float(query, "ms", 0); return "ok"; }   // another task's next flash call: the same
    if (path == "/touch-flash") { g_touchFlashUntilMs = realMs() + (long long)sim_parse_float(query, "ms", 0); return "ok"; }   // loop() looks at the flash each pass for that long (stands in for its own flash use)
    if (path == "/hold-probe") { g_holdProbeMs = (long long)sim_parse_float(query, "ms", 0); return "ok"; }   // the freeze probe's next write is held that long
    if (path == "/power-cut") { fflush(stderr); simCovFlush(); _exit(EXIT_POWER_CUT); }
    if (path == "/reset") { saveRtc(); fflush(stderr); simCovFlush(); _exit(EXIT_EXT_RESET); }   // the reset button: RTC memory kept
    if (path == "/stop") { fflush(stderr); simCovFlush(); _exit(EXIT_STOP); }
    if (path == "/coverage") {   // the coverage build: counts so far under a test's name (sim_coverage.cpp)
        size_t n = query.find("name=");
        std::string name = n == std::string::npos ? "" : query.substr(n + 5, query.find('&', n) - n - 5);
        if (!simCovDump(name)) { code = 400; return "not a coverage build, or no JC_COV_DIR / name"; }
        return "ok";
    }
    code = 404; return "unknown";
}
static void controlServer() {
    SOCKET ls = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    sockaddr_in a{}; a.sin_family = AF_INET; a.sin_port = htons((u_short)g_controlPort); a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    BOOL yes = TRUE; setsockopt(ls, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, (const char*)&yes, sizeof(yes));
    // The run before this one (a restart) may still hold the port for a moment.
    int tries = 0;
    while (bind(ls, (sockaddr*)&a, sizeof(a)) != 0) {
        if (++tries > 75) { fprintf(stderr, "[sim] control port %d in use\n", g_controlPort); return; }
        Sleep(200);
    }
    if (listen(ls, 8)) { fprintf(stderr, "[sim] control port %d: listen failed\n", g_controlPort); return; }
    for (;;) {
        SOCKET c = accept(ls, nullptr, nullptr);
        if (c == INVALID_SOCKET) continue;
        std::string buf; char tmp[8192]; int n; size_t he;
        while ((he = buf.find("\r\n\r\n")) == std::string::npos && (n = recv(c, tmp, sizeof(tmp), 0)) > 0) buf.append(tmp, n);
        if (he == std::string::npos) { closesocket(c); continue; }
        size_t cl = 0, p = buf.find("Content-Length:"); if (p == std::string::npos) p = buf.find("content-length:");
        if (p != std::string::npos && p < he) cl = strtoul(buf.c_str() + p + 15, nullptr, 10);
        while (buf.size() < he + 4 + cl && (n = recv(c, tmp, sizeof(tmp), 0)) > 0) buf.append(tmp, n);
        std::string first = buf.substr(0, buf.find("\r\n"));
        std::string method = first.substr(0, first.find(' '));
        std::string target = first.substr(first.find(' ') + 1); target = target.substr(0, target.find(' '));
        std::string path = target.substr(0, target.find('?')), query = target.find('?') == std::string::npos ? "" : target.substr(target.find('?') + 1);
        int code; std::string body = controlAnswer(method, path, query, buf.substr(he + 4, cl), code);
        std::string out = "HTTP/1.1 " + std::to_string(code) + " X\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: " +
                          std::to_string(body.size()) + "\r\n\r\n" + body;
        send(c, out.data(), (int)out.size(), 0);
        closesocket(c);
    }
}

// ── The child: the clock ──────────────────────────────────────────────────────
void simSetRunningSlot(int s);
void simDefaultWorld(const char* const ssids[], const char* const passwords[], int n);
uint32_t& sim_random_seed();

static int runClock() {
    g_mainThread = std::this_thread::get_id();
    g_simHeldCallReport = reportHeldCall;
    t_simMainLoop = true;   // the disk/console marks of this thread count for the watchdog (sim_disk_call.h)
    simSetThreadName("main loop");
    g_resetReason = (esp_reset_reason_t)atoi(getenv("JC_RESET") ? getenv("JC_RESET") : "1");
    simSetRunningSlot(atoi(getenv("JC_SLOT") ? getenv("JC_SLOT") : "0"));
    if (g_resetReason != ESP_RST_POWERON) loadRtc();
    SetUnhandledExceptionFilter(onCrash);
    sim_random_seed() = (uint32_t)std::random_device{}();
    Sim::setTimezone("UTC0");
    // No PC time: the system clock counts from 1970 until the clock's own
    // NTPManager.cpp sets it from a real time server (sim_ntp.cpp).
    Sim::internetUp = Sim::wifiInternet;
    Sim::urlBlocked    = [](const std::string& url) { return Sim::serviceBlocked(url); };
    Sim::urlFake       = [](const std::string& url, std::string& body) { return Sim::fakeAnswer(url, body); };
    Sim::urlFakeStatus = [](const std::string& url) { return Sim::fakeStatus(url); };
    Sim::urlIsNetCheck = [](const std::string& url) { return url == CONNECTIVITY_CHECK_URL; };
    Sim::nameLookup    = [](const std::string& url, uint64_t& tookMs) {
        tookMs = 0;
        return !Sim::urlHostIsName(url) || Sim::nameServersAnswer(tookMs);
    };
    Sim::urlFakeHdr    = [](const std::string& url, const std::string& name, std::string& val) { return Sim::fakeHdr(url, name, val); };
    Sim::liveNetwork = true;   // downloads go out for real, at their real speed
    Sim::fsFull = true;        // LittleFS's 4 MB can run full
    Sim::startTiming((uint32_t)std::random_device{}());

    // The networks around: <state>/world.json, else every known network.
    Sim::loadWorld(Sim::stateDir + "/world.json");
    {
        Storage::begin();
        AppConfig probe; Storage::loadConfig(probe);
        const char* s[WIFI_NETWORKS]; const char* p[WIFI_NETWORKS];
        for (int i = 0; i < WIFI_NETWORKS; i++) { s[i] = wifiSsidAt(probe, i); p[i] = wifiPasswordAt(probe, i); }
        simDefaultWorld(s, p, WIFI_NETWORKS);
    }
    WSADATA wsa; WSAStartup(MAKEWORD(2, 2), &wsa);   // before any socket (the control port's too)
    std::thread(controlServer).detach();
    std::thread(watchdogThread).detach();
    std::thread(freezeProbeThread).detach();
    fprintf(stderr, "[sim] JewishClock %s (slot %d, reset reason %d)\n", Sim::firmwareVersion.c_str(), atoi(getenv("JC_SLOT") ? getenv("JC_SLOT") : "0"), (int)g_resetReason);
    // Its window says which simulator it is (the user, 2026-11-07): JC_TITLE
    // from the script that started it ("Released", "Work", "Test (web-ui)"),
    // then the version running now - set on every start, so it follows updates.
    if (const char* t = getenv("JC_TITLE")) {
        std::string s = std::string(t) + " v" + Sim::firmwareVersion + " - 127.0.0.1:" + std::to_string(Sim::homePort);
        wchar_t w[512];
        if (MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, w, 512) > 0) SetConsoleTitleW(w);
    }

    // run_all_tests.py --uptime-start: the clock's uptime starts late (sim_platform.cpp)
    if (const char* m = getenv("JC_UPTIME_START_MS")) Sim::setUptimeStart(strtoull(m, nullptr, 10));
    const long long start = realMs();
    Sim::followRealTime();   // its uptime continuous, as the ESP32's timer (sim_platform.cpp)
    {
        std::lock_guard<std::recursive_mutex> lk(Sim::clockLock());
        setup();
    }
    for (;;) {
        {
            std::lock_guard<std::recursive_mutex> lk(Sim::clockLock());
            Sim::wifiPumpEvents();
            planBeforePass();
            loop();
            planAfterPass();
            recordShown();
            if (realMs() < g_touchFlashUntilMs) LittleFS.exists("/config.json");   // a test's fault (/touch-flash): a pass that uses the flash
        }
        // Real time: millis() follows the PC's clock (a delay() in the clock's
        // code may have run it ahead - then it waits for the PC to catch up).
        long long target = realMs() - start;
        long long ran = (long long)Sim::uptimeMs();   // the simulator's own, from 0 (JC_UPTIME_START_MS doesn't move it)
        if (target > ran) Sim::advanceMillis((unsigned long)(target - ran));
        else std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
}

// ── The ESP32's own speed (2026-11-30, the user: load the simulated ESP - its little CPU - not the laptop) ──
// JC_ESP_CPU_PERCENT=N: the clock (all its tasks together, as the chip's two cores) gets at most N% of one of
// this PC's cores - a Windows job object with a hard CPU cap; unset: the PC's full speed, as before. The
// "esp" test runs set it (sim/run_all_tests.py --esp-load), with the usual number of clocks side by side.
static void espCpuLimit(HANDLE child) {
    const char* v = getenv("JC_ESP_CPU_PERCENT");
    if (!v || atof(v) <= 0) return;
    static HANDLE job = nullptr;
    if (!job) {
        job = CreateJobObjectA(nullptr, nullptr);
        SYSTEM_INFO si; GetSystemInfo(&si);
        // CpuRate: hundredths of a percent of ALL this PC's processors' time
        double rate = atof(v) * 100.0 / (si.dwNumberOfProcessors ? si.dwNumberOfProcessors : 1);
        JOBOBJECT_CPU_RATE_CONTROL_INFORMATION ci{};
        ci.ControlFlags = JOB_OBJECT_CPU_RATE_CONTROL_ENABLE | JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP;
        ci.CpuRate = (DWORD)(rate < 1 ? 1 : rate);
        if (!job || !SetInformationJobObject(job, JobObjectCpuRateControlInformation, &ci, sizeof(ci)))
            fprintf(stderr, "[sim] JC_ESP_CPU_PERCENT=%s: the CPU cap could not be set (error %lu)\n", v, GetLastError());
        else
            fprintf(stderr, "[sim] the clock's CPU capped at %s%% of one core (an ESP32's speed)\n", v);
    }
    if (job) AssignProcessToJobObject(job, child);
}

// ── The supervisor: power supply and bootloader ───────────────────────────────
struct SimOta { int boot = 0; std::string version[2]; std::string state[2]; };
bool simOtaLoad(SimOta& o);
void simOtaSave(const SimOta& o);
bool simReadShared(const std::string& path, std::string& out);   // sim_win.cpp: never blocks the bootloader's replace
bool simOtaStateJson(std::string& out) {
    return simReadShared(Sim::stateDir + "/flash/ota.json", out);
}

// Another version's program (after a simulated update): in JC_VERSIONS/<version>/ (the PC's scripts set it,
// utils/local_dirs.py), else in "versions/<version>/" next to this program - never a folder of one PC
// written in here (the user, 2026-12-03: the rescue tool's programs carry no full path).
static std::string versionsDir(const std::string& self) {
    if (const char* v = getenv("JC_VERSIONS")) if (*v) return v;
    return (stdfs::path(self).parent_path() / "versions").string();
}
static std::string exeFor(const std::string& version, const std::string& self) {
    if (version == FIRMWARE_VERSION) return self;
    std::string p = (stdfs::path(versionsDir(self)) / version / "jcclock.exe").string();
    return stdfs::exists(p) ? p : std::string();
}

static int supervise(int argc, char** argv) {
    char selfBuf[MAX_PATH]; GetModuleFileNameA(nullptr, selfBuf, MAX_PATH);
    std::string self = selfBuf;
    std::string cmdTail;
    for (int i = 1; i < argc; i++) cmdTail += std::string(" \"") + argv[i] + "\"";
    int reason = ESP_RST_POWERON;
    stdfs::remove(Sim::stateDir + "/rtc.bin");   // a fresh start = power on
    for (;;) {
        // Bootloader: the slot to run.
        SimOta o;
        if (!simOtaLoad(o)) { o.boot = 0; o.version[0] = FIRMWARE_VERSION; o.state[0] = "valid"; simOtaSave(o); }
        int slot = o.boot;
        if (o.state[slot] == "new") { o.state[slot] = "pending"; simOtaSave(o); }
        else if (o.state[slot] == "pending") {
            // Restarted while on trial without confirming: the bootloader rolls back.
            fprintf(stderr, "[sim] bootloader: %s restarted while on trial - rolling back\n", o.version[slot].c_str());
            o.state[slot] = "aborted"; o.boot = 1 - slot; simOtaSave(o); slot = o.boot;
        }
        std::string exe = exeFor(o.version[slot], self);
        if (exe.empty()) {
            fprintf(stderr, "[sim] no simulator build for version \"%s\" (%s/<version>/jcclock.exe - sim/build_clock.py)\n", o.version[slot].c_str(), versionsDir(self).c_str());
            return 2;
        }
        std::string cmd = "\"" + exe + "\"" + cmdTail;
        SetEnvironmentVariableA("JC_CHILD", "1");
        SetEnvironmentVariableA("JC_SLOT", std::to_string(slot).c_str());
        SetEnvironmentVariableA("JC_RESET", std::to_string(reason).c_str());
        STARTUPINFOA si{}; si.cb = sizeof(si); PROCESS_INFORMATION pi{};
        std::vector<char> line(cmd.begin(), cmd.end()); line.push_back(0);
        if (!CreateProcessA(nullptr, line.data(), nullptr, nullptr, TRUE, CREATE_SUSPENDED, nullptr, nullptr, &si, &pi)) { fprintf(stderr, "[sim] cannot start %s\n", exe.c_str()); return 2; }
        espCpuLimit(pi.hProcess);
        ResumeThread(pi.hThread);
        WaitForSingleObject(pi.hProcess, INFINITE);
        DWORD code = 0; GetExitCodeProcess(pi.hProcess, &code);
        CloseHandle(pi.hProcess); CloseHandle(pi.hThread);
        if (code == EXIT_STOP) return 0;
        if (code == EXIT_RESTART) reason = ESP_RST_SW;
        else if (code == EXIT_EXT_RESET) reason = ESP_RST_EXT;
        else if (code == EXIT_WDT) reason = ESP_RST_TASK_WDT;
        else if (code == EXIT_POWER_CUT) { reason = ESP_RST_POWERON; stdfs::remove(Sim::stateDir + "/rtc.bin"); fprintf(stderr, "[sim] power cut\n"); }
        else { reason = ESP_RST_PANIC; fprintf(stderr, "[sim] crashed (0x%08lX)\n", (unsigned long)code); }
        Sleep(200);
    }
}

int main(int argc, char** argv) {
    SetConsoleOutputCP(CP_UTF8);   // the log is UTF-8 (Hebrew): without this a console shows it as code page 437
    // JC_PRIORITY=above (resilience's time-sync drill, 2026-11-18): its main loop as quick as the
    // board's while a full run loads the PC - a reply read late counts half as clock error.
    // Inherited by the supervisor's child through the environment (a priority class is not).
    if (const char* pr = getenv("JC_PRIORITY")) if (!strcmp(pr, "above")) SetPriorityClass(GetCurrentProcess(), ABOVE_NORMAL_PRIORITY_CLASS);
    // No --fs: "clock/fs" next to the program (no folder of one PC written in here)
    char exeBuf[MAX_PATH]; GetModuleFileNameA(nullptr, exeBuf, MAX_PATH);
    std::string fsDir = (stdfs::path(exeBuf).parent_path() / "clock" / "fs").string(), stateDir;
    Sim::quiet = true;
    // The ESP32's own durations - flash, panel, Wi-Fi (Sim::espDelay, sim_platform.h); JC_REAL_TIMING=0: the PC's speed
    { const char* rt = getenv("JC_REAL_TIMING"); Sim::realTiming = !(rt && !strcmp(rt, "0")); }
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto next = [&]() -> std::string { if (i + 1 >= argc) { fprintf(stderr, "%s needs a value\n", a.c_str()); std::exit(2); } return argv[++i]; };
        // --texts / --tunables: this build's words and numbers (Texts.h, Tunables.h), as /api/texts and
        // /api/tunables give them - for tests that need them while an older version runs (2026-11-20)
        if (a == "--texts" || a == "--tunables") {
            JsonDocument d;
            if (a == "--texts") Texts::toJson(d); else Tunables::toJson(d);
            std::vector<char> buf(measureJson(d) + 1); serializeJson(d, buf.data(), buf.size()); puts(buf.data()); return 0;   // sized to the answer: a fixed buffer cut the growing list off
        }
        if (a == "--fs") fsDir = next();
        else if (a == "--state") stateDir = next();
        else if (a == "--home-port") Sim::homePort = atoi(next().c_str());
        else if (a == "--ap-port") Sim::apPort = atoi(next().c_str());
        else if (a == "--control-port") g_controlPort = atoi(next().c_str());
        else if (a == "--work-clock") Sim::workClock = true;
        else if (a == "--verbose") Sim::quiet = false;
        else if (a == "--http-cache") Sim::httpCacheDir = next();
        else { fprintf(stderr, "unknown option %s\n", a.c_str()); return 2; }
    }
    // Port 80 is the work clock's alone (the user, 2026-12-12: no test or other clock may ever reach it)
    if (!Sim::workClock && (Sim::homePort == Sim::WORK_CLOCK_PORT || Sim::apPort == Sim::WORK_CLOCK_PORT || g_controlPort == Sim::WORK_CLOCK_PORT)) {
        fprintf(stderr, "port %d is the work clock's (sim/start_clock.py dev) - give this clock its own ports (sim/sim_ports.py)\n", Sim::WORK_CLOCK_PORT);
        return 2;
    }
    Sim::fsRoot = fsDir;
    Sim::stateDir = stateDir.empty() ? (stdfs::path(fsDir).parent_path() / "state").string() : stateDir;
    if (Sim::httpCacheDir == "sim_http_cache") Sim::httpCacheDir = (stdfs::path(fsDir).parent_path() / "http_cache").string();   // as jcsim (sim_main.cpp)
    std::error_code ec; stdfs::create_directories(Sim::stateDir, ec); stdfs::create_directories(fsDir, ec);
    if (getenv("JC_CHILD")) return runClock();
    return supervise(argc, argv);
}
