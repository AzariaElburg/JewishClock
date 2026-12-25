"""
Drills on the full simulator (jcclock.exe): what the clock does when things
go wrong or change - for every new version, a fix, or a complaint to
reproduce, now that the clock itself is with the parents.

    C:/pio3/jc_clean/venv/Scripts/python sim/resilience.py [--only NAME ...] [--list]

Each drill starts a fresh simulated clock (the staged files, C:/pio3/jc_clean/fs,
plus the settings and events in Data/), acts on it through the page's own API
and the control port (Wi-Fi world, power, light), and checks the outcome in
its answers and its own log. Results: C:/pio3/jc_clean/sim/resilience/<time>/ (one
folder and run.log per drill), summary.txt.
"""
import argparse
import datetime
import errno
import gzip
import hashlib
import json
import os
import tempfile
import shutil
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "utils"))
from local_dirs import SIM_EXE, CLOCK_EXE, SIM_BUILD, SIM_VERSIONS  # noqa: E402 - never a copy of these paths
EXE = CLOCK_EXE
# The page files as uploadfs would put them - staged from Data/ at the start of each run
# (main()); until 2026-11-08 the last USB upload's folder was used: stale pages.
STAGED = None
# + the process: two runs started in the same second shared a folder - and their clocks' files (2026-11-11)
OUT = Path("C:/pio3/jc_clean/sim/resilience") / (time.strftime("%Y%m%d_%H%M%S") + "_%d" % os.getpid())
sys.path.insert(0, str(Path(__file__).resolve().parent))
from sim_ports import no_real_feed, older_version_flash, urls  # noqa: E402
from clock_facts import build_words, fill_flash, flash_full_before_its_write, kept_waits, ntp_now, read_clock_bytes, read_clock_text, screen_text, test_random, whole_log  # noqa: E402 - the clock's words: asked (Texts.h)
from pc_time import now as pc_now  # noqa: E402 - the PC's time to the microsecond (time.time() ticks 15.6 ms on Windows)
from time_relay import ensure_relay  # noqa: E402 - the test clocks' time server
from restart_watch import follow_restart, report as restart_report  # noqa: E402 - every wait for a restart
from health_table import Table, HOUR, NOTE, FIRMWARE, REASON, FIXED  # noqa: E402 - the health record's file as a table (its format's own words)
HOME, AP, CTL = urls("resilience")   # its own ports, not the work simulator's (sim_ports.py)
SUMMARY = None   # a drill run by --jobs: its own lines file (_logs/<drill>.txt), merged by the parent
SLOT_PORTS = 20  # --jobs: drill clock k runs on the drills' ports + k * this (8180..8330 for 8 at once)
results = []


# ── plumbing ──────────────────────────────────────────────────────────────────
def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    with open(SUMMARY or OUT / "summary.txt", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    log("%s %s %s" % ("PASS" if ok else "FAIL", name, detail))
    return ok


class DrillStopped(Exception):
    """need() failed: the rest of the drill needs what didn't come - stopped, already said as its FAIL line."""


def need(name, ok, detail=""):
    """A check the rest of the drill depends on (2026-12-06, the router outage: a calendar that never came
    ended day_change in "TypeError 'NoneType'" and corrupt_files in "FileNotFoundError" - a crash in place of
    what was missing). Failed: its FAIL line, then the drill stops there, saying the later steps were skipped."""
    if not check(name, ok, detail):
        raise DrillStopped(name)
    return ok


def net_snapshot(port):
    """The PC's TCP connections when a request failed (investigation 2026-11-15): totals by state,
    and the clock's port's own (is it listening, what is queued on it)."""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=30).stdout
    except Exception as e:
        return "netstat failed: %s" % e
    total, mine = {}, {}
    for line in out.splitlines():
        f = line.split()
        if len(f) < 4 or f[0] != "TCP":
            continue
        total[f[3]] = total.get(f[3], 0) + 1
        if f[1].endswith(":%d" % port) or f[2].endswith(":%d" % port):
            k = ("local " if f[1].endswith(":%d" % port) else "remote ") + f[3]
            mine[k] = mine.get(k, 0) + 1
    return "all %s; port %d: %s" % (total, port, mine)


def http(base, path, data=None, timeout=20, raw=False, form=None, headers=None):
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
    req = urllib.request.Request(base + path, data=data, headers=headers or {})
    if form is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body, code = r.read(), r.status
            if r.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
    except urllib.error.HTTPError as e:
        body, code = e.read(), e.code
    except Exception as e:
        # No answer at all - said with what the PC's network looked like then (investigation
        # 2026-11-15: an upload got WinError 10060 after 21 s, the clock running on). Not for the
        # control port's quick polls of a clock that is restarting (ctl() expects those).
        if base != CTL and time.time() - t0 > 5:
            port = int(base.rsplit(":", 1)[1])
            log("   NO ANSWER %s%s after %.1f s (%d bytes sent): %r - %s" % (base, path, time.time() - t0, len(data or b""), e, net_snapshot(port)))
        raise
    return (code, body) if raw else body


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def in_setup_mode():
    """The setup page's own answer: /wifi-scan's JSON, NOT followed through a redirect -
    since 2.1.1 the normal page answers 200 on the clock's own Wi-Fi too."""
    try:
        r = urllib.request.build_opener(_NoRedirect).open(AP + "/wifi-scan", timeout=4)
        b = r.read()
        return r.status == 200 and b.lstrip().startswith(b"{") and b"networks" in b
    except Exception:
        return False


def starts(c):
    """How often clock c has started: each start writes "[sim] JewishClock" to its run.log."""
    return c.log_text().count("[sim] JewishClock ")


def setup_mode_since(c, n0):
    """Started again since starts(c) was n0, and in setup mode. in_setup_mode() alone passes too early after a reset
    the clock is about to carry out: its own Wi-Fi can still be on from before the restart and answer /wifi-scan
    (web_ui setup_and_restore, 2026-12-12 loop 1 pass 1: the setup page opened on the old start, the normal page came)."""
    return starts(c) > n0 and in_setup_mode()


def jget(base, path):
    return json.loads(http(base, path))


_WORDS = []


def W():
    """The words of the build under test (its --texts: Texts.h) - for its log and answers, also
    while an older version runs on a drill clock. A name not listed: a failed check saying so."""
    if not _WORDS:
        _WORDS.append(build_words(EXE, missing=lambda n: check("the clock lists a text %r (--texts)" % n, False)))
    return _WORDS[0]


def stext(name, *fill, base=None):
    """The clock's words for a screen situation (/api/texts, Texts.h), once it answers; not
    listed = a failed check saying so, and words no screen shows (clock_facts.screen_text()).
    base: AP when the clock is off its home network."""
    def ask():
        try:
            return jget(base or HOME, "/api/texts")
        except Exception:
            return None
    texts = wait(ask, 60, 1) or {}
    return screen_text(texts, name, *fill, missing=lambda n: check("the clock lists a screen text %r (/api/texts)" % n, False))


def problem(which, base=None):
    """Problem `which` as Settings gets it (/api/status "problems", Problems.h): its record - text, count, first,
    last, reasons, seen, putRight, tag - or {} when not listed."""
    return next((p for p in jget(base or HOME, "/api/status").get("problems") or [] if p.get("which") == which), {})


def tunables(base=None):
    """The clock's own numbers a drill depends on (/api/tunables, Tunables.h - never a copy here,
    the user 2026-11-19), once the clock answers: up to a minute, as right after a start. base:
    HOME as it is now, or AP when the clock is off its home network (no Wi-Fi, on trial)."""
    def ask():
        try:
            return jget(base or HOME, "/api/tunables")
        except Exception:
            return None
    got = wait(ask, 60, 1)
    if not got:
        raise RuntimeError("the clock didn't answer /api/tunables within 60 s")
    return got


def api_post(path, obj, base=None, timeout=60):
    """As the page's apiPost(): form field body=<JSON>. base=None: HOME as it is NOW
    (a default of HOME was fixed at import, before --port-offset - drills then
    changed another simulator's settings, 2026-11-06).
    An events import names the version that made its file, as the page does (a file this clock exported:
    its own) - one naming none is refused since 2.2.2 (VersionRule.h)."""
    if path == "/api/events/import":
        path += "?madeBy=" + urllib.parse.quote(jget(base or HOME, "/api/status")["firmware"])
    return http(base or HOME, path, form={"body": json.dumps(obj, ensure_ascii=False)}, raw=True, timeout=timeout)


def ctl(path, body=None):
    try:
        return http(CTL, path, data=body if body is not None else (b"" if path != "/state" and path != "/world" else None), timeout=10)
    except Exception as e:
        # power-cut / reset / stop: the child is gone before it answers - normal for those; any other
        # command said so (2026-11-21: a lost /ntp-port went unnoticed for a whole drill)
        if not path.startswith(("/state", "/power-cut", "/reset", "/stop")):
            print("     (control %s: no answer - %s)" % (path.split("?")[0], type(e).__name__), flush=True)
        return b""


def state():
    """The simulator's /state - {} when no answer (a clock restarting: callers that wait for a field)."""
    return json.loads(ctl("/state") or b"{}")


def state_reading(timeout=20):
    """/state of a clock that should be running, for a reading a check is made of: asked until it answers; none
    within `timeout` = an error saying so (2026-12-10: an empty answer read as "the clock's time moved" failed
    "no jump", and a KeyError ended the NTP drill - the clock had just not answered once under load)."""
    got = wait(lambda: state() or None, timeout, 0.25)
    if not got:
        raise RuntimeError("the clock's control port gave no /state for %d s" % timeout)
    return got


def rounds_reading(n, timeout=20):
    """The clock's next n rounds (/state?rounds - its own round code), for a check made of them: asked until it
    answers with them; none within `timeout` = an error saying so. An absence ("the notice is gone") judged on an
    empty reply passed while the clock was not answering at all (2026-12-13: ctl() gives b"" then) - a running
    clock always has slides to come."""
    def ask():
        b = ctl("/state?rounds=%d" % n)
        return (json.loads(b).get("nextRounds") or None) if b else None
    got = wait(ask, timeout, 0.25)
    if not got:
        raise RuntimeError("the clock's control port gave no rounds for %d s" % timeout)
    return got


def ntp_in_place(srv, what="the stand-in NTP servers"):
    """The simulated clock's time questions (127.x port 123) go to the drill's FakeTimeServers - from the clock's
    start: the drill gave the port to the clock when it started it (Clock(ntp_port=srv.port), JC_NTP_LOCAL_PORT),
    so no question can leave before it is known (2026-12-22; until then /ntp-port told the running clock, and the
    first question, seconds after the start, could go to nothing). This only checks what the simulator itself says
    it has (/state "ntpLocalPort"), once it answers - after any start or restart, the drill's or the clock's own."""
    ok = wait(lambda: state().get("ntpLocalPort") == srv.port, 60, 0.25)
    check("%s in place from the clock's start (the simulator's own port: %s, the servers': %d)" % (what, state().get("ntpLocalPort"), srv.port), ok)
    return ok


def reached_the_servers(c, srv, ip, asked_before, what):
    """Every question the clock logged as sent to `ip` since its last start reached the stand-in server (a question
    lost on the way is one fewer there than in the clock's own log - the marker; never a count of seconds). The
    stand-in's count since the drill's mark `asked_before` (len(srv.asked[ip]) taken before the clock started); the
    clock's own "packet sent" lines are the other side. At least one question: nothing logged is nothing proved -
    the first is waited for by its own line (it goes out 5-8 s after a start). A question sent just now may still be
    on its way: a few seconds for the two to meet."""
    must(lambda: ntp_asks_in_log(c, ip), 60, 0.25, "%s: the clock's first question to %s logged" % (what, ip))

    def both():
        sent = len(ntp_asks_in_log(c, ip))
        return sent if sent and len(srv.asked[ip]) - asked_before == sent else None
    got = wait(both, 10, 0.1)
    return check("%s: every question the clock logged as sent reached the time server (clock's log %d, the server %d)"
                 % (what, len(ntp_asks_in_log(c, ip)), len(srv.asked[ip]) - asked_before), got)


def ntp_sync():
    """"Ask the time server now", taken by the clock: it says "busy" while a question is open - that answer is
    the sync, and a new question is what the caller wants (2026-12-01: a request in the moment between the reply
    arriving and the clock handling it was dropped silently; the drill waited 255 s for questions never asked).
    Waits for the clock to be free - a precondition; never taken = a failed check."""
    taken = wait(lambda: ctl("/ntp-sync") == b"taken", 15, 0.1)
    if not taken:
        check("the clock took 'ask the time server now' (/ntp-sync)", False, "busy for 15 s")
    return taken


def wait(cond, timeout, step=1.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = cond()
            if v:
                return v
        except Exception:
            pass
        time.sleep(step)
    return None


def must(cond, timeout, step, what):
    """A wait the next steps depend on (2026-12-14): not reached = said as a failed check, with how long - the steps
    after it then fail for this reason, not as a puzzle (a clock without the time for 90 s, then a click failing on
    its "initializing" page). Returns what wait() returned."""
    got = wait(cond, timeout, step)
    if not got:
        check("%s - not reached within %d s" % (what, timeout), False)
    return got


def stays(cond, seconds, step=0.5):
    """A "must not change" check: cond watched for the whole time, False at the first moment it
    isn't true (an error counts) - not one look after a fixed wait (the user, 2026-11-14)."""
    end = time.time() + seconds
    while True:
        try:
            if not cond():
                return False
        except Exception:
            return False
        if time.time() > end:
            return True
        time.sleep(step)


def kept_logged(c, name, timeout=30):
    """The clock said at its start that it kept a wait for `name` (a server or host): its "kept across the restart"
    line, the wait's key naming it - the key's own format is the clock's (never copied here)."""
    return wait(lambda: any(name in v[0] for v in W().values("logServerWaitKeptAcrossRestart", c.log_text())), timeout, 0.5)


def saved_config(c):
    """The settings as the clock's settings file holds them now ({} while it is being replaced or unreadable) - what a
    test waits for before a restart or cut it means to come after the save (kind 2: the clock has finished)."""
    try:
        return json.loads(read_clock_text(c.fs / "config.json"))
    except Exception:
        return {}


def internet_checks(c, log=None):
    """The internet checks this start of the clock began, each by who asked for it: the names (Texts) of the cause lines
    "internet check started, after <who>" (NetHealth.h Asker; 2026-12-19, the user: "mark the requests so we know which
    one"). The first to ask is named, the clock adds "and N more" - the whole line starts with the cause's own words.
    A drill counts the checks of the cause it is testing - and fails on one of another cause that nothing it did explains
    (a test clock's own first ask of its feed used to be one: the feed stand-in answers it now, no check follows)."""
    log = c.diag_this_start() if log is None else log
    causes = {n: W().text(n) for n in W().texts if n.startswith("logInternetCheckAsker")}
    found = []
    for (who,) in W().values("logInternetCheckStartedAfter", log):
        found.append(next((n for n, t in causes.items() if who.startswith(t)), "unknown: " + who))
    return found


def checks_of(c, *causes, log=None):
    """How many of the clock's internet checks of this start were asked for by one of these causes (Texts names)."""
    return sum(1 for n in internet_checks(c, log) if n in causes)


def no_other_internet_checks(c, what, *causes, log=None):
    """A failed check, saying which, when an internet check of this start was asked for by none of `causes` - what the
    drill itself set going. Never skipped: a check nobody here asked for is evidence, not noise."""
    other = [n for n in internet_checks(c, log) if n not in causes]
    return check("%s: no internet check asked for by anything but what the drill did" % what, not other, other)


def steady(fn, still_s=2.0, timeout=60):
    """fn()'s value once it has stayed the same for still_s (a value the clock moves step by step, as the backlight
    fading to a new light): that value, or None if it never settles within timeout."""
    end = time.time() + timeout
    last, since = object(), time.time()
    while time.time() < end:
        try:
            v = fn()
        except Exception:
            v = object()
        if v != last:
            last, since = v, time.time()
        elif time.time() - since >= still_s:
            return v
        time.sleep(0.25)
    return None


def clock_today():
    """The clock's own date (/api/status "date", YYYY-MM-DD) - "today" for a test is the clock's, never the PC's
    (kind 3 of "too soon / wrong moment", the user 2026-12-06): around midnight, or with a debug time, they differ."""
    d = wait(lambda: jget(HOME, "/api/status").get("date"), 30, 0.25)
    return datetime.date.fromisoformat(d) if d else datetime.date.today()   # pc-time-ok: only if the clock never says its date


def up(base=None):
    try:
        return http(base or HOME, "/api/status", timeout=3) and True
    except Exception:
        return False


def clock_moment():
    """The clock's own date and time of day (/api/status "date", "time" HH:MM) - for day_moved_since()."""
    s = wait(lambda: (lambda s: s if s.get("date") and s.get("time") else None)(jget(HOME, "/api/status")), 30, 0.25) or {}
    return (s.get("date", ""), s.get("time", ""))


def day_moved_since(moment):
    """The clock's day (its Hebrew date, Daf Yomi... - it moves at nightfall, tzeit, and its Gregorian date at
    midnight) changed since `moment` (clock_moment()). For a drill comparing "the same as before" over minutes: a
    real day change in between is no failure (the night runs, 2026-11-29: two drills across 17:09, that evening's
    tzeit). Anything else still is. By the CLOCK's date and time (2026-12-13: the PC's time and a text compare of
    HH:MM excused a clock with a debug time, or more than a day apart, the wrong way). Only a real step: the next day
    just past midnight (the clock's time of day earlier than before), or the same day with tzeit between - any other
    change of its date is no excuse (2026-12-14, the audit of 2026-12-13: a jump of days passed as "midnight")."""
    d0, t0 = moment
    d1, t1 = clock_moment()
    if not (d0 and d1):
        return False   # no date to compare: nothing excused
    if d1 != d0:
        nxt = (datetime.date.fromisoformat(d0) + datetime.timedelta(days=1)).isoformat()
        return d1 == nxt and t1 < t0   # one midnight passed, minutes ago - not a day or more
    tz = jget(HOME, "/api/calendar").get("tzeit", "")
    return bool(tz) and t0 < tz <= t1


def synced():
    try:
        return jget(HOME, "/api/status").get("synced")
    except Exception:
        return False


def rmtree(p):
    def clear(func, path, _):
        os.chmod(path, stat.S_IWRITE)
        func(path)
    if Path(p).exists():
        shutil.rmtree(p, onerror=clear)


def port_taken(url):
    host, port = url.rsplit("/", 1)[-1].rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), timeout=1).close()
        return True
    except OSError:
        return False


def ports_free(seconds):
    """This drill's ports free within `seconds` (a clock just stopped: Windows ends it a moment
    after taskkill returns - the next drill in the same slot found its port taken, 2026-11-15)."""
    return wait(lambda: not port_taken(HOME) and not port_taken(CTL), seconds, 0.25)


def keep_logs(d):
    """The logs of the clock that ran in `d` before, kept beside it (d.name + ".kept/<n>/") before a new clock
    of the same name replaces it (2026-11-28: a drill's next part wiped the failed part's run.log and
    diagnostic log - the failure could not be looked into afterwards)."""
    if not (d / "run.log").exists():
        return
    kept = d.parent / (d.name + ".kept")
    n = len(list(kept.glob("*"))) if kept.exists() else 0
    to = kept / ("%02d" % n)
    to.mkdir(parents=True, exist_ok=True)
    shutil.copy2(d / "run.log", to / "run.log")
    if (d / "fs" / "log").is_dir():
        shutil.copytree(d / "fs" / "log", to / "log", dirs_exist_ok=True)


class Clock:
    """One fresh simulated clock for one drill."""
    def __init__(self, name, exe=EXE, world=None, cfg=None, priority=None, real_ntp=False, ntp_port=0):
        # Never beside another clock on the same ports: its notes went to the work
        # simulator and stop() switched that one off (2026-11-07). A clock still ending
        # (the drill before, same slot) gets a few seconds.
        if not ports_free(10):
            sys.exit("port %s or %s is taken (a simulator running there?) - run with --port-offset 100" % (HOME, CTL))
        self.dir = OUT / name
        self.fs, self.state = self.dir / "fs", self.dir / "state"
        keep_logs(self.dir)
        rmtree(self.dir)
        shutil.copytree(STAGED, self.fs)
        for f in ("config.json", "events.json"):   # the clock's live settings and events (synced)
            shutil.copy2(ROOT / "Data" / f, self.fs / f)
        no_real_feed(self.fs)
        for d in ("images", "custom"):
            if (ROOT / "Data" / d).exists():
                shutil.copytree(ROOT / "Data" / d, self.fs / d, dirs_exist_ok=True)
        self.state.mkdir(parents=True)
        if world is not None:
            (self.state / "world.json").write_text(json.dumps(world), encoding="utf-8")
        if cfg:   # settings of its own, from the start
            f = self.fs / "config.json"
            f.write_text(json.dumps(dict(json.loads(f.read_text(encoding="utf-8")), **cfg), ensure_ascii=False), encoding="utf-8")
        self.exe, self.name, self.priority = exe, name, priority
        if Path(exe).parent.parent == Path(SIM_VERSIONS):   # an older version: today's bootloader starts it
            older_version_flash(self.state, Path(exe).parent.name)
            self.exe = EXE
        self.real_ntp = real_ntp   # the real time servers (the family's version knows the relay too)
        # The drill's own time servers (FakeTimeServers, started BEFORE the clock): their port goes to the clock at
        # EVERY start it makes, this one and each start() after a stop() - JC_NTP_LOCAL_PORT, read by the simulator
        # before the clock runs. Restarts the clock makes itself (power cut, reset, crash: the same supervisor) keep it.
        self.ntp_port = ntp_port
        self.logf = open(self.dir / "run.log", "wb")
        self.start()

    def start(self):
        """Starts it (again, after stop(): its flash and state as they were)."""
        if self.logf.closed:
            self.logf = open(self.dir / "run.log", "ab")
        exe, name = self.exe, self.name
        ports = ["--home-port", HOME.rsplit(":", 1)[1], "--ap-port", AP.rsplit(":", 1)[1], "--control-port", CTL.rsplit(":", 1)[1]]
        env = dict(os.environ)
        if self.real_ntp:   # this drill asks the real time servers (sim/time_relay.py: all others the run's own)
            env.pop("JC_NTP_RELAY", None)
            env.pop("JC_NET_CHECK_LOCAL", None)   # ... and the real internet check, as a clock out there
            env.pop("JC_HEBCAL_STAND_IN", None)   # ... and the real Hebcal
            env.pop("JC_NAME_STAND_IN", None)     # ... and this PC's own name lookups
        env.pop("JC_NTP_LOCAL_PORT", None)        # a drill's own servers only where it says so - never one inherited from another run
        if self.ntp_port:
            env["JC_NTP_LOCAL_PORT"] = str(self.ntp_port)
        self.p = subprocess.Popen([str(exe), "--fs", str(self.fs), "--state", str(self.state), "--verbose"] + ports,
                                  stdout=self.logf, stderr=subprocess.STDOUT, cwd=str(self.dir),
                                  env=dict(env, JC_TITLE="Test (resilience)", **({"JC_PRIORITY": self.priority} if self.priority else {}),
                                           # code coverage (run_all_tests --coverage): each drill's counts apart
                                           **({"LLVM_PROFILE_FILE": os.environ["JC_COV_DIR"] + "/resilience." + name + "/%p.profraw"}
                                              if os.environ.get("JC_COV_DIR") else {})))

    def log_text(self):
        self.logf.flush()
        with open(self.dir / "run.log", encoding="utf-8", errors="replace", newline="") as f:   # as written: a CR
            return f.read()                                                               # inside a line stays one

    def logged(self, name, *fill, timeout=30):
        """The clock's line `name` (Texts.h, filled with `fill`) in its live output: waited for, never read once - the
        output reaches run.log in pieces (2026-12-10: "an older calendar file: ignored, said so" read the file the
        moment the setup page answered, 3 of 272 times before the line was in it)."""
        return wait(lambda: W().has(name, self.log_text(), *fill), timeout, 0.5)

    def diag(self):
        base = HOME if up() else AP
        return whole_log(lambda path: http(base, path).decode("utf-8", "replace"))

    def diag_this_start(self):
        """The log since the clock's last start: what a drill counts "since the power cut"."""
        return W().this_start(self.diag())

    def stop(self):
        ctl("/stop")
        if self.logf.closed:
            return
        try:
            self.p.wait(15)
        except subprocess.TimeoutExpired:
            pass
        # This clock only (supervisor and its child) - never every jcclock.exe:
        # another simulator may be running beside the drills (sim/soak.py).
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.p.pid)], capture_output=True)
        ports_free(15)   # really gone before the next drill takes this slot
        self.logf.close()


def default_world():
    """The world the simulator makes from the known networks (sim_wifi.cpp), read back - once the
    control port answers: right after a restart (an update installing, a reset) it is closed
    until the new program runs (2026-11-22, a loaded run: the drill read it a moment too early and
    ended on an empty answer, ConnectionResetError)."""
    got = wait(lambda: json.loads(ctl("/world")), 60, 0.5)
    if not got:
        raise RuntimeError("the simulator's control port gave no /world within 60 s")
    return got


# ── the drills ────────────────────────────────────────────────────────────────
def drill_boot_ntp():
    c = Clock("boot_ntp", real_ntp=True)   # one of the few that ask the real servers (time_relay.py)
    t0 = time.time()
    try:
        ok = wait(synced, 90)
        check("boot: time synced from NTP", ok, "after %.0f s" % (time.time() - t0))
        st = jget(HOME, "/api/status")
        st_at = pc_now()
        ref, at = ntp_now(tunables()["SAME_SERVER_MIN_MS"] / 1000)   # the reference's time at `at` (a silent server first can take 5 s)
        clock_utc = st["utcTime"] + (at - st_at)   # the clock's, carried to the same moment (2026-11-20: it was
        #                                            carried from `at` to now - 5 s wrong after a silent server)
        check("boot: clock's time = a separate NTP query", abs(clock_utc - ref) < 2.5, "difference %.2f s" % (clock_utc - ref))
        check("boot: no debug offset", jget(HOME, "/api/config").get("debugTimeOffset") == 0)
        txt = c.log_text()
        check("boot: NTP first sync is a jump from 1970, logged", W().has("logTimeSyncStep", txt, W().text("logTimeSyncFirstTime")))
        # The real ping (sim_net.cpp realPingAnswers - the work and family clocks' internet check): a silent server
        # (nothing listens at 127.0.0.9) makes the clock check the internet; the real ping from this PC answering
        # = that server blamed, and no "no ping answer" / "answers no ping" line (a failed real ping would fall to
        # the web check, which answers, and say so).
        T = tunables()
        silent = "127.0.0.9"
        marked = lambda: [x["server"] for x in jget(HOME, "/api/status").get("ntpTrouble", [])]
        check("boot: the silent server not marked before it is asked", silent not in marked())
        api_post("/api/config", {"ntpServers": [silent]})
        limit_s = (T["REPLY_TIMEOUT_MS"] + T["PING_WAIT_MS"]) / 1000 + T["SAME_SERVER_MIN_MS"] / 1000 + 60
        check("boot, real ping: a silent server with the internet there - that server marked",
              wait(lambda: silent in marked(), limit_s, 1))
        d = c.diag()
        check("... the real ping answered (no 'no ping answer', no 'answers no ping')",
              not W().has("logInternetCheckNoPingAnswer", d) and not W().has("logInternetCheckPingBlockedHere", d))
    finally:
        c.stop()


def drill_rtc_memory():
    """Log lines waiting in RTC memory: kept by a reset, lost by a power cut (CLAUDE.md)."""
    c = Clock("rtc_memory")
    try:
        must(synced, 90, 1.0, "rtc_memory: the clock synced at its start")
        # Scroll mode: the screen never stands still, so log lines wait ~2 s
        # for their write (DisplayManager::goodMomentToWrite) - in alternating
        # mode they reach the flash within milliseconds, before any cut.
        api_post("/api/config", {"rotationMode": 1})
        check("RTC memory: scroll mode saved first", wait(lambda: saved_config(c).get("rotationMode") == 1, 30, 0.25))
        kept = lost = 0
        for i in range(3):
            tag = "drill-reset-%d-%d" % (i, int(time.time()))
            http(HOME, "/api/debug/diagnostic-log/note", form={"msg": tag})
            n0 = starts(c)
            ctl("/reset")
            if not follow_restart(lambda: starts(c), up, n0, "rtc_memory: reset %d" % i, log):
                check("rtc_memory: the clock back after reset %d - not reached within 240 s" % i, False)
            kept += tag in c.diag()
        for i in range(3):
            tag = "drill-cut-%d-%d" % (i, int(time.time()))
            http(HOME, "/api/debug/diagnostic-log/note", form={"msg": tag})
            n0 = starts(c)
            ctl("/power-cut")
            if not follow_restart(lambda: starts(c), up, n0, "rtc_memory: power cut %d" % i, log):
                check("rtc_memory: the clock back after power cut %d - not reached within 240 s" % i, False)
            lost += tag not in c.diag()
        check("RTC memory: waiting log lines survive a reset", kept == 3, "%d of 3" % kept)
        check("RTC memory: waiting log lines are lost by a power cut", lost >= 1, "%d of 3 lost (0 = they were written before the cut)" % lost)
    finally:
        c.stop()


def drill_boot_line():
    """Why the clock restarted, in its log (2026-12-02, the user: no "I wish the log had..."):
    every restart it makes says why first; the BOOT line names the reset and what the clock was doing -
    after a watchdog reset the main loop's step that didn't come back (a hung display link here,
    the simulator's /panel-stuck)."""
    c = Clock("boot_line")
    try:
        must(synced, 90, 1.0, "boot_line: the clock synced at its start")
        boots = lambda: W().values("logBootSummary", c.diag())
        first = boots()
        check("first start: the BOOT line names it a power-on", bool(first) and first[-1][1] == "POWERON", first[-1:] if first else None)
        bk = jget(HOME, "/api/backup")
        n0 = starts(c)   # before the restore request that restarts the clock
        for _ in range(12):   # 503 = "checking the name against the networks nearby, ask again" - as the page does
            code, _ = api_post("/api/restore", {"version": bk.get("version"), "config": bk["config"]})
            if code != 503:
                break
            time.sleep(5)   # pause-ok: the clock said ask again (503), as the page does
        check("a restart asked for (a backup restored): accepted", code == 200, code)
        if not follow_restart(lambda: starts(c), up, n0, "boot_line: the restart after a restore", log):
            check("boot_line: the clock back after the restore - not reached within 240 s", False)
        must(synced, 120, 1.0, "boot_line: the clock synced after the restore")
        diag_text = c.diag()   # (not named log: that is the test's own log function)
        b = boots()
        check("... 'restarting: backup restored' written before it", W().has("logRestarting", diag_text, W().text("logRestartReasonBackupRestored")))
        check("... the BOOT line after it: a software reset, and how long the clock had been up",
              len(b) == len(first) + 1 and b[-1][1] == "SW"
              and (W().has("logBootBeforeUpInStep", b[-1][3]) or W().has("logBootBeforeUpBetweenSteps", b[-1][3])), b[-1:])
        mode = jget(HOME, "/api/config")["rotationMode"]
        api_post("/api/config", {"rotationMode": 1})   # scrolling: frames go out all the time
        time.sleep(3)   # pause-ok: frames go out for a while before the hang the watchdog must catch
        n1 = starts(c)   # before the hang: the watchdog's reset is the clock's own new start, not "not answering" (a frozen clock)
        ctl("/panel-stuck?ms=%d" % ((tunables()["WDT_TIMEOUT_SEC"] + 20) * 1000))   # the clock's watchdog + 20 s: it was a typed 40000 (2026-12-19)
        check("a hung step: the watchdog resets the clock", follow_restart(lambda: starts(c), up, n1, "boot_line: the watchdog's restart", log))
        must(synced, 120, 1.0, "boot_line: the clock synced after the watchdog's restart")
        b = boots()
        check("... the BOOT line: a watchdog reset, in the step that hung",
              b and b[-1][1] == "TASK_WDT" and "DisplayManager::update" in b[-1][3], b[-1:])
        api_post("/api/config", {"rotationMode": mode})
    finally:
        c.stop()


def drill_no_address():
    """Networks that take the clock but give it no address (2026-11-18, from the coverage list - no
    DHCP, or its pool full): the address taken back while on one -> noticed, connecting again; none
    on any network -> three tries, then its own Wi-Fi (setup mode); addresses again -> back on a
    network by itself (its retry, PORTAL_RETRY_MS) and online."""
    c = Clock("no_address")
    try:
        must(synced, 90, 1.0, "no_address: the clock synced at its start")
        retry_s = tunables()["PORTAL_RETRY_MS"] / 1000   # the clock's own retry of its networks (asked while its page answers)
        w = default_world()
        for n in w["networks"]:
            n["dhcp"] = False
        ctl("/world", json.dumps(w).encode())
        check("its address taken back while on the network: noticed, connecting again",
              wait(lambda: W().has("logWifiIpLostWhileConnected", c.log_text()), 60, 1))
        check("no address on any network: after its tries, its own Wi-Fi (setup mode)",
              wait(lambda: W().has("logWifiConnectionTimedOutRevertingToOwnWifi", c.log_text()), 180, 2) and wait(lambda: state().get("ap"), 30, 1))
        for n in w["networks"]:
            n["dhcp"] = True
        ctl("/world", json.dumps(w).encode())
        check("addresses again: back on a network by itself (its retry, %.0f s)" % retry_s, wait(lambda: state().get("sta"), retry_s + 90, 2))
        check("... and online (time, page)", wait(synced, 90) and wait(up, 30))
    finally:
        c.stop()


def crashed_or_restarted(c):
    """The simulated clock crashed or started again since this drill started it (its run.log: the
    simulator's own lines - the crash report, or a second start)."""
    t = c.log_text()
    return "[sim] crash" in t or t.count("[sim] JewishClock ") > 1


LOW_MEMORY_ROUNDS = [0.5, 0.3, 0.1]   # % of PSRAM left free while the calendar is parsed


def low_memory_rounds(c):
    """The calendar parsed with PSRAM almost gone, while the page loads and pictures come in -
    the moment of the crash in the 2026-11-30 run (a picture upload, GET /, and the Hebcal answer's
    parse failing "NoMemory" at once; the stand-in's realloc then failed a shrink and ArduinoJson
    crashed - sim/test_psram_stand_in.py checks that part on every free amount). Each round: memory
    almost gone, a refresh forced, page and uploads until the clock says the answer was unusable,
    then memory back until the next download works."""
    unusable = lambda: W().count("logHebcalAnswerUnusableKeepingOldCalendar", c.log_text())
    works_again = lambda: W().count("logOperationWorksAgainAfterFailedAttempts", c.log_text(), W().text("logHebcalDownloadStreakName"), None)
    stop, errors = threading.Event(), []

    def hammer(kind, seed):
        while not stop.is_set():
            try:
                if kind == "page":
                    http(HOME, "/", timeout=10)
                else:
                    upload_picture(bmp16(72, 96, seed))
                    seed += 7
            except Exception as e:   # a refusal is an answer (http() gives codes); no answer at all is not
                errors.append("%s: %r" % (kind, e))
                time.sleep(0.5)   # pause-ok: after an error, the load goes on a moment later

    # Whether an amount is too small for the answer is the clock's to say, not assumed: at 0.5% the answer fitted
    # when no upload had landed before the parse (2026-12-17) and the round failed for it. Each round reads its
    # refresh's own answer (calendarAsk -> /api/status "calendarDownload"); the drill needs at least one round where
    # the answer did not fit - else it proved nothing.
    def answer_to(ask):
        d = jget(HOME, "/api/status").get("calendarDownload") or {}
        return d if d.get("ask", 0) >= ask > 0 else None

    t0, too_big = time.time(), []
    for i, pct in enumerate(LOW_MEMORY_ROUNDS):
        ctl("/psram-hog?free_pct=%s" % pct)
        before, ok_before = unusable(), works_again()
        ask = json.loads(http(HOME, "/api/calendar/refresh", data=b"") or b"{}").get("calendarAsk", 0)
        ts = [threading.Thread(target=hammer, args=(k, 100 * i + j + 11)) for j, k in enumerate(["page", "page", "upload"])]
        for th in ts:
            th.start()
        got = wait(lambda: crashed_or_restarted(c) or answer_to(ask), 60, 0.2)
        time.sleep(1)   # what follows the parse (the document freed, the retry set) - with the page still busy; pause-ok: the overlap on purpose
        stop.set()
        for th in ts:
            th.join()
        stop.clear()
        d = answer_to(ask) if got and not crashed_or_restarted(c) else None
        fitted = bool(d and d.get("ok"))
        if not fitted:
            too_big.append(pct)
        check("%s%% free: the calendar's answer %s - page and uploads answered, no crash"
              % (pct, "fitted, taken" if fitted else "too big for memory, said as the clock's memory (not the service)"),
              d is not None and not errors and (fitted or (unusable() > before and W().has("answerCalendarCauseNoMemory", d.get("why", "")))),
              (d, errors[:3]))
        ctl("/psram-hog?free_pct=-1")
        if crashed_or_restarted(c) or d is None:
            break
        if not fitted:
            back = wait(lambda b=ok_before: works_again() > b, 90, 0.5)   # the retry (Calendar.cpp retryWaitMs) with memory back
            check("... memory back: the next download works", back)
            if not back:
                break
    check("low memory: at least one round's answer too big for memory (the path this drill is for)", too_big,
          LOW_MEMORY_ROUNDS)
    log("   (%d low-memory rounds in %.0f s; too big at %s%%)" % (len(LOW_MEMORY_ROUNDS), time.time() - t0, too_big))


EXTREME_DRILLS = {"low_memory", "events_many"}   # JC_NO_EXTREME leaves these out (main())


def drill_low_memory():
    """PSRAM almost gone (2026-11-18, from the coverage list - the simulator takes it on request,
    /psram-hog): a new event saved with a warning below 20% free, refused below 10%; an Excel
    import refused; a picture that can't be held in memory doesn't stop the clock; the calendar's
    answer parsed with 0.5/0.3/0.1% free while the page loads and pictures come in (2026-11-30: a
    crash there, low_memory_rounds()); an event deleted with none free; memory back -> all as
    before. The clock runs on throughout (page, screen) - no crash, no restart."""
    c = Clock("low_memory")
    try:
        must(synced, 90, 1.0, "low_memory: the clock synced at its start")
        names = lambda: sorted(e["name"] for e in jget(HOME, "/api/events/list"))
        ev = lambda n: {"name": n, "hasG": True, "gD": 4, "gM": 4, "gY": 0, "type": "other"}
        ctl("/psram-hog?free_pct=15")
        code, said = api_post("/api/events/upsert", ev("UIT Mem A"))
        t = said.decode("utf-8", "replace")
        check("15% of PSRAM free: a new event saved, with a warning", code == 200 and '"saved":true' in t.replace(" ", "") and W().has("answerSavedButExtraMemoryLow", t), t[:160])
        ctl("/psram-hog?free_pct=5")
        before = names()
        code, said = api_post("/api/events/upsert", ev("UIT Mem B"))
        t = said.decode("utf-8", "replace")
        check("5% free: a new event refused, says why", '"saved":false' in t.replace(" ", "") and W().has("answerEventNotSavedExtraMemoryLow", t) and names() == before, t[:160])
        code, said = api_post("/api/events/import", jget(HOME, "/api/events/list") + [ev("UIT Mem C")])
        t = said.decode("utf-8", "replace")
        check("5% free: an Excel import refused, says why, nothing changed", code == 400 and W().has("answerImportRefusedExtraMemoryLow", t) and names() == before, (code, t[:160]))
        ctl("/psram-hog?free_pct=0.5")
        code, msg = upload_picture(bmp16(72, 96, 7))
        check("0.5% free: a picture upload answered (refused or kept, not shown) - the clock runs on",
              code in (200, 400, 500) and wait(up, 10) and state().get("screen") is not None, (code, msg[:100]))
        check("... the page still loads", b"<html" in http(HOME, "/").lower())
        # Kept but not in memory: tried again once memory is back (2026-12-13 - it stayed out of every list until
        # the next restart, a failure for a passing reason remembered for good)
        ctl("/psram-hog?free_pct=0")
        code, msg = upload_picture(bmp16(72, 96, 8))
        pid = json.loads(msg).get("id") if code == 200 else None
        listed = lambda: any(p.get("id") == pid for p in jget(HOME, "/api/images/list"))
        check("0% free: a picture kept but not in memory (else the next check proves nothing)", pid and not listed(), (code, msg[:100]))
        ctl("/psram-hog?free_pct=-1")
        check("... memory back: that picture loaded again by itself, in the list",
              pid and wait(listed, tunables()["PICTURE_RETRY_FIRST_MS"] / 1000 + 30, 1), pid)
        low_memory_rounds(c)
        # An event deleted with PSRAM gone: deleted, or refused saying why (the recycle bin could not
        # grow) - never a restart (2026-11-30: its push_back's bad_alloc was not caught).
        ctl("/psram-hog?free_pct=0")
        mine = [e for e in jget(HOME, "/api/events/list") if e["name"] == "UIT Mem A"]
        code, said = http(HOME, "/api/events/delete", form={"id": mine[0]["id"]}, raw=True) if mine else (None, b"")
        t = said.decode("utf-8", "replace")
        check("0% free: an event deleted, or refused saying why - the clock runs on",
              mine and (code == 200 or (code == 507 and W().has("answerNotSavedExtraMemoryRanOut", t) and "UIT Mem A" in names()))
              and not crashed_or_restarted(c), (code, t[:120]))
        ctl("/psram-hog?free_pct=-1")
        code, said = api_post("/api/events/upsert", ev("UIT Mem D"))
        check("memory back: a new event saved", code == 200 and "UIT Mem D" in names(), said[:120])
        for e in jget(HOME, "/api/events/list"):
            if e["name"].startswith("UIT Mem"):
                http(HOME, "/api/events/delete", form={"id": e["id"]})
    finally:
        c.stop()


def drill_weak_signal():
    """The signal weak, then good again (2026-11-18, the last open item of the coverage list): one
    log line when it drops below the clock's WIFI_RSSI_WEAK_DBM, one when it is back above WIFI_RSSI_RECOVERED_DBM (asked) - how long and how low.
    Every network weak, so roaming has nowhere better to go."""
    c = Clock("weak_signal")
    try:
        must(synced, 90, 1.0, "weak_signal: the clock synced at its start")
        T = tunables()   # the clock's levels (2026-11-21: -88 / -60 were copies - the numbers run moved them)
        low, good = T["WIFI_RSSI_WEAK_DBM"] - 3, T["WIFI_RSSI_RECOVERED_DBM"] + 20
        sample_s = T["WIFI_RSSI_SAMPLE_MS"] / 1000
        w = default_world()
        for n in w["networks"]:
            n["rssi"] = low
        ctl("/world", json.dumps(w).encode())
        check("signal weak: logged with its reading", wait(lambda: W().has("logWifiSignalWeak", c.diag(), low), 6 * sample_s, 1))
        for n in w["networks"]:
            n["rssi"] = good
        ctl("/world", json.dumps(w).encode())
        check("signal good again: 'recovered', how long and how low", wait(lambda: W().has("logWifiSignalRecovered", c.diag(), good, None, low), 6 * sample_s, 1))
        check("... online throughout", synced() and up())
    finally:
        c.stop()


def drill_wifi_failover():
    """The network it's on disappears: it joins the other known one."""
    c = Clock("wifi_failover")
    try:
        must(synced, 90, 1.0, "wifi_failover: the clock synced at its start")
        w = default_world()
        first = state_reading().get("ssid")
        for n in w["networks"]:
            if n["ssid"] == first:
                n["up"] = False
        ctl("/world", json.dumps(w).encode())
        other = wait(lambda: (lambda s: s.get("sta") and s.get("ssid") != first and s["ssid"])(state()), 120)
        check("Wi-Fi: its network gone -> joins the other known one", other, "%s -> %s" % (first, other))
        check("Wi-Fi: the page answers again", wait(up, 30))
        txt = c.log_text()
        check("Wi-Fi: the drop is logged (reason 200)", W().has("logWifiDisconnectedEvent", txt, 200))
    finally:
        c.stop()


def to_friday_morning():
    """The drill clock to the coming Friday, 10:00 (debug time), its calendar for that day in:
    a drill that needs candle lighting, or the full set of slides, must not depend on the
    day it runs - two failed on a Sunday night (2026-11-08)."""
    d = clock_today()
    d += datetime.timedelta(days=(4 - d.weekday()) % 7 or 7)   # the next Friday, never today
    api_post("/api/debug/time", {"local": d.isoformat() + "T10:00"})
    return wait(lambda: jget(HOME, "/api/calendar").get("candleTime"), 120, 2)


def drill_wifi_all_down():
    """No known network around: setup mode; back when one returns (PORTAL_RETRY_MS)."""
    c = Clock("wifi_all_down")
    try:
        must(synced, 90, 1.0, "wifi_all_down: the clock synced at its start")
        # the clock's own words, asked before its home network goes (Texts.h)
        UNREACH, SETUP_LINE = stext("screenNoInternet"), stext("screenSetupJoinWifiAndOpenAddress")   # the setup line: up to its first variable part
        T = tunables()   # the clock's own numbers, never copies (the user, 2026-11-19)
        EVERY_N, STARTUP_S = T["OFFLINE_NOTICE_EVERY_N_ROUNDS"], T["BOOT_OVERLAY_MS"] / 1000
        check("a Friday morning on the drill clock (its calendar in)", to_friday_morning())
        # The startup minutes count from the clock's start (main.cpp BOOT_OVERLAY_MS): started again now (the day
        # kept - debug time is a setting), so they hold the Wi-Fi's going - not used up by the setup above
        # (2026-12-10: in the numbers runs, 4 of 48, they had ended before the notice came)
        offset = jget(HOME, "/api/config").get("debugTimeOffset")
        check("... the day written to its settings file before the restart",
              wait(lambda: saved_config(c).get("debugTimeOffset") == offset, 30, 0.5), (offset, saved_config(c).get("debugTimeOffset")))
        n0 = starts(c)
        ctl("/reset")
        follow_restart(lambda: starts(c), up, n0, "wifi_all_down: the reset", log)
        must(synced, 90, 1.0, "wifi_all_down: the clock synced after the reset")
        w = default_world()
        for n in w["networks"]:
            n["up"] = False
        ctl("/world", json.dumps(w).encode())
        # Once online, the clock's own Wi-Fi stays its synchronized one ("JewishClock"):
        # the full page must work there (a redirect loop before 2.1.1), and the screen
        # keeps its slides plus "Internet unreachable" - every round in the startup
        # minutes, then every 4th (the user, 2026-11-06).
        first = wait(lambda: UNREACH in state().get("screen", ""), T["OFFLINE_NOTICE_AFTER_MS"] / 1000 + 40, 0.5)
        check("Wi-Fi all gone: 'Internet unreachable' on screen within %.0f s" % (T["OFFLINE_NOTICE_AFTER_MS"] / 1000 + 40), first)
        # The coming rounds asked of the clock (/state?rounds - its own round code, live state), not
        # watched for minutes (2026-11-18: the drill took 10 min, most of it watching the screen)
        def rounds(n=8):
            return rounds_reading(n)
        def notice_in(rs):
            return [any(UNREACH in sl for sl in r) for r in rs]
        # where the clock is in its startup minutes: its own time since this start (/state "sinceStartMs"), read
        # after the rounds were asked - not the PC's time since /reset was sent (2026-12-13: a slow restart made
        # the PC count startup seconds the clock had not had)
        rs = rounds()
        asked_at = state_reading()["sinceStartMs"] / 1000
        check("Wi-Fi all gone, startup minutes (%.0f s of %.0f after the start): notice every round, slides between" % (asked_at, STARTUP_S),
              asked_at < STARTUP_S and rs and all(notice_in(rs)) and all(len(r) >= 2 for r in rs), [len(r) for r in rs])
        setup_seen = any(SETUP_LINE in sl for r in rs for sl in r)
        code, page = http(AP, "/", raw=True)
        check("Wi-Fi all gone: the page works on the clock's own Wi-Fi", code == 200 and b"<html" in page.lower(), "status %s" % code)
        check("Wi-Fi all gone: its settings answer there", "wifiSSID" in jget(AP, "/api/config"))
        past = wait(lambda: state_reading()["sinceStartMs"] / 1000 > STARTUP_S + 20, STARTUP_S + 120, 1)   # past them, by its time
        check("... the clock past its startup minutes (its own time since the start)", past, state_reading()["sinceStartMs"])
        rs = rounds(3 * EVERY_N)
        on = notice_in(rs)
        check("Wi-Fi all gone, later: notice every %dth round" % EVERY_N, 2 <= sum(on) <= 4 and any(len(r) >= 2 for r in rs),
              "%d of %d rounds" % (sum(on), len(on)))
        setup_seen |= any(SETUP_LINE in sl for r in rs for sl in r)
        check("Wi-Fi all gone: never the setup line (its Wi-Fi is JewishClock)", not setup_seen)
        for n in w["networks"]:
            n["up"] = True
        ctl("/world", json.dumps(w).encode())
        back = wait(lambda: state().get("sta"), T["PORTAL_RETRY_MS"] / 1000 + 80, 3)
        check("Wi-Fi back: rejoins by itself within its retry (%.0f s)" % (T["PORTAL_RETRY_MS"] / 1000), back)
        check("Wi-Fi back: notice gone", wait(lambda: not any(notice_in(rounds(6))), 30, 1))
    finally:
        c.stop()


def drill_setup_then_back():
    """Started with no network it can join: setup mode, its own Wi-Fi "...-Setup". The network
    comes back: it rejoins - and its own Wi-Fi must be called by the clock's name again. Found at
    the parents' 2026-11-20: 2.1.2, 9 days up, on the home Wi-Fi, still broadcasting
    "JewishClock-Setup" (its page said "JewishClock"); a power cycle fixed it."""
    c = Clock("setup_then_back")
    try:
        must(synced, 90, 1.0, "setup_then_back: the clock synced at its start")
        name = jget(HOME, "/api/config")["projectName"]
        retry_s = tunables()["PORTAL_RETRY_MS"] / 1000
        set_world(networks_up=False)
        ctl("/power-cut")
        check("no network at the start: setup mode", wait(in_setup_mode, 180, 2))
        check("... its own Wi-Fi under the setup name", wait(lambda: state().get("apSsid", "").endswith("Setup"), 30, 1),
              state().get("apSsid"))
        set_world(networks_up=True)
        check("the network back: rejoined by itself (its retry, %.0f s)" % retry_s,
              wait(lambda: state().get("sta"), retry_s + 90, 2) and wait(synced, 90, 1))
        check("... its own Wi-Fi called by the clock's name again (%r), not the setup name" % name,
              wait(lambda: state().get("apSsid") == name, 60, 1), state().get("apSsid"))
        radio = state_reading().get("apSsid")   # no answer from the control port = an error saying so, not an empty name
        check("... and its page says what the radio says", jget(HOME, "/api/status").get("apSsid") == radio,
              (jget(HOME, "/api/status").get("apSsid"), radio))
    finally:
        c.stop()


def drill_wrong_password():
    c = Clock("wrong_password")
    try:
        must(synced, 90, 1.0, "wrong_password: the clock synced at its start")
        w = default_world()
        for n in w["networks"]:
            n["password"] = n["password"] + "x"   # the router's password changed
        ctl("/world", json.dumps(w).encode())
        ctl("/reset")
        setup = wait(in_setup_mode, 180, 2)
        check("wrong password: ends in setup mode", setup)
        check("wrong password: logged as auth failure (202)", c.logged("logWifiDisconnectedEvent", 202))
        # the log's lines (2026-12-02): the reason's name and the network, and one line for the failing joins.
        # Its printed copy: in setup mode the clock isn't on the home network to ask
        log = c.log_text()
        check("... the log: reason 202 by name, which network; joining failing - once, not per try",
              W().has("logWifiDisconnectedWithReason", log, 202, None, w["networks"][0]["ssid"])
              and W().count("logOperationFailing", log, W().text("logWifiJoiningKnownNetworksStreakName")) == 1,
              [ln for ln in log.splitlines() if "WIFI" in ln][-5:])
    finally:
        c.stop()


def drill_no_internet():
    """On Wi-Fi without internet: no time, no calendar - and back once it returns."""
    c = Clock("no_internet")
    try:
        w = None
        must(lambda: state().get("sta"), 60, 1.0, "no_internet: the clock on its Wi-Fi at its start")
        w = default_world()
        for n in w["networks"]:
            n["internet"] = False
        ctl("/world", json.dumps(w).encode())
        n0 = starts(c)
        ctl("/power-cut")
        follow_restart(lambda: starts(c), up, n0, "no_internet: the power cut", log)
        must(lambda: state().get("sta"), 60, 1.0, "no_internet: the clock on its Wi-Fi after the power cut")
        unsynced = stays(lambda: not jget(HOME, "/api/status").get("synced"), 20)
        st = jget(HOME, "/api/status")
        check("no internet: Wi-Fi up, time NOT synced (watched 20 s)", unsynced, "synced=%s" % st.get("synced"))
        code, page = http(HOME, "/", raw=True)
        check("no internet: page = 'initializing'", W().has("answerClockInitializing", page.decode("utf-8", "replace")))
        for n in w["networks"]:
            n["internet"] = True
        ctl("/world", json.dumps(w).encode())
        # (2026-11-21, the user: a silent time server may be no internet at all - checked elsewhere, the
        # servers not held to blame, and the moment the internet answers again, the time)
        check("no internet: the clock checked the internet and logged it gone, not the time servers",
              W().has("logOperationFailing", c.diag(), W().text("logInternetCheckStreakName")) and not W().has("logTimeServerRestingNotAsked", c.diag()), c.diag()[-300:])
        gap = tunables()["PROBE_MIN_GAP_MS"] / 1000
        check("internet back: the time within the internet check's spacing (%.0f s), logged" % gap,
              wait(synced, gap + 30) and wait(lambda: W().has("logInternetAnswersAgainAskingTimeNow", c.diag()), 10, 0.5))
    finally:
        c.stop()


def drill_internet_outage():
    """The router's internet gone while its Wi-Fi stays up (2026-12-06, the router froze for 8 minutes): until
    then nothing asked whether the internet was there - only a silent time server did, every 6 h - and the
    screen said nothing. Now a request without an answer checks the internet at once, the log says what
    didn't answer, the screen says "No internet!", and the clock watches until it is back."""
    c = Clock("internet_outage")
    try:
        need("the clock running, its time in", wait(synced, 90))
        need("... its calendar in", wait(lambda: jget(HOME, "/api/calendar").get("hebrewDate"), 120, 2))
        before = internet_checks(c)   # the clock's own first ask of the feed is answered by the run's stand-in: no check follows
        check("internet there: no internet check started yet (none asked for)", not before, before)
        T = tunables()
        UNREACH, EVERY_N = stext("screenNoInternet"), T["OFFLINE_NOTICE_EVERY_N_ROUNDS"]
        streak = W().text("logInternetCheckStreakName")

        def rounds(n=3 * EVERY_N):
            return rounds_reading(n)
        said = lambda: any(UNREACH in sl for r in rounds() for sl in r)
        check("internet there: no notice on the screen", not said())
        w = default_world()
        for n in w["networks"]:
            n["internet"] = False   # the Wi-Fi stays up
        ctl("/world", json.dumps(w).encode())
        cut_at = time.time()
        http(HOME, "/api/location/detect")   # something asks the internet (Settings' Detect)
        check("internet gone, Wi-Fi up: a request without an answer -> the internet checked, logged with why",
              wait(lambda: W().has("logOperationFailing", c.diag(), streak, None), 30, 0.5)
              and W().has("logRequestNoConnection", c.diag()), c.diag()[-400:])
        check("... the check says who asked: a request the cut broke (a lookup, download or feed ask)",
              wait(lambda: len(internet_checks(c)) > 0, 30, 0.5), internet_checks(c))
        check("... the clock still on its Wi-Fi", state_reading().get("sta"))
        shown = wait(said, T["OFFLINE_NOTICE_AFTER_MS"] / 1000 + 40, 1)
        check("... \"%s\" on the screen within %.0f s" % (UNREACH, T["OFFLINE_NOTICE_AFTER_MS"] / 1000 + 40), shown,
              "%.0f s after the cut" % (time.time() - cut_at))
        for n in w["networks"]:
            n["internet"] = True
        ctl("/world", json.dumps(w).encode())
        # ... and a request answering before the clock's next check: that answer ends the outage, and its end must
        # be in the log too (2026-12-06: only the check's own answer wrote it - a loop pass lost it on timing)
        http(HOME, "/api/location/detect")
        gap = T["PROBE_MIN_GAP_MS"] / 1000
        back = wait(lambda: W().has("logOperationWorksAgainAfterFailedAttempts", c.diag(), streak, None, None), gap + 30, 1)
        check("internet back: noticed within the checks' spacing (%.0f s), logged" % gap, back, c.diag()[-300:])
        check("... the notice gone from the screen", wait(lambda: not said(), 30, 1))
        # every check of this drill was asked for by a request the cut broke (or the check watching the outage)
        no_other_internet_checks(c, "internet_outage", "logInternetCheckAskerPlaceLookup", "logInternetCheckAskerCalendarDownload",
                                 "logInternetCheckAskerUpdateFeed", "logInternetCheckAskerTimeServer", "logInternetCheckAskerEarlierCheck")
    finally:
        c.stop()


def drill_settings_power_cut():
    """A saved change survives a later power cut; cuts around saves leave a readable settings file and a clock that
    starts. (Whether a change cut within its seconds of quiet is kept is not tested: rare, and the person just
    changes it again - the user, 2026-12-06.)"""
    c = Clock("settings_power_cut")
    try:
        must(synced, 90, 1.0, "settings_power_cut: the clock synced at its start")
        quiet_s = tunables()["CONFIG_SAVE_QUIET_MS"] / 1000
        api_post("/api/config", {"scrollSpeed": 5})
        check("settings: the change written to its file", wait(lambda: saved_config(c).get("scrollSpeed") == 5, 10 + 2 * quiet_s, 0.25))
        n0 = starts(c)
        ctl("/power-cut")
        follow_restart(lambda: starts(c), up, n0, "settings_power_cut: the power cut", log)
        must(synced, 90, 1.0, "settings_power_cut: the clock synced after the power cut")
        check("settings: saved change survives a power cut", jget(HOME, "/api/config").get("scrollSpeed") == 5)
        for i in range(3):   # cuts while saving
            api_post("/api/config", {"scrollSpeed": 2 + i % 3})
            time.sleep(quiet_s * (1.0 + 0.05 * i))   # pause-ok: the cut straddles the save, which comes after the clock's quiet (asked)
            n0 = starts(c)
            ctl("/power-cut")
            if not follow_restart(lambda: starts(c), up, n0, "settings_power_cut: a cut around a save", log):
                check("settings_power_cut: the clock back after a cut around a save - not reached within 240 s", False)
        cfg = json.loads(read_clock_text(c.fs / "config.json"))
        check("settings: config.json intact after 8 cuts around saves", "wifiSSID" in cfg and cfg.get("wifiSSID"))
    finally:
        c.stop()


def drill_light():
    c = Clock("light")
    try:
        must(synced, 90, 1.0, "light: the clock synced at its start")
        check("light: sensor in use (as set)", jget(HOME, "/api/config").get("useLightSensor"))
        ctl("/light?lux=2")
        bright0 = jget(HOME, "/api/status")["brightnessPct"]
        wait(lambda: jget(HOME, "/api/status")["brightnessPct"] != bright0, 30, 0.25)   # it has started to follow
        dark = steady(lambda: jget(HOME, "/api/status")["brightnessPct"])
        ctl("/light?lux=800")
        wait(lambda: jget(HOME, "/api/status")["brightnessPct"] != dark, 30, 0.25)
        bright = steady(lambda: jget(HOME, "/api/status")["brightnessPct"])
        dark, bright = dark or 0, bright or 0
        check("light: brighter room -> brighter screen", bright > dark, "%.1f%% at 2 lux, %.1f%% at 800 lux" % (dark, bright))
        # A sensor that stops answering (2026-12-13): the fixed level held, said in Settings, back by itself
        fixed = jget(HOME, "/api/config")["brightPct"]
        check("light: the fixed level is not the level at 800 lux (else the next checks prove nothing)", abs(fixed - bright) >= 2,
              "fixed %s%%, at 800 lux %.1f%%" % (fixed, bright))
        ctl("/light?fail=1")
        check("light: reads failing -> the fixed level", wait(lambda: abs(jget(HOME, "/api/status")["brightnessPct"] - fixed) < 0.5, 60, 0.5),
              "%s%%, fixed %s%%" % (jget(HOME, "/api/status")["brightnessPct"], fixed))
        p = wait(lambda: problem("light"), 10, 0.5) or {}
        check("light: reads failing -> listed in Settings, as not answering", W().has("answerLightSensorNotAnswering", p.get("text", "")), p)
        ctl("/light?fail=0")
        check("light: reads again -> following the room again", wait(lambda: abs(jget(HOME, "/api/status")["brightnessPct"] - bright) < 0.5, 60, 0.5),
              "%s%%, at 800 lux before %s%%" % (jget(HOME, "/api/status")["brightnessPct"], bright))
        p = problem("light")
        check("light: reads again -> put right (listed until 'OK, seen')", p.get("putRight") and not p.get("active"), p)
    finally:
        c.stop()


SETTINGS_CHANGE = {   # every setting the page posts to /api/config (WebUI.cpp), each to a value it doesn't have
    "rolloverMode": 0, "use24Hour": False, "rotationMode": 1, "messageDwellSec": 7, "separator": " ~ ",
    "scrollSpeed": 6, "fontCharGapPx": 2, "fontWordGapPx": 12, "fontWidthScalePct": 90, "brightPct": 60,
    "useLightSensor": False, "nightPct": 20.5, "dayPct": 80, "roomDarkPct": 3, "roomLightPct": 70, "learnRoomLight": False,
    "calibX": 2, "calibY": 30, "calibW": 470, "calibH": 95, "calibTearUs": 9000,
    "showHebrewYear": False, "showShabbatShalom": True, "showRoshChodesh": False, "showFasts": False, "omerMode": 1,
    "showSpecialShabbat": False, "showLiturgical": False, "showSwitchover": False, "prayerSwitchDays": 1, "nusach": 1,
    "eventDayChange": 1,
}


def same(a, b):
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) < 0.06
        except (TypeError, ValueError):
            return False
    return a == b


def drill_settings_roundtrip():
    """Every setting: changed from the page's API, read back, still so after a restart; nothing else moves."""
    c = Clock("settings_roundtrip")
    try:
        must(synced, 90, 1.0, "settings_roundtrip: the clock synced at its start")
        before = jget(HOME, "/api/config")
        order = before.get("contentOrder")
        new_order = list(reversed(order)) if isinstance(order, list) else list(reversed(order.split()))
        freq = before.get("contentFrequency") or {}
        new_freq = {k: (0 if v else 1) for k, v in freq.items()}
        change = dict(SETTINGS_CHANGE, contentOrder=new_order, contentFrequency=new_freq,
                      wifiSSID3="DrillNet", wifiPassword3="drill-pass-1")
        code, said = api_post("/api/config", change)
        check("settings: all accepted in one go", code == 200, said.decode()[:40])

        def compare(cfg, when):
            bad = [k for k, v in SETTINGS_CHANGE.items() if not same(cfg.get(k), v)]
            got_order = cfg.get("contentOrder"); got_order = got_order.split() if isinstance(got_order, str) else got_order
            if got_order != new_order: bad.append("contentOrder")
            if {k: v for k, v in (cfg.get("contentFrequency") or {}).items() if k in new_freq} != new_freq: bad.append("contentFrequency")
            if cfg.get("wifiSSID3") != "DrillNet": bad.append("wifiSSID3")
            check("settings: every change %s" % when, not bad, "differ: %s" % bad if bad else "%d settings" % (len(SETTINGS_CHANGE) + 3))
            untouched = [k for k in before if k not in change and k not in ("wifiPassword", "wifiPassword2", "wifiPassword3", "debugTimeOffset")
                         and not same(before[k], cfg.get(k))]
            check("settings: nothing else changed %s" % when, not untouched, "changed: %s" % untouched)
        compare(jget(HOME, "/api/config"), "read back at once")
        check("settings: written to the settings file", wait(lambda: saved_config(c).get("wifiSSID3") == "DrillNet"
              and saved_config(c).get("contentOrder") == jget(HOME, "/api/config").get("contentOrder"), 30, 0.25))
        n0 = starts(c)
        ctl("/reset")
        if not follow_restart(lambda: starts(c), up, n0, "settings_roundtrip: the reset", log):
            check("settings_roundtrip: the clock back after the reset - not reached within 240 s", False)
        compare(jget(HOME, "/api/config"), "after a restart")
        api_post("/api/config", {"wifiSSID3": ""})
        check("settings: a network removed again", wait(lambda: jget(HOME, "/api/config").get("wifiSSID3", "") == "", 10, 0.25))
    finally:
        c.stop()


def drill_day_change():
    """The Hebrew date changes at nightfall (צאת הכוכבים), live, as the clock runs into it."""
    c = Clock("day_change")
    try:
        must(synced, 90, 1.0, "day_change: the clock synced at its start")
        # Midday first: after nightfall the calendar has no "tzeit" left for the day.
        today = clock_today().isoformat()
        # The day's own daytime Hebrew day, from the clock's converter. After each jump the clock's answers are
        # read only once it shows that day (2026-12-04: read right after a jump from 21:45 back to noon, the
        # calendar still held the evening's - Shabbat's - day, and its nightfall: 17:16 for Friday's 17:08).
        gy, gm, gd = map(int, today.split("-"))
        code, b = api_post("/api/calendar/convert", {"from": "g", "y": gy, "m": gm, "d": gd, "afterSunset": False})
        day_hd = json.loads(b).get("d")

        def daytime():
            return jget(HOME, "/api/status").get("todayHDay") == day_hd
        api_post("/api/debug/time", {"local": today + "T12:00"})
        wait(daytime, 60, 0.5)
        cal = wait(lambda: (lambda x: x if x.get("tzeit") else None)(jget(HOME, "/api/calendar")), 90, 2)
        need("day change: the day's calendar in (its nightfall known)", cal, jget(HOME, "/api/calendar").get("hebrewDate"))
        tzeit, before = cal["tzeit"], cal["hebrewDate"]
        h, m = map(int, tzeit.split(":"))
        t = h * 60 + m - 2   # two minutes before nightfall
        api_post("/api/debug/time", {"local": "%sT%02d:%02d" % (today, t // 60, t % 60)})
        check("day change: two minutes before nightfall (%s) the day's own Hebrew date" % tzeit,
              wait(lambda: daytime() and jget(HOME, "/api/calendar")["hebrewDate"] == before, 60, 0.5),
              (jget(HOME, "/api/status").get("todayHDay"), day_hd, jget(HOME, "/api/calendar")["hebrewDate"], before))
        seen_before = jget(HOME, "/api/calendar")["hebrewDate"]
        after = wait(lambda: (lambda d: d if d != seen_before else None)(jget(HOME, "/api/calendar")["hebrewDate"]), 300, 5)
        check("day change: Hebrew date moves on at nightfall (%s)" % tzeit, after, "%s -> %s" % (seen_before, after))
        shown = wait(lambda: (lambda s: s if after and after in s else None)(state().get("screen", "")), 120, 0.5)
        check("day change: the screen shows the new date", shown, (shown or "")[:60])
        api_post("/api/debug/time", {"offset": 0})
    finally:
        c.stop()


def drill_place_follows_network():
    """Each network has its place: moving to the other one switches city (and candle times)."""
    c = Clock("place_follows_network")
    try:
        must(synced, 90, 1.0, "place_follows_network: the clock synced at its start")
        cfg = jget(HOME, "/api/config")
        ssids = [cfg.get("wifiSSID"), cfg.get("wifiSSID2")]
        places = [p.get("city") for p in cfg.get("places", [])]
        here = state_reading().get("ssid")
        other = ssids[1] if here == ssids[0] else ssids[0]
        want = places[ssids.index(other)]
        check("a Friday morning on the drill clock (its calendar in)", to_friday_morning())
        city0, candle0 = cfg.get("city"), jget(HOME, "/api/calendar").get("candleTime")
        w = default_world()
        for n in w["networks"]:
            n["up"] = n["ssid"] == other
        ctl("/world", json.dumps(w).encode())
        must(lambda: state().get("ssid") == other and state().get("sta"), 120, 1.0, "place_follows_network: the clock moved to the other network")
        city = wait(lambda: (lambda x: x if x == want else None)(jget(HOME, "/api/config").get("city")), 60)
        check("place: on %s the place is %s" % (other, want), city, "%s -> %s" % (city0, jget(HOME, "/api/config").get("city")))
        # The calendar is fetched for the new place (its latitude in Hebcal's request) and
        # gives a candle time. Not "the minute changed": two cities 30 km apart often light at
        # the same minute (the home city and the home city on 2026-11-20: both 16:18 - failed 2026-11-13).
        # The calendar the clock shows IS the new place's - its own stamp (/api/calendar "forPlace": lat,lon,...), not
        # the request's latitude in the log, which held while a failed download left the old place's times
        # (2026-12-13) - and gives a candle time.
        p = cfg["places"][ssids.index(other)]
        stamp = "%.4f,%.4f," % (p["lat"], p["lon"])
        cal = wait(lambda: (lambda k: k if k.get("forPlace", "").startswith(stamp) and k.get("candleTime") else None)(jget(HOME, "/api/calendar")), 150, 3) or {}
        check("place: candle lighting follows (%s: the calendar shown is for %s)" % (want, stamp.rstrip(",")), city0 == want or bool(cal),
              "%s -> %s, calendar for %s" % (candle0, cal.get("candleTime"), jget(HOME, "/api/calendar").get("forPlace")))
    finally:
        c.stop()


def drill_log_rotation():
    """The diagnostic log at its cap (128 KB per file since 2026-11-07): moves to .old, keeps writing, stays readable."""
    c = Clock("log_rotation")
    try:
        must(synced, 90, 1.0, "log_rotation: the clock synced at its start")
        cap = jget(HOME, "/api/limits")["logFileMaxBytes"]
        lines = int(cap * 1.3 / 170) + 1   # each line ~170 bytes with its time and category: past one file's cap
        for i in range(lines):
            http(HOME, "/api/debug/diagnostic-log/note", form={"msg": "drill line %05d " % i + "x" * 130})
        last = "drill line %05d " % (lines - 1)
        check("log: the last line written to its file",
              wait(lambda: last in read_clock_text(c.fs / "log" / "diagnostic_log.txt", "utf-8"), 60, 0.25))
        log = c.diag()
        cur = c.fs / "log" / "diagnostic_log.txt"
        old = c.fs / "log" / "diagnostic_log.old.txt"
        check("log: rotated at the cap (.old exists)", old.exists(), "%d / %d bytes" % (cur.stat().st_size if cur.exists() else -1, old.stat().st_size if old.exists() else -1))
        check("log: current file stays within its cap (%d bytes) + one line" % cap, cur.exists() and cur.stat().st_size <= cap + 1024,
              cur.stat().st_size if cur.exists() else None)
        check("log: the last line is in what the page gets", "drill line %05d" % (lines - 1) in log)
    finally:
        c.stop()


def drill_health_record():
    """The hourly health record on the full simulator (2026-12-21, include/HealthRecord.h): the file the clock writes
    on its own, what GET /api/debug/health serves of it, an hour that ends (the debug time moved an hour on), a
    restart the clock makes (the hour in progress written first, as a partial line), and a flash that can't take the
    write (said in the log with its reason, kept, written when there is room - never lost, never the clock stopped).
    The statistics, the cap, the daily moment and the unreadable file are tested on jcsim (test_health_record.py)."""
    import re
    c = Clock("health_record")
    try:
        must(synced, 90, 1.0, "health_record: the clock synced at its start")
        # /api/status uptimeMs carries the pass's --uptime-start (half / wrap / 1000y): "ran long enough" is measured from here
        up_at_start_ms = jget(HOME, "/api/status").get("uptimeMs", 0)
        rec = c.fs / "log" / "health_record.txt"
        old = c.fs / "log" / "health_record.old.txt"

        def tab(path=rec):
            return Table(file=path)   # the file as the table it is (sim/health_table.py): its header names every column
        def lines(path=rec):   # the rows the clock wrote (the padding line below is of another width)
            t = tab(path)
            return [r for r, c in zip(t.rows, t.cells) if len(c) == len(t.header)]
        waiting = lambda: jget(HOME, "/api/status").get("writesWaiting", "?")
        # the unsynced start hour ends when the time comes: the first row of this start, written on a still screen
        check("the first row (the hour before the first time sync) is written", wait(lambda: lines(), 120, 1), lines())
        first = lines()[0] if lines() else {}
        t0 = tab()
        check("... it is the unsynced hour (no hour in its first cell), names the firmware and the reset reason; the header is the fixed columns first, every row as wide as it",
              first.get(HOUR) == "" and first.get(FIRMWARE) and first.get(REASON) == "POWERON" and t0.header[:len(FIXED)] == FIXED and t0.whole_width, (first, t0.header[:8]))
        check("... every value this clock can read is a number, never made up: the simulator has no internal-heap numbers (empty cells), and the rest is plain digits",
              all(re.fullmatch(r"-?\d*", c) for r in t0.cells for c, name in zip(r, t0.header) if name not in (NOTE, FIRMWARE, REASON))
              and all(first.get(c, "") == "" for c in t0.columns_of("heapFree") + t0.columns_of("chipTempTenthC")) and t0.columns_of("heapFree"), lines()[-1:])

        def served(part=""):
            return http(HOME, "/api/debug/health" + part, raw=True)
        check("GET /api/debug/health is the file as it is on the flash",
              wait(lambda: served()[0] == 200 and served()[1] == read_clock_bytes(rec), 20, 0.5), (served()[0], len(served()[1]), rec.stat().st_size))
        code, body = served("?part=old")
        check("... ?part=old with no previous file: an empty answer", code == 200 and body == b"" and not old.exists(), (code, body[:40]))
        # an hour ends: the clock moved one hour on (debug time) - its line, on the hour. First the clock has run long enough
        # for a reading (the first comes HEALTH_FIRST_SAMPLE_MS after the start, the next every HEALTH_SAMPLE_INTERVAL_MS)
        T = tunables()
        read_after_ms = T["HEALTH_FIRST_SAMPLE_MS"] + 2 * T["HEALTH_SAMPLE_INTERVAL_MS"]
        must(lambda: jget(HOME, "/api/status").get("uptimeMs", 0) > up_at_start_ms + read_after_ms, read_after_ms / 1000 + 60, 1.0,
             "health_record: the clock ran long enough for two readings")
        n0 = len(lines())
        code, _ = api_post("/api/debug/time", {"offset": 3600})
        check("the clock moved an hour on", code == 200, code)
        check("... the hour that ended is written: one more line", wait(lambda: len(lines()) > n0, 90, 1), (n0, len(lines())))
        ended = lines()[n0] if len(lines()) > n0 else {}
        t1 = tab()
        check("... its row has its hour (a number) and holds the sample's own kinds of numbers (a PSRAM and a flash size, the log's size: all five of each)",
              ended.get(HOUR, "") != "" and int(ended[HOUR]) > 0 and all(t1.gauge(ended, k) is not None and None not in t1.gauge(ended, k)
                                                                         for k in ("fsTotalBytes", "logBytes", "psramFree")), ended)
        check("... nothing is left waiting for the flash (/api/status writesWaiting)", wait(lambda: "HealthRecord" not in waiting(), 30, 1), waiting())
        # the daily clean-up's moment, as this clock says it (the same rule the screen simulator's test checks): clear of the night's update window and of midnight
        at, spread, late = T["AUTO_INSTALL_AT_MINUTES"], T["AUTO_INSTALL_SPREAD_MINUTES"], T["AUTO_INSTALL_LATE_MINUTES"]
        pm = T["HEALTH_PURGE_AT_MINUTES"]
        check("the clean-up's daily moment (minute %d of the day) is clear of the update window (%d-%d), of midnight and of the full hours by 20 minutes at least, and not on a half hour" % (pm, at - spread, at + spread + late),
              (pm >= at + spread + late + 20 or pm <= at - spread - 20) and 20 <= pm <= 24 * 60 - 20 and min(pm % 60, 60 - pm % 60) >= 20 and pm % 30 != 0, (pm, at, spread, late))
        # a restart the clock makes: the hour in progress is written first
        check("(before the restart: no partial row yet)", not any(ln.get(NOTE) for ln in lines()), [(l.get(HOUR), l.get(NOTE)) for l in lines()])
        bk = jget(HOME, "/api/backup")
        n1 = starts(c)
        for _ in range(12):   # 503 = "checking the name against the networks nearby, ask again" - as the page does
            code, _ = api_post("/api/restore", {"version": bk.get("version"), "config": bk["config"]})
            if code != 503:
                break
            time.sleep(5)   # pause-ok: the clock said ask again (503), as the page does
        check("a restart asked for (a backup restored): accepted", code == 200, code)
        if not follow_restart(lambda: starts(c), up, n1, "health_record: the restart after a restore", log):
            check("health_record: the clock back after the restore - not reached within 240 s", False)
        must(synced, 120, 1.0, "health_record: the clock synced after the restart")
        check("the restart wrote the hour in progress first: a partial row (its note), the rows before it as they were",
              any(ln.get(NOTE) == "partial" for ln in lines()), [(l.get(HOUR), l.get(NOTE)) for l in lines()])
        check("... and the new start's first row (the hour before its time sync) names the firmware and a software reset",
              wait(lambda: any(ln.get(REASON) == "SW" for ln in lines()), 90, 1), [(l.get(HOUR), l.get(REASON)) for l in lines()])
        check("... the same columns as before the restart: one file, no previous one", not old.exists() and tab().header == t0.header)
        # the clean-up on this clock: a row older than the retention (an earlier start's, found at the first look after the start)
        # is dropped - the header and the other rows as they were, no copy left, said in the log
        c.stop()
        before = tab()
        ancient = "\t".join(["1"] + [""] * (len(before.header) - 1)).encode() + b"\n"   # hour 1 = 1970
        head_end = read_clock_bytes(rec).index(b"\n") + 1
        have = read_clock_bytes(rec)
        rec.write_bytes(have[:head_end] + ancient + have[head_end:])
        c.start()
        check("the clean-up on the clock: a row older than the retention is dropped at the first look after the start (said in the log with the file and the days)",
              c.logged("logHealthRecordCleaned", "/log/health_record.txt", T["HEALTH_KEEP_DAYS"], timeout=120)
              and all(r.get(HOUR) != "1" for r in lines()), (c.log_text()[-300:], [r.get(HOUR) for r in lines()][:3]))
        must(synced, 120, 1.0, "health_record: the clock synced after the clean-up's restart")
        check("... the header and every other row as they were, no copy left, nothing waiting for the flash",
              read_clock_bytes(rec).startswith(have[:head_end]) and len(lines()) >= len(before.rows) and not (c.fs / "log" / "health_record.txt.tmp").exists()
              and wait(lambda: "HealthRecord" not in waiting(), 60, 1), (waiting(), len(lines()), len(before.rows)))
        # a flash that can't take the write. The file ends exactly at a block's end (a padding row), so the next row needs
        # a new block - a row fitting the last block's room would be written even on a full flash
        c.stop()
        have = read_clock_bytes(rec)
        pad = -(len(have) + len(b"\t\n")) % 4096
        rec.write_bytes(have + b"\t" + b"x" * pad + b"\n")
        check("(made ready: the file ends at a block's end)", rec.stat().st_size % 4096 == 0, rec.stat().st_size)
        free = fill_flash(c.fs)
        check("flash filled to the last block", free > 0, "%d blocks were free" % free)
        n2 = len(lines())   # the record's own rows (the padding row is of another width)
        c.start()
        check("full flash: the clock starts and runs", wait(synced, 120))
        streak = W().text("logHealthRecordWriteStreakName")
        check("full flash: the hour that ended (the one before the time sync) could not be written - said in the log with its reason, kept",
              c.logged("logOperationFailing", streak, None, timeout=90) and "HealthRecord" in waiting(), (waiting(), c.log_text()[-300:]))
        (c.fs / "filler.bin").unlink()
        check("room again: written by the clock's own next try, said so", c.logged("logOperationWorksAgainAfterFailedAttempts", streak, None, None, timeout=200)
              and wait(lambda: len(lines()) > n2 and "HealthRecord" not in waiting(), 60, 1), (n2, len(lines()), waiting()))
        t2 = tab()
        check("... the file: whole rows, at most one cut row from the failed try (besides the padding row), the clock running",
              sum(1 for c2 in t2.odd if not (len(c2) == 2 and c2[0] == "")) <= 1 and up(), t2.odd[:2])
    finally:
        c.stop()


def damaged_pictures_and_files(c):
    """Part of drill_corrupt_files (2026-11-18, from the coverage list): event pictures broken in
    every way the loader checks - the event shows its type icon instead, the clock runs on - and a
    valid xRGB1555 picture shows; a garbage time file, settings starting with a BOM, a calendar
    file with an impossible Hebrew date for today."""
    import struct
    src = (ROOT / "Data" / "IMG" / "Baby.bmp").read_bytes()   # 80x96, 16-bit BI_BITFIELDS 565

    def patched(at, fmt, value, data=src):
        b = bytearray(data)
        struct.pack_into(fmt, b, at, value)
        return bytes(b)
    pics = {   # id (8 hex) -> (what, bytes, shows)
        "0ad0b001": ("24 bits a pixel", patched(28, "<H", 24), False),
        "0ad0b002": ("unknown compression (2)", patched(30, "<I", 2), False),
        "0ad0b003": ("height 0", patched(22, "<i", 0), False),
        "0ad0b004": ("height 5000", patched(22, "<i", 5000), False),
        "0ad0b005": ("cut short", src[:len(src) // 3], False),
        "0ad0b006": ("unknown colour masks", patched(54, "<I", 0x00FF), False),
        "0ad0b555": ("xRGB1555 (valid)", patched(62, "<I", 0x001F, patched(58, "<I", 0x03E0, patched(54, "<I", 0x7C00))), True),
    }
    today = jget(HOME, "/api/status")["date"]
    y, m, d = (int(x) for x in today.split("-"))
    for pid, (what, _, _) in pics.items():
        api_post("/api/events/upsert", {"name": "UIT Pic " + pid, "hasG": True, "gD": d, "gM": m, "gY": 0, "hasJ": False,
                                        "type": "birthday", "icon": "", "warn": 0, "image": pid})
    c.stop()
    (c.fs / "images").mkdir(exist_ok=True)
    for pid, (_, data, _) in pics.items():
        (c.fs / "images" / (pid + ".bmp")).write_bytes(data)
    c.start()
    check("damaged pictures: the clock starts and runs", wait(synced, 120))
    # the events' day held at its noon (debug time): a run across midnight moved "today" away from
    # them mid-check (2026-11-21 00:00, the night's uptime-wrap run - every picture "not shown")
    api_post("/api/debug/time", {"local": today + "T12:00"})
    wait(lambda: jget(HOME, "/api/status").get("date") == today, 30, 1)
    slides = [s for r in rounds_reading(4) for s in r]
    for pid, (what, _, shows) in pics.items():
        mine = [s for s in slides if ("UIT Pic " + pid) in s]
        own = any(("/images/%s.bmp" % pid) in s for s in mine)
        check("event picture %s: %s" % (what, "shown" if shows else "not used - the event shows its icon"),
              mine and own == shows, mine[:1])
    api_post("/api/debug/time", {"offset": 0})   # back to real time
    log = c.log_text()
    for words in ("logPictureNotSixteenBit", "logPictureUnsupportedCompression", "logPictureInvalidHeight", "logPictureUnsupportedBitfieldMasks"):
        check("... the log says why (%s)" % words, W().has(words, log))
    for e in jget(HOME, "/api/events/list"):
        if e["name"].startswith("UIT Pic "):
            http(HOME, "/api/events/delete", form={"id": e["id"]})

    # garbage time file, settings with a BOM, today's Hebrew date impossible in the calendar file
    # (the reference once the clock has today's date - taken while it still said "Loading..." once, 2026-11-20)
    loading = stext("screenLoading")
    before = wait(lambda: (lambda s: s if s.get("hebrewDate") and s["hebrewDate"] != loading else None)(jget(HOME, "/api/status")), 60, 1) or jget(HOME, "/api/status")
    before_hm = clock_moment()
    name0 = jget(HOME, "/api/config")["projectName"]
    need("... the calendar file written (after the download, on a still screen)",
         wait(lambda: (c.fs / "jewish_calendar_data.json").exists(), 120, 1))
    c.stop()
    (c.fs / "time_seen.txt").write_text("not a time" + chr(10), encoding="utf-8")
    cfg_bytes = read_clock_bytes(c.fs / "config.json")
    (c.fs / "config.json").write_bytes(b"\xef\xbb\xbf" + cfg_bytes.lstrip(b"\xef\xbb\xbf"))
    cal = json.loads(read_clock_text(c.fs / "jewish_calendar_data.json"))
    for day in cal:
        if day.get("g") == today:
            day["hd"], day["hm"] = 99, 42
    (c.fs / "jewish_calendar_data.json").write_text(json.dumps(cal, ensure_ascii=False), encoding="utf-8")
    c.start()
    check("garbage time file, BOM settings, impossible Hebrew date: the clock starts", wait(synced, 120))
    check("... settings with a BOM read (its name kept)", jget(HOME, "/api/config")["projectName"] == name0)
    # the same as before the restart - or the next one, when nightfall (the Hebrew day's change) came in
    # between (the night runs, 2026-11-29: a drill at 17:08-17:11 with tzeit 17:09)
    same = wait(lambda: jget(HOME, "/api/status")["hebrewDate"] == before["hebrewDate"], 30, 1)
    check("... today's Hebrew date right (worked out from the Gregorian day)",
          same or (day_moved_since(before_hm) and jget(HOME, "/api/status")["hebrewDate"] != before["hebrewDate"]),
          (jget(HOME, "/api/status")["hebrewDate"], before["hebrewDate"], before_hm, clock_moment()))


def drill_service_garbage():
    """Hebcal answering 200 with nonsense (a captive portal's page) or with an empty object (2026-11-18,
    from the coverage list): the calendar it has is kept, nothing written over its file, each
    tried again; right answers again -> a normal download."""
    c = Clock("service_garbage")
    try:
        must(synced, 90, 1.0, "service_garbage: the clock synced at its start")
        check("garbage: today's calendar there first", wait(lambda: jget(HOME, "/api/calendar").get("dafYomi"), 90, 2))
        daf, daf_hm = jget(HOME, "/api/calendar")["dafYomi"], clock_moment()
        wait(lambda: (c.fs / "jewish_calendar_data.json").exists(), 120, 1)   # written after the times, on a still screen
        cache = read_clock_bytes(c.fs / "jewish_calendar_data.json")
        set_world(blocked=["garbage:hebcal.com/hebcal", "garbage:hebcal.com/zmanim"])
        api_post("/api/calendar/refresh", {})
        check("Hebcal answers a web page: 'no usable calendar', the old one kept",
              wait(lambda: W().has("logHebcalAnswerUnusableKeepingOldCalendar", c.log_text()), 60, 1) and (jget(HOME, "/api/calendar").get("dafYomi") == daf or day_moved_since(daf_hm)))
        check("... nothing written over the calendar file", read_clock_bytes(c.fs / "jewish_calendar_data.json") == cache)
        set_world(blocked=["emptyjson:hebcal.com/zmanim"])
        api_post("/api/calendar/clear-cache", {})
        check("the times answer '{}': 'no sunset times - will retry'", wait(lambda: W().has("logZmanimAnswerHadNoSunsetTimes", c.log_text()), 90, 1))
        n0 = W().count("logZmanimAnswerHadNoSunsetTimes", c.log_text())
        set_world(blocked=["garbage:hebcal.com/zmanim"])
        # read through a filter, a web page parses as an empty document (ArduinoJson: Ok) - the "no
        # sunset times" check is what catches it (tried 2026-11-18)
        check("the times answer a web page: 'no sunset times', tried again",
              wait(lambda: W().count("logZmanimAnswerHadNoSunsetTimes", c.log_text()) > n0, 120, 1))
        set_world(blocked=["cut:hebcal.com/zmanim"])
        check("the times answer cut off in the middle: a parse error, tried again", wait(lambda: W().has("logZmanimParseError", c.log_text()), 150, 1))
        set_world(blocked=[])
        check("right answers again: the times arrive (logged as working again)",
              wait(lambda: W().has("logOperationWorksAgainAfterFailedAttempts", c.diag(), W().text("logZmanimDownloadStreakName")), 150, 2))
        check("... the calendar as before (or the next day's, nightfall in between)",
              jget(HOME, "/api/calendar").get("dafYomi") == daf or day_moved_since(daf_hm), (jget(HOME, "/api/calendar").get("dafYomi"), daf, daf_hm))
    finally:
        c.stop()


def unreadable_set_aside(c):
    """Part of drill_corrupt_files (2026-12-02): an events file or recycle bin the clock can't read is
    moved aside (/unreadable/), never written over by the next save, and no picture is deleted as
    "unused" meanwhile (an unreadable events.json at the start used to empty the list - and the
    picture clean-up deleted every picture); Settings and the screen say so, "OK, seen" kept."""
    pic = (ROOT / "Data" / "IMG" / "Baby.bmp").read_bytes()
    today = jget(HOME, "/api/status")["date"]
    y, m, d = (int(x) for x in today.split("-"))
    for name, pid in (("UIT Aside A", "0ad0c001"), ("UIT Aside B", "0ad0c002")):
        api_post("/api/events/upsert", {"name": name, "hasG": True, "gD": d, "gM": m, "gY": 0, "hasJ": False,
                                        "type": "birthday", "icon": "", "warn": 0, "image": pid})
    b = next(e for e in jget(HOME, "/api/events/list") if e["name"] == "UIT Aside B")
    http(HOME, "/api/events/delete", form={"id": b["id"]})   # B in the recycle bin, its picture kept for it
    c.stop()
    (c.fs / "images").mkdir(exist_ok=True)
    for pid in ("0ad0c001", "0ad0c002"):
        (c.fs / "images" / (pid + ".bmp")).write_bytes(pic)
    garbage = b"\x00\xff{ not json - events"
    (c.fs / "events.json").write_bytes(garbage)
    c.start()
    check("unreadable events: the clock starts and runs", wait(synced, 120))
    aside = sorted((c.fs / "unreadable").glob("events*.json")) if (c.fs / "unreadable").exists() else []
    check("... the file kept aside as it was", aside and read_clock_bytes(aside[-1]) == garbage, [p.name for p in aside])
    check("... the log says so", c.logged("logFileUnreadableMovedAside", "/events.json"))
    check("... no picture deleted as unused (the list is empty now)",
          all((c.fs / "images" / (pid + ".bmp")).exists() for pid in ("0ad0c001", "0ad0c002")))
    check("... Settings says it", W().has("answerFileUnreadableAtStartKeptAside", problem("unreadable").get("text", "")), problem("unreadable"))
    ERR = stext("screenErrorSeeSettings")
    n = tunables()["OFFLINE_NOTICE_EVERY_N_ROUNDS"] * 2
    check("... the screen: 'Error - see Settings'", any(ERR in s for s in coming(n)))
    api_post("/api/events/upsert", {"name": "UIT Aside C", "hasG": True, "gD": d, "gM": m, "gY": 0, "type": "other"})
    check("an event saved: a new events file, the kept one untouched",
          [e["name"] for e in jget(HOME, "/api/events/list")] == ["UIT Aside C"] and read_clock_bytes(aside[-1]) == garbage)
    # as the page sends it: the occurrence it showed (status "tag") - a "seen" naming none is refused since 2026-12-06
    code, _ = api_post("/api/problems/seen", {"which": "unreadable", "tag": problem("unreadable").get("tag", 0)})
    check("OK, seen: off the screen", code == 200 and problem("unreadable").get("seen")
          and not any(ERR in s for s in coming(n)))
    # (its record written by the clock itself on a still screen - at most FLASH_WRITE_MAX_WAIT_MS; a reset
    # sooner than that is not this case)
    must(lambda: (c.fs / "problems.json").exists() and '"seen":true' in read_clock_text(c.fs / "problems.json").replace(" ", ""),
         tunables()["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 30, 0.5, "corrupt_files: 'seen' written to problems.json before the reset")
    n0 = starts(c)
    ctl("/reset")
    check("... still seen after a restart", follow_restart(lambda: starts(c), up, n0, "corrupt_files: the reset after 'seen'", log)
          and wait(synced, 120) and problem("unreadable").get("seen"))
    # the recycle bin unreadable: a delete keeps it aside instead of writing over it with one event
    c.stop()
    bin_garbage = b"[{\"name\": \"cut off"
    (c.fs / "deleted_events.json").write_bytes(bin_garbage)
    c.start()
    must(synced, 120, 1.0, "corrupt_files: the clock synced after starting with an unreadable recycle bin")
    ev = next(e for e in jget(HOME, "/api/events/list") if e["name"] == "UIT Aside C")
    code, _ = http(HOME, "/api/events/delete", form={"id": ev["id"]}, raw=True)
    kept = sorted((c.fs / "unreadable").glob("deleted_events*.json"))
    check("unreadable recycle bin: a delete works, the bin kept aside as it was",
          code == 200 and kept and read_clock_bytes(kept[-1]) == bin_garbage, (code, [p.name for p in kept]))
    check("... the new bin holds the one event", [e["name"] for e in jget(HOME, "/api/events/deleted")] == ["UIT Aside C"])
    check("... a new file aside: unseen again, counted from 1, named", problem("unreadable").get("seen") is False and problem("unreadable").get("count") == 1
          and W().has("answerFileUnreadableAtStartKeptAside", problem("unreadable").get("text", ""), "deleted_events.json"), problem("unreadable"))
    check("... pictures still all there", all((c.fs / "images" / (pid + ".bmp")).exists() for pid in ("0ad0c001", "0ad0c002")))


def drill_corrupt_files():
    """Flash damage: event pictures, the time file, settings with a BOM, the calendar file (the clock
    copes, see damaged_pictures_and_files()); then settings or events unreadable - the clock still
    starts, no restart loop."""
    c = Clock("corrupt_files")
    try:
        must(synced, 90, 1.0, "corrupt_files: the clock synced at its start")
        damaged_pictures_and_files(c)
        unreadable_set_aside(c)
        (c.fs / "events.json").write_bytes(b"\x00\xff{ not json")
        ctl("/reset")
        check("damaged events: clock comes back online", wait(synced, 120))
        # (the live output reaches its file in chunks - by now, after a restart, the start before is in it)
        check("garbage time file: ignored, said so", wait(lambda: W().has("logTimeSeenFileIgnored", c.log_text(), "/time_seen.txt"), 30, 1))   # (a CR follows: the file was written on Windows)
        check("damaged events: running, events list answers", isinstance(jget(HOME, "/api/events/list"), list),
              "%d events" % len(jget(HOME, "/api/events/list")))
        bad_cfg = b"{\"wifiSSID\": tr"
        (c.fs / "config.json").write_bytes(bad_cfg)
        starts0 = c.log_text().count("[sim] JewishClock")   # the starts before this one (the parts above restart it too)
        ctl("/reset")
        time.sleep(30)   # pause-ok: the window watched for a restart loop
        starts = c.log_text().count("[sim] JewishClock") - starts0
        check("damaged settings: no restart loop (one start, at most one more)", starts <= 2, "%d starts since the reset" % starts)
        check("damaged settings: reachable (setup mode or online)", in_setup_mode() or up(), "")
        kept = sorted(p.name for p in (c.fs / "unreadable").glob("config*.json"))
        check("damaged settings: kept aside as they were, not written over by the defaults",
              kept and read_clock_bytes(c.fs / "unreadable" / kept[-1]) == bad_cfg, kept)
        # no settings file at all, and a calendar file of an older format (2026-11-18)
        c.stop()
        (c.fs / "config.json").unlink(missing_ok=True)
        calf = c.fs / "jewish_calendar_data.json"
        if calf.exists():
            cal = json.loads(calf.read_text(encoding="utf-8"))
            if cal and "v" in cal[0]:
                cal[0]["v"] = 1
                calf.write_text(json.dumps(cal, ensure_ascii=False), encoding="utf-8")
        c.start()
        check("no settings file: the defaults, the setup page", wait(in_setup_mode, 120, 2) and c.logged("logNoSettingsFileUsingDefaults"))
        check("... an older calendar file: ignored, said so", c.logged("logCalendarCacheOlderFormatIgnored"))
        # a calendar file cut off halfway (2026-12-02): ignored, the log says its size and the parser's reason
        c.stop()
        check("... (the calendar file is there to cut off)", calf.exists())
        if calf.exists():
            half = read_clock_bytes(calf)
            half = half[:len(half) // 2]
            calf.write_bytes(half)
            c.start()
            check("... a cut-off calendar file: ignored, the log says its size and why",
                  wait(lambda: W().has("logCalendarCacheNotReadableJson", c.log_text(), len(half)), 120, 1),
                  [ln for ln in c.log_text().splitlines() if "Calendar" in ln][-3:])
    finally:
        c.stop()


def drill_roaming():
    """Mesh: the access point it's on fades - after ROAM_WEAK_FOR_MS weak it moves to a clearly stronger one (serviceRoaming)."""
    c = Clock("roaming")
    try:
        must(synced, 90, 1.0, "roaming: the clock synced at its start")
        w = default_world()
        here = state_reading().get("ssid")
        net = next(n for n in w["networks"] if n["ssid"] == here)
        T = tunables()   # the clock's roaming levels and waits (2026-11-21: -86 was a copy - the numbers run moved them)
        weak_rssi = T["ROAM_WEAK_RSSI_DBM"] - 8
        weak = dict(net, rssi=weak_rssi)
        # Clearly the strongest of all: roaming goes to any known network's best
        # access point (WiFiManager.cpp serviceRoaming), not only this network's.
        # the strongest of ALL (2026-11-21: -74 was "clearly stronger" than the weak one, but another
        # network's -55 was stronger still - the clock rightly went there)
        best_other = max(n["rssi"] for n in w["networks"] if n is not net)
        strong = dict(net, rssi=min(-20, max(best_other + 10, weak_rssi + T["ROAM_MIN_GAIN_DB"] + 25)), bssid="5A:1E:00:00:AA:BB", channel=11)
        w["networks"] = [n for n in w["networks"] if n["ssid"] != here] + [weak, strong]
        strong["up"] = False
        ctl("/world", json.dumps(w).encode())          # first: only the weak one (same address = the same access point)
        time.sleep(3)   # pause-ok: the weak one alone for a while, as when walking away
        strong["up"] = True
        ctl("/world", json.dumps(w).encode())          # a stronger node appears
        moved = wait(lambda: W().has("logWifiReconnected", c.log_text(), None, None, "5A:1E:00:00:AA:BB"),
                     (T["ROAM_WEAK_FOR_MS"] + 4 * T["ROAM_SAMPLE_MS"]) / 1000 + 120, 3)   # weak long enough, then a scan
        check("roaming: moves to the clearly stronger access point", moved)
        check("roaming: the roam scan is logged", c.logged("logWifiRoamScanResult"))
        check("roaming: online again after the move", wait(lambda: state().get("sta"), 60))
    finally:
        c.stop()


def drill_setup_portal_save():
    """First setup: a factory-new clock, the home Wi-Fi typed into the setup page - it restarts and joins."""
    c = Clock("setup_portal_save")
    try:
        must(synced, 90, 1.0, "setup_portal_save: the clock synced at its start")
        w = default_world()
        target = w["networks"][0]
        n0 = starts(c)
        http(HOME, "/api/factory-reset", form={"body": "{}"})
        check("setup: factory reset -> setup page", follow_restart(lambda: starts(c), in_setup_mode, n0, "setup_portal_save: back after resetting", log))
        code, html = http(AP, "/", raw=True)
        check("setup: the setup page itself", code == 200 and b"Setup" in html and b"/save" in html, "status %s" % code)
        nets = wait(lambda: (lambda j: j if j.get("networks") else None)(json.loads(http(AP, "/wifi-scan"))), 30, 2)
        check("setup: it lists the networks around", nets and any(n["ssid"] == target["ssid"] for n in nets["networks"]),
              str([n["ssid"] for n in (nets or {}).get("networks", [])]))
        # plain characters only (2026-11-21): a Hebrew name refused here too, the setup page stays
        code, said = http(AP, "/save", form={"ssid": "רשת הבית", "password": target["password"]}, raw=True)
        check("setup: a network name in Hebrew - refused, says why", code == 400
              and W().has("answerWifiNetworkFieldOnlyPlainCharacters", said.decode("utf-8", "replace"), W().text("answerLabelSetupNetworkName")), (code, said[:160]))
        code, said = http(AP, "/save", form={"ssid": target["ssid"], "password": target["password"]}, raw=True)
        check("setup: saved", code == 200 and W().has("answerSetupSettingsSaved", said.decode("utf-8", "replace")))
        check("setup: restarts and joins the home Wi-Fi", wait(lambda: state().get("sta") and state().get("ssid") == target["ssid"], 120, 2))
        check("setup: time and page there", wait(synced, 90) and b"<html" in http(HOME, "/").lower())
    finally:
        c.stop()


def drill_ap_own_password():
    """The clean copy (2026-11-14): no fixed password for the clock's own Wi-Fi - each
    clock makes its own at random, keeps it, shows it (setup screen, Settings); a
    factory reset makes a new one. Built as the clean copy is (build_clock.py --clean-ap)."""
    exe = EXE.parent / "jcclock_cleanap.exe"
    r = subprocess.run([sys.executable, str(ROOT / "sim" / "build_clock.py"), "--clean-ap"], capture_output=True, text=True)
    check("built as the clean copy (no fixed password)", r.returncode == 0 and exe.exists(), (r.stdout + r.stderr)[-300:])
    fixed = next((ln.split('"')[1] for ln in (ROOT / "include" / "Config.h").read_text(encoding="utf-8").splitlines()
                  if ln.lstrip().startswith("#define AP_PASSWORD_DEFAULT")), "")
    c = Clock("ap_own_password", exe=exe)
    try:
        must(synced, 90, 1.0, "ap_own_password: the clock synced at its start")
        lim = jget(HOME, "/api/limits")
        n_chars, letters = lim["apOwnPasswordChars"], set(lim["apOwnPasswordLetters"])
        must(lambda: state().get("ap"), 60, 1.0, "ap_own_password: its own Wi-Fi up")
        pw = state_reading().get("apPass", "")
        check("its own Wi-Fi: a password of its own, %d of its letters/digits, not the fixed one" % n_chars,
              len(pw) == n_chars and set(pw) <= letters and pw != fixed, pw)
        check("... Settings is told it", jget(HOME, "/api/config").get("apPassword") == pw)
        check("... written to the settings file before the cut", wait(lambda: saved_config(c).get("apPassword"), 60, 0.25))
        n0 = starts(c)
        ctl("/power-cut")
        follow_restart(lambda: starts(c), up, n0, "ap_own_password: the power cut", log)
        must(synced, 90, 1.0, "ap_own_password: the clock synced after the power cut")
        must(lambda: state().get("ap"), 60, 1.0, "ap_own_password: its own Wi-Fi up after the power cut")
        kept_pw = state_reading().get("apPass")
        check("... kept over a power cut", kept_pw == pw, kept_pw)
        n0 = starts(c)
        http(HOME, "/api/factory-reset", form={"body": "{}"})
        check("factory reset -> setup mode", follow_restart(lambda: starts(c), in_setup_mode, n0, "ap_own_password: back after resetting", log))
        new = state_reading().get("apPass", "")
        check("... a new password, not the old one", len(new) == n_chars and set(new) <= letters and new != pw, new)
        check("... shown on the setup screen", wait(lambda: new in state().get("screen", ""), 60, 0.5), state().get("screen", "")[:200])
    finally:
        c.stop()


FAMILY_VERSION = (ROOT / "sim" / "family_version.txt").read_text().strip()
# The version the update drills update FROM: the family's - nothing older is tested (the user, 2026-12-10; until
# then a 2.0.0 work build, which asked only its first time server, on the real servers).
OLD_EXE = Path(str(SIM_VERSIONS) + "/" + FAMILY_VERSION + "/jcclock.exe")
DIST = Path("C:/pio3/jc_clean/dist")


PACKAGE = None   # --package: this build's (run_all_tests passes the run's own) - else the newest in dist


def newest_package():
    """--package, else the last full run's own package (run_all_tests.py) - never dist's newest:
    that is an older release (2.1.2: not signed), and the update drills failed on it (2026-11-16)."""
    if PACKAGE:
        return Path(PACKAGE)
    found = sorted(Path("C:/pio3/jc_clean/sim/all_tests").glob("*_package/*.jcupdate"), key=lambda p: p.stat().st_mtime)
    if not found:
        sys.exit("no update package of this build - run sim/run_all_tests.py once, or give --package")
    return found[-1]


def upload(data, name="update.jcupdate", base=None, path="/update"):
    boundary = "----drill%d" % int(time.time() * 1000)
    body = (("--%s\r\nContent-Disposition: form-data; name=\"firmware\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n") % (boundary, name)).encode() + data + ("\r\n--%s--\r\n" % boundary).encode()
    return http(base or HOME, path, data=body, raw=True, timeout=120,
                headers={"Content-Type": "multipart/form-data; boundary=" + boundary})


def version():
    try:
        return jget(HOME, "/api/status").get("firmware")
    except Exception:
        return None


def drill_update_bad_files():
    c = Clock("update_bad_files")
    try:
        must(synced, 90, 1.0, "update_bad_files: the clock synced at its start")
        before = version()
        pkg = newest_package().read_bytes()
        bad = bytearray(pkg); bad[len(bad) // 2] ^= 0xFF
        # Signed packages only (2026-11-14, UpdateSignature.h): without the signature, with
        # it altered, or signed with another key - refused, nothing installed
        body = pkg[:pkg.rindex(b"JCSIG1")]
        sig_bad = bytearray(pkg); sig_bad[-3] ^= 0x01
        sys.path.insert(0, str(ROOT / "utils"))
        import update_key
        with tempfile.TemporaryDirectory() as d:
            other = Path(d) / "other.pem"
            subprocess.run([update_key.openssl(), "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(other)], check=True)
            osig = update_key.sign(body, other)
        other_key = body + b"JCSIG1" + struct.pack("<H", len(osig)) + osig
        fw = pkg[pkg.index(b"firmware.bin") + len(b"firmware.bin") + 8:]   # a plain firmware file (starts 0xE9)
        # a part of a kind the clock doesn't know (2026-11-18): the first entry's type byte (JCUPD1 | u8 vlen |
        # version | u16 count | u8 type ...) made 7, signed again with the real key - refused at that part
        first_type = 6 + 1 + pkg[6] + 2
        unk = bytearray(body); unk[first_type] = 7
        usig = update_key.sign(bytes(unk))
        unknown_part = bytes(unk) + b"JCSIG1" + struct.pack("<H", len(usig)) + usig
        # want: the clock's message for it (Texts.h) - None: refused, whatever it says
        for label, data, want in [("damaged", bytes(bad), "answerUpdateRefusedDamagedFile"), ("cut off", pkg[:len(pkg) // 2], "answerUpdateRefusedFileIncomplete"),
                                  ("not signed", body, "answerUpdateRefusedNotSigned"), ("signature altered", bytes(sig_bad), "answerUpdateRefusedSignatureMismatch"),
                                  ("signed with another key", other_key, "answerUpdateRefusedSignatureMismatch"),
                                  ("plain firmware file", fw[:fw.index(b"JCEND!")], "answerUpdateRefusedPlainFirmwareUnsigned"),
                                  ("not an update", b"\x89PNG\r\n\x1a\n" + os.urandom(5000), "answerUpdateRefusedNotAClockUpdateFile"),
                                  ("with a part of an unknown kind", unknown_part, "answerUpdateRefusedUnknownEntryKind"),
                                  ("empty", b"", None)]:
            n0 = starts(c)
            log0 = len(c.log_text())   # (the upload before's lines waited for below: in before this is taken)
            code, msg = upload(data)
            text = msg.decode("utf-8", "replace")
            check("update %s: refused, says why (%s)" % (label, want or "-"), code != 200 and (want is None or W().has(want, text)),
                  "%s: %s" % (code, text[:110]))
            # ... and the log says it with where it stopped (2026-12-02); a signature is checked at the end:
            # all of it came, and the line names the signature's own reason
            if data:
                # waited for, not read once: the output reaches run.log in pieces (Clock.logged())
                def lines_in():
                    new = c.log_text()[log0:]
                    ln = next((x for x in new.splitlines() if W().has("logUpdateRejectedDetails", x)), "")
                    return (new, ln) if ln and any(W().has("logUpdateRejected", x) for x in new.splitlines()) else None
                new, line = wait(lines_in, 30, 0.5) or (c.log_text()[log0:], "")
                check("update %s: the log has its lines" % label, bool(line), new[-300:])
                if label in ("signature altered", "signed with another key"):
                    check("update %s: the log names the signature's reason, all %d bytes in" % (label, len(data)),
                          W().has("logSignatureDoesNotMatchKey", line)
                          and any(v[2] == str(len(data)) for v in W().values("logUpdateRejectedDetails", line))   # "%u bytes in": the 3rd part
                          and not line.rstrip().endswith("~"), line[-220:])   # "~": cut at the log's line limit
            # No restart: its starts counted (each writes its line), watched for 4 s - not one look after a fixed
            # wait (2026-11-15), nor the uptime going on (2026-12-13: a proxy for "no start"); its version the same
            check("update %s: clock unchanged, no restart (watched 4 s)" % label,
                  stays(lambda: starts(c) == n0, 4) and wait(lambda: version() == before, 15, 0.5), "starts +%d" % (starts(c) - n0))
        check("update: no leftovers waiting (state ok)", jget(HOME, "/api/status").get("updateState") == "ok")
        # An upload that stalls halfway (2026-11-18): half the package sent, then nothing, the connection
        # left open - the clock gives up after UPLOAD_STALLED_MS (Updater.cpp), installs nothing
        host, port = HOME.rsplit("/", 1)[-1].rsplit(":", 1)
        boundary = "----stall%d" % int(time.time() * 1000)
        head = (("--%s\r\nContent-Disposition: form-data; name=\"firmware\"; filename=\"update.jcupdate\"\r\n"
                 "Content-Type: application/octet-stream\r\n\r\n") % boundary).encode()
        tail = ("\r\n--%s--\r\n" % boundary).encode()
        sock = socket.create_connection((host, int(port)), timeout=30)
        try:
            sock.sendall(("POST /update HTTP/1.1\r\nHost: %s\r\nContent-Type: multipart/form-data; boundary=%s\r\n"
                          "Content-Length: %d\r\n\r\n" % (host, boundary, len(head) + len(pkg) + len(tail))).encode())
            sock.sendall(head + pkg[:len(pkg) // 2])
            stalled_s = tunables()["UPLOAD_STALLED_MS"] / 1000
            check("an upload that stalls halfway: given up after %.0f s, said so" % stalled_s,
                  wait(lambda: W().has("answerUpdateUploadStalled", c.diag()), stalled_s + 30, 1))
            check("... nothing installed, no restart, nothing left waiting",
                  version() == before and jget(HOME, "/api/status").get("updateState") in ("ok", "failed"), jget(HOME, "/api/status").get("updateState"))
        finally:
            sock.close()
    finally:
        c.stop()


def drill_update_trial_fail():
    """New version can't get on Wi-Fi: after its trial deadline (TRIAL_CONNECT_DEADLINE_MS + TRIAL_STABLE_MS) the clock goes back by itself."""
    c = Clock("update_trial_fail", exe=OLD_EXE)
    try:
        must(synced, 90, 1.0, "update_trial_fail: the clock synced at its start")
        old = version()
        pkg = newest_package()
        new = pkg.stem.replace("JewishClock-update-", "")
        n0 = starts(c)   # before the upload that restarts the clock into the new version
        code, msg = upload(pkg.read_bytes(), pkg.name)
        check("trial fail: package accepted", code == 200, msg.decode()[:80])
        # (the control port is the sign it runs: the page's own address may stay silent - no Wi-Fi for it below)
        follow_restart(lambda: starts(c), lambda: bool(state()), n0, "update_trial_fail: the install's restart", log)
        w = default_world()   # the control port answers during the restart only once the new version runs
        for n in w["networks"]:
            n["up"] = False
        must(lambda: ctl("/world", json.dumps(w).encode()) == b"ok", 60, 1.0, "update_trial_fail: the new version took the world with no Wi-Fi")
        ota = wait(lambda: (lambda o: o if o and o["slots"][o["boot"]]["state"] == "pending" else None)(state().get("ota")), 60)
        check("trial fail: new version runs on trial", ota and ota["slots"][ota["boot"]]["version"] == new, str(ota)[:120])
        t_trial = time.time()
        t_new = tunables(AP)   # the version on trial's own numbers (no Wi-Fi: its own)
        # Updater.cpp loop(): going back at TRIAL_CONNECT_DEADLINE_MS + TRIAL_STABLE_MS after its start (as update_failed_notice below);
        # the time counted here starts a few seconds after that start (the restart followed, the world set), so little below it
        deadline_s = (t_new["TRIAL_CONNECT_DEADLINE_MS"] + t_new["TRIAL_STABLE_MS"]) / 1000
        back = wait(lambda: (lambda s: s.get("version") == old and s)(state()), deadline_s + 3 * 60, 5)
        took = time.time() - t_trial
        check("trial fail: back to the old version by itself, at its deadline (%.0f s; took %.0f s)" % (deadline_s, took),
              back and deadline_s - 30 <= took <= deadline_s + 2 * 60, "%.0f s" % took)
        for n in w["networks"]:
            n["up"] = True
        ctl("/world", json.dumps(w).encode())
        check("trial fail: old version online again", wait(synced, 180) and version() == old, version())
        check("trial fail: logged", W().has("logUpdateTrialFailedGoingBack", c.diag()))
    finally:
        c.stop()


def drill_update_failed_notice():
    """An update that goes back by itself is said (2026-11-14): this build installs the family's version
    (sim/family_version.txt; its package signed here), which finds no Wi-Fi on trial, and the clock comes
    back to this build - which then shows "Update to <it> failed" in red and says it in /api/status.
    (Until 2026-12-03 it was 2.1.2, typed in with its trial times.)"""
    old_v = FAMILY_VERSION
    c = Clock("update_failed_notice")
    try:
        must(synced, 90, 1.0, "update_failed_notice: the clock synced at its start")
        mine = version()
        pkg = DIST / old_v / ("JewishClock-update-%s.jcupdate" % old_v)
        data = pkg.read_bytes()
        body = data[:data.rindex(b"JCSIG1")] if b"JCSIG1" in data[-200:] else data   # unsigned: all of it
        sys.path.insert(0, str(ROOT / "utils"))
        import update_key
        sig = update_key.sign(body)
        older = body + b"JCSIG1" + struct.pack("<H", len(sig)) + sig
        code, msg = upload(older, pkg.name)
        check("an older version (%s): refused, says why and how" % old_v, code == 400 and W().has("answerUpdateRefusedOlderVersion", msg.decode("utf-8", "replace")), msg.decode()[:160])
        n0 = starts(c)   # before the upload that restarts the clock into the older version
        code, msg = upload(older, pkg.name, path="/update?erase=1")
        check("failed notice: %s, signed here, accepted with erase" % old_v, code == 200, msg.decode()[:80])
        # (the control port is the sign it runs: the page's own address may stay silent - no Wi-Fi for it below)
        follow_restart(lambda: starts(c), lambda: bool(state()), n0, "update_failed_notice: the install's restart", log)
        w = default_world()
        for n in w["networks"]:
            n["up"] = False
        must(lambda: ctl("/world", json.dumps(w).encode()) == b"ok", 60, 1.0, "update_failed_notice: the older version took the world with no Wi-Fi")
        # The trial is that version's own - asked of its program (jcclock --tunables), never typed in here;
        # + 3 min for the rollback and a margin.
        t_old = json.loads(subprocess.run([str(SIM_VERSIONS / old_v / "jcclock.exe"), "--tunables"], capture_output=True, text=True).stdout)
        trial_s = (t_old["TRIAL_CONNECT_DEADLINE_MS"] + t_old["TRIAL_STABLE_MS"]) / 1000
        back = wait(lambda: (lambda s: s.get("version") == mine and s)(state()), trial_s + 3 * 60, 5)
        check("failed notice: back on this build by itself", back, "after the trial deadline")
        for n in w["networks"]:
            n["up"] = True
        ctl("/world", json.dumps(w).encode())
        check("failed notice: online again", wait(synced, 180))
        check("failed notice: /api/status says which update failed", jget(HOME, "/api/status").get("updateFailed") == old_v,
              jget(HOME, "/api/status").get("updateFailed"))
        FAILED_LINE = stext("screenUpdateToVersionFailed", old_v)   # the clock's words, asked (Texts.h)
        seen = wait(lambda: FAILED_LINE in (state().get("screen") or ""), 120, 1)
        check("failed notice: on the screen - 'Update to %s failed'" % old_v, seen, state().get("screen"))
        # At most UPDATE_FAILED_SCREEN_DAYS on the screen (from the day it first showed); Settings keeps it until "OK, seen"
        days = tunables()["UPDATE_FAILED_SCREEN_DAYS"]
        f = c.fs / "update_failed.txt"
        # the clock starts counting days once it knows the date (Updater failedUpdateOnScreen()) - shown first,
        # counted from the round it knows the date; a save it can't make is tried again the next round
        def counting():
            ls = read_clock_text(f).split(chr(10)) if f.exists() else []
            return ls if len(ls) > 1 and ls[1].strip().isdigit() else None
        lines = wait(counting, 60, 0.5)
        check("failed notice: the clock counts its days on the screen (the day it first showed, in its file)", lines,
              read_clock_text(f) if f.exists() else "no file")
        if not lines:
            return
        f.write_text(lines[0] + chr(10) + str(int(lines[1]) - days) + chr(10), encoding="utf-8")
        # the next 5 rounds asked of the clock (its own round code), not watched (2026-11-18: up to 10 min)
        def next5():
            return [sl for r in json.loads(ctl("/state?rounds=5") or b"{}").get("nextRounds", []) for sl in r]
        gone = wait(lambda: (lambda sl: sl if sl and not any(FAILED_LINE in x for x in sl) else None)(next5()), 180, 1)
        check("failed notice: %d days later off the screen (the next 5 rounds without it)" % days, gone, next5()[:6])
        check("failed notice: ... still in Settings", jget(HOME, "/api/status").get("updateFailed") == old_v)
        code, _ = http(HOME, "/api/update/failed-seen", form={"body": "{}"}, raw=True)
        check("failed notice: 'OK, seen' ends it", code == 200 and jget(HOME, "/api/status").get("updateFailed") == "" and not f.exists())
    finally:
        c.stop()


def drill_update_power_cut_in_trial():
    """Power cut while the new version is still on trial: the bootloader goes back (ESP-IDF rollback)."""
    c = Clock("update_power_cut_in_trial", exe=OLD_EXE)
    try:
        must(synced, 90, 1.0, "update_power_cut_in_trial: the clock synced at its start")
        old = version()
        pkg = newest_package()
        code, msg = upload(pkg.read_bytes(), pkg.name)
        check("power cut in trial: package accepted", code == 200, msg.decode()[:80])
        ota = wait(lambda: (lambda o: o if o and o["slots"][o["boot"]]["state"] == "pending" else None)(state().get("ota")), 90)
        check("power cut in trial: new version on trial", ota)
        n0 = starts(c)
        ctl("/power-cut")
        # (the control port is the sign it runs: it goes back to the old version, whose Wi-Fi may not be up yet)
        follow_restart(lambda: starts(c), lambda: bool(state()), n0, "update_power_cut_in_trial: the power cut", log)
        back = wait(lambda: (lambda s: s.get("version") and s)(state()), 60)
        check("power cut in trial: bootloader went back to the old version", back and back["version"] == old, back and back.get("version"))
        check("power cut in trial: old version online", wait(synced, 120))
    finally:
        c.stop()


def bmp16(w, h, seed):
    """A 16-bit BMP as the event form makes them (72x96), different for each seed."""
    row = (w * 2 + 3) & ~3
    px = bytearray()
    for y in range(h):
        line = bytearray()
        for x in range(w):
            v = ((x * 7 + y * 3 + seed * 131) & 0xFFFF)
            line += struct.pack("<H", v)
        px += line + b"\0" * (row - len(line))
    hdr = struct.pack("<2sIHHI", b"BM", 54 + len(px), 0, 0, 54)
    dib = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 16, 0, len(px), 0, 0, 0, 0)
    return hdr + dib + bytes(px)


def bmp_pixels_hash(b):
    """A 16-bit BMP's picture, not its file: width, height and every pixel top row first - the same whether
    the file is plain (BI_RGB, as bmp16) or bit-fields (BI_BITFIELDS, as the page writes them), bottom-up or
    top-down (2026-12-03: a frozen file's picture came back pixel for pixel, its header the page's)."""
    off, = struct.unpack_from("<I", b, 10)
    w, h, _planes, bpp = struct.unpack_from("<iiHH", b, 18)
    if bpp != 16:
        return "not 16-bit: %d" % bpp
    row = (w * 2 + 3) & ~3
    rows = [b[off + y * row: off + y * row + w * 2] for y in range(abs(h))]
    return hashlib.sha256(struct.pack("<ii", w, abs(h)) + b"".join(rows if h < 0 else rows[::-1])).hexdigest()


def upload_picture(data):
    boundary = "----pic%d" % int(time.time() * 1000)
    body = (("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"picture.bmp\"\r\n"
             "Content-Type: image/bmp\r\n\r\n") % boundary).encode() + data + ("\r\n--%s--\r\n" % boundary).encode()
    return http(HOME, "/api/images/upload", data=body, raw=True, timeout=60,
                headers={"Content-Type": "multipart/form-data; boundary=" + boundary})


def drill_pictures_fill():
    """Pictures until the flash is full: refused with a reason, nothing else breaks."""
    c = Clock("pictures_fill")
    try:
        must(synced, 90, 1.0, "pictures_fill: the clock synced at its start")
        added, refusal = 0, None
        for i in range(400):
            code, msg = upload_picture(bmp16(72, 96, i + 1))
            if code != 200:
                refusal = msg.decode("utf-8", "replace"); break
            added += 1
        check("pictures: refused before the flash is full, with a reason", refusal is not None and added > 20,
              "%d added, then: %s" % (added, (refusal or "")[:100]))
        # Still works: a setting saves, the log writes, the clock restarts fine.
        api_post("/api/config", {"scrollSpeed": 3})
        check("pictures full: the setting written to its file", wait(lambda: saved_config(c).get("scrollSpeed") == 3, 30, 0.25))
        ctl("/reset")
        check("pictures full: settings still saved", wait(synced, 90) and jget(HOME, "/api/config").get("scrollSpeed") == 3)
        check("pictures full: events intact", len(jget(HOME, "/api/events/list")) > 0)
        # Unused pictures are cleaned at start (main.cpp: ImageLibrary::removeUnused)
        left = len(jget(HOME, "/api/images/list"))
        check("pictures no event uses: removed at the next start", left <= 2, "%d left" % left)
    finally:
        c.stop()


def drill_uploads_at_once():
    """Two pictures uploaded at the same moment - two phones (2026-12-04): the upload kept one file, one checksum and
    one temp file for all, so pieces of both went into one picture. Each must come back exactly as it was sent,
    under its own id; the same for the clock's own icons replaced at once."""
    c = Clock("uploads_at_once")
    try:
        must(synced, 90, 1.0, "uploads_at_once: the clock synced at its start")
        bad = []
        for rnd in range(6):
            pics = [bmp16(72, 96, 1000 + rnd * 10 + k) for k in range(3)]
            answers = [None] * len(pics)

            def send(k):
                answers[k] = upload_picture(pics[k])
            ts = [threading.Thread(target=send, args=(k,)) for k in range(len(pics))]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            for k, (code, msg) in enumerate(answers):
                pid = json.loads(msg).get("id") if code == 200 else None
                back = http(HOME, "/api/images/get?id=%s" % pid, raw=True)[1] if pid else b""
                if back != pics[k]:
                    bad.append((rnd, k, code, msg[:60], len(back), len(pics[k])))
        check("three pictures at once, six times: each back exactly as sent, under its own id", not bad, bad[:4])
        # the clock's own icons: two replaced at the same moment
        names = [p["name"] for p in jget(HOME, "/api/builtin/list").get("pictures", []) if p.get("frames") == 1][:2]
        if len(names) == 2:
            icons = [bmp16(64, 64, 77), bmp16(64, 64, 78)]
            res = [None, None]

            def send_icon(k):
                boundary = "----ico%d%d" % (k, int(time.time() * 1000))
                body = (("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"icon.bmp\"\r\n"
                         "Content-Type: image/bmp\r\n\r\n") % boundary).encode() + icons[k] + ("\r\n--%s--\r\n" % boundary).encode()
                res[k] = http(HOME, "/api/builtin/upload?name=%s" % names[k], data=body, raw=True, timeout=60,
                              headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
            ts = [threading.Thread(target=send_icon, args=(k,)) for k in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            got = [http(HOME, "/api/builtin/get?which=custom&name=%s" % n, raw=True)[1] for n in names]
            check("two of the clock's icons replaced at once: each exactly as sent", [r[0] for r in res] == [200, 200] and got == icons,
                  ([r[0] for r in res], [len(g) for g in got]))
            for n in names:
                http(HOME, "/api/builtin/reset?name=%s" % n, data=b"", raw=True)
        else:
            check("the clock's own icons listed (for the icon part)", False, jget(HOME, "/api/builtin/list"))
        # backups asked at the same moment - two Excel exports (2026-12-05: the answer went through one temp file;
        # the second's rename over the one still being sent was refused, its backup "not made")
        backs = [None] * 6

        def get_backup(k):
            backs[k] = http(HOME, "/api/backup", raw=True, timeout=60)
        for rnd in range(3):
            ts = [threading.Thread(target=get_backup, args=(k,)) for k in range(len(backs))]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            whole = []
            for code, body in backs:
                try:
                    whole.append(code == 200 and "config" in json.loads(body))
                except Exception:
                    whole.append(False)
            if not all(whole):
                break
        check("six backups asked at once, three times: each answered whole", all(whole),
              [(code, body[:80]) for (code, body), ok in zip(backs, whole) if not ok][:3])
        # one read slowly - a weak Wi-Fi keeps the answer's file open for seconds - and another asked meanwhile
        import socket
        host, port = HOME.split("//")[1].split(":")
        slow = {}

        def slow_reader():
            s = slow_socket(host, port)
            s.sendall(("GET /api/backup HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n" % host).encode())
            got, t0 = b"", time.time()
            while True:
                b = s.recv(256)
                if not b:
                    break
                got += b
                time.sleep(0.05)
            s.close()
            slow["took"], slow["body"], slow["ended"] = time.time() - t0, got.partition(b"\r\n\r\n")[2], time.time()
        t = threading.Thread(target=slow_reader)
        t.start()
        time.sleep(0.5)   # pause-ok: the slow read under way first; the overlap is checked after
        other = http(HOME, "/api/backup", raw=True, timeout=60)
        other_ended = time.time()
        t.join()
        check("... the slow read was still going when the other was answered (the case itself)",
              slow.get("ended", 0) > other_ended, "slow one ended %.1f s after" % (slow.get("ended", 0) - other_ended))
        try:
            ok = other[0] == 200 and "config" in json.loads(other[1]) and "config" in json.loads(slow["body"])
        except Exception:
            ok = False
        check("a backup read slowly (%.1f s, as a weak Wi-Fi) and another asked meanwhile: both whole" % slow.get("took", 0),
              ok, (other[0], other[1][:100], len(slow.get("body", b""))))
        http(HOME, "/api/backup", raw=True, timeout=60)
        left = sorted(p.name for p in c.fs.glob("backup_tmp*"))
        check("... the backups' files don't pile up on the flash: only the last one's left", len(left) == 1, left)
    finally:
        c.stop()


def slow_socket(host, port):
    """A connection that takes an answer slowly, as a weak Wi-Fi: its receive window small - set before
    connecting (the window is agreed then; set after, Windows took the whole answer at once)."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
    s.connect((host, int(port)))
    return s


def drill_bin_read_slowly():
    """The recycle bin's list read slowly - a weak Wi-Fi - while an event is deleted (2026-12-05): the list was
    sent from the file itself, the delete's bin is saved over that file - refused while it is being sent (EBUSY)."""
    c = Clock("bin_read_slowly")
    try:
        must(synced, 90, 1.0, "bin_read_slowly: the clock synced at its start")
        ev = lambda n: {"name": n, "hasG": True, "gD": 4, "gM": 4, "gY": 0, "type": "other"}
        # the bin full (its limit) and one more, names as long as an event's may be: tens of KB - both asked
        # (2026-12-05, numbers pass: 201 and 122-byte names written here; the nudged clock refused the names)
        lim = jget(HOME, "/api/limits")
        stem = "UIT Bin %03d "
        mine = [(stem % i) + "x" * (lim["textBytes"]["name"] - len(stem % i)) for i in range(lim["maxDeletedEvents"] + 1)]
        api_post("/api/events/import", jget(HOME, "/api/events/list") + [ev(n) for n in mine])
        ids = {e["name"]: e["id"] for e in jget(HOME, "/api/events/list")}
        for n in mine[:-1]:
            http(HOME, "/api/events/delete", form={"id": ids[n]})
        import socket
        host, port = HOME.split("//")[1].split(":")
        slow = {}

        def slow_reader():
            s = slow_socket(host, port)
            s.sendall(("GET /api/events/deleted HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n" % host).encode())
            got, t0 = b"", time.time()
            while True:
                b = s.recv(512)
                if not b:
                    break
                got += b
                time.sleep(0.02)
            s.close()
            slow["took"], slow["body"], slow["ended"] = time.time() - t0, got.partition(b"\r\n\r\n")[2], time.time()
        t = threading.Thread(target=slow_reader)
        t.start()
        time.sleep(0.5)   # pause-ok: the slow read under way first; the overlap is checked after
        code, said = http(HOME, "/api/events/delete", form={"id": ids[mine[-1]]}, raw=True)
        delete_ended = time.time()
        t.join()
        check("... the slow read was still going when the delete was answered (the case itself)",
              slow.get("ended", 0) > delete_ended, "slow one ended %.1f s after" % (slow.get("ended", 0) - delete_ended))
        try:
            listed = len(json.loads(slow["body"]))
        except Exception:
            listed = -1
        check("an event deleted while the bin's list is read slowly (%.1f s, %d KB): deleted" % (slow.get("took", 0), len(slow.get("body", b"")) // 1024),
              code == 200 and mine[-1] not in [e["name"] for e in jget(HOME, "/api/events/list")], (code, said[:120]))
        check("... and the slow list came whole (the bin before it)", listed == lim["maxDeletedEvents"], listed)
    finally:
        c.stop()


def drill_event_saves():
    """Events saved and deleted from several browsers at once, with a big list (2026-12-05): every change
    wrote events.json (and a delete the recycle bin) holding the events lock - the screen's next round and
    the calendar waited for the flash. Now a copy is written under the save turn and swapped in: the lock
    is never held long, and changes still come one after another - none lost, the file as the list."""
    c = Clock("event_saves")
    try:
        must(synced, 90, 1.0, "event_saves: the clock synced at its start")
        lim = jget(HOME, "/api/limits")   # names as long as allowed, the bin one short of full - asked, never typed here
        c.stop()
        name_of = lambda n: ("UIT Big %04d " % n).ljust(lim["textBytes"]["name"], "x")
        rec = lambda n: {"id": "big%013d" % n, "name": name_of(n), "hasG": True, "gD": 1 + n % 28,
                         "gM": 1 + n % 12, "gY": 0, "afterSunset": False, "hasJ": False, "jD": 0, "jM": 0, "jYNum": 0, "jY": "",
                         "icon": "", "image": "", "type": "other", "warn": 0}
        big = [rec(n) for n in range(1500)]   # a save of this: the flash's longest write (sim_fs.cpp), the bin's too
        (c.fs / "events.json").write_text(json.dumps(big, ensure_ascii=False), encoding="utf-8")
        (c.fs / "deleted_events.json").write_text(json.dumps([rec(5000 + n) for n in range(lim["maxDeletedEvents"] - 1)], ensure_ascii=False), encoding="utf-8")
        c.start()
        must(synced, 120, 1.0, "event_saves: the clock synced after starting with the big files")
        mark = len(c.log_text())
        ev = lambda n: {"name": n, "hasG": True, "gD": 4, "gM": 4, "gY": 0, "type": "other"}
        mine = ["UIT Saves %d" % i for i in range(6)]
        gone = big[0]
        answers = {}

        def send(key, fn):
            t0 = time.time()
            code, said = fn()
            answers[key] = (code, said.decode("utf-8", "replace")[:120], time.time() - t0)
        threads = [threading.Thread(target=send, args=(n, lambda n=n: api_post("/api/events/upsert", ev(n)))) for n in mine]
        threads.append(threading.Thread(target=send, args=("delete", lambda: http(HOME, "/api/events/delete", form={"id": gone["id"]}, raw=True))))
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        longest = max(a[2] for a in answers.values())
        check("6 events saved and 1 deleted at once, a list of 1500: the saves slow (the case itself)", longest >= 0.5, "%.2f s" % longest)
        check("... every one answered as done", all(a[0] == 200 for a in answers.values()), answers)
        listed = [e["name"] for e in jget(HOME, "/api/events/list")]
        check("... all 6 in the list, the deleted one not - none lost to another",
              all(n in listed for n in mine) and gone["name"] not in listed and len(listed) == 1500 - 1 + 6,
              (len(listed), [n for n in mine if n not in listed]))
        in_file = [e["name"] for e in json.loads((c.fs / "events.json").read_text(encoding="utf-8"))]
        check("... events.json holds exactly the list", sorted(in_file) == sorted(listed), (len(in_file), len(listed)))
        binned = [e["name"] for e in jget(HOME, "/api/events/deleted")]
        check("... the deleted one in the recycle bin", gone["name"] in binned, len(binned))
        text = c.log_text()[mark:]
        held = [l for l in text.splitlines() if W().has("logLockHeldTooLong", l, "Events") or W().has("logLockWaitedTooLong", l, "Events")]
        check("... the events lock never held or waited for long meanwhile (the screen never waited for the flash)", not held, held[:3])
    finally:
        c.stop()


def drill_reset_during_saves():
    """A factory reset while another browser goes on saving events (2026-12-05): a save that came after the
    reset had emptied events.json wrote the old list back, and the events were there again after the
    restart. Now the reset takes the events' save turn and closes it: later saves are refused, saying why."""
    c = Clock("reset_during_saves")
    try:
        must(synced, 90, 1.0, "reset_during_saves: the clock synced at its start")
        ev = lambda n: {"name": n, "hasG": True, "gD": 4, "gM": 4, "gY": 0, "type": "other"}
        stop, reset_sent = threading.Event(), threading.Event()
        answers = []

        def saver(k):
            i = 0
            while not stop.is_set():
                try:
                    code, said = api_post("/api/events/upsert", ev("UIT Reset %d-%d" % (k, i)), timeout=10)
                    answers.append((code, said.decode("utf-8", "replace")[:100]))
                except Exception as e:
                    if reset_sent.is_set():
                        answers.append(no_answer(e))
                        break   # the clock went down to restart: no save may reach the new start
                i += 1
        threads = [threading.Thread(target=saver, args=(k,)) for k in range(2)]
        for t in threads:
            t.start()
        time.sleep(1)   # pause-ok: the saves under way first (the overlap on purpose)
        n0 = starts(c)
        reset_sent.set()
        http(HOME, "/api/factory-reset", form={"body": "{}"})
        reset = follow_restart(lambda: starts(c), in_setup_mode, n0, "reset_during_saves: back after resetting", log)
        stop.set()
        for t in threads:
            t.join(30)
        check("factory reset while events are being saved -> setup mode", reset)
        # Every save that reached the clock gets its answer - done, or refused saying why (it got the turn after the
        # reset closed it); never silence (unanswered(), below)
        refused = [a for a in answers if a[0] == 503 and W().has("answerEventsNotSavedClockBeingReset", a[1])]
        check("... saves met the reset: refused saying why (the case itself)", refused, answers[-4:])
        check("... no save left without an answer", not unanswered(answers), unanswered(answers)[:4])
        left = json.loads((c.fs / "events.json").read_text(encoding="utf-8"))
        check("... after the restart no event left", left == [], [e.get("name") for e in left][:5])
    finally:
        c.stop()


def drill_settings_saves():
    """Settings changed from the page while the clock writes them (2026-12-06, a loop's limits section): the save
    measured config.json from the live settings, then wrote it from them - a text changed between the two, and
    2643 bytes came where 2631 were measured (the old file kept, the save failed). Now every change holds the
    settings lock and a save writes from one copy: no save fails for it, and the file is one whole state."""
    c = Clock("settings_saves")
    try:
        must(synced, 90, 1.0, "settings_saves: the clock synced at its start")
        quiet_s = tunables()["CONFIG_SAVE_QUIET_MS"] / 1000
        most = jget(HOME, "/api/limits")["textBytes"]["separator"]   # asked, never typed here
        texts = ["~" * n for n in range(1, most + 1)]   # every length the field takes: each change moves the file's size
        mark = len(c.log_text())
        answers = []

        def burst(k, n):
            for i in range(n):
                code, said = api_post("/api/config", {"separator": texts[(k * 7 + i) % len(texts)]})
                answers.append((code, said.decode("utf-8", "replace")[:100]))
        rounds = 25
        for r in range(rounds):
            api_post("/api/config", {"separator": texts[r % len(texts)]})
            time.sleep(quiet_s + 0.02 * (r % 5))   # the clock starts its save about now ...
            threads = [threading.Thread(target=burst, args=(k, 6)) for k in range(2)]   # ... and the page goes on changing
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        last = texts[3]
        api_post("/api/config", {"separator": last})
        text = c.log_text()[mark:]
        saves = len(W().pattern("logSavedChanges").findall(text))
        check("settings changed in %d bursts while the clock saved them: saves happened meanwhile (the case itself)" % rounds,
              saves >= rounds // 2, "%d saves" % saves)
        check("... every change answered", all(a[0] == 200 for a in answers), [a for a in answers if a[0] != 200][:3])
        failed = [l for l in text.splitlines() if W().has("logSaveFailedPreviousFileKept", l, "/config.json")]
        check("... no save failed for it (measured and written from one copy)", not failed, failed[:2])
        saved = lambda: json.loads(read_clock_text(c.fs / "config.json")).get("separator") == last
        check("... config.json then holds what was set last", wait(saved, quiet_s + 30, 0.5),
              json.loads(read_clock_text(c.fs / "config.json")).get("separator"))
    finally:
        c.stop()


def unanswered(answers):
    """Saves left waiting with no answer (2026-12-12, the user: every save gets one - done, or refused saying why;
    WebUI.cpp letAnswersLeave()): a wait that ran out. A connection closed or refused as the clock went down to restart
    is no silence - the browser knows at once and the page says it could not reach the clock (web_ui event_editor:
    a save with no answer is said plainly)."""
    return [a for a in answers if a[0] is None and a[2]]


def no_answer(e):
    """A request's failure as an answer record: (None, what it was, whether it was a wait that ran out) - the kind
    told by the exception's type and code, not its words (2026-12-13: "timed out" in the text missed Windows'
    WinError 10060, whose words differ, and read a real hang as "closed by the restart")."""
    cause = getattr(e, "reason", None) if isinstance(e, urllib.error.URLError) else e
    timed_out = isinstance(cause, (TimeoutError, socket.timeout)) or getattr(cause, "errno", None) == errno.ETIMEDOUT \
        or getattr(cause, "winerror", None) == 10060   # WSAETIMEDOUT: a connect that got no answer
    return (None, repr(e)[:100], timed_out)


def keep_saving_debug_time(stop, answers):
    """Another browser saving a setting at once, again and again (Advanced > Debug time: saved before it is
    answered) - each a whole settings save from the web task."""
    i = 0
    while not stop.is_set():
        try:
            code, said = api_post("/api/debug/time", {"offset": 60 + i % 50}, timeout=10)
            answers.append((code, said.decode("utf-8", "replace")[:120]))
        except Exception as e:
            answers.append(no_answer(e))
            break   # the clock went down to restart
        i += 1


def drill_reset_during_settings():
    """A factory reset while another browser goes on saving settings (2026-12-06, the events' twin of
    2026-12-05): a save from the web task between the reset's own and its restart wrote the old settings back,
    and the clock came back as before. Now the reset closes the settings' saves until its restart: a late one
    is refused, saying why, and logged."""
    c = Clock("reset_during_settings")
    try:
        must(synced, 90, 1.0, "reset_during_settings: the clock synced at its start")
        stop = threading.Event()
        answers = []
        # three browsers saving side by side: one save takes ~1.2 s, the window between the reset's own save and its
        # restart ~1.2 s - one browser hit it only by chance (2026-12-07, loop 1 pass 3: its last save met the
        # restart instead, the case never happened)
        savers = [threading.Thread(target=keep_saving_debug_time, args=(stop, answers)) for _ in range(3)]
        for s in savers:
            s.start()
        time.sleep(1)   # pause-ok: the saves under way first (the overlap on purpose)
        mark = len(c.log_text())
        n0 = starts(c)
        http(HOME, "/api/factory-reset", form={"body": "{}"})
        reset = follow_restart(lambda: starts(c), in_setup_mode, n0, "reset_during_settings: back after resetting", log)
        stop.set()
        for s in savers:
            s.join(30)
        check("factory reset while a setting is being saved -> setup mode", reset)
        not_saved = lambda said: W().has("answerNotSavedBecause", said, W().text("answerClockRestartingWithoutThisChange"))
        refused = [a for a in answers if a[0] == 500 and not_saved(a[1])]
        check("... said once: \"Not saved: <why>\", the reason not repeating it",
              all(a[1].count(W().text("answerNotSavedBecause", "").strip()) == 1 for a in refused), refused[:1])
        happened = W().has("logSettingsSaveSkippedClockRestarting", c.log_text()[mark:])
        check("... the overlap happened: a save came after the reset's own, before its restart (else nothing was tested)",
              happened, answers[-4:])
        check("... saves came after the reset's: refused saying why (the case itself)", not happened or refused, answers[-4:])
        check("... no save left without an answer", not unanswered(answers), unanswered(answers)[:4])
        offset = json.loads(read_clock_text(c.fs / "config.json")).get("debugTimeOffset", 0)
        check("... after the restart the reset's settings (real time), not the saved ones", offset == 0, offset)
    finally:
        c.stop()


def drill_restore_during_settings():
    """Settings restored from a backup while another browser goes on changing them (2026-12-06): the restart
    after a restore first writes the settings changed meanwhile - the old ones in memory, over the restored
    file - and the clock came back without the backup's. Now a restore closes the settings' saves until its
    restart, as a factory reset does."""
    c = Clock("restore_during_settings")
    try:
        must(synced, 90, 1.0, "restore_during_settings: the clock synced at its start")
        quiet_s = tunables()["CONFIG_SAVE_QUIET_MS"] / 1000
        bk = jget(HOME, "/api/backup")
        restored = "~B~"
        bk["config"]["separator"] = restored
        stop, restore_sent = threading.Event(), threading.Event()
        late = []

        def changer():
            i = 0
            while not stop.is_set():
                try:
                    code, _ = api_post("/api/config", {"separator": "~P%d~" % (i % 10)}, timeout=10)
                    if restore_sent.is_set() and code == 200:
                        late.append(i)
                except Exception:
                    break   # the clock went down to restart
                i += 1
                time.sleep(quiet_s / 4)   # never quiet long enough for a save of its own: the restart's is the one
        t = threading.Thread(target=changer)
        t.start()
        time.sleep(1)   # pause-ok: the changes under way first (the overlap on purpose)
        mark = len(c.log_text())
        n0 = starts(c)   # before the restore that restarts the clock
        restore_sent.set()
        for _ in range(12):   # 503 = "checking the name against the networks nearby, ask again" - as the page does
            code, said = api_post("/api/restore", {"version": bk.get("version"), "config": bk["config"]})
            if code != 503:
                break
            time.sleep(5)   # pause-ok: the clock said ask again (503), as the page does
        check("settings restored while another browser changes them", code == 200, said[:120])
        back = (follow_restart(lambda: starts(c), up, n0, "restore_during_settings: the restart after the restore", log)
                and wait(lambda: W().has("logBootSummary", c.log_text()[mark:]), 30, 1))
        stop.set()
        t.join(30)
        check("... the clock restarted", back)
        check("... changes taken after the restore, and the restart's save of them refused, logged (the case itself)",
              late and W().has("logSettingsSaveSkippedClockRestarting", c.log_text()[mark:]), "%d changes after it" % len(late))
        sep = json.loads(read_clock_text(c.fs / "config.json")).get("separator", "")
        check("... after the restart the backup's settings, not the ones changed meanwhile", sep == restored, sep)
    finally:
        c.stop()


def drill_update_page_being_sent():
    """An update's page files put in place while a browser still takes the old page over a weak Wi-Fi - the page
    reloading itself as the trial ends (2026-12-05): the old file open, its new copy was given up after 1 s and
    deleted - the new firmware with the old page. The new copy must wait and go in once the download ended."""
    c = Clock("update_page_being_sent")
    try:
        must(synced, 90, 1.0, "update_page_being_sent: the clock synced at its start")
        pkg = newest_package()
        page = c.fs / "index.html.gz"
        want = (STAGED / "index.html.gz").read_bytes()
        page.write_bytes(want + b"\0" * 64)   # this clock's page differs: the package's is a changed file
        code, msg = upload(pkg.read_bytes(), pkg.name)
        check("the package taken, its page file waiting", code == 200, msg.decode("utf-8", "replace")[:100])
        log_text = lambda: (c.dir / "run.log").read_bytes().decode("utf-8", "replace")
        installed = lambda: W().has("logUpdateWebFilesInstalled", log_text())
        host, port = HOME.split("//")[1].split(":")
        downloads = []
        t_end = time.time() + 240
        trial = {"passed": False}

        def trial_passed():
            trial["passed"] = trial["passed"] or W().has("logUpdateTrialPassedKept", log_text())
            return trial["passed"]

        def take_page_again_and_again():   # the page taken slowly, again and again, through the trial's end
            while not installed() and time.time() < t_end:
                try:
                    s = slow_socket(host, port)
                    s.sendall(("GET / HTTP/1.1\r\nHost: %s\r\nAccept-Encoding: gzip\r\nConnection: close\r\n\r\n" % host).encode())
                    # Until the trial has passed, a trickle (a very weak Wi-Fi) - the page stays open in the clock all
                    # that time; then the rest at once. Paced by time alone (512 B / 20 ms) a download lasted under a
                    # second and the trial's end fell between them: no case (normal pass, 2026-12-06, 66 downloads).
                    while s.recv(512):
                        time.sleep(0.02 if trial_passed() else 2.0)
                    s.close()
                    downloads.append(1)
                except OSError:   # restarting: not there for a moment
                    time.sleep(0.5)   # pause-ok: the clock restarting: not there for a moment
        # Two browsers, the second starting a few seconds later: one download alone ended within the clock's
        # 1 s wait at the trial's end once (1000y pass, 2026-12-05) - staggered, one is usually still well under way.
        browsers = [threading.Thread(target=take_page_again_and_again, daemon=True) for _ in range(2)]
        browsers[0].start()
        time.sleep(3)   # pause-ok: the second browser later on purpose (staggered)
        browsers[1].start()
        for b in browsers:
            b.join()
        text = log_text()
        # met: still being sent (waited for, the long case), the rename refused, or the removal of the old page
        # waited for a download that ended within FileTools' wait (the short case) - all the case itself
        check("... the trial's end met a download of the page still going (the case itself)",
              W().has("logUpdateWebFilesStillBeingSent", text) or W().has("logUpdateWebFileInstallFailed", text, "/index.html.gz")
              or W().has("logFileOpenInAnotherTaskWaited", text, None, "/index.html.gz"), len(downloads))
        check("... the new page put in place once it ended, not given up", installed() and page.read_bytes() == want,
              [l for l in text.splitlines() if "web file" in l][-3:])
    finally:
        c.stop()


def slow_upload(data, seconds, name="update.jcupdate", path="/update"):
    """A package sent as a slow Wi-Fi sends it - in pieces over `seconds`: (code, text)."""
    import socket
    boundary = "----slow%d" % int(time.time() * 1000)
    body = (("--%s\r\nContent-Disposition: form-data; name=\"firmware\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n") % (boundary, name)).encode() + data + ("\r\n--%s--\r\n" % boundary).encode()
    host, port = HOME.split("//")[1].split(":")
    s = socket.create_connection((host, int(port)), timeout=120)
    try:
        s.sendall(("POST %s HTTP/1.1\r\nHost: %s:%s\r\nContent-Type: multipart/form-data; boundary=%s\r\nContent-Length: %d\r\n"
                   "Connection: close\r\n\r\n" % (path, host, port, boundary, len(body))).encode())
        pieces = 40
        step = -(-len(body) // pieces)
        for i in range(0, len(body), step):
            s.sendall(body[i:i + step])
            time.sleep(seconds / pieces)
        got = b""
        while True:
            b = s.recv(65536)
            if not b:
                break
            got += b
    finally:
        s.close()
    head, _, text = got.partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), text.decode("utf-8", "replace")


def drill_updates_at_once():
    """Two update packages at once - two browsers, or the night's install from the internet while one is sent
    from the page (2026-12-05, the sweep after the uploads' shared state): the update kept one state for all,
    and each new upload began by wiping it - both failed, from two tasks at once. The first must install as
    if alone; the second is refused, saying why."""
    c = Clock("updates_at_once")
    try:
        must(synced, 90, 1.0, "updates_at_once: the clock synced at its start")
        pkg = newest_package().read_bytes()
        first = {}
        t = threading.Thread(target=lambda: first.update(r=slow_upload(pkg, 10)))
        t.start()
        started = wait(lambda: W().has("logUpdateUploadStarted", c.log_text()), 10, 0.1)
        second = upload(pkg)
        t.join()
        second = (second[0], second[1].decode("utf-8", "replace"))
        check("a second package while one is being received: refused, saying why",
              started and second[0] == 409 and W().has("answerUpdateRefusedAnotherInProgress", second[1]), second)
        check("... the first installed as if alone", first.get("r", (0,))[0] == 200 and W().has("answerUpdateOkInstallingRebooting", first["r"][1]),
              first.get("r"))
    finally:
        c.stop()


def drill_flash_full():
    """The flash full to its last block (2026-11-18, from the coverage list): every save is refused
    before it begins - "the clock's storage is full" (the user: check first, then save), a settings
    change too (it used to say "Saved" and lose the change at the next restart) - the clock's events
    as its files hold them, nothing half-written; with room again, everything as before. (A save that
    fails while writing: FileTools, and the live list put back - tested here before the room check.)"""
    c = Clock("flash_full")
    try:
        must(synced, 90, 1.0, "flash_full: the clock synced at its start")
        def names():
            return sorted(e["name"] for e in jget(HOME, "/api/events/list"))
        def bin_names():
            return sorted(e["name"] for e in jget(HOME, "/api/events/deleted"))
        for n in ("UIT Full A", "UIT Full B"):
            api_post("/api/events/upsert", {"name": n, "hasG": True, "gD": 1, "gM": 1, "gY": 0, "type": "other"})
        b = next(e for e in jget(HOME, "/api/events/list") if e["name"] == "UIT Full B")
        http(HOME, "/api/events/delete", form={"id": b["id"]})
        wait(lambda: (c.fs / "jewish_calendar_data.json").exists(), 120, 1)
        files = lambda: [p.read_bytes() if p.exists() else b"" for p in (c.fs / "config.json", c.fs / "events.json", c.fs / "deleted_events.json")]
        check("before stopping: the clock's own writes done (its files unchanged for 2 s)", steady(files) is not None)
        ev_before, bin_before, speed = names(), bin_names(), jget(HOME, "/api/config")["scrollSpeed"]
        c.stop()
        files_before = {p.name: p.read_bytes() for p in (c.fs / "config.json", c.fs / "events.json", c.fs / "deleted_events.json") if p.exists()}
        free = fill_flash(c.fs)
        check("flash filled to the last block", free > 0, "%d blocks were free" % free)
        c.start()
        check("full flash: the clock starts and runs", wait(synced, 120))
        a = next(e for e in jget(HOME, "/api/events/list") if e["name"] == "UIT Full A")

        def refused(what, code_said, words=None):   # checked before the save (refusedForRoom)
            code, said = code_said
            said = said.decode("utf-8", "replace")
            check("full flash, %s: refused (%d), says why" % (what, code), code == 507 and (W().has("answerNotSavedStorageFull", said) if words is None else words in said), (code, said[:120]))
            check("... the clock's events as its file has them", names() == ev_before and bin_names() == bin_before, (names(), bin_names()))
        refused("a new event", api_post("/api/events/upsert", {"name": "UIT Full C", "hasG": True, "gD": 2, "gM": 2, "type": "other"}))
        refused("an event changed", api_post("/api/events/upsert", dict(a, name="UIT Full A2")))
        refused("an event deleted", http(HOME, "/api/events/delete", form={"id": a["id"]}, raw=True))
        refused("an Excel import", api_post("/api/events/import", jget(HOME, "/api/events/list") + [{"name": "UIT Full D", "hasG": True, "gD": 3, "gM": 3}]))
        bin_b = next(e for e in jget(HOME, "/api/events/deleted") if e["name"] == "UIT Full B")
        refused("an event restored from the bin", http(HOME, "/api/events/restore", form={"id": bin_b["id"]}, raw=True))
        refused("a setting changed (the page shows the clock's answer)", api_post("/api/config", {"scrollSpeed": speed % 9 + 1}))
        check("... the setting not taken either", jget(HOME, "/api/config")["scrollSpeed"] == speed)
        refused("a place chosen", api_post("/api/location/place", {"slot": 0, "city": "Haifa", "country": "Israel", "tzid": "Asia/Jerusalem",
                                                                     "lat": 32.79, "lon": 34.99, "offsetSec": 7200}))
        check("... no half-written file left", not list(c.fs.rglob("*.tmp")), [str(p) for p in c.fs.rglob("*.tmp")])
        check("... the files as they were", all(read_clock_bytes(c.fs / n) == v for n, v in files_before.items()))
        log_lost_while_full(c)
        c.stop()
        (c.fs / "filler.bin").unlink()
        c.start()
        check("room again: the clock starts with its files as they were", wait(synced, 120) and names() == ev_before and bin_names() == bin_before
              and jget(HOME, "/api/config")["scrollSpeed"] == speed, (names(), jget(HOME, "/api/config")["scrollSpeed"], speed))
        code, _ = api_post("/api/events/upsert", {"name": "UIT Full C", "hasG": True, "gD": 2, "gM": 2, "type": "other"})
        check("... and saves again", code == 200 and "UIT Full C" in names())
        save_fails_while_writing(c)
    finally:
        c.stop()


def log_lost_while_full(c):
    """Part of drill_flash_full (2026-12-02): log lines the full flash could not take are counted and,
    with room again, the log says how many and why - it used to drop them without a trace."""
    for i in range(60):   # ~9 KB of lines: more than the last block of the log's file can take
        http(HOME, "/api/debug/diagnostic-log/note", form={"msg": "drill full flash line %02d " % i + "x" * 100})
    lost = lambda: jget(HOME, "/api/status").get("logWrites", {}).get("lostLines", 0)
    check("full flash: log lines that could not be written are counted (/api/status)", wait(lambda: lost() > 0, 30, 1), lost())
    (c.fs / "filler.bin").unlink()   # room for a moment; full again after (the rest of the drill needs it)
    http(HOME, "/api/debug/diagnostic-log/note", form={"msg": "drill room again"})
    check("... with room again the log says so: how many, and why",
          wait(lambda: W().has("logLogLostLines", c.diag()), 30, 1), [l for l in c.diag().splitlines() if "[Log]" in l][-2:])
    fill_flash(c.fs)


def save_fails_while_writing(c):
    """Part of drill_flash_full (2026-12-02): the flash fills up between the room check and the write
    (another task's file) - the reason as the clock found it, never a guessed "storage full" (the
    user). A settings change already answered "Saved" (written after its quiet period): never
    dropped - tried again until it works, Settings and the screen saying so meanwhile. (A setting
    asked for on its own - Storage::saveOrPutBack() - is checked for room right before its write;
    only another task's write in those milliseconds fails it: no test can place that.)"""
    speed = jget(HOME, "/api/config")["scrollSpeed"]
    T = tunables()
    answers = []
    # room enough when asked, gone before its write (the filler made outside the flash, moved in at once)
    n = flash_full_before_its_write(c.fs, lambda: answers.append(api_post("/api/config", {"scrollSpeed": speed % 9 + 1})[0]),
                                    lambda: api_post("/api/config", {"scrollSpeed": speed}), lambda: saved_config(c).get("scrollSpeed"),
                                    speed, T["CONFIG_SAVE_QUIET_MS"] / 1000, stays, wait)
    check("the flash full before the clock's write (%s)" % ("attempt %d" % n if n else "3 attempts, the clock wrote first each time"), n > 0)
    code = answers[-1] if answers else None
    check("a settings change the flash refused when written: logged with its reason",
          wait(lambda: W().has("logSaveFailedPreviousFileKept", c.log_text(), "/config.json"), T["CONFIG_SAVE_QUIET_MS"] / 1000 + 70, 1) and code == 200)
    check("... Settings says it", W().has("answerSettingsSaveProblemKeepsTrying", problem("save").get("text", "")), problem("save"))
    ERR = stext("screenErrorSeeSettings")
    rounds = T["OFFLINE_NOTICE_EVERY_N_ROUNDS"] * 2
    check("... the screen: 'Error - see Settings'", any(ERR in s for s in coming(rounds)))
    (c.fs / "filler.bin").unlink()
    # put right by the clock itself before anyone looked: still said, "put right", until "OK, seen" (the user, 2026-12-06)
    check("room again: saved by the clock's own next try - Settings still lists it, put right, not seen",
          wait(lambda: problem("save").get("putRight") and json.loads(read_clock_text(c.fs / "config.json")).get("scrollSpeed") == speed % 9 + 1,
               T["CFG_RETRY_FIRST_MS"] / 1000 + 90, 2) and W().has("logOperationWorksAgainAfterFailedAttempts", c.log_text(), W().text("logSettingsSaveStreakName"))
          and problem("save").get("seen") is False, problem("save"))
    check("... and the screen still says 'Error - see Settings' (it was on it)", any(ERR in s for s in coming(rounds)))
    code, _ = api_post("/api/problems/seen", {"which": "save", "tag": problem("save").get("tag", 0)})
    check("... 'OK, seen': gone from Settings and the screen", code == 200 and not problem("save") and not any(ERR in s for s in coming(rounds)), problem("save"))
    api_post("/api/config", {"scrollSpeed": speed})


def drill_mount():
    """The flash not opening at the start (2026-12-02): tried once more - opened, nothing lost; never
    opening: erased and opened empty (the user: the family's Excel export is the backup), the fresh
    log saying so - never erased without a word, as LittleFS.begin(true) did at the first failure."""
    c = Clock("mount")
    try:
        must(synced, 90, 1.0, "mount: the clock synced at its start")
        api_post("/api/events/upsert", {"name": "UIT Mount", "hasG": True, "gD": 1, "gM": 1, "gY": 0, "type": "other"})
        names = lambda: [e["name"] for e in jget(HOME, "/api/events/list")]
        c.stop()
        marker = c.fs.parent / "mount_fails.txt"   # the flash stand-in's damage (sim_platform.cpp LittleFSFS::begin)
        marker.write_text("1\n")
        c.start()
        check("one failed try: opened at the second, the events kept", wait(synced, 120) and "UIT Mount" in names(), names())
        check("... the log says so", W().has("logStorageOpenedOnSecondTry", c.diag()))
        c.stop()
        marker.write_text("99\n")
        c.start()
        check("never opening: erased, opened empty - the setup page", wait(in_setup_mode, 120, 2))
        # (the setup page serves no log - its live output, and its log file on the flash)
        logf = c.fs / "log" / "diagnostic_log.txt"
        check("... the fresh log says the flash was erased",
              W().has("logStorageErasedAfterTwoFailedOpens", c.log_text())
              and wait(lambda: logf.exists() and W().has("logStorageErasedAfterTwoFailedOpens", read_clock_text(logf)), 60, 1))
        check("... nothing of before left", not (c.fs / "events.json").exists() or "UIT Mount" not in read_clock_text(c.fs / "events.json"))
    finally:
        c.stop()


def drill_events_many():
    """Many events at once (Excel import): accepted up to what the clock holds, refused cleanly beyond."""
    c = Clock("events_many")
    try:
        must(synced, 90, 1.0, "events_many: the clock synced at its start")
        most = jget(HOME, "/api/limits")["maxEvents"]
        for n in (300, most):
            evs = [{"name": "Drill %04d" % i, "type": "birthday", "hasG": True, "gD": 1 + i % 28, "gM": 1 + i % 12, "gY": 1950 + i % 60}
                   for i in range(n)]
            code, body = api_post("/api/events/import", evs)
            t = body.decode("utf-8", "replace")
            check("events: import %d" % n, code == 200 and '"saved":true' in t.replace(" ", ""), "%s %s" % (code, t[:120]))
            check("events: %d listed" % n, len(jget(HOME, "/api/events/list")) == n)
        # one more than it holds: refused, nothing changed (the docstring's "refused cleanly beyond" -
        # not tested until 2026-11-19)
        evs.append({"name": "Drill one too many", "type": "birthday", "hasG": True, "gD": 1, "gM": 1, "gY": 2000})
        code, body = api_post("/api/events/import", evs)
        said = body.decode("utf-8", "replace")
        check("events: %d (one more than it holds) refused, says why" % len(evs), code == 400 and W().has("answerEventsTooManyForClock", said, most),
              (code, said[:160]))
        check("... the %d before still there" % most, len(jget(HOME, "/api/events/list")) == most)
        code, body = api_post("/api/events/check", evs)   # what the page asks before an import
        check("... the page's check says so too", code == 200 and W().has("answerEventsTooManyForClock", body.decode("utf-8", "replace"), most),
              (code, body[:160]))
        n0 = starts(c)
        ctl("/reset")
        follow_restart(lambda: starts(c), up, n0, "events_many: the reset", log)
        must(synced, 120, 1.0, "events_many: the clock synced after the reset")
        check("events: %d still there after a restart" % most, len(jget(HOME, "/api/events/list")) == most)
        # its own events file with one more (edited by hand, another version): kept as far as it goes,
        # said in Settings - never dropped silently (2026-11-20)
        c.stop()
        f = c.fs / "events.json"
        lst = json.loads(f.read_text(encoding="utf-8"))
        lst.append(dict(lst[-1], id="extra0001", name="Drill one too many"))
        f.write_text(json.dumps(lst, ensure_ascii=False), encoding="utf-8")
        c.start()
        must(synced, 120, 1.0, "events_many: the clock synced after starting with one event too many")
        check("its own file with %d: the first %d kept" % (most + 1, most), len(jget(HOME, "/api/events/list")) == most)
        notes = json.dumps(jget(HOME, "/api/config").get("textNotes", []), ensure_ascii=False)
        check("... and said in Settings", W().has("answerEventsFileTooManyKeptFirst", notes, most + 1), notes[:200])
        check("events: the page still loads", b"<html" in http(HOME, "/").lower())
        st = state_reading()
        log("     PSRAM used with %d events: %.1f MB" % (most, st.get("psramUsed", 0) / 1e6))
    finally:
        c.stop()


FROZEN = ROOT / "sim" / "frozen"
# Settings a frozen file's clock and today's clock may rightly hold differently after an import: key -> (when, why).
FROZEN_MAY_DIFFER = {
    "updateKeyBy": (lambda old, new: True, "the version that wrote the update key - today's writes it at its start"),
    # 2.2.1's page never offered them (an unused page password); Access (2.3.0, Access.h) replaced them - as web_ui from_family
    "pwd": (lambda old, new: not old and new is None, "the old unused page password, empty: gone since Access"),  # copy-ok: a description, not the clock's words
    "pwdEnabled": (lambda old, new: not old and new is None, "the old unused page password, off: gone since Access"),  # copy-ok: a description, not the clock's words
}


def drill_frozen_excel():
    """Frozen Excel files (sim/make_frozen_excel.py; the user, 2026-12-03: next to the clock exporting and importing
    its own file, "a frozen excel we know"): each released version's file imported through today's page (Import
    both), then every setting of its Settings sheet, every event and picture compared with what the clock that made
    it held - and the clock on the file's Wi-Fi. One today's version may not read (VersionRule.h): refused, the
    clock's reason said, nothing offered."""
    files = sorted(FROZEN.glob("excel-*.json"))
    if not check("frozen Excel files to import", files, str(FROZEN)):
        return
    c = Clock("frozen_excel")
    try:
        must(synced, 90, 1.0, "frozen_excel: the clock synced at its start")
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(channel="msedge", headless=True)
            pg = b.new_page()
            pg.on("dialog", lambda d: d.accept())
            for jf in files:
                want = json.loads(jf.read_text(encoding="utf-8"))
                v = want["version"]
                w = default_world()   # the file's networks around the clock too (made up - sim/make_frozen_excel.py)
                w["networks"] += [n for n in want["networks"] if n["ssid"] not in {x["ssid"] for x in w["networks"]}]
                ctl("/world", json.dumps(w).encode())
                pg.goto(HOME + "/", wait_until="load")
                pg.wait_for_function("document.documentElement.dataset.ready === '1'", timeout=60000)
                pg.click("button.rail-item[data-view=settings]")
                with pg.expect_file_chooser() as fc:
                    pg.click("button[onclick=\"el('data-upload-input').click()\"]")
                fc.value.set_files(str(jf.with_suffix(".xlsx")))
                said = wait(lambda: pg.is_visible("#data-result") and pg.inner_text("#data-result").strip(), 20, 0.2) or ""
                problem = jget(HOME, "/api/data/readable?madeBy=" + urllib.parse.quote(v)).get("problem", "")
                if problem:
                    check("frozen %s: this version may not read it - refused, its reason said, nothing offered" % v,
                          problem in said and pg.locator("#data-result button", has_text="Import").count() == 0, said[:300])
                    continue
                if not check("frozen %s: the page offers Import both" % v,
                             pg.locator("#data-result button", has_text="Import both").count() == 1, said[:300]):
                    continue
                n0 = starts(c)   # each start writes it (crashed_or_restarted()) - taken before the click
                pg.locator("#data-result button", has_text="Import both").click()
                check("frozen %s: the clock restarts with it, back online" % v,
                      follow_restart(lambda: starts(c), up, n0, "frozen_excel %s: Import both" % v, log)
                      and wait(synced, 180, 2))
                got = jget(HOME, "/api/backup")["config"]
                diff = {k: (x, got.get(k)) for k, x in want["config"].items()
                        if got.get(k) != x and not (k in FROZEN_MAY_DIFFER and FROZEN_MAY_DIFFER[k][0](x, got.get(k)))}
                check("frozen %s: all %d settings of its sheet as its clock held them" % (v, len(want["config"])), not diff,
                      json.dumps(diff, ensure_ascii=False)[:1500])
                # An event's picture: uploaded again by the import (a new id) - compared by its bytes. Own icons (letters,
                # an emoji of one's own): the file keeps the icon only, the page draws its picture again (iconImage).
                def pic(i):
                    if not i:
                        return ""
                    data = http(HOME, "/api/images/get?id=" + urllib.parse.quote(i))
                    (c.dir / ("imported_%s.bmp" % i)).write_bytes(data)   # kept: a difference is looked at, not guessed
                    return bmp_pixels_hash(data)
                held = jget(HOME, "/api/events/list")
                # which icon needs a picture: the page's own rule - asked of a page that is there. After the restart
                # the page reloads itself: its own reload is let finish first (2026-12-04: a load of ours met it,
                # "navigation interrupted by another navigation"), never a second load of ours.
                def page_ready():
                    try:
                        return pg.evaluate("document.documentElement.dataset.ready") == "1"
                    except Exception:   # the document being replaced
                        return False
                check("frozen %s: the page came back by itself after the restart" % v, wait(page_ready, 60, 0.2), pg.url)
                no_icon_pic =[e["name"] for e in held if pg.evaluate("i => iconNeedsPicture(i)", e.get("icon", "")) and not e.get("iconImage")]
                check("frozen %s: every own icon drawn into its picture" % v, not no_icon_pic, no_icon_pic)
                def same(e, pics):
                    e = {k: x for k, x in e.items() if k not in ("id", "iconImage")}
                    e["image"] = pics(e.get("image", ""))
                    return json.dumps(e, sort_keys=True, ensure_ascii=False)
                mine = sorted(same(e, pic) for e in held)
                theirs = sorted(same(e, lambda i: want["pictures"].get(i, "") if i else "") for e in want["events"])
                check("frozen %s: all %d events exactly as its clock held them (pictures pixel for pixel)" % (v, len(want["events"])),
                      mine == theirs, {"missing": sorted(set(theirs) - set(mine))[:3], "extra": sorted(set(mine) - set(theirs))[:3]})
                check("frozen %s: on the file's Wi-Fi (%s)" % (v, want["config"].get("wifiSSID")),
                      wait(lambda: state().get("ssid") == want["config"].get("wifiSSID"), 60, 1), state().get("ssid"))
            b.close()
    finally:
        c.stop()


def drill_complaint_repro():
    """A complaint: the family's backup (Excel, made here from their synced settings and events - an
    export of today's version, so it names its version) on a factory-new clock, go to the date, see what
    it shows - and compare with the screen simulator at that moment. Until 2026-12-03 it took the newest
    file in C:/pio3/jc_clean/ap_tests, from 2026-11-11: no version in it, refused since 2.2.2 (VersionRule.h)."""
    c = Clock("complaint_repro")
    try:
        must(synced, 90, 1.0, "complaint_repro: the clock synced at its start")
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(channel="msedge", headless=True)
            pg = b.new_context(accept_downloads=True).new_page()
            pg.goto(HOME + "/", wait_until="load")
            pg.wait_for_function("document.documentElement.dataset.ready === '1'", timeout=60000)
            pg.click("button.rail-item[data-view=settings]")
            pg.click("#scope-both")
            with pg.expect_download(timeout=120000) as dl:
                pg.click("button:has-text('Export')")
            xlsx = c.dir / dl.value.suggested_filename
            dl.value.save_as(str(xlsx))
            if not check("complaint: the family's backup (Excel) to start from", xlsx.stat().st_size > 5000, xlsx.stat().st_size):
                return
            n0 = starts(c)
            http(HOME, "/api/factory-reset", form={"body": "{}"})
            if not follow_restart(lambda: starts(c), in_setup_mode, n0, "complaint_repro: back after resetting", log):
                check("complaint_repro: the clock in setup mode after the factory reset - not reached within 240 s", False)
            pg.goto(AP + "/restore", wait_until="load")
            pg.set_input_files("#restore-file", str(xlsx))
            msg = wait(lambda: (lambda t: t if t.startswith("Restored") or "not" in t else None)(pg.inner_text("#restore-msg")), 120)
            b.close()
        check("complaint: backup restored on the empty clock", msg and msg.startswith("Restored"), (msg or "")[:80])
        check("complaint: back online with the family's settings", wait(synced, 180))
        moment = "2027-04-21T20:30"   # e.g. "on the eve of Pesach it showed ..."
        api_post("/api/debug/time", {"local": moment})
        check("complaint: the clock on that day, with its calendar", on_day(moment[:10]))
        texts = set(coming(6))
        log("     the full simulator's coming rounds: %s" % sorted(texts))
        # The screen simulator, same settings and events, same moment.
        fs = c.dir / "jcsim_fs"
        shutil.copytree(c.fs, fs, ignore=shutil.ignore_patterns("log"))
        out = c.dir / "jcsim_out"
        subprocess.run([str(SIM_EXE), "--fs", str(fs), "--time", moment.replace("T", " "),
                        "--seconds", "120", "--instant-boot", "--out", str(out)], capture_output=True)
        sim = {l.split("\t", 3)[3] for l in (out / "slides.txt").read_text(encoding="utf-8").splitlines()}
        # The clock's own status slide and "Connecting to ..." depend on how long ago each started (2026-12-04: on
        # quick timers the full simulator, minutes up, had stopped showing its Wi-Fi; the screen simulator, just
        # started, still did) - only the content is compared. Their words: the clock's (MessageAggregator.cpp
        # offlineNotice(): these parts, joined by partsJoin).
        def status_only(t):
            for n in ("screenClocksOwnWifiNameAndPassword", "screenNoInternet", "screenTimeServerRefusedSeeSettings", "screenNoTimeServerForDays", "screenUpdateToVersionFailed", "screenErrorSeeSettings", "screenConnectingToNetwork"):
                t = W().pattern(n).sub("", t)
            return not t.replace(W().text("screenSeparatorBetweenParts"), "").strip()
        missing = sorted(t for t in sim if t not in texts and not status_only(t))
        check("complaint: full simulator shows what the screen simulator shows", not missing, "not seen: %s" % missing[:3])
        api_post("/api/debug/time", {"offset": 0})
    finally:
        c.stop()


# ── Long outages and odd starts (2026-11-09) ──────────────────────────────────
HEB_YEAR = "תשפ"                    # in every Hebrew date slide of these years
PARASHA_ICON = "Torah.bmp"


def set_world(**changes):
    """The world as it is now, with: networks_up / internet (all networks), blocked (list)."""
    w = default_world()
    for n in w["networks"]:
        if "networks_up" in changes:
            n["up"] = changes["networks_up"]
        if "internet" in changes:
            n["internet"] = changes["internet"]
    if "blocked" in changes:
        w["blocked"] = changes["blocked"]
    ctl("/world", json.dumps(w).encode())


def on_day(day, with_calendar=True, timeout=120):
    """After a date change (debug time): the clock is on `day` (YYYY-MM-DD, its /api/status date) and - with_calendar -
    has that day's downloaded calendar (Daf Yomi in /api/calendar, its Hebrew date the clock's). Right after the jump
    the screen still showed the old day's content for a while (2026-12-06: a drill watched from the jump on)."""
    def there():
        st = jget(HOME, "/api/status")
        if st.get("date") != day:
            return False
        if not with_calendar:
            return True
        cal = jget(HOME, "/api/calendar")
        # the calendar's own date: that day's, or the next one's after nightfall (its Hebrew day moved on) - compared
        # with the clock's Hebrew date alone, both were still the old day's right after the jump (2026-12-07, loop 1)
        nxt = (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()
        return (cal.get("gregorianDate") in (day, nxt) and bool(cal.get("dafYomi"))
                and cal.get("hebrewDate") == st.get("hebrewDate"))
    return wait(there, timeout, 0.5)


def coming(rounds=4):
    """Every slide of the clock's next `rounds` rounds, asked of the clock (/state?rounds - its own
    round code with its live settings, events and state; web_ui checks once a run that the screen
    then shows exactly that) - not watched in real time (2026-11-18: screens_for() watched 30-40 s
    a look, several minutes a drill)."""
    return [sl for r in rounds_reading(rounds) for sl in r]   # never [] for "no answer" (rounds_reading())


def drill_offline_scroll():
    """Scroll mode (one long ticker): all networks gone -> 'Internet unreachable' in the
    ticker, the page on the clock's own Wi-Fi, gone again once a network is back."""
    c = Clock("offline_scroll")
    try:
        must(synced, 90, 1.0, "offline_scroll: the clock synced at its start")
        check("scroll: a Friday morning on the drill clock (its calendar in)", to_friday_morning())
        api_post("/api/config", {"rotationMode": 1})
        T = tunables()   # asked before its home network goes (its page is not answering after)
        after_s, retry_s = T["OFFLINE_NOTICE_AFTER_MS"] / 1000, T["PORTAL_RETRY_MS"] / 1000
        UNREACH_HE = stext("screenNoInternet")   # English in every language, Hebrew settings too (2026-11-14)
        set_world(networks_up=False)
        on = wait(lambda: UNREACH_HE in state().get("screen", ""), after_s + 60, 0.5)
        check("scroll, all networks gone: 'Internet unreachable' in the ticker within %.0f s" % (after_s + 60), on)
        s = state_reading().get("screen", "")
        check("scroll, all networks gone: the rest of the ticker stays", HEB_YEAR in s and PARASHA_ICON in s, s[:160])
        code, page = http(AP, "/", raw=True)
        check("scroll, all networks gone: the page works on the clock's own Wi-Fi", code == 200 and b"<html" in page.lower(), "status %s" % code)
        set_world(networks_up=True)
        check("scroll, network back: rejoins by itself (its retry, %.0f s)" % retry_s, wait(lambda: state().get("sta"), retry_s + 90, 3))
        gone = wait(lambda: (lambda s: s and UNREACH_HE not in s)(state().get("screen") or ""), 90, 1)   # an answer without it
        check("scroll, network back: the notice leaves the ticker", gone)
        api_post("/api/debug/time", {"offset": 0})
    finally:
        c.stop()


def drill_ntp_blocked_at_start():
    """Power on with NTP out of reach (port 123 blocked), the rest of the internet working:
    no time - and the clock must neither hang nor restart; time comes once NTP answers."""
    c = Clock("ntp_blocked_at_start")
    try:
        must(lambda: state().get("sta"), 60, 1.0, "ntp_blocked_at_start: the clock on its Wi-Fi at its start")
        set_world(blocked=["ntp"])
        n0 = starts(c)
        ctl("/power-cut")
        follow_restart(lambda: starts(c), up, n0, "ntp_blocked_at_start: the power cut", log)
        must(lambda: state().get("sta"), 60, 1.0, "ntp_blocked_at_start: the clock on its Wi-Fi after the power cut")
        time.sleep(60)   # pause-ok: the minute the clock is given, then what it did
        st = jget(HOME, "/api/status")
        check("NTP blocked at start: Wi-Fi up, no time after 60 s", not st.get("synced"), "synced=%s" % st.get("synced"))
        code, page = http(HOME, "/", raw=True)
        check("NTP blocked at start: the page says 'initializing' (no wrong date)", W().has("answerClockInitializing", page.decode("utf-8", "replace")))
        s = state_reading().get("screen", "")
        check("NTP blocked at start: the screen shows no date from 1970", "1970" not in s and HEB_YEAR not in s, s[:120])
        waiting = stext("screenWaitingForTime")
        check("NTP blocked at start: the screen says it waits for the time (Wi-Fi is up)", waiting in s, (waiting, s[:120]))
        # A calendar download asked for now (the page isn't up without the time - asked as it would ask): answered
        # "not done", with why - never left without a report (2026-12-12: it returned before reading the ask)
        code, body = api_post("/api/calendar/refresh", {})
        ask = json.loads(body or b"{}").get("calendarAsk", 0) if code == 200 else 0
        got = wait(lambda: (lambda d: d if d.get("ask", 0) >= ask > 0 else None)(jget(HOME, "/api/status").get("calendarDownload") or {}), 30, 1) or {}
        check("NTP blocked at start: a calendar refresh asked for is answered \"not done\", the clock waiting for the time",
              got.get("ok") is False and W().has("answerCalendarWaitsForTime", got.get("why", "")), (code, ask, got))
        # The log hears of it after NO_REPLY_LOG_AFTER lost replies - asked, not assumed to happen
        # within the 60 s (2026-11-22, numbers run: at 4 with three servers, the 4th question came only
        # after their rest, past 60 s - never logged, the drill failed). Each lost reply can take up to
        # the longest rest + the reply's wait.
        t = tunables()
        longest = t["SILENT_REST_MAX_MS"] / 1000   # silent servers rest, doubling up to this (RFC 4330 s10)
        per_loss = max(longest, t["SAME_SERVER_MIN_MS"] / 1000, t["PROBE_MIN_GAP_MS"] / 1000) + t["REPLY_TIMEOUT_MS"] / 1000
        logged = wait(lambda: W().has("logOperationFailing", c.diag_this_start(), W().text("logTimeServerReplyStreakName")),
                      t["NO_REPLY_LOG_AFTER"] * per_loss + 30, 2)
        check("NTP blocked at start: logged once as failing (after %d lost replies)" % t["NO_REPLY_LOG_AFTER"],
              logged and W().count("logOperationFailing", c.diag_this_start(), W().text("logTimeServerReplyStreakName")) == 1)
        boots = c.log_text().count("[sim] JewishClock ")
        set_world(blocked=[])
        ok = wait(synced, longest + 30)
        check("NTP back: time syncs by itself within the clock's longest rest (%.0f s)" % longest, ok)
        check("NTP back: logged as working again", wait(lambda: W().has("logOperationWorksAgainAfterFailedAttempts", c.diag(), W().text("logTimeServerReplyStreakName")), 30))
        check("NTP blocked at start: no restart meanwhile", c.log_text().count("[sim] JewishClock ") == boots, "reset lines %d -> %d" % (boots, c.log_text().count("[sim] JewishClock ")))
    finally:
        c.stop()


def drill_ntp_next_server():
    """Power on with the first two time servers out of reach (2026-11-13): the clock moves
    on to the third by itself and has the time - no waiting for the first to come back."""
    c = Clock("ntp_next_server")
    try:
        must(lambda: state().get("sta"), 60, 1.0, "ntp_next_server: the clock on its Wi-Fi at its start")
        servers = jget(HOME, "/api/config")["ntpServers"]
        check("time servers: three in the settings (an old one-server list got the defaults)",
              len(servers) == 3 and all(servers), servers)
        set_world(blocked=["ntp:" + servers[0], "ntp:" + servers[1]])
        n0 = starts(c)
        ctl("/power-cut")
        follow_restart(lambda: starts(c), up, n0, "ntp_next_server: the power cut", log)
        must(lambda: state().get("sta"), 60, 1.0, "ntp_next_server: the clock on its Wi-Fi after the power cut")
        ok = wait(synced, 60)
        check("first two time servers silent: time from the third within a minute", ok)
        check("... it is the one in use", jget(HOME, "/api/status").get("ntpServer") == servers[2], jget(HOME, "/api/status").get("ntpServer"))
        this_start = c.log_text().rsplit("[sim] JewishClock ", 1)[-1]   # (not named log: that is the test's own log function)
        check("... the log says why it moved on", W().has("logTimeServerNextServerTried", this_start, None, None, servers[1]) and W().has("logTimeServerNextServerTried", this_start, None, None, servers[2]))
    finally:
        set_world(blocked=[])
        c.stop()


def hebcal_tries(c, start=None):
    """When the clock asked Hebcal for its calendar since its last start: seconds (log time).
    start (a date): only its asks for the calendar from that day on - the asks a debug-time jump
    made, told apart by what was asked, not by a count taken before it (see drill_calendar_runs_out)."""
    import re
    log = c.log_text().rsplit("[sim] JewishClock ", 1)[-1]
    rx = re.compile(r"\[(\d\d):(\d\d):(\d\d\.\d+)\] \[Calendar\] " + W().pattern("logCalendarFetchConditionsMetRequesting").pattern)   # the clock's words
    tries = [int(h) * 3600 + int(m) * 60 + float(s) for h, m, s, url in rx.findall(log)
             if url.startswith("https://www.hebcal.com") and (start is None or "start=%s&" % start.isoformat() in url)]
    # The log's times carry no date: a try before midnight and the next after it are a day apart in them
    # (2026-12-08: gaps [13, -86379, 38]) - each time earlier than the one before is on the next day.
    for i in range(1, len(tries)):
        while tries[i] < tries[i - 1]:
            tries[i] += 86400
    return tries


def ntp_asks_in_log(c, ip):
    """When the clock asked time server `ip` since its last start: seconds (log time - the uptime while it has no time,
    so exact to the millisecond), from the clock's own "packet sent" lines - what the clock asked, which is the
    marker of its questions (the stand-in's list is what it received: reached_the_servers() compares the two).
    History (2026-12-21, loop 3 pass 2): a drill told the simulator the stand-in's port after the clock started, the
    first question (4.7 s or more after the start) went to nothing, and the drill, counting what the stand-in caught,
    waited its 240 s for a third question that came at 431 s. The port is given at the start now (Clock.ntp_port)."""
    import re
    log = c.log_text().rsplit("[sim] JewishClock ", 1)[-1]
    rx = re.compile(r"\[(\d+):(\d\d):(\d\d\.\d+)\] \[NTP\] " + W().pattern("logTimePacketSent", ip).pattern)
    asks = [int(h) * 3600 + int(m) * 60 + float(s) for h, m, s, _ip in rx.findall(log)]
    for i in range(1, len(asks)):   # the log's times carry no date (as hebcal_tries)
        while asks[i] < asks[i - 1]:
            asks[i] += 86400
    return asks


def drill_hebcal_down_at_start():
    """Power on with no saved calendar and Hebcal down (NTP fine): the clock shows the
    dates it computes itself, logs one line, and gets the calendar once Hebcal is back."""
    c = Clock("hebcal_down_at_start")
    try:
        must(synced, 90, 1.0, "hebcal_down_at_start: the clock synced at its start")
        # its calendar downloaded and saved first: nothing of it still on the way when Hebcal goes
        # down and the file goes (else the cut raced the clock's first request - 2026-11-22)
        check("before the cut: the calendar downloaded and saved",
              wait(lambda: any(c.fs.glob("jewish_calendar*.json")), 90))   # (*.json: not a half-written .tmp)
        set_world(blocked=["hebcal.com"])
        for f in c.fs.glob("jewish_calendar*"):
            f.unlink()
        boots = c.log_text().count("[sim] JewishClock ")
        ctl("/power-cut")
        follow_restart(lambda: starts(c), up, boots, "hebcal_down_at_start: the power cut", log)   # (boots = starts(c), taken before the cut)
        must(synced, 90, 1.0, "hebcal_down_at_start: the clock synced after the power cut")
        # hebcal_tries() reads only since the last start - so the cut must have been one
        # (2026-11-22: a pre-cut count n0 sliced off this start's FIRST try whenever the clock had
        # asked Hebcal before the cut - a race - and the drill saw 3 tries, gaps [25, 45]. The
        # [5, 15, 24] it was meant to fix was the clock's own lost-result race of 2026-11-13,
        # fixed 2026-11-14 in Calendar.cpp startAsyncFetch().)
        check("Hebcal down: the power cut started the clock anew",
              c.log_text().count("[sim] JewishClock ") == boots + 1, "start lines %d -> %d" % (boots, c.log_text().count("[sim] JewishClock ")))
        seen = wait(lambda: (lambda s: s if any(HEB_YEAR in x for x in s) else None)(coming()), 60, 1) or coming()
        heb = any(HEB_YEAR in s for s in seen)
        check("Hebcal down: the Hebrew date shows (computed by the clock)", heb, " / ".join(s[:40] for s in seen[:6]))
        check("Hebcal down: no parasha (it comes only from Hebcal)", not any(PARASHA_ICON in s for s in seen))
        # Four failed tries since the power cut: "logged once, not per try", and their spacing
        # (2026-11-11: 11 min fixed wait before - and the tries came every 5 s, unnoticed).
        # Try to try = the 5 s connect timeout + the wait (Calendar.cpp retryWaitMs: RETRY_FIRST_MS,
        # doubling up to RETRY_MAX_MS) - the whole schedule over hours: test_retry.py, on simulated time.
        T = tunables()
        first_s, max_s = T["RETRY_FIRST_MS"] / 1000, T["RETRY_MAX_MS"] / 1000
        waits = [min(first_s * 2 ** k, max_s) for k in range(3)]
        must(lambda: len(hebcal_tries(c)) >= 4, sum(waits) + 4 * 15 + 60, 5, "hebcal_down_at_start: Hebcal asked 4 times")
        t = hebcal_tries(c)   # this start's tries only
        n = W().count("logOperationFailing", c.diag_this_start(), W().text("logHebcalDownloadStreakName"))
        check("Hebcal down, %d tries: logged once, not per try" % len(t), len(t) >= 4 and n == 1, "%d lines" % n)
        gaps = [b - a for a, b in zip(t, t[1:])][:3]
        check("Hebcal down: waits growing %s s (Calendar.cpp retryWaitMs)" % [round(w) for w in waits],
              len(gaps) == 3 and all(w + 4 <= g <= w + 12 for g, w in zip(gaps, waits)), "gaps %s s" % [round(g) for g in gaps])
        set_world(blocked=[])
        back = wait(lambda: W().has("logOperationWorksAgainAfterFailedAttempts", c.diag(), W().text("logHebcalDownloadStreakName")), max_s + 60, 5)
        check("Hebcal back: the calendar comes within the retry wait (at most %.0f s)" % max_s, back)
        check("Hebcal back: the parasha shows", wait(lambda: any(PARASHA_ICON in s for s in coming()), 120, 1))
    finally:
        c.stop()


def drill_calendar_runs_out():
    """Hebcal down for longer than the saved calendar lasts (21 days) - the date jumped 25
    days ahead: the clock keeps showing the right Hebrew date, no parasha, no restart;
    once Hebcal is back, that day's calendar comes."""
    import datetime
    c = Clock("calendar_runs_out")
    try:
        must(synced, 90, 1.0, "calendar_runs_out: the clock synced at its start")
        check("runs out: a Friday morning (its calendar in)", to_friday_morning())
        boots = c.log_text().count("[sim] JewishClock ")
        set_world(blocked=["hebcal.com"])
        T = tunables()
        warn = max([e.get("warn", 0) for e in jget(HOME, "/api/events/list")] + [T["CALENDAR_DAYS_AHEAD_MIN"]])
        span = warn + T["CALENDAR_DAYS_MARGIN"]   # what the saved calendar reaches (Calendar.cpp)
        friday = clock_today()
        friday += datetime.timedelta(days=(4 - friday.weekday()) % 7 or 7)
        later = friday + datetime.timedelta(days=7 * (span // 7 + 1))   # whole weeks on: a Friday past the saved span
        api_post("/api/debug/time", {"local": later.isoformat() + "T10:00"})
        check("runs out: the clock on that day", on_day(later.isoformat(), with_calendar=False, timeout=60))
        day_s, year_s = str(later.day), str(later.year)
        seen = wait(lambda: (lambda s: s if any(day_s in x and year_s in x for x in s) else None)(coming()), 60, 1) or coming()
        st = jget(HOME, "/api/status")
        check("runs out: a Hebrew date on screen", any(HEB_YEAR in s for s in seen), " / ".join(s[:40] for s in seen[:6]))
        day = str(later.day)
        check("runs out: the Gregorian date is that day's", any(day in s and str(later.year) in s for s in seen))
        check("runs out: the clock's Hebrew day is known (computed)", st.get("todayHDay"), "todayHDay=%s %s" % (st.get("todayHDay"), st.get("todayHMonth")))
        # its parasha comes from the downloaded calendar: the old one's goes once the clock has asked for the new
        # day's and not got it (2026-12-06: looked at right after the jump, the old parasha was still planned)
        must(lambda: hebcal_tries(c, later), 60, 0.5, "calendar_runs_out: the clock's ask for the new day's calendar")
        check("runs out: no parasha without its calendar (once its ask failed)",
              wait(lambda: not any(PARASHA_ICON in s for s in coming()), 60, 1), [s[:40] for s in coming() if PARASHA_ICON in s])
        # the try at the jump, the next after the 5-minute pause since the last success, then
        # the failure waits (Calendar.cpp retryWaitMs) - before 2026-11-11 the third came 5 s later
        # only the asks for that later day's calendar (2026-11-22: a count taken before the jump raced
        # the clock's own ask for to_friday_morning()'s Friday, made ~3 s after that debug time was set -
        # counted as this jump's, gaps [14, 281])
        must(lambda: len(hebcal_tries(c, later)) >= 3, T["MAIN_FETCH_COOLDOWN_MS"] / 1000 + 150, 5, "calendar_runs_out: Hebcal asked 3 times")
        t = hebcal_tries(c, later)
        gaps = [b - a for a, b in zip(t, t[1:])]
        check("runs out, Hebcal down: tries waited for, not one after another",
              len(t) >= 3 and min(gaps) >= T["RETRY_FIRST_MS"] / 1000 + 4, "gaps %s s" % [round(g) for g in gaps])
        set_world(blocked=[])
        got = wait(lambda: any(PARASHA_ICON in s for s in coming()), 7 * 60, 1)
        check("runs out, Hebcal back: that Friday's parasha comes within the retry", got)
        # the whole window comes, not just that day: every day from the jump's day to its end (what the
        # clock asks for: the longer of CALENDAR_DAYS_AHEAD_MIN and an event's warning days, plus
        # CALENDAR_DAYS_MARGIN - `span`, all from the clock) is in the calendar file the clock saves
        # (written on a still screen, at the latest after FLASH_WRITE_MAX_WAIT_MS)
        def window_saved():
            try:
                days = {d.get("g") for d in json.loads(read_clock_text(c.fs / "jewish_calendar_data.json"))}
            except (OSError, ValueError):
                return None
            want = {(later + datetime.timedelta(days=k)).isoformat() for k in range(span + 1)}
            return sorted(want - days) or True
        missing = wait(lambda: window_saved() is True, T["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 60, 2)
        check("runs out, Hebcal back: the whole window is in, not only that day", missing, window_saved())
        check("runs out: no restart meanwhile", c.log_text().count("[sim] JewishClock ") == boots)
        api_post("/api/debug/time", {"offset": 0})
    finally:
        c.stop()


def drill_calendar_late():
    """The calendar not updated for CALENDAR_LATE_WARN_DAYS (the user, 2026-12-10): Settings and the screen say so,
    with the cause as it is now - Hebcal not answering while the internet works, the internet gone, the Wi-Fi gone
    - each its own reason; put right once Hebcal answers again; no restart meanwhile."""
    import datetime
    c = Clock("calendar_late")
    try:
        must(synced, 90, 1.0, "calendar_late: the clock synced at its start")
        T = tunables()
        warn = max([e.get("warn", 0) for e in jget(HOME, "/api/events/list")] + [T["CALENDAR_DAYS_AHEAD_MIN"]])
        span = warn + T["CALENDAR_DAYS_MARGIN"]   # what the saved calendar reaches (Calendar.cpp windowDaysAhead)
        today = clock_today()
        want_end = (today + datetime.timedelta(days=span)).isoformat()

        def saved_end():
            try:
                return max(d.get("g") or "" for d in json.loads(read_clock_text(c.fs / "jewish_calendar_data.json")))
            except (OSError, ValueError):
                return None
        check("before: today's calendar saved, reaching %d days on" % span,
              wait(lambda: saved_end() == want_end, T["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 90, 2), (saved_end(), want_end))
        end = datetime.date.fromisoformat(saved_end())
        since = end - datetime.timedelta(days=span)
        boots = c.log_text().count("[sim] JewishClock ")
        late_days = T["CALENDAR_LATE_WARN_DAYS"]
        hebcal_down = ["hebcal.com"]
        set_world(blocked=hebcal_down)
        later = today + datetime.timedelta(days=late_days)
        api_post("/api/debug/time", {"local": later.isoformat() + "T10:00"})
        check("the clock %d days on (Hebcal down)" % late_days, on_day(later.isoformat(), with_calendar=False, timeout=60))

        def late_because(cause, base=None):
            p = problem("calendar", base)
            return p.get("active") and W().has("answerCalendarOutOfDateProblem", p.get("text", ""), since.isoformat(), end.isoformat(), W().text(cause))
        # A cause shows after the clock's next download fails (the internet is checked after a failed request): that
        # download comes at most MAIN_FETCH_COOLDOWN_MS after the last good one (the date jump's first ask failed
        # within it - loop 1 of 2026-12-10, the cause came 4 min later) or its retry wait after a failed one; then the
        # check, and the clock's look at its calendar every minute.
        within = (max(T["MAIN_FETCH_COOLDOWN_MS"], T["RETRY_MAX_MS"]) + T["PROBE_MIN_GAP_MS"]) / 1000 + 180
        check("Hebcal down %d days, the internet there: 'not updated since %s, runs out %s - Hebcal not answering'" % (late_days, since, end),
              wait(lambda: late_because("answerCalendarCauseHebcal"), within, 2), problem("calendar"))
        err = W().text("screenErrorSeeSettings")
        check("... and the screen says '%s'" % err, wait(lambda: any(err in s for s in coming()), 60, 1))
        set_world(internet=False, blocked=hebcal_down)
        check("... the internet gone too: the cause is the internet",
              wait(lambda: late_because("answerCalendarCauseNoInternet"), within, 2), problem("calendar"))
        set_world(networks_up=False, blocked=hebcal_down)
        # without a network the home address is gone: Settings as a person then sees it, on the clock's own Wi-Fi
        check("... the Wi-Fi gone: the cause is the Wi-Fi (Settings on the clock's own Wi-Fi)",
              wait(lambda: late_because("answerCalendarCauseNoWifi", AP), within, 2), wait(lambda: problem("calendar", AP), 10, 1))
        # the network back, no name service answering - its own nor the clock's backups (2026-12-14, the user: the
        # clock checks where the problem is): a download by name never leaves - the cause is the name service,
        # checked (ping, then well-known names)
        set_world(networks_up=True, internet=True, blocked=hebcal_down + ["dns", "outside_dns"])
        check("... the network back, no name service (DNS) answering: the cause is the name service",
              wait(lambda: late_because("answerCalendarCauseNameService"), within + 120, 2), problem("calendar"))
        # only the network's own name service down (2026-12-18, the user: the family can't fix the home's router):
        # the clock's backup name servers answer - names work, so the cause is Hebcal again
        set_world(networks_up=True, internet=True, blocked=hebcal_down + ["dns"])   # set_world changes the world as it is now
        check("... only the network's own DNS down: the backup DNS answers - Hebcal again, not the name service",
              wait(lambda: late_because("answerCalendarCauseHebcal"), within + 120, 2), wait(lambda: problem("calendar"), 10, 1))
        p = problem("calendar")
        causes = [W().text(n) for n in ("answerCalendarCauseHebcal", "answerCalendarCauseNoInternet", "answerCalendarCauseNoWifi",
                                        "answerCalendarCauseNameService")]
        reasons = [r.get("text", "") for r in p.get("reasons") or []]
        check("... each cause its own reason in Settings", all(any(cz in r for r in reasons) for cz in causes), reasons)
        set_world(blocked=[])
        check("Hebcal back: the problem put right (listed until 'OK, seen')",
              wait(lambda: problem("calendar").get("putRight") and not problem("calendar").get("active"), within, 2), problem("calendar"))
        check("... and the log says the calendar is up to date again", c.logged("logCalendarUpToDateAgain"))
        check("no restart meanwhile", c.log_text().count("[sim] JewishClock ") == boots)
        api_post("/api/debug/time", {"offset": 0})
    finally:
        set_world(networks_up=True, internet=True, blocked=[])
        c.stop()


def drill_power_cut_router_down():
    """A power cut while the router is off too (the house's power): the clock starts with no
    time and no network - the page on its own Wi-Fi, and everything back by itself
    once the router is."""
    c = Clock("power_cut_router_down")
    try:
        must(synced, 90, 1.0, "power_cut_router_down: the clock synced at its start")
        retry_s = tunables()["PORTAL_RETRY_MS"] / 1000   # the clock's own retry of its networks (asked while its page answers)
        set_world(networks_up=False)
        ctl("/power-cut")
        time.sleep(60)   # pause-ok: the minute the clock is given, then what it did
        # a clock that does not answer is said so (state_reading(): an error with how long) - never read as "not joined" / "blank"
        st = state_reading(60)
        check("router down + power cut: not joined, its own Wi-Fi on", not st.get("sta") and st.get("ap"), "sta=%s ap=%s" % (st.get("sta"), st.get("ap")))
        code, page = http(AP, "/", raw=True)
        check("router down + power cut: a page answers on its own Wi-Fi", code == 200, "status %s" % code)
        s = st.get("screen", "")
        check("router down + power cut: the screen says something (no blank, no 1970)", s and "1970" not in s, s[:120])
        set_world(networks_up=True)
        back = wait(lambda: state().get("sta"), retry_s + 90, 3)
        check("router back: joins by itself (its retry, %.0f s)" % retry_s, back)
        check("router back: time syncs", wait(synced, 90))
        seen = wait(lambda: (lambda x: x if any(HEB_YEAR in t for t in x) else None)(coming()), 90, 2) or coming()   # the calendar a moment after the time
        check("router back: the normal slides", any(HEB_YEAR in s for s in seen), " / ".join(s[:40] for s in seen[:5]))
    finally:
        c.stop()


class FakeTimeServers:
    """Time servers on this PC for the NTP drills (2026-11-17): 127.0.0.1-3 (IPS), more by fresh(), one port
    (the simulator sends 127.x port 123 there - Sim::localNtpPort, given to the clock at its start: Clock(ntp_port=srv.port),
    started AFTER these servers, JC_NTP_LOCAL_PORT). Each answers as `how[ip]` says: the PC's
    time plus `off` ms, its travel times, and whatever wrong a reply can carry. `asked[ip]` = when each
    question came (PC time)."""
    IPS = ("127.0.0.1", "127.0.0.2", "127.0.0.3")

    def __init__(self):
        self.socks, self.how, self.asked, self.default = {}, {}, {}, {}
        self.port = 0
        self.next_ip = 1
        self.stop_ = False
        self.fresh(3)

    def fresh(self, n):
        """n more servers never asked before (127.0.0.4, 5, ...), answering as set() last said."""
        ips = []
        for _ in range(n):
            ip = "127.0.0.%d" % self.next_ip
            self.next_ip += 1
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind((ip, self.port))
            self.port = s.getsockname()[1]
            self.socks[ip] = s
            self.how[ip] = dict(self.default)
            self.asked[ip] = []
            threading.Thread(target=self._serve, args=(ip,), daemon=True).start()
            ips.append(ip)
        return ips

    def set(self, **how):
        """The same behaviour on all of them (and the ones fresh() makes next)."""
        self.default = dict(how)
        for ip in list(self.how):
            self.how[ip] = dict(how)

    @staticmethod
    def _ts(t):
        """PC time (s) -> NTP timestamp bytes."""
        sec = int(t) + 2208988800
        return struct.pack(">II", sec & 0xFFFFFFFF, int((t - int(t)) * 2 ** 32) & 0xFFFFFFFF)

    def _serve(self, ip):
        s = self.socks[ip]
        s.settimeout(0.5)
        while not self.stop_:
            try:
                q, addr = s.recvfrom(512)
                t_in = pc_now()   # stamped at once: a slow thread start isn't the network's time
            except socket.timeout:
                continue
            except OSError:
                return
            self.asked[ip].append(time.time())
            h = self.how[ip]
            if h.get("silent"):
                continue
            threading.Thread(target=self._answer, args=(ip, q, addr, dict(h), t_in), daemon=True).start()

    def _answer(self, ip, q, addr, h, t_in):
        off = h.get("off", 0) / 1000.0
        arrive = t_in + h.get("up_ms", 0) / 1000.0           # the question's (simulated) travel time
        time.sleep(max(0.0, arrive - pc_now()))
        t2 = arrive + off - h.get("claim_held_ms", 0) / 1000.0   # claims it held the question longer than it did
        time.sleep(h.get("hold_ms", 0) / 1000.0)             # the server's own time on it
        t3 = pc_now() + off
        li, vn, mode, stratum = h.get("li", 0), h.get("vn", 4), h.get("mode", 4), h.get("stratum", 2)
        ref_id = h.get("kiss", "GPS\0").encode("ascii")[:4].ljust(4, b"\0")
        root_disp = int(h.get("disp_ms", 1) / 1000.0 * 65536)
        origin = q[40:48]
        if h.get("origin") == "zero":
            origin = b"\0" * 8
        elif h.get("origin") == "wrong":
            origin = bytes((b ^ 0x55) for b in origin)
        p = bytes([(li << 6) | (vn << 3) | mode, stratum, h.get("poll", 6) & 0xFF, h.get("prec", -20) & 0xFF]) + struct.pack(">iI", 0, root_disp) + ref_id
        p += self._ts(t3 - 1) + origin + self._ts(t2) + (b"\0" * 8 if h.get("no_time") else self._ts(t3))
        time.sleep(h.get("down_ms", 0) / 1000.0)             # the answer's travel time
        sender = self.socks["127.0.0.2" if h.get("from_other") and ip != "127.0.0.2" else ip]
        sender.sendto(p, addr)
        if h.get("twice"):
            sender.sendto(p, addr)

    def close(self):
        self.stop_ = True
        for s in self.socks.values():
            s.close()


NTP_PARTS = {   # drill_ntp split three ways (2026-11-30, faster testing: ~12 min in one drill set every run's pace) -
    # each part starts from the clock synced on servers of its own (use_fresh), so a group runs alone
    "ntp": ("left", "jumps", "one_wrong", "list_changed"),
    "ntp_replies": ("bad_replies", "travel", "midnight"),
    "ntp_rests": ("kod", "silent", "restarted", "far_seen"),
}


def drill_ntp(parts=NTP_PARTS["ntp"], name="ntp"):
    """The clock's time sync against time servers that lie, stall and misbehave (2026-11-17, after
    RFC 4330/5905/8633): left alone / corrected gradually (never backwards) / a jump only when a
    second reply agrees; every kind of unusable reply ignored; travel time taken off; a
    kiss-o'-death obeyed; a server never asked sooner than SAME_SERVER_MIN_MS; a failing one marked not
    recommended (and cleared after its good days); a jump over midnight and back followed by the date; a
    first time far from the last seen one confirmed."""
    # Measured to the millisecond while a full run loads the PC (2026-11-18: ~130 ms off with six drills
    # at once - replies read late by a slow loop, before the clock stamped their arrival): this drill's
    # clock and its time servers above normal.
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x8000)   # ABOVE_NORMAL
    srv = FakeTimeServers()   # before the clock: its port goes to the clock at every start it makes (Clock.ntp_port)
    c = Clock(name, cfg={"ntpServers": list(FakeTimeServers.IPS), "ntpServerCount": 3}, priority="above", ntp_port=srv.port)
    def clock_minus_pc(st):
        """The clock's time minus the PC's, ms, both read by the simulator at one instant (/state utcMs,
        pcUtcUs - sim_win.cpp simPcUtcMs, the clock the time servers serve). 2026-11-30: taken from
        outside as "the PC's time halfway through the request" it put the clock up to 28 ms ahead - /state
        waits for the main loop's pass before it reads, so its moment was late, not halfway."""
        return st["utcMs"] - st["pcUtcUs"] / 1000

    def err(off):
        """The clock's time minus the true time (the PC's plus `off`), ms."""
        st = state_reading()
        if not st.get("utcMs"):
            return None
        last_u[0] = 1.0   # this reading's own uncertainty: the clock's time is whole ms
        return clock_minus_pc(st) - off

    last_u = [0.0]

    def moved_from(e0, u0, allow):
        """True while the clock is still where e0 said (reading uncertainties u0 and this one's
        allowed - 2026-11-20: a flat 15 ms failed on one noisy reading of an unmoved clock)."""
        e = err(0)
        return e is not None and abs(e - e0) < allow + u0 + last_u[0]

    def sync():
        ntp_sync()

    def tol(base, trip=0):
        """How far the clock may be off: `base` (the drill's reading of it), or - when larger - half
        the round trip the clock measured plus 15 ms: its own error bound (RFC 5905). Its stamps are taken
        where the packets go and come (lwIP's task, NTPManager.cpp StampedUdp - 2026-11-30; before, the
        main loop's reading of a reply, up to ~300 ms late with the chip's real durations); a loaded PC
        can still delay the simulator's network thread - part of the round trip, within the bound.
        /api/status ntpRoundTripMs. trip: the travel time the fake servers
        add on purpose - only what the round trip has beyond it counts (else 0.9 s would allow 0.45)."""
        try:
            rt = jget(HOME, "/api/status").get("ntpRoundTripMs", -1)
        except Exception:
            rt = -1
        return max(base, (rt - trip) / 2 + 15) if rt and rt > 0 else base

    def unmoved(e0, secs, since_s=0, u0=None):
        """The clock didn't take the reply: no step from where it was (e0 = err(0) taken before the
        sync), watched for `secs`. It may still be finishing a gradual correction - at most SLEW ms a
        second since e0 was taken (since_s before the watch) - plus 15 ms of reading it; a jump is far
        beyond that. Not "within N ms of the truth": the clock leaves an offset under IGNORE alone
        on purpose (2026-11-20: 37 ms off, right, failed that)."""
        allow = SLEW * (since_s + secs + 1) + 5
        u0 = last_u[0] if u0 is None else u0
        return stays(lambda: moved_from(e0, u0, allow), secs, 0.5)

    def settle(off, within, timeout=40, every=None, trip=0):
        """After a sync: the clock within `within` ms (or its own bound, tol()) of the time `off`;
        asks again every `every` s."""
        def ok():
            if every:
                sync()
            e = err(off)
            return e is not None and abs(e) <= tol(within, trip)
        return wait(ok, timeout, every or 0.5)

    def diag():
        return c.diag()

    try:
        ntp_in_place(srv)
        # The clock's own numbers (/api/tunables), never copies (the user, 2026-11-19)
        T = tunables()
        IGNORE, STEP, SLEW = T["IGNORE_THRESHOLD_MS"], T["STEP_THRESHOLD_MS"], T["MAX_SLEW_MS_PER_SEC"]
        REPLY_TIMEOUT, SAME_MIN_S, FAILED_S = T["REPLY_TIMEOUT_MS"], T["SAME_SERVER_MIN_MS"] / 1000, T["FAILED_RETRY_MS"] / 1000

        def tolerance(prec):
            """How far below zero a round trip may come out for a server stating `prec` (NTPManager checkReply)."""
            prec = min(prec, T["COARSEST_SERVER_PREC"])
            return T["OWN_ROUNDING_MS"] + 2 * ((1000 >> -prec) if prec >= -10 else 0)
        TOL_MAX = tolerance(0)
        srv.set(off=0)
        check("NTP: the first time from the test servers", wait(lambda: abs(err(0) or 1e9) < tol(30), 90, 0.5), err(0))
        check("NTP: logged as the first time", W().has("logTimeSyncStep", diag(), W().text("logTimeSyncFirstTime")))
        # the regular wait drawn anew, 5.5-6 h - never the same beat (the NTP Pool's rule; the user, 2026-11-21)
        waits = [int(v[0]) for v in W().values("logTimeNextRegularQuestion", c.log_text())]
        lo, hi = (T["SYNC_INTERVAL_MS"] - T["SYNC_JITTER_MS"]) / 1000, T["SYNC_INTERVAL_MS"] / 1000
        check("NTP: the next regular question %.1f-%.1f h after a sync, drawn each time" % (lo / 3600, hi / 3600),
              bool(waits) and all(lo <= w <= hi for w in waits), waits[:5])

        def use_fresh(first=None, second=None):
            """Three time servers never asked before as the clock's list - its best asked at once (2026-11-21:
            the clock asks no server twice within SAME_SERVER_MIN_MS and rests and marks one that failed; each
            part on servers of its own, not waiting out the last part's). `first`/`second`: how those answer."""
            ips = srv.fresh(3)
            if first is not None:
                srv.how[ips[0]] = dict(first)
            if second is not None:
                srv.how[ips[1]] = dict(second)
            api_post("/api/config", {"ntpServers": ips})
            return ips

        def asked_since(ip, t0):
            return [t for t in srv.asked[ip] if t >= t0]

        if "left" in parts:
            # ── left alone, corrected gradually (never backwards), both ways ──
            # From where the clock IS (within its own bound - not exactly on the servers' time, 2026-11-20):
            # "left" = it doesn't move; "gradually" = as long as the offset it measured takes at its rate.
            small = int(IGNORE * 0.6)
            e0, n_left = err(0), W().count("logTimeSyncLeftAsItIs", c.log_text())
            u0 = last_u[0]
            # from where the clock IS: it may sit up to IGNORE off, left alone (2026-11-21, a loaded run: 31 ms
            # behind, the servers +30 -> 61 ms apart, rightly corrected - "small" must be small for the clock)
            srv.set(off=int(round(e0 or 0)) + small)
            use_fresh()
            check("NTP +%d ms (below %d): left as it is - the clock doesn't move" % (small, IGNORE),
                  wait(lambda: W().count("logTimeSyncLeftAsItIs", c.log_text()) > n_left, 10, 0.25) and stays(lambda: moved_from(e0, u0, 5), 4, 0.25),
                  (e0, err(0)))
            # +200 ms, then back to 0 - which IS the -200 ms case (2026-11-18: 4 slews of 80 s were the
            # longest part of the longest drill; 2 of 40 s check the same)
            mid = min(4 * IGNORE, STEP // 2)   # between "left" and "a jump"
            for off, label in ((mid, +mid), (0, -mid)):
                n_grad = W().count("logTimeSyncCorrectedGradually", c.log_text())
                srv.set(off=off)
                use_fresh()
                wait(lambda: W().count("logTimeSyncCorrectedGradually", c.log_text()) > n_grad, 10, 0.1)
                said = [v[0] for v in W().values("logTimeSyncCorrectedGradually", c.log_text())]   # the offset the clock measured
                d_ms = int(said[-1]) if said else off   # the offset the clock measured
                want_s = abs(d_ms) / SLEW
                # watch its rate: the clock minus the PC's time moves while it corrects, stands still after
                seen, back, t0 = [], False, time.time()
                while time.time() < t0 + want_s * 1.5 + 10:
                    st = state_reading()
                    now = time.time()
                    seen.append((now, st.get("utcMs", 0), clock_minus_pc(st)))
                    if len(seen) > 1 and seen[-1][1] < seen[-2][1]:
                        back = True
                    # done: no change of more than 4 ms over the last 2 s (reading it jitters a little)
                    last = [x for x in seen if x[0] >= now - 2]
                    if now - t0 > 3 and len(last) >= 6 and max(x[2] for x in last) - min(x[2] for x in last) < 4:
                        break
                    time.sleep(0.25)
                done_at = next((x[0] for x in seen if max(y[2] for y in seen if y[0] >= x[0]) - min(y[2] for y in seen if y[0] >= x[0]) < 4), seen[-1][0])
                took = done_at - t0
                moved = seen[-1][2] - seen[0][2]
                check("NTP %+d ms (the clock measured %+d): corrected gradually in %.0f s (%d ms a second: %.0f s), moved %+.0f ms"
                      % (label, d_ms, took, SLEW, want_s, moved),
                      abs(moved - d_ms) < 20 and abs(took - want_s) <= max(3, want_s * 0.25), (d_ms, moved, took))
                check("NTP %+d ms: the clock never went backwards meanwhile" % label, not back)

        if "jumps" in parts:
            # ── jumps: only when a second reply (the next server) agrees ──
            for off, name in ((5 * STEP, "+%d ms" % (5 * STEP)), (-5 * STEP, "-%d ms" % (5 * STEP)), (3600 * 1000, "+1 hour"),
                              (-86400 * 1000, "-1 day"), (10 * 365 * 86400 * 1000, "+10 years")):
                srv.set(off=off)
                ips = use_fresh()
                check("NTP %s: a jump after a second reply agreed" % name, settle(off, 30, 30), err(off))
                check("... the second reply from the next server - the first not asked again within %.0f s" % SAME_MIN_S,
                      len(srv.asked[ips[0]]) == 1 and srv.asked[ips[1]], (len(srv.asked[ips[0]]), len(srv.asked[ips[1]])))
                srv.set(off=0)
                use_fresh()
                settle(0, 30, 30)
            check("NTP: jumps logged as confirmed", W().count("logTimeSyncStep", diag(), W().text("logTimeSyncClockSetConfirmed")) >= 10)

        if "one_wrong" in parts:
            # ── one server wrong: the next one says otherwise -> no jump ──
            srv.set(off=0)
            e0 = err(0)
            u0 = last_u[0]
            use_fresh(first={"off": 3600 * 1000})
            check("NTP: one server an hour off, the next one right: no jump", unmoved(e0, 12, 0, u0), (e0, err(0)))
            check("... said so in the log", wait(lambda: W().has("logTimeJumpNotConfirmed", diag()), 10, 0.5))
            # two servers far off, but not the same: no jump
            e0 = err(0)
            u0 = last_u[0]
            use_fresh(first={"off": 3600 * 1000}, second={"off": 7200 * 1000})
            check("NTP: two servers far off but disagreeing (1 h / 2 h): no jump", unmoved(e0, 12, 0, u0), (e0, err(0)))
            check("... said so in the log", wait(lambda: W().has("logOperationFailing", diag(), W().text("logTimeRepliesAgreeingOnJumpStreakName")), 10, 0.5))
            # ... and asks again by itself soon - not after its 6-hour interval (2026-11-21: after two replies
            # disagreed, the next ask waited SYNC_INTERVAL_MS; a needed jump with it)
            n_sent = W().count("logTimePacketSent", c.log_text())
            check("... and asks again by itself within its failed-ask wait (%.0f s), not after %.0f h" % (FAILED_S, T["SYNC_INTERVAL_MS"] / 3600000),
                  wait(lambda: W().count("logTimePacketSent", c.log_text()) > n_sent, FAILED_S + 30, 1))

        if "list_changed" in parts:
            # ── the list changed while a jump waits for its second opinion (2026-11-27, a full run under load:
            #    the first opinion's server was kept as a slot number - the new list's first server, left out) ──
            srv.set(off=0)
            # a clean start: the clock has ASKED this list (its answer, the right time, ends any first opinion still
            # waiting from the part before) - settle() alone returned at once, the clock being right already, and
            # that old "+1 h" was then confirmed by the next list's first server (night runs, 2026-11-29)
            t_c = time.time()
            clean = use_fresh()
            must(lambda: asked_since(clean[0], t_c), FAILED_S + 30, 0.1, "ntp: the clock asked the clean list")
            settle(0, 30, 30)
            a_ips = use_fresh(first={"off": 3600 * 1000}, second={"silent": True})
            t_b = time.time()
            b_asked = wait(lambda: asked_since(a_ips[1], t_b), 30, 0.1)   # the second opinion asked (it stays silent)
            srv.set(off=3600 * 1000)
            new = use_fresh()
            t_new = time.time()
            check("NTP: the list changed while a jump waited for its second opinion: the new list's first server asked",
                  b_asked and wait(lambda: asked_since(new[0], t_new), 20, 0.25), [len(asked_since(ip, t_new)) for ip in new])
            check("... and the jump made (its answer agreed with the first opinion)", settle(3600 * 1000, 30, 30), err(3600 * 1000))
            srv.set(off=0)
            use_fresh()
            settle(0, 30, 30)

        if "bad_replies" in parts:
            # ── replies that must not be used (all servers +5 s, but each reply wrong) ──
            bad = [("its clock not set (LI=3)", {"li": 3}), ("stratum 16", {"stratum": 16}),
                   # (kiss-o'-death RATE / DENY: their own part below - the server then rests)
                   ("mode 3 (a client's)", {"mode": 3}), ("version 7", {"vn": 7}), ("no time in it", {"no_time": True}),
                   ("a wrong origin (not our question)", {"origin": "wrong"}), ("a zero origin", {"origin": "zero"}),
                   ("unsure of its time (dispersion twice the most allowed)", {"disp_ms": 2 * T["MAX_ROOT_DISTANCE_MS"]}),
                   ("from another address", {"from_other": True}),
                   ("late (after the clock gave up)", {"down_ms": REPLY_TIMEOUT + 600}),
                   # Round trips below zero (2026-11-19): the server claims it held the question longer than the trip took.
                   # The simulator's own delay only adds to a trip, so a claim of CLAIM gives a trip of -CLAIM + that delay:
                   # beyond a precise server's tolerance, within the coarsest one's (next part) - the same claim both ways.
                   ("holding time past the trip (a precise server, 1 us steps)", {"claim_held_ms": TOL_MAX - 2 * T["OWN_ROUNDING_MS"], "prec": -20}),
                   # a forged precision (1 s steps) is taken as the coarsest allowed: well past that - refused
                   ("holding time far past the trip (precision forged as 1 s)", {"claim_held_ms": TOL_MAX + 200, "prec": 0})]

            for what, h in bad:
                srv.set(off=5 * STEP, **h)
                srv.how["127.0.0.2"] = {"silent": True}   # the "other address" of from_other (never in a fresh list)
                n_trip = W().count("answerTimeServerImpossibleTravelTime", c.log_text())
                n_marked = W().count("logTimeServerMarkedNotRecommended", c.diag())
                e0, t_e0 = err(0), time.time()
                u0 = last_u[0]
                ips = use_fresh()
                # each failing server marked and the next asked at once - all three within a few replies' waits
                # (and the internet checks for the silent ones)
                all3 = wait(lambda: all(asked_since(ip, t_e0) for ip in ips) and W().count("logTimeServerMarkedNotRecommended", c.diag()) >= n_marked + 3, 60, 0.5)
                check("NTP reply %s: not used" % what, unmoved(e0, 3, time.time() - t_e0, u0), (e0, err(0)))
                check("... each of the three servers asked once, at once after the last one failed, and marked not recommended",
                      all3 and all(len(asked_since(ip, t_e0)) == 1 for ip in ips),
                      ([len(asked_since(ip, t_e0)) for ip in ips], W().count("logTimeServerMarkedNotRecommended", c.diag()) - n_marked))
                if "claim_held_ms" in h:   # refused for its round trip, not by chance for something else
                    check("... refused as an impossible travel time",   # (waited for: the output reaches run.log in pieces - Clock.logged)
                          wait(lambda: W().count("answerTimeServerImpossibleTravelTime", c.log_text()) > n_trip, 30, 0.5))
            # the same claim from servers stating the coarsest steps the clock allows: within their rounding - used
            srv.set(off=2 * STEP, claim_held_ms=TOL_MAX - 2 * T["OWN_ROUNDING_MS"], prec=T["COARSEST_SERVER_PREC"])
            use_fresh()
            check("NTP holding time %d ms past the trip, servers with the coarsest steps (tolerance %d ms): used (a jump)"
                  % (TOL_MAX - 2 * T["OWN_ROUNDING_MS"], TOL_MAX), settle(2 * STEP, 50, 30), err(2 * STEP))
            srv.set(off=0)
            use_fresh()
            settle(0, 50, 30)
            srv.set(off=0, twice=True)
            e0 = err(0)
            u0 = last_u[0]
            use_fresh()
            check("NTP reply sent twice: the clock fine (the second dropped)", unmoved(e0, 5, 0, u0), (e0, err(0)))
            lt = c.log_text()
            check("... the dropped replies said why (live output)", W().has("answerTimeServerReplyNotAnswerToQuestion", lt) and W().has("answerTimeServerClockUnsetStratum", lt)
                  and W().has("answerTimeServerReplyWrongMode", lt) and W().has("logTimePacketDroppedNotFromServerAsked", lt))

        if "travel" in parts:
            # ── travel time: 400 ms each way, the server 100 ms on it -> taken off ──
            way, hold = REPLY_TIMEOUT // 5, REPLY_TIMEOUT // 20   # a long round trip, still well inside the clock's wait
            srv.set(off=0, up_ms=way, hold_ms=hold, down_ms=way)
            use_fresh()
            check("NTP slow network (%.1f s round trip): the time right within 50 ms" % ((2 * way + hold) / 1000),
                  stays(lambda: abs(err(0)) < tol(50, 2 * way), 8, 0.5), err(0))
            srv.set(off=2 * STEP, up_ms=way, hold_ms=hold, down_ms=way)
            use_fresh()
            check("NTP slow network: a jump lands right (travel time off)", settle(2 * STEP, 50, 30, trip=2 * way), err(2 * STEP))
            srv.set(off=0)
            use_fresh()
            settle(0, 30, 30)

        if "midnight" in parts:
            # ── a jump over midnight and back: the date follows ──
            before, before_hm = jget(HOME, "/api/status"), clock_moment()
            # From noon to noon (2026-12-04): a day's jump between one nightfall and the next rightly keeps the
            # Hebrew date - one at 17:08:10, just after that evening's 17:08 tzeit, landed before the next one's.
            now = datetime.datetime.now()   # pc-time-ok: the stand-in time servers run on the PC's time
            noon = int((now.replace(hour=12, minute=0, second=0, microsecond=0) - now).total_seconds() * 1000)
            srv.set(off=noon)
            use_fresh()
            settle(noon, 50, 30)
            hd = [None]

            def steady():   # the clock's dates at noon, once it has worked them out for the new time
                s = jget(HOME, "/api/status")
                same = s["hebrewDate"] == hd[0]
                hd[0] = s["hebrewDate"]
                return s if same else None
            at_noon = wait(steady, 20, 1) or {}
            srv.set(off=noon + 86400 * 1000)
            use_fresh()
            settle(noon + 86400 * 1000, 50, 30)
            tomorrow = (datetime.date.fromisoformat(at_noon.get("date", before["date"])) + datetime.timedelta(days=1)).isoformat()
            after = wait(lambda: (lambda s: s if s["date"] == tomorrow and s["hebrewDate"] != at_noon.get("hebrewDate") else None)(jget(HOME, "/api/status")), 20, 0.5) or {}
            check("NTP +1 day (noon to noon): the date is tomorrow's, the Hebrew date changed",
                  at_noon and after.get("date") == tomorrow and after.get("hebrewDate") != at_noon.get("hebrewDate"),
                  (at_noon.get("date"), at_noon.get("hebrewDate"), after.get("date"), after.get("hebrewDate")))
            srv.set(off=0)
            use_fresh()
            settle(0, 50, 30)
            # today's dates again - or, nightfall / midnight come in the meantime (day_moved_since): the real
            # today's date (this PC's; after nightfall the Hebrew date may rightly be the one the +1 day showed)
            def back_today(s):
                if s["date"] == before["date"] and s["hebrewDate"] == before["hebrewDate"]:
                    return s
                return s if day_moved_since(before_hm) and s["date"] == time.strftime("%Y-%m-%d") else None   # pc-time-ok: the stand-in time servers run on the PC's time
            back = wait(lambda: back_today(jget(HOME, "/api/status")), 20, 0.5) or {}
            check("NTP back a day: today's dates again", bool(back),
                  (before.get("date"), before.get("hebrewDate"), before_hm, back.get("date"), back.get("hebrewDate")))

        if "kod" in parts:
            # ── a kiss-o'-death from the server asked (2026-11-21, the user: "read the reply and act upon it always"):
            # not used, logged; THAT server rests - RATE: the longer of KOD_RATE_WAIT_MS and the kiss's own poll field
            # (2^9 = 512 s here: longer, so taken; RFC 5905 s7.4, the reference implementation), DENY: KOD_DENY_WAIT_MS
            # (RFC 5905: "stop sending packets to that server"; 2026-12-14: days, then one question again, kept across a
            # restart - drill server_waits) - and is marked not recommended; the next asked at once
            rate_s = max(T["KOD_RATE_WAIT_MS"] // 1000, 2 ** 9)
            for code, poll, rest_s in (("RATE", 9, rate_s), ("DENY", 6, None)):
                srv.set(off=0)
                e0, u0, tk = err(0), last_u[0], time.time()
                ips = use_fresh(first={"stratum": 0, "kiss": code, "poll": poll})
                cur = ips[0]
                kissed = wait(lambda: asked_since(cur, tk), 20, 0.25)
                nxt = wait(lambda: asked_since(ips[1], tk), 20, 0.25)
                t1 = time.time()
                for _ in range(4):   # asked again and again meanwhile: the others answer, the kissing one rests
                    sync()
                    time.sleep(5)   # pause-ok: asked again and again meanwhile, on purpose
                check("NTP kiss-o'-death %s from %s: not used, logged" % (code, cur),
                      bool(kissed) and unmoved(e0, 1, time.time() - tk, u0) and W().has("logTimeServerKissOfDeath", diag(), cur, code), (e0, err(0)))
                said = W().has("logTimeServerRestingNotAsked", diag(), cur, rest_s) if rest_s else W().has("logTimeServerDeniedNotAskedAgain", diag(), cur, code, T["KOD_DENY_WAIT_MS"] // 86400000)
                check("... %s %s (logged), not asked during the watch; the next one asked at once"
                      % (cur, "rests %d s (the kiss's own %d s)" % (rest_s, 2 ** poll) if rest_s else "left alone %d days" % (T["KOD_DENY_WAIT_MS"] // 86400000)),
                      said and nxt and nxt[0] - kissed[0] < 5 and not asked_since(cur, t1 + 0.5),
                      (len(asked_since(cur, t1)), nxt[:1], kissed[:1]))
                tr = {x["server"]: x for x in jget(HOME, "/api/status").get("ntpTrouble", [])}
                check("... marked not recommended (/api/status ntpTrouble: %s)" % tr.get(cur, {}).get("why"),
                      cur in tr and W().has("answerTimeServerKissOfDeath", tr[cur]["why"], code) and tr[cur]["goodDays"] == 0, tr)
            # the refused one taken off the list and put back - the page's "remove and re-add to clear": asked again, its
            # refusal not brought back by its name (2026-12-14: a server's waits are kept by name, across restarts)
            api_post("/api/config", {"ntpServers": ips[1:]})
            must(lambda: cur not in [x["server"] for x in jget(HOME, "/api/status").get("ntpTrouble", [])], 20, 0.5,
                 "ntp: the refused server off the list")
            t_back = time.time()
            api_post("/api/config", {"ntpServers": ips})
            check("the refused server taken off the list and put back: asked again (its refusal not kept by its name)",
                  wait(lambda: asked_since(cur, t_back), SAME_MIN_S + 20, 0.25), len(asked_since(cur, t_back)))
            srv.set(off=0)   # the kisses over: the next parts' servers answer

        if "silent" in parts:
            # ── synced, the only server silent (the internet there): checked, marked, asked again after its rest ──
            one = srv.fresh(1)[0]
            tl = time.time()
            api_post("/api/config", {"ntpServers": [one, "", ""]})
            check("NTP synced, the server list changed: the new list asked at once (its address looked up first)",
                  wait(lambda: asked_since(one, tl), 10, 0.25), srv.asked[one][-1:])
            srv.how[one] = {"silent": True}
            n_check = W().count("logTimeServerCheckingInternetBeforeBlaming", c.log_text())
            t0 = time.time()
            sync()   # not before SAME_SERVER_MIN_MS since the list change's question
            must(lambda: len(asked_since(one, t0)) >= 2, 3 * SAME_MIN_S + 30, 0.5, "ntp: the only server asked twice while silent")
            asked = asked_since(one, t0)
            gaps = [b - a for a, b in zip([srv.asked[one][0]] + asked, asked)]
            check("NTP synced, the only server silent: the internet checked first, then the server marked (%s)" % W().text("logTimeReasonNoAnswer"),
                  W().count("logTimeServerCheckingInternetBeforeBlaming", c.log_text()) > n_check and W().has("logTimeServerMarkedNotRecommended", diag(), one, W().text("logTimeReasonNoAnswer")))
            check("... asked again only after %.0f s each time (its rest after a failure; the forced sync waited too)" % SAME_MIN_S,
                  len(asked) >= 2 and all(g >= SAME_MIN_S - 0.5 for g in gaps) and gaps[-1] <= SAME_MIN_S + REPLY_TIMEOUT / 1000 + 15,
                  ["%.1f" % g for g in gaps])
            srv.how[one] = {}

        if "restarted" in parts:
            # ── restarted (unsynced), one server: never asked sooner than SAME_SERVER_MIN_MS; less often while silent ──
            c.stop()
            f = c.fs / "config.json"
            cfg = json.loads(f.read_text(encoding="utf-8"))
            cfg["ntpServers"] = ["127.0.0.1", "", ""]
            f.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            srv.set(off=0, silent=True)
            t0 = time.time()
            n_before = len(srv.asked["127.0.0.1"])
            c.start()   # the servers' port goes with the start (Clock.ntp_port): its first question, seconds on, reaches them
            ntp_in_place(srv)
            # silent with the internet there: a rest of SAME_SERVER_MIN_MS, doubling while it stays silent (RFC 4330 s10 -
            # 2026-11-21: the test clocks' asking every 16 s for hours got the home address rate-limited)
            # counted from the clock's own log (ntp_asks_in_log: its "packet sent" lines, to the millisecond)
            must(lambda: len(ntp_asks_in_log(c, "127.0.0.1")) >= 3, (1 + 2) * SAME_MIN_S + 60, 0.5, "ntp: the restarted clock asked its only silent server three times")
            asked = ntp_asks_in_log(c, "127.0.0.1")
            reached_the_servers(c, srv, "127.0.0.1", n_before, "NTP restarted, the only server silent")   # the first one included (2026-12-22)
            gaps = [b - a for a, b in zip(asked, asked[1:])]
            check("NTP unsynced, the only server silent: asked again, never sooner than %.0f s (RFC 4330 s5)" % SAME_MIN_S,
                  len(asked) >= 3 and all(g >= SAME_MIN_S - 0.5 for g in gaps), ["%.1f" % g for g in gaps])
            check("... and less often while it stays silent - its rest doubling",
                  len(gaps) >= 2 and gaps[1] >= 1.8 * gaps[0] - 2, ["%.1f" % g for g in gaps])
            check("... its rest logged", W().has("logTimeServerRestingNotAsked", diag(), "127.0.0.1"))
            c.stop()   # rests are the running clock's: a restart starts clean for the RATE case
            srv.set(off=0, stratum=0, kiss="RATE")   # before the start: the clock's first question is the one kissed
            n = len(srv.asked["127.0.0.1"])
            c.start()
            ntp_in_place(srv)
            # the kiss given - else "not asked again" below holds for a clock that never asked (2026-11-28 sweep)
            check("NTP the only server: asked after the restart (and kissed RATE)", wait(lambda: len(srv.asked["127.0.0.1"]) > n, 20, 0.25))
            t1 = time.time()
            assert 20 < T["KOD_RATE_WAIT_MS"] / 1000, "the drill watches 20 s of the RATE wait"
            for _ in range(4):
                sync()   # even asked to: the wait holds
                time.sleep(5)   # pause-ok: asked again and again meanwhile, on purpose
            check("NTP the only server: kiss-o'-death RATE - not asked again for its wait", not asked_since("127.0.0.1", t1 + 0.5),
                  len(asked_since("127.0.0.1", t1)))
            # ... and a restart doesn't end it (the user, 2026-12-14: "yes, for one" - every server's wait, ServerWaits.h):
            # kept in its file first (kind 2: the clock has finished), then the restart, then still not asked
            kept = must(lambda: any("127.0.0.1" in k for k in kept_waits(c.fs)), T["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 20, 0.25,
                        "ntp: the RATE wait written to the clock's waits file")
            if kept:
                c.stop()
                c.start()
                ntp_in_place(srv)
                t2 = time.time()
                check("NTP restarted during the RATE wait: the wait kept (logged with its seconds left)", kept_logged(c, "127.0.0.1"))
                check("... the server not asked after the restart either (watched 20 s)",
                      stays(lambda: not asked_since("127.0.0.1", t2), 20, 0.5), len(asked_since("127.0.0.1", t2)))

        if "far_seen" in parts:
            # ── restarted with the saved "latest time seen" FIRST_SYNC_FAR_DAYS + 100 days ahead (wrong): the real time -
            # not 136 years on (the old era rule read it as 2162) - and only once a second reply agrees; the saved time
            # follows. And two servers not recommended in the file, one good day short: the one whose day comes (asked
            # for the second opinion, the last good day 21 h ago) is recommended again; the other stays, as the file says ──
            c.stop()
            # the servers' waits from the parts before (the RATE kiss of "restarted" is kept across a restart): none -
            # this part's order of questions is the one it sets up below
            (c.fs / "server_waits.json").unlink(missing_ok=True)
            far_days = T["FIRST_SYNC_FAR_DAYS"] + 100
            (c.fs / "time_seen.txt").write_text(str(int(time.time() + far_days * 86400)) + chr(10), encoding="utf-8")
            cfg = json.loads(f.read_text(encoding="utf-8"))
            cfg["ntpServers"] = list(FakeTimeServers.IPS)
            f.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            need = T["TROUBLE_GOOD_DAYS"]
            day_ago = int(time.time() - T["TROUBLE_CHECK_MIN_MS"] / 1000 - 3600)
            week_ago = int(time.time() - 8 * 86400)
            (c.fs / "ntp_trouble.json").write_text(json.dumps({"servers": [
                {"name": ip, "why": "a drill's", "since": week_ago, "good": need - 1, "lastGood": day_ago}
                for ip in FakeTimeServers.IPS[1:]]}), encoding="utf-8")
            srv.set(off=0)
            c.start()
            ntp_in_place(srv)
            check("NTP first time %d days before the saved 'latest seen': the real time, set after a second reply agreed" % far_days,
                  wait(lambda: abs(err(0) or 1e9) < tol(30), 90, 0.5) and wait(lambda: W().has("logTimeSyncStep", diag(), W().text("logTimeSyncFirstTimeConfirmed")), 10, 0.5), err(0))
            check("... the saved time follows it", wait(lambda: abs(int(read_clock_text(c.fs / "time_seen.txt").split()[0]) - time.time()) < 3600, 60, 1),
                  read_clock_text(c.fs / "time_seen.txt").strip())
            two, three = FakeTimeServers.IPS[1], FakeTimeServers.IPS[2]
            tr = {x["server"]: x for x in jget(HOME, "/api/status").get("ntpTrouble", [])}
            check("not recommended, %d good days: %s (asked for the second opinion) recommended again, logged; %s still marked (%d of %d)"
                  % (need, two, three, need - 1, need),
                  W().has("logTimeServerRecommendedAgain", diag(), two, need) and two not in tr and tr.get(three, {}).get("goodDays") == need - 1
                  and tr.get(three, {}).get("needDays") == need, tr)
            check("... the file says so too (written on a still screen)",
                  wait(lambda: [s["name"] for s in json.loads(read_clock_text(c.fs / "ntp_trouble.json"))["servers"]] == [three], 30, 1),
                  read_clock_text(c.fs / "ntp_trouble.json"))
    finally:
        srv.close()
        c.stop()

def drill_ntp_replies():
    """The clock's time sync, part 2 of 3 (drill_ntp): replies that must not be used, travel time, a jump over
    midnight and back."""
    drill_ntp(NTP_PARTS["ntp_replies"], "ntp_replies")


def drill_ntp_rests():
    """The clock's time sync, part 3 of 3 (drill_ntp): kiss-o'-death, a silent only server, restarted unsynced,
    a far "latest time seen"."""
    drill_ntp(NTP_PARTS["ntp_rests"], "ntp_rests")


def drill_ntp_outages():
    """Outages that start and end at real-life moments (the user, 2026-11-21): a time server silent while the
    internet works -> the internet checked first, then that server marked not recommended and the next asked at
    once, and from then on asked last; the whole internet gone in the middle of a question -> nobody blamed, the
    internet watched; back at an odd moment between two of its checks -> the time at once."""
    srv = FakeTimeServers()
    c = Clock("ntp_outages", cfg={"ntpServers": list(FakeTimeServers.IPS)}, ntp_port=srv.port)
    try:
        ntp_in_place(srv)
        T = tunables()
        reply_s, same_s = T["REPLY_TIMEOUT_MS"] / 1000, T["SAME_SERVER_MIN_MS"] / 1000
        gap = T["PROBE_MIN_GAP_MS"] / 1000
        srv.set(off=0)
        check("outages: the first time", wait(synced, 90))

        # 1. one server silent, the internet working
        ips = srv.fresh(3)
        srv.how[ips[0]] = {"silent": True}
        n_check, t0 = W().count("logTimeServerCheckingInternetBeforeBlaming", c.log_text()), time.time()
        api_post("/api/config", {"ntpServers": ips})
        nxt = wait(lambda: [t for t in srv.asked[ips[1]] if t >= t0], 30, 0.25)
        first = [t for t in srv.asked[ips[0]] if t >= t0]
        check("a server silent, the internet up: the internet checked first (logged)",
              W().count("logTimeServerCheckingInternetBeforeBlaming", c.log_text()) > n_check and W().has("logTimeServerCheckingInternetBeforeBlaming", c.log_text(), ips[0], W().text("logTimeReasonNoAnswer")))
        check("... then the server marked not recommended, and the next asked at once (%.1f s after the silent one; its wait %.0f s)"
              % ((nxt[0] - first[0]) if nxt and first else -1, reply_s),
              bool(nxt and first) and nxt[0] - first[0] <= reply_s + 10 and W().has("logTimeServerMarkedNotRecommended", c.diag(), ips[0], W().text("logTimeReasonNoAnswer")))
        tr = {x["server"]: x for x in jget(HOME, "/api/status").get("ntpTrouble", [])}
        check("... /api/status lists it (why, since today, 0 of %d good days)" % T["TROUBLE_GOOD_DAYS"],
              ips[0] in tr and tr[ips[0]]["why"] == W().text("logTimeReasonNoAnswer") and abs(tr[ips[0]]["since"] - time.time()) < 120
              and tr[ips[0]]["goodDays"] == 0, tr)
        srv.how[ips[0]] = {}   # answering again - still asked last
        # 2. the next questions go to the recommended ones - the marked one only if none of them may be asked
        t1 = time.time()
        for _ in range(2):
            ntp_sync()
            wait(lambda: len([t for ip in ips[1:] for t in srv.asked[ip] if t >= t1]) >= 2, same_s + 20, 0.5)
        check("... the next questions to the recommended servers, not to the marked one",
              len([t for ip in ips[1:] for t in srv.asked[ip] if t >= t1]) >= 2 and not [t for t in srv.asked[ips[0]] if t >= t1],
              {ip: len([t for t in srv.asked[ip] if t >= t1]) for ip in ips})

        # 3. the whole internet gone while a question is on its way (the answer 1.5 s late, the cut in between)
        srv.set(off=0, up_ms=1500)
        n_marked, n_rest = W().count("logTimeServerMarkedNotRecommended", c.diag()), W().count("logTimeServerRestingNotAsked", c.diag())
        t2 = time.time()
        ntp_sync()
        asked = wait(lambda: [(t, ip) for ip in ips for t in srv.asked[ip] if t >= t2], same_s + 20, 0.05)
        set_world(internet=False)
        cut = time.time()
        server = asked[0][1] if asked else None
        check("internet cut %.2f s after a question to %s left (its answer due 1.5 s after)" % ((cut - asked[0][0]) if asked else -1, server),
              bool(asked) and cut - asked[0][0] < 1.5)
        down = wait(lambda: W().has("logTimeServerNotBlamedInternetDown", c.diag(), server), reply_s + 30, 0.5)
        check("... the question unanswered, the internet checked, found gone: the server not blamed (logged)", down)
        check("... not marked, not rested", W().count("logTimeServerMarkedNotRecommended", c.diag()) == n_marked and W().count("logTimeServerRestingNotAsked", c.diag()) == n_rest)
        # 4. back at an odd moment between two internet checks (each at most every PROBE_MIN_GAP_MS): the time
        # asked at once "as if nothing happened" - from the best server that may be asked
        srv.set(off=0)
        time.sleep(gap * 0.4)
        n_after = {ip: len(srv.asked[ip]) for ip in ips}
        set_world(internet=True)
        tb = time.time()
        firsts = lambda: sorted(srv.asked[ip][n_after[ip]] for ip in ips if len(srv.asked[ip]) > n_after[ip])
        again = wait(firsts, gap + 20, 0.25)
        took = (firsts()[0] - tb) if again else -1
        check("internet back: the time asked at once - %.0f s after (the internet checked at most every %.0f s)" % (took, gap),
              bool(again) and took <= gap + 10, took)
        check("... logged", W().has("logInternetAnswersAgainAskingTimeNow", c.diag()))
        check("... and the clock's time right", wait(lambda: synced() and abs(jget(HOME, "/api/status")["utcTime"] - time.time()) < 2, 20, 0.5))
    finally:
        set_world(internet=True)
        srv.close()
        c.stop()


def drill_ntp_first_question():
    """The drills' own time servers are in place before the clock's FIRST question, at every start (2026-12-22): the clock's
    first question goes out 5-8 s after a start, and a port told to the running simulator (/ntp-port, the old way) could
    arrive after it - the question went to nothing (loop 3 pass 2). The port goes to the clock WITH its start now
    (Clock(ntp_port=...), JC_NTP_LOCAL_PORT). Judged by the clock's own marker: every question its log says it sent
    reached the stand-in server - the first one included - after each kind of start: the drill's (stop, start) and the
    clock's own (a power cut: the same supervisor starts it again, its environment carries the port). Fails with the
    port left out of the start (shown when this was written: 6 of 6 checks failed - the simulator's port 0, the first
    question 1 sent / 0 received)."""
    srv = FakeTimeServers()
    c = Clock("ntp_first_question", cfg={"ntpServers": ["127.0.0.1", "", ""]}, ntp_port=srv.port)
    try:
        srv.set(off=0)
        ntp_in_place(srv)
        reached_the_servers(c, srv, "127.0.0.1", 0, "the clock's first start")
        # the clock's own restart: a power cut (no RTC memory, no time - it asks again)
        before, n0 = len(srv.asked["127.0.0.1"]), starts(c)
        ctl("/power-cut")
        if not follow_restart(lambda: starts(c), up, n0, "ntp_first_question: the power cut", log):
            check("ntp_first_question: the clock back after the power cut - not reached within 240 s", False)
            return
        ntp_in_place(srv, "after the power cut: the servers")
        reached_the_servers(c, srv, "127.0.0.1", before, "after the clock's own restart (power cut)")
        # the drill's restart: stopped and started again (its settings and flash as they were)
        c.stop()
        before = len(srv.asked["127.0.0.1"])
        c.start()
        ntp_in_place(srv, "after stop and start: the servers")
        reached_the_servers(c, srv, "127.0.0.1", before, "after the drill's stop and start")
    finally:
        srv.close()
        c.stop()


def drill_names_down():
    """No name service (DNS) answering - the network's own nor the clock's backups (2026-12-18) - the internet up
    (the user, 2026-12-14: "I would like the clock to check
    and verify where the problem is"): powered on so, its time servers known by name - checked (ping, then well-known
    names), no server blamed, the time from the address a server last gave good time at (remembered across the power
    cut); that address gone silent: forgotten, not blamed; names back: the time by name again."""
    from name_stand_in import test_name
    srv = FakeTimeServers()
    ips = srv.fresh(3)
    names = [test_name(ip) for ip in ips]
    c = Clock("names_down", cfg={"ntpServers": names, "ntpServerCount": 3}, ntp_port=srv.port)

    def remembered():
        try:
            kept = json.loads(read_clock_text(c.fs / "ntp_trouble.json")).get("addresses", [])
        except (OSError, ValueError):
            return {}
        return {a["name"]: a["ip"] for a in kept if a.get("name") in names}

    def marked():
        return [x["server"] for x in jget(HOME, "/api/status").get("ntpTrouble", []) if x["server"] in names]

    try:
        ntp_in_place(srv)
        T = tunables()
        srv.set(off=0)
        must(synced, 90, 1.0, "names_down: the first time, from servers known by name")
        got = must(remembered, T["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 20, 0.5,
                   "names_down: the address that gave the time remembered in the clock's file")
        if not got:
            return
        before = internet_checks(c)   # the clock's own first ask of the feed is answered by the run's stand-in: no check follows
        check("names working: no internet check started yet (none asked for)", not before, before)
        check("the address that gave the time remembered: the one its name gave", all(ips[names.index(n)] == a for n, a in got.items()), got)
        name, ip = next(iter(got.items()))

        # powered on with no name service answering: the network's own nor the clock's backups (2026-12-18)
        set_world(blocked=["dns", "outside_dns"])
        n0 = starts(c)
        ctl("/power-cut")
        if not follow_restart(lambda: starts(c), up, n0, "names_down: the power cut", log):
            check("names_down: the clock back after the power cut - not reached within 240 s", False)
            return
        ntp_in_place(srv)   # the supervisor's environment carries the port into the restarted clock (its power cut): true before its first question
        check("names down at the start: checked - the name service, not the servers (logged)",
              wait(lambda: W().has("logTimeServerNotBlamedNameServiceDown", c.diag_this_start()), T["NAME_CHECK_WAIT_MS"] / 1000 + 90, 1))
        check("... that check says who asked: a time server (or its name)",
              wait(lambda: checks_of(c, "logInternetCheckAskerTimeServer", "logInternetCheckAskerTimeServerName") > 0, 30, 1), internet_checks(c))
        check("... the remembered address used (%s at %s)" % (name, ip),
              wait(lambda: W().has("logTimeServerUsingRememberedAddress", c.diag_this_start(), name, ip), 30, 1))
        check("... the time from it", wait(synced, 60, 1))
        check("... no server marked not recommended", not marked(), marked())

        # the remembered address silent (the internet there): forgotten - not blamed
        srv.how[ips[names.index(name)]] = {"silent": True}
        ntp_sync()   # asked as soon as it may be (its minute after the start's question)
        check("the remembered address silent, the internet there: forgotten (logged)",
              wait(lambda: W().has("logTimeServerRememberedAddressSilent", c.diag(), name, ip),
                   (T["SAME_SERVER_MIN_MS"] + T["REPLY_TIMEOUT_MS"]) / 1000 + 60, 1))
        check("... not marked not recommended", not marked(), marked())
        check("... gone from the clock's file", wait(lambda: name not in remembered(), T["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 20, 0.5),
              remembered())
        others = [n for n in got if n != name]
        if not others:   # no other address to use: the clock says it waits for names
            check("... no other remembered address: waiting for the names (logged)",
                  wait(lambda: W().has("logTimeNoRememberedAddressWaitingForNames", c.diag()), 60, 1))

        # names back: looked up again, the time by name
        srv.how[ips[names.index(name)]] = {}
        n_res = W().count("logNameResolvedToAddress", c.log_text())
        t_back = time.time()
        set_world(blocked=[])
        # the question that waited for names goes by itself once the clock finds them working (its check while names
        # are down, at most every PROBE_MIN_GAP_MS) - no "ask now" from the drill (2026-12-14: a synced clock waited
        # for its next regular question, 5.5 h)
        check("names back: the time asked at once by itself (logged)",
              wait(lambda: W().has("logNamesWorkAgainAskingTimeNow", c.diag()), T["PROBE_MIN_GAP_MS"] / 1000 + T["NAME_CHECK_WAIT_MS"] / 1000 + 30, 1))
        check("... the server's name looked up again, and asked at its address",
              wait(lambda: W().count("logNameResolvedToAddress", c.log_text()) > n_res
                   and any(t >= t_back for ip_ in ips for t in srv.asked[ip_]), 30, 0.5))
        check("... no server marked not recommended all along", not marked(), marked())
        # names down also breaks the calendar's and the place lookups' downloads (by name) - theirs are the drill's too
        no_other_internet_checks(c, "names_down", "logInternetCheckAskerTimeServer", "logInternetCheckAskerTimeServerName",
                                 "logInternetCheckAskerEarlierCheck", "logInternetCheckAskerCalendarDownload", "logInternetCheckAskerPlaceLookup")
    finally:
        set_world(blocked=[])
        srv.close()
        c.stop()


def drill_ping_blocked():
    """A network that answers no ping (some filter it): the internet check tries ping first, then the web check - which
    answers: said once ("this network answers no ping"), the web check used there from then on; a time server silent
    there is still judged right (the internet there: that server marked); the internet then really gone: nobody
    blamed; back: the time asked at once."""
    srv = FakeTimeServers()
    c = Clock("ping_blocked", cfg={"ntpServers": list(FakeTimeServers.IPS)}, ntp_port=srv.port)
    try:
        ntp_in_place(srv)
        T = tunables()
        reply_s, same_s = T["REPLY_TIMEOUT_MS"] / 1000, T["SAME_SERVER_MIN_MS"] / 1000
        srv.set(off=0)
        must(synced, 90, 1.0, "ping_blocked: the clock synced at its start")
        before = internet_checks(c)   # the clock's own first ask of the feed is answered by the run's stand-in: no check follows
        check("internet working: no internet check started yet (none asked for)", not before, before)
        set_world(blocked=["ping"])
        ips = srv.fresh(3)
        srv.how[ips[0]] = {"silent": True}
        api_post("/api/config", {"ntpServers": ips})
        check("ping blocked, a server silent: no ping answer, the web check did - 'this network answers no ping' (logged)",
              wait(lambda: W().has("logInternetCheckPingBlockedHere", c.diag()), reply_s + T["PING_WAIT_MS"] / 1000 + 60, 1))
        check("... the internet there: the silent server marked not recommended",
              wait(lambda: W().has("logTimeServerMarkedNotRecommended", c.diag(), ips[0]), 30, 1))
        check("... the next server asked, the time kept", wait(lambda: srv.asked[ips[1]], 30, 0.5) and synced())
        check("... the check says who asked: the silent time server", checks_of(c, "logInternetCheckAskerTimeServer") > 0, internet_checks(c))

        # the internet really gone (ping still blocked): the web check finds it - nobody blamed
        n_blocked = W().count("logInternetCheckPingBlockedHere", c.diag())
        n_down = W().count("logTimeServerNotBlamedInternetDown", c.diag())
        set_world(internet=False, blocked=["ping"])
        ntp_sync()   # to whichever server may be asked (one asked within the minute waits - the next one goes)
        check("the internet gone too: the server asked not blamed (logged)",
              wait(lambda: W().count("logTimeServerNotBlamedInternetDown", c.diag()) > n_down, same_s + reply_s + 60, 1))
        check("... 'answers no ping' said only once", W().count("logInternetCheckPingBlockedHere", c.diag()) == n_blocked)
        set_world(internet=True, blocked=["ping"])
        check("internet back: the time asked at once (logged)",
              wait(lambda: W().has("logInternetAnswersAgainAskingTimeNow", c.diag()), T["PROBE_MIN_GAP_MS"] / 1000 + 30, 1))
        check("... only the silent server marked", [x["server"] for x in jget(HOME, "/api/status").get("ntpTrouble", [])] == [ips[0]],
              jget(HOME, "/api/status").get("ntpTrouble"))
        # the internet gone also breaks the calendar's, the place's and the feed's requests - theirs are the drill's too
        no_other_internet_checks(c, "ping_blocked", "logInternetCheckAskerTimeServer", "logInternetCheckAskerEarlierCheck",
                                 "logInternetCheckAskerCalendarDownload", "logInternetCheckAskerPlaceLookup", "logInternetCheckAskerUpdateFeed")
    finally:
        set_world(blocked=[])
        srv.close()
        c.stop()


def drill_country_pool():
    """NTP pool substitution by country code (NTPManager.cpp s_countryPool, 2026-11-21):
    pool.ntp.org -> cc.pool.ntp.org when a network's place has a country code.
    Two cases: (1) the common restart - last-used place unchanged, pool must still be set;
    (2) a network switch to a place with a different country code."""

    base_cfg = json.loads((ROOT / "Data" / "config.json").read_text(encoding="utf-8"))
    places = [dict(p) for p in base_cfg.get("places", [{}, {}, {}])]
    # Inject country codes: slot 0 = "il", slot 1 = "de" so the switch is visible in the log.
    # Places' city/lat/timezone stay as-is so the test works with any real config.
    cc_by_slot = ["il", "de", ""]
    for i, cc in enumerate(cc_by_slot):
        if i < len(places):
            places[i]["countryCode"] = cc

    # Case 1: start with the country code already in the saved config.
    # Covers the common restart: the saved location matches the joined network's place
    # (activate() used to return early without calling setCountryPool - 2026-11-21 fix).
    c = Clock("country_pool", cfg={"places": places})
    try:
        must(synced, 90, 1.0, "country_pool: the clock synced at its start")
        log0 = c.log_text()

        # Which network is it on? -> which slot -> which country code was set.
        here = state_reading().get("ssid")
        ssids = [base_cfg.get("wifiSSID", ""), base_cfg.get("wifiSSID2", ""), base_cfg.get("wifiSSID3", "")]
        here_idx = ssids.index(here) if here in ssids else 0
        here_cc = cc_by_slot[here_idx]

        check("country pool set on startup even when saved location matches (%s.pool.ntp.org)" % here_cc,
              bool(here_cc) and W().has("logTimeCountryPoolSet", log0, here_cc))
        check("NTP synced with country pool on startup", synced())

        # Case 2: switch to the other network; the different country code must update the pool.
        other_idx = 1 - here_idx   # toggle between slot 0 and slot 1
        other_ssid = ssids[other_idx]
        other_cc = cc_by_slot[other_idx]

        if other_ssid:
            w = default_world()
            for n in w["networks"]:
                n["up"] = n["ssid"] == other_ssid
            ctl("/world", json.dumps(w).encode())
            must(lambda: state().get("ssid") == other_ssid and state().get("sta"), 120, 1.0, "country_pool: the clock moved to the other network")
            changed = wait(lambda: W().has("logTimeCountryPoolSet", c.log_text(), other_cc), 60)
            check("network switch: country pool updated (%s.pool.ntp.org)" % other_cc, changed)
            check("NTP still syncing on switched pool", wait(synced, 90))
        else:
            # a skipped case is not a passed one (2026-11-28 sweep): the drill's own settings must have two networks
            check("network switch: a second network in the drill's settings to switch to", False, ssids)
    finally:
        c.stop()


def drill_ip_api_hold():
    """ip-api.com answers with its quota used up (X-Rl: 0, X-Ttl: 30 s): the clock
    waits before retrying - no hammering during the hold."""
    c = Clock("ip_api_hold")
    try:
        must(synced, 90, 1.0, "ip_api_hold: the clock synced at its start")
        set_world(blocked=["ratelimit:ip-api.com"])
        http(HOME, "/api/location/detect")  # trigger a geo lookup; the quota reply holds ip-api.com
        held = wait(lambda: W().has("logServiceAsksClockToWait", c.diag(), "ip-api.com"), 30, 1)
        check("ip-api quota used up: hold set (svcWait logged for ip-api.com)", held, c.diag()[-500:])
        n0 = W().count("logServiceAsksClockToWait", c.diag())   # 1 ratelimit response; none during the hold
        n_looked = W().count("logPlaceLookedUpForNetwork", c.diag())
        # hold: X-Ttl 30 s -> 31 s (Calendar.cpp: X-Ttl + 1) plus the clock's margin (NetHealth::waitUntilMs());
        # the failed lookup is asked again after the clock's own LOOKUP_RETRY_MS (never a copy of either here)
        t = tunables()
        hold_s = 31 + max(t["WAIT_MARGIN_MIN_MS"] / 1000, 31 * t["WAIT_MARGIN_PERCENT"] / 100)
        # the service STILL refusing during the hold: an ask then would be answered with another quota reply - so none
        # may come (2026-12-13: the refusal was lifted at once, and an ask during the hold simply succeeded - the drill
        # could not see a clock that ignored the hold). Watched for the hold, less the poll that saw its start.
        check("... no ask during the hold (the service still refusing, watched %.0f s)" % (hold_s - 3),
              stays(lambda: W().count("logServiceAsksClockToWait", c.diag()) == n0
                    and W().count("logPlaceLookedUpForNetwork", c.diag()) == n_looked, hold_s - 3, 0.5),
              W().count("logServiceAsksClockToWait", c.diag()) - n0)
        set_world(blocked=[])
        success = wait(lambda: W().count("logPlaceLookedUpForNetwork", c.diag()) > n_looked, max(t["LOOKUP_RETRY_MS"] / 1000, hold_s) + 90, 2)
        check("ip-api hold expired: geo retry succeeds after the hold", success)

        # A restart in the middle of a hold doesn't end it (the user, 2026-12-14 - every server's wait kept, ServerWaits.h)
        set_world(blocked=["ratelimit:ip-api.com"])
        n_wait = W().count("logServiceAsksClockToWait", c.diag())
        http(HOME, "/api/location/detect")
        check("ip-api quota used up again: held", wait(lambda: W().count("logServiceAsksClockToWait", c.diag()) > n_wait, 30, 1))
        t_held = time.time()
        kept = must(lambda: any("ip-api.com" in k for k in kept_waits(c.fs)), t["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 20, 0.25,
                    "ip_api_hold: the hold written to the clock's waits file")
        if kept:
            n0 = starts(c)
            ctl("/reset")
            if not follow_restart(lambda: starts(c), up, n0, "ip_api_hold: the reset", log):
                check("ip_api_hold: the clock back after the reset - not reached within 240 s", False)
            check("restarted during the hold: the hold kept (logged with its seconds left)", kept_logged(c, "ip-api.com"))
            left = hold_s - (time.time() - t_held)
            n1 = W().count("logServiceAsksClockToWait", c.diag())
            http(HOME, "/api/location/detect")   # asked for during the rest of the hold: not asked of the service
            check("... a lookup asked for during the rest of the hold: no ask of the service (watched %.0f s)" % (left - 3),
                  left > 6 and stays(lambda: W().count("logServiceAsksClockToWait", c.diag()) == n1, left - 3, 0.5),
                  (left, W().count("logServiceAsksClockToWait", c.diag()) - n1))
        set_world(blocked=[])
    finally:
        set_world(blocked=[])
        c.stop()


DRILLS = {f.__name__[6:]: f for f in [drill_boot_ntp, drill_rtc_memory, drill_boot_line, drill_wifi_failover, drill_wifi_all_down,
                                       drill_setup_then_back, drill_wrong_password, drill_no_internet, drill_internet_outage, drill_settings_power_cut, drill_light,
                                       drill_update_bad_files, drill_update_power_cut_in_trial, drill_update_trial_fail, drill_update_failed_notice,
                                       drill_pictures_fill, drill_uploads_at_once, drill_updates_at_once, drill_bin_read_slowly, drill_event_saves, drill_reset_during_saves, drill_settings_saves, drill_reset_during_settings, drill_restore_during_settings, drill_update_page_being_sent, drill_events_many, drill_complaint_repro, drill_frozen_excel,
                                       drill_settings_roundtrip, drill_day_change, drill_place_follows_network,
                                       drill_log_rotation, drill_health_record, drill_corrupt_files, drill_roaming, drill_setup_portal_save,
                                       drill_offline_scroll, drill_ntp_blocked_at_start, drill_ntp_next_server, drill_hebcal_down_at_start,
                                       drill_calendar_runs_out, drill_calendar_late, drill_power_cut_router_down, drill_ap_own_password, drill_ntp, drill_ntp_replies, drill_ntp_rests, drill_ntp_outages, drill_ntp_first_question, drill_names_down, drill_ping_blocked,
                                       drill_service_garbage, drill_flash_full, drill_mount, drill_no_address,
                                       drill_low_memory, drill_weak_signal, drill_country_pool,
                                       drill_ip_api_hold]}


def last_durations():
    """Each drill's seconds in the newest earlier run that ran it (durations.json) - to start the long ones first.
    Per drill, not the newest file whole (2026-12-03: a run of a few drills beside the full one - the real-timer
    tests - would have left every other drill without a length)."""
    found = {}
    for d in sorted(OUT.parent.glob("*/durations.json"), reverse=True)[:30]:
        try:
            for n, s in json.loads(d.read_text(encoding="utf-8")).items():
                found.setdefault(n, s)
        except ValueError:
            pass
    return found


def run_side_by_side(names, jobs, a):
    """Each drill as its own process with its own clock on its own ports, `jobs` at a time,
    the longest first; their lines merged into this run's summary in the drills' order."""
    import re
    took = last_durations()
    # longest first (the run's length), each time with other neighbours: the last run's time
    # +-40 % at random (the run's seed, 2026-11-20) - drills meant to be independent, tested so
    rnd = test_random("resilience order")
    todo = sorted(names, key=lambda n: -took.get(n, 60) * rnd.uniform(0.6, 1.4))
    log("start order: %s" % " ".join(todo))
    logs = OUT / "_logs"
    logs.mkdir(exist_ok=True)
    free, running, done = list(range(jobs)), {}, {}
    log("== %d drills, %d at a time ==" % (len(names), jobs))
    while todo or running:
        while todo and free:
            n, slot = todo.pop(0), free.pop(0)
            cmd = [sys.executable, str(Path(__file__).resolve()), "--only", n, "--port-offset", str(a.port_offset + SLOT_PORTS * slot),
                   "--staged", str(STAGED), "--out", str(OUT)] + (["--exe", a.exe] if a.exe else []) + (["--package", a.package] if a.package else [])
            out = open(logs / (n + ".out"), "wb")
            running[n] = (subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT), slot, time.time(), out)
        time.sleep(1)   # pause-ok: the runner's poll of its drills
        for n, (p, slot, t0, out) in list(running.items()):
            if p.poll() is None:
                continue
            out.close()
            del running[n]
            free.append(slot)
            done[n] = time.time() - t0
            f = logs / (n + ".txt")
            lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
            if not any(re.match(r"\d\d:\d\d:\d\d (PASS|FAIL) ", l) for l in lines):
                lines.append(time.strftime("%H:%M:%S ") + "FAIL %s: drill ran (exit %s, see %s)" % (n, p.returncode, logs / (n + ".out")))
            elif p.returncode and not any(re.match(r"\d\d:\d\d:\d\d FAIL ", l) for l in lines):
                # 2026-11-28 sweep: a drill crashing after some PASS lines counted as passed
                lines.append(time.strftime("%H:%M:%S ") + "FAIL %s: drill ended well (exit %s, see %s)" % (n, p.returncode, logs / (n + ".out")))
            print("\n".join(lines), flush=True)
            for l in lines:
                m = re.match(r"\d\d:\d\d:\d\d (PASS|FAIL) (.*)", l)
                if m:
                    results.append((m.group(2), m.group(1) == "PASS", ""))
            log("   %s: %.0f s" % (n, done[n]))
    (OUT / "durations.json").write_text(json.dumps({n: round(s) for n, s in done.items()}, indent=1), encoding="utf-8")
    with open(OUT / "summary.txt", "a", encoding="utf-8") as f:   # each drill's lines together, in the drills' order
        for n in names:
            p = logs / (n + ".txt")
            f.write(p.read_text(encoding="utf-8") if p.exists() else "== %s == no lines\n" % n)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ensure_relay()   # the test clocks' own time server (run alone; under run_all_tests: its)
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--exe", help="another build (e.g. C:/pio3/jc_clean/sim/versions/<version>/jcclock.exe) - before/after a fix")
    ap.add_argument("--package", help="the update package of this build (default: the newest in C:/pio3/jc_clean/dist - may be an older one)")
    ap.add_argument("--port-offset", type=int, default=0, help="shifts the drills' ports (sim_ports.py) - beside another run")
    ap.add_argument("--jobs", type=int, default=1, help="drills side by side, each with its own clock and ports")
    ap.add_argument("--staged", help=argparse.SUPPRESS)   # set by --jobs for its drill processes
    ap.add_argument("--out", help=argparse.SUPPRESS)
    a = ap.parse_args()
    global HOME, AP, CTL, OUT, SUMMARY, STAGED
    if a.port_offset:
        HOME, AP, CTL = urls("resilience", a.port_offset)
    if a.package:
        global PACKAGE
        PACKAGE = a.package
    if a.exe:
        global EXE
        EXE = Path(a.exe)
        Clock.__init__.__defaults__ = (EXE,) + Clock.__init__.__defaults__[1:]   # only exe: (EXE, None) moved the
        # other defaults onto priority/real_ntp and left world/cfg required - every Clock(name) failed (2026-11-30)
    if a.list:
        print("\n".join(DRILLS))
        return
    unknown = [n for n in a.only or [] if n not in DRILLS]
    if unknown:
        sys.exit("no such drill: %s (--list)" % ", ".join(unknown))
    names = [n for n in DRILLS if not a.only or n in a.only]
    # JC_NO_EXTREME (run_all_tests --no-extreme): leave out the drills mainly about cases the family's clock won't
    # meet - PSRAM all but full, a 300-event / 744 KB import (the user, 2026-11-30: "not likely to ever happen,
    # ignore them for now"). Named alone (--only) they still run.
    if os.environ.get("JC_NO_EXTREME") and not a.only:
        names = [n for n in names if n not in EXTREME_DRILLS]
    if a.out:   # one drill of a --jobs run
        OUT, STAGED, SUMMARY = Path(a.out), Path(a.staged), Path(a.out) / "_logs" / (names[0] + ".txt")
    else:
        OUT.mkdir(parents=True, exist_ok=True)
        sys.path.insert(0, str(ROOT / "utils"))
        import web_files
        STAGED = OUT / "_staged"
        web_files.stage(ROOT / "Data", STAGED)
    if a.jobs > 1 and len(names) > 1:
        run_side_by_side(names, a.jobs, a)
        bad = [r for r in results if not r[1]]
        log("== %d checks, %d failed ==" % (len(results), len(bad)))
        sys.exit(1 if bad else 0)
    for name, fn in DRILLS.items():
        if a.only and name not in a.only:
            continue
        log("== %s ==" % name)
        try:
            fn()   # each drill stops its own clock (Clock.stop) - other simulators keep running
        except DrillStopped as e:
            log("   %s: the steps after \"%s\" skipped - they need it" % (name, e))   # its FAIL line is already there
        except Exception as e:
            check(name + ": drill ran", False, "%s: %s" % (type(e).__name__, e))
        time.sleep(1)   # pause-ok: the runner, between drills
    bad = [r for r in results if not r[1]]
    restart_report(log)   # this process's slow restarts (a --jobs parent runs no clock itself)
    log("== %d checks, %d failed ==" % (len(results), len(bad)))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
