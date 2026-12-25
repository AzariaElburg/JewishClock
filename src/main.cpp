// =============================================================================
// JewishClock.ino
// Main Arduino sketch — ESP32-S3 N16R8
//
// Hardware: VIEWE 480×128 NV3041A (SPI), BH1750 I2C, ESP32-S3
//
// Module init order:
//   1. Storage      — must be first (everything else reads config from it)
//   2. WebUI        — registers routes right after Storage, not last: WiFiManager's
//                     AP-mode captive portal (step 5) can start serving requests
//                     immediately, before Calendar/MessageAggregator exist yet. Route
//                     *registration* only needs cfg + events (both already loaded by
//                     step 1); the handlers themselves tolerate those modules not
//                     being ready yet (e.g. the "/" handler's own loading-page check).
//   3. Display      — early: shows boot splash; no args (uses Config.h defaults,
//                     then immediately overridden by loaded calibration)
//   4. BrightnessManager — inits AmbientLight sensor
//   5. WiFiManager  — STA connect or AP captive portal
//   6. NTPManager   — time sync (needed by Calendar and BrightnessManager)
//   7. Calendar     — loads LittleFS cache; fetches Hebcal when WiFi ready
//   8. MessageAggregator — wires Calendar + personal events into scroll queue
//
// Display API note (Display.h / Display.cpp):
//   begin()            — no args; driver + LEDC init using Config.h defaults
//   setWindow(x,y,w,h) — immediately override with user calibration from config
//   setBrightness(n)   — PWM level
//   setScrollSpeed(n)  — pixels per ~16 ms frame (added by us)
//   setMessage(s,col)  — sets scrolling text; resets scroll position
//   update()           — no args; advances scroll + redraws (call every loop)
// =============================================================================

#include <esp_task_wdt.h>
#include <esp_system.h>
#include "Access.h"
#include "NetHealth.h"
#include "Config.h"
#include "Version.h"
#include "Storage.h"
#include "LogLevel.h"
#include "Display.h"
#include "WiFiManager.h"
#include "Location.h"
#include "NTPManager.h"
#include "Uptime.h"
#include "OnlineUpdate.h"
#include "Problems.h"
#include "ServerWaits.h"
#include "UpdateMail.h"
#include "UpdateKeyState.h"
#include "Calendar.h"
#include "MessageAggregator.h"
#include "BrightnessManager.h"
#include "AmbientLight.h"
#include "DiagnosticLog.h"
#include "HealthRecord.h"
#include "HealthSources.h"
#include "EventsLock.h"
#include "DisplayLock.h"
#include "NTPLock.h"
#include "WiFiLock.h"
#include "WebUI.h"
#include "Updater.h"
#include "ImageLibrary.h"
#include "OnScreenElement.h"
#include "lang.h"
#include "StringTools.h"
#include "Font.h"
#include "Texts.h"
#include "Restart.h"
#include "Tunables.h"

// === TUNABLES ===  (rule: see Config.h header)
static const unsigned long SERIAL_SPEED_BAUD = 115200;   // the serial port's speed
static const int64_t LOG_LEVEL_CHECK_INTERVAL_MS = 60000;   // the temporary log level's end is looked at this often

// Main-loop task watchdog (why it exists: see setup()). Sized generously
// above the worst legitimate blocking operation: HTTPClient's default
// connect+read timeout is 5000 ms each (Calendar.cpp's Hebcal/Zmanim fetches,
// GeolocationService's explicit 5000 ms), and TLS handshake overhead can
// stack on top - 20 s leaves comfortable margin without masking a genuine
// hang for long.
static const uint32_t WDT_TIMEOUT_SEC = 20;
TUNABLE_SHARED(WDT_TIMEOUT_SEC)   // sim/test_watchdog_freeze.py asks the clock for it (the simulated watchdog follows it)

// Boot overlay (AP name/address) shown for at least MessageAggregator::BOOT_OVERLAY_MS, so
// there's time to read it and connect to the clock's own AP - crucial on networks with client
// isolation, where devices can't see each other. (There since 2026-11-19: the simulator needs it too.)

// TIMED_STEP / loop total: log a step or loop pass slower than this.
// Display's own SPI blit is a ~54-65 ms baseline every pass, so anything
// below ~100 ms is that, not a finding.
static const uint32_t SLOW_STEP_US = 200000;

// Serial output buffer (see setup()). Drains at ~11.5 KB/s at 115200 baud;
// only a burst bigger than this makes logging block again.
static const size_t SERIAL_TX_BUFFER_BYTES = 4096;

// Periodic "[Trace] ... State" lines, even when nothing changed.
static const int64_t TRACE_LOG_INTERVAL_MS = 5000;

// ─── Global state ─────────────────────────────────────────────────────────────

static AppConfig g_cfg;
static EventList g_events;

static uint32_t g_lastMessageId = 0;
static int  g_lastSpeed    = -1;
static int  g_lastCharGap  = -1;
static int  g_lastWordGap  = -1;
static int  g_lastWidthScale = -1;

// Boot sequence tracking
static int64_t g_bootStartMs = 0;

// =============================================================================
// Public Functions
// =============================================================================

// Allows other modules to trigger a display refresh on the next loop.
// This function is now obsolete as MessageAggregator is self-aware.

// =============================================================================
// setup()
// =============================================================================

void setup() {
    // Without a TX buffer, every Serial.printf WAITS until its text has left
    // the chip - ~87 us per character at 115200 baud, whether or not anyone
    // is listening. Calendar::update()'s two once-a-second log lines alone
    // stalled the main loop 11 ms every second: a visible hitch in the
    // scrolling text (found 2026-10-17). With a buffer, printf just copies
    // and returns; the UART drains it in the background.
    Serial.setTxBufferSize(SERIAL_TX_BUFFER_BYTES);   // must precede begin()
    Serial.begin(SERIAL_SPEED_BAUD);
    // Wait up to 3 seconds for the Serial Monitor to actually connect
    // This ensures you don't miss the first messages.
    // delay(200);
    Serial.print("\n\n");
    CLOCK_LOGF("System", Texts::logStartupBannerWithVersion, FIRMWARE_VERSION);

    // Last-resort self-recovery: this build already ships ESP-IDF's default
    // Task Watchdog (CONFIG_ESP_TASK_WDT=1, 5 s), but that one only watches
    // CPU0's idle task - it does NOT watch the Arduino loop() task (which
    // runs on CPU1) or CPU1's idle task. A loop()-level hang (e.g. a
    // networking call that never returns) would NOT trip it and the device
    // would simply sit dead indefinitely, as observed during the 2026-09-30
    // networking investigation. Explicitly subscribing the loop() task closes
    // that gap: if loop() (and everything it calls synchronously - WiFi/AP/
    // mDNS/HTTP lifecycle, Calendar's HTTPS fetches, etc.) ever fails to
    // return to the top of loop() within WDT_TIMEOUT_SEC, the watchdog
    // panics and reboots instead of leaving the device unreachable forever.
    // ESP-IDF 5 (core 3.x): the watchdog is already running at this point
    // (sdkconfig ESP_TASK_WDT_INIT), so it is reconfigured, not initialized;
    // same settings as the 2.x init call - our timeout, panic + reboot, and
    // CPU0's idle task still watched, as the default does.
    const esp_task_wdt_config_t wdtConfig = {
        .timeout_ms     = WDT_TIMEOUT_SEC * 1000U,
        .idle_core_mask = (1U << 0),
        .trigger_panic  = true,
    };
    esp_task_wdt_reconfigure(&wdtConfig);
    esp_task_wdt_add(NULL); // NULL = current task = Arduino's setup()/loop() task
    CLOCK_LOGF("System", Texts::logTaskWatchdogArmedMainLoopTimeout, (unsigned)WDT_TIMEOUT_SEC);

    // 1. Storage: Must be first, as all other modules depend on the config it loads.
    // Storage::begin() tries twice, then erases and opens it empty, so failing
    // here means the flash itself is in trouble. Not a halt: the wait below never
    // feeds the task watchdog armed above, so it reboots the clock after
    // WDT_TIMEOUT_SEC and the mount is tried again - every boot, until it works.
    if (!Storage::begin()) {
        CLOCK_LOGF("Storage", Texts::logFatalInitFailedWatchdogWillRebootAndRetry, (unsigned)WDT_TIMEOUT_SEC);
        while (true) delay(1000);
    }
    // The persistent log first, so the loads below can record their failures in it.
    DiagnosticLog::begin();
    DiagnosticLog::recordBoot(FIRMWARE_VERSION);   // the reset by name, the step running before it, memory and flash
    if (const char* m = Storage::mountNote()) DiagnosticLog::record("Storage", "%s", m);   // retried, or erased (Storage::begin())
    Problems::begin();   // what Settings listed before the restart - before the loads below report anything new
    ServerWaits::begin();   // servers' waits from before the restart - before anything asks a server
    HealthSources::registerAll();   // the hourly health record: what it reads (HealthSources.cpp), then its file (HealthRecord.h)
    HealthRecord::begin(FIRMWARE_VERSION, DiagnosticLog::resetReasonName((int)esp_reset_reason()));
    Storage::loadConfig(g_cfg);
    Access::begin(&g_cfg);   // who may use the pages (its key from the chip's NVS) - before any route answers
    if (UpdateKeyState::adopt(g_cfg)) Storage::saveConfigSoon();   // a new firmware writes its own update key in

    // As early as possible - before anything below has a chance to log -
    // so a persisted "debug" survives being set, flashed via uploadfs
    // (which restarts the device), and read back here on the very next
    // boot, rather than only taking effect once the Settings UI is reachable.
    Logging::setLevel(Logging::parseLevelName(g_cfg.logLevel, LogLevel::INFO));

    // The debug time offset is now fully managed via the Web UI.
    NTPManager::setDebugOffset(g_cfg.debugTimeOffset); // Apply offset from loaded config
    Storage::loadEvents(g_events);
    // Event pictures no event uses any more (e.g. after an Excel import) away.
    ImageLibrary::removeUnused(g_events);
    EventsLock::begin(); // Before WebUI::begin()/MessageAggregator::begin() below hand out any reference to g_events.
    CLOCK_LOGF("System", Texts::logSettingsLoadedProjectAndNetworkName, g_cfg.projectName, g_cfg.wifiSSID[0] ? g_cfg.wifiSSID : Texts::logNotSet); // Keep this line

    // 2. User Interface: registers routes now, right after Storage, rather than
    //    last - WiFiManager's AP-mode captive portal (step 4 below) can start
    //    serving requests immediately on its own, before Calendar/MessageAggregator
    //    exist yet (see WebUI::startServer()'s comment). Route *registration* only
    //    needs cfg + events, both already loaded above; the handlers themselves
    //    tolerate the rest of the system not being ready yet (e.g. the "/" route's
    //    own loading-page check).
    DisplayLock::begin(); // Before WebUI::begin() registers handlers that touch DisplayManager's shared state.
    NTPLock::begin();     // Same reason - web handlers read the time (NTPManager) directly.
    WebUI::begin(g_cfg, g_events);

    // 3. Display Hardware: Initializes the screen and backlight control pins.
    if (!DisplayManager::begin()) {
        // This is a non-fatal error. The device can still be managed via the Web UI.
        CLOCK_LOGF("Display", Texts::logErrorInitFailedContinuingWithoutDisplay);
    }
    DisplayManager::setWindow(g_cfg.calibX, g_cfg.calibY, g_cfg.calibW, g_cfg.calibH);
    DisplayManager::setTearUs(g_cfg.calibTearUs);
    // All images into memory now (needs the window height), not on first
    // show - reading the candles animation from flash stalled the screen 1.1 s.
    DisplayManager::preloadImages();

    // 4. Brightness Manager: Depends on DisplayManager to control the backlight.
    //    It also initializes the AmbientLight sensor internally.
    if (!BrightnessManager::begin(g_cfg)) {
        // Non-fatal: manual brightness is unaffected; automatic brightness
        // holds the fixed level until the sensor is found (BrightnessManager).
        CLOCK_LOGF("Brightness", Texts::logWarningLightSensorNotFound);
    }

    // Initial brightness now that the managers are ready.
    BrightnessManager::loop(g_cfg);
    DisplayManager::setScrollSpeed(g_cfg.scrollSpeed);
    fontSetSpacing((uint8_t)g_cfg.fontCharGapPx, (uint8_t)g_cfg.fontWordGapPx);
    fontSetWidthScale((uint8_t)g_cfg.fontWidthScalePct);
    g_lastCharGap = g_cfg.fontCharGapPx;
    g_lastWordGap = g_cfg.fontWordGapPx;
    g_lastWidthScale = g_cfg.fontWidthScalePct;
    CLOCK_LOGF("main", Texts::logDisplayReadyBrightness, BrightnessManager::currentPct(), (unsigned)BrightnessManager::currentDuty());

    // Show boot splash while WiFi connects
    DisplayManager::setMessage(StringTools::formatProjectName(g_cfg.projectName).c_str(), COLOR_GOLD, g_cfg, (strcmp(g_cfg.language, "he") == 0));

    // 5. Networking & Time
    WiFiLock::begin(); // Before WiFiManager::begin() - its internal state machine can race against the AP-portal's /save handler as soon as the AP starts serving.
    WiFiManager::begin(g_cfg);
    // Writes waiting for a still screen: written before any restart (Restart.h writeBeforeRestart)
    // each also says whether it has something waiting (/api/status writesWaiting); the names are identifiers
    Restart::writeBeforeRestart([] { WebUI::writeWaiting(); }, [] { return WebUI::writeIsWaiting(); }, "WebUI");   // the page's live changes first: Storage's covers them
    Restart::writeBeforeRestart([] { Storage::writeWaiting(g_cfg); }, [] { return Storage::writeIsWaiting(); }, "Storage");
    Restart::writeBeforeRestart([] { Problems::writeWaiting(); }, [] { return Problems::writeIsWaiting(); }, "Problems");
    Restart::writeBeforeRestart([] { NTPManager::writeWaiting(); }, [] { return NTPManager::writeIsWaiting(); }, "NTPManager");
    Restart::writeBeforeRestart([] { OnlineUpdate::writeWaiting(); }, [] { return OnlineUpdate::writeIsWaiting(); }, "OnlineUpdate");
    Restart::writeBeforeRestart([] { ServerWaits::service(true); }, [] { return ServerWaits::writeIsWaiting(); }, "ServerWaits");
    Restart::writeBeforeRestart([] { HealthRecord::writeWaiting(); }, [] { return HealthRecord::writeIsWaiting(); }, "HealthRecord");   // + the hour in progress, as a partial line
    {
        const char* ntp[NTP_SERVER_SLOTS];
        for (int i = 0; i < NTP_SERVER_SLOTS; i++) ntp[i] = g_cfg.ntpServers[i];
        NTPManager::begin(ntp, NTP_SERVER_SLOTS, g_cfg.tzPOSIX);   // all of them: the next when one doesn't answer
    }

    // 6. Calendar & Events
    Calendar::begin(g_cfg);
    MessageAggregator::begin(g_cfg, g_events);

    // Newly installed firmware runs "on trial" and confirms itself only once
    // it has joined Wi-Fi and stayed up - otherwise the clock goes back to the
    // previous firmware by itself. Replaces confirming at the end of setup(),
    // which only caught crashes during setup, not e.g. an update that can't
    // get online (= can never receive the fix). See Updater.h.
    Updater::begin();

    // Record boot time for boot message display
    g_bootStartMs = Uptime::ms();

    CLOCK_LOGF("main", Texts::logSetupCompleteEnteringLoop);
}

// =============================================================================
// loop()
// =============================================================================

// Helper macro for state-change-driven logging
#define LOG_IF_CHANGED(buffer, doLog, fmt, ...) \
    do { \
        char newMsg[128]; \
        snprintf(newMsg, sizeof(newMsg), fmt, ##__VA_ARGS__); \
        if (strcmp(buffer, newMsg) != 0 || doLog) { \
            CLOCK_LOGF("main", Texts::logTraceMessage, newMsg); \
            StringTools::utf8Copy(buffer, newMsg); \
        } \
    } while (0)

void loop() {
    // Feed the task watchdog armed in setup() - must happen once per loop()
    // iteration regardless of which branch below runs, so it stays right at
    // the top, unconditionally, before anything that could itself stall.
    esp_task_wdt_reset();
    NTPManager::beginPass();   // one moment for this whole pass (NTPManager.h) - endPass() at the end

    // This static variable is initialized only ONCE. On subsequent loops, it retains its value.
    static Timer sinceLog;   // not running: the first log runs immediately
    int64_t now = Uptime::ms();
    // This check provides a periodic "heartbeat" log.
    bool doLog = sinceLog.idleOrPassed(TRACE_LOG_INTERVAL_MS + 1);

    if (doLog) sinceLog.startAt(now);

    // --- Permanent diagnostic (CLAUDE.md, "Never run a blocking call"): logs
    // any loop() step slow enough to stall the screen or the web server.
    // Removed once and the bug it catches came back - keep it. First added
    // in the 2026-09-30 investigation (commit 33bd2f7). Threshold: SLOW_STEP_US.
    int64_t __loopStartUs = Uptime::us();
    // The step's name goes to RTC memory first: after a watchdog reset or crash the BOOT line
    // says which step it was in (DiagnosticLog::stepStarted, 2026-12-02).
    #define TIMED_STEP(label, code) do { \
        DiagnosticLog::stepStarted(label); \
        int64_t __stepStartUs = Uptime::us(); \
        code; \
        DiagnosticLog::stepEnded(); \
        uint32_t __stepUs = (uint32_t)(Uptime::us() - __stepStartUs); \
        if (__stepUs > SLOW_STEP_US) DiagnosticLog::record("Timing", Texts::logSlowStepTookMicroseconds, label, (unsigned)__stepUs); \
    } while (0)

    // 1. Non-blocking NTP step/slew poll
    TIMED_STEP("NTPManager::loop", NTPManager::loop());
    TIMED_STEP("NTPManager::serviceTimeSeen", NTPManager::serviceTimeSeen());
    TIMED_STEP("NTPManager::serviceTroubleFile", NTPManager::serviceTroubleFile());
    TIMED_STEP("ServerWaits::service", ServerWaits::service());

    // 2. Wi-Fi connection state machine (reconnects, connect timeouts)
    TIMED_STEP("WiFiManager::loop", WiFiManager::loop());

    // 2b. The place follows the network joined (Location.h)
    TIMED_STEP("Location::loop", Location::loop(g_cfg));

    // 3. Boot sequence: show AP setup info for BOOT_OVERLAY_MS, or until time is known.
    bool hasTime = NTPManager::isSynced() || Calendar::getToday().hYear != 0;
    bool showOverlay = (now - g_bootStartMs < MessageAggregator::BOOT_OVERLAY_MS) || (!hasTime && WiFiManager::isApActive());

    static char lastLoopState[128] = "";
    LOG_IF_CHANGED(lastLoopState, doLog, Texts::logLoopStateOverlayTimeAndAccessPoint, showOverlay ? "true" : "false", hasTime ? "true" : "false", WiFiManager::isApActive() ? "true" : "false");

    // 4. Calendar: check manifest + handle transition engine
    TIMED_STEP("Calendar::update", Calendar::update(g_cfg, g_events));
    NetHealth::loop(WiFiManager::offlineForMs() == 0 && WiFiManager::connectedSlot() >= 0);   // the internet's checks (NetHealth.h)

    // 4b. Font spacing/width: apply live changes (e.g. from the Web UI)
    // immediately, instead of waiting for the currently-shown text to
    // naturally change.
    if (g_cfg.fontCharGapPx != g_lastCharGap || g_cfg.fontWordGapPx != g_lastWordGap) {
        fontSetSpacing((uint8_t)g_cfg.fontCharGapPx, (uint8_t)g_cfg.fontWordGapPx);
        g_lastCharGap = g_cfg.fontCharGapPx;
        g_lastWordGap = g_cfg.fontWordGapPx;
        MessageAggregator::forceRefresh();
    }
    if (g_cfg.fontWidthScalePct != g_lastWidthScale) {
        fontSetWidthScale((uint8_t)g_cfg.fontWidthScalePct);
        g_lastWidthScale = g_cfg.fontWidthScalePct;
        MessageAggregator::forceRefresh();
    }

    // 5. Message dwell timer / rotation
    TIMED_STEP("MessageAggregator::loop", MessageAggregator::loop(g_cfg, showOverlay));

    // 6. Brightness: sensor / manual → PWM
    TIMED_STEP("BrightnessManager::loop", BrightnessManager::loop(g_cfg));

    // 7. Scroll speed (only when it changes)
    int speed = g_cfg.scrollSpeed;
    if (speed != g_lastSpeed) {
        DisplayManager::setScrollSpeed(speed);
        g_lastSpeed = speed;
    }

    // 8. Push message to display only when content changes
    // (setMessage() resets the scroll position, so avoid calling it every frame)
    const std::vector<OnScreenElement>& elements = MessageAggregator::getMessageElements();
    uint32_t msgId = MessageAggregator::getCurrentMessageId();

    static char lastAggState[128] = "";
    LOG_IF_CHANGED(lastAggState, doLog, Texts::logMessageAggregatorStateElementsAndIds, (unsigned)elements.size(), (unsigned)msgId, (unsigned)g_lastMessageId);

    if (msgId != g_lastMessageId) {
        uint16_t color = MessageAggregator::getCurrentColor();
        CLOCK_LOGF("main", Texts::logNewMessageIdSendingElementsToDisplay, (int)elements.size());
        for(size_t i = 0; i < elements.size(); ++i) {
            const auto& p = elements[i];
            CLOCK_LOGF("main", Texts::logMessageElementTypeAndContent, (int)i, (int)p.type, p.content.c_str());
        }
        DisplayManager::setMessage(elements, color, g_cfg);
        g_lastMessageId = msgId;
    }

    // 8b. While an update is written to flash, a still "Updating..." screen
    // instead of a moving one, which flickers then (see Display::showStill).
    // English in every language: the clock's own system messages are
    // English (decided 2026-10-18), only calendar content is Hebrew.
    // The screen code (Access.h) the same way: still, so it can be read at once.
    static String s_stillShown;
    bool uploading = Updater::uploadInProgress();
    String still = uploading ? String(Texts::screenUpdating) : Access::codeOnScreen();
    if (still != s_stillShown) {
        s_stillShown = still;
        if (still.length()) DisplayManager::showStill(still.c_str(), false);
        else                DisplayManager::endStill();
    }

    // 9. Advance scroll, redraw (called every loop; internally rate-limited to ~16ms)
    TIMED_STEP("DisplayManager::update", DisplayManager::update(g_cfg));
    TIMED_STEP("DisplayManager::retryPassingFailures", DisplayManager::retryPassingFailures());

    // 10. AsyncWebServer is ISR-driven — this is a no-op heartbeat
    TIMED_STEP("WebUI::loop", WebUI::loop());

    // 11. Firmware trial (confirm / roll back) and installing waiting web files
    TIMED_STEP("Updater::loop", Updater::loop());
    TIMED_STEP("OnlineUpdate::loop", OnlineUpdate::loop(g_cfg));
    TIMED_STEP("UpdateMail::loop", UpdateMail::loop(g_cfg));   // update emails: results saved, a queued one sent

    // 12. Waiting log lines to their file, in a batch (DiagnosticLog.h)
    TIMED_STEP("DiagnosticLog::loop", DiagnosticLog::loop());
    TIMED_STEP("Storage::loop", Storage::loop(g_cfg));
    TIMED_STEP("Problems::loop", Problems::loop());   // the problems Settings lists, written on a still screen
    TIMED_STEP("HealthRecord::loop", HealthRecord::loop());   // the hourly health record: a reading when due, an hour's line written (on a still screen)

    // A log level set for a while (Settings > Diagnostic log): back to info
    // when its time is up - checked once a minute, once the real time is known.
    static int64_t lastLogLevelCheckMs = 0;
    if (g_cfg.logLevelUntil > 0 && now - lastLogLevelCheckMs > LOG_LEVEL_CHECK_INTERVAL_MS && NTPManager::isSynced()) {
        lastLogLevelCheckMs = now;
        if ((int64_t)time(nullptr) >= g_cfg.logLevelUntil) {
            DiagnosticLog::record("Log", Texts::logLogLevelTimeIsUpBackToInfo, g_cfg.logLevel);
            { SettingsLock::Guard g; StringTools::utf8Copy(g_cfg.logLevel, "info"); g_cfg.logLevelUntil = 0; }
            Logging::setLevel(LogLevel::INFO);
            Storage::saveConfigSoon();
        }
    }

    NTPManager::endPass();

    // --- Permanent diagnostic: total loop() time, same SLOW_STEP_US threshold.
    uint32_t __loopTotalUs = (uint32_t)(Uptime::us() - __loopStartUs);
    HealthRecord::notePass(__loopTotalUs);   // the pass's length into the hour's numbers (lock-free)
    if (__loopTotalUs > SLOW_STEP_US) DiagnosticLog::record("Timing", Texts::logSlowLoopTotalMicroseconds, (unsigned)__loopTotalUs);
    #undef TIMED_STEP
}
