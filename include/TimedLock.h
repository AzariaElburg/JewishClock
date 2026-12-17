#pragma once

#include <atomic>
#include <cstdint>

// =============================================================================
// TimedLock.h - the one mutex behind DisplayLock, EventsLock, NTPLock and WiFiLock (2026-12-04).
//
// Each of the four was the same few lines (xSemaphoreTake(portMAX_DELAY) / Give). Found by the test loop:
// the page's GET /api/config took 2.2 s right after a restart - the handler itself, with nothing in the main
// loop's log to say why; it takes WiFiLock (connectedSlot()). A wait for a lock was invisible.
//
// Now each take() names its place (the calling function, by the compiler: __builtin_FUNCTION()), and:
//   - a wait longer than WAIT_NOTE_MS is logged: which lock, where it was wanted, how long, and who held it
//     (place and task);
//   - a hold longer than HOLD_NOTE_MS is logged: which lock, where, how long.
// Both are written only after the lock is given back - a log line never written while a lock is held
// (CLAUDE.md: "anything that logs must not call back into a module that may be holding a lock") - and
// limited (DiagnosticLog::recordLimited: floods become "+N like it").
// =============================================================================

class TimedLock {
public:
    explicit TimedLock(const char* name) : _name(name) {}
    void begin();
    void take(const char* site, int line);   // line: the call's - a web handler's function is just "operator()"
    void give();
    bool heldByCurrentTask() const;

private:
    const char* _name;
    void* _mutex = nullptr;                       // SemaphoreHandle_t
    std::atomic<const char*> _site{nullptr};      // where the holder took it
    std::atomic<int> _line{0};
    std::atomic<const char*> _task{nullptr};      // the holder's task
    std::atomic<int64_t> _sinceMs{0};             // when (Uptime::ms())
    // a wait noted by the current holder, written when it gives the lock back
    const char* _waitSite = nullptr;
    int _waitLine = 0;
    const char* _waitHolderSite = nullptr;
    int _waitHolderLine = 0;
    const char* _waitHolderTask = nullptr;
    int64_t _waitMs = 0;
};
