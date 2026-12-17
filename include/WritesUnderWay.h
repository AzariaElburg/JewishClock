#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// A waiting write under way (2026-12-17). Each module with a write waiting for a still screen (Restart.h
// writeBeforeRestart) clears its "waiting" flag as the write starts - a change made meanwhile marks it again -
// so "nothing waits" (/api/status writesWaiting "") also needs "nothing is being written": a reset in between
// lost the write while the flag already said done. Held from before the flag is cleared until the file is on
// flash: `WritesUnderWay::Writing writing;`. Its own header: the screen simulator builds Storage/Problems/
// ServerWaits without Restart.h's update headers.
// ─────────────────────────────────────────────────────────────────────────────
#include <atomic>

namespace WritesUnderWay {

inline std::atomic<int> g_count{0};

struct Writing {
    Writing() { g_count++; }
    ~Writing() { g_count--; }
    Writing(const Writing&) = delete;
    Writing& operator=(const Writing&) = delete;
};

// Read AFTER the modules' own flags: a write increments this before it clears its flag.
inline bool any() { return g_count.load() > 0; }

}  // namespace WritesUnderWay
