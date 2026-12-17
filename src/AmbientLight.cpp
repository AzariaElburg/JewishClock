#include "AmbientLight.h"
#include "Texts.h"
#include "Config.h"
#include <math.h>
#include <Wire.h>
#include "StringTools.h"
#include "DiagnosticLog.h"
#include "Uptime.h"
#include "Tunables.h"
#include <BH1750.h>

namespace AmbientLight {

// === TUNABLES ===  (rule: see Config.h header)
static const float         SIMULATED_LUX      = 500.0f; // What /api/status shows before any reading (never used for brightness)
static const unsigned long SAMPLE_INTERVAL_MS = 500;
// EMA weight of a new reading; higher = more responsive. 0.3 at 2 readings/s
// follows a light switched on within ~1.5 s; the brightness fades on top
// (BrightnessManager.cpp), which smooths flicker and passing shadows.
static const float         SMOOTHING_ALPHA    = 0.3f;
// Most sensitive setting (2026-10-29): high-res mode 2 at the longest
// measuring time (~0.12 lux steps, ~0.45 s per reading, up to ~8900 lux) -
// behind the box's pinhole a dark room reads near 0, and "nearly dark" must
// still be told apart from "dark". Daylight behind the pinhole stays far
// below the top of the range.
static const uint8_t       SENSOR_MTREG       = 254;
static const uint32_t      READ_FAIL_LOG_AFTER = 3;   // failed reads in a row before the persistent log hears of it - and the readings count as faulty
// One exact reading, not 0, this long = a sensor stuck (the user, 2026-12-13: a real room's light never holds one
// exact value that long at ~0.12 lux steps). 0 never counts: a dark room reads 0 all night.
static const int64_t       SAME_READING_STUCK_MS = 30LL * 60 * 1000;
TUNABLE_SHARED(SAME_READING_STUCK_MS)
static const int64_t       FIND_AGAIN_MS = 60 * 1000;   // a sensor not found at the start (or lost): asked for again this often

static BH1750 g_lightMeter(BH1750_ADDR);
static bool g_sensorFound = false;
static float g_lastLux = SIMULATED_LUX;
static bool g_seeded = false;            // the smoothing starts from the first real reading, not the stand-in value
static int64_t g_lastSampleMs = 0;
static int64_t g_lastFindMs = 0;
static uint32_t g_failsInRow = 0;
static float g_sameRaw = -1;             // the last raw reading, and since when it hasn't changed
static int64_t g_sameSinceMs = 0;

static bool findSensor() {
    Wire.begin(BH1750_SDA, BH1750_SCL);
    bool found = g_lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE_2);
    if (found) g_lightMeter.setMTreg(SENSOR_MTREG);
    return found;
}

bool begin() {
    g_sensorFound = findSensor();
    g_lastFindMs = Uptime::ms();
    if (g_sensorFound) {
        CLOCK_LOGF("AmbientLight", Texts::logLightSensorFoundAndStarted);
    } else {
        // Persisted: detection fails intermittently, and this is the record
        // of when. A reset doesn't clear it - only a full power-off does (see
        // CLAUDE.md, "A reset doesn't power-cycle anything wired to the board").
        DiagnosticLog::record("SENSOR", Texts::logLightSensorNotFound, BH1750_ADDR, BH1750_SDA, BH1750_SCL);
    }
    return g_sensorFound;
}

bool isSensorAvailable() {
    return g_sensorFound;
}

float readLux() {
    return g_lastLux;
}

Fault fault() {
    if (!g_sensorFound) return Fault::NotFound;
    if (g_failsInRow >= READ_FAIL_LOG_AFTER) return Fault::NotAnswering;
    if (g_sameRaw > 0 && Uptime::ms() - g_sameSinceMs >= SAME_READING_STUCK_MS) return Fault::Stuck;
    if (!g_seeded) return Fault::NoReadingYet;
    return Fault::None;
}

float stuckLux() { return g_sameRaw; }
long stuckAfterMinutes() { return (long)(SAME_READING_STUCK_MS / 60000); }

void loop() {
    int64_t now = Uptime::ms();
    if (now - g_lastSampleMs < SAMPLE_INTERVAL_MS) return;
    g_lastSampleMs = now;

    if (!g_sensorFound) {
        // Asked for again: a sensor that answers later (a loose wire pressed back) brings automatic brightness back
        if (now - g_lastFindMs < FIND_AGAIN_MS) return;
        g_lastFindMs = now;
        if (!findSensor()) return;
        g_sensorFound = true;
        DiagnosticLog::record("SENSOR", Texts::logLightSensorFoundLater);
        return;
    }

    if (g_lightMeter.measurementReady()) {
        float rawLux = g_lightMeter.readLightLevel();
        // A sensor that stops answering after a good start (a loose wire) held the brightness at
        // its last reading with no word anywhere (2026-11-18 review): one line when the reads start
        // failing, one when they work again (DiagnosticLog::Streak, as for the downloads).
        static DiagnosticLog::Streak s_readStreak{READ_FAIL_LOG_AFTER};
        if (rawLux < 0) {
            g_failsInRow++;
            s_readStreak.fail("SENSOR", Texts::logLightSensorReadingTitle, Texts::logLightSensorNotAnswering);
            return;
        }
        g_failsInRow = 0;
        s_readStreak.ok("SENSOR", Texts::logLightSensorReadingTitle);
        if (rawLux != g_sameRaw) { g_sameRaw = rawLux; g_sameSinceMs = now; }

        // Apply smoothing (Exponential Moving Average) - from the first real reading
        g_lastLux = g_seeded ? SMOOTHING_ALPHA * rawLux + (1.0f - SMOOTHING_ALPHA) * g_lastLux : rawLux;
        g_seeded = true;
    }
}

}; // namespace AmbientLight
