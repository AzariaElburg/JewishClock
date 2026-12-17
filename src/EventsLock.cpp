#include "EventsLock.h"
#include "Texts.h"

#include <atomic>
#include <cstdlib>

#include "DiagnosticLog.h"
#include "TimedLock.h"

namespace {
TimedLock s_lock("Events");        // a long wait or hold is logged, naming both sides (TimedLock.h)
TimedLock s_turn("EventSaves");    // the turn to change the events (EventsLock.h SaveTurn)
std::atomic<bool> s_begun{false};
std::atomic<bool> s_closed{false};
}

void EventsLock::begin() {
    s_lock.begin();
    s_turn.begin();
    s_begun = true;
}
void EventsLock::take(const char* site, int line) { s_lock.take(site, line); }
void EventsLock::give() { s_lock.give(); }

EventsLock::SaveTurn::SaveTurn(const char* site, int line) {
    // The order rule: a task holding EventsLock that waits for the turn, while the turn's holder waits
    // for EventsLock (its swap), would stop both for good. (heldByCurrentTask() is "true" before begin():
    // nothing to check then.)
    if (s_begun && s_lock.heldByCurrentTask()) {
        DiagnosticLog::record("Events", Texts::logBugEventsSaveTurnTakenWithEventsLockHeld, site, line);
#ifdef JC_FULL_SIM
        abort();   // the simulator's crash report names the place
#endif
    }
    s_turn.take(site, line);
}
EventsLock::SaveTurn::~SaveTurn() { s_turn.give(); }

void EventsLock::closeForReset() { s_closed = true; }
bool EventsLock::closed() { return s_closed; }
