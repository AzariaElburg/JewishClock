#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// The hourly health record (2026-12-21, the user: "record high/low/median/count/etc. water marks per hour for
// anything we might want to know for any reason ... the info could be gold if ever needed" - read off the real
// clocks one day, after they have run for a long while).
//
// What it is: about once a minute the main loop reads every registered value (free memory, storage, signal,
// stack room, light, ...) into small fixed arrays; when a clock hour ends, one row of a tab-separated table says for
// each: the lowest, the highest, the median, how many readings, the last. Counters (things that only grow: web
// requests, Wi-Fi reconnects) say how much they grew in that hour. Two numbers about timing are taken on every
// pass / every log write (min, max, an approximate median, count, average). Numbers only - never a name,
// address or setting of the family's.
//
// The file (the user, 2026-12-21: "a simple table"): its first line names the columns, tab-separated - the ONE
// place the names are made is here (the fixed columns and the timing streams in HealthRecord.cpp, the others from
// the names given to addGauge()/addCounter(), HealthSources.cpp); every later line is one hour, the values only, in
// that order, an empty cell = not available (nothing was read). Docs, scripts and tests read the names from the
// header, never keep a list. A build whose columns differ from the file's header keeps that file whole as the
// previous one (.old) - read by its own header - and starts a new one: no row is ever read as another column.
//
// Where: HEALTH_RECORD_PATH / HEALTH_RECORD_OLD_PATH (Config.h; folder FS_LOG_DIR), its own files so the
// diagnostic log is never crowded out. Together at most HEALTH_RECORD_MAX_BYTES, and nothing older than
// HEALTH_KEEP_DAYS: a daily clean-up (HEALTH_PURGE_AT_MINUTES after local midnight) rewrites a file without its old
// rows; a write that would pass the cap drops the oldest rows first (HealthRecord.cpp). Served at GET /api/debug/health
// (WebUI.cpp), carried across uploadfs by utils/sync_from_device.py, fetched on a visit by utils/parents_visit.py.
// Reading it: docs/health_record.md.
//
// How it behaves:
//  - Sampling and writing wait for a still screen (DisplayManager::goodMomentToWrite) like every write the
//    clock makes by itself; the write holds a WritesUnderWay::Writing and is registered with
//    Restart::writeBeforeRestart (main.cpp), so a restart the clock makes writes the hour in progress first, as a
//    row noted "partial". A power cut loses the hour in progress and any row still waiting (the same
//    price as the diagnostic log's waiting lines) - nothing is kept in RTC memory.
//  - No lock anywhere on the sampling path: the readers are atomics or plain reads of the main loop's own data;
//    the two timing streams are atomics (notePass() from the main loop, noteLogWrite() from any task).
//  - The hour is the clock's own (debug time offset included, as the log's timestamps); before the first time sync
//    the hours count from the start (the row's hour cell is empty). Time changing across an hour (the first sync, the
//    debug time) closes the hour at once.
//  - A value that can't be read now (no sensor, not on the simulator) is "not available": empty cells when
//    no reading came in that hour - never a made-up number.
//  - A file the clock can't read is moved aside (FileTools::setAside), a new one started; a failed write is kept and
//    tried again, said once in the log (Streak); hours lost for good are counted in the next row (hoursLost) and said.
//  - The clean-up and the cap trim are one rewrite (the file copied row by row into <file>.tmp without the dropped
//    rows, renamed over it), in slices on a still screen; appends wait while it runs, a failure leaves the file as
//    it was and is tried again (growing wait). A row's age is its own hour; a row with no hour (before the first time
//    sync) goes with the dated row before it.
// ─────────────────────────────────────────────────────────────────────────────
#include <Arduino.h>
#include <stdint.h>

namespace HealthRecord {

    // One value's reader: true and the number, or false = not available now. Numbers are whole (a unit in the
    // value's name: ...Bytes, ...Us, ...TenthsC); a number beyond 32 bits is cut to them.
    using Reader = bool (*)(int64_t& value);
    // "May I write now?" - DisplayManager::goodMomentToWrite; tests give their own.
    using StillCheck = bool (*)(int64_t waitingSinceMs);

    // A value read about once a minute: min / max / median / count / last per hour. Names: at most
    // NAME_MAX_LETTERS plain letters/digits. Call before begin() (at most MAX_GAUGES of them).
    constexpr int NAME_MAX_LETTERS = 14;
    constexpr int MAX_GAUGES   = 20;
    constexpr int MAX_COUNTERS = 20;
    void addGauge(const char* name, Reader read);
    // A total that only grows since the start: the line says how much it grew in the hour (and how many readings).
    void addCounter(const char* name, Reader read);

    // After the file system is mounted and every value is registered (main.cpp setup()): the header is made here.
    // firmware / resetReason: words for the first row of this start.
    void begin(const char* firmware, const char* resetReason);

    // The main loop's pass: samples when due, closes an hour that ended, writes what waits - all on a still screen.
    void loop();
    // The same with the moments given (jcsim's test, sim/test_health_record.py).
    void step(int64_t uptimeMs, int64_t unixNow, StillCheck still);

    // The length of the main loop's pass (main.cpp), and of a log write (DiagnosticLog.cpp, any task), in microseconds.
    void notePass(uint32_t us);
    void noteLogWrite(uint32_t us);

    // Before a restart the clock makes (Restart.h): the hour in progress closed as partial, everything waiting written
    // now (a clean-up under way is given up - the file is as it was). isWaiting: a closed hour is waiting for its write,
    // or a clean-up is due or under way (the hour in progress is not - a hard reset loses it by design).
    void writeWaiting();
    bool writeIsWaiting();
    // A factory reset: nothing more is written until the restart (its files go with the folder).
    void discardAll();

    // How much more flash the record may still take: room to grow to its cap, and for the copy a clean-up makes of a
    // file that large (2 x the cap, less what it holds) - ImageLibrary keeps that room free.
    size_t growthLeft();
    // The file's path for GET /api/debug/health, or nullptr when there is none yet. old = the previous file.
    const char* pathIfThere(bool old);
    // For tests: when (unix seconds, 0 = never) and how many times a file was rewritten since the start, and when and how
    // many times (cleanRuns, counted when one is done) the clean-up looked over the files - its moment (lastCleanRunAt: when
    // it fell due: the daily time, or the first look after a start) - with nothing to remove it writes nothing.
    int64_t  lastCleanedAt();
    uint32_t cleanRewrites();
    int64_t  lastCleanRunAt();
    uint32_t cleanRuns();

}  // namespace HealthRecord
