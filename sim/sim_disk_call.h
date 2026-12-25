#pragma once
// =============================================================================
// sim_disk_call.h - marks the moments the simulated clock is INSIDE a call to the PC's disk or console
// (2026-12-19). The task watchdog (sim_clock_main.cpp) excuses a stall only by these real markers - never
// "a probe saw a hold somewhere meanwhile": a chip's flash call never takes a second, the simulator's never
// does unless Windows holds it (shadow-copy snapshots), and a genuine hang of loop() must still restart.
//
//   SimDiskCall c("fwrite", path);        // around ONLY the OS call (fopen, fwrite, fflush, filesystem calls,
//                                         // the console's write) - never around our own sleeping (Sim::espDelay)
//   SimDiskCall c(true, "rename", path);  // the same, inside the flash stand-in (under its lock): ANY thread, so a
//                                         // main loop waiting for that lock is excused while the holder's call is held
//   SimLockWait w;                        // around the main loop's wait for the flash stand-in's lock
//
// The kind and target of the outermost call are kept (fixed buffers, no allocation) as EVIDENCE: the watchdog's
// lines say what loop() was inside. They never widen what is excused.
// Header only (inline variables): sim_fs.cpp is built into jcsim and the test programs too, where
// t_simMainLoop is never set and the main-loop marks stay off.
// =============================================================================
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>

inline long long simDiskNowMs() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
inline thread_local bool t_simMainLoop = false;   // set by runClock() on the thread running setup()/loop()
inline thread_local int t_simDiskDepth = 0;       // nested guards on this thread: only the outermost marks
inline std::atomic<long long> g_loopDiskCallSince{0};     // the main loop is inside an OS call since (steady ms), 0 = no
inline std::atomic<long long> g_fsDiskCallSince{0};       // some thread is inside a flash stand-in OS call since, 0 = no
inline std::atomic<long long> g_loopWaitsForFsSince{0};   // the main loop waits for the flash stand-in's lock since, 0 = no
inline char g_loopDiskCallWhat[112] = "";                 // what the main loop's outermost call is (evidence, read by the watchdog)
inline char g_fsDiskCallWhat[112] = "";                   // what the flash stand-in's outermost call is
// Faults for a test, from the control port (sim_clock_main.cpp) - they stand in for Windows holding a call:
inline std::atomic<long long> g_holdNextDiskCallMs{0};    // the main loop's next OS call sleeps this long INSIDE its mark
inline std::atomic<long long> g_holdNextFsCallElsewhereMs{0};   // the next flash stand-in OS call of another thread: the same
inline std::atomic<long long> g_holdProbeMs{0};           // the freeze probe's next write sleeps this long (it is under way)

inline void simDiskSetWhat(char* dest, const char* kind, const char* target) {
    snprintf(dest, 112, "%s%s%s", kind, target && *target ? " " : "", target ? target : "");
}

// Evidence for the loop's freeze recognition (set by sim_clock_main.cpp): a call of ANY thread that took
// SIM_HELD_CALL_MS or more is said right after it returns, in the probe's own line format. Excuses nothing.
inline thread_local int t_simAnyDepth = 0;
inline void (*g_simHeldCallReport)(long long ms, const char* what) = nullptr;
static const long long SIM_HELD_CALL_MS = 1000;   // the same as the watchdog's SIM_WRITE_HELD_MS (sim_clock_main.cpp)

struct SimDiskCall {
    bool outerMain = false, outerFs = false, outerAny = false;
    long long startMs = 0;
    char what[112];
    SimDiskCall(bool inFlashStandIn, const char* kind, const char* target = "") {
        simDiskSetWhat(what, kind, target);
        if (t_simAnyDepth++ == 0) { outerAny = true; startMs = simDiskNowMs(); }
        long long hold = 0;
        if (t_simMainLoop) {
            if (t_simDiskDepth++ == 0) { outerMain = true; simDiskSetWhat(g_loopDiskCallWhat, kind, target); g_loopDiskCallSince = simDiskNowMs(); }
            if (outerMain) hold = g_holdNextDiskCallMs.exchange(0);
        }
        if (inFlashStandIn) {
            // the flash stand-in's lock makes it one call at a time; a nested one finds it set and keeps the outer's start
            long long zero = 0;
            if (g_fsDiskCallSince.compare_exchange_strong(zero, simDiskNowMs())) { outerFs = true; simDiskSetWhat(g_fsDiskCallWhat, kind, target); }
            if (!t_simMainLoop && outerFs) hold = g_holdNextFsCallElsewhereMs.exchange(0);
        }
        if (hold) std::this_thread::sleep_for(std::chrono::milliseconds(hold));
    }
    explicit SimDiskCall(const char* kind, const char* target = "") : SimDiskCall(false, kind, target) {}
    ~SimDiskCall() {
        if (outerFs) g_fsDiskCallSince = 0;
        if (t_simMainLoop && --t_simDiskDepth == 0 && outerMain) g_loopDiskCallSince = 0;
        t_simAnyDepth--;
        if (outerAny && g_simHeldCallReport) {
            const long long took = simDiskNowMs() - startMs;
            if (took >= SIM_HELD_CALL_MS) g_simHeldCallReport(took, what);   // after the call returned: a console write's line would queue behind it
        }
    }
    SimDiskCall(const SimDiskCall&) = delete;
    SimDiskCall& operator=(const SimDiskCall&) = delete;
};

struct SimLockWait {
    bool on = false;
    SimLockWait() { if (t_simMainLoop) { on = true; g_loopWaitsForFsSince = simDiskNowMs(); } }
    ~SimLockWait() { if (on) g_loopWaitsForFsSince = 0; }
    SimLockWait(const SimLockWait&) = delete;
    SimLockWait& operator=(const SimLockWait&) = delete;
};
