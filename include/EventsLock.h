#pragma once

// Guards every access (read or write) to the shared EventList (g_events) -
// changed from the AsyncTCP task (WebUI.cpp's event routes) while the main
// task reads it every ~second (Calendar.cpp, MessageAggregator.cpp).
//
// Call take() immediately before touching the vector and give()
// immediately after - keep the critical section to just the vector
// access itself, never anything that can block for a while (a flash write:
// that is what the save turn below is for).
namespace EventsLock {
    void begin();
    void take(const char* site = __builtin_FUNCTION(), int line = __builtin_LINE());   // site: who wants it - named in a long wait/hold's log line (TimedLock.h)
    void give();

    // RAII alternative to a manual take()/give() pair - use this instead
    // wherever the guarded code can throw (e.g. PsramAllocator's
    // std::bad_alloc on a full/fragmented PSRAM heap), so an exception
    // unwinding through still releases the lock instead of leaving it held
    // forever and deadlocking every future access from any task.
    struct Guard {
        Guard(const char* site = __builtin_FUNCTION(), int line = __builtin_LINE()) { take(site, line); }
        ~Guard() { give(); }
    };

    // The turn to CHANGE the events: g_events and its files (events.json, the recycle bin) - 2026-12-05.
    // One change at a time, in order, for its whole length (read, change a copy, write the files, swap
    // the copy in - WebUI.cpp changeEvents()). Readers never take it: the screen and the calendar wait
    // only for EventsLock, which a change holds just for the swap - not for its flash writes (up to
    // 1.3 s seen in test runs). Whoever holds the turn may READ g_events without EventsLock: nothing
    // else changes it meanwhile. Order: the turn first, then EventsLock - never the other way round
    // (checked: a take with EventsLock held is logged as the bug it is, and stops the simulator).
    struct SaveTurn {
        SaveTurn(const char* site = __builtin_FUNCTION(), int line = __builtin_LINE());
        ~SaveTurn();
    };

    // A factory reset (Storage::factoryReset(), under the turn) closes the events for good, until the
    // restart that follows it: a change waiting for the turn then saves nothing (it would write the old
    // list back over the reset's empty one).
    void closeForReset();
    bool closed();   // ask holding the turn
}
