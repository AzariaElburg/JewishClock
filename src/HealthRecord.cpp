// =============================================================================
// HealthRecord.cpp - the hourly health record. What it is, what it promises: include/HealthRecord.h.
// The file's columns: the first line of the file itself (built here from the fixed columns, the registered values'
// names and the two timing streams); how to read it: docs/health_record.md.
// Compiled into the clock and both simulators; the values it reads are registered by the code that can read
// them (src/HealthSources.cpp for the clock, sim/sim_main.cpp's test feed for jcsim).
// =============================================================================
#include "HealthRecord.h"
#include "Config.h"
#include "DebugTime.h"
#include "DiagnosticLog.h"
#include "Display.h"
#include "FileTools.h"
#include "StringTools.h"
#include "Texts.h"
#include "Tunables.h"
#include "Uptime.h"
#include "WritesUnderWay.h"

#include <LittleFS.h>
#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cstdarg>
#include <cstdlib>
#include <cstring>
#include <ctime>

// === TUNABLES ===  (rule: see Config.h header)
// A value is read this often (when the screen is still - at most FLASH_WRITE_MAX_WAIT_MS late), the first time this long after the start.
static const int64_t HEALTH_SAMPLE_INTERVAL_MS = 60 * 1000;
static const int64_t HEALTH_FIRST_SAMPLE_MS    = 20 * 1000;
TUNABLE_SHARED(HEALTH_SAMPLE_INTERVAL_MS)
TUNABLE_SHARED(HEALTH_FIRST_SAMPLE_MS)
// How long the record is kept (the user, 2026-12-21: "only the last month"): a row older than this many days is
// dropped by the daily clean-up. Judged by the row's own hour, never by a file's date.
static const int HEALTH_KEEP_DAYS = 30;
TUNABLE_SHARED(HEALTH_KEEP_DAYS)
// The daily clean-up's moment: minutes after local midnight (the user: "not at midnight, so as not to coincide with
// anything"). The rule that chose it - docs/health_record.md: at least 20 minutes after the latest end of the night's
// update window (OnlineUpdate.cpp AUTO_INSTALL_*, 03:20-04:00), minute of the hour 23-37 but not 30 (the hourly row
// itself is written at hh:00; nothing else the clock does runs at a fixed local time but the day change at 00:00).
static const int HEALTH_PURGE_AT_MINUTES = 4 * 60 + 23;
TUNABLE_SHARED(HEALTH_PURGE_AT_MINUTES)
// The most both files together may take (the hard backstop: size is bounded by age AND by bytes). A row is a line of
// tab-separated numbers, ~485 bytes with every value there (docs/health_record.md): 30 days = ~340 KB. When an append
// would pass it, the oldest rows are dropped at once, down to HEALTH_TRIM_SLACK_BYTES under it. The rewrite needs room for
// a copy (growthLeft() makes ImageLibrary keep it free) - docs/limits.md.
static const size_t HEALTH_RECORD_MAX_BYTES = 400 * 1024;
static const size_t HEALTH_TRIM_SLACK_BYTES = 16 * 1024;
static const size_t HEALTH_ROW_TYPICAL_MAX_BYTES = 520;   // the longest row of a normal hour on the clock: every one of its values present and wide
TUNABLE_SHARED(HEALTH_RECORD_MAX_BYTES)
TUNABLE_SHARED(HEALTH_ROW_TYPICAL_MAX_BYTES)
// One row at most, the header at most, the closed hours waiting for their write, and what a failed write waits.
static const size_t  HEALTH_LINE_MAX_BYTES        = 2560;
static const size_t  HEALTH_HEADER_MAX_BYTES      = 4096;
static const int     HEALTH_PENDING_LINES_MAX     = 2;
static const int64_t HEALTH_WRITE_RETRY_FIRST_MS  = 30 * 1000;
static const int64_t HEALTH_WRITE_RETRY_MAX_MS    = 15 * 60 * 1000;
// A failed write or clean-up stays "waiting" (/api/status writesWaiting) until its next try: a test that waits for nothing to
// wait asks for this gap (the first one; each failure doubles it up to the MAX).
TUNABLE_SHARED(HEALTH_WRITE_RETRY_FIRST_MS)
// A file's end is checked when it is opened at the start: this many bytes must be plain text.
static const size_t  HEALTH_TAIL_CHECK_BYTES      = 1024;
// A clean-up copies this much of the file in one main-loop pass (on a still screen) - a flash write pauses the screen, so a
// rewrite goes in slices like any write the clock makes by itself; and reads this much at a time.
static const size_t  HEALTH_REWRITE_SLICE_BYTES   = 16 * 1024;
static const size_t  HEALTH_REWRITE_CHUNK_BYTES   = 512;
// A row's hour is its start's whole hours since 1970. An hour opened at most this many seconds after its start counts as a whole one.
static const int64_t HEALTH_WHOLE_HOUR_SLACK_S    = 5;
// The readings an hour can hold: one a sample interval, and a few more for a late pass catching up.
static const int HEALTH_SAMPLES_MAX = (int)(3600 * 1000 / HEALTH_SAMPLE_INTERVAL_MS) + 4;
static_assert(HEALTH_SAMPLE_INTERVAL_MS >= 1000 && HEALTH_SAMPLES_MAX <= 128, "an hour's readings are kept in small fixed arrays");
// The two timing streams count into these steps (microseconds, each bound included in the step below it); the
// median they report is the upper bound of the step it falls in (never above the highest value seen).
static const uint32_t HEALTH_STEP_BOUNDS_US[] = { 1000, 2000, 5000, 10000, 20000, 50000, 100000, 200000 };
static const int HEALTH_STEPS = (int)(sizeof HEALTH_STEP_BOUNDS_US / sizeof HEALTH_STEP_BOUNDS_US[0]) + 1;
// The room: the month of normal rows (and the header) fits the cap with the trim's slack; a row is far below the cap.
static_assert(HEALTH_LINE_MAX_BYTES * 16 < HEALTH_RECORD_MAX_BYTES && HEALTH_PENDING_LINES_MAX >= 1, "health record sizes out of proportion");
static_assert((size_t)HEALTH_KEEP_DAYS * 24 * HEALTH_ROW_TYPICAL_MAX_BYTES + HEALTH_HEADER_MAX_BYTES + HEALTH_TRIM_SLACK_BYTES <= HEALTH_RECORD_MAX_BYTES,
              "the month of normal rows must fit under the cap");
static_assert(HEALTH_ROW_TYPICAL_MAX_BYTES <= HEALTH_LINE_MAX_BYTES && HEALTH_REWRITE_CHUNK_BYTES <= HEALTH_REWRITE_SLICE_BYTES, "health record sizes out of proportion");
static_assert(HEALTH_KEEP_DAYS >= 1 && HEALTH_PURGE_AT_MINUTES > 0 && HEALTH_PURGE_AT_MINUTES < 24 * 60, "the clean-up's moment is inside a day, and not at midnight");

namespace {

// The fixed columns, then each gauge's five, each counter's one, each stream's five. The words are the header's;
// a column of a registered value is "<name>.<suffix>".
const char* const FIXED_COLUMNS = "unixHour\tspanSeconds\tuptimeSeconds\tnote\thoursLost\tfirmware\tresetReason";
const char* const GAUGE_SUFFIXES[] = { "min", "max", "median", "count", "last" };
const char* const STREAM_SUFFIXES[] = { "min", "max", "median", "count", "average" };
const char* const STREAM_NAMES[] = { "passUs", "logWriteUs" };
const char* const NOTE_PARTIAL = "partial";
const char* const NOTE_CUT = "cut";

// ── The timing streams: lock-free, any task may note ──────────────────────────
struct Stream {
    std::atomic<uint32_t> count{0}, minUs{UINT32_MAX}, maxUs{0};
    std::atomic<uint64_t> sumUs{0};
    std::atomic<uint32_t> step[HEALTH_STEPS];
    Stream() { for (auto& s : step) s = 0; }
    void note(uint32_t us) {
        count++;
        sumUs += us;
        int i = 0;
        while (i < HEALTH_STEPS - 1 && us > HEALTH_STEP_BOUNDS_US[i]) i++;
        step[i]++;
        uint32_t m = minUs.load();
        while (us < m && !minUs.compare_exchange_weak(m, us)) {}
        m = maxUs.load();
        while (us > m && !maxUs.compare_exchange_weak(m, us)) {}
    }
};
struct StreamHour { uint32_t count = 0, minUs = 0, maxUs = 0, medianUs = 0; uint64_t sumUs = 0; };
// The hour's numbers, the stream starting again (a note landing between the exchanges counts in the next hour).
StreamHour takeStream(Stream& s) {
    StreamHour h;
    h.count = s.count.exchange(0);
    h.sumUs = s.sumUs.exchange(0);
    h.minUs = s.minUs.exchange(UINT32_MAX);
    h.maxUs = s.maxUs.exchange(0);
    uint32_t in[HEALTH_STEPS], total = 0;
    for (int i = 0; i < HEALTH_STEPS; i++) { in[i] = s.step[i].exchange(0); total += in[i]; }
    if (!h.count || !total) { h = StreamHour(); return h; }
    uint32_t want = (total - 1) / 2 + 1, seen = 0;   // the lower median's place, counted from 1
    int at = HEALTH_STEPS - 1;
    for (int i = 0; i < HEALTH_STEPS; i++) { seen += in[i]; if (seen >= want) { at = i; break; } }
    h.medianUs = at < HEALTH_STEPS - 1 ? HEALTH_STEP_BOUNDS_US[at] : h.maxUs;
    if (h.medianUs > h.maxUs) h.medianUs = h.maxUs;
    if (h.medianUs < h.minUs) h.medianUs = h.minUs;
    return h;
}
Stream s_pass, s_logWrite;

// ── The values ────────────────────────────────────────────────────────────────
struct Gauge   { char name[HealthRecord::NAME_MAX_LETTERS + 1]; HealthRecord::Reader read; int n; int32_t last; };
struct Counter { char name[HealthRecord::NAME_MAX_LETTERS + 1]; HealthRecord::Reader read; int64_t base, last; int n; };
Gauge   s_gauges[HealthRecord::MAX_GAUGES];
Counter s_counters[HealthRecord::MAX_COUNTERS];
int     s_gaugeCount = 0, s_counterCount = 0;
int32_t s_samples[HealthRecord::MAX_GAUGES][HEALTH_SAMPLES_MAX];   // this hour's readings (the one place they live)
char    s_header[HEALTH_HEADER_MAX_BYTES];                          // the file's first line, built at begin()
size_t  s_headerLen = 0;

// ── The hour in progress, and the closed ones waiting for their write (the main loop only, but for the count) ──
bool    s_begun = false, s_closedForGood = false;
bool    s_open = false, s_hourWhole = false;
int64_t s_hourKey = 0, s_hourStartUptimeMs = 0, s_hourStartUnix = 0;
int64_t s_nextSampleMs = 0, s_dueSinceMs = 0;
char    s_pending[HEALTH_PENDING_LINES_MAX][HEALTH_LINE_MAX_BYTES];
size_t  s_pendingLen[HEALTH_PENDING_LINES_MAX];
std::atomic<int> s_pendingCount{0};
int64_t s_waitSinceMs = 0, s_retryAtMs = 0, s_retryWaitMs = HEALTH_WRITE_RETRY_FIRST_MS;
uint32_t s_hoursLostNotInLine = 0, s_hoursLostNotSaid = 0;
size_t  s_fileBytes = 0;          // the current file's size, kept here (known at the start, grows with each write)
size_t  s_oldBytes = 0;           // the previous file's
bool    s_needNewline = false;    // the file ends in a cut line: the next write starts on a new one
char    s_firmware[40] = "", s_reason[24] = "";   // the first row of this start says them; "" afterwards
DiagnosticLog::Streak s_writeStreak, s_cleanStreak;
bool    s_rotateSaid = false;
int64_t s_unixNow = 0;            // the last moment step() was given (0 = no time yet)

// ── The clean-up: its schedule, and the one rewrite that does the work (one at a time, the main loop only) ──
std::atomic<bool> s_cleanDue{false};      // a clean-up is due and not done: counts as "waiting"
bool    s_startChecked = false;           // the first look at the files after the time is known, done
int32_t s_cleanDoneKey = 0;               // the local day (year*400 + day of year) whose clean-up ran
int64_t s_cleanRetryAtMs = 0, s_cleanRetryWaitMs = HEALTH_WRITE_RETRY_FIRST_MS, s_rwWaitSinceMs = 0, s_cleanWaitSinceMs = 0;
int     s_cleanStep = 0;                  // 0: the current file next, 1: the previous one, 2: done
int64_t s_lastCleanUnix = 0, s_lastCleanRunUnix = 0;
uint32_t s_cleanRewrites = 0, s_cleanRuns = 0;

struct Rewrite {
    bool    active = false, isCur = false, forCap = false;
    char    path[40] = "", tmp[48] = "";
    File    src, dst;
    char*   line = nullptr;                 // one row being put together (heap, only while a rewrite is under way)
    size_t  lineLen = 0;
    bool    lineTooLong = false, firstLine = true, sawDated = false, prevKept = true;
    int64_t cutoffHour = 0;                 // rows of an earlier hour are dropped
    size_t  dropBytes = 0, dropped = 0, kept = 0, keptRows = 0, srcBytes = 0, srcSize = 0;
} s_rw;

void plainCopy(char* to, size_t cap, const char* from) {   // only letters, digits and . _ - : a word in a table cell, no escapes needed
    size_t n = 0;
    for (const char* p = from ? from : ""; *p && n + 1 < cap; p++)
        if (StringTools::asciiAlnum(*p) || *p == '.' || *p == '_' || *p == '-') to[n++] = *p;
    to[n] = '\0';
}

int32_t clamp32(int64_t v) { return v > INT32_MAX ? INT32_MAX : v < INT32_MIN ? INT32_MIN : (int32_t)v; }

// ── A row, or the header, written with a cap ──────────────────────────────────
struct Out {
    char*  buf;
    size_t cap, len = 0;
    bool   cut = false;
    Out(char* b, size_t c) : buf(b), cap(c) {}
    void put(const char* fmt, ...) __attribute__((format(printf, 2, 3)));
};
void Out::put(const char* fmt, ...) {
    if (cut) return;
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf + len, cap - len, fmt, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= cap - len) { cut = true; return; }
    len += (size_t)n;
}

void buildHeader() {
    Out o(s_header, sizeof s_header);
    o.put("%s", FIXED_COLUMNS);
    for (int i = 0; i < s_gaugeCount; i++)
        for (const char* s : GAUGE_SUFFIXES) o.put("\t%s.%s", s_gauges[i].name, s);
    for (int i = 0; i < s_counterCount; i++) o.put("\t%s", s_counters[i].name);
    for (const char* n : STREAM_NAMES)
        for (const char* s : STREAM_SUFFIXES) o.put("\t%s.%s", n, s);
    s_headerLen = o.cut ? 0 : o.len;
    if (o.cut) s_header[0] = '\0';
}

void putStream(Out& o, const StreamHour& h) {
    if (!h.count) { o.put("\t\t\t\t\t"); return; }
    o.put("\t%lu\t%lu\t%lu\t%lu\t%lu", (unsigned long)h.minUs, (unsigned long)h.maxUs, (unsigned long)h.medianUs, (unsigned long)h.count,
          (unsigned long)(h.sumUs / h.count));
}

// The row of the hour that ends now: the fixed columns, then each gauge's min / max / lower median / count / last, each
// counter's growth in the hour, each timing stream's min / max / (approximate) median / count / average - in the header's
// order. A value with nothing read that hour is empty cells. A row that doesn't fit is made again as its fixed
// columns alone, noted "cut" (the BUG is logged by the caller). The row ends in a newline; 0 = it did not fit.
size_t formatRow(char* buf, size_t cap, int64_t nowMs, bool partial, bool full, bool wholeEnd, const StreamHour& pass, const StreamHour& logWrite) {
    Out o(buf, cap);
    if (s_hourKey >= 0) o.put("%lld", (long long)s_hourKey);   // no time yet: an empty cell
    const bool startOfStart = s_firmware[0] || s_reason[0];
    // spanSeconds: whole hours say their length only when it is not one (a start's first hour, a restart, a time jump)
    const bool showSpan = !(wholeEnd && s_hourWhole && !partial && !startOfStart);
    if (showSpan) o.put("\t%lld\t%lld", (long long)((nowMs - s_hourStartUptimeMs) / 1000), (long long)(nowMs / 1000));
    else o.put("\t\t");
    o.put("\t%s", !full ? NOTE_CUT : partial ? NOTE_PARTIAL : "");
    if (s_hoursLostNotInLine) o.put("\t%u", (unsigned)s_hoursLostNotInLine); else o.put("\t");
    o.put("\t%s\t%s", s_firmware, s_reason);
    if (!full) { o.put("\n"); return o.cut ? 0 : o.len; }
    for (int i = 0; i < s_gaugeCount; i++) {
        const Gauge& g = s_gauges[i];
        if (!g.n) { o.put("\t\t\t\t\t"); continue; }
        int32_t sorted[HEALTH_SAMPLES_MAX];
        memcpy(sorted, s_samples[i], sizeof(int32_t) * (size_t)g.n);
        std::sort(sorted, sorted + g.n);
        o.put("\t%ld\t%ld\t%ld\t%d\t%ld", (long)sorted[0], (long)sorted[g.n - 1], (long)sorted[(g.n - 1) / 2], g.n, (long)g.last);   // the lower median
    }
    for (int i = 0; i < s_counterCount; i++) {
        const Counter& c = s_counters[i];
        if (!c.n) { o.put("\t"); continue; }
        int64_t grew = c.last >= c.base ? c.last - c.base : c.last;   // a total that started over: what it counted since
        o.put("\t%lld", (long long)grew);
    }
    putStream(o, pass);
    putStream(o, logWrite);
    o.put("\n");
    return o.cut ? 0 : o.len;
}

// ── Reading a row's hour (the clean-up judges a row by it, nothing else) ─────────────────────────────────────────
// A table row starts with its hour (digits) or, with no time yet, a tab; a row of an older build's JSON lines starts "{"t":<unix seconds>".
// 0 = no hour (the unsynced start, or not a row).
int64_t rowHour(const char* line, size_t len) {
    if (len >= 5 && line[0] == '{' && !strncmp(line, "{\"t\":", 5)) return (int64_t)strtoll(line + 5, nullptr, 10) / 3600;
    if (len && StringTools::asciiDigit(line[0])) return (int64_t)strtoll(line, nullptr, 10);
    return 0;
}
bool isRow(const char* line, size_t len) { return len && (line[0] == '{' || line[0] == '\t' || StringTools::asciiDigit(line[0])); }
bool isHeader(const char* line, size_t len) { return len && StringTools::asciiAlpha(line[0]) && memchr(line, '\t', len) != nullptr; }

int64_t cutoffHourNow() { return s_unixNow > 0 ? s_unixNow / 3600 - (int64_t)HEALTH_KEEP_DAYS * 24 : 0; }

// ── Reading ───────────────────────────────────────────────────────────────────
void readCounters() {
    for (int i = 0; i < s_counterCount; i++) {
        int64_t v;
        if (s_counters[i].read(v)) { s_counters[i].last = v; s_counters[i].n++; }
    }
}

void takeSample() {
    for (int i = 0; i < s_gaugeCount; i++) {
        int64_t v;
        if (s_gauges[i].n < HEALTH_SAMPLES_MAX && s_gauges[i].read(v)) {
            s_samples[i][s_gauges[i].n++] = clamp32(v);
            s_gauges[i].last = clamp32(v);
        }
    }
    readCounters();
}

void openHour(int64_t key, int64_t nowMs, int64_t unixNow, bool atBoundary) {
    s_open = true;
    s_hourKey = key;
    s_hourStartUptimeMs = nowMs;
    s_hourStartUnix = key >= 0 ? key * 3600 : unixNow;
    s_hourWhole = key >= 0 && atBoundary && unixNow - key * 3600 <= HEALTH_WHOLE_HOUR_SLACK_S;
    for (int i = 0; i < s_gaugeCount; i++) s_gauges[i].n = 0;
    for (int i = 0; i < s_counterCount; i++) { s_counters[i].base = s_counters[i].last; s_counters[i].n = 0; }
}

// The hour that ends: its row (when it holds anything) joins those waiting for a still screen.
void closeHour(int64_t nowMs, bool partial, bool wholeEnd) {
    if (!s_open) return;
    s_open = false;
    readCounters();   // the growth up to now (cheap: no storage touched)
    const StreamHour pass = takeStream(s_pass), logWrite = takeStream(s_logWrite);
    bool any = pass.count || logWrite.count;
    for (int i = 0; i < s_gaugeCount && !any; i++) any = s_gauges[i].n > 0;
    for (int i = 0; i < s_counterCount && !any; i++) any = s_counters[i].n > 0;
    if (!any || s_closedForGood) return;
    int slot = s_pendingCount.load();
    if (slot >= HEALTH_PENDING_LINES_MAX) {   // none could be written meanwhile: the oldest is given up
        memmove(s_pending[0], s_pending[1], HEALTH_LINE_MAX_BYTES * (size_t)(HEALTH_PENDING_LINES_MAX - 1));
        for (int i = 0; i + 1 < HEALTH_PENDING_LINES_MAX; i++) s_pendingLen[i] = s_pendingLen[i + 1];
        s_pendingCount--;
        slot = s_pendingCount.load();
        s_hoursLostNotInLine++;
        s_hoursLostNotSaid++;
    }
    size_t n = formatRow(s_pending[slot], HEALTH_LINE_MAX_BYTES, nowMs, partial, true, wholeEnd, pass, logWrite);
    if (!n) {
        DiagnosticLog::record("Health", Texts::logHealthRecordLineCut, (unsigned)HEALTH_LINE_MAX_BYTES);
        n = formatRow(s_pending[slot], HEALTH_LINE_MAX_BYTES, nowMs, partial, false, wholeEnd, pass, logWrite);
    }
    if (!n) return;   // not even the fixed columns fit: not possible with these sizes
    if (n > HEALTH_ROW_TYPICAL_MAX_BYTES) DiagnosticLog::recordOnce("health-row-longer", "Health", Texts::logHealthRecordRowLonger, (unsigned)n, (unsigned)HEALTH_ROW_TYPICAL_MAX_BYTES, HEALTH_KEEP_DAYS);
    s_pendingLen[slot] = n;
    s_hoursLostNotInLine = 0;
    s_firmware[0] = s_reason[0] = '\0';   // said in the first row of this start only
    s_pendingCount++;
}

// ── The files ─────────────────────────────────────────────────────────────────
size_t sizeOf(const char* path) {
    File f = LittleFS.open(path, "r");
    if (!f) return 0;
    const size_t n = f.isDirectory() ? 0 : f.size();
    f.close();
    return n;
}

void setAsideNow(const char* reason) {
    if (FileTools::setAside(HEALTH_RECORD_PATH, reason).length() == 0) {
        s_closedForGood = true;   // not moved, so never written over: nothing is written until the next start
        DiagnosticLog::record("Health", Texts::logHealthRecordNotWrittenThisStart, HEALTH_RECORD_PATH);
    }
    s_fileBytes = 0;
    s_needNewline = false;
}

// The file's end must be plain text (what this code writes); anything else - or a file that can't be read at all -
// is kept aside and a new one starts. Only the end is read: the whole file is up to HEALTH_RECORD_MAX_BYTES.
void checkFile() {
    s_fileBytes = 0;
    s_needNewline = false;
    if (!LittleFS.exists(HEALTH_RECORD_PATH)) return;
    File f = LittleFS.open(HEALTH_RECORD_PATH, "r");
    if (!f || f.isDirectory()) { if (f) f.close(); setAsideNow(Texts::logOpeningTheFile); return; }
    const size_t size = f.size();
    const size_t want = size < HEALTH_TAIL_CHECK_BYTES ? size : HEALTH_TAIL_CHECK_BYTES;
    uint8_t tail[HEALTH_TAIL_CHECK_BYTES];
    size_t got = 0;
    if (want && f.seek((uint32_t)(size - want))) got = f.read(tail, want);
    f.close();
    char why[96] = "";
    if (got != want) snprintf(why, sizeof why, Texts::logHealthRecordFileCouldNotBeRead, (unsigned)got, (unsigned)want);
    for (size_t i = 0; i < got && !why[0]; i++)
        if (tail[i] != '\n' && tail[i] != '\r' && tail[i] != '\t' && (tail[i] < 32 || tail[i] > 126)) snprintf(why, sizeof why, Texts::logHealthRecordFileNotItsOwnText, (unsigned)(size - got + i), (unsigned)want);
    if (why[0]) { setAsideNow(why); return; }
    s_fileBytes = size;
    s_needNewline = size > 0 && tail[got - 1] != '\n';
}

// The file's first line is this build's header? (A file of other columns - an earlier build's - is not read as this one's.)
bool headerMatches() {
    File f = LittleFS.open(HEALTH_RECORD_PATH, "r");
    if (!f) return false;
    uint8_t b[64];
    size_t pos = 0;
    bool same = false, decided = false;
    while (!decided) {
        const size_t got = f.read(b, std::min(sizeof b, s_headerLen + 1 - pos));
        if (!got) break;   // the file ended inside the header
        for (size_t i = 0; i < got && !decided; i++) {
            if (pos == s_headerLen) { same = b[i] == '\n'; decided = true; }
            else if (b[i] != (uint8_t)s_header[pos]) decided = true;
            else pos++;
        }
    }
    f.close();
    return same;
}

// The current file becomes the previous one (replacing it). False: it stays (the next write tries again).
bool rotate() {
    char why[48] = "";
    bool ok = true;
    if (LittleFS.exists(HEALTH_RECORD_OLD_PATH) && !FileTools::remove(HEALTH_RECORD_OLD_PATH)) { snprintf(why, sizeof why, "remove, errno %d", errno); ok = false; }
    else if (!FileTools::rename(HEALTH_RECORD_PATH, HEALTH_RECORD_OLD_PATH)) { snprintf(why, sizeof why, "rename, errno %d", errno); ok = false; }
    if (!ok) {
        if (!s_rotateSaid) { s_rotateSaid = true; DiagnosticLog::record("Health", Texts::logHealthRecordNewFileNotStarted, why); }
        return false;
    }
    s_oldBytes = s_fileBytes;
    s_fileBytes = 0;
    s_needNewline = false;
    s_rotateSaid = false;
    return true;
}

// ── The rewrite: the file copied row by row into <file>.tmp without the rows that are too old (and, for the size
//    cap, the oldest dropBytes), then renamed over it. In slices, each on a still screen. Never the old file touched
//    until the copy is whole; any failure leaves it as it was. ──────────────────────────────────────────────────────
void rwEnd() {
    if (s_rw.src) s_rw.src.close();
    if (s_rw.dst) s_rw.dst.close();
    free(s_rw.line);
    s_rw.line = nullptr;
    s_rw.active = false;
}

// A rewrite given up (a restart, a failure): the copy removed, the file as it was.
void rwAbort() {
    if (!s_rw.active) return;
    char tmp[sizeof s_rw.tmp];
    snprintf(tmp, sizeof tmp, "%s", s_rw.tmp);
    rwEnd();
    FileTools::removeOrSay(tmp, Texts::logHealthRecordCleanCopyPurpose);
}

void rwFailed(const char* what) {
    char detail[96];
    snprintf(detail, sizeof detail, Texts::logOperationFailedErrorAndFlashFree, what, errno, (unsigned)FileTools::freeBytes());
    s_cleanStreak.fail("Health", Texts::logHealthRecordCleanStreakName, detail);
    rwAbort();
    s_cleanRetryAtMs = Uptime::ms() + s_cleanRetryWaitMs;
    s_retryAtMs = std::max(s_retryAtMs, s_cleanRetryAtMs);   // a row waiting for room tries again then, not on every pass
    s_cleanRetryWaitMs = std::min(s_cleanRetryWaitMs * 2, HEALTH_WRITE_RETRY_MAX_MS);
}

bool rwStart(const char* path, bool isCur, int64_t cutoffHour, size_t dropBytes, bool forCap) {
    s_rw = Rewrite();
    snprintf(s_rw.path, sizeof s_rw.path, "%s", path);
    snprintf(s_rw.tmp, sizeof s_rw.tmp, "%s.tmp", path);
    s_rw.isCur = isCur;
    s_rw.forCap = forCap;
    s_rw.cutoffHour = cutoffHour;
    s_rw.dropBytes = dropBytes;
    s_rw.active = true;
    s_rw.line = (char*)malloc(HEALTH_LINE_MAX_BYTES + 2);
    if (!s_rw.line) { errno = ENOMEM; rwFailed(Texts::logHealthRecordCleanStepMemory); return false; }
    FileTools::removeOrSay(s_rw.tmp, Texts::logHealthRecordCleanCopyPurpose);
    s_rw.src = LittleFS.open(path, "r");
    if (!s_rw.src || s_rw.src.isDirectory()) { rwFailed(Texts::logOpeningTheFile); return false; }
    s_rw.srcSize = s_rw.src.size();
    s_rw.dst = LittleFS.open(s_rw.tmp, "w");
    if (!s_rw.dst) { rwFailed(Texts::logOpeningTheFile); return false; }
    return true;
}

// One row of the source: kept or dropped. False: the copy could not be written.
bool rwRow(const char* line, size_t len) {
    if (s_rw.firstLine) {
        s_rw.firstLine = false;
        if (isHeader(line, len)) {   // the header always stays
            if (s_rw.dst.write((const uint8_t*)line, len) != len || s_rw.dst.write((const uint8_t*)"\n", 1) != 1) return false;
            s_rw.kept += len + 1;
            return true;
        }
    }
    if (!isRow(line, len)) { s_rw.dropped += len + 1; return true; }   // not a row of ours: dropped
    const int64_t hour = rowHour(line, len);
    bool keep;
    if (s_rw.dropped < s_rw.dropBytes) keep = false;   // the size cap: the oldest rows go first, whatever their age
    else if (hour > 0) { keep = hour >= s_rw.cutoffHour; s_rw.sawDated = true; }
    else keep = s_rw.sawDated ? s_rw.prevKept : true;   // a row with no hour (before the first time sync) goes with the dated row before it
    if (hour > 0 || s_rw.dropped < s_rw.dropBytes) s_rw.prevKept = keep;
    if (!keep) { s_rw.dropped += len + 1; return true; }
    if (s_rw.dst.write((const uint8_t*)line, len) != len || s_rw.dst.write((const uint8_t*)"\n", 1) != 1) return false;
    s_rw.kept += len + 1;
    s_rw.keptRows++;
    return true;
}

void rwFinish() {
    const size_t before = s_rw.srcSize, kept = s_rw.kept, rows = s_rw.keptRows;
    const bool isCur = s_rw.isCur, forCap = s_rw.forCap;
    char path[sizeof s_rw.path], tmp[sizeof s_rw.tmp];
    snprintf(path, sizeof path, "%s", s_rw.path);
    snprintf(tmp, sizeof tmp, "%s", s_rw.tmp);
    rwEnd();
    if (sizeOf(tmp) != kept) {   // every byte must be in the copy (a full flash takes part of a write and says so only here)
        errno = errno ? errno : ENOSPC;
        rwFailed(Texts::logHealthRecordCleanStepWritingCopy);
        FileTools::removeOrSay(tmp, Texts::logHealthRecordCleanCopyPurpose);
        return;
    }
    if (!isCur && !rows) {   // the previous file with no row left: gone
        FileTools::removeOrSay(tmp, Texts::logHealthRecordCleanCopyPurpose);
        if (!FileTools::remove(path)) { rwFailed(Texts::logHealthRecordCleanStepRemovingEmptied); return; }
        s_oldBytes = 0;
    } else {
        if (!FileTools::rename(tmp, path)) { rwFailed(Texts::logHealthRecordCleanStepRenamingCopy); FileTools::removeOrSay(tmp, Texts::logHealthRecordCleanCopyPurpose); return; }
        (isCur ? s_fileBytes : s_oldBytes) = kept;
        if (isCur) s_needNewline = false;
    }
    s_cleanStreak.ok("Health", Texts::logHealthRecordCleanStreakName);
    s_cleanRetryWaitMs = HEALTH_WRITE_RETRY_FIRST_MS;
    s_cleanRewrites++;
    s_lastCleanUnix = s_unixNow;
    if (forCap) DiagnosticLog::record("Health", Texts::logHealthRecordTrimmedToCap, path, (unsigned)before, (unsigned)kept);
    else { DiagnosticLog::record("Health", Texts::logHealthRecordCleaned, path, HEALTH_KEEP_DAYS, (unsigned)before, (unsigned)kept); s_cleanStep++; }
}

// One slice of the copy: up to HEALTH_REWRITE_SLICE_BYTES of the source, row by row.
void rwSlice() {
    WritesUnderWay::Writing writing;
    uint8_t chunk[HEALTH_REWRITE_CHUNK_BYTES];
    size_t doneNow = 0;
    while (doneNow < HEALTH_REWRITE_SLICE_BYTES) {
        const size_t got = s_rw.src.read(chunk, sizeof chunk);
        if (!got) { rwFinish(); return; }   // the source's end (a last row with no newline was cut: dropped)
        doneNow += got;
        s_rw.srcBytes += got;
        for (size_t i = 0; i < got; i++) {
            const char c = (char)chunk[i];
            if (c == '\n') {
                if (!s_rw.lineTooLong && s_rw.lineLen && s_rw.line[s_rw.lineLen - 1] == '\r') s_rw.lineLen--;
                const bool ok = s_rw.lineTooLong ? (s_rw.dropped += s_rw.lineLen + 1, true) : rwRow(s_rw.line, s_rw.lineLen);
                s_rw.lineLen = 0;
                s_rw.lineTooLong = false;
                if (!ok) { rwFailed(Texts::logHealthRecordCleanStepWritingCopy); return; }
            } else if (s_rw.lineLen < HEALTH_LINE_MAX_BYTES) s_rw.line[s_rw.lineLen++] = c;
            else s_rw.lineTooLong = true;
        }
    }
}

// Is the first row of the file (the header skipped) of an hour before the cutoff?
bool firstRowOld(const char* path, int64_t cutoffHour) {
    if (cutoffHour <= 0) return false;
    File f = LittleFS.open(path, "r");
    if (!f || f.isDirectory()) { if (f) f.close(); return false; }
    char buf[HEALTH_TAIL_CHECK_BYTES * 2];
    const size_t got = f.read((uint8_t*)buf, sizeof buf);
    f.close();
    size_t at = 0;
    bool first = true;
    while (at < got) {
        const char* nl = (const char*)memchr(buf + at, '\n', got - at);
        if (!nl) break;
        const size_t len = (size_t)(nl - (buf + at));
        const bool header = first && isHeader(buf + at, len);
        first = false;
        if (!header) {
            const int64_t h = rowHour(buf + at, len);
            if (h > 0) return h < cutoffHour;
        }
        at += len + 1;
    }
    return false;
}

// The next file due for the age clean-up, or "" (current file first, then the previous).
// A file's step is passed when it needs nothing or its rewrite is done (rwFinish) - a failed one is asked again.
const char* nextCleanTarget(bool& isCur) {
    const int64_t cutoff = cutoffHourNow();
    while (s_cleanStep < 2) {
        isCur = s_cleanStep == 0;
        const char* path = isCur ? HEALTH_RECORD_PATH : HEALTH_RECORD_OLD_PATH;
        if ((isCur ? s_fileBytes : s_oldBytes) && firstRowOld(path, cutoff)) return path;
        s_cleanStep++;
    }
    return nullptr;
}

bool anythingOld() {
    const int64_t cutoff = cutoffHourNow();
    return (s_fileBytes && firstRowOld(HEALTH_RECORD_PATH, cutoff)) || (s_oldBytes && firstRowOld(HEALTH_RECORD_OLD_PATH, cutoff));
}

// Room for `incoming` more bytes under the cap: the previous file goes first, then the oldest rows of the current one.
// True = room now. False = not yet (a rewrite is under way, or something failed - said, tried again).
bool makeRoom(size_t incoming) {
    if (s_fileBytes + s_oldBytes + incoming <= HEALTH_RECORD_MAX_BYTES) return true;
    if (s_oldBytes && LittleFS.exists(HEALTH_RECORD_OLD_PATH)) {
        const size_t gone = s_oldBytes;
        if (!FileTools::remove(HEALTH_RECORD_OLD_PATH)) { rwFailed(Texts::logHealthRecordCleanStepRemovingPrevious); return false; }
        s_oldBytes = 0;
        DiagnosticLog::record("Health", Texts::logHealthRecordTrimmedToCap, HEALTH_RECORD_OLD_PATH, (unsigned)gone, 0u);
        if (s_fileBytes + incoming <= HEALTH_RECORD_MAX_BYTES) return true;
    }
    const size_t target = HEALTH_RECORD_MAX_BYTES - HEALTH_TRIM_SLACK_BYTES;
    const size_t have = s_fileBytes + incoming;
    const size_t drop = have > target ? have - target : 0;
    rwStart(HEALTH_RECORD_PATH, true, cutoffHourNow(), drop, true);   // (a failure says itself and delays the next try)
    return false;
}

// Every waiting row, in one append. Held as "under way" from before the waiting count is cleared until the rows are on flash.
// restarting: the clock is about to restart - no clean-up is started now (the rows must be written, a few over the cap
// at most; the next start trims).
bool writePending(int64_t nowMs, bool restarting = false) {
    const int n = s_pendingCount.load();
    if (n <= 0 || s_closedForGood || s_rw.active) return true;
    WritesUnderWay::Writing writing;
    size_t incoming = (s_fileBytes == 0 ? s_headerLen + 1 : 0) + (s_needNewline ? 1 : 0);
    for (int i = 0; i < n; i++) incoming += s_pendingLen[i];
    if (!restarting && !makeRoom(incoming)) return false;
    File f = LittleFS.open(HEALTH_RECORD_PATH, "a");
    const bool opened = (bool)f;
    int err = errno;
    size_t wrote = 0, want = 0;
    bool whole = opened;
    if (opened) {
        if (s_needNewline) { size_t w = f.write((const uint8_t*)"\n", 1); wrote += w; whole = whole && w == 1; }
        if (whole && s_fileBytes + wrote == 0) {   // a new file: its first line is the header
            size_t w = f.write((const uint8_t*)s_header, s_headerLen) + f.write((const uint8_t*)"\n", 1);
            wrote += w;
            whole = w == s_headerLen + 1;
        }
        for (int i = 0; i < n && whole; i++) {
            want = s_pendingLen[i];
            size_t w = f.write((const uint8_t*)s_pending[i], want);
            wrote += w;
            whole = w == want;
        }
        err = errno;
        f.close();
    }
    if (whole) {
        s_fileBytes += wrote;
        s_needNewline = false;
        s_pendingCount = 0;
        s_retryWaitMs = HEALTH_WRITE_RETRY_FIRST_MS;
        s_writeStreak.ok("Health", Texts::logHealthRecordWriteStreakName);
        if (s_hoursLostNotSaid) { DiagnosticLog::record("Health", Texts::logHealthRecordHoursLost, (unsigned)s_hoursLostNotSaid); s_hoursLostNotSaid = 0; }
        return true;
    }
    s_fileBytes += wrote;
    if (wrote) s_needNewline = true;   // a cut row is in the file: the next write starts on a new line
    char detail[96];
    snprintf(detail, sizeof detail, Texts::logOperationFailedErrorAndFlashFree, opened ? "writing" : Texts::logOpeningTheFile, err, (unsigned)FileTools::freeBytes());
    s_writeStreak.fail("Health", Texts::logHealthRecordWriteStreakName, detail);
    s_retryAtMs = nowMs + s_retryWaitMs;
    s_retryWaitMs = std::min(s_retryWaitMs * 2, HEALTH_WRITE_RETRY_MAX_MS);
    return false;
}

int32_t localDayKey(int64_t unixNow, int& minutes) {
    time_t t = (time_t)unixNow;
    struct tm lt;
    localtime_r(&t, &lt);
    minutes = lt.tm_hour * 60 + lt.tm_min;
    return (int32_t)((lt.tm_year + 1900) * 400 + lt.tm_yday);
}

}  // namespace

// =============================================================================
// Public
// =============================================================================

void HealthRecord::addGauge(const char* name, Reader read) {
    if (!name || !read) return;
    if (strlen(name) > (size_t)NAME_MAX_LETTERS) { DiagnosticLog::record("Health", Texts::logHealthRecordNameTooLong, name, NAME_MAX_LETTERS); return; }
    if (s_gaugeCount >= MAX_GAUGES) { DiagnosticLog::record("Health", Texts::logHealthRecordTooManyValues, MAX_GAUGES, name); return; }
    Gauge& g = s_gauges[s_gaugeCount++];
    g = Gauge{};
    plainCopy(g.name, sizeof g.name, name);
    g.read = read;
}

void HealthRecord::addCounter(const char* name, Reader read) {
    if (!name || !read) return;
    if (strlen(name) > (size_t)NAME_MAX_LETTERS) { DiagnosticLog::record("Health", Texts::logHealthRecordNameTooLong, name, NAME_MAX_LETTERS); return; }
    if (s_counterCount >= MAX_COUNTERS) { DiagnosticLog::record("Health", Texts::logHealthRecordTooManyValues, MAX_COUNTERS, name); return; }
    Counter& c = s_counters[s_counterCount++];
    c = Counter{};
    plainCopy(c.name, sizeof c.name, name);
    c.read = read;
}

void HealthRecord::begin(const char* firmware, const char* resetReason) {
    plainCopy(s_firmware, sizeof s_firmware, firmware);
    plainCopy(s_reason, sizeof s_reason, resetReason);
    if (!LittleFS.exists(FS_LOG_DIR)) LittleFS.mkdir(FS_LOG_DIR);
    buildHeader();
    if (!s_headerLen) { s_closedForGood = true; return; }   // not possible with these sizes
    // a copy left by a clean-up a restart cut short
    for (const char* p : { HEALTH_RECORD_PATH, HEALTH_RECORD_OLD_PATH }) {
        char tmp[48];
        snprintf(tmp, sizeof tmp, "%s.tmp", p);
        FileTools::removeOrSay(tmp, Texts::logHealthRecordCleanCopyPurpose);
    }
    checkFile();
    s_oldBytes = sizeOf(HEALTH_RECORD_OLD_PATH);
    // columns that are not this build's: the file stays whole as the previous one (read by its own first line), a new file starts
    if (s_fileBytes > 0 && !s_closedForGood && !headerMatches()) {
        DiagnosticLog::record("Health", Texts::logHealthRecordColumnsChanged, HEALTH_RECORD_PATH, HEALTH_RECORD_OLD_PATH);
        rotate();
    }
    DiagnosticLog::record("Health", Texts::logHealthRecordStarted, (unsigned)s_fileBytes, (unsigned)s_oldBytes, (unsigned)(HEALTH_SAMPLE_INTERVAL_MS / 1000));
    s_nextSampleMs = Uptime::ms() + HEALTH_FIRST_SAMPLE_MS;
    s_begun = true;
}

void HealthRecord::loop() {
    step(Uptime::ms(), (int64_t)debugAdjustedNow(), &DisplayManager::goodMomentToWrite);
}

void HealthRecord::step(int64_t nowMs, int64_t unixNow, StillCheck still) {
    if (!s_begun || s_closedForGood) return;
    s_unixNow = unixNow > 0 ? unixNow : 0;
    // The hour: the clock's (debug time included), counted from the start until the clock has the time.
    const int64_t key = unixNow > 0 ? unixNow / 3600 : -1 - nowMs / 3600000;
    if (!s_open) openHour(key, nowMs, unixNow, false);
    else if (key != s_hourKey) { closeHour(nowMs, false, key == s_hourKey + 1); openHour(key, nowMs, unixNow, key == s_hourKey + 1); }

    if (nowMs >= s_nextSampleMs) {
        if (!s_dueSinceMs) s_dueSinceMs = nowMs | 1;
        if (!still || still(s_dueSinceMs)) {
            takeSample();
            s_nextSampleMs = nowMs + HEALTH_SAMPLE_INTERVAL_MS;
            s_dueSinceMs = 0;
        }
    }

    // The daily clean-up: at its moment in local time (the clock's own, debug time included), once a day; and at the first look
    // after a start if the files already hold a row older than HEALTH_KEEP_DAYS.
    if (unixNow > 0 && !s_cleanDue.load()) {
        int minutes = 0;
        const int32_t key2 = localDayKey(unixNow, minutes);
        if (!s_startChecked) {
            s_startChecked = true;
            if (anythingOld()) { s_cleanStep = 0; s_cleanDue = true; s_lastCleanRunUnix = unixNow; }
        }
        if (!s_cleanDue.load() && key2 != s_cleanDoneKey && minutes >= HEALTH_PURGE_AT_MINUTES) { s_cleanStep = 0; s_cleanDue = true; s_lastCleanRunUnix = unixNow; }
    }

    if (s_rw.active) {   // a rewrite under way: its next slice, on a still screen (appends wait for it)
        if (!s_rwWaitSinceMs) s_rwWaitSinceMs = nowMs | 1;
        if (!still || still(s_rwWaitSinceMs)) { s_rwWaitSinceMs = 0; rwSlice(); }
        return;
    }
    if (s_pendingCount.load() > 0 && nowMs >= s_retryAtMs) {
        if (!s_waitSinceMs) s_waitSinceMs = nowMs | 1;
        if (!still || still(s_waitSinceMs)) {
            writePending(nowMs);
            if (!s_pendingCount.load()) s_waitSinceMs = 0;
        }
        return;
    }
    if (!s_pendingCount.load()) s_waitSinceMs = 0;

    if (s_cleanDue.load() && nowMs >= s_cleanRetryAtMs) {
        if (!s_cleanWaitSinceMs) s_cleanWaitSinceMs = nowMs | 1;   // (its own: the rows' waiting is reset on every pass they are not waiting)
        if (!still || still(s_cleanWaitSinceMs)) {
            s_cleanWaitSinceMs = 0;
            bool isCur = false;
            const char* target = nextCleanTarget(isCur);
            if (target) rwStart(target, isCur, cutoffHourNow(), 0, false);
            else {   // nothing (more) older than the retention: done - nothing was written
                int minutes = 0;
                s_cleanDoneKey = localDayKey(unixNow, minutes);
                s_cleanDue = false;
                s_cleanRuns++;
            }
        }
    }
}

void HealthRecord::notePass(uint32_t us) { s_pass.note(us); }
void HealthRecord::noteLogWrite(uint32_t us) { s_logWrite.note(us); }

void HealthRecord::writeWaiting() {
    if (!s_begun || s_closedForGood) return;
    rwAbort();   // a clean-up is not a loss: the file is as it was, the next start does it again
    const int64_t now = Uptime::ms();
    closeHour(now, true, false);
    if (s_pendingCount.load() > 0) writePending(now, true);   // now, screen still or not: the clock is restarting
}

bool HealthRecord::writeIsWaiting() { return (s_pendingCount.load() > 0 || s_cleanDue.load() || s_rw.active) && !s_closedForGood; }

void HealthRecord::discardAll() {
    s_closedForGood = true;
    s_pendingCount = 0;
    s_open = false;
    rwAbort();
}

size_t HealthRecord::growthLeft() {
    size_t used = sizeOf(HEALTH_RECORD_PATH) + sizeOf(HEALTH_RECORD_OLD_PATH);
    const size_t tmp = sizeOf(HEALTH_RECORD_PATH ".tmp") + sizeOf(HEALTH_RECORD_OLD_PATH ".tmp");
    used += tmp;
    // room to grow to the cap, and for the copy a clean-up makes of a file that large
    const size_t most = 2 * HEALTH_RECORD_MAX_BYTES + (size_t)HEALTH_PENDING_LINES_MAX * HEALTH_LINE_MAX_BYTES;
    return used < most ? most - used : 0;
}

const char* HealthRecord::pathIfThere(bool old) {
    const char* p = old ? HEALTH_RECORD_OLD_PATH : HEALTH_RECORD_PATH;
    return LittleFS.exists(p) ? p : nullptr;
}

int64_t HealthRecord::lastCleanedAt() { return s_lastCleanUnix; }
uint32_t HealthRecord::cleanRewrites() { return s_cleanRewrites; }
int64_t HealthRecord::lastCleanRunAt() { return s_lastCleanRunUnix; }
uint32_t HealthRecord::cleanRuns() { return s_cleanRuns; }
