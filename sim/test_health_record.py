"""
The hourly health record (src/HealthRecord.cpp, include/HealthRecord.h) on the screen simulator's simulated time
(jcsim --health-test: the record alone, simulated seconds per step - hours or weeks in a moment, with made-up
readings the test chooses). The file is a tab-separated table: line 1 the column names, every later line one hour.
What it proves:

  statistics   min / max / median / count / last of a known sequence per hour (rebuilt here from the readings'
               order, independent of the clock's code); a counter's growth; the timing streams' numbers; a value
               that can't be read is empty cells; the row's own columns (hour, span, uptime) are right; every row
               has as many cells as the header and nothing but numbers (and the version / reset-reason words)
  unsynced     before the first time sync the hours count from the start (an empty hour cell), then the sync closes it
  restart      a restart the clock makes (writeWaiting) writes the hour in progress as a partial row; the next
               start's first row says its version and reset reason; a power cut loses the hour in progress only
  still        a closed hour waits for a still screen: its file does not grow before the screen is still
  schema       a file whose first line is not this build's columns (an earlier build's, a JSON one) is kept whole as
               the previous file and a new file starts with the current columns; a second change replaces the previous
  unreadable   a file that is not the record's own plain text is set aside, never written over; a file whose last
               row was cut is kept, the next row starts on a new line
  age (a)      rows older than HEALTH_KEEP_DAYS go, by each row's own hour: 31 days dropped, 30 kept, a row with no hour
               follows the dated row before it, a line that is no row goes; the previous file removed when nothing is left
  daily (b)    the clean-up runs once a local day at HEALTH_PURGE_AT_MINUTES (asked of the clock), not at midnight, clear
               of the update night window and of the full hours (the numbers asked of the full simulator), never before
  cap (c)      both files together never above HEALTH_RECORD_MAX_BYTES: the previous file goes first, then the oldest
               rows of the current one; the newest rows and the one being appended are never lost
  reserve      the room HealthRecord::growthLeft() asks the picture library to keep: twice the cap (the file and the copy a
               clean-up makes of it), less what the files hold
  failed (d)   a clean-up that can't finish (the file is held open: the rename is refused) says why in the log, leaves
               the file as it was, is still reported as waiting, and tries again with a growing wait
  restart (e)  the first look after a start cleans at once if the files hold an old row, and writes nothing otherwise
  retention    40 days in a run: the oldest row stays within the retention, one clean-up a day after day 30

    python sim/test_health_record.py [--only statistics|unsynced|restart|still|schema|unreadable|age|daily|cap|reserve|failed|first|retention]   (after sim/build.py and sim/build_clock.py)
Exit code 1 and "N FAILED" on any wrong result; "ALL CORRECT" otherwise.
The column names of the fixed columns and the five suffixes are the format's own words (docs/health_record.md; the names of
the clock's real values are never named here - this test registers its own: testFeed, testNever, testCount).
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from clock_facts import jcsim_tunables, jcsim_texts, ClockWords, _jcsim_ask  # noqa: E402 - the clock's numbers and words, asked
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "utils"))
import web_files  # noqa: E402 - remove_tree
from local_dirs import SIM_EXE  # noqa: E402
from health_table import Table, HOUR, SPAN, UPTIME, NOTE, LOST, FIRMWARE, REASON, FIXED, GAUGE_PARTS, STREAM_PARTS  # noqa: E402,F401 - the format's own words, one place

ROOT = Path(__file__).resolve().parent.parent
WORK = Path("C:/pio3/jc_clean/sim/work/test_health_record")
EXE = Path(sys.argv[sys.argv.index("--exe") + 1] if "--exe" in sys.argv else str(SIM_EXE))
CLOCK_EXE = EXE.with_name("jcclock.exe")   # the full simulator, beside it: the other moments of the clock (the update window)
START = "2026-11-10 11:30"   # local time, a Tuesday; whole hours are whole hours in any zone with a whole-hour offset (the settings' Israel)
# gauge testFeed: read in this order, round and round. 101 different numbers (101 is prime, 37 a step it never repeats
# within it): an hour's ~60 readings are all different, so a wrong median (the upper one of an even count, the mean)
# differs from the lower median - with a few repeated numbers the two places held the same value (shown 2026-12-21).
FEED = [(i * 37 + 11) % 101 for i in range(101)]
PASS_US = [500, 1500, 3000, 12000, 250000]   # notePass() values, each once a simulated second
PATH, OLD, ASIDE = "log/health_record.txt", "log/health_record.old.txt", "unreadable/health_record.txt"
FEED_FLAGS = ["--health-feed", ",".join(map(str, FEED))]
SMALL_FLAGS = FEED_FLAGS + ["--health-counter"]   # the header most cases use (their rows ~70 bytes)

fails = 0
T = None   # the clock's numbers (--tunables)
W = None   # the clock's words (--texts)


def check(label, ok, detail=""):
    global fails
    print(("OK   " if ok else "FAIL ") + label + ("" if ok or detail == "" else "  -- %s" % (detail,)))
    fails += not ok


def fresh(name):
    d = WORK / name
    web_files.remove_tree(d)
    (d / "fs").mkdir(parents=True)
    (d / "out").mkdir()
    for f in ("config.json", "tz.csv"):
        shutil.copy2(ROOT / "Data" / f, d / "fs" / f)
    return d


def jcsim(d, *args, start=START, seconds=3600, timing=("--instant-boot",), step=None):
    """One run of the record on the folder d/fs; the stderr lines (health-event / health-clean / health-run / health-end / the log)."""
    more = ["--health-step-s", str(step)] if step else []
    p = subprocess.run([str(EXE), "--fs", str(d / "fs"), "--out", str(d / "out"), "--seed", "1", "--time", start, *timing,
                        "--health-test", str(seconds), *more, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode:
        check("jcsim ran to its end (exit %d)" % p.returncode, False, p.stderr[-300:])
    return p.stderr


def epoch_of(start):
    d = fresh("epoch")
    p = subprocess.run([str(EXE), "--fs", str(d / "fs"), "--time", start, "--print-epoch"], capture_output=True, text=True)
    return int(p.stdout.strip().splitlines()[-1])


def hour_of(start):
    return epoch_of(start) // 3600


def lower_median(v):
    return sorted(v)[(len(v) - 1) // 2]


def check_statistics(label, t, feed_start=0):
    """Each row's testFeed numbers against the readings it must have taken (the feed read in order across the rows)."""
    at, bad = feed_start, []
    for r in t.rows:
        g = t.gauge(r, "testFeed")
        if g is None:
            bad.append(("empty", r[HOUR]))
            continue
        mn, mx, med, n, last = g
        vals = [FEED[(at + i) % len(FEED)] for i in range(n)]
        if (mn, mx, med, last) != (min(vals), max(vals), lower_median(vals), vals[-1]):
            bad.append((r[HOUR], g, (min(vals), max(vals), lower_median(vals), n, vals[-1])))
        at += n
    check(label, not bad, bad[:3])
    return at


def put(d, rel, data):
    f = d / "fs" / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


def header_line(flags):
    """The first line the clock writes with these flags (a short real run) - never typed here."""
    d = fresh("header")
    jcsim(d, *flags, seconds=5400)
    return (d / "fs" / PATH).read_bytes().split(b"\n")[0].decode("utf-8")


def row(hour, tail=""):
    return ("" if hour is None else str(hour)) + "\t" + tail


def markers(t):
    return [r2[-1] for r2 in t.cells]


def events(err, name):
    """The lines "health-<name> <unix> HH:MM" of a run: [(unix, 'HH:MM')]."""
    return [(int(m.group(1)), m.group(2)) for m in re.finditer(r"health-%s (\d+) (\d\d:\d\d)" % name, err)]


def end_state(err):
    """(waiting, growth room) from the run's last line: whether something still waited for the flash, and HealthRecord::growthLeft()."""
    m = re.search(r"health-end \d+ \d+ waiting=(\d) growth=(\d+)", err)
    return (int(m.group(1)), int(m.group(2))) if m else (-1, -1)


def before_moment(minutes=10):
    """A local start time (on the test's day) in the hour before the hour of the clean-up's daily moment, `minutes` before that
    hour begins - so the moment is still ahead, and a row that is the retention old at that hour's start is not yet old now."""
    purge = T["HEALTH_PURGE_AT_MINUTES"]
    m = purge - purge % 60 - minutes
    return "2026-11-10 %02d:%02d" % (m // 60, m % 60)


def hhmm(minutes):
    return "%02d:%02d" % (minutes // 60, minutes % 60)


# ─────────────────────────────────────────────────────────────────────────────

def case_statistics():
    print("-- statistics")
    interval_s = T["HEALTH_SAMPLE_INTERVAL_MS"] / 1000
    flags = FEED_FLAGS + ["--health-counter", "--health-never", "--health-pass", ",".join(map(str, PASS_US)), "--health-clean-end"]
    for start, tag in (("2026-11-10 11:30", "even first count"), ("2026-11-10 11:31", "odd first count")):
        d = fresh("statistics")
        jcsim(d, *flags, start=start, seconds=4 * 3600 + 600)
        t = Table(d)
        whole = [r for r in t.rows if r[NOTE] == "" and r[SPAN] == ""]
        check("(%s) rows were written: 4 whole hours (the first one and the last one in progress apart) and the partial one at the end" % tag,
              len(t.rows) == 5 and len(whole) == 3 and t.rows[-1][NOTE] == "partial", [(r[HOUR], r[SPAN], r[NOTE]) for r in t.rows])
        check("(%s) the header: the fixed columns first, then each value's columns; every row has one cell for each" % tag,
              t.header[:len(FIXED)] == FIXED and len(set(t.header)) == len(t.header) and t.whole_width, t.header[:9])
        check("(%s) the first line is the header, a row of the same file never repeats a name: nothing but numbers below" % tag,
              all(re.fullmatch(r"-?\d*", c) for r in t.cells for c, name in zip(r, t.header) if name not in (NOTE, FIRMWARE, REASON)))
        hrs = t.hours()
        check("(%s) the hours are consecutive whole hours (the hour's number since 1970)" % tag, all(b - a == 1 for a, b in zip(hrs, hrs[1:])), hrs)
        check("(%s) every whole hour holds about one reading per sample interval (%d s)" % (tag, interval_s),
              all(abs(t.gauge(r, "testFeed")[3] - 3600 / interval_s) <= 1 for r in whole), [t.gauge(r, "testFeed") for r in whole])
        check_statistics("(%s) min / max / median / count / last of every hour = those of the readings it took (lower median)" % tag, t)
        check("(%s) 'not available': a value never readable is empty cells, every hour" % tag, all(t.gauge(r, "testNever") is None for r in t.rows))
        bad = [r[HOUR] for r in t.rows if int(r["testCount"]) != 7 * (t.gauge(r, "testFeed")[3] + 1)]
        check("(%s) the counter says how much it grew in each hour (7 a reading, with the one at the hour's end)" % tag, not bad, bad)
        bad = []
        for r in t.rows:
            mn, mx, med, n, avg = t.gauge(r, "passUs", STREAM_PARTS)
            steps = int(r[SPAN]) if r[SPAN] != "" else 3600
            if not (mn == min(PASS_US) and mx == max(PASS_US) and avg == sum(PASS_US) // len(PASS_US) and abs(n - steps * len(PASS_US)) <= 2 * len(PASS_US)
                    and lower_median(PASS_US) <= med <= 2.5 * lower_median(PASS_US)):
                bad.append((r[HOUR], t.gauge(r, "passUs", STREAM_PARTS), steps))
        check("(%s) the pass-length stream: lowest, highest, average and count exact; its median the upper bound of the step the true one is in" % tag, not bad, bad[:2])
        check("(%s) a stream nothing noted is empty cells: the log writes (none in this run)" % tag, all(t.gauge(r, "logWriteUs", STREAM_PARTS) is None for r in t.rows))
        check("(%s) the first row of the start says the firmware and the reset reason, no other row does" % tag,
              t.rows[0][FIRMWARE] == "sim" and t.rows[0][REASON] == "SIMULATED" and all(r[FIRMWARE] == "" and r[REASON] == "" for r in t.rows[1:]), t.rows[0])
        check("(%s) a whole hour leaves its span and uptime empty; the first row (a start) and the partial one say them, the uptime rising" % tag,
              all(r[SPAN] == "" and r[UPTIME] == "" for r in whole) and t.rows[0][SPAN] != "" and t.rows[-1][SPAN] != ""
              and int(t.rows[0][UPTIME]) < int(t.rows[-1][UPTIME]), [(r[SPAN], r[UPTIME]) for r in t.rows])
        words = {r[c] for r in t.rows for c in (NOTE, FIRMWARE, REASON)} - {""}
        check("(%s) nothing but numbers and the words 'partial', the version and the reset reason: no name, address or setting" % tag, words == {"partial", "sim", "SIMULATED"}, words)
    print("   (information: the rows here are %d bytes on the average, %d cells each)" % (sum(len(c) for c in t.raw.split(b"\n")[1:]) // max(1, len(t.rows)), len(t.header)))


def case_unsynced():
    print("-- unsynced start")
    d = fresh("unsynced")
    jcsim(d, *FEED_FLAGS, "--health-clean-end", start="2026-11-10 11:30", seconds=5000, timing=("--timing", "setup=0,wifi=0,ntp=600000"))
    t = Table(d)
    r0 = t.rows[0]
    check("before the first time sync the hour counts from the start: the row has no hour and ends when the time came (~600 s)",
          len(t.rows) >= 3 and r0[HOUR] == "" and 590 <= int(r0[UPTIME]) <= 610 and r0[FIRMWARE] == "sim", r0)
    hrs = t.hours()
    check("... then the clock's own hours: each has its hour, consecutive, the first (the sync interrupted it) with its span said",
          all(h is not None for h in hrs[1:]) and all(b - a == 1 for a, b in zip(hrs[1:], hrs[2:])) and t.rows[1][SPAN] != "", [(r[HOUR], r[SPAN]) for r in t.rows])
    check_statistics("... and the readings of every row, the unsynced one too, are those of the order they came in", t)


def case_restart():
    print("-- restart")
    d = fresh("restart")
    jcsim(d, *FEED_FLAGS, "--health-clean-end", start="2026-11-10 11:30", seconds=3000)   # 11:30 -> 12:20: one whole row (to 12:00), the 12:00-12:20 hour partial
    a = Table(d)
    check("a restart the clock makes writes the hour in progress as a partial row (note), the closed one before it",
          len(a.rows) == 2 and a.rows[1][NOTE] == "partial" and a.rows[0][NOTE] == "", a.rows)
    jcsim(d, *FEED_FLAGS, "--health-clean-end", start="2026-11-10 12:21", seconds=2400)   # the clock started again: 12:21 -> 13:01
    b = Table(d)
    check("the next start continues the same file: nothing written over, its first row (the rest of the 12:00 hour) has the version and reset reason",
          len(b.rows) == 4 and b.raw.startswith(a.raw) and b.rows[2][FIRMWARE] == "sim" and b.rows[2][REASON] == "SIMULATED"
          and b.rows[2][HOUR] == a.rows[1][HOUR] and b.rows[3][FIRMWARE] == "", [(r[HOUR], r[FIRMWARE], r[NOTE]) for r in b.rows])
    jcsim(d, *FEED_FLAGS, start="2026-11-10 13:05", seconds=3600)   # 13:05 -> 14:05, then a power cut (no clean end)
    c = Table(d)
    check("a power cut (the run ends with no write): what was written stays, the hour that ended before it is there, the one in progress (14:00-14:05) is lost",
          c.raw.startswith(b.raw) and len(c.rows) == 5 and c.rows[4][HOUR] == b.rows[3][HOUR] and c.rows[4][NOTE] == "" and c.rows[4][FIRMWARE] == "sim",
          [(r[HOUR], r[NOTE], r[FIRMWARE]) for r in c.rows])
    check("... every row whole, one header line at the top only", c.whole_width and c.raw.count(b"\n") == 1 + len(c.rows))


def case_still():
    print("-- still screen")
    d = fresh("still")
    busy = 20000
    err = jcsim(d, *FEED_FLAGS, "--health-busy-ms", str(busy), start="2026-11-10 11:30", seconds=3 * 3600)
    ev = [(int(m.group(1)), int(m.group(3))) for m in re.finditer(r"health-event (\d+) (\d+) waiting=(\d)", err)]   # (uptime ms, waiting)
    pairs = [(a, b) for (a, wa), (b, wb) in zip(ev, ev[1:]) if wa == 1 and wb == 0]
    t = Table(d)
    check("a closed hour waited, then was written (%d such hours in 3 h)" % len(pairs), len(pairs) >= 2 and len(t.rows) >= 2, ev[:4])
    check("... never written before the screen was still: each waited at least the busy time (%d ms), and was written at the first moment after" % busy,
          pairs and all(busy <= b - a < busy + 3000 for a, b in pairs), [(b - a) for a, b in pairs])
    check("... every hour the file got a row for is a whole one: no row lost to the waiting", t.hours() == sorted(t.hours()) and len(set(t.hours())) == len(t.rows))
    d = fresh("still2")
    err = jcsim(d, *FEED_FLAGS, start="2026-11-10 11:30", seconds=3 * 3600)
    check("(the same with a screen always still) no hour waits: written in the step that closed it", "waiting=1" not in err and len(Table(d).rows) >= 2)


def case_schema():
    print("-- the columns changed")
    # an earlier build's columns: the file is kept whole as the previous one, read by its own first line
    d = fresh("schema")
    jcsim(d, *SMALL_FLAGS, "--health-clean-end", start="2026-11-10 11:30", seconds=3000)   # this build's columns, two rows
    first = (d / "fs" / PATH).read_bytes()
    err = jcsim(d, *SMALL_FLAGS, "--health-never", "--verbose", "--health-clean-end", start="2026-11-10 12:21", seconds=3000)   # one more column set
    t, o = Table(d), Table(d, OLD)
    check("a file of other columns: kept whole, byte for byte, as the previous file", o.exists and o.raw == first, (o.size, len(first)))
    check("... a new file starts with the current columns (more of them: nothing was written to the earlier set's)", t.header != o.header and "testNever.min" in t.header and t.whole_width and len(t.rows) >= 1,
          t.header[-12:])
    check("... said in the log, in the clock's words, with both files", W.has("logHealthRecordColumnsChanged", err, "/log/health_record.txt", "/log/health_record.old.txt"), err[-300:])
    second = (d / "fs" / PATH).read_bytes()
    jcsim(d, *SMALL_FLAGS, "--health-clean-end", start="2026-11-10 14:21", seconds=3000)   # back to the first set: changed again
    o2 = Table(d, OLD)
    check("a second change: the previous file is replaced by the one that was current", o2.raw == second, (o2.size, len(second)))
    # the same columns: the file just goes on
    d = fresh("schema_same")
    jcsim(d, *SMALL_FLAGS, "--health-clean-end", start="2026-11-10 11:30", seconds=3000)
    jcsim(d, *SMALL_FLAGS, "--health-clean-end", start="2026-11-10 12:21", seconds=3000)
    check("the same columns: one file, no previous one", Table(d).exists and not (d / "fs" / OLD).exists() and len(Table(d).rows) == 4)
    # an earlier build's JSON lines (2026-12-21's first build wrote them): kept whole as the previous file, then cleaned by each line's hour
    d = fresh("schema_json")
    e = epoch_of(START)
    recent = '{"t":%d,"u":1800,"d":1799,"g":{"testFeed":[1,9,5,3,7]}}' % ((e // 3600 - 5) * 3600)
    older = '{"t":%d,"u":1800,"d":1799,"g":{"testFeed":[1,9,5,3,7]}}' % ((e // 3600 - 24 * (T["HEALTH_KEEP_DAYS"] + 10)) * 3600)
    put(d, PATH, older + "\n" + recent + "\n")
    jcsim(d, *SMALL_FLAGS, start=START, seconds=600)
    o = Table(d, OLD)
    check("a JSON file of the first build: kept as the previous file - and its line older than the retention is dropped (by its own hour)",
          o.raw == (recent + "\n").encode(), o.raw[:200])


def case_unreadable():
    print("-- unreadable files")
    d = fresh("unreadable")
    (d / "fs" / "log").mkdir()
    garbage = bytes([0, 255, 17, 0, 200, 1, 2, 3]) * 40
    (d / "fs" / PATH).write_bytes(garbage)
    err = jcsim(d, *FEED_FLAGS, "--verbose", start="2026-11-10 11:30", seconds=4500)
    check("a file that isn't the record's plain text: moved to /unreadable/, its bytes as they were", (d / "fs" / ASIDE).exists() and (d / "fs" / ASIDE).read_bytes() == garbage)
    t = Table(d)
    check("... and the clock goes on: a new file with a header and whole rows", len(t.rows) >= 1 and t.whole_width and t.rows[0][FIRMWARE] == "sim", t.rows[:1])
    check("... said in the log, in the clock's words, with where it went", W.has("logFileUnreadableMovedAside", err, "/log/health_record.txt", None, "/unreadable/health_record.txt"), err[-300:])
    # a last row cut by a power cut: plain text, kept; the next row starts on a new line
    d = fresh("cut")
    jcsim(d, *FEED_FLAGS, "--health-clean-end", start="2026-11-10 11:30", seconds=3000)
    before = (d / "fs" / PATH).read_bytes()
    cut = b"498420\t\t\t\t\t\t\t3\t9\t5"   # a row with no end and no newline
    put(d, PATH, before + cut)
    jcsim(d, *FEED_FLAGS, start="2026-11-10 12:21", seconds=3000)
    raw = (d / "fs" / PATH).read_bytes()
    check("a file whose last row was cut (a power cut mid-write): kept as it was, the next row on a new line, never joined to it",
          raw.startswith(before + cut + b"\n") and raw.split(b"\n")[len(before.split(b"\n")) - 1] == cut, raw[-200:])
    check("... nothing set aside for that, and the header unchanged at the top", not (d / "fs" / ASIDE).exists() and raw.split(b"\n")[0] == before.split(b"\n")[0])


def case_age():
    print("-- (a) the age clean-up")
    keep = T["HEALTH_KEEP_DAYS"]
    head = header_line(SMALL_FLAGS)
    h0 = hour_of(START)
    old_hours = keep * 24
    rows = [(h0 - 900, "M0"), ("garbage", "M1"), (None, "M2"), (h0 - old_hours - 1, "M3"), (h0 - old_hours, "M4"), (None, "M5"), (h0 - 300, "M6"), (h0 - 1, "M7")]

    def text(rs):
        return head + "\n" + "".join((("" if h is None else str(h)) if h != "garbage" else "not a row at all") + "\t\t\t\t\t\t\t" + m + "\n" for h, m in rs)

    d = fresh("age1")
    put(d, PATH, text(rows))
    put(d, OLD, text([(h0 - 2000, "O0"), (h0 - old_hours - 5, "O1"), (h0 - old_hours + 5, "O2")]))
    err = jcsim(d, *SMALL_FLAGS, "--verbose", start=START, seconds=600, step=60)
    t, o = Table(d), Table(d, OLD)
    check("rows older than %d days go, by their own hour: 31 days dropped, exactly 30 kept; a row with no hour follows the dated row before it; a line that is no row goes" % keep,
          markers(t) == ["M4", "M5", "M6", "M7"], markers(t))
    check("... the header stays, byte for byte, the kept rows untouched", t.raw == (head + "\n" + "".join(l + "\n" for l in text(rows).split("\n")[1:] if l.endswith(("M4", "M5", "M6", "M7")))).encode(), t.raw[:300])
    check("... the previous file the same: its older rows gone, the newer one kept", markers(o) == ["O2"], markers(o))
    cl = events(err, "clean")
    e0 = epoch_of(START)
    check("... done at the first look after the start (within %d steps - not waiting for the daily moment), one rewrite for each file" % 6,
          len(cl) == 2 and all(0 <= u - e0 <= 6 * 60 for u, _ in cl), cl)
    check("... said in the log with the sizes", W.has("logHealthRecordCleaned", err, "/log/health_record.txt", keep), err[-400:])
    check("... nothing waiting at the end", end_state(err)[0] == 0, err[-100:])

    d = fresh("age2")
    put(d, PATH, text([(h0 - 3, "M0"), (h0 - 2, "M1")]))
    put(d, OLD, text([(h0 - 2000, "O0"), (h0 - 1500, "O1")]))
    jcsim(d, *SMALL_FLAGS, start=START, seconds=600, step=60)
    check("a previous file with no row left is removed, not left empty; the current one with only recent rows is not touched", not (d / "fs" / OLD).exists() and markers(Table(d)) == ["M0", "M1"])
    check("... and no copy left behind", not any(p.name.endswith(".tmp") for p in (d / "fs" / "log").iterdir()))


def case_daily():
    print("-- (b) once a day, at the time the clock says")
    purge = T["HEALTH_PURGE_AT_MINUTES"]
    start = before_moment()   # in the hour before the clean-up's hour, 10 minutes before it begins
    # the other fixed moments of the clock, asked of the full simulator (docs/health_record.md lists them all)
    c = _jcsim_ask(CLOCK_EXE, "--tunables")
    at, spread, late = c["AUTO_INSTALL_AT_MINUTES"], c["AUTO_INSTALL_SPREAD_MINUTES"], c["AUTO_INSTALL_LATE_MINUTES"]
    window = (at - spread, at + spread + late)
    clear = 20
    check("the moment (%s) is not midnight, not on a full or half hour" % hhmm(purge), purge % 30 != 0 and purge != 0)
    check("... at least %d minutes from midnight on either side and from the full hour's own row" % clear,
          clear <= purge <= 24 * 60 - clear and min(purge % 60, 60 - purge % 60) >= clear, purge)
    check("... at least %d minutes clear of the night's update window (%s-%s: its time, its spread, the late ones)" % (clear, hhmm(window[0]), hhmm(window[1])),
          purge >= window[1] + clear or purge <= window[0] - clear, (purge, window))
    head = header_line(SMALL_FLAGS)
    h3 = hour_of(start)
    d = fresh("daily")
    kept_hours = T["HEALTH_KEEP_DAYS"] * 24
    put(d, PATH, head + "\n" + "".join("%d\t\t\t\t\t\t\tM%d\n" % (h3 - kept_hours + i, i) for i in range(kept_hours)))   # one row an hour for the retention before; the first is the retention old until 04:00
    days = 3
    err = jcsim(d, *SMALL_FLAGS, "--verbose", start=start, seconds=days * 86400, step=60)
    runs, cleans = events(err, "run"), events(err, "clean")
    check("one clean-up a local day, each at the moment (%s) and at no other - not at midnight, not before it on the first day (the clock started before it)" % hhmm(purge),
          len(runs) == days and all(m == hhmm(purge) for _, m in runs), runs)
    days_seen = {(u + 2 * 3600) // 86400 for u, _ in runs}   # the settings' zone (UTC+2 in November)
    check("... on %d different days" % days, len(days_seen) == days, runs)
    check("... and each rewrote the file (the oldest day's rows had aged out), within 3 steps of that moment and at no other time",
          len(cleans) == days and all(0 <= u - r <= 3 * 60 for (u, _), (r, _) in zip(cleans, runs)), (cleans, runs))
    t = Table(d)
    hrs = t.hours()
    check("... the rows left are the last %d days' (the oldest within the retention), in order" % T["HEALTH_KEEP_DAYS"],
          hrs == sorted(hrs) and hrs[0] >= hrs[-1] - 24 * T["HEALTH_KEEP_DAYS"] - 24 and hrs[0] == h3 + 1 + (days - 1) * 24 - kept_hours, (hrs[0], hrs[-1]))
    # no write at the moment itself when nothing is old: 2 more days with only recent rows
    d = fresh("daily2")
    put(d, PATH, head + "\n" + "".join("%d\t\t\t\t\t\t\tM%d\n" % (h3 - 100 + i, i) for i in range(100)))
    err = jcsim(d, *SMALL_FLAGS, start=start, seconds=2 * 86400, step=60)
    check("a clean-up with nothing old writes nothing: it ran each day (%d times), the file never rewritten" % len(events(err, "run")), len(events(err, "run")) == 2 and not events(err, "clean"), err[-300:])


def case_cap():
    print("-- (c) the cap")
    cap = T["HEALTH_RECORD_MAX_BYTES"]
    head = header_line(SMALL_FLAGS)
    h0 = hour_of(START)
    keep_hours = T["HEALTH_KEEP_DAYS"] * 24
    first_h = h0 - (keep_hours - 10)   # (the oldest filler row: just within the retention)
    rows_wanted = keep_hours - 40   # the filled file holds this many hourly rows: all within the retention, ending before the run's own
    body = "x" * (cap // rows_wanted - 9)
    one = lambda h: "%d\t%s\n" % (h, body)   # noqa: E731 - one filler row, long enough that rows_wanted of them fill the cap

    def filled(total_target, first_hour):
        s = head + "\n"
        h = first_hour
        while len(s.encode()) + len(one(h)) <= total_target - 100:
            s += one(h)
            h += 1
        pad = total_target - len(s.encode())
        return s + ("%d\t" % h + "y" * (pad - len(str(h)) - 2) + "\n"), h

    # 1. a previous file exists: it goes first, the current one is not rewritten
    d = fresh("cap1")
    cur, last = filled(cap - 4000 - 20, first_h)
    old = filled(4000, first_h)[0]
    check("(the filled file's rows are within the retention and before the run's own: the age clean-up has nothing to do)", last < h0 - 2, (last, h0))
    put(d, PATH, cur)
    put(d, OLD, old)
    err = jcsim(d, *SMALL_FLAGS, "--verbose", "--health-watch-size", start=START, seconds=2 * 3600, step=60)
    t = Table(d)
    most = int(re.search(r"health-size most=(\d+)", err).group(1))
    check("both files together at the cap's edge: the previous file goes first (removed), the current one is not rewritten", not (d / "fs" / OLD).exists() and not events(err, "clean"), (events(err, "clean"), (d / "fs" / OLD).exists()))
    check("... the rows appended meanwhile are all there, after the old ones unchanged", t.raw.startswith(cur.encode()) and len(t.rows) == len(cur.splitlines()) - 1 + 2, (len(t.rows), len(cur.splitlines())))
    check("... the two files never held more than the cap (%d of %d)" % (most, cap), most <= cap, most)
    check("... said in the log", W.has("logHealthRecordTrimmedToCap", err, "/log/health_record.old.txt"), err[-300:])
    # 2. no previous file: the oldest rows of the current one are dropped (a rewrite), the newest kept
    d = fresh("cap2")
    cur, last = filled(cap - 20, first_h)
    put(d, PATH, cur)
    err = jcsim(d, *SMALL_FLAGS, "--verbose", "--health-watch-size", start=START, seconds=3 * 3600, step=60)
    t = Table(d)
    most = int(re.search(r"health-size most=(\d+)", err).group(1))
    hrs = t.hours()
    check("one file at the cap: the next row makes it trim - the oldest rows dropped in one rewrite (%d rows left of %d)" % (len(hrs), len(cur.splitlines()) - 1),
          len(events(err, "clean")) == 1 and hrs[0] > first_h and t.size < cap, (events(err, "clean"), hrs[:2], t.size))
    check("... the newest rows are the ones kept - the filled file's last, then the rows of the run (3 of them) - consecutive, none lost, none twice",
          hrs[-4] == last and hrs[-3:] == [h0, h0 + 1, h0 + 2] and all(b - a == 1 for a, b in zip(hrs[:-3], hrs[1:-3])), (hrs[-6:], last))
    check("... the two files never held more than the cap (%d of %d)" % (most, cap), most <= cap, most)
    check("... the header stayed at the top", t.raw.startswith(head.encode() + b"\n") and t.raw.count(head.encode()) == 1)
    # 3. a restart while the file is over: its rows are written first (a few over the cap at most)
    d = fresh("cap3")
    put(d, PATH, filled(cap - 20, first_h)[0])
    jcsim(d, *SMALL_FLAGS, "--health-clean-end", start=START, seconds=1200, step=60)
    t = Table(d)
    check("a restart with a row waiting at the cap: the row is written (never lost), the file a few bytes over at most", t.rows[-1][FIRMWARE] == "sim" and cap < t.size <= cap + T["HEALTH_ROW_TYPICAL_MAX_BYTES"] * 2, (t.size, cap))
    err = jcsim(d, *SMALL_FLAGS, "--verbose", "--health-watch-size", start="2026-11-10 12:00", seconds=7200, step=60)
    t2 = Table(d)
    check("... and the next start trims it back within the cap", t2.size <= cap and t2.size < t.size and t2.raw.startswith(head.encode()), (t.size, t2.size))


def case_reserve():
    print("-- the room it asks the picture library to keep (growthLeft)")
    cap = T["HEALTH_RECORD_MAX_BYTES"]
    d = fresh("reserve")
    g0 = end_state(jcsim(d, *SMALL_FLAGS, start=START, seconds=600))[1]
    check("with no file: twice the cap (the file at its cap AND the copy a clean-up makes of it) and a little for the rows waiting",
          2 * cap <= g0 <= 2 * cap + 16 * 1024, (g0, cap))
    jcsim(d, *SMALL_FLAGS, "--health-clean-end", start=START, seconds=7500)   # a few rows
    cur = (d / "fs" / PATH).stat().st_size
    put(d, OLD, b"x" * 5000)
    put(d, PATH + ".tmp", b"y" * 3000)   # a copy a cut-short clean-up left: counts until the next start removes it
    g1 = end_state(jcsim(d, *SMALL_FLAGS, "--health-clean-end", start="2026-11-10 14:30", seconds=60))[1]
    cur2 = (d / "fs" / PATH).stat().st_size
    check("with files: less by what they hold (the file %d + the previous one 5000 B; the stray copy is removed at the start)" % cur, g1 == g0 - cur2 - 5000, (g0, g1, cur, cur2))


def case_failed():
    print("-- (d) a clean-up that cannot finish")
    head = header_line(SMALL_FLAGS)
    h0 = hour_of(START)
    keep = T["HEALTH_KEEP_DAYS"]
    first = T["HEALTH_WRITE_RETRY_FIRST_MS"] / 1000
    start_text = head + "\n" + "".join("%d\t\t\t\t\t\t\tM%d\n" % (h, i) for i, h in enumerate([h0 - 24 * keep - 50, h0 - 24 * keep - 2, h0 - 5, h0 - 4]))
    # held open for the whole run: the rename over it is refused
    d = fresh("failed1")
    put(d, PATH, start_text)
    err = jcsim(d, *SMALL_FLAGS, "--verbose", "--health-hold-open-s", "500", start=START, seconds=400)
    check("the copy cannot replace the file (it is open elsewhere): the file is as it was, byte for byte, and no half copy is left behind",
          (d / "fs" / PATH).read_bytes() == start_text.encode() and not (d / "fs" / (PATH + ".tmp")).exists())
    check("... the reason is in the log, in the clock's words, with what failed and its error number",
          W.has("logOperationFailing", err, W.text("logHealthRecordCleanStreakName")) and W.has("logOperationFailedErrorAndFlashFree", err, W.text("logHealthRecordCleanStepRenamingCopy")), err[-400:])
    check("... still reported as waiting at the end of the run (the clock's /api/status writesWaiting)", end_state(err)[0] == 1, err[-100:])
    # a hold of 100 s: the first tries fail, the wait doubling, and then it works
    d = fresh("failed2")
    put(d, PATH, start_text)
    err = jcsim(d, *SMALL_FLAGS, "--verbose", "--health-hold-open-s", "100", start=START, seconds=600)
    t = Table(d)
    check("when the file is free again the clean-up is done: the old rows gone, the others kept", markers(t)[:2] == ["M2", "M3"], markers(t))
    ev = [(int(m.group(1)), int(m.group(3))) for m in re.finditer(r"health-event (\d+) (\d+) waiting=(\d)", err)]
    start_ms = ev[0][0] if ev else 0
    gone = [b for b, w in ev if w == 0 and b > start_ms]
    check("... it was waiting from the start and tried again by itself: done between the file's freeing (100 s) and the wait that was then running (%d s doubling: at most 3 tries later)" % first,
          ev and ev[0][1] == 1 and gone and 100 * 1000 <= gone[0] - start_ms <= (100 + first * 5) * 1000, (ev[:3], start_ms))
    check("... 'works again' in the log, after the failing", W.last_at("logOperationWorksAgainAfterFailedAttempts", err, W.text("logHealthRecordCleanStreakName")) > W.last_at("logOperationFailing", err, W.text("logHealthRecordCleanStreakName")) >= 0, err[-500:])


def case_first():
    print("-- (e) the first look after a start")
    head = header_line(SMALL_FLAGS)
    h0 = hour_of(START)
    purge = T["HEALTH_PURGE_AT_MINUTES"]
    keep = T["HEALTH_KEEP_DAYS"]
    fresh_rows = head + "\n" + "".join("%d\t\t\t\t\t\t\tM%d\n" % (h0 - 30 + i, i) for i in range(30))
    for start, tag, runs_expected in (("2026-11-10 11:30", "after the daily moment", 1), (before_moment(), "before the daily moment", 0)):
        d = fresh("first1")
        put(d, PATH, fresh_rows)
        err = jcsim(d, *SMALL_FLAGS, start=start, seconds=600, step=60)
        check("(%s) nothing old: nothing written - the file is the same bytes" % tag, (d / "fs" / PATH).read_bytes() == fresh_rows.encode() and not events(err, "clean"))
        check("(%s) the day's clean-up is looked at once at the start if its moment is past, and not before: %d run" % (tag, runs_expected), len(events(err, "run")) == runs_expected, events(err, "run"))
    # an old row at the start: cleaned at once, whatever the hour
    h3 = hour_of(before_moment())
    d = fresh("first2")
    put(d, PATH, head + "\n" + "%d\t\t\t\t\t\t\tM0\n" % (h3 - 24 * keep - 3) + "%d\t\t\t\t\t\t\tM1\n" % (h3 - 5))
    err = jcsim(d, *SMALL_FLAGS, start=before_moment(), seconds=600, step=60)
    cl = events(err, "clean")
    e3 = epoch_of(before_moment())
    check("an old row at the start: cleaned at once (within 3 steps of the start, long before the daily moment %s)" % hhmm(purge),
          len(cl) == 1 and 0 <= cl[0][0] - e3 <= 3 * 60 and markers(Table(d)) == ["M1"], (cl, markers(Table(d))))


def case_retention():
    print("-- 40 days in a run")
    days = T["HEALTH_KEEP_DAYS"] + 10
    d = fresh("retention")
    err = jcsim(d, *SMALL_FLAGS, "--health-clean-end", "--health-watch-size", start=START, seconds=days * 86400, step=300)
    t = Table(d)
    hrs = t.hours()
    cl = events(err, "clean")
    check("%d days of hourly rows: the oldest kept is within the retention (and at most a day more)" % days,
          hrs[-1] - hrs[0] <= 24 * T["HEALTH_KEEP_DAYS"] + 24 and hrs[-1] - hrs[0] >= 24 * T["HEALTH_KEEP_DAYS"] - 1, (hrs[0], hrs[-1], len(hrs)))
    check("... the hours consecutive, every row whole", all(b - a == 1 for a, b in zip(hrs, hrs[1:])) and t.whole_width)
    check("... one clean-up a day once the first row is old: %d rewrites for %d days past the retention" % (len(cl), days - T["HEALTH_KEEP_DAYS"]),
          abs(len(cl) - (days - T["HEALTH_KEEP_DAYS"])) <= 1 and len({u // 86400 for u, _ in cl}) == len(cl), cl[:3])
    most = int(re.search(r"health-size most=(\d+)", err).group(1))
    print("   (information: %d rows, %d bytes in the file, %d bytes the most both files held)" % (len(hrs), t.size, most))


CASES = {"statistics": case_statistics, "unsynced": case_unsynced, "restart": case_restart, "still": case_still,
         "schema": case_schema, "unreadable": case_unreadable, "age": case_age, "daily": case_daily, "cap": case_cap,
         "reserve": case_reserve, "failed": case_failed, "first": case_first, "retention": case_retention}


def main():
    global T, W
    sys.stdout.reconfigure(encoding="utf-8")
    T = jcsim_tunables(EXE)
    W = ClockWords(jcsim_texts(EXE), missing=lambda name: check("the clock lists its words for '%s'" % name, False))
    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
    for name, fn in CASES.items():
        if only in (None, name):
            fn()
    print("health record test: " + ("ALL CORRECT" if not fails else "%d FAILED" % fails))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
