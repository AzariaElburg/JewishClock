# The hourly health record (2026-12-21)

What it is: one row of numbers per clock hour about the clock's own condition (memory, storage, signal, timing,
counters), kept on the clock in `/log/health_record.txt` (+ `.old.txt`, see "When the columns change"). It is for reading
one day, after the real clocks have run for a long while: "was the memory tight at 03:00?", "did the signal drop every
evening?". Numbers only - never a name, address or setting. Code: `src/HealthRecord.cpp` (the record, also in both
simulators), `src/HealthSources.cpp` (what the clock reads; the simulators leave it out). Limits and what 10x / 1/10
would do: `docs/limits.md`.

Read it: `GET /api/debug/health` (the current file), `?part=old` (the other one) - same access as the diagnostic log.
`utils/sync_from_device.py` carries both across uploadfs (`Data/log/health_record*.txt`); `utils/parents_visit.py` fetches
them at a visit; `utils/health_file.py` says whether an answer IS the record (an older clock answers with the page).
A power cut loses the hour in progress and a closed hour still waiting for a still screen; a restart the clock makes
writes the hour in progress first (note `partial`).

## The file: a table

A plain tab-separated table (opens in a text editor or a spreadsheet; the user, 2026-12-21: "a simple table").
**Line 1 is the column names, every later line is one hour, the values only** - no names repeated, no `key=value`.
**The names belong to the clock's code, in one place**: the fixed columns and the two timing streams in
`HealthRecord.cpp`, the others from the names given to `addGauge()` / `addCounter()` in `HealthSources.cpp`. This page
explains what the names mean; **the header is what counts** - scripts, tests and readers take the names from it
(`sim/health_table.py` reads it for the tests), never from a list of their own.

```
unixHour  spanSeconds  uptimeSeconds  note  hoursLost  firmware  resetReason  testFeed.min  testFeed.max  testFeed.median  testFeed.count  testFeed.last  ...
498417    1739         1740                              sim       SIMULATED    0             98            48               29              37             ...
498418                                                                         2             100           50               60              35             ...
```
(from a simulator test with made-up values `testFeed...`; tabs shown as spaces, an empty cell is nothing between two tabs;
the first row is a start's first, the second a whole hour)

The columns, in order:

- **Fixed:** `unixHour` the hour's start as whole hours since 1970 (Unix seconds / 3600 - the clock's own time, debug offset
  included; **empty = before the first time sync**, the hours then count from the start). `spanSeconds` and `uptimeSeconds`
  (how many seconds the row covers, and the uptime when it closed) are **empty for a whole hour** and said for the first row
  of a start, a partial one, or an hour cut by a time sync. `note`: `partial` (a restart closed the hour) or `cut` (the row
  did not fit - a bug, logged). `hoursLost`: this many hours before it were given up (the flash was not writable and two rows
  were already waiting). `firmware`, `resetReason`: only in the first row of a start (so restarts are counted by counting these).
- **A gauge** (read about once a minute) has five columns `<name>.min .max .median .count .last` - the lowest, the highest and the
  lower median of the readings of the hour, how many readings, the last one. **All five empty = not available** (no reading
  came in that hour: no sensor, no Wi-Fi, not on this platform).
- **A counter** (a total since the start) has one column `<name>`: how much it grew in the hour (a total that started over
  counts from zero).
- **The two timing streams** (taken at every event, not once a minute) `passUs` (the main loop's pass) and `logWriteUs`
  (each diagnostic-log write; its count is the number of writes), five columns each `.min .max .median .count .average`, in
  microseconds. The median is **approximate**: the upper edge of the step (1, 2, 5, 10, 20, 50, 100, 200 ms) the true median
  falls in, never beyond min / max.

## When the columns change

A new version may register other values, so its header differs. **A file whose first line is not this build's header is kept
whole as `health_record.old.txt` (replacing an older one) and a new file starts with the new header** - so no row is ever read as
another column. The previous file is read by its own first line. (Decided 2026-12-21: rotate - the simplest rule; no row
is converted between column sets.) The same rotation if the file is of an earlier build's lines (`{"t":...}`, the first build of 2026-12-21, never shipped): the
clean-up reads such a line's `t` as its hour. A file that is not the record's plain text is moved to `/unreadable/` (Settings
then says "Error - see Settings" like for any unreadable file) and a new one started. A flash that could not take a write
leaves at most one cut row (the next row starts on a new line, the failed one is written again whole): a reader skips a
row that has fewer cells than the header.

## How long it is kept, and how big it can get

- **A month** (`HEALTH_KEEP_DAYS` = 30; the user: "keep only the last month"). A row older than that is dropped by the
  **daily clean-up**, judged by **the row's own hour**, never by a file's date: the hour of a row is its first cell; a row of
  the earlier JSON build, its `t` / 3600. A row with an empty hour (before the first time sync) goes with the dated row
  before it - it is part of that start; with none before it, it is kept. A line that is no row at all is dropped. A
  row of exactly 30 days is kept, one hour more is not.
- **One clean-up a day** at `HEALTH_PURGE_AT_MINUTES` after local midnight (the clock's own time, debug time included):
  **04:23**. The user: "not at midnight, so as not to coincide with anything". The rule that chose it: at least 20 minutes
  clear of every regular moment of the clock (the list below), **minute 23-37 of an hour** (clear of the hourly row at
  hh:00 and of the half hour), never 00:00. It runs when the day's has not run and the local minute of the day is at or
  past that moment - and **once after a start**, at the first look with a known time: at once if a file's first row is older
  than the month, else the day's run just finds nothing old and **writes nothing**. A clean-up copies the file row by row into
  `<file>.tmp` without the old rows (16 KB a main-loop pass, each on a still screen under a `WritesUnderWay::Writing`), then
  renames it over the file. Appends wait while it runs (never both at once); nothing it does holds a lock the screen reads
  under. A restart the clock makes gives it up: the file is as it was and the next start does it again.
  A failure (full flash, the file held open) is logged with its reason (`Health record clean-up`, a Streak: first
  failure, a changed reason, "works again after N"), the file stays as it was, and it is tried again after 30 s, doubling to
  15 minutes. Meanwhile `/api/status` `writesWaiting` says `HealthRecord`.
- **A size cap as the hard backstop** (`HEALTH_RECORD_MAX_BYTES` = 400 KB, both files together): when an append would pass it,
  the previous file goes first, then the oldest rows of the current one (the same rewrite, down to 16 KB under the cap). The row
  being appended is never lost; a restart's own last write may pass the cap by the rows waiting (the next start trims).
- **The room it needs** (`HealthRecord::growthLeft()`, which ImageLibrary keeps free): twice the cap (the file at its cap AND
  the copy a clean-up makes of it) plus the waiting rows, less what the files and any copy hold now.

### Regular moments of the clock (the audit behind 04:23, 2026-12-21)

Fixed local times: the day change at 00:00 (`Calendar.cpp` `midnightStarting`, `MessageAggregator` rollovers, `docs/midnight.md`);
the night's update window `OnlineUpdate.cpp` `AUTO_INSTALL_AT_MINUTES` 03:30 +-`SPREAD` 10 min, a late one up to `LATE` 20 min
(window 03:20-04:00; asked of the clock by the test); a summer-time switch (02:00-03:00 in some zones); the Hebrew day change
at nightfall (evening); the hourly row itself at hh:00. Intervals counted from the start (not at a fixed clock time, so never
at one moment): `NTPManager.cpp` (the name looked up daily, the regular question every 5.5-6 h drawn anew, the trouble check
20-28 h), `OnlineUpdate.cpp` `CHECK_EVERY_MS` 24 h, `UpdateMail.cpp` `MAIL_STATUS_EVERY_MS`, `NetHealth.cpp`
`PING_BLOCKED_RETRY_MS`, `WiFiManager.cpp` `NAME_CHECK_EVERY_MS`. Not found: a scheduled restart, a wall-clock expiry of the
log level. A moment added later must be added here, to the test (`sim/test_health_record.py` daily and the drill
`health_record` compare the clean-up's moment with the numbers the clock gives) and to `sim/nudged_build.py` (the nudged
build derives the moment from the nudged window).

### Size of a row (measured 2026-12-21)

The real header has 101 columns (fixed 7, 14 gauges x 5, 14 counters, 2 streams x 5), so 100 tab bytes before any digit. Modelled
from that header with typical values (a 6-digit heap, 7-digit flash sizes, 4-digit stacks, ...): **~500 bytes an hour, ~360 KB for
30 days**; every column at its widest plausible value 572 bytes, 411 KB. The simulator's own rows are shorter (184-330 bytes) because
it has no heap, stack, temperature or light numbers (empty cells). The planning number `HEALTH_ROW_TYPICAL_MAX_BYTES` is 520;
a row longer than that is said once in the log (`logHealthRecordRowLonger`: fewer than 30 days fit), and a `static_assert` keeps
the month of such rows, the header and the trim's slack under the cap. The earlier JSON build wrote 1045-1089 bytes for the same
values at worst. The file as plain text was kept (no compression): deflate on a modelled month of these rows made it only 1.8x-2.8x
smaller (a 512-byte window, the least memory: 1.8x), and the file would no longer open in an editor.

## Gauges (units in the names)

| name | what | unit | not available when |
|---|---|---|---|
| heapFree / heapLargest / heapMinEver | free internal memory / the largest free block / the least free since the start | bytes | simulator |
| psramFree | free PSRAM | bytes | - |
| fsUsedBytes / fsTotalBytes | flash file system used / total | bytes | - |
| logBytes | the diagnostic log's two files together | bytes | - |
| wifiRssi | signal of the joined access point | dBm | not joined |
| stackLoop / stackAsyncTcp / stackCalFetch | least free stack of the main loop / the web server / the download task since the start | bytes | no such task (simulator) |
| chipTempTenthC | chip temperature | tenths of a degree C | simulator |
| lightTenthLux | room light, smoothed | tenths of a lux | sensor missing or faulty |
| backlightDuty | the backlight's PWM output | the output's own steps | - |

(An explanation of the names in the header today; the header wins if they ever differ.)

## Counters

hitches / bigHitches (frame gaps over 100 / 250 ms), webRequests (requests handled), wifiDiscon / wifiRecon / apRebuilds,
ntpReplies (time answers used) / ntpCorrect (the clock's time corrected), calOk / calFailed (calendar downloads),
logLostLines (log lines given up), flashWrites / flashWriteUs / flashErases (the chip's counters; simulator: not available).

## Adding a value

`HealthRecord::addGauge("name", reader)` / `addCounter(...)` in `HealthSources.cpp` (a reader takes no lock, returns false
for "not available"); name at most 14 letters/digits, at most 20 gauges and 20 counters (asserted at registration, said in
the log when exceeded). **Its columns appear in the header by themselves** - and because the header then differs from the
files already there, the first start of that version keeps the old file whole as `.old` (the older `.old` goes). Add its
explanation above. A new row size over the plan: `HEALTH_ROW_TYPICAL_MAX_BYTES` (and the cap with it - `docs/limits.md`).
