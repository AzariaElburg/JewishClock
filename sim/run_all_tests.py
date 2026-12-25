"""
Every test without the clock, in one go - before every release (CLAUDE.md).

    C:/pio3/jc_clean/venv/Scripts/python sim/run_all_tests.py --from 2.1.2 [--package FILE] [--port-offset 100] [--skip NAME ...]
        [--only GROUP|STEP[:PART] ...] [--one-by-one]

First the builds (firmware, package, jcsim, jcclock for the current code), then
four groups side by side, each with its own clocks and ports (names: the user,
2026-11-11):
  display    - what the screen shows, on the screen simulator's simulated time:
               prayer (rain/dew), brightness (light learning), show-windows and
               show-combos (when the Shabbat slides show), retry (downloads down),
               dates (against the real clock's screenshots - replay_moments.py,
               no change allowed but flames)
  web-ui     - every control of the web pages in a browser, followed to the
               clock's screen, and the family's path: a clock at --from with their
               data, updated over its own Wi-Fi to this run's package, their old
               backup restored (web_ui.py, section from_family)
  resilience - what the clock does when things go wrong: Wi-Fi, power, services,
               damaged or full flash, bad updates (resilience.py, several at a time)
  simulator-validity - the simulator's web answers against the
               real clock's recorded ones (compare_web.py)
--only picks a group, a step or a part: display, prayer:"abroad request",
web-ui:chains.24_hour, resilience:light, show-combos:shabbat3 ...
Needs: the --from version's build in C:/pio3/jc_clean/sim/versions/ (build_clock.py
--tree).
Summary: C:/pio3/jc_clean/sim/all_tests/<time>.txt
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sim"))
from sim_ports import ports  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "utils"))
from local_dirs import SIM_EXE, CLOCK_EXE, SIM_BUILD, SIM_VERSIONS  # noqa: E402 - never a copy of these paths
import web_files  # noqa: E402 - remove_tree: read-only folders (copied out of OneDrive) removed, never left behind
PY = "C:/pio3/jc_clean/venv/Scripts/python"
OUT = Path("C:/pio3/jc_clean/sim/all_tests")
PIO = [str(Path.home() / ".pioarduino/venv/Scripts/pio.exe"), "run", "-c", "pioarduino.ini"]


DRILL_JOBS = 6   # resilience tests side by side (resilience.py --jobs) - measured 2026-11-11, see CLAUDE.md
UI_JOBS = 4      # web-ui lanes (web_ui.py --jobs), each its own clock and browser (3 until 2026-11-15)
# The screen simulator's tests run as fast as the PC allows; below normal priority (inherited by
# their jcsim processes) so they never slow the real-time clocks beside them (resilience, web-ui, simulator-validity).
LOW = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
# What --only can pick inside a step: how to pass it on.
PART_ARGS = {
    "prayer": lambda parts: ["--only"] + parts,
    "show-windows": lambda parts: ["--only"] + parts,
    "show-combos": lambda parts: ["--only"] + parts,
    "retry": lambda parts: ["--only"] + parts,
    "dates": lambda parts: ["--only"] + parts,
    "resilience": lambda parts: ["--only"] + parts,
    "web-ui": lambda parts: ["--only", ",".join(parts)],
}
GROUPS = {"build": ["build-firmware", "package", "build-jcsim", "build-clock", "build-tests"],
          "display": ["prayer", "brightness", "own-calculations-vs-hebcal", "show-windows", "show-combos", "retry", "status-slide", "screen-edges", "moved-dates", "local-customs", "dates", "random-moments", "midnight", "secret-guards", "psram-stand-in", "fs-stand-in", "http-client-stand-in", "watchdog-freeze", "health-record", "usb-rescue"],
          "web-ui": ["web-ui"], "resilience": ["resilience"], "simulator-validity": ["simulator-validity"]}
STEPS = [s for g in GROUPS.values() for s in g]
GROUP_OF = {s: g for g, ss in GROUPS.items() for s in ss}


# --esp-load: the share of one PC core that makes a simulated clock as quick as the ESP32 (2026-11-30, the user:
# load the simulated chip, not the laptop). Measured: the family's clock answered /api/events/list in 59-83 ms,
# /api/config 54-80, /api/images/room 485 (reference/visit-2026-11-27 page.har, ~15 ms of it Wi-Fi); the
# simulator at full speed 4.5 / 3 / 16 ms - about 20x quicker.
ESP_CPU_PERCENT = 5.0
UPTIME_STARTS = {"half": 2 ** 31 - 5 * 60 * 1000, "wrap": 2 ** 32 - 5 * 60 * 1000,
                 "1000y": 1000 * 365 * 86400 * 1000}


def counting_build_as_version():
    """Code coverage: a clock that updates to this version runs C:/pio3/jc_clean/sim/versions/<version>/
    jcclock.exe (sim_clock_main.cpp exeFor()) - the normal build, which counts nothing: every line
    run only after an update looked never run (2026-11-17, the update drills start from an older
    version). For the run, the counting build stands there; put back after. Returns the undo."""
    sys.path.insert(0, str(ROOT / "sim"))
    import build_clock
    dest = build_clock.VERSIONS / build_clock.version() / "jcclock.exe"
    if "-" not in dest.parent.name:
        print("coverage: %s is a release's build - left as it is; lines after an update to it count nothing" % dest)
        return None
    keep = dest.with_name("jcclock.exe.normal")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not keep.exists():
        dest.replace(keep)
    shutil.copy2(build_clock.OUT / "jcclock.exe", dest)

    def undo():
        if keep.exists():
            keep.replace(dest)
        else:
            dest.unlink(missing_ok=True)
    return undo


KEEP_RUNS = 10   # each group's newest run folders kept; the older ones removed at the start of a run


MAX_AGE_DAYS = 14   # anything the tests leave, older than this, removed (the safety net below)

# Logs outlive their run folders (the user, 2026-12-10: a 3-day loop's failures could be looked into only in its
# last 10 runs). Before anything below is removed, its log-like files go into one zip per day per folder in
# ARCHIVE (pictures, page files, programs, packages: made again by any build - left out). ~1 MB per run zipped.
ARCHIVE = Path("C:/pio3/jc_clean/archive")
ARCHIVE_DAYS = 90   # an archive day older than this is removed
LOG_KINDS = {".log", ".txt", ".json", ".out", ".csv", ".hdr", ".md", ".html", ".xlsx"}


def archive_logs(entry):
    """entry's log-like files (entry: a run folder or a file) added to ARCHIVE/<its folder>/<its day>.zip, under
    their path from that folder. Already there: not again (a folder Windows didn't let go of is met again)."""
    try:
        files = [entry] if entry.is_file() else [p for p in entry.rglob("*") if p.is_file()]
        files = [p for p in files if p.suffix.lower() in LOG_KINDS]
        if not files:
            return
        day = time.strftime("%Y%m%d", time.localtime(entry.stat().st_mtime))
        zpath = ARCHIVE / entry.parent.name / (day + ".zip")
        zpath.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zpath, "a", zipfile.ZIP_DEFLATED) as z:
            have = set(z.namelist())
            for p in files:
                name = p.relative_to(entry.parent).as_posix()
                if name not in have:
                    z.write(p, name)
    except OSError as e:   # a log not kept is no reason to stop a run - said, and the entry stays for next time
        print("archive: %s not archived (%s) - left in place" % (entry, e), flush=True)
        raise


KEPT = Path("C:/pio3/jc_clean/kept")   # a failure's evidence (night_loop.py keep_failure, 2026-12-14): never pruned, never archived away


def remove_after_archive(entry):
    if KEPT in entry.parents or entry == KEPT:   # 2026-12-14: removed only after 10 days or with the user's approval
        return
    try:
        archive_logs(entry)
    except OSError:
        return
    if entry.is_dir():
        # web_files.remove_tree: folders copied out of OneDrive (Data/images, Data/custom) keep its read-only mark, which
        # shutil.rmtree(ignore_errors=True) silently left standing - ~300,000 empty folders (1,700 run folders in each of
        # resilience and web_ui, 2026-12-20) that every run listed and tried again, ~5 minutes of each pass. A few
        # tries (a program that just ended may hold a file for a moment); one that still won't go is said, never silent.
        try:
            web_files.remove_tree(entry, tries=3)
        except OSError as e:
            print("prune: %s not removed (%s) - left for the next run" % (entry, e), flush=True)
    else:
        entry.unlink(missing_ok=True)


def prune_archive():
    limit = time.time() - ARCHIVE_DAYS * 86400
    for z in ARCHIVE.glob("*/*.zip"):
        if z.stat().st_mtime < limit:
            z.unlink(missing_ok=True)


# Run folders with nothing in them but empty folders: what the prune before 2026-12-20 left behind when it could not
# remove a read-only folder (see remove_after_archive) - 3,400 of them, ~300,000 folders, found again by every run's
# listing and walking (~5 minutes a pass). They hold nothing to archive, and removing what exists is the user's decision
# (never the prune's own): they are noted here - folder -> its own date when noted - and passed over without a walk.
# Once the user says so: `python -c "import sys; sys.path.insert(0, 'sim'); import run_all_tests as r; r.prune_old_runs(True)"`
# removes them (prune_old_runs(remove_leftovers=True)).
LEFTOVERS = Path("C:/pio3/jc_clean/sim/prune_leftovers.json")
LEFTOVER_GROUPS = ("resilience", "web_ui")   # the run-folder groups (their folders are named by the start time)


def load_leftovers():
    try:
        return json.loads(LEFTOVERS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}   # none noted yet (or unreadable): found again by one walk


def save_leftovers(found):
    """Only the folders still there. Written whole through a file of its own (a second run may be writing too)."""
    alive = {k: v for k, v in found.items() if (LEFTOVERS.parent / k).is_dir()}
    try:
        tmp = LEFTOVERS.with_name("%s.%d.tmp" % (LEFTOVERS.name, os.getpid()))
        tmp.write_text(json.dumps(alive, sort_keys=True, indent=0), encoding="utf-8")
        os.replace(tmp, LEFTOVERS)
    except OSError as e:
        print("prune: the list of leftover folders not saved (%s) - the next run walks them again" % e, flush=True)


def is_leftover(group, entry, found):
    """True when `entry` (a run folder of `group`) holds no file anywhere - noted in `found` (a second run: its date
    unchanged since noted = no walk). Stops at the first file of any other folder, so a real run folder costs nothing."""
    key = "%s/%s" % (group, entry.name)
    try:
        mtime = entry.stat().st_mtime
    except OSError:
        return False
    if found.get(key) == mtime:
        return True
    for _, _, files in os.walk(entry):
        if files:
            found.pop(key, None)
            return False
    found[key] = mtime
    return True


def prune_old_runs(remove_leftovers=False):
    """The groups' old run folders (2026-11-21: 600 of them, 19 GB, filled the PC's disk mid-run). Kept: the
    newest KEEP_RUNS of each - their durations.json orders the next run's drills.
    Then a safety net by age (2026-12-01: the disk at 99%; all_tests - a package per run - and night/ were never
    cleaned, back to 2026-11-06): every entry of the folders the tests write into, older than MAX_AGE_DAYS, goes -
    whatever any other rule kept - except the newest KEEP_RUNS of each folder. Also cov's coverage runs. Never:
    sim/versions (releases' builds), dist (the packages, sources and build kits of releases), reference/ (can't be
    made again), sim/work (it may hold captures of the real clock - moments.py - that can't be made again).
    Run folders of only empty folders (LEFTOVERS) are passed over - removed only with remove_leftovers."""
    found = load_leftovers()
    for d in (Path("C:/pio3/jc_clean/sim/resilience"), Path("C:/pio3/jc_clean/sim/web_ui")):
        if not d.is_dir():
            continue
        for old in sorted((x for x in d.iterdir() if x.is_dir()), reverse=True)[KEEP_RUNS:]:
            if is_leftover(d.name, old, found):
                if remove_leftovers:
                    remove_after_archive(old)
                continue
            remove_after_archive(old)
    limit = time.time() - MAX_AGE_DAYS * 86400

    def touched_since(p):
        """Anything in p written after `limit` (a folder's own date changes only when an entry right in it does -
        a test writing deeper keeps an old-dated folder in use). Stops at the first one."""
        if p.stat().st_mtime >= limit:
            return True
        if p.is_dir():
            for root, dirs, files in os.walk(p):
                for n in dirs + files:
                    try:
                        if os.stat(os.path.join(root, n)).st_mtime >= limit:
                            return True
                    except OSError:
                        pass
        return False

    for d in (Path("C:/pio3/jc_clean/sim/all_tests"), Path("C:/pio3/jc_clean/sim/resilience"), Path("C:/pio3/jc_clean/sim/web_ui"),
              Path("C:/pio3/jc_clean/night"), Path("C:/pio3/jc_clean/cov")):
        if not d.is_dir():
            continue
        entries = sorted(d.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in entries[KEEP_RUNS:]:
            if d.name in LEFTOVER_GROUPS and old.is_dir() and is_leftover(d.name, old, found):
                if remove_leftovers:
                    remove_after_archive(old)
                continue   # (never walked again here either)
            if not touched_since(old):
                remove_after_archive(old)
    save_leftovers(found)
    prune_archive()


DISPLAY_STREAMS = 4   # the screen tests' streams side by side (display_lane)
SUMMARY_NAME = re.compile(r"^\d{8}_\d{6}_\d+\.txt$")   # a run's summary in OUT (its steps' logs and notes are other names)
PACKAGE_VERSION = re.compile(r"JewishClock-update-(\S+?)\.jcupdate")   # the build a summary belongs to (its package line)
DISPLAY_SECONDS_GUESS = 60   # a step never timed: this long (its build kind and every other have no record of it)


def build_kind(version):
    """What kind of build a version name is: "" (the plain one), "-quick", "-quick-both" (words + numbers), "-real"...
    The words and numbers builds take some steps several times as long (status-slide 466 s against 120), so their
    seconds are no guide for another kind."""
    m = re.search(r"-(?:quick|real)", version)
    return version[m.start():] if m else ""


def display_seconds(version, names, newest=3):
    """Seconds each display step takes: the middle of its last `newest` passes in the newest earlier runs of the same
    kind of build (the summaries in OUT - PASS lines only, a failed step's time says nothing). A step with no record
    of this kind: the middle of its seconds in any kind, else DISPLAY_SECONDS_GUESS."""
    kind = build_kind(version)
    same, anyone, runs = {}, {}, 0
    try:
        summaries = sorted((p for p in OUT.glob("2*_*.txt") if SUMMARY_NAME.match(p.name)), reverse=True)[:300]
    except OSError:
        summaries = []
    for p in summaries:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = PACKAGE_VERSION.search(text)
        same_kind = bool(m) and build_kind(m.group(1)) == kind
        for name, s in re.findall(r"^PASS display\s+(\S+)\s+(\d+) s", text, re.M):
            for found in ([same] if same_kind else []) + [anyone]:
                if len(found.setdefault(name, [])) < newest:
                    found[name].append(int(s))
        runs += same_kind
        if runs >= 12:
            break

    def middle(values):
        return sorted(values)[len(values) // 2]
    return {n: middle(same[n]) if same.get(n) else middle(anyone[n]) if anyone.get(n) else DISPLAY_SECONDS_GUESS for n in names}


def firmware_failure_notes(run_name, out):
    """A firmware build that fails leaves what it needs to be diagnosed (2026-12-13: a GFX header warning failed one
    build; the repeat passed with the same inputs, so the cause was not in the log). Written beside the run's log:
    the checksums of the headers the failing error names, the build-related programs running at the time (another
    build or test beside it would show as a clash), and the dependency record of the file that failed."""
    import hashlib
    import re
    from local_dirs import FIRMWARE_BUILD
    notes = []
    # the headers the compiler named ("path.h:line:col"; a path may hold spaces, as the screen library's does)
    for path in sorted({str(Path(p)) for p in re.findall(r"([A-Za-z]:[/\\][^\r\n]*?\.(?:h|hpp))(?=:\d+)", out)}):
        p = Path(path)
        try:
            notes.append("%s  %s" % (hashlib.sha256(p.read_bytes()).hexdigest()[:16], path))
        except OSError as e:
            notes.append("unreadable %s: %s" % (path, e))
    try:
        listing = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=60).stdout
        names = {"python.exe", "pio.exe", "xtensa-esp32s3-elf-g++.exe", "cc1plus.exe", "jcsim.exe", "jcclock.exe"}
        notes.append("running: " + ", ".join(sorted({l.split(",")[0].strip('"') for l in listing.splitlines()
                                                     if l.split(",")[0].strip('"') in names})))
    except (OSError, subprocess.SubprocessError) as e:
        notes.append("running: not listed (%s)" % e)
    failed = re.findall(r"([A-Za-z0-9_]+\.cpp)\.o\]", out)   # the source file(s) the build named as failing
    for dep in [p for name in failed for p in (FIRMWARE_BUILD / "esp32s3" / "src").glob(name + ".*")]:
        notes.append("dep record %s: %d bytes, written %s" % (dep.name, dep.stat().st_size,
                                                            time.strftime("%H:%M:%S", time.localtime(dep.stat().st_mtime))))
    (OUT / (run_name + "_build-firmware_notes.txt")).write_text("\n".join(notes) + "\n", encoding="utf-8")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from time_relay import ensure_relay
    print("the test clocks' time server: 127.0.0.1:%d (sim/time_relay.py)" % ensure_relay(), flush=True)
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", required=True, help="the family's version (web-ui's from_family starts there), e.g. 2.1.2")
    ap.add_argument("--package", help="the package from_family installs (default: one made from this run's build)")
    ap.add_argument("--port-offset", type=int, default=0)
    ap.add_argument("--skip", nargs="*", default=[], action="extend")   # given twice: both lists (the night loop adds "display")
    ap.add_argument("--no-extreme", action="store_true",
                    help="leave out what mainly tests cases the family's clock won't meet (PSRAM all but full, a 300-event "
                         "import): resilience low_memory / events_many, the PSRAM stand-in check (the user, 2026-11-30)")
    ap.add_argument("--coverage", metavar="DIR", help="code coverage (2026-11-16): the simulators built with --coverage first "
                    "(sim/build.py, build_clock.py), the builds skipped; each test's counts in DIR/<test>/ - sim/coverage_report.py")
    ap.add_argument("--only", nargs="*", help="GROUP, STEP or STEP:PART (e.g. display resilience:light web-ui:chains.24_hour); "
                                              "the builds always run (--skip them if they're done)")
    ap.add_argument("--stress", action="store_true", help="6 web-ui lanes and 10 drills side by side - a loaded machine")
    ap.add_argument("--esp-load", nargs="?", const=ESP_CPU_PERCENT, type=float, metavar="PERCENT",
                    help="every simulated clock at an ESP32's speed: at most PERCENT of one PC core (default %(const)s) - "
                         "load on the simulated chip, not on this PC; the usual number side by side")
    ap.add_argument("--one-by-one", action="store_true", help="the groups one after another (as before 2026-11-11)")
    ap.add_argument("--uptime-start", choices=sorted(UPTIME_STARTS),
                    help="every simulated clock starts as if already up that long (2026-11-14): half = 5 min before "
                         "24.8 days (2^31 ms), wrap = 5 min before 49.7 days (2^32 ms), 1000y = a thousand years. "
                         "The clock must run for years without a restart; this finds what a fresh clock never shows")
    ap.add_argument("--millis-wrap", action="store_const", const="wrap", dest="uptime_start", help="= --uptime-start wrap")
    ap.add_argument("--seed", type=int, help="the run's random choices (2026-11-20: which web-ui sections share a lane and "
                                             "their order, the drills' start order) - given: that run again; else a new one, printed")
    a = ap.parse_args()
    prune_old_runs()
    seed = a.seed if a.seed is not None else int(time.time() * 1000) % 1000000
    os.environ["JC_TEST_SEED"] = str(seed)   # inherited by every test process (sim/clock_facts.py test_random())
    # One version for the whole run, worked out now (2026-11-30): every build in it - firmware, simulators, a drill's
    # own (resilience ap_own_password) - takes this one (scripts/gen_version.py, sim/build_clock.py), so a commit
    # while it runs changes nothing in it (it did: firmware.bin "older than Version.cpp", no package to offer).
    # Already set (sim/night_loop / a words or numbers run's own build first): kept.
    if not os.environ.get("JC_VERSION"):
        sys.path.insert(0, str(ROOT / "sim"))
        import build_clock
        os.environ["JC_VERSION"] = build_clock.version()
    print("version %s (for every build of this run)" % os.environ["JC_VERSION"], flush=True)
    print("seed %d (again: --seed %d)" % (seed, seed), flush=True)
    # How many side by side: around the measured best, by the seed - the load changes, and with it
    # which timings meet (2026-11-20, the night cycles). Same seed, same choice.
    global UI_JOBS, DRILL_JOBS
    import random
    rnd = random.Random("%d/jobs" % seed)
    # 2026-11-30 (faster testing, step 2): web-ui lanes 4-6 (each its own browser - memory-bound), drills 8-10
    # (a simulated clock ~8 MB, no browser); measured: the PC's free memory, the run's failures
    UI_JOBS, DRILL_JOBS = rnd.choice((4, 5, 6)), rnd.choice((8, 9, 10))
    if a.stress:   # well past the measured best: timings that only hold on a quiet machine show (2026-11-21)
        UI_JOBS, DRILL_JOBS = 6, 10
    print("side by side: %d web-ui lanes, %d drills" % (UI_JOBS, DRILL_JOBS), flush=True)
    if a.uptime_start:
        os.environ["JC_UPTIME_START_MS"] = str(UPTIME_STARTS[a.uptime_start])   # sim_platform.cpp; inherited by every clock started
    # --skip GROUP: all its steps (e.g. --skip display - the loop leaves the screen tests out of two of the three
    # uptime passes, which jcsim never sees; 2026-11-30)
    a.skip = [st for n in a.skip for st in (GROUPS[n] if n in GROUPS else [n])]
    if a.no_extreme:
        os.environ["JC_NO_EXTREME"] = "1"   # resilience.py EXTREME_DRILLS
        a.skip = list(a.skip) + ["psram-stand-in"]
        print("left out: the extreme cases (low_memory, events_many, psram-stand-in)", flush=True)
    if a.esp_load:   # sim_clock_main.cpp espCpuLimit(); inherited by every clock started
        os.environ["JC_ESP_CPU_PERCENT"] = str(a.esp_load)
        print("every simulated clock at most %s%% of one core (an ESP32's speed)" % a.esp_load, flush=True)
    parts = {}
    for item in a.only or []:
        step_name, _, part = item.partition(":")
        if step_name in GROUPS and step_name not in STEPS:   # a whole group
            if part:
                sys.exit("%s is a group - name a step in it: %s" % (step_name, " ".join(GROUPS[step_name])))
            for st in GROUPS[step_name]:
                parts.setdefault(st, [])
            continue
        if step_name not in STEPS:
            sys.exit("no group or step %s - groups: %s; steps: %s" % (step_name, " ".join(GROUPS), " ".join(STEPS)))
        if part and step_name not in PART_ARGS:
            sys.exit("%s has no parts" % step_name)
        lst = parts.setdefault(step_name, [])
        if part:
            lst.append(part)
    OUT.mkdir(parents=True, exist_ok=True)
    # + seconds and the process, as resilience/web_ui (2026-12-03: two runs side by side - real timers and quick
    # timers - started in one minute would share this summary and their package folder)
    summary = OUT / (time.strftime("%Y%m%d_%H%M%S") + "_%d.txt" % os.getpid())
    off = a.port_offset
    lines, lock = {}, threading.Lock()

    def wanted(name):
        return name not in a.skip and (not a.only or name in parts or GROUP_OF[name] == "build")

    def record(name, ok, t0, text):
        line = "%s %-18s %-18s %5.0f s  %s" % ("PASS" if ok else "FAIL", GROUP_OF[name], name, time.time() - t0, text[:120])
        with lock:
            lines[name] = line
            print(line, flush=True)
            summary.write_text("\n".join(lines[n] for n in STEPS if n in lines) + "\n", encoding="utf-8")

    def step(name, cmd, ok_text=None, timeout=3 * 3600, low=False):
        # A step that can't run or doesn't finish is a FAIL line too (2026-11-28 sweep: a timeout or
        # an OSError ended its thread with no line, and the summary said "0 failed")
        if not wanted(name):
            return True
        t0 = time.time()
        try:
            return run_step(name, cmd, ok_text, timeout, low, t0)
        except Exception as e:
            # 2026-12-14: a step's whole output is kept in <run>_<step>.log (run_step) - but a timeout lost what the step
            # had printed; it is in the exception (stdout/stderr as bytes or text)
            part = "".join((x.decode("utf-8", "replace") if isinstance(x, bytes) else x or "")
                           for x in (getattr(e, "stdout", None), getattr(e, "stderr", None)))
            try:
                (OUT / (summary.stem + "_" + name + ".log")).write_text(
                    "did not run to the end: %s: %s\n%s" % (type(e).__name__, e, part), encoding="utf-8")
            except OSError:
                pass
            record(name, False, t0, "did not run to the end: %s: %s" % (type(e).__name__, e))
            return False

    def run_step(name, cmd, ok_text, timeout, low, t0):
        cmd = cmd + (PART_ARGS[name](parts[name]) if parts.get(name) else [])
        # code coverage: this step's counts in its own folder (resilience and web-ui split theirs
        # further) - its own environment: the steps run side by side
        env = dict(os.environ, JC_COV_DIR=a.coverage, LLVM_PROFILE_FILE=a.coverage + "/" + name + "/%p.profraw") if a.coverage else None
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           creationflags=LOW if low else 0, env=env)
        out = (r.stdout or "") + (r.stderr or "")
        # every step's WHOLE output (stdout+stderr), failed or not, in the run's folder - the night loop copies a failed
        # step's file into C:/pio3/jc_clean/kept/ (2026-12-14), where pruning never reaches it
        (OUT / (summary.stem + "_" + name + ".log")).write_text(out, encoding="utf-8")
        last = [l for l in out.splitlines() if l.strip()][-1:] or [""]
        ok = r.returncode == 0 and (ok_text is None or ok_text in out)
        if not ok and name == "build-firmware":
            firmware_failure_notes(summary.stem, out)
        record(name, ok, t0, last[0])
        return ok

    # This run's own firmware and update package (2026-11-08: the newest package in
    # dist was used - an older release - and the update test's clock got the last USB
    # upload's page files: stale on both counts). The package goes into this run's
    # folder, never next to the ones that get emailed; --package tests a given one instead.
    t_all = time.time()
    os.environ["PLATFORMIO_CORE_DIR"] = "C:/pio3"
    # The firmware is built only when what it is made from changed (2026-11-30, the same fingerprint as the
    # simulators' builds, sim/build.py): the code, the libraries' folder, the build scripts and settings, the
    # pinned version. Reused: firmware.bin of exactly that (its secret scan ran when it was built).
    sys.path.insert(0, str(ROOT / "sim"))
    import build as simbuild
    from local_dirs import FIRMWARE_BUILD
    fw = FIRMWARE_BUILD / "esp32s3" / "firmware.bin"
    # pio builds where this run looks (2026-12-13): JC_FIRMWARE_BUILD alone moved only where the run LOOKED - the night
    # loop's real-timer build went to pioarduino.ini's folder (7 min, a new version name) and the package found nothing
    os.environ["PLATFORMIO_BUILD_DIR"] = str(FIRMWARE_BUILD)
    fw_inputs = lambda: simbuild.fingerprint(PIO, [ROOT / "src", ROOT / "include", ROOT / "lib", *sorted((ROOT / "scripts").glob("*.py")),
                                                   ROOT / "pioarduino.ini", ROOT / "partitions_forClock.csv"],
                                             extra=os.environ.get("JC_VERSION", ""), skip=(simbuild.VERSION_FILE,))
    # (skip: src/Version.cpp is written from that JC_VERSION by the build itself - and a loop's copy of the project over
    # this tree puts the last tree's file back, which made every loop's real-timer firmware "changed" and built again)
    if wanted("build-firmware") and simbuild.up_to_date(fw, fw_inputs()):
        record("build-firmware", True, time.time(), "unchanged since its last build - reused")
    else:
        if fw.with_suffix(".inputs").exists():
            fw.with_suffix(".inputs").unlink()
        # only a build that ran says what it was built from: step() answers True for a skipped step too, and a run with
        # --skip build-firmware marked the old firmware as built from today's sources - the next run reused it
        # (2026-12-06: "unchanged since its last build" after an edit of OnlineUpdate.cpp)
        if wanted("build-firmware") and step("build-firmware", PIO, "[SUCCESS]"):
            simbuild.built(fw, fw_inputs())   # after it: the build itself writes src/Version.cpp (the pinned version)
    pkg_dir = OUT / (summary.stem + "_package")
    if a.package:
        pkg = a.package
    else:
        step("package", [PY, "utils/make_update_package.py", "--out", str(pkg_dir)], "->")
        found = sorted(pkg_dir.glob("*.jcupdate"))
        if not found and not wanted("package"):
            # Builds skipped: the last run's package OF THIS VERSION (it goes with the build being reused). Never
            # nothing - the tests then fell back to dist's newest, an old unsigned release
            # (2026-11-16: update_bad_files failed 7 runs in a row on it); never another version's - the newest
            # was a quick build's, the family's clock got an older page than today's (2026-12-06, from_family).
            # None of this version: the run stops below, saying so.
            found = sorted(OUT.glob("*_package/JewishClock-update-%s.jcupdate" % os.environ["JC_VERSION"]),
                           key=lambda p: p.stat().st_mtime)
        pkg = str(found[-1]) if found else ""
        if not pkg:
            sys.exit("no update package of version %s for this run - build one (don't skip 'package') or give --package"
                     % os.environ["JC_VERSION"])
    built = [lines.get(n, "").startswith("FAIL") for n in ("build-firmware", "package")]
    # the two simulators side by side (2026-11-30): separate programs, no shared files - the version file
    # (src/Version.cpp) was written by the firmware build above and stays as it is (the pinned version)
    sim_ok = {}
    sim_builds = [threading.Thread(target=lambda n=n, c=c: sim_ok.__setitem__(n, step(n, c, "OK:")))
                  for n, c in (("build-jcsim", [PY, "sim/build.py"]), ("build-clock", [PY, "sim/build_clock.py"]),
                               ("build-tests", [PY, "sim/build_test_programs.py"]))]   # every test's own program (2026-12-06)
    for th in sim_builds:
        th.start()
    for th in sim_builds:
        th.join()
    built += [not sim_ok.get(n, True) for n in ("build-jcsim", "build-clock", "build-tests")]
    if any(built):   # 2026-11-28 sweep: the tests ran anyway, on the last run's programs - a stale pass among the FAILs
        for n in STEPS:
            if wanted(n) and n not in lines:
                record(n, False, time.time(), "not run: a build failed")
        print("== a build failed - nothing tested ==")
        sys.exit(1)

    def display_lane():   # the screen simulator (simulated time)
        # Four streams side by side (2026-11-15: ~9.5 min one after another). Each test has its own work folder (and
        # its own ports where it starts a clock), so any of them may run beside any other. Each stream takes the next
        # step of one list, ordered by the steps' seconds in the newest earlier runs of this kind of build
        # (display_seconds - the way resilience.py orders its drills by the last run's durations.json), the longest
        # first; before 2026-12-20 fixed lists, one stream of 700-1000 s beside three of 150-800 (and a fixed packing by
        # the same seconds ended 150 s after the other lanes: the long steps run longer under the whole run's load).
        flat = [("show-combos", [PY, "sim/test_show_combos.py"], "ALL CORRECT"),
                ("brightness", [PY, "sim/test_brightness.py"], "ALL CORRECT"),
                ("own-calculations-vs-hebcal", [PY, "sim/test_own_calculations_vs_hebcal.py"], "ALL CORRECT"),
                ("retry", [PY, "sim/test_retry.py"], "== 0 failed =="),
                ("midnight", [PY, "sim/test_midnight.py"], "midnight test: ALL CORRECT"),             # 2026-11-21
                ("dates", [PY, "sim/replay_moments.py", "--expect-changed", "#"], ", 0 MISMATCH"),
                ("status-slide", [PY, "sim/test_status_slide.py"], "ALL CORRECT"),
                ("screen-edges", [PY, "sim/test_screen_edges.py"], "screen edges test: ALL CORRECT"),
                ("moved-dates", [PY, "sim/test_moved_dates.py"], "moved dates test: ALL CORRECT"),   # 29 Feb, 30 Adar... and their note (2026-12-12)
                ("secret-guards", [PY, "sim/test_secret_guards.py"], "PASSED - 0 failed"),   # sim-only passwords never in firmware/public (2026-11-28)
                ("psram-stand-in", [PY, "sim/test_psram_stand_in.py"], "ALL CORRECT"),   # the PSRAM stand-in keeps ESP-IDF's promises (2026-11-30)
                ("fs-stand-in", [PY, "sim/test_fs_stand_in.py"], "ALL CORRECT"),   # the flash stand-in keeps LittleFS's promises (2026-12-02)
                ("http-client-stand-in", [PY, "sim/test_http_client_stand_in.py"], "ALL CORRECT"),   # the HTTPClient stand-in keeps the library's timeouts and codes (2026-12-19)
                ("watchdog-freeze", [PY, "sim/test_watchdog_freeze.py", "--port-offset", str(off)], "watchdog freeze test: ALL CORRECT"),   # the simulated watchdog excuses the PC's held disk/console calls and nothing else (2026-12-19)
                ("health-record", [PY, "sim/test_health_record.py"], "ALL CORRECT"),   # the hourly health record: statistics, one write per hour on a still screen, restarts, cap, unreadable file (2026-12-21)
                ("show-windows", [PY, "sim/test_show_windows.py"], "ALL CORRECT"),
                ("prayer", [PY, "sim/test_prayer.py"], "ALL CORRECT"),
                ("random-moments", [PY, "sim/test_random_moments.py"], "random moments test: ALL CORRECT"),   # 3 random moments
                ("local-customs", [PY, "sim/test_local_customs.py"], "local customs test: ALL CORRECT"),   # candle minutes by city (2026-12-12)
                ("usb-rescue", [PY, "sim/test_usb_rescue.py"], "usb rescue test: 0 failed")]   # the rescue tool, the family's version and this one (2026-12-03)
        assert sorted(s[0] for s in flat) == sorted(GROUPS["display"]), "GROUPS['display'] and display_lane() disagree"
        todo = [s for s in flat if wanted(s[0])]
        seconds = display_seconds(os.environ.get("JC_VERSION", ""), [s[0] for s in todo])
        waiting = sorted(todo, key=lambda s: (-seconds[s[0]], s[0]))   # the longest first
        print("display steps, the longest first (seconds last time): " + ", ".join("%s %d" % (n, seconds[n]) for n, _, _ in waiting), flush=True)
        take = threading.Lock()

        def stream():   # one of the four: the next step of the one list, until none is left (so a step that runs longer
            while True:   # than last time - the load differs - delays nothing but its own stream)
                with take:
                    if not waiting:
                        return
                    n, c, ok = waiting.pop(0)
                step(n, c, ok, low=True)
        ths = [threading.Thread(target=stream) for _ in range(min(DISPLAY_STREAMS, len(waiting)))]
        for th in ths:
            th.start()
        for th in ths:
            th.join()

    def web_ui_lane():   # every control of the web pages, in a browser (its update tests need this version's firmware - built above)
        step("web-ui", [PY, "sim/web_ui.py", "--port-offset", str(off), "--jobs", str(UI_JOBS), "--from", a.frm]
             + (["--package", pkg] if pkg else [])
             + (["--js-coverage", a.coverage + "/js"] if a.coverage else []),   # the page's own code too
             ", 0 failed" + (", 0 uncovered" if not parts.get("web-ui") else ""))

    def resilience_lane():
        step("resilience", [PY, "sim/resilience.py", "--port-offset", str(off), "--jobs", str(DRILL_JOBS)]
             + (["--package", pkg] if pkg else []), "0 failed")

    def simulator_validity_lane():   # a clock of this build with Data/, its web answers against the real clock's recorded ones
        if not wanted("simulator-validity"):
            return
        import json
        import urllib.request
        sys.path.insert(0, str(ROOT / "utils"))
        import web_files
        d = OUT / "validity_clock"
        web_files.remove_tree(d)
        web_files.stage(ROOT / "Data", d / "fs")
        for sub in ("images", "custom"):   # the family's pictures (not in git)
            if (ROOT / "Data" / sub).is_dir():
                shutil.copytree(ROOT / "Data" / sub, d / "fs" / sub, dirs_exist_ok=True)
        (d / "state").mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(CLOCK_EXE), d / "jcclock.exe")   # its own copy: a running clock locks it
        home, ap_port, ctl_port = ports("simulator_validity", off)
        log = open(d / "run.log", "wb")
        p = subprocess.Popen([str(d / "jcclock.exe"), "--fs", str(d / "fs"), "--state", str(d / "state"), "--verbose",
                              "--home-port", str(home), "--ap-port", str(ap_port), "--control-port", str(ctl_port)],
                             stdout=log, stderr=subprocess.STDOUT, cwd=str(d), env=dict(os.environ, JC_TITLE="Test (simulator-validity)",
                                     **({"LLVM_PROFILE_FILE": a.coverage + "/simulator-validity/%p.profraw"} if a.coverage else {})))
        try:
            t0 = time.time()
            for _ in range(90):   # until its time sync "/" is the "initializing" page (WebUI.cpp)
                try:
                    if json.loads(urllib.request.urlopen("http://127.0.0.1:%d/api/status" % home, timeout=3).read()).get("synced"):
                        break
                except Exception:
                    pass
                time.sleep(2)
            else:
                record("simulator-validity", False, t0, "its clock never synced its time - see %s" % (d / "run.log"))
                return
            # the calendar's first download after the sync - by its own sign (today's Daf Yomi comes only from the
            # download, as web_ui.py calendar_settled()), never a fixed wait (5 s until 2026-12-13)
            base = "http://127.0.0.1:%d" % home
            for _ in range(240):
                try:
                    cal = json.loads(urllib.request.urlopen(base + "/api/calendar", timeout=3).read())
                    st = json.loads(urllib.request.urlopen(base + "/api/status", timeout=3).read())
                    if cal.get("dafYomi") and cal.get("hebrewDate") == st.get("hebrewDate"):
                        break
                except Exception:
                    pass
                time.sleep(0.5)
            else:
                record("simulator-validity", False, t0, "its clock never had its calendar downloaded - see %s" % (d / "run.log"))
                return
            step("simulator-validity", [PY, "sim/compare_web.py", "--sim", "http://127.0.0.1:%d" % home,
                                        "--staged-fs", str(d / "fs")], "0 different")
        finally:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
            log.close()

    # Each group has its own clocks on its own ports (sim_ports.py): side by side (2026-11-11; ~1 h 45 min one by one).
    lanes = [web_ui_lane, resilience_lane, simulator_validity_lane, display_lane]
    swapped = counting_build_as_version() if a.coverage else None
    try:
        if a.one_by_one:
            for lane in lanes:
                lane()
        else:
            threads = [threading.Thread(target=lane, name=lane.__name__) for lane in lanes]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
    finally:
        if swapped:
            swapped()
    for n in STEPS:   # every wanted step said something - a lane that died midway leaves its steps silent
        if wanted(n) and n not in lines and not (n == "package" and a.package):
            record(n, False, time.time(), "no result (its lane stopped before it)")
    out = [lines[n] for n in STEPS if n in lines]
    bad = [l for l in out if l.startswith("FAIL")]
    out.append("== %d steps, %d failed, %.0f min, seed %d (%d lanes, %d drills) ==" % (len(out), len(bad), (time.time() - t_all) / 60, seed, UI_JOBS, DRILL_JOBS))
    summary.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(out[-1])
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
