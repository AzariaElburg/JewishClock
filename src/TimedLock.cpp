#include "TimedLock.h"

#include <cstdio>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/task.h>

#include "DiagnosticLog.h"
#include "Texts.h"
#include "Uptime.h"

// === TUNABLES ===
static constexpr int64_t WAIT_NOTE_MS = 500;    // a wait for a lock this long is logged (the page's 1 s goal: half)
static constexpr int64_t HOLD_NOTE_MS = 500;    // a hold this long too (a flash write is ~300 ms; more = look)
static constexpr int64_t NOTE_GAP_MS = 60 * 1000LL;   // per lock and kind: at most one line a minute (+N like it)

static SemaphoreHandle_t mtx(void* m) { return static_cast<SemaphoreHandle_t>(m); }

static const char* taskName() {
    const char* n = pcTaskGetName(xTaskGetCurrentTaskHandle());
    return n ? n : "?";
}

void TimedLock::begin() {
    _mutex = xSemaphoreCreateMutex();
}

void TimedLock::take(const char* site, int line) {
    if (!_mutex) return;
    const int64_t t0 = Uptime::ms();
    const char* heldAt = nullptr;
    int heldLine = 0;
    const char* heldBy = nullptr;
    if (xSemaphoreTake(mtx(_mutex), pdMS_TO_TICKS(WAIT_NOTE_MS)) != pdTRUE) {
        heldAt = _site.load();   // who has it now (may change before we get it - the first one met is named)
        heldLine = _line.load();
        heldBy = _task.load();
        xSemaphoreTake(mtx(_mutex), portMAX_DELAY);
    }
    const int64_t now = Uptime::ms();
    _site.store(site);
    _line.store(line);
    _task.store(taskName());
    _sinceMs.store(now);
    _waitMs = 0;
    if (heldAt || heldBy || now - t0 >= WAIT_NOTE_MS) {   // said once the lock is given back (give())
        _waitSite = site;
        _waitLine = line;
        _waitHolderSite = heldAt;
        _waitHolderLine = heldLine;
        _waitHolderTask = heldBy;
        _waitMs = now - t0;
    }
}

void TimedLock::give() {
    if (!_mutex) return;
    const int64_t heldMs = Uptime::ms() - _sinceMs.load();
    const char* site = _site.load();
    const int line = _line.load();
    const char* task = _task.load();
    const int64_t waitMs = _waitMs;
    const char* waitSite = _waitSite;
    const int waitLine = _waitLine;
    const char* waitHolderSite = _waitHolderSite;
    const int waitHolderLine = _waitHolderLine;
    const char* waitHolderTask = _waitHolderTask;
    _waitMs = 0;
    _site.store(nullptr);
    _task.store(nullptr);
    xSemaphoreGive(mtx(_mutex));
    // the lines, with no lock held (a log write may wait for a still screen - never while others wait on us)
    char key[32];
    if (waitMs > 0) {
        snprintf(key, sizeof key, "lock-wait-%s", _name);
        DiagnosticLog::recordLimited(key, NOTE_GAP_MS, "Timing", Texts::logLockWaitedTooLong, _name, (long long)waitMs,
                                     waitSite ? waitSite : "?", waitLine, waitHolderSite ? waitHolderSite : "?",
                                     waitHolderLine, waitHolderTask ? waitHolderTask : "?");
    }
    if (heldMs >= HOLD_NOTE_MS) {
        snprintf(key, sizeof key, "lock-hold-%s", _name);
        DiagnosticLog::recordLimited(key, NOTE_GAP_MS, "Timing", Texts::logLockHeldTooLong, _name, (long long)heldMs,
                                     site ? site : "?", line, task ? task : "?");
    }
}

bool TimedLock::heldByCurrentTask() const {
    // xSemaphoreGetMutexHolder() only works on a real mutex (xSemaphoreCreateMutex()). Not created yet
    // (startup ordering): unverifiable, not a violation.
    if (!_mutex) return true;
    return xSemaphoreGetMutexHolder(mtx(_mutex)) == xTaskGetCurrentTaskHandle();
}
