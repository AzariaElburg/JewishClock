"""
Every control of the clock's web pages, used in a browser the way a person
would, each result checked on the clock itself - not just "the click didn't
fail" (2026-11-07: the debug time's Hebrew Apply failed at the parents' and no
test had ever pressed it).

    C:/pio3/jc_clean/venv/Scripts/python sim/web_ui.py [--only SECTION[.PART],...] [--keep] [--show] [--port-offset N]
    (a part runs with the parts it needs - class Parts; --list shows them)
    C:/pio3/jc_clean/venv/Scripts/python sim/web_ui.py --list

Runs its own simulated clock (sim/build/jcclock.exe - build it first: sim/build_clock.py),
fresh from Data/ each run, on 127.0.0.1:8060 (its own Wi-Fi 8061, control 8069):
the tests factory-reset it, change its Wi-Fi, fill its bin - never the dev or
family simulators. Browser: Edge via Playwright.

COVERAGE is measured, not declared: a script in the page records every control
that is ever on screen - form fields (each option of a select, both states of
a switch), links, anything with a click handler, anything the mouse shows as
clickable or draggable (delegated ones: icon choices, drag handles, list rows) -
and every one a real click / typing / choice reached. A control seen but never
used fails the run ("UNCOVERED"). A new button needs a test, or the run fails.
KNOWN_UNTESTABLE lists the few that can't be driven here, each with its reason.

Results: C:/pio3/jc_clean/sim/web_ui/<time>/summary.txt (+ a screenshot per failure).
"""
import base64
import datetime
import collections
import json
import math
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "utils"))
import web_files  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "utils"))
from local_dirs import SIM_EXE, CLOCK_EXE, SIM_BUILD, SIM_VERSIONS  # noqa: E402 - never a copy of these paths
EXE = CLOCK_EXE
OUT = Path("C:/pio3/jc_clean/sim/web_ui") / (time.strftime("%Y%m%d_%H%M%S") + "_%d" % os.getpid())   # + the process: two started in one second shared a folder (2026-11-30, as resilience.py 2026-11-11)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from sim_ports import NO_MAIL, no_real_feed, older_version_flash, ports, stop_server, test_feed, urls  # noqa: E402
from time_relay import ensure_relay  # noqa: E402 - the test clocks' time server
from restart_watch import follow_restart, report as restart_report  # noqa: E402 - every wait for a restart
from clock_facts import ClockWords, build_words, fill_flash, flash_full_before_its_write, kept_waits, read_clock_bytes, read_clock_text, screen_text, test_random, whole_log  # noqa: E402 - the clock's words: asked (Texts.h)
PORT_HOME, PORT_AP, PORT_CTL = ports("web_ui")   # sim_ports.py
HOME, AP, CTL = ("http://127.0.0.1:%d" % p for p in (PORT_HOME, PORT_AP, PORT_CTL))
FILES = ROOT / "sim" / "ui_files"   # test inputs (pictures, a video, Excel files)

results = []
PORT_OFF = [0]    # --port-offset (from_family's clock moves with it)
FROM = [(ROOT / "sim" / "family_version.txt").read_text(encoding="utf-8").strip()]   # --from: the family's version
PACKAGE = [None]  # --package: what from_family installs (default: made from the current build)
REAL_FEED = [False]   # --real-feed: family_night asks GitHub itself - each version the feed built into it


# ── plumbing ──────────────────────────────────────────────────────────────────
def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    with open(OUT / "summary.txt", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def check(name, ok, detail=""):
    results.append((CURRENT[0], name, bool(ok), str(detail)))
    log("%s [%s] %s %s" % ("PASS" if ok else "FAIL", CURRENT[0], name, str(detail)[:300]))
    if not ok and PAGE[0] is not None:
        try:
            PAGE[0].screenshot(path=str(OUT / ("fail_%03d.png" % len(results))))
        except Exception:
            pass
    return ok


CURRENT = ["-"]
PAGE = [None]


def http(base, path, data=None, form=None, timeout=20, raw=False):
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
    req = urllib.request.Request(base + path, data=data)
    if form is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body, code = r.read(), r.status
    except urllib.error.HTTPError as e:
        body, code = e.read(), e.code
    return (code, body) if raw else body


def jget(path, base=None):
    return json.loads(http(base or HOME, path))


def longer_than(limit_bytes, unit="שלום"):
    """A text just past one of the clock's limits (bytes of UTF-8) - made from the clock's number, never a length
    typed here: the numbers pass moves the limits (2026-12-05: 40-byte separators, 43-letter names and a 149-byte
    event name, written against limits of 15, 32 and 127, stop being too long once a limit moves up)."""
    return unit * (limit_bytes // len(unit.encode()) + 2)


def api_post(path, obj, base=None):
    """As the page's apiSend(): a 503 with Retry-After (a new clock name while its Wi-Fi scan runs -
    WiFiManager::nameProblem()) is asked again then, a few times, as the page does (saveWifi()).
    An events import names the version that made its file, as the page does (a file this clock exported:
    its own) - one naming none is refused since 2.2.2 (VersionRule.h)."""
    if path == "/api/events/import":
        path += "?madeBy=" + urllib.parse.quote(jget("/api/status", base)["firmware"])
    data = urllib.parse.urlencode({"body": json.dumps(obj, ensure_ascii=False)}).encode()
    for tries in range(16):
        req = urllib.request.Request((base or HOME) + path, data=data)
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            body, again = e.read(), e.headers.get("Retry-After") if e.code == 503 else None
            if not again or tries == 15:
                return e.code, body
            time.sleep(int(again))


def cfg():
    return jget("/api/config")


def status():
    return jget("/api/status")


def problems_now():
    """Settings' problems as the clock gives them to the page (/api/status "problems", Problems.h): which -> its
    record (text, count, first, last, reasons, seen, putRight, tag)."""
    return {p["which"]: p for p in status().get("problems") or []}


def clock_problems():
    """Settings' problems now: which -> its latest reason (the "which" of data-problem / "OK, seen"). Each section
    must leave none of its own, and each check that makes one first finds it not listed (the user, 2026-12-06: a
    check must never take another's problem for its own)."""
    return {w: p.get("text", "") for w, p in problems_now().items()}


def not_listed_yet(which):
    """Before a check makes problem `which` happen: it isn't listed yet - what shows after is this check's own."""
    now = clock_problems()
    return check("'%s' not listed in Settings before this check makes it happen" % which, which not in now, now.get(which, ""))


def clock_snapshot():
    """The clock's settings and events, to see what a section left changed (2026-11-16). Events by
    what they are, not their id (an import gives new ids); read once the clock answers (a section
    may end with a restart)."""
    # A few tries: a section ending with a restore restarts the clock - the first read can meet the
    # restart itself (2026-11-28: "Remote end closed connection" after setup_and_restore, every run)
    err = ""
    for _ in range(3):
        wait(lambda: status().get("synced"), 60, 1)
        try:
            evs = {}
            for e in jget("/api/events/list"):
                evs.setdefault(ev_key(e), []).append(e.get("name"))
            # The Wi-Fi passwords as they are (Settings shows them as "********" - a changed one looks the
            # same): the simulator's /secrets (sim/sim_secrets.inc - the private project's simulator only;
            # the public one answers 404 = none compared); put_back() types a changed one in again
            secrets = {k: v for k, v in json.loads(ctl("/secrets") or b"{}").items() if k.startswith("wifiPassword")}
            return {"config": cfg(), "events": evs, "secrets": secrets}
        except Exception as e:
            err = str(e)
            time.sleep(3)   # pause-ok: a read that met the clock restarting, tried again
    return {"error": err}


# Settings the clock changes by itself (learned light, last network, places), not a section's leftovers
SNAPSHOT_SELF = {"wifiLastNetwork", "learnedLight", "textNotes", "roomLightPct"}   # roomLightPct: Learn room light moves it


def settings_changed(c0, c1):
    """What differs between two readings of the settings - (key, before, after) - but what the clock changes by itself
    (SNAPSHOT_SELF): every "nothing changed" check (2026-12-10: limits' "refused, nothing changed" failed on the
    room light the clock learned in its first minute after a start)."""
    return [(k, c0.get(k), c1.get(k)) for k in sorted(set(c0) | set(c1)) if k not in SNAPSHOT_SELF and c0.get(k) != c1.get(k)]


def ev_key(e):
    return json.dumps({k: v for k, v in e.items() if k != "id"}, ensure_ascii=False, sort_keys=True)


def restart_clock(ui, writes_can_wait=True):
    """The reset button (the simulator's /reset): True once the clock is back, synced, and the page
    shows Settings again. writes_can_wait=False: a step that restarts on purpose while a write can't happen (the
    flash full) - pressed at once."""
    # 2026-12-16: the reset button is a hard reset - a write the clock still holds for a still screen (Problems,
    # settings...) is lost by it, and the old state came back after the restart. Wait for the clock's own sign that
    # nothing waits (/api/status writesWaiting; written within FLASH_WRITE_MAX_WAIT_MS even without a still screen -
    # still waiting after it = a failed check). An older clock without the field: no wait.
    waiting = lambda: (jget("/api/status") or {}).get("writesWaiting")
    if writes_can_wait and waiting() is not None:
        T = jget("/api/tunables")
        # + the health record's retry gap (2026-12-21, loop 2 pass 2): a write the full flash refused rests that long before
        # its next try (HealthRecord.cpp) and counts as waiting meanwhile - the flash filled on purpose by the section before
        limit_s = T["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 10 + T.get("HEALTH_WRITE_RETRY_FIRST_MS", 0) / 1000
        check("restart_clock: nothing left waiting to be written before the reset button",
              wait(lambda: waiting() == "", limit_s, 0.5), waiting())
    n0 = starts()
    ctl("/reset")
    ok = follow_restart(starts, up, n0, "restart_clock: the reset button", log) and wait(synced, 120, 1)
    ui.goto(HOME + "/")
    ui.settings()
    return bool(ok)


def mail_off(stand):
    """A section's update emails ended: Stop, and the stand-in shut only once the clock's "stop" has
    reached it (2026-11-28: shut at once, the clock's stop hung ~40 s and the next section's Send code
    was "busy")."""
    stops = lambda: sum(1 for r in stand.requests if (r.get("req") or {}).get("action") == "stop")
    n = stops()   # a new stop only - a section's own earlier one is not this one's
    told = bool(jget("/api/config").get("mailTo"))   # the service is told only with an address confirmed (UpdateMail::stop)
    api_post("/api/mail/stop", {})
    if told:
        must(lambda: stops() > n, 30, 0.5, "mail_off: the stop request arrived at the test's mail stand-in")
    # The clock done with it too (its own marker, status mail.state "idle" after "stopping"), not only the stop
    # received: its follow-up request to the service's answer (the 302's result page) was still to come, and a stand-in
    # shut by then left it hanging until the clock's own timeout, on the clock's one download task (2026-12-19: the
    # next section's calendar download waited 84 s behind it).
    must(lambda: (status().get("mail") or {}).get("state") == "idle", 60, 0.5, "mail_off: the clock done with the service (mail state idle)")
    api_post("/api/config", {"mailService": NO_MAIL})
    stand.stop()


def put_back(before):
    """Every section ends on the clock it started with (2026-11-16: calendar_content left every row
    at "every round", wifi the home network's place in another city - the next section in the
    lane ran on that, and which one that was depended on the lane balancing). Settings through
    /api/config, a network's place and the network it's on as the page sets them, the test events
    a section left deleted."""
    if "error" in before:
        return
    now = clock_snapshot()
    if "error" in now:
        return
    cb, cn = before["config"], now["config"]
    keys = {k: cb[k] for k in cb if k not in SNAPSHOT_SELF | {"places", "connectedSlot"} and cn.get(k) != cb[k]}
    for k, v in before.get("secrets", {}).items():   # a changed password, typed in again as it was
        if now.get("secrets", {}).get(k) != v:
            keys[k] = v
            ssid = "wifiSSID" + k[len("wifiPassword"):]
            keys.setdefault(ssid, cb.get(ssid, ""))   # with its network's name (a new name drops a password)
    if keys:
        n0 = starts()
        api_post("/api/config", keys)
        if "projectName" in keys:   # a new name restarts the clock (WebUI.cpp, X-Clock-Restarts): back and synced
            # before the next request (2026-12-01: the next one hit the clock going down - ConnectionReset, lane gone)
            follow_restart(starts, up, n0, "put_back: the project name restores", log) and wait(synced, 120, 1)
    # the network first, then its place: joining a network has the clock look its place up (an unconfirmed
    # guess from the address) - a place put back before that was overwritten (night runs, 2026-11-29)
    if cn.get("connectedSlot") != cb.get("connectedSlot") and (cb.get("connectedSlot") or -1) >= 0:
        api_post("/api/wifi/connect", {"network": cb["connectedSlot"] + 1})
        wait(lambda: status().get("synced") and cfg().get("connectedSlot") == cb["connectedSlot"], 60, 1)
    cn = clock_snapshot().get("config", cn)
    for i, (pb, pn) in enumerate(zip(cb.get("places", []), cn.get("places", []))):
        if pb != pn and pb.get("set"):
            api_post("/api/location/place", dict({k: pb.get(k) for k in ("city", "country", "lat", "lon", "tzid", "offsetSec")}, slot=i))
    extra = {}
    for e in jget("/api/events/list"):
        k = ev_key(e)
        extra.setdefault(k, []).append(e)
    for k, evs in extra.items():
        for e in evs[len(before["events"].get(k, [])):]:
            if str(e.get("name", "")).startswith("UIT"):   # only the tests' own (their names start so)
                http(HOME, "/api/events/delete", form={"id": e["id"]}, raw=True)
    if not wait(lambda: not snapshot_diff(before, clock_snapshot()), 15, 0.5):
        # a lookup that came in late (after the network's join) can still move a place: put it once more
        cn = clock_snapshot().get("config", {})
        for i, (pb, pn) in enumerate(zip(cb.get("places", []), cn.get("places", []))):
            if pb != pn and pb.get("set"):
                api_post("/api/location/place", dict({k: pb.get(k) for k in ("city", "country", "lat", "lon", "tzid", "offsetSec")}, slot=i))
        wait(lambda: not snapshot_diff(before, clock_snapshot()), 15, 0.5)


def snapshot_diff(a, b):
    if "error" in a or "error" in b:
        return ["(not read: %s)" % (a.get("error") or b.get("error"))]
    out = []
    ca, cb = a["config"], b["config"]
    for k in sorted(set(ca) | set(cb)):
        if k not in SNAPSHOT_SELF and ca.get(k) != cb.get(k):
            out.append("%s %s -> %s" % (k, json.dumps(ca.get(k), ensure_ascii=False)[:80], json.dumps(cb.get(k), ensure_ascii=False)[:80]))
    sa, sb = a.get("secrets", {}), b.get("secrets", {})
    for k in sorted(set(sa) | set(sb)):   # names only - never the values
        if sa.get(k) != sb.get(k):
            out.append("%s changed (a password)" % k)
    ea, eb = a["events"], b["events"]
    for k in sorted(set(ea) | set(eb)):
        na, nb = len(ea.get(k, [])), len(eb.get(k, []))
        if na != nb:
            out.append("event %s %s (%d -> %d)" % ("missing" if nb < na else "extra", (ea.get(k) or eb.get(k))[0], na, nb))
    return out


def calendar_settled(timeout=60):
    """The clock has today's downloaded calendar (not its own calculation meanwhile): today's
    Daf Yomi comes only from the download, every day (/api/calendar - the real clock's too).
    After a date change the clock fetches the new day's calendar; for about a second it then
    rightly knew no parasha, and a check planned in that second failed (2026-11-16)."""
    def ready():
        # ... for the clock's day: right after a date change (a section's debug time put back) the
        # calendar was still the old day's for a moment, Daf Yomi and all (2026-11-20)
        try:
            cal = jget("/api/calendar")
            # the Hebrew dates: after nightfall the calendar is already the next day's (its gregorianDate one
            # ahead of the clock's date - every evening run's start "failed" there, unnoticed while this was a log line)
            return bool(cal.get("dafYomi")) and cal.get("hebrewDate") == status().get("hebrewDate")
        except Exception:
            return False
    return wait(ready, timeout, 0.25)


def clock_today():
    """The clock's own date (/api/status "date", YYYY-MM-DD) - "today" for a test is the clock's, never the PC's
    (kind 3 of "too soon / wrong moment", the user 2026-12-06): around midnight, or with a debug time, they differ."""
    d = wait(lambda: status().get("date"), 30, 0.25)
    return datetime.date.fromisoformat(d) if d else datetime.date.today()   # pc-time-ok: only if the clock never says its date


def events():
    j = jget("/api/events/list")
    return j if isinstance(j, list) else j.get("events", [])


# The browser page tests run on (UI sets it). Playwright's sync API takes in the page's news
# (a navigation, pg.url) only while one of its own calls runs - a plain time.sleep() between
# reads of pg.url never sees the page move on (2026-11-14). So wait() pauses through it.
_PAGE = None


def wait(cond, timeout=10, step=0.25):
    end = time.time() + timeout
    while True:
        try:
            v = cond()
            if v:
                return v
        except Exception:
            pass
        if time.time() > end:
            return None
        try:
            if _PAGE is not None and not _PAGE.is_closed():
                _PAGE.wait_for_timeout(step * 1000)
                continue
        except Exception:
            pass
        time.sleep(step)


def must(cond, timeout, step, what):
    """A wait the next steps depend on (2026-12-14): not reached = said as a failed check, with how long - the steps
    after it then fail for this reason, not as a puzzle (a clock without the time for 90 s, then a click failing on
    its "initializing" page). Returns what wait() returned."""
    got = wait(cond, timeout, step)
    if not got:
        check("%s - not reached within %d s" % (what, timeout), False)
    return got


def drag_content_row(pg, key, onto):
    """Settings' slide order: a person's drag of row `key` onto row `onto` - hold the handle a
    moment, move at hand speed, let go once the rows have settled. 15 instant moves and an
    instant release (until 2026-11-09) dropped the row wherever the 150 ms animation happened
    to be - measured: 38 of 200 such drags landed as aimed, 300 of 300 at hand speed."""
    handle = pg.locator('#content-order-list .content-row[data-type="%s"] .drag-handle' % key)
    target = pg.locator('#content-order-list .content-row[data-type="%s"]' % onto)
    handle.scroll_into_view_if_needed()
    a, b = handle.bounding_box(), target.bounding_box()
    x, y0, y1 = a["x"] + a["width"] / 2, a["y"] + a["height"] / 2, b["y"] + b["height"] / 2
    pg.mouse.move(x, y0)
    pg.wait_for_timeout(150)
    pg.mouse.down()
    pg.wait_for_timeout(80)
    n = max(10, int(abs(y1 - y0) / 8))
    for i in range(1, n + 1):
        pg.mouse.move(x, y0 + (y1 - y0) * i / n)
        pg.wait_for_timeout(16)
    pg.wait_for_timeout(300)
    pg.mouse.up()
    page_settled(pg)   # the new order sent and answered


def stays(cond, seconds, step=0.25):
    """A "must not change" check (the user, 2026-11-14): watches cond for the whole time and
    fails at the first moment it is not true (an error counts as not true) - instead of one
    look after a fixed wait, which misses a change that came and went. True = held throughout."""
    end = time.time() + seconds
    while True:
        try:
            if not cond():
                return False
        except Exception:
            return False
        if time.time() > end:
            return True
        try:
            if _PAGE is not None and not _PAGE.is_closed():
                _PAGE.wait_for_timeout(step * 1000)
                continue
        except Exception:
            pass
        time.sleep(step)


def wait_cfg(key, value, timeout=8):
    """A live setting lands about a second after the last change (liveSave)."""
    got = wait(lambda: (lambda c: c if same(c.get(key), value) else None)(cfg()), timeout)
    return got is not None


def same(a, b):
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) < 0.06
        except (TypeError, ValueError):
            return False
    return a == b


def ctl(path, body=None):
    try:
        return http(CTL, path, data=body if body is not None else (None if path in ("/state", "/world") else b""), timeout=10)
    except Exception:
        return b""


def listening(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


CLOCK = [None]   # this lane's test clock (main())
_WORDS = []


def W():
    """The words of the build under test (its --texts: Texts.h). A name not listed: a failed check."""
    if not _WORDS:
        _WORDS.append(build_words(EXE, missing=lambda n: check("the clock lists a text %r (--texts)" % n, False)))
    return _WORDS[0]


_PAGE_WORDS = []


def PW(pg=None):
    """The page's own messages (Data/index.html PAGE_TEXTS), read from the page under test - like W()
    for the clock's. pg: the page the check looks at (default: the lane's). A page without the list
    (an older version's) or a name not on it: a failed check."""
    if not _PAGE_WORDS:
        page = pg or PAGE[0]
        texts = page.evaluate("typeof PAGE_TEXTS === 'object' ? PAGE_TEXTS : null") if page else None
        if texts is None:
            check("the page lists its messages (PAGE_TEXTS)", False)
            return ClockWords({}, missing=lambda n: None)
        _PAGE_WORDS.append(ClockWords(texts, missing=lambda n: check("the page lists a text %r (PAGE_TEXTS)" % n, False)))
    return _PAGE_WORDS[0]


def clear_of_midnight(margin_s=120):
    """A section that takes "today" from the PC and checks it later doesn't start in the last
    `margin_s` before midnight: it waits until just after (2026-11-21: the night's run crossed 00:00
    mid-section - the day it checked was yesterday by then). Returns today's date."""
    now = datetime.datetime.now()   # pc-time-ok: the test clocks' time is the PC's (time_relay) - the margin before its midnight
    left = (datetime.datetime.combine(now.date() + datetime.timedelta(days=1), datetime.time()) - now).total_seconds()
    if left < margin_s:
        log("   (%.0f s to midnight - waiting until just after it, the section checks today's date)" % left)
        time.sleep(left + 5)
    return datetime.date.today()   # pc-time-ok: as above


def starts():
    """How often this lane's clock has started: each start writes "[sim] JewishClock" to its run.log.
    A restart = one more - not "the uptime went down", which missed a restart when the uptime
    before was short (the step before had restarted it too - 2026-11-20, six places)."""
    try:
        return (CLOCK[0].dir / "run.log").read_text(encoding="utf-8", errors="replace").count("[sim] JewishClock ")
    except Exception:
        return 0


def restarted_since(n0):
    """It has started again since starts() was n0, and answers."""
    return starts() > n0 and up()


def up(base=None):
    try:
        return bool(http(base or HOME, "/api/status", timeout=3))
    except Exception:
        return False


def synced():
    try:
        return status().get("synced")
    except Exception:
        return False


def rmtree(p):
    def clear(func, path, _):
        os.chmod(path, stat.S_IWRITE)
        func(path)
    if Path(p).exists():
        shutil.rmtree(p, onerror=clear)


class Clock:
    """The tests' own simulated clock: Data/ as uploadfs would put it."""
    def __init__(self):
        if listening(PORT_CTL) or listening(PORT_HOME):
            ctl("/stop")
            wait(lambda: not listening(PORT_CTL) and not listening(PORT_HOME), 15)
        self.dir = OUT / "clock"
        self.fs, self.state = self.dir / "fs", self.dir / "state"
        web_files.stage(ROOT / "Data", self.fs)
        for d in ("images", "custom"):
            if (ROOT / "Data" / d).is_dir():
                shutil.copytree(ROOT / "Data" / d, self.fs / d, dirs_exist_ok=True)
        no_real_feed(self.fs)
        self.state.mkdir(parents=True)
        shutil.copy2(EXE, self.dir / "jcclock.exe")   # its own copy: a running clock locks its program file (builds failed on it)
        self.launch()

    def launch(self):
        """Starts it (again, after stop(): its flash and settings as they were)."""
        exe = self.dir / "jcclock.exe"
        self.logf = open(self.dir / "run.log", "ab")
        self.p = subprocess.Popen([str(exe), "--fs", str(self.fs), "--state", str(self.state), "--verbose",
                                   "--home-port", str(PORT_HOME), "--ap-port", str(PORT_AP), "--control-port", str(PORT_CTL)],
                                  stdout=self.logf, stderr=subprocess.STDOUT, cwd=str(self.dir),
                                  env=dict(os.environ, JC_TITLE="Test (web-ui)"))

    def running_again(self):
        """After a section: its clock running and answering - a section that failed while it had
        the clock stopped (or mid-restart) took every later section in its lane down with it
        (2026-11-20). True: it was already."""
        was = self.p.poll() is None
        if not was:
            log("   (the section left its clock stopped - started again)")
            self.logf.close()
            self.launch()
        if not wait(lambda: up(), 120, 1):
            log("   (the clock doesn't answer 120 s after the section)")
        return was

    def stop(self):
        """Switched off - after the clock has written what it writes by itself on a still screen (its problems,
        Problems.h): a section stops it to change its files, not to cut it off mid-write (2026-12-10: a problem put
        right in one section came back in the next, its record not yet written when that one stopped the clock - a
        power cut may lose it, by design; a test's stop must not)."""
        if up():
            limit = jget("/api/tunables").get("FLASH_WRITE_MAX_WAIT_MS", 60000) / 1000 + 10
            if not wait(lambda: problems_written(self), limit, 0.5):
                log("   (the clock's problems not written within %.0f s before the stop)" % limit)
        ctl("/stop")
        try:
            self.p.wait(15)
        except subprocess.TimeoutExpired:
            pass
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.p.pid)], capture_output=True)
        # Really gone before anything starts on its ports: Windows ends it a moment after taskkill
        # returns (a drill started right after one found the port still taken - 2026-11-15)
        wait(lambda: not listening(PORT_CTL) and not listening(PORT_HOME) and not listening(PORT_AP), 15)
        self.logf.close()


# ── coverage: recorded inside the page ────────────────────────────────────────
# Keys: the element's id; else its onclick (numbers -> N: one key for every row
# of a kind); else the nearest ancestor id + tag + classes + data-* names (values
# only for the attributes in KEEP_VALUE, where each value is its own choice).
COVERAGE_JS = r"""
(() => {
  if (window.__cov) return;
  const cov = window.__cov = { seen: {}, used: {} };
  const LISTEN = new Set(['click', 'change', 'input', 'pointerdown', 'mousedown', 'dragstart', 'drop', 'keydown']);
  const origAdd = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (type, fn, opts) {
    if (LISTEN.has(type) && this instanceof Element && this !== document.body && this !== document.documentElement) this.__covListen = true;
    return origAdd.call(this, type, fn, opts);
  };
  for (const prop of ['onclick', 'onchange', 'oninput', 'onmousedown', 'onpointerdown']) {
    const d = Object.getOwnPropertyDescriptor(HTMLElement.prototype, prop);
    Object.defineProperty(HTMLElement.prototype, prop, { configurable: true, enumerable: true,
      get() { return d.get.call(this); },
      set(fn) { if (fn) this.__covListen = true; d.set.call(this, fn); } });
  }
  const KEEP_VALUE = new Set(['data-icon', 'data-view', 'data-type', 'data-cfg', 'data-which', 'data-name', 'data-a', 'data-fps']);
  const STATE_CLASSES = new Set(['active', 'open', 'show', 'hidden', 'sel', 'selected', 'disabled', 'dragging', 'flash',
    'field-missing', 'lit', 'weak', 'offline', 'today', 'has-ev', 'connected', 'busy', 'autofill-flash', 'search-miss', 'searching']);
  const LIST_ROWS = new Set(['place-hit', 'gal-item', 'search-item']);   // one key for every row of such a list
  const FIELD = /^(INPUT|SELECT|TEXTAREA)$/;
  const POINTERS = new Set(['pointer', 'grab', 'grabbing', 'move', 'col-resize', 'row-resize', 'ew-resize', 'ns-resize']);
  // Straight to the test (a page that reloads or navigates by itself loses window.__cov).
  function push(kind, k, info) { try { if (window.__covPush) window.__covPush(kind, k, info); } catch (e) {} }
  function visible(e) { return !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden'; }
  function isControl(e) {
    if (!(e instanceof HTMLElement) || e === document.body) return false;
    if (FIELD.test(e.tagName)) return e.type !== 'hidden';
    if (e.tagName === 'A' && e.hasAttribute('href')) return true;
    if (e.tagName === 'BUTTON' || e.hasAttribute('onclick') || e.__covListen) return true;
    const c = getComputedStyle(e).cursor;
    if (!POINTERS.has(c)) return false;
    const p = e.parentElement;   // the outermost of a run with the same pointer (not a button's inner span)
    return !(p && getComputedStyle(p).cursor === c);
  }
  function ctrlAncestor(e) {   // inside another control (a span in a button, a label's text): that one counts
    for (let p = e.parentElement; p && p !== document.body; p = p.parentElement)
      if (p.tagName === 'BUTTON' || p.tagName === 'A' || p.tagName === 'LABEL') return p;
    return null;
  }
  function key(e) {
    if (e.id) return '#' + e.id;
    const oc = e.getAttribute('onclick');
    if (oc) return 'onclick:' + oc.replace(/\s+/g, ' ').replace(/\d+/g, 'N').slice(0, 90);
    const anc = e.parentElement && e.parentElement.closest('[id]');
    const data = [...e.attributes].filter(a => a.name.startsWith('data-'))
      .map(a => KEEP_VALUE.has(a.name) ? a.name + '=' + a.value : a.name);
    const cls = [...e.classList].filter(c => !STATE_CLASSES.has(c)).sort();
    let k = e.tagName.toLowerCase() + (cls.length ? '.' + cls.join('.') : '') + data.map(d => '[' + d + ']').join('');
    if (e.tagName === 'A') return k + '[href=' + e.getAttribute('href').replace(/\?.*/, '') + ']';
    if (e.tagName === 'BUTTON' && !data.length && !cls.some(c => LIST_ROWS.has(c))) k += ' "' + e.textContent.trim().replace(/\d+/g, 'N').slice(0, 30) + '"';
    else if (!data.length && !cls.length) k += ' "' + (e.getAttribute('title') || e.textContent || '').trim().replace(/\d+/g, 'N').slice(0, 30) + '"';
    return (anc ? '#' + anc.id + ' ' : '') + k;
  }
  function kinds(e) {   // every way of using it: a select's options, a switch's two states
    const k = key(e);
    if (e.tagName === 'SELECT') return [...e.options].filter(o => !o.disabled).map(o => k + '=' + o.value);
    if (e.type === 'checkbox' || e.type === 'radio') return [k + '=on', k + '=off'];
    return [k];
  }
  function where() { return location.pathname + (document.getElementById('restore-view') && !document.getElementById('restore-view').classList.contains('hidden') ? '#restore' : ''); }
  const ours = () => location.protocol === 'http:';   // not the browser's own "can't be reached" page
  cov.scan = () => {
    if (!ours()) return 0;
    const w = where();
    document.querySelectorAll('*').forEach(e => {
      if (!isControl(e) || ctrlAncestor(e) && !FIELD.test(e.tagName)) return;
      if (!(e.type === 'file') && !visible(e)) return;   // a file box is hidden behind its button
      if (e.disabled) return;
      for (const k of kinds(e)) if (!cov.seen[k]) {
        cov.seen[k] = { where: w, text: (e.textContent || e.placeholder || e.title || '').trim().slice(0, 40) };
        push('seen', k, cov.seen[k]);
      }
    });
    return Object.keys(cov.seen).length;
  };
  function used(e, how) {
    const k = key(e);
    let ks = [k];
    if (e.tagName === 'SELECT') ks = [k + '=' + e.value];
    else if (e.type === 'checkbox' || e.type === 'radio') ks = [k + '=' + (e.checked ? 'on' : 'off')];
    for (const x of ks) { cov.used[x] = (cov.used[x] || 0) + 1; push('used', x, null); }
  }
  const TEXTY = /^(text|number|search|password|date|time|datetime-local|range|email|url|tel|textarea|)$/;   // textarea: its type (2026-11-15)
  for (const type of ['click', 'pointerdown', 'input', 'change']) {
    origAdd.call(window, type, ev => {
      // A click must be a real one (the page clicks file boxes and download links itself);
      // input/change: the page never makes those itself, Playwright's choices are fine.
      if (!ev.isTrusted && (type === 'click' || type === 'pointerdown')) return;
      if (!ours()) return;
      const t = ev.target;
      if (type === 'input' || type === 'change') {
        if (t instanceof HTMLElement && FIELD.test(t.tagName)) {
          if (t.tagName === 'SELECT' || t.type === 'checkbox' || t.type === 'radio' || t.type === 'file' ? type === 'change' : TEXTY.test(t.type)) used(t, type);
        }
        return;
      }
      // click / pointerdown: every control on the way up (a row's button, then the row)
      for (const e of ev.composedPath()) {
        if (e === document.body || e === document || e === window) break;
        if (!(e instanceof HTMLElement)) continue;   // an SVG drawing inside a button
        if (FIELD.test(e.tagName) && e.tagName !== 'INPUT') continue;   // opening a select is not choosing
        if (e.tagName === 'INPUT' && e.type !== 'button' && e.type !== 'submit') continue;
        if (isControl(e) && !(ctrlAncestor(e) && !FIELD.test(e.tagName))) used(e, type);
      }
    }, true);
  }
  const scanSoon = () => { clearTimeout(cov.t); cov.t = setTimeout(cov.scan, 120); };
  origAdd.call(document, 'DOMContentLoaded', () => {
    cov.scan();
    new MutationObserver(scanSoon).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'style', 'hidden', 'disabled'] });
  });
})();
"""

SEEN, USED = {}, {}
SECTION_S = {}   # each section's seconds this run (--jobs uses the last run's to share them out)


# Every message the page shows, in every test (2026-12-12, the user: each and every one, not samples): recorded the
# moment it appears, with what the person last pressed or focused (the test's own watch, beside the page's), and
# judged at each harvest(). Kept in the tab's sessionStorage, so a page that reloads itself doesn't lose them.
TOAST_WATCH_JS = r"""(() => { if (window.__jcToastWatch) return; window.__jcToastWatch = true;
  const KEY = '__jcToasts';
  let pressed = null, last = -1;
  const outside = e => { const t = document.getElementById('toast'); return !(t && t.contains(e.target)); };
  document.addEventListener('pointerdown', e => { if (outside(e)) pressed = e.target; }, true);
  document.addEventListener('focusin', e => { if (outside(e)) pressed = e.target; }, true);
  const box = r => r ? { x: r.left, y: r.top, w: r.width, h: r.height } : null;
  const record = t => {
    const n = +t.dataset.shown || 0;
    if (n === last) return;
    last = n;
    const a = pressed && pressed.isConnected ? (pressed.closest('button,input,select,textarea,label,a')
              || pressed.closest('.frow,.content-row,.builtin-item,.day-row') || pressed) : null;
    const seen = a && a.offsetParent !== null ? a.getBoundingClientRect() : null;
    const all = JSON.parse(sessionStorage.getItem(KEY) || '[]');
    all.push({ text: t.textContent.slice(0, 80), cls: t.className, toast: box(t.getBoundingClientRect()),
               pressed: a ? (a.id || (a.textContent || '').trim().slice(0, 30) || a.tagName) : null, at: box(seen),
               vh: innerHeight, page: location.pathname });
    sessionStorage.setItem(KEY, JSON.stringify(all));
  };
  const start = () => {
    const t = document.getElementById('toast');
    if (!t) return;
    new MutationObserver(() => record(t)).observe(t, { attributes: true, attributeFilter: ['data-shown'] });
  };
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', start) : start();
})();"""


def toast_placed(r):
    """A recorded message where the page promises it (showToast()): just below or above what was pressed, beside it -
    or at the bottom centre ("free") when that is gone or out of view."""
    at, t, cls = r["at"], r["toast"], r["cls"]
    if not at or (at["w"] == 0 and at["h"] == 0) or at["y"] + at["h"] < 0 or at["y"] > r["vh"]:
        return "free" in cls
    gap = (t["y"] - (at["y"] + at["h"])) if "below" in cls else (at["y"] - (t["y"] + t["h"])) if "above" in cls else None
    beside = t["x"] < at["x"] + at["w"] and t["x"] + t["w"] > at["x"]
    return gap is not None and 0 <= gap <= TOAST_GAP_MAX_PX and beside


def judge_toasts(page):
    """Every message recorded since the last look: each must stand where it belongs (one check, every miss named)."""
    try:
        recs = page.evaluate("(() => { const a = JSON.parse(sessionStorage.getItem('__jcToasts') || '[]'); sessionStorage.removeItem('__jcToasts'); return a; })()")
    except Exception:
        return
    if recs:
        bad = [r for r in recs if not toast_placed(r)]
        check("every message shown (%d) stood next to what was pressed, or at the bottom when that was gone" % len(recs), not bad, bad[:3])


def harvest(page):
    """Collect the page's coverage (before it navigates away / closes) - and judge the messages it showed."""
    judge_toasts(page)
    try:
        page.evaluate("window.__cov && window.__cov.scan()")
        c = page.evaluate("window.__cov ? {seen: window.__cov.seen, used: window.__cov.used} : null")
    except Exception:
        return
    if not c:
        return
    for k, v in c["seen"].items():
        SEEN.setdefault(k, v)
    for k, v in c["used"].items():
        USED[k] = USED.get(k, 0) + v


# Controls the browser can't drive here, each with the reason. Keep it short.
KNOWN_UNTESTABLE = {
}


# ── the page's code coverage (--js-coverage DIR, 2026-11-16) ─────────────────
# Which parts of the page's scripts ran, and how often, per section: the browser's own counter
# (Chrome DevTools Protocol, Profiler precise coverage, block level), taken - and so reset - at
# each section's end. DIR/<section>.json + DIR/src/<sha1>.js (the scripts, to turn offsets into
# lines). Read by sim/coverage_report.py.
# A page that is left (a link, a reload, goto) takes its counts along - Chrome reports only the
# scripts still loaded (tried 2026-11-17: page A, then B: A's counts gone). So every page is
# stopped at its beforeunload (an empty listener added for that - in a coverage run only) and its
# counts kept first; held at the network instead, Chrome never answered the counts request.
JSCOV = [None]


class JsCoverage:
    def __init__(self, out):
        self.out = Path(out)
        (self.out / "src").mkdir(parents=True, exist_ok=True)
        self.sessions = []   # (cdp session, {scriptId: url})
        self.src = {}        # (session, scriptId) -> sha1 of its source
        self.rows = []       # counts kept so far in this section (pages left among them)

    def watch(self, ctx, page):
        try:
            s = ctx.new_cdp_session(page)
            urls = {}
            s.on("Debugger.scriptParsed", lambda ev: urls.__setitem__(ev["scriptId"], ev.get("url", "")))

            def leaving(ev):   # stopped at beforeunload: this page's counts, then on
                try:
                    if "beforeunload" in json.dumps(ev.get("data", {})):
                        self.keep(s, urls)
                finally:
                    try:
                        s.send("Debugger.resume")
                    except Exception:
                        pass   # already going on (the page closed, or its tab was shut)
            s.on("Debugger.paused", leaving)
            s.send("Debugger.enable")
            s.send("DOMDebugger.setEventListenerBreakpoint", {"eventName": "beforeunload", "targetName": "*"})
            s.send("Profiler.enable")
            s.send("Profiler.startPreciseCoverage", {"callCount": True, "detailed": True})
            self.sessions.append((s, urls))
        except Exception as e:
            log("   (js coverage: page not watched: %s)" % e)

    def keep(self, s, urls):
        """This page's counts since the last take into self.rows; False if the page is gone."""
        import hashlib
        try:
            res = s.send("Profiler.takePreciseCoverage")["result"]
        except Exception:
            return False
        for sc in res:
            url = sc.get("url") or urls.get(sc["scriptId"], "")
            if not url.startswith("http://127.0.0.1"):
                continue   # the tests' own helpers, the browser's
            sha = self.src.get((id(s), sc["scriptId"]))
            if sha is None:
                try:
                    text = s.send("Debugger.getScriptSource", {"scriptId": sc["scriptId"]})["scriptSource"]
                except Exception:
                    continue
                sha = hashlib.sha1(text.encode("utf-8")).hexdigest()
                f = self.out / "src" / (sha + ".js")
                if not f.exists():
                    f.write_text(text, encoding="utf-8")
                self.src[(id(s), sc["scriptId"])] = sha
            self.rows.append({"url": url.split("?")[0], "sha": sha,
                              "functions": [{"name": fn["functionName"], "ranges": fn["ranges"]} for fn in sc["functions"]]})
        return True

    def take(self, section):
        for s, page_urls in list(self.sessions):
            if not self.keep(s, page_urls):
                self.sessions.remove((s, page_urls))   # the page is gone
        rows, self.rows = self.rows, []
        f = self.out / (section + ".json")
        old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
        f.write_text(json.dumps(old + rows), encoding="utf-8")


# ── acting like a person: only on a ready page, within ACTION_MS ──────────────
# The page says when it can be used (index.html setPageState(): <html data-ready> booting | 1 | error |
# reloading - the user, 2026-12-01: tests act as early as a person could, not after guessed pauses).
# Every Playwright action (click, typing, choosing...) first waits for "1" - a page without the mark
# (update.html, the login and setup pages) is taken as it is - and then gets ACTION_MS to happen: one
# aggressive limit for all (the user agreed 1 s), a failure is a page to make faster or clearer, not a
# limit to raise. Every wait is recorded where the test made it (WAITS) and reported per run.
# 2026-12-04 (the user): the limit 2 s, the goal still 1 s - a night of loops failed 5 passes on waits of
# 1.0-1.7 s (a page ready right after a clock restart, a click whose handler ran long), cause not yet known.
# Each wait over GOAL_MS passes but is kept with what the page waited for (SLOW, slow.json, the report's
# "over the goal" lines) - to find the cause and make the page / clock faster, then the limit back to the goal.
ACTION_MS = 2000
TOAST_GAP_MAX_PX = 24   # a message "next to" what was clicked: its edge at most this far from it (the test's measure)
GOAL_MS = 1000
SLOW = []   # [place, kind, ms, the page's slowest requests in that wait]
READY_MEASURE_MS = 30000   # a page not ready within ACTION_MS fails - after its real time is measured, up to this
# The one named exception, from the data (2026-12-03): a lane's browser in its first COLD_S, while the run
# starts 5-6 browsers and clocks at once - two failures in five runs, both there (a first page ready / a first
# click over 1 s); the same steps alone: 51 ms. Recorded as "cold" waits, reported apart - to drop it when the
# data says so.
COLD_S, COLD_MS = 60, 5000
UI_STARTED = [0.0]
# Lanes start one after another, each when the one before has its browser up (2026-12-18): all at once, six browsers
# and clocks starting together stalled a click for 4962 ms (one long task in the page, CPU 68%). The mark is a file in
# the lane's folder; a lane that ends (or takes LANE_START_WAIT_S) without one lets the next start anyway.
LANE_BROWSER_UP = "browser_up"
LANE_START_WAIT_S = 90


def cold():
    return time.time() - UI_STARTED[0] < COLD_S


def action_limit(pg=None):
    """The limit now; the browser's own default timeout follows it (set once the cold start is over)."""
    if pg is not None and not cold() and not getattr(pg.context, "_jc_warm", False):
        pg.context.set_default_timeout(ACTION_MS)
        pg.context._jc_warm = True
    return COLD_MS if cold() else ACTION_MS
WAITS = []   # [place, kind, ms]: kind "ready" (page loaded -> usable) or the action's name
# A question the page asks (confirm/alert/prompt) waits for the person's answer - here the test's, through
# Playwright and back: under a pass's load that trip alone took up to 1.5 s (2026-12-05, loop 2 pass 5: Remove's
# click "timed out" at 2 s, its question open most of it; reproduced: 1578 ms click, 1492 of it the question open).
# That time is the person's, not the page's: the page's own part (its time to ask + to act on the answer) is
# what ACTION_MS limits. Measured in the page itself, as the question returns (nothing else changed there).
DIALOG_TIMING_JS = """(() => { for (const k of ['confirm', 'alert', 'prompt']) { const f = window[k]; if (!f) continue;
  window[k] = function (...a) { const t = performance.now();
    try { return f.apply(this, a); } finally { (window.__jcDialogMs = window.__jcDialogMs || []).push(performance.now() - t); } }; } })();"""
DIALOGS_ANSWERED = [0]   # questions answered by the test so far (UI._dialog)


def dialog_open_ms(pg, n):
    """How long the last n questions the page asked stayed open, by the page's own clock."""
    return sum(pg.evaluate("(window.__jcDialogMs || []).slice(-%d)" % n)) if n > 0 else 0


# ── "too soon", kind 1: the page has finished what the last action started (the user, 2026-12-06) ──
# Many failures were the next click or check made while the page still waited for the clock's answer to the last
# one (a dialog closing on it, a list redrawn from it, a save in flight). Every gated action and page_settled()
# first waits until the page has no request of its own open: each fetch/XHR the page makes is counted from its
# start until its answer (and its body) has been read and the page's code run on it - one task after it settled.
# The page's own background requests (its status every second, the live screen picture) are not the test's to wait
# for. Test-side only: the page is not changed. A test that acts WHILE a request runs, on purpose (an overlap),
# says so: `with during_request():` - and checks that the overlap happened (kind 4).
PAGE_BACKGROUND = ("/api/status", "/api/debug/screenshot")
ACTIVITY_JS = """(() => { if (window.__jcOpen) return; const open = window.__jcOpen = new Map(); let n = 0;
  const bg = %s; const own = u => !bg.some(p => String(u).replace(location.origin, '').split('?')[0] === p);
  const hold = (u) => { if (!own(u)) return () => {}; const id = ++n; open.set(id, String(u).replace(location.origin, ''));
    return () => setTimeout(() => open.delete(id), 0); };
  const f = window.fetch; window.fetch = function (input, init) { const u = typeof input === 'string' ? input : (input && input.url) || '';
    const done = hold(u); let p; try { p = f.call(this, input, init); } catch (e) { done(); throw e; }
    return p.then(r => { if (own(u)) for (const k of ['json', 'text', 'blob', 'arrayBuffer']) { const g = r[k].bind(r);
        r[k] = () => { const d2 = hold(u); return g().finally(d2); }; } done(); return r; }, e => { done(); throw e; }); };
  const o = XMLHttpRequest.prototype.open, s = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, u, ...a) { this.__jcUrl = u; return o.call(this, m, u, ...a); };
  XMLHttpRequest.prototype.send = function (...a) { const done = hold(this.__jcUrl || ''); this.addEventListener('loadend', done);
    return s.apply(this, a); }; })();""" % json.dumps(list(PAGE_BACKGROUND))
# Why an action found the page unresponsive (2026-12-11: twice a click on the rail waited 2 s for the button to be
# "visible, enabled and stable" right after a page load, the PC 30% busy, the screenshot normal) - Playwright's
# "stable" needs the page's animation frames, so either the page's own code held its thread or the browser drew no
# frames. The page keeps both, for the failure's evidence (section_failed_evidence): its long tasks (over 50 ms, the
# browser's own measure) and every gap between frames over FRAME_GAP_MS. Test-side only.
FRAME_GAP_MS = 200
FRAMES_JS = """(() => { if (window.__jcLong) return; const L = window.__jcLong = [], G = window.__jcGaps = [];
  const keep = (a, v) => { a.push(v); if (a.length > 50) a.shift(); };
  try { new PerformanceObserver(l => l.getEntries().forEach(e => keep(L, [Math.round(e.startTime), Math.round(e.duration)])))
        .observe({type: 'longtask', buffered: true}); } catch (e) {}
  let last = performance.now(); const tick = t => { if (t - last > %d) keep(G, [Math.round(last), Math.round(t - last)]); last = t;
    requestAnimationFrame(tick); }; requestAnimationFrame(tick);
  // A second thread of the same page ticking every 50 ms (2026-12-11, loop 1 pass 1: a 5 s long task, the PC 68%%
  // busy): if it stalls too, the whole browser process or the PC stood still; if it ran on, the page's own thread
  // was busy - its code or a blocking call it made.
  const W = window.__jcWorkerGaps = [];
  try { const w = new Worker(URL.createObjectURL(new Blob(["let l = Date.now(); setInterval(() => { const n = Date.now(); " +
          "if (n - l > %d) postMessage([l, n - l]); l = n; }, 50);"], {type: 'text/javascript'})));
        w.onmessage = e => keep(W, [Math.round(e.data[0] - performance.timeOrigin), e.data[1]]); }
  catch (e) { window.__jcWorkerGaps = null; } })();""" % (FRAME_GAP_MS, FRAME_GAP_MS)   # (none: the evidence says 'none')
ANSWER_LIMIT_S = 60   # the clock's longest own answer a page waits for (a restore, an import) - beyond it: a failure
_DURING = [0]


class during_request:
    """`with during_request():` - the actions inside may meet a request of the page's still open (an overlap made on
    purpose: Cancel during an upload, leaving during a restore). The test checks the overlap happened."""
    def __enter__(self):
        _DURING[0] += 1

    def __exit__(self, *a):
        _DURING[0] -= 1


def open_requests(pg):
    """The page's own requests not yet answered and acted on (ACTIVITY_JS), and a live save waiting for its turn (the
    page sends a slider's or switch's change LIVE_SAVE_MS after it - no request open yet); [] for a page being
    replaced."""
    try:
        return pg.evaluate("""(window.__jcOpen ? [...window.__jcOpen.values()] : []).concat(
            (typeof liveSavePending === 'object' && liveSavePending && Object.keys(liveSavePending).length)
            || (typeof liveSaveTimer !== 'undefined' && liveSaveTimer) ? ['(a live save waiting its turn)'] : [])""")
    except Exception:
        return []


def page_settled(pg, place=None):
    """Waits until the page has acted on every answer it waits for (and is ready, data-ready 1). Recorded as an
    "answer" wait; one not there within ANSWER_LIMIT_S fails naming the requests still open."""
    t0 = time.perf_counter()
    end = time.time() + ANSWER_LIMIT_S
    left = open_requests(pg)
    while left and time.time() < end:
        pg.wait_for_timeout(20)
        left = open_requests(pg)
    if left:
        raise AssertionError("the page still waits for the clock's answer to %s after %d s" % (left, ANSWER_LIMIT_S))
    ms = (time.perf_counter() - t0) * 1000
    if ms >= 1:
        WAITS.append([place or test_place(), "answer", round(ms)])
    ready(pg, place=place)


_GATED = ("click", "dblclick", "fill", "press", "type", "check", "uncheck", "set_checked", "select_option",
          "set_input_files", "hover", "drag_to", "press_sequentially",
          "scroll_into_view_if_needed")   # (a person scrolls to it - left out until 2026-12-11: its 2 s went unrecorded)


def test_place():
    """Where in this file the test made the call (function:line) - the first frame outside the helpers here."""
    import inspect
    f = inspect.currentframe().f_back
    while f:
        if f.f_code.co_filename == __file__ and f.f_code.co_name not in ("run", "_gate", "ready", "page_settled", "test_place", "goto", "_view",
                                                                          "settings", "calendar", "click_msg", "ask_answer"):
            return "%s:%d" % (f.f_code.co_name, f.f_lineno)
        f = f.f_back
    return "?"


def page_state(pg):
    """The page's data-ready ('1' usable; None = a page without it); 'gone' while it is being replaced."""
    try:
        return pg.evaluate("document.documentElement.dataset.ready")
    except Exception:
        return "gone"


def ready(pg, limit_ms=None, place=None, kind="ready"):
    """Waits until the page can be used; raises if it isn't within limit_ms (action_limit()). Recorded."""
    if limit_ms is None:
        if cold():
            kind += " (cold start)"
        limit_ms = action_limit(pg)
    t0 = time.perf_counter()
    first = None   # what the page said when the limit passed
    while True:
        s = page_state(pg)
        ms = (time.perf_counter() - t0) * 1000
        if s is None or s == "1":
            break
        if ms > limit_ms and first is None:
            first = s
        if ms > max(limit_ms, READY_MEASURE_MS):   # (measured on past the limit: how long it really took is the data)
            break
        time.sleep(0.02)
    WAITS.append([place or test_place(), kind, round(ms)])
    if first is not None:
        raise AssertionError("acted before the page was ready (data-ready=%s after %d ms; %s after %d ms, %s)%s" % (
            first, limit_ms, "ready" if s in (None, "1") else "still " + str(s), ms, pg.url, slowest_requests(pg, ms)))
    if "cold" not in kind:   # (cold-start waits are reported apart, under their own limit)
        note_slow(pg, place or test_place(), kind, ms)


def note_slow(pg, place, kind, ms):
    """A wait over GOAL_MS that passed (within ACTION_MS): kept, with what the page waited for."""
    if ms > GOAL_MS:
        SLOW.append([place, kind, round(ms), slowest_requests(pg, ms)])
        log("  slow (over the %d ms goal): %d ms  %s  %s%s" % (GOAL_MS, ms, kind, place, SLOW[-1][3]))


def slowest_requests(pg, within_ms, n=5):
    """What the page waited for (2026-12-04: ready > 1 s right after a clock restart, cause unknown): its
    slowest requests that ended within the last within_ms (+ 0.5 s) - start (ms after the page's own start)
    and duration, by the browser's own timing - so a slow wait names the request, not a guess. A request
    still unanswered is not listed (the browser lists it once done)."""
    try:
        got = pg.evaluate("""([n, since]) => performance.getEntriesByType('navigation').concat(performance.getEntriesByType('resource'))
            .filter(e => e.responseEnd >= performance.now() - since)
            .map(e => [e.name.replace(location.origin, ''), Math.round(e.startTime), Math.round(e.duration)])
            .sort((a, b) => b[2] - a[2]).slice(0, n)""", [n, within_ms + 500])
    except Exception as e:   # the document being replaced: nothing to read
        return "; requests not readable (%s)" % str(e)[:80]  # copy-ok: the test's own report text
    return "; slowest requests [path, start ms, took ms]: " + json.dumps(got)


def _gate(pg):
    ready(pg, place=test_place())


def install_gate():
    """Every action of Page and Locator through the gate (once per process)."""
    from playwright.sync_api import Page, Locator
    if getattr(Page, "_jc_gated", False):
        return
    for cls in (Page, Locator):
        for name in _GATED:
            orig = getattr(cls, name, None)
            if orig is None:
                continue

            def run(self, *a, _orig=orig, _name=name, **k):
                pg = self if isinstance(self, Page) else self.page
                place = test_place()
                if _DURING[0]:
                    ready(pg, place=place)
                else:
                    page_settled(pg, place=place)
                was_cold = cold()
                asked0 = DIALOGS_ANSWERED[0]
                t0 = time.perf_counter()
                try:
                    r = _orig(self, *a, **k)
                except Exception as e:
                    # timed out while a question the action made waited for the test's answer: the page's own
                    # part judged (DIALOG_TIMING_JS) - within the limit it is done, else the timeout stands
                    asked = DIALOGS_ANSWERED[0] - asked0
                    if type(e).__name__ == "TimeoutError" and asked and "performing" in str(e):
                        took = (time.perf_counter() - t0) * 1000
                        try:
                            open_ms = dialog_open_ms(pg, asked)
                        except Exception:
                            raise e
                        if took - open_ms > action_limit():
                            raise
                        WAITS.append([place, "%s (its question open %d ms, not counted)" % (_name, open_ms), round(took - open_ms)])
                        log("  %s: %d ms, of which its question waited %d ms for the test's answer - the page's part %d ms"
                            % (place, took, open_ms, took - open_ms))
                        return None
                    # done, and the page it opened still loading (a link, a form): a page load, not the action's
                    # time - the limit is for after a load (the user, 2026-12-01): the load, then ready()
                    if "action done" not in str(e) or "scheduled navigations" not in str(e):
                        raise
                    WAITS.append([place, _name + " (until the page it opened loads)", round((time.perf_counter() - t0) * 1000)])
                    pg.wait_for_load_state("load", timeout=30000)
                    ready(pg, place=place)
                    return None
                WAITS.append([place, _name + (" (cold start)" if was_cold else ""), round((time.perf_counter() - t0) * 1000)])
                if not was_cold:
                    try:
                        note_slow(pg, place, _name, WAITS[-1][2])
                    except Exception:   # (a closed page: nothing to read, the action itself went right)
                        pass
                return r
            setattr(cls, name, run)
    Page._jc_gated = True


def report_waits(waits):
    """Per run: how long the page took to be usable and each action to happen - count, typical, longest,
    how close to ACTION_MS - per kind, then the places closest to the limit (to tighten it, or name an
    exception, from data)."""
    if not waits:
        return
    log("── waits (limit %d ms) ──" % ACTION_MS)
    kinds = {}
    for place, kind, ms in waits:
        k = "ready" if kind.startswith("ready") else "load" if "loads" in kind else "answer" if kind == "answer" else "action"
        kinds.setdefault(k + (" cold" if "cold start" in kind else ""), []).append(ms)
    for k, v in sorted(kinds.items()):
        v.sort()
        log("  %-6s %5d   typical %4d ms   90%% %4d ms   longest %5d ms   over half the limit: %d" % (
            k, len(v), v[len(v) // 2], v[int(len(v) * 0.9)], v[-1], sum(x > ACTION_MS / 2 for x in v)))
    worst = {}
    for place, kind, ms in waits:
        if ms > worst.get((place, kind), -1):
            worst[(place, kind)] = ms
    for (place, kind), ms in sorted(worst.items(), key=lambda x: -x[1])[:12]:
        log("  %5d ms  %-8s %s" % (ms, kind, place))
    (OUT / "waits.json").write_text(json.dumps(waits), encoding="utf-8")
    log("  over the %d ms goal (passed - to find why): %d" % (GOAL_MS, len(SLOW)))
    for place, kind, ms, why in sorted(SLOW, key=lambda x: -x[2])[:12]:
        log("  %5d ms  %-8s %s%s" % (ms, kind, place, why))
    restart_report(log)
    (OUT / "slow.json").write_text(json.dumps(SLOW, ensure_ascii=False), encoding="utf-8")


# ── the browser ───────────────────────────────────────────────────────────────
class UI:
    def __init__(self, pw, show=False):
        self.browser = pw.chromium.launch(channel="msedge", headless=not show)
        self.ctx = self.browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
        self.ctx.expose_function("__covPush", self._cov)
        self.ctx.add_init_script(COVERAGE_JS)
        self.ctx.add_init_script(DIALOG_TIMING_JS)
        self.ctx.add_init_script(ACTIVITY_JS)
        self.ctx.add_init_script(FRAMES_JS)
        self.ctx.add_init_script(TOAST_WATCH_JS)
        if JSCOV[0]:   # something to stop at when a page is left (JsCoverage)
            self.ctx.add_init_script("addEventListener('beforeunload', function () {})")
        install_gate()
        UI_STARTED[0] = time.time()
        self.ctx.set_default_timeout(COLD_MS)   # ACTION_MS once the cold start is over (action_limit())
        self.ctx.set_default_navigation_timeout(30000)   # a page load itself (the clock serving the files) - then ready()
        self.dialogs = []          # native confirm()/alert(): (type, message)
        self.console = collections.deque(maxlen=30)   # the page's last console lines (_hook)
        self.dialog_answer = [True]
        self.ctx.on("page", self._hook)
        self.page = self.ctx.new_page()
        global _PAGE
        _PAGE = self.page
        PAGE[0] = self.page
        (OUT / LANE_BROWSER_UP).write_text("", encoding="utf-8")   # the next lane starts now (run_lanes)

    def _cov(self, kind, key, info):
        if kind == "seen":
            SEEN.setdefault(key, info)
        else:
            USED[key] = USED.get(key, 0) + 1

    def _hook(self, page):
        if JSCOV[0]:
            JSCOV[0].watch(self.ctx, page)
        page.on("dialog", self._dialog)
        page.on("pageerror", lambda e: check("no script error on the page", False, str(e)[:300]))
        # the browser's console, the last lines kept - a section that ends with an error says what the page said
        # (2026-11-30: a select hung 30 s with nothing to go by)
        page.on("console", lambda m: self.console.append("%s %s: %s" % (time.strftime("%H:%M:%S"), m.type, m.text[:200])))
        # every page load, in the same list (2026-12-01: three loads in 2 s around a failed click, one not explained)
        page.on("framenavigated", lambda fr: fr == page.main_frame and self.console.append(
            "%s navigated: %s" % (time.strftime("%H:%M:%S"), fr.url)))
        page.on("close", lambda p: None)

    def _dialog(self, d):
        self.dialogs.append((d.type, d.message))
        DIALOGS_ANSWERED[0] += 1
        (d.accept if self.dialog_answer[0] else d.dismiss)()

    def goto(self, url):
        """The page at url, loaded and usable (ready() - within ACTION_MS of its load). A page that is
        leaving by itself (data-ready "reloading": a restart followed, then its own reload) is let go
        first - no second try of the address (2026-12-03: the ERR_ABORTED retry hid which load won)."""
        harvest(self.page)
        self.wait_own_reload()
        # the clock there takes connections first (kind 2, 2026-12-07: a factory-new clock's setup page opened from
        # its state, its web server not up yet - "connection refused"); a clock that never does: the load fails, as before
        u = urllib.parse.urlsplit(url)
        if u.hostname == "127.0.0.1" and u.port:
            wait(lambda: listening(u.port), 60, 0.25)
        self.page.goto(url, wait_until="load")
        ready(self.page, place=test_place())

    def new_visit(self):
        """A browser without its login, as a person comes back to the clock later: the page closed first, then the
        cookies gone (2026-12-03: cleared under the open page, its next request was refused and it left for /login
        by itself - colliding with the test's own goto, ERR_ABORTED)."""
        harvest(self.page)
        self.wait_own_reload()
        self.page.goto("about:blank")
        self.ctx.clear_cookies()

    def wait_own_reload(self, limit_s=180):
        """A page on its way out (followRestart, a reload it asked for) until its next one is usable."""
        t0 = time.time()
        # the clock's own page without its mark = not the page (the browser's error page while the clock was still
        # down, a document being replaced) - settling, not "a page without the mark" (2026-12-03: a load of ours met
        # the page's own reload after a settings import, ERR_ABORTED)
        # The setup page (its network form) has no mark by design - a page as it is, not one settling (2026-12-12: taken
        # for settling, every second open of it waited the whole limit - 3 min of every run)
        def setup_page():
            try:
                return bool(self.page.evaluate("!!document.querySelector('form#wifiForm')"))
            except Exception:   # being replaced: not a page as it is
                return False
        own = lambda: (urllib.parse.urlparse(self.page.url).path in ("/", "/restore") and self.page.url.startswith(("http://127.0.0.1", "chrome-error"))
                       and not setup_page())
        while (page_state(self.page) in ("reloading", "gone") or (page_state(self.page) is None and own())
               or self.page.url.startswith("chrome-error")) and time.time() - t0 < limit_s:
            time.sleep(0.1)
        if page_state(self.page) not in (None, "1", "booting", "error"):
            raise AssertionError("the page did not come back by itself within %d s (%s)" % (limit_s, self.page.url))
        if page_state(self.page) in ("booting", "error"):
            ready(self.page, place=test_place())

    def _view(self, name):
        """One click on the rail; the view must be open right after it (the page's click handler marks it
        active at once) - else this fails here, saying so (2026-11-30)."""
        sel = "button.rail-item[data-view=%s]" % name
        self.page.click(sel)
        if "active" not in (self.page.get_attribute(sel, "class") or ""):
            raise AssertionError("the %s view didn't open on a click (page %s)" % (name, self.page.url))

    def settings(self):
        self._view("settings")

    def calendar(self):
        self._view("calendar")

    def toast(self):
        """The message showing - if it came since clear_toast() (a page loaded since: any it showed); else ""."""
        t = self.page.locator("#toast")
        if "show" not in (t.get_attribute("class") or ""):
            return ""
        since = getattr(self, "_toast_since", None)
        if since is not None:
            page, n = self._shown()
            if not (n > since[1] if page == since[0] else n > 0):
                return ""
        return t.inner_text()

    def _shown(self):
        """(this page, how many messages it has shown) - the page counts them (showToast(), data-shown); read only."""
        try:
            return tuple(self.page.evaluate("[performance.timeOrigin, +((document.getElementById('toast') || {dataset: {}}).dataset.shown || 0)]"))
        except Exception:
            return (None, 0)

    def wait_toast(self, timeout=8):
        """The message shown since clear_toast() (toast())."""
        return wait(lambda: self.toast(), timeout, 0.1) or ""

    def clear_toast(self):
        """From here on the messages shown so far count as old - in the test's eyes only, the page untouched (2026-12-12,
        the user: it erased the message from the page, which no person can do). Two "Saved" in a row: told apart by the
        page's own count."""
        self._toast_since = self._shown()

    def click_msg(self, selector, timeout=8):
        """Click, and return the message it brings (where it stood: judged with every other message, TOAST_WATCH_JS)."""
        self.clear_toast()
        self.page.click(selector)
        return self.wait_toast(timeout)

    # The page's final words for work the clock reports later (untilReported() in index.html): done, or why not
    WORK_FINALS = ("calendarNotRefreshed", "wifiNotConnected", "workNotReported")

    def wait_done(self, done, doing="", timeout=150):
        """The message the clock's report brings after a "...ing" one (untilReported()): page text `done`, or one of
        WORK_FINALS. Waited for before the next step - else its late arrival is read as the next step's message
        (2026-12-12)."""
        finals = (done,) + self.WORK_FINALS
        return wait(lambda: (lambda t: t if t and t != doing and any(PW().has(n, t) for n in finals) else None)(self.toast()), timeout, 0.3) or ""

    def click_until_done(self, selector, done, timeout=150):
        """A button whose work the clock goes on doing: (its first message, the one the clock's report brings)."""
        doing = self.click_msg(selector)
        return doing, self.wait_done(done, doing, timeout)

    def ask_answer(self, label, timeout=5000):
        """Press a button in the page's own question box (askBox)."""
        self.page.locator("#cf-buttons button", has_text=label).first.click(timeout=timeout)
        self.page.wait_for_timeout(300)

    def close(self):
        harvest(self.page)
        for p in self.ctx.pages:
            harvest(p)
        self.browser.close()


# ── the sections ──────────────────────────────────────────────────────────────
SECTIONS = []
# Sections that leave the clock factory-new (off the home Wi-Fi - put_back() can't reach it): last in
# their lane, whatever order they're defined in (2026-11-18: refusals after setup_and_restore found
# no clock).
LAST_IN_LANE = {"setup_and_restore"}


def section(fn):
    SECTIONS.append(fn)
    return fn


ONLY_PARTS = {}   # --only section.part: section -> the parts asked for (with what they need)


class Parts:
    """A section's named parts, each runnable alone: --only chains.24_hour runs that part
    and the parts it needs, nothing else (2026-11-11).

    Parts sharing a moment form a STAGE: its setup runs once (e.g. the clock at a
    Friday morning), its parts do their page steps and say what the clock's screen
    must show - expect() - or must not - expect_absent(); at the stage's end ONE watch
    of the screen checks them all (each slide passes once per round), instead of a
    wait per check."""

    def __init__(self, section):
        self.section, self.parts, self.stages, self.pending, self.stage_now = section, [], {}, [], None

    def stage(self, name, setup=None):
        """A moment the following parts share; setup() brings the clock there (once)."""
        self.stages[name] = setup
        return name

    def part(self, name, stage, needs=()):
        def reg(fn):
            self.parts.append((name, stage, tuple(needs), fn))
            return fn
        return reg

    def expect(self, label, pred, timeout=240):
        self.pending.append((label, pred, False, timeout))

    def expect_absent(self, label, pred):
        self.pending.append((label, pred, True, 0))

    ROUNDS_AHEAD = 4   # "must not show": absent from this many coming rounds ("every Nth round" rows included)

    def settle(self):
        """Everything the stage's parts expect, from the running clock's next rounds (2026-11-15):
        /state?rounds=N - its own round-building code with its live settings, events and day
        (MessageAggregator::upcomingRounds), instead of watching the slides go by in real time
        (37 of a run's 48 minutes). "Shows" = on a slide of the coming rounds - asked again until
        it is, up to the part's own time (a moment yet to come, e.g. midnight, still waits for it);
        "must not show" = on none of ROUNDS_AHEAD rounds, and still so 2 s later. That the coming
        rounds ARE what the screen shows is checked once a run (preview_matches_screen())."""
        if not self.pending:
            return
        want = [p for p in self.pending if not p[2]]
        absent = [p for p in self.pending if p[2]]
        n = self.ROUNDS_AHEAD

        def slides():
            return [s for r in clock_state_rounds(n) for s in r]
        found, last = {}, []

        def all_found():
            last[:] = slides()
            for label, pred, _, _ in want:
                if label not in found:
                    hit = next((s for s in last if s and pred(s)), None)
                    if hit:
                        found[label] = hit
            return len(found) == len(want)
        wait(all_found, max([p[3] for p in want] + [20]), 0.3)

        def strict_slides():   # for "must not show": a clock that does not answer is an error, not "none shown"
            return [s for r in rounds_reading(n) for s in r]

        def none_bad():
            return not any(pred(s) for _, pred, _, _ in absent for s in strict_slides() if s)
        gone = not absent or (wait(none_bad, 20, 0.3) and stays(none_bad, 2, 0.5))
        bad = {label: next((s for s in (strict_slides() if absent else []) if s and pred(s)), None) for label, pred, _, _ in absent}
        for label, _, is_absent, _ in self.pending:
            if is_absent:
                check(label, gone and not bad[label], bad[label] or "on none of the next %d rounds" % n)
            else:
                check(label, label in found, found.get(label) or last[-6:])
        self.pending = []

    def needed(self, names):
        """The asked parts and everything they need, in the order they were declared."""
        want, todo = set(), list(names)
        by = {p[0]: p for p in self.parts}
        while todo:
            n = todo.pop()
            if n not in by:
                raise SystemExit("no part %s.%s (--list)" % (self.section, n))
            if n not in want:
                want.add(n)
                todo += by[n][2]
        return [p for p in self.parts if p[0] in want]

    def run(self):
        asked = ONLY_PARTS.get(self.section)
        failed = set()   # parts that failed, or were skipped for it
        for name, stage, needs, fn in self.needed(asked) if asked else self.parts:
            # a part needs what the parts before it did (2026-12-06: omer_on ran after omer_off had failed and ended
            # in a KeyError - a second failure that said nothing): skipped, saying which one failed
            gone = [n for n in needs if n in failed]
            if gone:
                log("   · %s.%s skipped: it needs %s, which failed" % (self.section, name, ", ".join(gone)))
                failed.add(name)
                continue
            if stage != self.stage_now:
                self.settle()
                self.stage_now = stage
                if self.stages.get(stage):
                    log("   ~ %s" % stage)
                    self.stages[stage]()
            log("   · %s.%s" % (self.section, name))
            fails0 = sum(1 for r in results if not r[2])
            try:
                fn()
            except Exception as e:
                check("%s: part ran to the end" % name, False, "%s: %s" % (type(e).__name__, e))
                log(traceback.format_exc())
            if sum(1 for r in results if not r[2]) > fails0:
                failed.add(name)
        self.settle()


def clock_state():
    try:
        return json.loads(ctl("/state") or b"{}")
    except ValueError:
        return {}


def screen():
    return clock_state().get("screen", "")


def clock_state_rounds(n):
    """The clock's next n rounds, each a list of slides in the "screen" form (sim /state?rounds=n)."""
    try:
        return json.loads(ctl("/state?rounds=%d" % n) or b"{}").get("nextRounds", [])
    except ValueError:
        return []


def rounds_reading(n, timeout=20):
    """The clock's next n rounds for a check of ABSENCE ("must not show"): asked until it answers with some; none within
    `timeout` = an error saying so. An empty reply (ctl() gives b"" when the clock does not answer - clock_state_rounds()
    turns it into []) judged "the notice is gone" while the clock was not answering at all - a running clock always has
    slides to come ("Nothing heard is not fine", CLAUDE.md; resilience.py rounds_reading())."""
    def ask():
        b = ctl("/state?rounds=%d" % n)
        try:
            return (json.loads(b).get("nextRounds") or None) if b else None
        except ValueError:
            return None
    got = wait(ask, timeout, 0.25)
    if not got:
        raise RuntimeError("the clock's control port gave no rounds for %d s" % timeout)
    return got


def clock_state_reading(timeout=20):
    """/state of a clock that should be running, for a check made of it (one that holds when a value is ABSENT or
    different): asked until it answers; none within `timeout` = an error saying so, not {} read as "not that"."""
    got = wait(lambda: clock_state() or None, timeout, 0.25)
    if not got:
        raise RuntimeError("the clock's control port gave no /state for %d s" % timeout)
    return got


def section_failed_evidence(ui, name):
    """What the page looked like when a section ended with an error: its address, a screenshot, the last dialogs
    and console lines (2026-11-30: a select hung 30 s; the call log said only "attempting select option")."""
    try:
        pg = ui.page
        log("   evidence: page at %s; dialogs %s" % (pg.url, ui.dialogs[-3:]))
        try:   # its own thread and its frames over the last 15 s (FRAMES_JS), times in ms before now
            busy = pg.evaluate("""() => { const now = performance.now(), back = a => (a || []).filter(e => e[0] + e[1] > now - 15000)
                .map(e => [Math.round(now - e[0]), e[1]]);
              return {state: document.documentElement.dataset.ready, visible: document.visibilityState,
                      longTasks: back(window.__jcLong), frameGaps: back(window.__jcGaps),
                      otherThreadGaps: window.__jcWorkerGaps ? back(window.__jcWorkerGaps) : 'none'}; }""")
            log("   page busy (each [ms before now, lasting ms]): %s" % json.dumps(busy))
        except Exception as e:
            log("   (page busy not readable: %s)" % str(e)[:80])
        for line in list(ui.console)[-12:]:
            log("   console " + line)
        shot = OUT / ("failed_%s_%s.png" % (name, time.strftime("%H%M%S")))
        pg.screenshot(path=str(shot), timeout=5000)
        log("   screenshot: %s" % shot)
    except Exception as e:
        log("   (no evidence: %s: %s)" % (type(e).__name__, str(e)[:120]))


def preview_matches_screen(timeout=300):
    """Once a run, in real time: the clock's next round as its preview tells it (MessageAggregator::
    upcomingRounds - what Parts.settle() asks instead of watching) is what its screen then shows, slide by slide.
    Returns (True/False, detail)."""
    # The plan is taken INSIDE the simulated clock, before the very pass that starts the round
    # (/state?armPlan=1 -> "plannedRound"): asked from here, any change in time between the last question
    # and the round's start - the startup minutes' end, nightfall, candle lighting, a slide's "days before"
    # beginning - made a right round look wrong (2026-11-29, the user: no special case per kind of change).
    # (Before that, 2026-11-15: asked once right after a start, the calendar's download came in between.)
    # Slides the clock decided on but rightly did not show are counted by it (MessageAggregator::slidesSkipped):
    # one emptied before its turn, and a new order's first slide when it is the one just shown - that one was
    # uncounted, and in the startup minutes (the Wi-Fi slide opening every round) it looked like a missing slide
    # A round the clock's day changed in shows the new date from then on - rightly (docs/midnight.md): it can't be
    # compared with a plan made before midnight (2026-12-08, 00:00:16: planned '8 December', shown '9 December').
    # Such a round is not taken; the next one is.
    for _ in range(2):
        day0 = clock_today()
        result = _preview_round(timeout)
        if clock_today() == day0:
            return result
    return False, "the clock's day changed during two rounds running"


def _preview_round(timeout):
    emptied = lambda: clock_state().get("slidesSkipped", 0)   # a count, not the log line (the log level hides that)
    skips0 = emptied()
    ctl("/state?armPlan=1")
    pr = wait(lambda: json.loads(ctl("/state") or b"{}").get("plannedRound"), timeout, 0.2)
    if not pr:
        return False, "no new round in %d s" % timeout
    k = pr["round"]
    # What the screen showed in that round: the simulator's own record of every slide (/state?shownRound,
    # seen on each main-loop pass) once the round is over - polling "screen" from here missed a round's
    # first slide under a night run's load (2026-11-28)
    if not wait(lambda: clock_state().get("rounds", 0) > k, timeout, 0.5):
        return False, "the round did not end in %d s" % timeout
    shown = json.loads(ctl("/state?shownRound=%d" % k) or b"{}").get("shown", [])
    # A slide decided at the round's start may rightly go unshown: its content ran out before its turn (the
    # startup minutes ending, a time window closing - MessageAggregator skips it and says so, slotEmptied).
    # So: what was shown is the plan, in its order, less at most as many slides as the clock said it skipped.
    skipped = emptied() - skips0
    it = iter(pr["slides"])
    in_order = all(any(x == y for y in it) for x in shown)
    ok = shown == pr["slides"] or (in_order and 0 < len(pr["slides"]) - len(shown) <= skipped)
    return ok, {"planned": pr["slides"], "shown": shown, "skipped by the clock": skipped}

def light_settled(at_least=0):
    """The backlight's output (0..1, the simulator's PWM) once the clock's fade to a new
    level is over: unchanged for 2 s (after at_least seconds - room light is averaged)."""
    time.sleep(at_least)
    vals = []
    end = time.time() + 40
    while time.time() < end:
        vals.append(clock_state().get("backlight", -1))
        if len(vals) >= 5 and len(set(vals[-5:])) == 1:
            break
        time.sleep(0.5)   # pause-ok: a poll step until the value holds 5 readings
    return vals[-1]


def never_rounds(bad, n, timeout=240):
    """"Must not show" on the clock's screen: on none of its next n rounds (asked - /state?rounds,
    2026-11-15; watched in real time before), once the change has reached the clock (up to 20 s),
    and still so 2 s later. timeout: kept for the callers, unused."""
    def none_bad():
        return not any(s and bad(s) for r in rounds_reading(max(n, 2)) for s in r)   # no answer = an error, never "absent"
    return bool(wait(none_bad, 20, 0.3) and stays(none_bad, 2, 0.5))


def screen_shows(pred, timeout=60):
    """Until a slide pred() accepts is on the screen now or in its next rounds (asked -
    /state?rounds, 2026-11-15; watched in real time before); returns it (or None) - and the
    slides it last had coming."""
    seen = []

    def hit():
        seen[:] = [screen()] + [s for r in clock_state_rounds(Parts.ROUNDS_AHEAD) for s in r]
        return next((s for s in seen if s and pred(s)), None)
    t = wait(hit, timeout, 0.3)
    return t, seen


def problem_text(pg, which):
    """One problem of Settings' "Something is wrong" box, as the page shows it ("" when not listed) - its own
    `data-problem` entry, never the whole box: another section on the same clock may leave a problem of its own
    there, seen and rightly kept (2026-12-06: the name check read a failed install's "seen" note as its own)."""
    sel = '[data-problem="%s"]' % which   # "texts": in its own box (#kept-texts), the rest in #clock-problems
    return pg.inner_text(sel) if pg.locator(sel).count() and pg.is_visible(sel) else ""


def seen_tag(pg, which):
    """The occurrence number the page's "OK, seen" button for `which` carries (0: no button)."""
    sel = "#seen-" + which
    return int(pg.get_attribute(sel, "data-tag") or 0) if pg.locator(sel).count() else 0


REASONS_LAYOUT_JS = r"""() => {
  const list = document.querySelector('#cf-body .cf-list');
  const box = r => ({top: r.top, bottom: r.bottom, left: r.left, right: r.right});
  const rows = [...document.querySelectorAll('#cf-body [data-reason]')].map(e => ({...box(e.getBoundingClientRect()), text: e.textContent}));
  const btns = [...document.querySelectorAll('#cf-buttons button')].map(b => ({...box(b.getBoundingClientRect()), text: b.textContent}));
  const out = {rows, btns, vw: document.documentElement.clientWidth, vh: innerHeight, scrollW: document.documentElement.scrollWidth,
               title: document.getElementById('cf-title').textContent, modal: box(document.querySelector('#modal-confirm .modal-content').getBoundingClientRect())};
  if (list) {
    const cs = getComputedStyle(list), kids = [...list.children];
    out.list = {...box(list.getBoundingClientRect()), scrollH: list.scrollHeight, clientH: list.clientHeight, scrollW: list.scrollWidth, clientW: list.clientWidth,
                maxH: parseFloat(cs.maxHeight), overflowY: cs.overflowY, direction: cs.flexDirection};
    list.scrollTop = list.scrollHeight;   // to the end: the last reason must come into view
    const last = kids.length ? kids[kids.length - 1].getBoundingClientRect() : null, l2 = list.getBoundingClientRect();
    out.endInView = !!last && last.bottom <= l2.bottom + 1 && last.top >= l2.top - 1;
    list.scrollTop = 0;
  }
  return out;
}"""


def reasons_layout(pg, label, shown, expect_overflow=False):
    """The pop-up with the problem's reasons, measured in the browser (2026-12-22, the user: the reasons stood side by
    side - with 5 or 20 of them each would be a sliver): one under the other (each row starts below the one before it, all
    at one left edge), no sideways scroll, the list scrolling inside the pop-up when it is taller than its limit, the
    buttons in the window. `shown`: how many reasons the clock lists."""
    m = pg.evaluate(REASONS_LAYOUT_JS)
    rows, lst = m["rows"], m.get("list") or {}
    stacked = len(rows) == shown and all(rows[i]["top"] >= rows[i - 1]["bottom"] - 0.5 and abs(rows[i]["left"] - rows[0]["left"]) < 1
                                         and abs(rows[i]["right"] - rows[0]["right"]) < 1 for i in range(1, len(rows)))
    check("%s: the %d reasons stand one under the other (each below the one before, one left edge)" % (label, shown), stacked and lst.get("direction") == "column",
          [(round(r["top"]), round(r["bottom"]), round(r["left"]), round(r["right"])) for r in rows])
    check("%s: no sideways scrolling (page %d px, list %s of %s px, window %d)" % (label, m["scrollW"], lst.get("scrollW"), lst.get("clientW"), m["vw"]),
          bool(lst) and m["scrollW"] <= m["vw"] + 1 and lst["scrollW"] <= lst["clientW"] + 1 and all(r["right"] <= lst["right"] + 1 for r in rows), (m["scrollW"], lst))
    content = (rows[-1]["bottom"] - rows[0]["top"]) if rows else 0   # the rows with the gaps between them, as laid out (scrolled to the top)
    over = lst.get("scrollH", 0) > lst.get("clientH", 0) + 1
    check("%s: the list never grows past its limit (%s px), and scrolls inside the pop-up exactly when its rows are taller (%d px)" % (label, lst.get("maxH"), content),
          lst.get("clientH", 9e9) <= lst.get("maxH", 0) + 1 and lst.get("overflowY") == "auto" and over == (content > lst.get("maxH", 0) + 1), lst)
    if expect_overflow:   # the case itself must overflow, else the scroll checks prove nothing
        check("%s: the case is tall enough to scroll (%d px of rows in a %s px list)" % (label, content, lst.get("maxH")), over, lst)
        check("%s: scrolled to the end, the last reason is in view" % label, m.get("endInView") is True, lst)
    btn_in = all(b["top"] >= 0 and b["bottom"] <= m["vh"] and b["left"] >= 0 and b["right"] <= m["vw"] for b in m["btns"])
    check("%s: the pop-up and its buttons are inside the window (%d x %d), under the list" % (label, m["vw"], m["vh"]),
          bool(lst) and btn_in and bool(m["btns"]) and m["modal"]["top"] >= 0 and m["modal"]["bottom"] <= m["vh"] and all(b["top"] >= lst["bottom"] - 1 for b in m["btns"]),
          (m["btns"], m["modal"], lst.get("bottom")))
    return m


def reasons_popup_of(pg, which, how, label, expect_overflow=False):
    """Problem `which`'s "N different reasons" link, used (a click, or Enter on the focused link): the pop-up shows the clock's
    own record, row by row (text, how often, when last, the clock's order), Close is its only button (no 'OK, seen all'), it is
    measured in the window (reasons_layout); Close leaves the problem unseen."""
    link = '[data-problem="%s"] [data-reasons-link]' % which
    if how == "click":
        pg.click(link)
    else:
        pg.focus(link)
        pg.keyboard.press("Enter")
    opened(pg, "modal-confirm")
    now = problems_now().get(which) or {}
    rs = now.get("reasons") or []
    m = reasons_layout(pg, label, len(rs), expect_overflow)
    check("%s: its title says how many times; each row is a reason of the clock's record - its text, how often, when last, in the clock's order" % label,
          PW().has("problemReasonsTitle", m["title"], now.get("count"))
          and [r["text"] for r in m["rows"]] == [(PW().text("problemReasonMany", r["text"], r["count"], r["last"] or PW().text("problemTimeNotKnown")) if r["count"] > 1
                                                  else PW().text("problemReasonOnce", r["text"], r["last"] or PW().text("problemTimeNotKnown"))) for r in rs],   # (no time yet when it was found: "time not known")
          (m["title"], now.get("count"), [r["text"] for r in m["rows"]], [(r["text"], r["count"], r["last"]) for r in rs]))
    check("%s: Close is its only button (no 'OK, seen all')" % label, [b["text"] for b in m["btns"]] == ["Close"], [b["text"] for b in m["btns"]])
    pg.click("#cf-buttons button")
    check("%s: Close closes it, the problem is still listed and NOT seen (the clock's own mark, and the page's button)" % label,
          wait(lambda: not modal_open(pg, "modal-confirm"), 8) and problem_seen(which) is False and pg.is_visible("#seen-" + which),
          problem_seen(which))


def click_seen(pg, which):
    """Settings' "OK, seen" for problem `which` - after proving a "seen" for another occurrence is refused (the
    user, 2026-12-06: a page still showing an earlier occurrence must not mark a later one, never shown, as
    seen): sent as such a page sends it, the clock answers 409 in its words and the problem stays unseen."""
    tag = seen_tag(pg, which)
    code, said = api_post("/api/problems/seen", {"which": which, "tag": (tag + 1) & 0xFFFFFFFF or 1})
    said = said.decode("utf-8", "replace") if isinstance(said, bytes) else said   # api_post hands back the raw body (shown below)
    check("'OK, seen' for %s naming another occurrence: refused, saying why" % which,
          code == 409 and W().has("answerProblemChangedSinceShown", said), (code, said[:120]))
    check("... still listed, not seen (the clock's own mark)", problem_seen(which) is False, problem_seen(which))
    rec = problems_now().get(which) or {}
    pg.click("#seen-" + which)
    reasons = rec.get("reasons") or []
    if len(reasons) > 1:
        # several reasons: each on its own line before "OK, seen all" (the user, 2026-12-06)
        lines = pg.locator("#cf-body [data-reason]").all_inner_texts() if wait(lambda: pg.is_visible("#cf-body [data-reason]"), 5, 0.2) else []
        check("... %d reasons: each on its own line, with its count, before 'OK, seen all'" % len(reasons),
              len(lines) == len(reasons) and all(any(r["text"] in l and (r["count"] == 1 or str(r["count"]) in l) for l in lines) for r in reasons),
              (lines, [(r["text"], r["count"]) for r in reasons]))
        reasons_layout(pg, "'OK, seen' pop-up", len(reasons))   # (2026-12-22: they stood side by side)
        pg.click("#cf-buttons button:has-text(%s)" % json.dumps(PW().text("problemSeenAll")))


def seen_now(pg, which):
    """'OK, seen' taken: the clock's mark says seen and the page's button for it is gone (the problem's text
    can't say it - its button reads "OK, seen" before the click too)."""
    return problem_seen(which) is True and not pg.is_visible("#seen-" + which)


def kept_problem(which, clock):
    """Problem `which` as the clock keeps it in its files for after a restart (PROBLEMS_PATH, Problems.h): {} when
    none - written by the clock itself on a still screen."""
    f = clock.fs / "problems.json"
    try:
        recs = json.loads(read_clock_text(f)).get("problems", []) if f.exists() else []
    except ValueError:
        return {}   # being written (read mid-write) - asked again
    return next((p for p in recs if p.get("which") == which), {})


def problems_written(clock):
    """The problems the clock lists are the ones in its file, each as active / seen as listed (PROBLEMS_PATH, written on
    a still screen - Problems::loop()); a record seen and put right is gone from both."""
    f = clock.fs / "problems.json"
    try:
        kept = json.loads(read_clock_text(f)).get("problems", []) if f.exists() else []
    except ValueError:
        return False   # being written
    mark = lambda recs: {p["which"]: (bool(p.get("active")), bool(p.get("seen"))) for p in recs}
    return mark(kept) == mark(status().get("problems") or [])


def problem_seen(which):
    """The clock's "seen" mark for problem `which`: True / False, None when not listed."""
    p = problems_now().get(which)
    return bool(p["seen"]) if p else None


def convert(**body):
    code, b = api_post("/api/calendar/convert", body)
    return json.loads(b)


def clock_hebrew_year():
    """The clock's own Hebrew year now - from ITS date, not this PC's: after nightfall its Hebrew date is the
    next day's (on Erev Rosh Hashana: the next year). Its Gregorian date converted both ways (afterSunset),
    the one that is its Hebrew day and month taken (2026-11-30: a test reference read from the PC at one moment,
    the clock's at another - one class of fault, fixed through the clock's own answers)."""
    st = status()
    y, m, d = map(int, st["date"].split("-"))
    for after in (False, True):
        c = convert(**{"from": "g", "y": y, "m": m, "d": d, "afterSunset": after})
        if c.get("month") == st.get("todayHMonth") and c.get("d") == st.get("todayHDay"):
            return c["y"]
    return convert(**{"from": "g", "y": y, "m": m, "d": d})["y"]


def add_event(**kw):
    ev = {"name": "UIT", "hasG": False, "gD": 0, "gM": 0, "gY": 0, "hasJ": False, "jD": 0, "jMonth": "", "jY": "", "jYNum": 0,
          "isAdarII": False, "afterSunset": False, "type": "other", "icon": "", "warn": 0, "image": ""}
    ev.update(kw)
    code, b = api_post("/api/events/upsert", ev)
    return json.loads(b).get("id")


def store_events(*new):
    """Events the dialog would refuse (dates that don't match), stored the one way
    they can still get in: an import (it saves and warns). Keeps the others."""
    keep = events()
    for kw in new:
        ev = {"name": "UIT", "hasG": False, "gD": 0, "gM": 0, "gY": 0, "hasJ": False, "jD": 0, "jMonth": "", "jY": "", "jYNum": 0,
              "isAdarII": False, "afterSunset": False, "type": "other", "icon": "", "warn": 0, "image": ""}
        ev.update(kw)
        keep.append(ev)
    code, b = api_post("/api/events/import", keep)
    return json.loads(b)


def find_event(name):
    return next((e for e in events() if e["name"] == name), None)


def remove_test_events(prefix="UIT"):
    for e in events():
        if e["name"].startswith(prefix):
            http(HOME, "/api/events/delete", form={"id": e["id"]})
    http(HOME, "/api/events/empty-bin", data=b"")


def make_files():
    """Test inputs, made fresh each run: a photo, an animated GIF, a 4 s video, a non-picture."""
    from PIL import Image, ImageDraw
    d = OUT / "files"
    d.mkdir(exist_ok=True)
    im = Image.new("RGB", (400, 300))
    g = ImageDraw.Draw(im)
    for x in range(400):
        g.line([(x, 0), (x, 300)], fill=(x * 255 // 400, 90, 255 - x * 255 // 400))
    g.ellipse([120, 60, 280, 240], fill=(255, 220, 0))
    im.save(d / "photo.png")
    frames = []
    for k in range(6):
        f = Image.new("RGB", (120, 80), (20, 20, 40))
        ImageDraw.Draw(f).rectangle([k * 15, 20, k * 15 + 30, 60], fill=(255, 80, 0))
        frames.append(f)
    frames[0].save(d / "anim.gif", save_all=True, append_images=frames[1:], duration=100, loop=0)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=4:size=320x240:rate=25",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", str(d / "clip.mp4")], check=True)
    (d / "notapic.txt").write_text("not a picture", encoding="utf-8")
    return d


FILESDIR = [None]


def f(name):
    return str(FILESDIR[0] / name)


def choose_file(pg, button_selector, path, settle_after=True):
    """A file picked as a person does: the button, then the file in the browser's chooser. The page settled first -
    outside the chooser's wait (2026-12-10: the gate's own wait for the page, inside it, used up the chooser's 2 s
    on a page just reloaded after a restart). settle_after=False: the next step watches the work in progress."""
    page_settled(pg)
    with pg.expect_file_chooser() as fc:
        pg.click(button_selector)
    fc.value.set_files(path)
    if settle_after:
        page_settled(pg)


def press_range(pg, selector, keys):
    """A slider moved by keyboard (real input events, as a person using arrows / Home / End).
    Focused again before every key: when the page redraws the slider in between (a live save's
    answer arriving), the rest of the keys went nowhere - seen under a full run's load (2026-11-15)."""
    for k in keys:
        pg.focus(selector)
        pg.keyboard.press(k)
    page_settled(pg)


G_MAXDAYS = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
H_MONTHS = ["תשרי", "חשוון", "כסלו", "טבת", "שבט", "אדר", "ניסן", "אייר", "סיון", "תמוז", "אב", "אלול"]
H_MAXDAYS = {"תשרי": 30, "חשוון": 30, "כסלו": 30, "טבת": 29, "שבט": 30, "אדר": 30, "ניסן": 30, "אייר": 29, "סיון": 30, "תמוז": 29, "אב": 30, "אלול": 29}
ADAR_A, ADAR_B = "אדר א׳", "אדר ב׳"   # the event editor's Adar A / Adar B entries (their options' values - 2026-12-12)


def greg_words(g):
    """A Gregorian day as the Adar question writes it: "Friday, 23 February 2024" (the C locale's English names)."""
    day = datetime.date(g["y"], g["m"], g["d"])
    return "%s, %d %s %d" % (day.strftime("%A"), g["d"], day.strftime("%B"), g["y"])


def which_adar(pg, gval):
    """Plain Adar with a leap year: "Which Adar?" (the wording approved by the user, 2026-12-12) - on leaving the year
    box, not on picking the month; both days asked of the clock; Cancel takes no answer and marks the month; each
    answer is the month kept and converted; asked once per date; never for the 30th (only Adar A has it) or a common
    year; Save asks too, and its Cancel saves nothing."""
    no_question = lambda: not modal_open(pg, "modal-confirm")
    asked = lambda: modal_open(pg, "modal-confirm") and PW().text("whichAdarTitle") in pg.inner_text("#cf-title")
    day = lambda d, adar_b: convert(**{"from": "h", "y": 5784, "month": "אדר", "isAdarII": adar_b, "d": d})
    as_fields = lambda g: (str(g["d"]), str(g["m"]), str(g["y"]))
    a14, b14 = day(14, False), day(14, True)
    pg.select_option("#ev-j-m", "אדר")
    check("picking plain Adar asks nothing yet (the year may be about to change)", stays(no_question, 1))
    pg.click("#ev-j-y"); pg.click("#ev-name")
    check("plain Adar with a leap year, leaving the year box: 'Which Adar?'", wait(asked, 10),pg.inner_text("#modal-confirm") if modal_open(pg, "modal-confirm") else "no question")
    body = pg.inner_text("#cf-body")
    check("... names the year", PW().text("whichAdarBody", heb_num(784)) in body, body)
    labels = [pg.inner_text('#cf-buttons [data-choice="%s"]' % c) for c in ("adar-a", "adar-b")]
    check("... both days, each with its Gregorian day", labels == [PW().text("whichAdarButton", heb_num(14) + " אדר א׳", greg_words(a14)),
                                                                 PW().text("whichAdarButton", heb_num(14) + " אדר ב׳", greg_words(b14))], labels)
    # As drawn (the user: "the actual pixels the person sees"): the dash after the Hebrew day, on its right - or at
    # the start of the next line. Its first build drew the dash on the Hebrew's left (2026-12-12).
    drawn = pg.evaluate("""() => [...document.querySelectorAll('#cf-buttons [data-choice]')].map(b => {
        const t = b.firstChild, s = t.textContent, r = new Range(), box = (i, j) => { r.setStart(t, i); r.setEnd(t, j); return r.getBoundingClientRect(); };
        const dash = s.indexOf('—'), heb = s.search(/[\\u05d0-\\u05ea]/), hebEnd = s.lastIndexOf('\\u2069');
        const h = box(heb, hebEnd), d = box(dash, dash + 1);
        return {heb: [h.left, h.right, h.top], dash: [d.left, d.top], after: d.top > h.top + 2 || d.left >= h.right - 1};
    })""")
    check("... drawn as read: the dash on the Hebrew day's right (or the next line)", all(x["after"] for x in drawn), drawn)
    pg.click("#cf-buttons button:has-text('Cancel')")
    check("Cancel: no answer taken, the month marked", wait(no_question, 5) and pg.input_value("#ev-j-m") == "אדר"
          and "field-missing" in pg.get_attribute("#ev-j-m", "class"))
    pg.click("#ev-j-y"); pg.click("#ev-name")
    check("leaving the year box asks again", wait(asked, 10))
    pg.click('#cf-buttons [data-choice="adar-a"]')
    check("Adar A: the month list moves to Adar A, its day filled in", wait(lambda: no_question() and pg.input_value("#ev-j-m") == ADAR_A and gval() == as_fields(a14), 15, 0.2),
          (pg.input_value("#ev-j-m"), gval(), a14))
    pg.click("#ev-j-y"); pg.click("#ev-name")
    check("... leaving the year box again: not asked again", stays(no_question, 2))
    # The answer is in the month list for all to see (2026-12-12): another day typed stays in Adar A - nothing to ask
    pg.fill("#ev-j-d", "15"); pg.click("#ev-j-y"); pg.click("#ev-name")
    check("another day: no question, the list still Adar A, that day's date filled in",
          stays(no_question, 2) and wait(lambda: pg.input_value("#ev-j-m") == ADAR_A and gval() == as_fields(day(15, False)), 15, 0.2),
          (pg.input_value("#ev-j-m"), gval(), day(15, False)))
    # (the answer Adar B: which_adar_b(), on an event of its own)
    # a new date typed: 30 Adar
    pg.fill("#ev-j-d", "30"); pg.select_option("#ev-j-m", "אדר"); pg.click("#ev-j-y"); pg.click("#ev-name")
    check("30 Adar in a leap year: no question (only Adar A has it)", stays(no_question, 2))
    pg.fill("#ev-j-d", "14"); pg.fill("#ev-j-y", "5785"); pg.click("#ev-name")
    check("plain Adar in a common year: no question", stays(no_question, 2))
    pg.fill("#ev-j-d", "16"); pg.fill("#ev-j-y", "5784")
    pg.click("#modal-event button:has-text('Save')")
    check("Save with plain Adar and a leap year: asked first", wait(asked, 10))
    pg.click("#cf-buttons button:has-text('Cancel')")
    check("... Cancel: nothing saved, the editor stays open", wait(no_question, 5) and modal_open(pg) and not find_event("UIT Full"))


def which_adar_b(pg, new_event, save):
    """The answer Adar B, on a new event as a person enters one: 15 Adar 5784 typed with plain Adar -> asked -> Adar B:
    the month list moves to Adar B, its Gregorian day filled in, and it saves as Adar B."""
    asked = lambda: modal_open(pg, "modal-confirm") and PW().text("whichAdarTitle") in pg.inner_text("#cf-title")
    gval = lambda: (pg.input_value("#ev-g-d"), pg.input_value("#ev-g-m"), pg.input_value("#ev-g-y"))
    b15 = convert(**{"from": "h", "y": 5784, "month": "אדר", "isAdarII": True, "d": 15})
    new_event("UIT AdarB")
    pg.fill("#ev-j-d", "15"); pg.select_option("#ev-j-m", "אדר"); pg.fill("#ev-j-y", "5784"); pg.click("#ev-name")
    check("a new event, 15 Adar 5784 typed: 'Which Adar?'", wait(asked, 10))
    pg.click('#cf-buttons [data-choice="adar-b"]')
    check("Adar B: the month list moves to Adar B, its day filled in",
          wait(lambda: not modal_open(pg, "modal-confirm") and pg.input_value("#ev-j-m") == ADAR_B
               and gval() == (str(b15["d"]), str(b15["m"]), str(b15["y"])), 15, 0.2), (pg.input_value("#ev-j-m"), gval(), b15))
    pg.click(save)
    e = wait(lambda: find_event("UIT AdarB"), 15)
    check("... saved as 15 Adar B 5784", e and (e["jD"], e["jMonth"], e.get("isAdarII"), e["jYNum"]) == (15, "אדר", True, 5784), e)


def heb_num(n):
    if n <= 0:
        return ""
    hundreds = ["", "ק", "ר", "ש", "ת", "תק", "תר", "תש", "תת", "תתק"]
    tens = ["", "י", "כ", "ל", "מ", "נ", "ס", "ע", "פ", "צ"]
    units = ["", "א", "ב", "ג", "ד", "ה", "ו", "ז", "ח", "ט"]
    if n >= 1000:
        rest = n % 1000
        return units[n // 1000] + "׳" + (heb_num(rest) if rest else "")
    res = hundreds[n // 100]
    n %= 100
    if n in (15, 16):
        res += "טו" if n == 15 else "טז"
        n = 0
    res += tens[n // 10]
    res += units[n % 10]
    return res[:-1] + "״" + res[-1] if len(res) > 1 else res + "׳"


def open_event(pg, name, timeout=8):
    """The event dialog of the event called name, as a person opens it: typed into the search box, its
    result clicked. An event the page doesn't list yet (made behind its back): the page reloaded, as a
    person would (2026-12-03: was loadEvents() + editEvent() called in the page)."""
    def listed():
        if pg.evaluate("n => events.some(e => e.name === n)", name):
            return True
        pg.reload(wait_until="load")
        ready(pg, place=test_place())
        return None
    if not wait(listed, timeout, 0.5):
        raise RuntimeError("event %r not on the page" % name)
    if pg.locator("button.rail-item[data-view=calendar]").get_attribute("class").find("active") < 0:
        pg.click("button.rail-item[data-view=calendar]")
    pg.fill("#search-input", name)
    items = pg.locator("#search-results .search-item")
    names = lambda: [t.strip() for t in items.locator("bdi").all_inner_texts()]
    if not wait(lambda: name in names(), 5, 0.05):
        raise RuntimeError("event %r not found by the search box (%s)" % (name, names()))
    items.nth(names().index(name)).click()
    if not wait(lambda: modal_open(pg) and pg.input_value("#ev-name") == name, 2, 0.05):
        raise RuntimeError("the search result didn't open %r" % name)
    # ... and the page done with what opening it asked the clock (its picture, the date's conversion), as opened()
    # (2026-12-11, loop 1 pass 2: "the picture shows" looked before the picture's request was answered)
    page_settled(pg)


def modal_open(pg, mid="modal-event"):
    return "open" in (pg.get_attribute("#" + mid, "class") or "")


def opened(pg, mid="modal-event"):
    """A dialog just asked for (the + button, an event's link): open, and the page done with what opening it asked
    the clock (the date filled in, its conversion) - instead of a guessed pause."""
    wait(lambda: modal_open(pg, mid), 10, 0.05)
    page_settled(pg)


# ── the sections ──────────────────────────────────────────────────────────────
@section
def calendar_view(ui, clock):
    """Calendar: month arrows and list, Greg/Heb, Current Month, day rows, event chips, search, column split, message box."""
    pg = ui.page
    today = clear_of_midnight()
    st = status()
    add_event(name="UIT Chip", hasG=True, gD=20, gM=today.month, gY=1990, type="birthday", icon="🎂")
    add_event(name="UIT HebChip", hasJ=True, jD=10, jMonth=st["todayHMonth"], jYNum=5750, jY="תש״נ", type="other", icon="🗓️")
    ui.goto(HOME + "/")
    idx = lambda: pg.eval_on_selector("#month-select", "s => s.selectedIndex")
    rows = lambda: pg.locator(".dayrow").count()
    check("opens on this month", idx() == today.month - 1, idx())
    pg.locator("button.arrow").nth(1).click()
    check("› = next month", idx() == today.month % 12, idx())
    pg.locator("button.arrow").nth(0).click()
    pg.locator("button.arrow").nth(0).click()
    check("‹ ‹ = month before", idx() == (today.month - 2) % 12, idx())
    bad = []
    for i in range(12):
        pg.select_option("#month-select", str(i))
        if rows() != G_MAXDAYS[i] or idx() != i:
            bad.append((i, rows()))
    check("every Gregorian month from the list, with its days", not bad, bad)
    pg.click("text=Current Month")
    check("Current Month (Gregorian)", idx() == today.month - 1, idx())
    chip = pg.locator(".pill", has_text="UIT Chip")
    wait(lambda: chip.count() == 1, 10, 0.25)
    check("an event's chip on its day, with the age", chip.count() == 1 and "(%d)" % (today.year - 1990 - (1 if today.day < 20 else 0)) in chip.inner_text(), chip.all_inner_texts())
    chip.click()
    check("its chip opens it for editing", wait(lambda: modal_open(pg) and pg.input_value("#ev-name") == "UIT Chip" and pg.inner_text("#modal-title") == "Edit Event", 10))
    pg.click("#modal-event .close-x")
    check("✕ closes the dialog", not modal_open(pg))
    # Hebrew view
    pg.click("#btn-view-h")
    check("Heb: days in letters", wait(lambda: pg.locator(".daylbl").first.inner_text() == "א׳", 10), pg.locator(".daylbl").first.inner_text())
    bad = []
    for i in range(12):
        pg.select_option("#month-select", str(i))
        if rows() != H_MAXDAYS[H_MONTHS[i]]:
            bad.append((i, rows()))
    check("every Hebrew month from the list, with its days", not bad, bad)
    # the clock's Hebrew today now, and the page caught up with it (its status poll) - read at the section's
    # start it could be another day's: a restart or debug time just before (night runs, 2026-11-29)
    page_today = lambda: pg.evaluate("todayHebrew ? todayHebrew.month + '/' + todayHebrew.day : ''")
    wait(lambda: status().get("todayHDay") and page_today() == "%s/%s" % (status()["todayHMonth"], status()["todayHDay"]), 30, 0.5)
    st = status()
    pg.click("text=Current Month")
    check("Current Month (Hebrew) = the clock's Hebrew month", H_MONTHS[idx()] == st["todayHMonth"], (idx(), st.get("todayHMonth"), page_today()))
    check("today's row marked (Hebrew)", pg.locator(".dayrow.today .daylbl").inner_text() == heb_num(st["todayHDay"]),
          (pg.locator(".dayrow.today .daylbl").all_inner_texts(), st.get("todayHDay"), page_today()))
    hchip = pg.locator(".pill", has_text="UIT HebChip")
    # waited for, not looked at once: the month is redrawn when the page's status poll brings a new Hebrew today
    # (the wait above) - looked at in the middle of that, no chip yet (2026-11-30)
    check("a Hebrew-date event on its Hebrew day", wait(lambda: hchip.count() == 1, 10, 0.25), hchip.all_inner_texts())
    pg.locator("button.arrow").nth(1).click()
    check("› in Hebrew view", H_MONTHS[idx()] == H_MONTHS[(H_MONTHS.index(st["todayHMonth"]) + 1) % 12])
    pg.click("#btn-view-g")
    check("back to Gregorian: days in numbers", wait(lambda: pg.locator(".daylbl").first.inner_text() == "1", 10))
    ui.settings()
    check("the Settings tab", pg.is_visible("#view-settings") and not pg.is_visible("#view-calendar"))
    ui.calendar()
    check("the Calendar tab", pg.is_visible("#view-calendar") and not pg.is_visible("#view-settings"))
    pg.click("text=Current Month")
    clock_day = int(jget("/api/status")["date"][8:10])   # the clock's today, now - not the PC's at the section's start
    check("today's row marked (Gregorian)", pg.locator(".dayrow.today .daylbl").inner_text() == str(clock_day))   # (a run across midnight, 2026-11-21)
    # A day's row: a new event on that day
    pg.locator(".dayrow").nth(4).click()
    check("a day's row: new event on that day", wait(lambda: modal_open(pg) and pg.input_value("#ev-g-d") == "5" and pg.inner_text("#modal-title") == "New Event", 10))
    pg.locator("#modal-event button", has_text="Cancel").click()
    check("Cancel closes the dialog", not modal_open(pg))
    # Search
    pg.fill("#search-input", "UIT Ch")
    items = pg.locator("#search-results .search-item")
    check("search finds by name", wait(lambda: items.count() == 1, 10, 0.2) and "UIT Chip" in items.first.inner_text(), items.all_inner_texts())
    items.first.click()
    check("a result opens that event", wait(lambda: modal_open(pg) and pg.input_value("#ev-name") == "UIT Chip" and pg.input_value("#search-input") == "", 10))
    pg.keyboard.press("Escape")
    check("Escape closes the dialog", not modal_open(pg))
    pg.fill("#search-input", "UIT")
    check("search: several results", wait(lambda: pg.locator("#search-results .search-item").count() == 2, 10))
    pg.fill("#search-input", "zzqqxx")
    check("search: no match says so", wait(lambda: pg.inner_text("#search-results") == "No matches", 10))
    pg.locator("#search-results .search-item").click()
    pg.fill("#search-input", "")
    check("search cleared: list gone", wait(lambda: not pg.is_visible("#search-results"), 10))
    # Column split: dragged, remembered
    h = pg.locator(".cal-resizer").bounding_box()
    left0 = pg.locator("[data-cal-left]").bounding_box()["width"]
    pg.mouse.move(h["x"] + h["width"] / 2, h["y"] + 40)
    pg.mouse.down()
    pg.mouse.move(h["x"] + h["width"] / 2 + 150, h["y"] + 40, steps=8)
    pg.mouse.up()
    left1 = pg.locator("[data-cal-left]").bounding_box()["width"]
    check("column split dragged", left1 > left0 + 100, (left0, left1))
    ui.goto(HOME + "/")
    left2 = pg.locator("[data-cal-left]").bounding_box()["width"]
    check("column split remembered after a reload", abs(left2 - left1) < 5, (left1, left2))
    # A message: next to what was clicked (checked by every click_msg()); it stays; a click on it, or anywhere else,
    # closes it - on a real button's own message (2026-12-12, the user: not a made-up one): Settings' Refresh calendar
    ui.settings()
    _, said = ui.click_until_done("button[onclick='refreshCalendarData()']", "calendarRefreshed")
    check("a real message (Refresh calendar's, once the clock reports it done)", PW().has("calendarRefreshed", said), said)
    tb = pg.locator("#toast").bounding_box()
    check("... and stays (watched for 6 s, never gone)", stays(lambda: "show" in (pg.get_attribute("#toast", "class") or ""), 6))
    # A click on it goes through to what is under it - and closes it (2026-12-03: the click was the message's, lost)
    # a spot of the message with no control under it (below Refresh is Factory reset - a click must reach something
    # harmless); read from the page, its middle row left to right
    spot = pg.evaluate("""([x0, y, w]) => { for (let x = x0 + 4; x < x0 + w - 4; x += 4) {
        const e = document.elementFromPoint(x, y);
        if (e && e.id !== 'toast' && !e.closest('#toast') && !e.closest('button,input,select,textarea,a,label,[onclick]')) return [x, y]; }
        return null; }""", [tb["x"], tb["y"] + tb["height"] / 2, tb["width"]])
    check("... (a spot of it with nothing to press under it)", spot is not None, tb)
    cx, cy = spot or (tb["x"] + tb["width"] / 2, tb["y"] + tb["height"] / 2)
    under = pg.evaluate("([x, y]) => { const e = document.elementFromPoint(x, y); return e ? (e.closest('[id]') || e).id : '' }", [cx, cy])
    pg.evaluate("""() => { window.__clicked = null; document.addEventListener('click', e => {
        window.__clicked = (e.target.closest('[id]') || e.target).id; }, { capture: true, once: true }); }""")
    pg.mouse.click(cx, cy)
    got = wait(lambda: pg.evaluate("window.__clicked"), 2, 0.05)
    check("a click on it reaches what is under it (%s), not the message" % under, got and got == under and got != "toast", (got, under))
    check("... and closes it", wait(lambda: "show" not in (pg.get_attribute("#toast", "class") or ""), 2))
    # ... and the opposite (2026-12-12, the user): a click on the message right over a button that does something -
    # Factory reset, below Refresh. The click reaches that button (its question opens); Cancel leaves the clock as is
    check("the message again", PW().has("calendarRefreshed", ui.click_until_done("button[onclick='refreshCalendarData()']", "calendarRefreshed")[1]))
    tb = pg.locator("#toast").bounding_box()
    hit = pg.evaluate("""([x0, y0, w, h]) => { for (let y = y0 + 3; y < y0 + h - 3; y += 3) for (let x = x0 + 3; x < x0 + w - 3; x += 3) {
        const e = document.elementFromPoint(x, y);
        if (e && e.closest("button[onclick='factoryReset()']")) return [x, y]; }
        return null; }""", [tb["x"], tb["y"], tb["width"], tb["height"]])
    check("... (it lies over the Factory reset button)", hit is not None, tb)
    if hit:
        n0 = starts()
        pg.wait_for_timeout(600)   # pause-ok: a person's second click, over the page's 400 ms guard (as below)
        pg.mouse.click(*hit)
        check("a click on the message over Factory reset reaches the button: its question opens, the message closes",
              wait(lambda: modal_open(pg, "modal-confirm"), 5, 0.1) and "show" not in (pg.get_attribute("#toast", "class") or ""))
        ui.ask_answer("Cancel")
        check("... Cancel: the clock not reset (watched 3 s: no restart, still on the home Wi-Fi)",
              stays(lambda: starts() == n0 and not in_setup_mode(), 3, 0.5))
    check("another real message", PW().has("calendarRefreshed", ui.click_until_done("button[onclick='refreshCalendarData()']", "calendarRefreshed")[1]))
    pg.wait_for_timeout(600)   # (the click that showed a message doesn't close it: one over 400 ms later does); pause-ok: a person's second click, over the page's 400 ms guard
    pg.mouse.click(640, 12)   # the header bar: nothing there to open
    check("... so does a click anywhere else", wait(lambda: "show" not in (pg.get_attribute("#toast", "class") or ""), 10))
    # left alone: gone by itself after the page's time, not before (2026-12-12, the user: after a long time or a click)
    limit_s = pg.evaluate("MESSAGE_SHOW_MS") / 1000
    ui.click_until_done("button[onclick='refreshCalendarData()']", "calendarRefreshed")
    t0 = time.time()
    gone = wait(lambda: "show" not in (pg.get_attribute("#toast", "class") or ""), limit_s + 15, 0.5)
    took = time.time() - t0
    check("a message left alone goes away by itself after %d s, not before" % limit_s, gone and took >= limit_s - 2, round(took, 1))
    ui.calendar()
    # A click beside the dialog closes it
    pg.click("button.fab")
    opened(pg)
    pg.mouse.click(5, 450)
    check("a click beside the dialog closes it", wait(lambda: not modal_open(pg), 10))
    # Escape after typing: asks first (2026-12-03 - a typed event was gone with one key)
    pg.click("button.fab")
    pg.fill("#ev-name", "UIT Typed")
    pg.keyboard.press("Escape")
    asked = wait(lambda: modal_open(pg, "modal-confirm"), 2, 0.05)
    check("Escape after typing asks first", asked and PW().has("discardEvent", pg.inner_text("#cf-title")) and modal_open(pg),
          pg.inner_text("#cf-title") if asked else "no question")
    ui.ask_answer("Cancel")
    check("... Cancel: the dialog stays, with what was typed", modal_open(pg) and pg.input_value("#ev-name") == "UIT Typed")
    pg.mouse.click(5, 450)
    check("... a click beside it asks too", wait(lambda: modal_open(pg, "modal-confirm"), 2, 0.05) and modal_open(pg))
    ui.ask_answer("Close without saving")
    check("... Close without saving: closed, nothing saved", not modal_open(pg) and not find_event("UIT Typed"))
    # Save clicked twice: one event (2026-12-03 - each click sent it)
    pg.click("button.fab")
    pg.fill("#ev-name", "UIT Twice")
    pg.check("#ev-has-g")
    pg.dblclick("#btn-save")
    check("Save clicked twice: one event", wait(lambda: not modal_open(pg), 10, 0.1)
          and stays(lambda: len([e for e in events() if e["name"] == "UIT Twice"]) == 1, 2),
          [e["name"] for e in events() if e["name"] == "UIT Twice"])
    # "+": a new event starts on the clock's date - here its debug time, 40 days on - not the computer's (2026-12-03)
    ahead = (datetime.date.fromisoformat(jget("/api/status")["date"]) + datetime.timedelta(days=40)).isoformat()
    api_post("/api/debug/time", {"local": ahead + "T12:00"})
    seen = wait(lambda: pg.evaluate("clockDate") == ahead, 10, 0.1)   # (the page's status poll, every second)
    pg.click("button.fab")
    y, m, d = ahead.split("-")
    got = lambda: (pg.input_value("#ev-g-y"), pg.input_value("#ev-g-m"), pg.input_value("#ev-g-d"))
    check('"+": the clock\'s date, not the computer\'s (%s)' % ahead,
          seen and wait(lambda: modal_open(pg) and got() == (y, str(int(m)), str(int(d))), 2, 0.05), (got(), pg.evaluate("clockDate")))
    pg.keyboard.press("Escape")
    check("... closed untouched by Escape (no question)", wait(lambda: not modal_open(pg), 2, 0.05) and not modal_open(pg, "modal-confirm"))
    # Current Month and the today row: the clock's too (2026-12-05: the Gregorian view marked the computer's day)
    pg.click("text=Current Month")
    today_row = lambda: pg.locator(".dayrow.today .daylbl").all_inner_texts()
    check("Current Month / today's row (Gregorian): the clock's date, not the computer's (%s)" % ahead,
          wait(lambda: idx() == int(m) - 1 and today_row() == [str(int(d))], 2, 0.05), (idx(), today_row()))
    api_post("/api/debug/time", {"offset": 0})
    # The tests' own gate (ready()): acting on a page that isn't ready fails, saying so
    pg.evaluate("document.documentElement.dataset.ready = 'booting'; setTimeout(() => document.documentElement.dataset.ready = '1', 3500)")
    started, UI_STARTED[0] = UI_STARTED[0], 0.0   # (ACTION_MS, also when this runs in the cold start)
    try:
        pg.click("button.fab")
        raised = ""
    except AssertionError as e:
        raised = str(e)
    UI_STARTED[0] = started
    WAITS.pop()   # (the gate's own test - not a wait of the page)
    check("the tests' gate: a click on a page not ready fails, saying how long it really took",
          "before the page was ready" in raised and "ready after 3" in raised and not modal_open(pg), raised)
    remove_test_events()


@section
def event_editor(ui, clock):
    """Event dialog: every field, type, icon, both calendars, checks, save, edit, delete + Undo."""
    pg = ui.page
    ui.goto(HOME + "/")
    pg.click("button.fab")
    opened(pg)
    # name required
    pg.fill("#ev-name", "")
    check("no name: refused, field marked", "Enter a name" in ui.click_msg("#modal-event button:has-text('Save')") and "field-missing" in pg.get_attribute("#ev-name", "class"))
    pg.fill("#ev-name", "UIT Full")
    check("typing the name clears the mark", "field-missing" not in pg.get_attribute("#ev-name", "class"))
    # type -> icon
    want = {"birthday": "🎂", "wedding": "💍", "yahrzeit": "🕯️", "other": "🗓️"}
    got = {}
    for t in ["wedding", "yahrzeit", "other", "birthday"]:
        pg.select_option("#ev-type", t)
        got[t] = pg.input_value("#ev-icon")
    check("each type brings its icon", got == want, got)
    # icons
    got = []
    for o in pg.locator("#icon-quick-picker .icon-option").all():
        o.click()
        got.append((o.get_attribute("data-icon"), pg.input_value("#ev-icon"), "sel" in o.get_attribute("class")))
    check("each icon can be chosen", all(a == b and s for a, b, s in got), got)
    pg.fill("#ev-icon-custom", "★")
    check("own icon typed", pg.input_value("#ev-icon") == "★" and pg.locator("#icon-quick-picker .icon-option.sel").count() == 0)
    pg.fill("#ev-warn", "3")
    # Gregorian: every month, then 14 Mar 1990 -> Hebrew follows
    for m in range(13):
        pg.select_option("#ev-g-m", str(m))
    pg.fill("#ev-g-d", "14")
    pg.select_option("#ev-g-m", "3")
    pg.fill("#ev-g-y", "1990")
    # The page asks the clock for each conversion: waited for until shown (fixed 1 s waits before 2026-11-15)
    h = convert(**{"from": "g", "y": 1990, "m": 3, "d": 14})
    check("Gregorian typed: Hebrew filled in", wait(lambda: pg.input_value("#ev-j-m") == h["month"] and pg.input_value("#ev-j-d") == heb_num(h["d"])
          and pg.input_value("#ev-j-y") == heb_num(h["y"] - 5000), 15, 0.2), (pg.input_value("#ev-j-d"), pg.input_value("#ev-j-m"), pg.input_value("#ev-j-y"), h))
    check("typing a date ticks its calendar", pg.is_checked("#ev-has-g"))
    pg.check("#ev-as")
    h2 = convert(**{"from": "g", "y": 1990, "m": 3, "d": 14, "afterSunset": True})
    check("After sunset: the next Hebrew day", wait(lambda: pg.input_value("#ev-j-d") == heb_num(h2["d"]), 15, 0.2), (pg.input_value("#ev-j-d"), h2))
    pg.uncheck("#ev-as")
    check("After sunset off: back", wait(lambda: pg.input_value("#ev-j-d") == heb_num(h["d"]), 15, 0.2))
    # Hebrew side: every month of the list - Adar A and Adar B entries of their own since 2026-12-12
    for m in [""] + H_MONTHS + [ADAR_A, ADAR_B]:
        pg.select_option("#ev-j-m", m)
    # Adar B converts as Adar B (2026-11-16: it was once sent as Adar A - 14 Adar B 5784 got Purim Katan's date)
    gval = lambda: (pg.input_value("#ev-g-d"), pg.input_value("#ev-g-m"), pg.input_value("#ev-g-y"))
    pg.fill("#ev-j-d", "14"); pg.select_option("#ev-j-m", ADAR_B); pg.fill("#ev-j-y", "5784"); pg.click("#ev-name")
    want_b = convert(**{"from": "h", "y": 5784, "month": "אדר", "isAdarII": True, "d": 14})
    # ... and the fixed truth beside the clock's own answer: 14 Adar B 5784 is Purim, 24 March 2024 (2026-12-14, the
    # audit of 2026-12-13: compared only with the clock's conversion, a wrong conversion would pass on both sides)
    check("14 Adar B 5784: its Gregorian day filled in - 24 March 2024 (Purim 5784)",
          (want_b["d"], want_b["m"], want_b["y"]) == (24, 3, 2024)
          and wait(lambda: gval() == (str(want_b["d"]), str(want_b["m"]), str(want_b["y"])), 15, 0.2), (gval(), want_b))
    which_adar(pg, gval)
    # Hebrew typed in letters, normalized on leaving the field; Gregorian follows
    pg.uncheck("#ev-has-g")
    pg.fill("#ev-j-d", "כג")
    pg.select_option("#ev-j-m", "ניסן")
    pg.fill("#ev-j-y", "תשנ")
    pg.click("#ev-name")
    g = convert(**{"from": "h", "y": 5750, "month": "ניסן", "d": 23})
    gval = lambda: (pg.input_value("#ev-g-d"), pg.input_value("#ev-g-m"), pg.input_value("#ev-g-y"))
    # The page asks the clock - under a full run's load that took over the 1 s once waited here (2026-11-15)
    filled = wait(lambda: gval() == (str(g["d"]), str(g["m"]), str(g["y"])), 15, 0.2)
    check("Hebrew typed in letters, shown as letters", pg.input_value("#ev-j-d") == "כ״ג" and pg.input_value("#ev-j-y") == heb_num(750))
    check("Hebrew typed: Gregorian filled in", filled, (g, gval()))
    check("Gregorian box stays as set (off)", not pg.is_checked("#ev-has-g") and pg.is_checked("#ev-has-j"))
    pg.check("#ev-has-g")
    pg.click("#modal-event button:has-text('Save')")
    ui.wait_toast()
    e = wait(lambda: find_event("UIT Full"), 5)
    check("saved with every field", e and (e["gD"], e["gM"], e["gY"], e["jD"], e["jMonth"], e["jYNum"], e["type"], e["icon"], e["warn"], e["afterSunset"])
          == (g["d"], g["m"], g["y"], 23, "ניסן", 5750, "birthday", "★", 3, False), e)
    check("dialog closed after saving", wait(lambda: not modal_open(pg), 8))   # closed when the clock's answer reaches the page
    # The Hebrew day / year: arrows (and the keyboard's), counted as numbers, shown in letters;
    # what isn't a Hebrew day / year is refused, not dropped
    spin = lambda field, d: pg.click(".hspin:has(#%s) button[data-step='%d']" % (field, d))
    pg.click("button.fab")
    opened(pg)
    pg.fill("#ev-name", "UIT Spin")
    pg.fill("#ev-j-d", "טו"); pg.select_option("#ev-j-m", "ניסן"); pg.fill("#ev-j-y", "תשנ"); pg.click("#ev-name")
    page_settled(pg)
    spin("ev-j-d", 1)
    g16 = convert(**{"from": "h", "y": 5750, "month": "ניסן", "d": 16})
    check("Hebrew day ▴: 15 -> ט״ז, the Gregorian date follows", wait(lambda: pg.input_value("#ev-j-d") == "ט״ז" and pg.input_value("#ev-g-d") == str(g16["d"]), 15, 0.2),
          (pg.input_value("#ev-j-d"), pg.input_value("#ev-g-d"), g16))
    spin("ev-j-d", -1); spin("ev-j-d", -1)
    check("... ▾ twice: י״ד", pg.input_value("#ev-j-d") == "י״ד", pg.input_value("#ev-j-d"))
    spin("ev-j-y", 1)
    check("Hebrew year ▴: תשנ״א", pg.input_value("#ev-j-y") == "תשנ״א", pg.input_value("#ev-j-y"))
    spin("ev-j-y", -1)
    check("... ▾: תש״נ again", pg.input_value("#ev-j-y") == "תש״נ", pg.input_value("#ev-j-y"))
    pg.focus("#ev-j-d"); pg.keyboard.press("ArrowUp")
    check("the keyboard's ↑ in the day box: ט״ו", pg.input_value("#ev-j-d") == "ט״ו", pg.input_value("#ev-j-d"))
    for field, typed, words in [("ev-j-d", "מד", "is not a Hebrew day"), ("ev-j-d", "אט", "is not a Hebrew day")]:
        pg.fill("#" + field, typed)
        ui.clear_toast()
        pg.click("#ev-name")
        said = ui.wait_toast()
        check("%s typed in the %s box: red, says why" % (typed, "day" if field == "ev-j-d" else "year"),
              words in said and "field-missing" in (pg.get_attribute("#" + field, "class") or ""), said)
        said = ui.click_msg("#modal-event button:has-text('Save')")
        check("... and Save refuses it", PW().has("answerNotSavedBecause", said) and words in said and modal_open(pg) and not find_event("UIT Spin"), said)
        pg.fill("#" + field, "טו" if field == "ev-j-d" else "תשנ")
        pg.click("#ev-name")
    # A Gregorian year in the Hebrew year box: "Did you mean ...?" (that date in 2027 is in 5787)
    gd, gm = int(pg.input_value("#ev-g-d")), int(pg.input_value("#ev-g-m"))
    want = convert(**{"from": "g", "y": 2027, "m": gm, "d": gd})["y"]
    pg.fill("#ev-j-y", "2027")
    pg.click("#ev-name")
    check("2027 in the Hebrew year box: asks 'Did you mean %s?'" % heb_num(want - 5000),
          wait(lambda: modal_open(pg, "modal-confirm") and ("Did you mean " + heb_num(want - 5000)) in pg.inner_text("#cf-title"), 10), pg.inner_text("#cf-title"))
    ui.ask_answer("Cancel")
    check("... Cancel: left as typed, red", wait(lambda: pg.input_value("#ev-j-y") == "2027" and "field-missing" in (pg.get_attribute("#ev-j-y", "class") or ""), 10))
    pg.click("#modal-event button:has-text('Save')")
    check("... Save asks again", wait(lambda: modal_open(pg, "modal-confirm") and "Did you mean" in pg.inner_text("#cf-title"), 10))
    ui.clear_toast()
    ui.ask_answer("Cancel")
    said = ui.wait_toast()
    check("... Cancel: not saved, says why", PW().has("answerNotSavedBecause", said) and PW().has("looksGregorian", said) and not find_event("UIT Spin"), said)
    pg.click("#modal-event button:has-text('Save')")
    ui.ask_answer("Yes - " + heb_num(want - 5000))
    e = wait(lambda: find_event("UIT Spin"), 8)
    # the page closes the dialog when the clock's answer reaches it - after the clock saved (2026-12-01: checked
    # at the moment the event was on the clock, the dialog was still open; it closed right after). A dialog that
    # stays open still fails.
    check("... Yes: put in and saved as %d" % want, e and e["jYNum"] == want and wait(lambda: not modal_open(pg), 8),
          (e, "dialog open:", modal_open(pg)))
    # Dates that don't match. With a year on one side only, the other side is
    # not filled in by itself, so a slip can be typed (the user, 2026-11-07).
    save = "#modal-event button:has-text('Save')"
    def new_event(name):
        pg.click("button.fab")
        opened(pg)
        pg.fill("#ev-name", name)
    which_adar_b(pg, new_event, save)
    # only the Gregorian year: 14 Mar 1990 = 17 Adar; the Hebrew year cleared, day typed 20
    new_event("UIT OnlyG")
    pg.fill("#ev-g-d", "14"); pg.select_option("#ev-g-m", "3"); pg.fill("#ev-g-y", "1990")
    # the Hebrew side filled in by the conversion first (a fixed 1 s, until 2026-11-16: under load
    # the answer came after the slip was typed and overwrote it - the page now drops such answers)
    wait(lambda: pg.input_value("#ev-j-m") == "אדר" and pg.input_value("#ev-j-d") == heb_num(17), 15, 0.2)
    pg.fill("#ev-j-y", ""); pg.fill("#ev-j-d", "20"); pg.click("#ev-name")
    page_settled(pg)
    said = ui.click_msg(save)
    check("typed: Gregorian with year, Hebrew day wrong (no Hebrew year): refused", PW().has("dateMismatch", said) and "י״ז אדר" in said and modal_open(pg), said)
    pg.fill("#ev-j-d", "17"); pg.click("#ev-name")
    pg.click(save)
    e = wait(lambda: find_event("UIT OnlyG"), 15)   # was a fixed 1500 ms (2026-11-14)
    check("... corrected: saved", e and e["jD"] == 17 and e["jYNum"] == 0 and e["gY"] == 1990, e)
    # only the Hebrew year: 17 Adar 5750 = 14 Mar; the Gregorian year cleared, day typed 20
    new_event("UIT OnlyH")
    pg.fill("#ev-j-d", "17"); pg.select_option("#ev-j-m", "אדר"); pg.fill("#ev-j-y", "5750"); pg.click("#ev-name")
    wait(lambda: pg.input_value("#ev-g-y") == "1990" and pg.input_value("#ev-g-d") == "14", 15, 0.2)   # converted first
    pg.fill("#ev-g-y", ""); pg.fill("#ev-g-d", "20")
    page_settled(pg)
    said = ui.click_msg(save)
    check("typed: Hebrew with year, Gregorian day wrong (no Gregorian year): refused", PW().has("dateMismatch", said) and "14/3" in said and modal_open(pg), said)
    # ... the evening before (13 Mar): offers After sunset
    pg.fill("#ev-g-d", "13")
    page_settled(pg)
    ui.dialog_answer[0] = False
    n0 = len(ui.dialogs)
    said = ui.click_msg(save)
    check("... Gregorian = the evening before: offers After sunset (No = not saved)", any("After Sunset" in m for _, m in ui.dialogs[n0:]) and PW().has("dateMismatch", said) and modal_open(pg),
          (ui.dialogs[n0:], said))
    ui.dialog_answer[0] = True
    pg.click(save)
    e = wait(lambda: find_event("UIT OnlyH"), 15)   # was a fixed 1500 ms (2026-11-14)
    check("... Yes: saved with After sunset", e and e["afterSunset"] is True and e["gD"] == 13 and e["gY"] == 0, e)
    # no year at all: the clock checks the two can meet in some year (19-year cycle)
    def no_years(name, gd, gm, jd, jm):
        new_event(name)
        pg.fill("#ev-g-y", ""); pg.fill("#ev-j-y", "")
        pg.fill("#ev-g-d", str(gd)); pg.select_option("#ev-g-m", str(gm))
        pg.fill("#ev-j-d", str(jd)); pg.select_option("#ev-j-m", jm); pg.click("#ev-name")
        pg.check("#ev-has-g"); pg.check("#ev-has-j")
        page_settled(pg)
    no_years("UIT NoYearsBad", 5, 1, 5, "ניסן")
    said = ui.click_msg(save)
    check("typed: no years, January + Nisan (never the same day): refused, dialog open",
          W().has("answerDateMismatchNeverSameDay", said) and "ה׳ ניסן" in said and modal_open(pg) and not find_event("UIT NoYearsBad"), said)
    pg.locator("#modal-event button", has_text="Cancel").click()
    no_years("UIT NoYears", 14, 3, 20, "אדר")
    pg.click(save)
    e = wait(lambda: find_event("UIT NoYears"), 15)   # was a fixed 1500 ms (2026-11-14)
    check("typed: no years, 14 March + 20 Adar (meet in some years): saved", e and (e["gD"], e["gM"], e["jD"], e["jMonth"]) == (14, 3, 20, "אדר"), e)
    # Stored that way (an Excel import saves and warns): a wrong day, a wrong year
    r = store_events(dict(name="UIT Mismatch", hasG=True, gD=14, gM=3, gY=1990, hasJ=True, jD=h["d"] + 3, jMonth=h["month"], jYNum=5750, jY="תש״נ"),
                     dict(name="UIT WrongYear", hasG=True, gD=14, gM=3, gY=1990, hasJ=True, jD=h["d"], jMonth=h["month"], jYNum=5751, jY="תשנ״א"))
    check("an import stores mismatched dates, with a warning each", r.get("saved") and len(r.get("warnings", [])) == 2, r)
    add_event(name="UIT Sunset", hasG=True, gD=14, gM=3, gY=1990, hasJ=True, jD=h2["d"], jMonth=h2["month"], jYNum=5750, jY="תש״נ")
    for name, what in [("UIT Mismatch", "a wrong day"), ("UIT WrongYear", "a wrong year")]:
        open_event(pg, name)
        said = ui.click_msg(save)
        check("stored with %s: Save refused" % what, PW().has("dateMismatch", said) and modal_open(pg), said)
        pg.locator("#modal-event button", has_text="Cancel").click()
    e = find_event("UIT Sunset")
    check("the clock ticks After sunset itself for an evening Hebrew date", e and e["afterSunset"] is True, e)
    pg.click("button.fab")
    opened(pg)
    pg.fill("#ev-name", "UIT NoCal")
    pg.uncheck("#ev-has-g")
    pg.uncheck("#ev-has-j")
    pg.check("#ev-has-j")
    pg.uncheck("#ev-has-j")
    check("nothing ticked: says to tick a calendar", "Tick Gregorian, Hebrew or both" in ui.click_msg("#modal-event button:has-text('Save')")
          and find_event("UIT NoCal") is None)
    pg.locator("#modal-event button", has_text="Cancel").click()
    # Incomplete: a calendar ticked with no month
    pg.click("button.fab")
    opened(pg)
    pg.fill("#ev-name", "UIT Half")
    pg.fill("#ev-j-d", "5")
    pg.select_option("#ev-j-m", "ניסן")
    page_settled(pg)
    pg.select_option("#ev-g-m", "0")
    pg.check("#ev-has-g")
    page_settled(pg)
    check("a ticked calendar without a month: refused", "incomplete" in ui.click_msg("#modal-event button:has-text('Save')") and find_event("UIT Half") is None)
    pg.locator("#modal-event button", has_text="Cancel").click()
    # Edit: rename, save
    open_event(pg, "UIT Full")
    pg.fill("#ev-name", "UIT Full Renamed")
    pg.fill("#ev-warn", "0")
    pg.click("#modal-event button:has-text('Save')")
    ui.wait_toast()
    e = wait(lambda: find_event("UIT Full Renamed"), 5)
    check("edit: renamed, same event", e and find_event("UIT Full") is None and e["warn"] == 0, e)
    # Delete: askBox Cancel, then Delete, then Undo
    open_event(pg, "UIT Full Renamed")
    pg.click("#btn-del")
    check("Delete asks first", wait(lambda: modal_open(pg, "modal-confirm") and "UIT Full Renamed" in pg.inner_text("#cf-title"), 10), pg.inner_text("#cf-title"))
    ui.ask_answer("Cancel")
    check("... Cancel: kept", find_event("UIT Full Renamed") is not None and modal_open(pg))
    pg.click("#btn-del")
    opened(pg, "modal-confirm")
    ui.ask_answer("Delete")
    check("... Delete: gone, in the recycle bin", wait(lambda: find_event("UIT Full Renamed") is None
          and any(x["name"] == "UIT Full Renamed" for x in jget("/api/events/deleted")), 15, 0.2))
    pg.locator("#toast button", has_text="Undo").click()
    check("Undo brings it back", wait(lambda: find_event("UIT Full Renamed") is not None and not any(x["name"] == "UIT Full Renamed" for x in jget("/api/events/deleted")), 15))   # was a fixed 1000 ms (2026-11-14)
    # A save that never gets its answer (the Wi-Fi gone on its way - held here): the page says so in plain words
    # once its limit is up, the dialog stays open with what was typed (2026-12-12, the user)
    limit_s = pg.evaluate("ACTION_ANSWER_MAX_MS") / 1000
    new_event("UIT NoAnswer")
    pg.fill("#ev-g-d", "7"); pg.select_option("#ev-g-m", "5"); pg.fill("#ev-g-y", "1990")
    page_settled(pg)   # its Hebrew date converted first
    pg.route("**/api/events/upsert", lambda route: None)   # held: never sent on, never answered
    with during_request():   # the overlap on purpose: the save stays open until the page gives it up
        pg.click("#modal-event button:has-text('Save')")
        check("... (the save on its way, held)", bool(open_requests(pg)), open_requests(pg))
        said = wait(lambda: (lambda t: t if PW().has("noAnswerInTime", t) else None)(ui.toast()), limit_s + 20, 0.5)
    check("a save with no answer: said plainly after %d s, the dialog still open, nothing saved" % limit_s,
          said and modal_open(pg) and pg.input_value("#ev-name") == "UIT NoAnswer" and not find_event("UIT NoAnswer"), (said, ui.toast()))
    pg.unroute("**/api/events/upsert")
    pg.locator("#modal-event button", has_text="Cancel").click()
    remove_test_events()

@section
def event_pictures(ui, clock):
    """An event's picture: add, zoom, move, replace, remove, a video's moment, the library, a bad file."""
    pg = ui.page
    ui.goto(HOME + "/")
    lib0 = {x["id"] for x in jget("/api/images/list")}
    pg.click("button.fab")
    opened(pg)
    pg.fill("#ev-name", "UIT Pic")
    pg.check("#ev-has-g")
    choose_file(pg, "#ev-photo-empty", f("photo.png"))
    # after a file is chosen: waited for, not one look after choose_file's pause (2026-12-02, see clock_pictures)
    check("a photo: shown, with zoom / replace / remove",
          wait(lambda: pg.is_visible("#ev-photo-canvas") and pg.is_visible("#ev-photo-zoom") and pg.is_visible("#ev-photo-change")
               and pg.is_visible("#ev-photo-remove") and not pg.is_visible("#ev-photo-empty"), 10, 0.2))
    px = lambda: pg.evaluate("Array.from(el('ev-photo-canvas').getContext('2d').getImageData(0,0,PHOTO_W,PHOTO_H).data.slice(0, 4000)).join(',')")
    a = px()
    press_range(pg, "#ev-photo-zoom", ["ArrowRight"] * 30)
    b = px()
    check("zoom changes the picture", a != b and pg.evaluate("photo.zoom") > 1.2, pg.evaluate("photo.zoom"))
    box = pg.locator("#ev-photo-canvas").bounding_box()
    pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    pg.mouse.down()
    pg.mouse.move(box["x"] + box["width"] / 2 + 25, box["y"] + box["height"] / 2 + 15, steps=5)
    pg.mouse.up()
    check("dragging moves the picture in the frame", px() != b and (pg.evaluate("photo.ox") != 0 or pg.evaluate("photo.oy") != 0))
    choose_file(pg, "#ev-photo-change", f("anim.gif"))
    check("✎ replaces it (a GIF: its first picture)", wait(lambda: pg.evaluate("!!photo.img && photo.img.naturalWidth === 120"), 10, 0.2))
    pg.click("#ev-photo-remove")
    check("✕ removes it", pg.is_visible("#ev-photo-empty") and not pg.is_visible("#ev-photo-canvas"))
    choose_file(pg, "#ev-photo-empty", f("notapic.txt"))
    check("not a picture: says so in the dialog", wait(lambda: "not a picture or video" in pg.inner_text("#ev-photo-msg"), 10, 0.2),
          pg.inner_text("#ev-photo-msg"))
    # A video: the picture is the moment shown
    choose_file(pg, "#ev-photo-empty", f("clip.mp4"))
    trim = "#ev-photo-trim"
    check("a video: its player shows, the message is gone", wait(lambda: pg.is_visible(trim + " video") and not pg.is_visible("#ev-photo-msg"), 15, 0.2))
    t = lambda: pg.evaluate("document.querySelector('#ev-photo-trim video').currentTime")
    for a_, want in [("+1", 1.0), ("+0.1", 1.1), ("-0.1", 1.0), ("-1", 0.0)]:
        pg.click(trim + ' button[data-a="%s"]' % a_)
        check("video %s s" % a_, wait(lambda: abs(t() - want) < 0.05, 10), t())
    pg.fill(trim + " .trim-time", "0:02.5")
    pg.press(trim + " .trim-time", "Enter")
    check("a typed moment (0:02.5 + Enter)", wait(lambda: abs(t() - 2.5) < 0.05, 10), t())
    press_range(pg, trim + " .trim-bar input", ["ArrowLeft"] * 50)
    check("the moment slider", wait(lambda: t() < 2.4, 10), t())
    pg.click(trim + ' button[data-a="play"]')
    pg.wait_for_timeout(700)   # pause-ok: the video plays for a moment
    playing = not pg.evaluate("document.querySelector('#ev-photo-trim video').paused")
    pg.click(trim + ' button[data-a="play"]')
    check("▶ plays, ❚❚ stops", playing and pg.evaluate("document.querySelector('#ev-photo-trim video').paused"))
    check("the picture is the moment shown", wait(lambda: pg.evaluate("!!photo.img && photo.changed"), 10))
    pg.click("#modal-event button:has-text('Save')")
    e = wait(lambda: find_event("UIT Pic"), 15)   # was a fixed 2000 ms (2026-11-14)
    lib1 = {x["id"] for x in jget("/api/images/list")}
    check("saved: the picture went to the clock's library", e and e["image"] and e["image"] in lib1 and e["image"] not in lib0, (e, lib1 - lib0))
    code, bmp = http(HOME, "/api/images/get?id=" + (e or {}).get("image", "x"), raw=True)
    ph = jget("/api/limits")["pictureMaxH"]; pw = round(ph * 3 / 4)
    check("... as tall as the clock's window shows a picture (%dx%d)" % (pw, ph), code == 200 and bmp[:2] == b"BM"
          and int.from_bytes(bmp[18:22], "little") == pw and abs(int.from_bytes(bmp[22:26], "little", signed=True)) == ph,
          (int.from_bytes(bmp[18:22], "little"), int.from_bytes(bmp[22:26], "little", signed=True)))
    # The library: another event uses the same picture
    pg.click("button.fab")
    opened(pg)
    pg.fill("#ev-name", "UIT Pic2")
    pg.check("#ev-has-g")
    pg.click("text=Library")
    items = pg.locator("#ev-gallery .gal-item")
    check("Library lists the clock's pictures", wait(lambda: items.count() == len(lib1), 15, 0.2), (items.count(), len(lib1)))
    pg.click("text=Library")
    check("Library again closes it", not pg.is_visible("#ev-gallery"))
    pg.click("text=Library")
    # by its id, never its place: the clock's list has no fixed order (2026-12-05: a place counted
    # from the test's own fetch of the list was another picture in the page's)
    item = pg.locator('#ev-gallery .gal-item[data-picture="%s"]' % e["image"])
    wait(lambda: item.count() == 1, 15, 0.2)
    item.click()
    check("a library picture chosen", wait(lambda: pg.evaluate("photo.imageId") == e["image"] and not pg.is_visible("#ev-gallery"), 10, 0.2))
    pg.click("#modal-event button:has-text('Save')")
    e2 = wait(lambda: find_event("UIT Pic2"), 15)   # was a fixed 1500 ms (2026-11-14)
    check("... saved: the same picture, not a copy", e2 and e2["image"] == e["image"] and {x["id"] for x in jget("/api/images/list")} == lib1)
    # Settings > Pictures: every event picture, with the events that use it
    def pic_tile():
        ui.settings()
        return pic_tile_here()
    def pic_tile_here():
        lib = jget("/api/images/list")
        tiles = pg.locator("#evpic-grid .builtin-item")
        wait(lambda: tiles.count() == len(lib), 10, 0.3)
        tile = pg.locator('#evpic-grid .builtin-item[data-picture="%s"]' % e["image"])   # by its id, never its place
        page_settled(pg)   # the list is redrawn from the clock's answer
        return lib, tiles, (tile.inner_text().splitlines() if tile.count() == 1 else [])
    lib, tiles, lines = pic_tile()
    room = pg.inner_text("#evpic-room")
    names = [l.split(" ", 1)[1] for l in lines if " " in l]   # "<type icon> <name>"
    check("Settings > Pictures lists every event picture", tiles.count() == len(lib), (tiles.count(), len(lib)))
    check("... ours with both its events, each with its type's icon", "UIT Pic" in names and "UIT Pic2" in names
          and any(l.endswith(" UIT Pic") and not l[0].isalnum() for l in lines), lines)
    per = sum(x["bytes"] for x in lib) / len(lib)
    check("... how many pictures, next to the header", room == "%d picture%s" % (len(lib), "" if len(lib) == 1 else "s"), room)
    bl = jget("/api/builtin/list")
    ev_b, ic_b = sum(x["bytes"] for x in lib), bl["usedBytes"]
    # The clock's free room changes all the time (its log is written): the page's numbers must fit what the clock
    # said in the moments around the page's own reading - read right before and right after the page loads it
    # again (2026-12-01: read once, seconds after the page did, it was one picture off the page's: 105;
    # 2026-12-04: the bar the same - 1.69 % drawn, 1.88 % from a reading ~170 KB of log later).
    l0 = jget("/api/images/room")["leftBytes"]
    ui.settings()   # Settings pressed again: the page reads its pictures and room again, as for a person
    page_settled(pg)
    l1 = jget("/api/images/room")["leftBytes"]
    bar_ev = wait(lambda: pg.evaluate("parseFloat(el('st-bar-ev').style.width)"), 5, 0.1)
    part = lambda free: 100 * ev_b / (ev_b + ic_b + free)   # less free room = a bigger part
    check("the space bar: the event pictures' part as the clock says",
          bar_ev is not None and part(max(l0, l1)) - 0.05 <= bar_ev <= part(min(l0, l1)) + 0.05,
          (bar_ev, ev_b, ic_b, "clock free before/after:", l0, l1))
    shown = pg.inner_text("#st-free")
    fits = {int(v // per) for v in range(min(l0, l1), max(l0, l1) + 1, 256)} | {int(l0 // per), int(l1 // per)}
    check("... free, and about how many more pictures", any(("about %d more pictures" % n) in shown for n in fits),
          (shown, "clock before/after:", l0, l1))
    drawn = wait(lambda: pg.evaluate("id => { const c = document.querySelector('#evpic-grid [data-picture=\"' + id + '\"] canvas'); return !!c && Array.from(c.getContext('2d').getImageData(0,0,PHOTO_W,PHOTO_H).data).some((v, j) => j % 4 != 3 && v > 0); }", e["image"]), 10, 0.3)
    check("... the picture itself drawn", drawn)
    # A name opens its event over Settings; Cancel / Save / Delete leave you on Settings
    link = lambda n: pg.locator("#evpic-grid a[data-open-event]", has_text=n).first
    on_settings = lambda: pg.is_visible("#view-settings") and not pg.is_visible("#view-calendar")
    link("UIT Pic2").click()
    check("a name opens that event", wait(lambda: modal_open(pg) and pg.input_value("#ev-name") == "UIT Pic2", 10), pg.input_value("#ev-name"))
    pg.locator("#modal-event button", has_text="Cancel").click()
    check("... Cancel: back on Settings", wait(lambda: not modal_open(pg) and on_settings(), 10))
    link("UIT Pic2").click()
    opened(pg)
    pg.fill("#ev-name", "UIT Pic2 Renamed")
    pg.click("#modal-event button:has-text('Save')")
    check("... Save: back on Settings, the new name listed", wait(lambda: not modal_open(pg) and on_settings() and link("UIT Pic2 Renamed").count() == 1, 10, 0.3)
          and find_event("UIT Pic2 Renamed"))
    link("UIT Pic2 Renamed").click()
    opened(pg)
    pg.click("#btn-del")
    ui.ask_answer("Delete")
    got = {"lines": []}
    def deleted_listed():
        got["lines"] = pic_tile_here()[2]
        return any(l.endswith("UIT Pic2 Renamed (deleted)") for l in got["lines"])
    check("... Delete: back on Settings, the event listed as (deleted)", wait(deleted_listed, 15, 0.3) and on_settings() and wait(lambda: not modal_open(pg), 8),
          got["lines"])
    http(HOME, "/api/events/restore", form={"id": e2["id"]})
    ui.calendar()
    # Opening an event with a picture shows it
    open_event(pg, "UIT Pic")
    check("an event's picture shows when it's opened", pg.is_visible("#ev-photo-canvas") and pg.evaluate("photo.imageId") == e["image"])
    pg.click("#ev-photo-remove")
    pg.click("#modal-event button:has-text('Save')")
    check("picture removed and saved: the event has none", wait(lambda: find_event("UIT Pic")["image"] == "", 15))   # was a fixed 1500 ms (2026-11-14)
    remove_test_events()
    check("pictures no event uses leave the library", wait(lambda: e["image"] not in {x["id"] for x in jget("/api/images/list")}, 15, 0.3))


@section
def recycle_bin(ui, clock):
    """Deleted events: listed, Restore one, tick + Restore selected, Restore all, Empty recycle bin."""
    pg = ui.page
    remove_test_events()
    ids = [add_event(name="UIT Bin%d" % i, hasG=True, gD=i + 1, gM=3) for i in range(4)]
    for i in ids:
        http(HOME, "/api/events/delete", form={"id": i})
    ui.goto(HOME + "/")
    ui.settings()
    rows = pg.locator("#bin-list .frow")
    wait(lambda: rows.count() == 4, 10, 0.2)
    check("Deleted events lists them, newest first", rows.count() == 4 and "UIT Bin3" in rows.first.inner_text(), rows.all_inner_texts())
    check("... with their dates", "4.3" in rows.first.inner_text())
    check("Restore selected: off until something is ticked", pg.is_disabled("#bin-restore-sel"))
    pg.locator('#bin-list [data-restore="%s"]' % ids[0]).click()
    check("Restore (one)", wait(lambda: find_event("UIT Bin0") is not None and rows.count() == 3, 10, 0.2), rows.count())
    pg.check('#bin-list [data-bin-sel="%s"]' % ids[1])
    pg.check('#bin-list [data-bin-sel="%s"]' % ids[2])
    pg.uncheck('#bin-list [data-bin-sel="%s"]' % ids[2])
    pg.check('#bin-list [data-bin-sel="%s"]' % ids[2])
    pg.click("#bin-restore-sel")
    check("Restore selected (two)", wait(lambda: find_event("UIT Bin1") and find_event("UIT Bin2") and rows.count() == 1, 8), (rows.count(), [e["name"] for e in events() if "Bin" in e["name"]]))
    pg.click("#bin-restore-all")
    check("Restore all", wait(lambda: find_event("UIT Bin3") and jget("/api/events/deleted") == [] and "Empty" in pg.inner_text("#bin-list"), 10, 0.3))
    check("an empty bin: its buttons are off", pg.is_disabled("#bin-restore-all") and pg.is_disabled("#bin-empty"))
    for i in ids[:2]:
        http(HOME, "/api/events/delete", form={"id": i})
    ui.settings()
    wait(lambda: pg.locator("#bin-list .frow").count() == 2, 10, 0.2)
    pg.click("#bin-empty")
    check("Empty recycle bin asks first", modal_open(pg, "modal-confirm"))
    ui.ask_answer("Cancel")
    check("... Cancel: still there", len(jget("/api/events/deleted")) == 2)
    pg.click("#bin-empty")
    ui.ask_answer("Empty recycle bin")
    check("... emptied", wait(lambda: jget("/api/events/deleted") == [] and "Empty" in pg.inner_text("#bin-list"), 10, 0.3))
    remove_test_events()


@section
def display_settings(ui, clock):
    """Display: room light on/off, both double sliders, learning, fixed brightness (slider + number), message mode, dwell, speed."""
    pg = ui.page
    ui.goto(HOME + "/")
    ui.settings()
    c = cfg()
    if not c["useLightSensor"]:
        pg.click("#cfg-use-sensor + .sl")
    check("Adjust to room light on: its sliders show", wait_cfg("useLightSensor", True) and pg.is_visible("#dr-bright") and not pg.is_visible("#cfg-bright-s"))
    lo, hi = "#dr-bright input >> nth=0", "#dr-bright input >> nth=1"
    press_range(pg, lo, ["Home"] + ["ArrowRight"] * 7)
    check("faintest brightness", wait_cfg("nightPct", 7.0), cfg()["nightPct"])
    check("... its label", pg.inner_text("#dr-bright-lbl").startswith("7%"), pg.inner_text("#dr-bright-lbl"))
    press_range(pg, hi, ["End"] + ["ArrowLeft"] * 10)
    check("brightest", wait_cfg("dayPct", 90.0), cfg()["dayPct"])
    press_range(pg, lo, ["End"])
    check("the handles can't cross", wait(lambda: float(pg.eval_on_selector(lo, "e => e.value")) <= float(pg.eval_on_selector(hi, "e => e.value")), 10))
    press_range(pg, lo, ["Home"] + ["ArrowRight"] * 5)
    rlo, rhi = "#dr-room input >> nth=0", "#dr-room input >> nth=1"
    press_range(pg, rlo, ["Home"] + ["ArrowRight"] * 4)
    press_range(pg, rhi, ["End"] + ["ArrowLeft"] * 20)
    check("room light: dark and light ends", wait_cfg("roomDarkPct", 4.0) and wait_cfg("roomLightPct", 80.0), (cfg()["roomDarkPct"], cfg()["roomLightPct"]))
    was = cfg()["learnRoomLight"]
    pg.click("#cfg-learn-room + .sl")
    check("Learn room light switched", wait_cfg("learnRoomLight", not was))
    pg.click("#cfg-learn-room + .sl")
    check("... and back", wait_cfg("learnRoomLight", was))
    pg.click("#cfg-use-sensor + .sl")
    check("Adjust to room light off: one fixed brightness", wait_cfg("useLightSensor", False) and pg.is_visible("#cfg-bright-s") and not pg.is_visible("#dr-bright"))
    press_range(pg, "#cfg-bright-s", ["Home"] + ["ArrowRight"] * 42)
    check("fixed brightness slider", wait_cfg("brightPct", 42) and pg.input_value("#cfg-bright-n") == "42")
    # the light once the clock is at 42% (a steady output before that is the old level: 0.006, 2026-11-11)
    check("... the clock uses it", wait(lambda: abs(status()["brightnessPct"] - 42) < 1, 10), status()["brightnessPct"])
    l42 = light_settled()
    pg.fill("#cfg-bright-n", "65")
    check("fixed brightness typed", wait_cfg("brightPct", 65) and pg.input_value("#cfg-bright-s") == "65")
    check("... the clock uses it", wait(lambda: abs(status()["brightnessPct"] - 65) < 1, 10), status()["brightnessPct"])
    l65 = light_settled()
    check("... to the light: the backlight output brighter at 65% than at 42%, both on", 0 < l42 < l65, "output %.3f at 42%%, %.3f at 65%%" % (l42, l65))
    pg.click("#cfg-use-sensor + .sl")
    wait_cfg("useLightSensor", True)
    # Room light -> the light (sensor on; faintest 5%, brightest 90% from above)
    lux0 = clock_state().get("lux", 100)
    ctl("/light?lux=2")
    dark = light_settled(20)
    ctl("/light?lux=800")
    bright = light_settled(20)
    ctl("/light?lux=%g" % lux0)
    check("room light: a dark room -> a faint backlight, a light one -> bright", dark < l42 and bright > dark,
          "output %.3f at 2 lux, %.3f at 800 lux" % (dark, bright))
    pg.click("#rot-scroll")
    check("Single Scroll", wait_cfg("rotationMode", 1) and pg.is_disabled("#cfg-dwell-s"))
    pg.click("#rot-alt")
    check("Alternating (dwell time usable again)", wait_cfg("rotationMode", 0) and not pg.is_disabled("#cfg-dwell-s"))
    rng = jget("/api/limits")["ranges"]   # the sliders' ends: the clock's (the numbers run moved them)
    dwell, speed = rng["messageDwellSec"][0] + 3, rng["scrollSpeed"][0] + 1
    press_range(pg, "#cfg-dwell-s", ["Home"] + ["ArrowRight"] * 3)
    check("dwell time", wait_cfg("messageDwellSec", dwell) and pg.inner_text("#cfg-dwell-lbl") == "%d s" % dwell, pg.inner_text("#cfg-dwell-lbl"))
    press_range(pg, "#cfg-scroll-s", ["Home"] + ["ArrowRight"])
    speed_lbl = "%d/%d" % (speed, rng["scrollSpeed"][1])
    check("scroll speed", wait_cfg("scrollSpeed", speed) and pg.inner_text("#cfg-scroll-lbl") == speed_lbl, pg.inner_text("#cfg-scroll-lbl"))
    ui.goto(HOME + "/")
    ui.settings()
    check("after a reload the page shows what the clock has", pg.inner_text("#cfg-scroll-lbl") == speed_lbl and pg.inner_text("#cfg-dwell-lbl") == "%d s" % dwell
          and pg.is_checked("#cfg-use-sensor") and pg.inner_text("#dr-bright-lbl").startswith("5%"), pg.inner_text("#dr-bright-lbl"))
    # Moved and the page reloaded at once - before the page's own send (LIVE_SAVE_MS): still saved (2026-12-03,
    # the audit: the change waiting for its turn was lost with the page)
    press_range(pg, "#cfg-scroll-s", ["ArrowRight"])
    shown = pg.inner_text("#cfg-scroll-lbl")   # the key reached the slider? (a failure says which side lost it)
    ui.goto(HOME + "/")
    check("a slider moved, the page reloaded at once: the change still reaches the clock",
          wait_cfg("scrollSpeed", speed + 1), "clock %s, the page showed %s before leaving" % (cfg()["scrollSpeed"], shown))
    ui.settings()
    # ... and reloaded just after the page sent it, its answer not yet in: the browser cancels a page's
    # requests when it leaves (2026-12-04, found by the split simulator - a slow goto passed LIVE_SAVE_MS)
    # On a slow network (the family's weak Wi-Fi), so the request is surely still on its way.
    live_ms = pg.evaluate("LIVE_SAVE_MS")
    slow_net = pg.context.new_cdp_session(pg)
    slow_net.send("Network.enable")
    slow_net.send("Network.emulateNetworkConditions", {"offline": False, "latency": 600, "downloadThroughput": -1, "uploadThroughput": -1})
    try:
        pg.focus("#cfg-scroll-s")
        pg.keyboard.press("ArrowRight")
        pg.wait_for_timeout(live_ms + 50)
        pg.goto(HOME + "/", wait_until="load")   # at once - not ui.goto(), whose own steps come first
    finally:
        slow_net.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1})
        slow_net.detach()
    ready(pg, place=test_place())
    check("a slider moved, the page reloaded just after sending it: the change still reaches the clock",
          wait_cfg("scrollSpeed", speed + 2), cfg()["scrollSpeed"])
    ui.settings()
    press_range(pg, "#cfg-scroll-s", ["ArrowLeft", "ArrowLeft"])
    wait_cfg("scrollSpeed", speed)


@section
def calendar_content(ui, clock):
    """Calendar Content: Show year, every row's frequency, its own choices (Omer wording, nusach, days, event day), drag to reorder."""
    pg = ui.page
    ui.goto(HOME + "/")
    ui.settings()
    was = cfg()["showHebrewYear"]
    pg.click("#t-heb-year + .sl")
    check("Show year switched", wait_cfg("showHebrewYear", not was))
    pg.click("#t-heb-year + .sl")
    check("... and back", wait_cfg("showHebrewYear", was))
    keys = pg.evaluate("currentContentOrder()")
    bad = []
    for k in keys:
        sel = '#content-order-list .content-row[data-type="%s"] .content-freq' % k
        for v in ["0", "2", "3", "4", "1"]:
            pg.select_option(sel, v)
            if not wait(lambda: cfg()["contentFrequency"].get(k) == int(v), 15):   # (a full run's load: once 6 s+)
                bad.append((k, v, cfg()["contentFrequency"].get(k)))
    check("every row: every frequency (Off .. Every 4th) saved", not bad, bad)
    bad = []
    # (adarYahrzeit's effect on the screen: sim/test_moved_dates.py, on simulated time - a leap year's Adar)
    for cfgkey, values in [("omerMode", [4, 3, 2, 1]), ("nusach", [1, 0]), ("prayerSwitchDays", [0, 2, 1]), ("eventDayChange", [1, 0]),
                           ("adarYahrzeit", [1, 2, 0])]:
        for v in values:
            pg.select_option('#content-order-list select[data-cfg="%s"]' % cfgkey, str(v))
            if not wait_cfg(cfgkey, v, 6):
                bad.append((cfgkey, v, cfg().get(cfgkey)))
    check("every row's own choices saved", not bad, bad)
    drag = lambda key, onto: drag_content_row(pg, key, onto)
    first, third = keys[0], keys[2]
    drag(first, third)
    new = pg.evaluate("currentContentOrder()")
    check("dragged to another place", new == keys[1:3] + [first] + keys[3:], new[:4])
    check("... saved in that order", wait(lambda: cfg()["contentOrder"] == new, 6), cfg()["contentOrder"][:4])
    # back
    drag(first, new[0])
    check("dragged back", wait(lambda: cfg()["contentOrder"] == keys, 6), cfg()["contentOrder"][:4])
    # The drag library's own file missed - its request cut, as the clock's restart cut it (2026-12-06: the page
    # opened on the clock's own Wi-Fi at a factory reset's restart, "Sortable is not defined", stuck at Loading):
    # the page gets ready all the same (goto's ready() fails otherwise), asks again, and the list drags
    asked = {"n": 0}
    def cut_first(route):
        asked["n"] += 1
        if asked["n"] == 1:
            route.abort("connectionreset")
        else:
            route.continue_()
    pg.route("**/sortable.min.js", cut_first)   # (routing turns the browser's cache off: every load asks)
    try:
        ui.goto(HOME + "/")
        ui.settings()
        check("the drag library's request cut: the page ready all the same, the library asked again and there",
              wait(lambda: asked["n"] >= 2 and pg.evaluate("!!window.Sortable"), 10, 0.2), asked)
        drag(first, third)
        check("... and the list drags, saved", wait(lambda: cfg()["contentOrder"] == new, 6), cfg()["contentOrder"][:4])
        drag(first, new[0])
        check("... and back", wait(lambda: cfg()["contentOrder"] == keys, 6), cfg()["contentOrder"][:4])
    finally:
        pg.unroute("**/sortable.min.js")


@section
def show_windows(ui, clock):
    """Calendar Content: when candles, Havdalah, fast, parasha and Mevarchim show (2026-11-08) -
    every choice saved on the clock, choices that don't apply hidden."""
    pg = ui.page
    ui.goto(HOME + "/")
    ui.settings()
    sel = lambda c: '#content-order-list [data-cfg="%s"]' % c
    shown = lambda selector: pg.locator(selector).is_visible()
    defaults = {k: cfg()[k] for k in ("candleFrom", "candleUntil", "candleTomorrow", "havdalahFrom", "havdalahUntil",
                                      "havdalahTomorrow", "fastFrom", "fastUntil", "parashaFrom", "parashaUntil",
                                      "mevarchimFrom", "mevarchimUntil")}
    check("as it always was until now: candles/Havdalah/fast midnight to midnight, parasha all week, Mevarchim like it",
          defaults == {"candleFrom": 0, "candleUntil": 1, "candleTomorrow": True, "havdalahFrom": 0, "havdalahUntil": 1,
                       "havdalahTomorrow": True, "fastFrom": 0, "fastUntil": 1, "parashaFrom": 2, "parashaUntil": 0,
                       "mevarchimFrom": 3, "mevarchimUntil": 0}, defaults)
    check("'Tomorrow' hidden while 'From midnight'", not shown(sel("candleTomorrow")) and not shown(sel("havdalahTomorrow")))
    check("parasha / Mevarchim 'Until' hidden while 'All week' / 'Like Parasha'",
          not shown(sel("parashaUntil")) and not shown(sel("mevarchimUntil")))

    def choose(key, values):
        bad = []
        for v in values:
            pg.select_option(sel(key), str(v))
            if not wait_cfg(key, v, 6):
                bad.append((v, cfg().get(key)))
        return bad

    bad = []
    for k in ("candle", "havdalah"):
        bad += choose(k + "From", [1])
        if not shown(sel(k + "Tomorrow")):
            bad.append((k, "Tomorrow not shown with 'From evening before'"))
        for want in (False, True):
            pg.click(sel(k + "Tomorrow"))
            if not wait_cfg(k + "Tomorrow", want, 6):
                bad.append((k + "Tomorrow", want, cfg().get(k + "Tomorrow")))
        bad += choose(k + "Until", [0, 1])
        bad += choose(k + "From", [0])
        if shown(sel(k + "Tomorrow")):
            bad.append((k, "Tomorrow still shown with 'From midnight'"))
    bad += choose("fastFrom", [1, 0]) + choose("fastUntil", [0, 1])
    check("candles, Havdalah, fast: every From / Until saved, 'Tomorrow' both ways, shown only with 'evening before'", not bad, bad)

    bad = choose("parashaFrom", [1])
    if not shown(sel("parashaUntil")):
        bad.append("parasha Until not shown")
    bad += choose("parashaUntil", [1, 0]) + choose("parashaFrom", [0, 2])
    if shown(sel("parashaUntil")):
        bad.append("parasha Until shown with 'All week'")
    bad += choose("mevarchimFrom", [2])
    if shown(sel("mevarchimUntil")):
        bad.append("Mevarchim Until shown with 'All week'")
    bad += choose("mevarchimFrom", [1])
    if not shown(sel("mevarchimUntil")):
        bad.append("Mevarchim Until not shown")
    bad += choose("mevarchimUntil", [1, 0]) + choose("mevarchimFrom", [0, 3])
    check("parasha, Mevarchim: every choice saved, 'Until' only when it applies", not bad, bad)

    code, _ = api_post("/api/config", {"candleFrom": 7, "parashaFrom": 3, "fastUntil": 5})
    c = cfg()
    check("the clock refuses a choice a slide doesn't offer (default instead)",
          (c["candleFrom"], c["parashaFrom"], c["fastUntil"]) == (0, 2, 1), (code, c["candleFrom"], c["parashaFrom"], c["fastUntil"]))

    # What the screen shows with each choice, at every kind of day: sim/test_show_windows.py
    # (simulated time - seconds, not the minutes of real time this clock would need).
    api_post("/api/config", defaults)
    check("back to how it was", all(cfg()[k] == v for k, v in defaults.items()))


def builtin(name):
    return next(p for p in jget("/api/builtin/list")["pictures"] if p["name"] == name)


def builtin_item(pg, label):
    return pg.locator("#builtin-grid .builtin-item", has=pg.locator(".bi-name", has_text=label))


@section
def clock_pictures(ui, clock):
    """Settings > Pictures and icons, the icons: Replace with a photo / GIF / part of a video (zoom, width, shape, move, every video button), Original, Cancel, ✕."""
    pg = ui.page
    ui.goto(HOME + "/")
    ui.settings()
    check("Pictures: the clock's own, each with Replace", wait(lambda: pg.locator("#builtin-grid .builtin-item").count() == len(jget("/api/builtin/list")["pictures"]), 15))   # was a fixed 3000 ms (2026-11-14)
    bl = jget("/api/builtin/list")
    check("Icons: how many replaced; the bar shows their space, of the most they may use",
          pg.inner_text("#bi-room") == "%d of %d replaced" % (sum(1 for p in bl["pictures"] if p.get("custom")), len(bl["pictures"]))
          and ("up to %d KB" % (bl["maxBytes"] // 1024)) in pg.inner_text("#st-ic"), (pg.inner_text("#bi-room"), pg.inner_text("#st-ic")))
    item = builtin_item(pg, "Candle lighting")  # copy-ok: the page's icon name (index.html), not the clock's screen label
    # Cancel / ✕ leave it as it was
    item.locator("button", has_text="Replace").click()
    check("Replace opens the editor", wait(lambda: modal_open(pg, "modal-builtin") and "Candle lighting" in pg.inner_text("#bi-title"), 10))  # copy-ok: the page's icon name (index.html), not the clock's screen label
    check("... Save is off until a picture is chosen", pg.is_disabled("#bi-save"))
    pg.locator("#modal-builtin button", has_text="Cancel").click()
    check("Cancel closes it", not modal_open(pg, "modal-builtin"))
    item.locator("button", has_text="Replace").click()
    opened(pg, "modal-builtin")
    pg.click("#modal-builtin .close-x")
    check("✕ closes it", wait(lambda: not modal_open(pg, "modal-builtin"), 10, 0.2) and not builtin("Candles").get("custom"))
    # A photo
    item.locator("button", has_text="Replace").click()
    choose_file(pg, "#modal-builtin button:has-text('Picture or video')", f("notapic.txt"))
    # waited for, not looked at once after choose_file's pause: under a full run's load the photo took longer
    # to open (2026-12-02, the check failed while every later one passed)
    check("not a picture: says so", wait(lambda: "not a picture or video" in pg.inner_text("#bi-msg"), 10, 0.2))
    choose_file(pg, "#modal-builtin button:has-text('Picture or video')", f("photo.png"))
    check("a photo: zoom, the frame's edges and the shape buttons appear",
          wait(lambda: pg.is_visible("#bi-zoom") and pg.is_visible("#bi-shape-row")
               and pg.locator("#modal-builtin .bi-handle:visible").count() == 2 and not pg.is_disabled("#bi-save"), 10, 0.2))
    check("as tall as the clock's window shows a picture", pg.evaluate("bi.h") == jget("/api/limits")["pictureMaxH"], pg.evaluate("bi.h"))
    w0 = pg.evaluate("bi.w")
    check("its width starts as the photo's shape (4:3 at that height)", abs(w0 - round(pg.evaluate("bi.h") * 4 / 3)) <= 1, w0)
    zoom_at = pg.locator("#bi-zoom").bounding_box()
    scale0 = pg.evaluate("biScale(biSource(0))")
    for side, sign in (("1", -1), ("-1", 1)):   # right edge dragged left, left edge dragged right: both narrower
        hb = pg.locator("#modal-builtin .bi-handle[data-side='%s']" % side).bounding_box()
        x, y = hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2
        before = pg.evaluate("bi.w")
        pg.mouse.move(x, y); pg.mouse.down()
        widths = []
        for i in range(1, 6):
            pg.mouse.move(x + sign * i * 5, y); pg.wait_for_timeout(40); widths.append(pg.evaluate("bi.w"))
        pg.mouse.up()
        check("dragging the frame's %s edge inwards: narrower, step by step" % ("right" if side == "1" else "left"),
              all(a > b for a, b in zip([before] + widths, widths)) and str(widths[-1]) in pg.inner_text("#bi-width-lbl"), (before, widths))
    check("... the controls stay where they are", pg.locator("#bi-zoom").bounding_box() == zoom_at)
    check("... and the picture keeps its size (cropping doesn't zoom)", pg.evaluate("biScale(biSource(0))") == scale0, (scale0, pg.evaluate("biScale(biSource(0))")))
    pg.click("#bi-shape-orig")
    check("Original icon's shape: as wide as the icon it replaces", pg.evaluate("bi.w") == pg.evaluate("bi.origW"), pg.evaluate("[bi.w, bi.origW]"))
    pg.click("#bi-shape-pic")
    check("Picture's own shape: back to the photo's", pg.evaluate("bi.w") == w0)
    press_range(pg, "#bi-zoom", ["ArrowRight"] * 20)
    check("Zoom slider", pg.evaluate("bi.zoom") > 1.3)
    box = pg.locator("#bi-canvas").bounding_box()
    pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    pg.mouse.down()
    pg.mouse.move(box["x"] + box["width"] / 2 + 30, box["y"] + box["height"] / 2, steps=5)
    pg.mouse.up()
    check("dragging moves it in the frame", pg.evaluate("bi.ox") != 0)
    pg.click("#bi-save")
    # (the page draws, encodes and uploads it first: a fixed 1.5 s read the old one under load - 2026-11-14)
    p = wait(lambda: (lambda q: q if q.get("customFrames") == 1 else None)(builtin("Candles")), 15) or builtin("Candles")
    check("saved: the clock has it, a still", wait(lambda: p.get("custom") and p.get("customFrames") == 1 and not modal_open(pg, "modal-builtin"), 10), p)
    code, bmp = http(HOME, "/api/builtin/get?name=Candles&which=custom", raw=True)
    check("... the file is the picture", code == 200 and bmp[:2] == b"BM" and int.from_bytes(bmp[18:22], "little") == w0)
    item = builtin_item(pg, "Candle lighting")  # copy-ok: the page's icon name (index.html), not the clock's screen label
    check("the grid says yours, with Original", wait(lambda: "yours" in item.inner_text() and item.locator("button", has_text="Original").count() == 1, 15, 0.2))
    # Original: asks, Cancel keeps it, Restore puts the clock's own back
    item.locator("button", has_text="Original").click()
    check("Original asks first, showing the picture", wait(lambda: modal_open(pg, "modal-confirm") and pg.locator("#cf-body canvas").count() == 1, 10))
    ui.ask_answer("Cancel")
    check("... Cancel: still replaced", builtin("Candles").get("custom"))
    item.locator("button", has_text="Original").click()
    ui.ask_answer("Restore")
    check("... Restore: the clock's own again", wait(lambda: not builtin("Candles").get("custom"), 15))
    # An animated GIF
    builtin_item(pg, "Havdalah").locator("button", has_text="Replace").click()
    choose_file(pg, "#modal-builtin button:has-text('Picture or video')", f("anim.gif"))
    check("a GIF: an animation", wait(lambda: (pg.evaluate("bi.frames ? bi.frames.length : 1") or 1) > 1 and " s · " in pg.inner_text("#bi-size"), 10), pg.inner_text("#bi-size"))
    pg.click("#bi-save")
    # (drawn, encoded and uploaded first - a fixed 1.5 s read the old one under load, 2026-11-16)
    p = wait(lambda: (lambda q: q if q.get("custom") and q.get("customFrames", 1) > 1 else None)(builtin("Havdala")), 15) or builtin("Havdala")
    check("... saved as an animation", p.get("custom") and p.get("customFrames", 1) > 1, p)
    # A part of a video: every button of the player
    builtin_item(pg, "Parasha").locator("button", has_text="Replace").click()
    choose_file(pg, "#modal-builtin button:has-text('Picture or video')", f("clip.mp4"))
    wait(lambda: pg.evaluate("(document.querySelector('#bi-trim video') || {}).readyState >= 2"), 15, 0.1)   # the clip loaded
    trim = "#bi-trim"
    vt = lambda: pg.evaluate("document.querySelector('#bi-trim video').currentTime")
    # the player has moved to where the buttons sent it (its own sign) - instead of a guessed pause
    seeked = lambda: wait(lambda: pg.evaluate("!document.querySelector('#bi-trim video').seeking"), 10, 0.05)
    part = lambda: pg.inner_text(trim + " .trim-len")
    check("a video: the player, a part chosen", pg.is_visible(trim + " video") and "s chosen" in part(), part())
    pg.click(trim + ' button[data-a="+1"]')
    pg.click(trim + ' button[data-a="+0.1"]')
    seeked()
    pg.click(trim + ' button[data-a="start"]')
    check("⇤ Start here", wait(lambda: pg.inner_text(trim + " .trim-start") == "0:01.1", 10), pg.inner_text(trim + " .trim-start"))
    pg.click(trim + ' button[data-a="+1"]')
    pg.click(trim + ' button[data-a="-0.1"]')
    seeked()
    pg.click(trim + ' button[data-a="end"]')
    check("End here ⇥", wait(lambda: pg.inner_text(trim + " .trim-end") == "0:02.0" and part() == "0.9 s chosen", 10), (pg.inner_text(trim + " .trim-end"), part()))
    pg.click(trim + ' button[data-a="-1"]')
    pg.click(trim + ' button[data-a="gostart"]')
    check("Go to part start", wait(lambda: abs(vt() - 1.1) < 0.05, 10), vt())
    pg.click(trim + ' button[data-a="goend"]')
    check("Go to part end (its last frame)", wait(lambda: abs(vt() - 1.9) < 0.05, 10), vt())
    for fps in ["5", "15", "10"]:
        pg.click(trim + ' button[data-fps="%s"]' % fps)
        pg.wait_for_timeout(200)
    check("fps 5 / 15 / 10", "active" in pg.get_attribute(trim + ' button[data-fps="10"]', "class"))
    pg.click(trim + ' button[data-a="loop"]')
    pg.wait_for_timeout(1500)   # pause-ok: the part plays, to see it loop inside the part
    ts = [vt() for _ in range(8) if not pg.wait_for_timeout(150)]
    check("▶ Play the part: stays inside the part", all(1.0 <= t <= 2.15 for t in ts), ts)
    pg.click(trim + ' button[data-a="play"]')
    pg.click(trim + ' button[data-a="play"]')
    pg.fill(trim + " .trim-time", "0:03")
    pg.press(trim + " .trim-time", "Enter")
    press_range(pg, trim + " .trim-bar input", ["ArrowLeft"])
    pg.click(trim + ' button[data-a="gostart"]')
    check("the part read: an animation of its frames", wait(lambda: pg.evaluate("bi.frames ? bi.frames.length : 0") == 9 and not pg.is_disabled("#bi-save"), 12),
          (pg.evaluate("bi.frames ? bi.frames.length : 0"), pg.inner_text("#bi-size")))
    pg.click("#bi-save")
    p = wait(lambda: (lambda q: q if q.get("customFrames") == 9 else None)(builtin("Torah")), 15) or builtin("Torah")
    check("... saved as that animation", wait(lambda: p.get("custom") and p.get("customFrames") == 9, 10), p)
    for name, label in [("Havdala", "Havdalah"), ("Torah", "Parasha")]:
        http(HOME, "/api/builtin/reset?name=" + name, form={"body": "{}"})
    check("cleaned up", not builtin("Havdala").get("custom") and not builtin("Torah").get("custom"))

def sim_state():
    try:
        return json.loads(ctl("/state") or b"{}")
    except ValueError:
        return {}


def world():
    return json.loads(ctl("/world"))


def set_world(w):
    ctl("/world", json.dumps(w).encode())


def row_menu(pg, n, button_id):
    """⋯ of network n, then one of its menu's buttons."""
    pg.locator("#wifi-networks .rowmenu-btn").nth(n - 1).click()
    pg.click("#" + button_id)
    page_settled(pg)


def rename_clock(ui, to):
    """Settings' Clock name + Save Wi-Fi, as a person: a new name restarts the clock (WebUI.cpp,
    2026-11-15) and the page follows it by itself. True once the clock is back, synced, and the
    page shows Settings again; the same name: just saved."""
    pg = ui.page
    ui.goto(HOME + "/")
    ui.settings()
    n_up = starts()   # restarts counted by starts(), not by the uptime
    ui.clear_toast()
    pg.evaluate("window.__beforeRename = 1")   # (a mark on this document: the page's own reload makes a new one)
    pg.fill("#cfg-name", to)
    pg.click("button:has-text('Save Wi-Fi')")
    # Which way it went, as the page shows it: a message ("Saved") = no restart; the restart box = a new name
    box = lambda: pg.inner_text("#data-result") if pg.is_visible("#data-result") else ""
    # (while the clock makes sure the name is available, the box says so with a spinner - the page asks
    # again by itself: WiFiManager::nameProblem(); only the answer is a toast)
    how = wait(lambda: "restart" if "restarts" in box() else ("saved" if ui.toast() else None), 75, 0.2)
    if how != "restart":
        return how == "saved"
    ok = follow_restart(starts, up, n_up, "rename_clock: a new clock name", log) and wait(synced, 120, 1)
    # the page reloads itself once it sees the clock back (followRestart) - waited for, not loaded over
    # (2026-12-03: a load of our own met the page's own: ERR_ABORTED)
    def new_page():
        try:
            return page_state(pg) == "1" and not pg.evaluate("window.__beforeRename === 1")
        except Exception:   # mid-load
            return False
    ok = wait(new_page, 60, 0.2) and ok
    ui.settings()
    return ok


def wait_scan(pg, n, timeout=25):
    return wait(lambda: not pg.is_disabled("#cfg-ssid-pick-%d" % n) and pg.locator("#cfg-ssid-pick-%d option" % n).count() > 1, timeout, 0.5)


@section
def wifi(ui, clock):
    """Wi-Fi: clock name, 24-hour, each network's menu (Connect, Add/Change network, Remove), the network list (every choice, ↻, Other…), password Show/Hide, Save Wi-Fi."""
    pg = ui.page
    w = world()
    w["networks"].append({"ssid": "UIT-Net", "password": "uit5k", "ip": "192.168.77.240", "internet": True, "up": True,
                          "rssi": -50, "channel": 11, "bssid": "5A:1E:00:00:77:01"})
    set_world(w)
    ui.goto(HOME + "/")
    ui.settings()
    c0 = cfg()
    name0 = c0["projectName"]
    # name (a new one restarts the clock - section clock_name follows it to the radio)
    check("Clock name saved (in the clock's form), the clock restarted with it",
          rename_clock(ui, "test clock") and cfg()["projectName"] == "TestClock", cfg()["projectName"])
    check("... the top bar shows it", wait(lambda: pg.inner_text("#brand-name") == "Test Clock", 5), pg.inner_text("#brand-name"))
    pg.click("#cfg-24h + .sl")
    check("24-hour clock switched", wait_cfg("use24Hour", not c0["use24Hour"]))
    pg.click("#cfg-24h + .sl")
    check("... and back", wait_cfg("use24Hour", c0["use24Hour"]))
    # Network 3 (empty): Add network
    check("an empty network: (empty), no Connect / Remove / place", pg.inner_text("#cfg-ssid-display-3") == "(empty)")
    row_menu(pg, 3, "cfg-wifi-change-3")
    check("Add network opens its fields", pg.is_visible("#cfg-ssid-pick-3"))
    check("the list of networks the clock hears", wait_scan(pg, 3))
    opts = pg.eval_on_selector_all("#cfg-ssid-pick-3 option", "os => os.map(o => o.textContent)")
    check("... every network around, strongest first, saved ones marked, Other… last",
          "UIT-Net" in opts[1] and any("saved" in o for o in opts) and opts[-1] == "Other…", opts)
    for i, v in pg.eval_on_selector_all("#cfg-ssid-pick-3 option", "os => os.map((o, i) => [i, o.value, o.disabled]).filter(x => !x[2]).map(x => [x[0], x[1]])"):
        pg.select_option("#cfg-ssid-pick-3", index=i)
        if v:
            check("choosing %s fills the name" % v, pg.input_value("#cfg-ssid-3") == v and not pg.is_visible("#cfg-ssid-3"))
    pg.select_option("#cfg-ssid-pick-3", label="Other…")
    check("Other…: a box to type a name", pg.is_visible("#cfg-ssid-3"))
    pg.fill("#cfg-ssid-3", "UIT-Net")
    pg.click("#cfg-ssid-rescan-3")
    check("↻ searches again", wait_scan(pg, 3))
    pg.select_option("#cfg-ssid-pick-3", label="Other…")
    pg.fill("#cfg-ssid-3", "UIT-Net")
    pg.fill("#cfg-pass-3", "uit-pass-1")
    pg.click("#cfg-pass-show-3")
    check("Show: the password readable", pg.get_attribute("#cfg-pass-3", "type") == "text" and pg.inner_text("#cfg-pass-show-3") == "Hide")
    pg.click("#cfg-pass-show-3")
    check("Hide: hidden again", pg.get_attribute("#cfg-pass-3", "type") == "password")
    pg.fill("#cfg-pass-3", "uit5k")   # no minimum: the home network's business (Config.h LIMITS, 2026-11-13)
    # clicked twice, as people do: one save (2026-12-03 - each click sent it; a new name restarted the clock twice)
    sent = []
    on_req = lambda r: sent.append(1) if r.method == "POST" and r.url.endswith("/api/config") else None
    pg.on("request", on_req)
    ui.clear_toast()
    pg.dblclick("button:has-text('Save Wi-Fi')")
    said = ui.wait_toast()
    pg.remove_listener("request", on_req)
    c = cfg()
    check("Save Wi-Fi: network 3 saved, a short password too (5 characters, like an old WEP key)", c.get("wifiSSID3") == "UIT-Net", said)
    check("... clicked twice: sent once", len(sent) == 1, "%d saves sent" % len(sent))
    check("... shown as network 3, its fields closed", wait(lambda: pg.inner_text("#cfg-ssid-display-3") == "UIT-Net" and not pg.is_visible("#cfg-ssid-pick-3"), 10))
    # Every network: Connect (the clock moves there), its fields open/close, Show/Hide, ↻
    names = {1: c["wifiSSID"], 2: c.get("wifiSSID2", ""), 3: "UIT-Net"}
    for n in (3, 2, 1):
        if not names[n]:
            check("network %d is set in the test clock's settings" % n, False)
            continue
        if clock_state_reading().get("ssid") == names[n]:   # already there: Connect is hidden for it - go elsewhere first
            other = 3 if n != 3 else 2
            ui.dialog_answer[0] = True
            ui.clear_toast()
            row_menu(pg, other, "cfg-wifi-connect-%d" % other)
            must(lambda: sim_state().get("ssid") == names[other] and up(), 60, 1, "wifi: the clock moved to network %d" % other)
            ui.wait_done("wifiConnectedTo")   # its "Connected" in before the next step's message is read
            page_settled(pg)
        ui.dialog_answer[0] = False
        n0 = len(ui.dialogs)
        row_menu(pg, n, "cfg-wifi-connect-%d" % n)
        check("Connect %d asks first (No: stays)" % n, any(names[n] in m for _, m in ui.dialogs[n0:]) and clock_state_reading().get("ssid") != names[n])
        ui.dialog_answer[0] = True
        ui.clear_toast()
        row_menu(pg, n, "cfg-wifi-connect-%d" % n)
        check("Connect %d: the clock moves to %s" % (n, names[n]), wait(lambda: sim_state().get("ssid") == names[n] and up(), 60, 1), sim_state().get("ssid"))
        done = ui.wait_done("wifiConnectedTo")
        check("... \"Connecting...\" replaced by \"Connected to %s\" once the clock reports it" % names[n], PW().has("wifiConnectedTo", done, names[n]), done)
        check("... the page marks it connected, no Connect for it", wait(lambda: "wifi-connected" in (pg.get_attribute("#cfg-ssid-display-%d" % n, "class") or ""), 10)
              and pg.locator("#cfg-wifi-connect-%d.hidden" % n).count() == 1)
        # its place: Detect, Confirm place, then a city searched (Search button / Enter) and chosen
        row_menu(pg, n, "place-change-%d" % n)
        check("Change place %d: a city box, Detect (the network it's on)" % n, pg.is_visible("#place-q-%d" % n) and pg.is_visible("#place-detect-%d" % n))
        # done = the clock's result for THIS ask (the number its answer to the page's Detect carries) - the place may
        # already have been "set, not confirmed" from joining (2026-11-20), and a lookup the join started could log its
        # line after a count taken here (2026-12-13: counted lines were not this lookup's)
        with pg.expect_response(lambda r: r.url.endswith("/api/location/detect")) as asked:
            pg.click("#place-detect-%d" % n)
        ask = asked.value.json().get("ask", 0)
        result = lambda: jget("/api/location/detect-result")
        check("Detect %d: looked up (its own ask %d answered), not confirmed" % (n, ask),
              ask > 0 and wait(lambda: result().get("ask", 0) >= ask and result().get("ok") and result().get("slot") == n - 1, 40, 1)
              and cfg()["places"][n - 1].get("set") and cfg()["places"][n - 1].get("confirmed") is False, (ask, result(), cfg()["places"][n - 1]))
        check("... the row says detected", wait(lambda: pg.is_visible("#place-detected-%d" % n), 15))
        row_menu(pg, n, "place-ok-%d" % n)
        check("Confirm place %d" % n, wait(lambda: cfg()["places"][n - 1].get("confirmed") is True, 10) and wait(lambda: not pg.is_visible("#place-detected-%d" % n), 8))
        row_menu(pg, n, "place-change-%d" % n)
        city = {1: "Haifa", 2: "Jerusalem", 3: "London"}[n]
        pg.fill("#place-q-%d" % n, city)
        if n == 2:
            pg.press("#place-q-2", "Enter")
        else:
            pg.click("#place-edit-%d button:has-text('Search')" % n)
        hits = pg.locator("#place-results-%d .place-hit" % n)
        check("search %s finds it" % city, wait(lambda: hits.count() > 0, 30, 0.5), pg.inner_text("#place-results-%d" % n))
        hits.first.click()
        if n == 1:
            # ... and at once, while the page waits for the clock to have it, another network's fields opened and typed
            # in: the page's settings reload after it leaves them as the user left them (2026-12-06: closed under the
            # user, what was typed gone - found by a full run where wifi opened "Change network 2" in that second)
            row_menu(pg, 2, "cfg-wifi-change-2")
            pg.fill("#cfg-pass-2", "typed-meanwhile")
        check("a result chosen: network %d's place, confirmed" % n, wait(lambda: cfg()["places"][n - 1].get("city") == city and cfg()["places"][n - 1].get("confirmed") is True, 10),
              cfg()["places"][n - 1])
        check("... shown in its row", wait(lambda: city in pg.inner_text("#place-txt-%d" % n), 8), pg.inner_text("#place-txt-%d" % n))
        if n == 1:
            check("... network 2's fields, opened meanwhile, still open with what was typed",
                  pg.is_visible("#cfg-wifi-fields-2") and pg.input_value("#cfg-pass-2") == "typed-meanwhile", pg.is_visible("#cfg-wifi-fields-2"))
            pg.fill("#cfg-pass-2", "")
            row_menu(pg, 2, "cfg-wifi-change-2")   # closed again, as the user would
            check("... closed again", wait(lambda: not pg.is_visible("#cfg-wifi-fields-2"), 5))
        if n == 3:
            check("... and the clock (on that network) runs on its time zone", wait(lambda: "London" in json.dumps(status()) or status().get("tzRule", "").startswith("GMT"), 15), status().get("tzRule"))
            row_menu(pg, 3, "place-change-3")
            pg.fill("#place-q-3", "Qqxxzzvvyy")
            pg.press("#place-q-3", "Enter")
            check("a city that doesn't exist: Not found", wait(lambda: PW().has("placeNotFound", pg.inner_text("#place-results-3")), 30, 0.5), pg.inner_text("#place-results-3"))
            # the services not answering: each failure said on the page, with the clock's reason (2026-12-06: a
            # failed Detect left "Detecting..." to go blank, a failed search said only "failed")
            out3 = lambda: pg.inner_text("#place-results-3")
            w_ok = world()
            set_world(dict(w_ok, blocked=w_ok.get("blocked", []) + ["ip-api.com", "geocoding-api.open-meteo.com"]))
            try:
                pg.click("#place-detect-3")
                check("Detect, the place service not answering: the page says so, why, and when the clock tries again",
                      wait(lambda: W().has("answerPlaceLookupFailedTriesAgain", out3(), None, None), 40, 0.5), out3())
                pg.fill("#place-q-3", "Haifa")
                pg.press("#place-q-3", "Enter")
                check("Search, its service not answering: the page says so, and why",
                      wait(lambda: W().has("answerPlaceSearchFailedTryAgain", out3(), None), 40, 0.5), out3())
            finally:
                set_world(w_ok)
            row_menu(pg, 3, "place-change-3")
            check("Change place again closes the box", not pg.is_visible("#place-q-3"))
            # (2026-11-18, from the coverage list) a search in Hebrew, with a space - sent URL-encoded, and in
            # Hebrew: the service finds Hebrew names only when asked in Hebrew (in English: nothing)
            ask = json.loads(api_post("/api/location/search", {"q": "תל אביב"})[1])["ask"]
            # this search's result: the clock's "ask" is this one (an earlier search's finished state doesn't count)
            res = wait(lambda: (lambda r: r if r.get("ask") == ask and r.get("state") not in ("running", "waiting", None) else None)(jget("/api/location/search-result")), 30, 0.5) or {}
            check("a search in Hebrew with a space ('תל אביב'): found, named in Hebrew (asked with language=he)",
                  "תל אביב" in json.dumps(res, ensure_ascii=False), json.dumps(res, ensure_ascii=False)[:200])
            # The test clocks' place services are a stand-in with recorded answers (sim/place_stand_in.py, 2026-12-06);
            # once a run the real ones are asked whether they still answer like that
            from make_place_answers import check as real_place_services
            ok, why = real_place_services()
            check("the real place services (lookup, city search) still answer like the stand-in's recorded answers", ok, why)
            # a city whose time zone isn't in the clock's table (Casablanca: summer time by Ramadan, no
            # fixed rule - utils/make_tz_table.js leaves it out): its fixed offset, no summer time
            code, said = api_post("/api/location/place", {"slot": 2, "city": "Casablanca", "country": "Morocco", "tzid": "Africa/Casablanca",
                                                           "lat": 33.5731, "lon": -7.5898, "offsetSec": 3600})
            check("a place whose zone isn't in the table (Casablanca): saved, the clock on its fixed offset (+01:00, no summer time)",
                  code == 200 and wait(lambda: status().get("tzRule") == "<+0100>-1", 15, 0.5), (code, said[:80], status().get("tzRule")))
        if n != 3:
            row_menu(pg, n, "cfg-wifi-change-%d" % n)
            check("Change network %d opens its fields" % n, wait(lambda: pg.is_visible("#cfg-ssid-pick-%d" % n), 5) and wait_scan(pg, n))
            for i in pg.eval_on_selector_all("#cfg-ssid-pick-%d option" % n, "os => os.map((o, i) => o.disabled ? -1 : i).filter(i => i >= 0)"):
                pg.select_option("#cfg-ssid-pick-%d" % n, index=i)
            pg.click("#cfg-ssid-rescan-%d" % n)
            wait_scan(pg, n)
            pg.click("#cfg-pass-show-%d" % n)
            pg.fill("#cfg-pass-%d" % n, "x")
            pg.fill("#cfg-pass-%d" % n, "")
            pg.click("#cfg-pass-show-%d" % n)
            row_menu(pg, n, "cfg-wifi-change-%d" % n)
            check("... and closes them again (nothing saved)", not pg.is_visible("#cfg-ssid-pick-%d" % n) and cfg().get("wifiSSID%s" % ("" if n == 1 else n)) == names[n])
    # Connect failing (2026-12-12, the user: not only "...ing" then done - "...ing" then failed, for each reason):
    # network 3 made unjoinable in the world around the clock, one way at a time; the page replaces "Connecting..."
    # with the clock's reason, the clock goes back to a network it can join, the network stays saved
    w_ok = world()
    failures = [("its password changed on the router", dict(password="changed-on-the-router"), "answerWifiPasswordRefused"),
                ("switched off", dict(up=False), "answerWifiNetworkNotFound"),
                ("giving the clock no address", dict(dhcp=False), "answerWifiNoAnswerInTime")]
    try:
        for how, change, reason in failures:
            set_world(dict(w_ok, networks=[dict(a, **change) if a["ssid"] == "UIT-Net" else a for a in w_ok["networks"]]))
            ui.dialog_answer[0] = True
            ui.clear_toast()
            row_menu(pg, 3, "cfg-wifi-connect-3")
            done = ui.wait_done("wifiNotConnected")
            check("Connect 3, the network %s: \"Connecting...\" replaced by why not, in the clock's words" % how,
                  PW().has("wifiNotConnected", done, "UIT-Net", W().text(reason)), done)
            check("... the clock back on a network it can join, network 3 still saved",
                  wait(lambda: sim_state().get("ssid") in (names[1], names[2]) and up(), 60, 1) and cfg().get("wifiSSID3") == "UIT-Net",
                  (sim_state().get("ssid"), cfg().get("wifiSSID3")))
            page_settled(pg)
    finally:
        set_world(w_ok)
    # The ⋯ menu closes when clicking elsewhere
    pg.locator("#wifi-networks .rowmenu-btn").nth(0).click()
    pg.locator("#wifi-networks .rowmenu-btn").nth(0).click()
    check("⋯ twice: the menu closes", pg.locator("#wifi-networks .rowmenu:not(.hidden)").count() == 0)
    pg.locator("#wifi-networks .rowmenu-btn").nth(0).click()
    pg.click("#cfg-name")
    check("a click elsewhere closes the menu", pg.locator("#wifi-networks .rowmenu:not(.hidden)").count() == 0)
    # Remove network 3 (No, then Yes)
    ui.dialog_answer[0] = False
    row_menu(pg, 3, "cfg-wifi-remove-3")
    check("Remove asks first (No: kept)", cfg().get("wifiSSID3") == "UIT-Net")
    ui.dialog_answer[0] = True
    row_menu(pg, 3, "cfg-wifi-remove-3")
    check("Remove: network 3 gone", wait(lambda: cfg().get("wifiSSID3", "") == "" and pg.inner_text("#cfg-ssid-display-3") == "(empty)", 15, 0.3),
          (cfg().get("wifiSSID3"), pg.inner_text("#cfg-ssid-display-3")))
    # Networks 2 and 1: Remove, then put back by hand (Other…, the name and password typed)
    pw = {n["ssid"]: n["password"] for n in world()["networks"]}
    for n in (2, 1):
        key = "wifiSSID" + ("" if n == 1 else str(n))
        ui.dialog_answer[0] = True
        row_menu(pg, n, "cfg-wifi-remove-%d" % n)
        check("Remove network %d" % n, wait(lambda: cfg().get(key, "") == "" and pg.inner_text("#cfg-ssid-display-%d" % n) == "(empty)", 15, 0.3))
        row_menu(pg, n, "cfg-wifi-change-%d" % n)
        wait_scan(pg, n)
        pg.select_option("#cfg-ssid-pick-%d" % n, label="Other…")
        pg.fill("#cfg-ssid-%d" % n, names[n])
        pg.fill("#cfg-pass-%d" % n, pw[names[n]])
        pg.click("button:has-text('Save Wi-Fi')")
        check("... put back by typing it (Other…)", wait(lambda: cfg().get(key) == names[n], 6) and wait(lambda: pg.inner_text("#cfg-ssid-display-%d" % n) == names[n], 6))
    # No Wi-Fi password in any log, in any form (2026-11-17): the clock's saved log and its live
    # output since its start (its settings read at the start - where one was printed - included)
    pws = [p for p in set(pw.values()) | {"uit-pass-1", "uit5k"} if len(p) >= 5]
    logs = whole_log(lambda path: http(HOME, path).decode("utf-8", "replace")) + (clock.dir / "run.log").read_text(encoding="utf-8", errors="replace")
    saved = json.loads(read_clock_text(clock.fs / "config.json"))
    enc = [v for k, v in saved.items() if k.startswith("wifiPassword") and isinstance(v, str) and len(v) >= 10]   # the "encrypted" form, as stored
    found = [p for p in pws if p in logs] + [e for e in enc if e in logs]
    check("no Wi-Fi password in the clock's log or its live output (%d passwords, %d stored forms looked for)" % (len(pws), len(enc)),
          not found and len(pws) >= 3 and len(enc) >= 2, len(found))
    # name back
    check("name back", rename_clock(ui, name0) and cfg()["projectName"] == name0, cfg()["projectName"])

def download(pg, selector, timeout=30000):
    """Click; the file the page saves (path), or None."""
    try:
        with pg.expect_download(timeout=timeout) as d:
            pg.click(selector)
        path = OUT / "files" / d.value.suggested_filename
        d.value.save_as(str(path))
        return path
    except Exception as e:
        log("no download: %s" % e)
        return None


def xlsx_sheets(path):
    import zipfile
    z = zipfile.ZipFile(path)
    return {n: z.read(n).decode("utf-8") for n in z.namelist() if n.startswith("xl/worksheets/") and n.endswith(".xml")}


def xlsx_edit(src, dst, fn):
    """A copy of an .xlsx with fn(name, xml) -> xml applied to each worksheet."""
    import zipfile
    zi = zipfile.ZipFile(src)
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
        for item in zi.infolist():
            data = zi.read(item.filename)
            if item.filename.startswith("xl/worksheets/") and item.filename.endswith(".xml"):
                data = fn(item.filename, data.decode("utf-8")).encode("utf-8")
            zo.writestr(item, data)
    return str(dst)


def xlsx_made_by(path):
    """The clock software version an export names (index.html stampMadeBy), "" = none."""
    import zipfile, re as _re
    m = _re.search(r'<definedName name="JewishClockVersion">"([^"]*)"</definedName>', zipfile.ZipFile(path).read("xl/workbook.xml").decode("utf-8"))
    return m.group(1) if m else ""


def xlsx_restamp(src, dst, version):
    """A copy of an export naming another version (None: none at all - as files made before 2026-11-15)."""
    import zipfile, re as _re
    zi = zipfile.ZipFile(src)
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
        for item in zi.infolist():
            data = zi.read(item.filename)
            if item.filename == "xl/workbook.xml":
                x = data.decode("utf-8")
                x = _re.sub(r'<definedName name="JewishClockVersion">"[^"]*"</definedName>',
                            "" if version is None else '<definedName name="JewishClockVersion">"%s"</definedName>' % version, x)
                data = x.encode("utf-8")
            zo.writestr(item, data)
    return str(dst)


def events_sheet(sheets):
    return next(x for n, x in sheets.items() if "UIT Imp" in x or "settings.xml" not in n and "<sheetData" in x and "Event" in x)


def import_file(pg, path):
    close = pg.locator("#data-result button", has_text="Close")   # an earlier answer put away as a person does
    if close.count() and close.first.is_visible():
        close.first.click()
    # what the box shows now is marked (a look, not an action): the answer to this file is a new one
    pg.evaluate("for (const c of el('data-result').childNodes) c.__old = 1")
    fresh = "[...el('data-result').childNodes].some(c => !c.__old) && el('data-result').offsetParent !== null"
    choose_file(pg, "button[onclick=\"el('data-upload-input').click()\"]", path, settle_after=False)
    wait(lambda: pg.evaluate(fresh), 10, 0.1)
    return pg.inner_text("#data-result") if pg.is_visible("#data-result") else ""


def data_button(pg, label):
    """A button of the import's result box, then what a person waits for: the box saying something new (an import
    reads the file in the browser between its requests - no request open then, so page_settled() alone came too
    early, 2026-12-06), and the page done with its requests."""
    box = lambda: pg.inner_text("#data-result") if pg.is_visible("#data-result") else ""
    before = box()
    pg.locator("#data-result button", has_text=label).click()
    wait(lambda: box() != before, 30, 0.05)
    page_settled(pg)


@section
def export_import(ui, clock):
    """Export & import: Events / Settings / Both, a changed file imported (Cancel, Import, Undo, Close), a damaged one, settings and both (with the restart)."""
    import re
    pg = ui.page
    remove_test_events()
    add_event(name="UIT Imp A", hasG=True, gD=3, gM=5, gY=1980, type="birthday")
    add_event(name="UIT Imp B", hasJ=True, jD=7, jMonth="אב", jYNum=5740, jY="תש״מ", type="yahrzeit")
    # dates that don't match (14 Mar 1990 is 17 Adar, not 20): only an import can store it
    store_events(dict(name="UIT Imp C", hasG=True, gD=14, gM=3, gY=1990, hasJ=True, jD=20, jMonth="אדר", jYNum=5750, jY="תש״נ", type="other"))
    # Adar A and Adar B of a leap year: exported by name, as the import reads them (the user, 2026-12-12)
    add_event(name="UIT Imp D", hasJ=True, jD=14, jMonth="אדר", isAdarII=False, jYNum=5784, jY="תשפ״ד", type="other")
    add_event(name="UIT Imp E", hasJ=True, jD=14, jMonth="אדר", isAdarII=True, jYNum=5784, jY="תשפ״ד", type="other")
    add_event(name="UIT Imp F", hasJ=True, jD=14, jMonth="אדר", isAdarI=True, type="other")   # Adar A, no year
    ui.goto(HOME + "/")
    ui.settings()
    pg.click("button[onclick='downloadData()']")
    check("Export before choosing: says to choose first", wait(lambda: "Choose Events, Settings or Both first" in pg.inner_text("#data-result"), 10))
    data_button(pg, "Close")
    check("Close closes it", wait(lambda: not pg.is_visible("#data-result"), 10))
    n_events = len(events())
    LIMITS_T = jget("/api/limits")["textBytes"]
    files = {}
    for scope in ("events", "settings", "both"):
        pg.click("#scope-" + scope)
        check("%s chosen (its line explains it)" % scope, "active" in pg.get_attribute("#scope-" + scope, "class") and pg.inner_text("#data-hint") != "")
        files[scope] = download(pg, "button[onclick='downloadData()']")
        check("Export %s: a file" % scope, files[scope] and files[scope].name.startswith("JewishClock-" + {"events": "events", "settings": "settings", "both": "backup"}[scope]), files[scope])
    sh = {k: xlsx_sheets(v) for k, v in files.items() if v}
    ev_xml = lambda s: next((x for n, x in s.items() if "settings.xml" not in n and "UIT Imp A" in x), "")
    check("events file: every event, no settings", ev_xml(sh["events"]).count("<row ") - 1 == n_events and not any("settings.xml" in n for n in sh["events"]),
          ev_xml(sh["events"]).count("<row "))
    check("settings file: the settings, no events", any("settings.xml" in n and "projectName" in x for n, x in sh["settings"].items()) and ev_xml(sh["settings"]) == "")
    check("both: events and settings", ev_xml(sh["both"]) != "" and any("settings.xml" in n for n in sh["both"]))
    row_of = lambda name: next((r for r in re.findall(r'<row r="\d+">.*?</row>', ev_xml(sh["events"]), re.S) if ">%s<" % name in r), "")
    months = {n: re.findall(r'<c r="G\d+" t="inlineStr"><is><t>([^<]*)</t>', row_of(n)) for n in ("UIT Imp C", "UIT Imp D", "UIT Imp E", "UIT Imp F")}
    check("Adar exported as the import reads it: a common year's Adar, Adar A and Adar B of a leap year by name, Adar A without a year",
          months == {"UIT Imp C": ["אדר"], "UIT Imp D": ["אדר א׳"], "UIT Imp E": ["אדר ב׳"], "UIT Imp F": ["אדר א׳"]}, months)
    # A changed events file: A renamed, B dropped -> 1 new, 1 removed ... Cancel / Import / Undo
    def change(name, x):
        if "UIT Imp A" not in x:
            return x
        x = x.replace(">UIT Imp A<", ">UIT Imp A2<")
        return re.sub(r'<row r="\d+">(?:(?!</row>).)*UIT Imp B(?:(?!</row>).)*</row>', "", x, flags=re.S)
    changed = xlsx_edit(files["events"], OUT / "files" / "changed.xlsx", change)
    said = import_file(pg, changed)
    check("a file: says what is in it, asks what to import", "%d event(s)" % (n_events - 1) in said and pg.locator("#data-result button", has_text="Import events").count() == 1, said[:200])
    data_button(pg, "Cancel")
    check("Cancel: nothing changed (watched 2 s)", stays(lambda: find_event("UIT Imp A") and find_event("UIT Imp B") and not find_event("UIT Imp A2"), 2, 0.5))
    import_file(pg, changed)
    data_button(pg, "Import events")
    said = pg.inner_text("#data-result")
    check("Import events: says what changed (a rename = 1 new + 1 removed)", "1 new" in said and "2 removed" in said and "UIT Imp A2" in said, said[:300])
    check("... and the clock has it so", find_event("UIT Imp A2") and not find_event("UIT Imp A") and not find_event("UIT Imp B"))
    row_c = re.search(r'<row r="(\d+)">(?:(?!</row>).)*UIT Imp C', ev_xml(xlsx_sheets(changed)) or next(x for x in xlsx_sheets(changed).values() if "UIT Imp C" in x), re.S)
    # the dates are checked with the clock after the import's own lines - waited for, not read once
    # (2026-11-18: missing on the counting build's slower clock)
    said = wait(lambda: (lambda t: t if "check these" in t else None)(pg.inner_text("#data-result")), 15, 0.25) or pg.inner_text("#data-result")
    check("... a row whose dates don't match: flagged with its row, both dates and the right one",
          row_c and ("Row %s (UIT Imp C): " % row_c.group(1)) in said and W().has("answerDateMismatchGregorianVersusHebrew", said, "14/3/1990") and "י״ז אדר" in said
          and "כ׳ אדר" in said,
          said[said.find("check these"):][:300])
    data_button(pg, "Undo this import")
    check("Undo: the events as before", wait(lambda: find_event("UIT Imp A") and find_event("UIT Imp B") and not find_event("UIT Imp A2"), 15), pg.inner_text("#data-result")[:200])
    data_button(pg, "Close")
    # A damaged file / not an Excel file
    # Several problems in one file (2026-11-13): every one listed at once - row, column, value
    long_a = "UIT Imp A" + longer_than(LIMITS_T["name"], "א")
    bad = xlsx_edit(files["events"], OUT / "files" / "bad.xlsx", lambda n, x: x.replace(">yahrzeit<", ">bogus<").replace(">UIT Imp A<", ">" + long_a + "<"))
    said = import_file(pg, bad)
    check("a file with bad rows: nothing can be imported, says which row", PW().has("notOneOf", said) and "birthday" in said and pg.locator("#data-result button", has_text="Import events").count() == 0, said[:200])
    check("... a name too long in the same file: listed too, the name in full, the limit said",
          ("(%s): " % long_a) in said and PW().has("cellTooLong", said, None, PW().text("limitCharsHeb", LIMITS_T["name"], LIMITS_T["name"] // 2)), said[:400])
    data_button(pg, "Cancel")
    # Hebrew month names typed in Excel (2026-11-16): the ways a person writes them are read as the
    # month; a name that isn't one, or Adar II in a year without it, refused with the row named.
    # UIT Imp B is 7 Av 5740 (one Adar that year).
    def month_as(text):
        def fn(name, x):
            return re.sub(r'(<row r="\d+">(?:(?!</row>).)*UIT Imp B(?:(?!</row>).)*?)>אב<', lambda m: m.group(1) + ">" + text + "<", x, flags=re.S)
        return xlsx_edit(files["events"], OUT / "files" / "month.xlsx", fn)
    for typed, want_m, want_a2 in (("מרחשוון", "חשוון", False), ("חשון", "חשוון", False), ("סיוון", "סיון", False)):
        said = import_file(pg, month_as(typed))
        offered = pg.locator("#data-result button", has_text="Import events").count() == 1
        if offered:
            data_button(pg, "Import events")
        e = wait(lambda: (lambda x: x if x and x.get("jMonth") == want_m else None)(find_event("UIT Imp B")), 15) if offered else None
        check("Excel month typed \"%s\": read as %s" % (typed, want_m), offered and e and e.get("isAdarII", False) == want_a2 and e.get("jD") == 7,
              (said[:200], e))
        if offered:
            data_button(pg, "Undo this import")
            wait(lambda: (find_event("UIT Imp B") or {}).get("jMonth") == "אב", 15)
        data_button(pg, "Close")
    # (5740 has one Adar: Adar A by name is no date there either, 2026-12-12 - like Adar B)
    for typed, says in (("אדר ג", ("notMonthName",)), ("Adar", ("notMonthName",)),
                        ("אדר ב׳", ("answerNoAdarTwoNotLeapYear",)), ("אדר א׳", ("answerNoAdarOneNotLeapYear",)),
                        ("אדר א", ("answerNoAdarOneNotLeapYear",))):
        said = import_file(pg, month_as(typed))
        check("Excel month typed \"%s\": refused, the row named, nothing offered" % typed,
              (PW() if says[0] in PW().texts else W()).has(says[0], said) and "UIT Imp B" in said and pg.locator("#data-result button", has_text="Import events").count() == 0, said[:300])
        data_button(pg, "Cancel")
    check("... the event as it was", (find_event("UIT Imp B") or {}).get("jMonth") == "אב")
    # Plain Adar with a leap year (2026-12-12): the page asks which; a file can't be asked - refused unless the
    # Adar II column says (the clock's own exports always fill it: Yes / No - those come back in as they went out).
    def plain_adar_5784(adar2_cell):
        def row(m):
            r = m.group(0).replace(">אב<", ">אדר<").replace("<v>5740</v>", "<v>5784</v>")
            return re.sub(r'(<c r="J\d+" t="inlineStr"><is><t>)[^<]*', lambda c: c.group(1) + adar2_cell, r)
        return xlsx_edit(files["events"], OUT / "files" / "adar.xlsx",
                         lambda n, x: re.sub(r'<row r="\d+">(?:(?!</row>).)*UIT Imp B(?:(?!</row>).)*</row>', row, x, flags=re.S))
    said = import_file(pg, plain_adar_5784(""))
    check("Excel: plain Adar with a leap year, its Adar II column empty: refused, saying how to write it",
          PW().has("excelWhichAdar", said) and "UIT Imp B" in said and pg.locator("#data-result button", has_text="Import events").count() == 0, said[:300])
    data_button(pg, "Cancel")
    said = import_file(pg, plain_adar_5784("No"))
    offered = pg.locator("#data-result button", has_text="Import events").count() == 1
    if offered:
        data_button(pg, "Import events")
    e = wait(lambda: (lambda x: x if x and x.get("jMonth") == "אדר" else None)(find_event("UIT Imp B")), 15) if offered else None
    check("... its Adar II column No: taken as Adar A of 5784", offered and e and not e.get("isAdarII") and e.get("jYNum") == 5784, (said[:200], e))
    if offered:
        data_button(pg, "Undo this import")
        wait(lambda: (find_event("UIT Imp B") or {}).get("jMonth") == "אב", 15)
    data_button(pg, "Close")
    # Adar A by name, its year left out (2026-12-12 - the user: "Adar A stays Adar A"): kept as Adar A
    def adar_a_no_year(name, x):
        def row(m):
            r = m.group(0).replace(">אב<", ">אדר א<")
            return re.sub(r'<c r="I\d+"[^>]*>(?:<v>[^<]*</v>|<is><t>[^<]*</t></is>)</c>', "", r)
        return re.sub(r'<row r="\d+">(?:(?!</row>).)*UIT Imp B(?:(?!</row>).)*</row>', row, x, flags=re.S)
    said = import_file(pg, xlsx_edit(files["events"], OUT / "files" / "adar_a.xlsx", adar_a_no_year))
    offered = pg.locator("#data-result button", has_text="Import events").count() == 1
    if offered:
        data_button(pg, "Import events")
    e = wait(lambda: (lambda x: x if x and x.get("jMonth") == "אדר" else None)(find_event("UIT Imp B")), 15) if offered else None
    check("Excel \"אדר א\" without a year: kept as Adar A (isAdarI)", offered and e and e.get("isAdarI") is True
          and not e.get("isAdarII") and not e.get("jYNum"), (said[:200], e))
    if offered:
        data_button(pg, "Undo this import")
        wait(lambda: (find_event("UIT Imp B") or {}).get("jMonth") == "אב", 15)
    data_button(pg, "Close")
    # The clock itself, asked by any client: a month name it doesn't know is refused, never a date
    # (2026-11-16: a build from before DateRules gave "אדר א׳" 14 5784 as 16 Oct 2024)
    for m in ("Adar", ""):
        code, body = api_post("/api/calendar/convert", {"from": "h", "y": 5784, "month": m, "d": 14})
        check("the clock's date conversion: month \"%s\" refused" % m, code == 400 and W().has("answerNotADate", body.decode("utf-8", "replace")), (code, body[:120]))
    code, body = api_post("/api/calendar/convert", {"from": "h", "y": 5784, "month": "אדר", "d": 14, "isAdarII": True})
    check("... and 14 Adar II 5784 = 24 Mar 2024", code == 200 and json.loads(body) == {"y": 2024, "m": 3, "d": 24}, (code, body[:120]))
    # Adar A by name (2026-12-12): a leap year's first Adar; a common year has none
    code, body = api_post("/api/calendar/convert", {"from": "h", "y": 5784, "month": "אדר א׳", "d": 14})
    check("... 14 Adar A 5784 = 23 Feb 2024", code == 200 and json.loads(body) == {"y": 2024, "m": 2, "d": 23}, (code, body[:120]))
    code, body = api_post("/api/calendar/convert", {"from": "h", "y": 5785, "month": "אדר", "isAdarI": True, "d": 14})
    check("... Adar A in 5785 (one Adar): refused, saying so", code == 400 and W().has("answerNoAdarOneNotLeapYear", body.decode("utf-8", "replace"), 5785),
          (code, body[:120]))
    long_n = "Uit" + longer_than(LIMITS_T["projectName"], "Long")
    long_s = longer_than(LIMITS_T["separator"])

    def long_texts(name, x):
        x = re.sub(r'(>projectName</t></is></c><c r="B\d+" t="inlineStr"><is><t xml:space="preserve">)[^<]*', lambda m: m.group(1) + long_n, x)
        return re.sub(r'(>separator</t></is></c><c r="B\d+" t="inlineStr"><is><t xml:space="preserve">)[^<]*', lambda m: m.group(1) + long_s, x)
    said = import_file(pg, xlsx_edit(files["settings"], OUT / "files" / "settings_long.xlsx", long_texts))
    check("settings too long in Excel: both named with row, setting and value; nothing offered",
          PW().has("settingsRowTooLong", said, None, "projectName", long_n, PW().text("limitLetters", LIMITS_T["projectName"]))
          and PW().has("settingsRowTooLong", said, None, "separator", long_s,
                       PW().text("limitCharsHeb", LIMITS_T["separator"], LIMITS_T["separator"] // 2))
          and pg.locator("#data-result button", has_text="Import settings").count() == 0, said[:400])
    data_button(pg, "Cancel")
    said = import_file(pg, f("notapic.txt"))
    check("not an Excel file: Nothing was changed", PW().has("nothingChanged", said) and PW().has("notExported", said), said[:200])
    data_button(pg, "Close")
    # Which version made the file (2026-11-15, VersionRule.h): this version reads its own major's
    # and the one before; newer or older than that - refused with the reason, nothing changed.
    fw = status()["firmware"]
    major = int(fw.split(".")[0])
    check("every export names the version that made it", all(xlsx_made_by(v) == fw for v in files.values() if v),
          {k: xlsx_made_by(v) for k, v in files.items() if v})
    before = sorted(e["name"] for e in events())
    for label, ver, says in (("newer", "%d.0.0" % (major + 1), ("answerFileMadeByNewerVersion", None, "%d.0.0" % (major + 1), fw)),
                             ("two majors older", "%d.0.0" % (major - 2), ("answerFileMadeByTooOldVersion", None, "%d.0.0" % (major - 2), fw, major - 1))):
        said = import_file(pg, xlsx_restamp(files["both"], OUT / "files" / ("made_by_%s.xlsx" % label.replace(" ", "_")), ver))
        check("a file made by a %s version (%s): refused with the reason, nothing offered" % (label, ver),
              W().has(says[0], said, *says[1:]) and PW().has("nothingChanged", said) and pg.locator("#data-result button", has_text="Import").count() == 0, said[:300])
        data_button(pg, "Close")
        code, body = http(HOME, "/api/events/import?madeBy=" + ver, form={"body": "[]"}, raw=True)
        check("... the clock itself refuses it too (import, %s)" % label, code == 400 and W().has(says[0], body.decode("utf-8", "replace"), *says[1:]), (code, body[:200]))
        code, body = api_post("/api/restore", {"version": ver, "config": {"projectName": "UitNever"}})
        check("... and a restore naming it (%s)" % label, code == 400 and W().has(says[0], body.decode("utf-8", "replace"), *says[1:]) and cfg()["projectName"] != "UitNever", (code, body[:200]))
    check("... events unchanged", sorted(e["name"] for e in events()) == before)
    said = import_file(pg, xlsx_restamp(files["events"], OUT / "files" / "made_by_none.xlsx", None))
    check("a file naming no version (exported before 2026-11-15): refused with the reason, nothing offered (since 2.2.2)",
          W().has("answerFileNamesNoVersionTooOld", said, None, fw) and PW().has("nothingChanged", said) and pg.locator("#data-result button", has_text="Import").count() == 0, said[:300])
    data_button(pg, "Close")
    code, body = http(HOME, "/api/events/import", form={"body": "[]"}, raw=True)
    check("... the clock itself refuses an import naming none", code == 400 and W().has("answerFileNamesNoVersionTooOld", body.decode("utf-8", "replace"), None, fw), (code, body[:200]))
    code, body = api_post("/api/restore", {"config": {"projectName": "UitNever"}})
    check("... and a restore naming none", code == 400 and W().has("answerFileNamesNoVersionTooOld", body.decode("utf-8", "replace"), None, fw) and cfg()["projectName"] != "UitNever", (code, body[:200]))
    said = import_file(pg, xlsx_restamp(files["events"], OUT / "files" / "made_by_prev.xlsx", "%d.9.9" % (major - 1)))
    check("a file of the previous major version (%d.9.9): offered" % (major - 1), pg.locator("#data-result button", has_text="Import events").count() == 1, said[:200])
    data_button(pg, "Cancel")
    # Settings: a changed setting comes in; the clock restarts, the page reloads by itself
    def set_scroll(name, x):
        return re.sub(r'(<t xml:space="preserve">scrollSpeed</t></is></c><c r="B\d+"><v>)\d+(</v>)', r"\g<1>7\2", x)
    sfile = xlsx_edit(files["settings"], OUT / "files" / "settings7.xlsx", set_scroll)
    said = import_file(pg, sfile)
    check("a settings file: names its Wi-Fi, offers Import settings", "settings" in said and "Wi-Fi" in said and pg.locator("#data-result button", has_text="Import settings").count() == 1, said[:200])
    n0 = starts()
    data_button(pg, "Import settings")
    check("Import settings: the clock restarts", follow_restart(starts, up, n0, "export_import: Import settings", log))
    check("... with the imported setting", wait(lambda: cfg()["scrollSpeed"] == 7, 60, 1), cfg().get("scrollSpeed"))
    check("... and the page reloads by itself", wait(lambda: pg.evaluate("performance.now()") < 60000 and pg.is_visible("#view-calendar"), 90, 1))
    must(synced, 90, 1, "export_import: the clock synced after Import settings")
    # A backup naming the clock as another Wi-Fi network nearby is called (clock A's backup on clock B next
    # to it - the user, 2026-11-28): the page asks for another name before anything changes
    name0 = cfg()["projectName"]
    w0 = world()
    set_world(dict(w0, networks=w0["networks"] + [{"ssid": name0, "password": "", "bssid": "02:77:77:77:77:02", "rssi": -70,
                                                     "channel": 6, "internet": False, "up": True}]))
    ui.settings()
    said = import_file(pg, files["both"])
    n0 = starts()
    data_button(pg, "Import both")
    asked = wait(lambda: pg.is_visible("#name-pick-box"), 60, 0.3)
    check("Import both, its clock name heard nearby: asks for another name, saying why",
          asked and W().has("answerClockNameTakenNotSaved", pg.inner_text("#cf-body"), name0) and pg.input_value("#name-pick-box") == name0, pg.inner_text("#cf-body") if asked else "")
    ui.ask_answer("Cancel")
    check("... Cancel: nothing changed", stays(lambda: starts() == n0 and cfg()["scrollSpeed"] == 7, 5, 0.5))
    said = import_file(pg, files["both"])
    data_button(pg, "Import both")
    wait(lambda: pg.is_visible("#name-pick-box"), 60, 0.3)
    pg.fill("#name-pick-box", "UitPicked")
    ui.ask_answer(PW().text("namePickUse"))
    check("... another name picked: everything as in the backup, the clock named so",
          follow_restart(starts, up, n0, "export_import: Import both with another name", log)
          and wait(lambda: cfg()["projectName"] == "UitPicked" and cfg()["scrollSpeed"] != 7, 120, 1), cfg().get("projectName"))
    set_world(w0)
    must(synced, 90, 1, "export_import: the clock synced after the other name was picked")
    check("... and its own name back (that network gone)", rename_clock(ui, name0) and cfg()["projectName"] == name0, cfg()["projectName"])
    # Both: the backup as exported (events + settings) puts everything back
    ui.settings()
    api_post("/api/config", {"scrollSpeed": 7})
    said = import_file(pg, files["both"])
    check("a backup: offers Import both", pg.locator("#data-result button", has_text="Import both").count() == 1, said[:200])
    data_button(pg, "Import both")
    check("Import both: settings as in the backup", wait(lambda: cfg()["scrollSpeed"] != 7, 90, 1), cfg().get("scrollSpeed"))
    check("... events as in the backup", wait(lambda: find_event("UIT Imp A") and find_event("UIT Imp B") and len(events()) == n_events, 30, 1))
    must(synced, 90, 1, "export_import: the clock synced after Import both")
    page_settled(pg)
    remove_test_events()


@section
def clock_software(ui, clock):
    """Clock software: version, Quick start guide, Manual, Licenses, Update the clock, Get log, Web answers > Record."""
    pg = ui.page
    ui.goto(HOME + "/")
    ui.settings()
    v = status()["firmware"]
    check("the version shown", v in pg.inner_text("#fwupd-version"), pg.inner_text("#fwupd-version"))
    # The clock's own Wi-Fi password is a setting (2026-11-14): this build's compiled-in one is
    # written into the settings and stays - as the family's clock will do with its next update
    saved = wait(lambda: json.loads(read_clock_text(clock.fs / "config.json")).get("apPassword"), 15, 0.5)
    check("the clock's own Wi-Fi password: in its settings file, the one it uses", saved and saved == cfg().get("apPassword"),
          (saved, cfg().get("apPassword")))
    # An update that went back by itself (Updater::failedUpdate(), 2026-11-14): said under the version
    (clock.fs / "update_failed.txt").write_text("9.9.9" + chr(10), encoding="utf-8")
    shown = wait(lambda: pg.is_visible("#fwupd-failed") and "update to 9.9.9 failed" in pg.inner_text("#fwupd-failed").lower(), 10, 0.5)
    check("an update that went back by itself: said under the version", shown and status().get("updateFailed") == "9.9.9",
          (pg.inner_text("#fwupd-failed") if pg.is_visible("#fwupd-failed") else "hidden", status().get("updateFailed")))
    ui.clear_toast()
    pg.click("#fwupd-failed-ok")
    check("... OK, seen: gone from Settings, the clock, the status - until another update fails",
          wait(lambda: not pg.is_visible("#fwupd-failed-row"), 10, 0.5) and status().get("updateFailed") == ""
          and not (clock.fs / "update_failed.txt").exists(), status().get("updateFailed"))
    for label, path, want in [("Quick start guide", "/start.html", "For clock software version"), ("Manual", "/manual.html", "For clock software version"),
                              ("What's new", "/whats_new.html", "For clock software version"),
                              ("Licenses", "/licenses.txt", "LICENSE")]:
        with ui.ctx.expect_page() as np:
            pg.click("#view-settings a[href='%s']" % path)   # by its address: "What's new" breaks a quoted text match
        p2 = np.value
        try:
            p2.wait_for_load_state()
            shown = pg.inner_text("#view-settings a[href='%s']" % path).strip()
            check("%s opens in a new tab" % label, shown == label and p2.url.endswith(path) and want.lower() in p2.content().lower(), (shown, p2.url))
            harvest(p2)
        finally:   # closed even when a step failed (2026-12-16: a tab left open throttles the lane's own)
            p2.close()
            pg.bring_to_front()
    path = download(pg, "button:has-text('Get log')")
    text = path.read_text(encoding="utf-8") if path else ""
    ap_pw = cfg().get("apPassword") or "-"
    check("Get log: a text file with status, settings (no passwords - the clock's own Wi-Fi password neither) and the log",
          "== Status ==" in text and "== Settings ==" in text and "== Diagnostic log ==" in text and "uit5k" not in text
          and ap_pw not in text, path)
    # Web answers > Record (2026-11-14): every request of the list, one file; imported, the
    # simulator's comparison against this same clock finds nothing different
    path = download(pg, "#rec-btn", timeout=120000)
    rec = json.loads(path.read_text(encoding="utf-8")) if path else {}
    reqs = rec.get("requests", [])
    lst = json.loads(pg.evaluate("JSON.stringify(RECORD_REQUESTS)"))
    by = {(r["method"], r["path"]): r for r in reqs if r.get("accept") == "browser"}
    check("Record: one file, an answer to every request of the list, none failed",
          path is not None and path.name.startswith("JewishClock-answers-") and rec.get("via") == "browser"
          and all(("GET", g) in by for g in lst["gets"]) and all(("POST", q[0]) in by for q in lst["posts"])
          and not any("error" in r for r in reqs), (path, len(reqs), [r for r in reqs if "error" in r][:2]))
    check("... the clock's own answers: status 200, a refused POST 400, the page files' quick 304",
          by.get(("GET", "/api/status"), {}).get("status") == 200 and by.get(("POST", "/api/events/upsert"), {}).get("status") == 400
          and any(r.get("accept") == "browser+If-None-Match" and r.get("status") == 304 for r in reqs),
          [(r["path"], r.get("status")) for r in reqs][:6])
    # Meant to be emailed (the user, 2026-11-28): no password, key or address in any recorded answer -
    # the backup's own values (Wi-Fi passwords as stored, scrambled), the clock's Wi-Fi password, the key
    bk = jget("/api/backup").get("config", {})
    secret = {k: v for k, v in bk.items() if isinstance(v, str) and len(v) >= 4
              and re.match(r"(wifiPassword\d?|apPassword|mailKey|mailTo|mailPending|pwd)$", k)}
    bodies = [base64.b64decode(r.get("body", "")) for r in reqs]
    found = sorted(k for k, v in secret.items() if any(v.encode() in b for b in bodies))
    check("... no password, key or address in it (the backup, settings and status answers: left out)",
          "apPassword" in secret and "wifiPassword" in secret and not found and any(b"(left out)" in b for b in bodies),
          (sorted(secret), found))
    ref = OUT / "files" / "answers_ref"
    imp = subprocess.run([sys.executable, str(ROOT / "sim" / "import_answers.py"), str(path), "--out", str(ref)], capture_output=True,
                         text=True, encoding="utf-8") if path else None
    cmp_ = subprocess.run([sys.executable, str(ROOT / "sim" / "compare_web.py"), "--sim", HOME, "--ref", str(ref)], capture_output=True,
                          text=True, encoding="utf-8") if imp and imp.returncode == 0 else None
    last = (cmp_.stdout.strip().splitlines() or [""])[-1] if cmp_ else (imp.stderr if imp else "")
    check("... imported (sim/import_answers.py) and compared with this clock (sim/compare_web.py): nothing different",
          cmp_ is not None and cmp_.returncode == 0 and ", 0 different" in last,
          (last, [x for x in cmp_.stdout.splitlines() if x.startswith(("DIFF", "      ")) and "on purpose" not in x][:12] if cmp_ else ""))
    pg.click("a:has-text('Update the clock')")
    pg.wait_for_load_state()
    check("Update the clock: the update page", pg.url.endswith("/update.html"), pg.url)


def _online_update(ui, clock, part):
    """Updates from the internet (OnlineUpdate.h) against a stand-in for GitHub's release feed on
    this PC (its download link redirects, as GitHub's does). Every way a feed or a download can be
    wrong (2026-11-15, the user: "just new is not enough"): the feed failing or unreadable, nothing
    newer, a release not ready (draft, package still arriving, no size), downloads failing, cut
    short, too long, damaged, signed with another key, versions too old / too new / just new
    enough; then Install with the key, and the night's automatic install without a key (none)
    and with it."""
    # Three sections since 2026-11-15 (one was 11 of a run's minutes, on one clock): the
    # feed / the download / install and the night - each its own clock when in different lanes.
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer   # not "import http.server": it hides http()
    import tempfile
    import threading
    sys.path.insert(0, str(ROOT / "utils"))
    import update_key as uk
    pg = ui.page
    pkg, pv = make_package()
    if not check("a package of this build to offer", pkg is not None, pkg):
        return
    data = pkg.read_bytes()
    major = int(pv.split(".")[0])
    body0 = data[:data.rindex(b"JCSIG1")]
    signed = sign_package

    def as_version(v):
        """This build's package, saying it is version v - signed again with the real key."""
        return package_as_version(data, v)

    with tempfile.TemporaryDirectory() as d:
        other = Path(d) / "other.pem"
        subprocess.run([uk.openssl(), "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(other)], check=True)
        other_key = signed(body0, other)
    damaged = bytearray(data); damaged[len(damaged) // 2] ^= 0xFF

    F = {"code": 200, "tag": "v99.0.0", "state": "uploaded", "draft": False, "size": None, "file": data,
         "serve": None, "dl_code": 200, "junk": False, "repo": 200, "hits": 0, "refused": 0, "refused_times": []}
    REPO = "/repos/uit/JewishClock-Updates"   # GitHub's shape: the feed is <repo>/releases/latest
    class Feed(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            port = self.server.server_address[1]
            if self.path == REPO:   # the repository itself (asked after a 404)
                body = json.dumps({"full_name": REPO[7:], "private": False}).encode()
                self.send_response(F["repo"])
                if F["repo"] != 200:
                    self.send_header("Content-Length", "0"); self.end_headers(); return
            elif self.path == REPO + "/releases/latest":
                F["hits"] += 1
                if F["code"] != 200:
                    self.send_response(F["code"]); self.send_header("Content-Length", "0"); self.end_headers()
                    F["refused_times"].append(time.monotonic())   # pc-time-ok: order of this stand-in's own answers
                    F["refused"] += 1   # (counted once the answer is out)
                    return
                size = len(F["file"]) if F["size"] is None else F["size"]
                body = b"{not json" if F["junk"] else json.dumps({"tag_name": F["tag"], "draft": F["draft"], "prerelease": False, "assets": [
                    {"name": "notes.pdf", "browser_download_url": "http://127.0.0.1:%d/nope" % port, "size": 1, "state": "uploaded"},
                    {"name": pkg.name, "browser_download_url": "http://127.0.0.1:%d/download" % port, "size": size,
                     "state": F["state"]}]}).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json")
            elif self.path == "/download":
                self.send_response(302); self.send_header("Location", "/files/" + pkg.name); self.end_headers(); return
            elif self.path == "/files/" + pkg.name:
                if F["dl_code"] != 200:
                    self.send_response(F["dl_code"]); self.send_header("Content-Length", "0"); self.end_headers(); return
                body = F["file"] if F["serve"] is None else F["serve"]
                self.send_response(200); self.send_header("Content-Type", "application/octet-stream")
            else:
                self.send_response(404); self.end_headers(); return
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Feed)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def feed(**k):
        F.update({"code": 200, "tag": "v99.0.0", "state": "uploaded", "draft": False, "size": None, "file": data,
                  "serve": None, "dl_code": 200, "junk": False, "repo": 200})
        F.update(k)

    def online():
        return status().get("online", {})

    own_asks = {}   # clock start number -> times this test pressed Check now in it

    def own_timer_ask_done():
        """The clock's own first check after its last start (OnlineUpdate.cpp: FIRST_CHECK_AFTER_MS after its time is known,
        then daily) has been made: more asks in this start's log than the ones this test made itself."""
        asks = W().count("logAskingUpdateFeedWithRunningVersionAndKey", W().this_start(log_text()))
        return asks > own_asks.get(starts(), 0)

    def own_first_check_over(what):
        """Wait until the clock's own first check of its feed after its last start (a timer, FIRST_CHECK_AFTER_MS after its time is
        known; the feed it asks is whatever this test has configured, in the state `feed()` left) has been made AND has ended - its
        state is idle again (its log line is written before the state turns "checking", so the ask alone is not "over"). For any
        read of what the clock knows that is not an answer to this test's own press: such a read inside that ask, or just before
        it, sees a clock that changes under it (2026-12-25, loop 2 pass 4: "known" read '' at 04:50:10, the timer's ask at
        04:50:11 offered 99.0.0 from the feed's default state, the 500 press at :12 kept it - "unchanged" failed; loop 3 pass 1:
        a read inside the ask, state "checking"). Sound only while this start has no press of the test's own that the timer's ask
        could have merged with (the clock keeps one "check wanted" flag - see the night part): call it before the first
        check_now() of a start, never after."""
        return must(lambda: own_timer_ask_done() and online().get("state") == "idle",
                    jget("/api/tunables")["FIRST_CHECK_AFTER_MS"] / 1000 + 120, 1, what)

    def check_now():
        """Check now (the page's button); the clock's answer once it has asked the feed."""
        h = F["hits"]
        own_asks[starts()] = own_asks.get(starts(), 0) + 1   # this start's asks that are ours, not the clock's own timer's
        pg.locator("#online-check").scroll_into_view_if_needed()
        wait(lambda: not pg.is_disabled("#online-check"), 30, 0.3)
        pg.click("#online-check")
        wait(lambda: F["hits"] > h and online().get("state") == "idle", 30, 0.3)
        o = online()
        # ... and on the page, as a person sees it before the next click: it follows the clock by its status poll
        # (2026-12-05: Install pressed as the clock said "idle" - the page still showed "Checking...", Install hidden,
        # and the click's 2 s ran out waiting for the page's next poll under a loaded pass)
        check("... the page shows the clock's answer", wait(lambda: not pg.is_disabled("#online-check")
              and o.get("message", "") in pg.inner_text("#online-state")
              and pg.is_visible("#online-install") == bool(o.get("available")), 10, 0.2),
              (pg.inner_text("#online-state"), o))
        return o

    def log_text():
        return whole_log(lambda path: http(HOME, path).decode("utf-8", "replace"))

    seen = {"starts": 0}
    def watch_restart():
        seen.update(starts=starts())
    def restarted():
        try:
            return starts() > seen["starts"] and status()["updateState"] == "ok"
        except Exception:
            return False
    def back_after(what, firmware=None):
        """The clock restarted since watch_restart() (followed, a slow one marked), and its trial passed (updateState ok)."""
        return follow_restart(starts, up, seen["starts"], what, log) and bool(wait(
            lambda: status()["updateState"] == "ok" and (firmware is None or status()["firmware"] == firmware), 400, 2))

    def install_refused(name, want):
        """Install pressed: the clock downloads, refuses, says why - and stays as it was."""
        watch_restart()
        failed0 = online().get("installsFailed", 0)   # THIS install's end: the count past it - the message alone may be
        pg.locator("#online-install").scroll_into_view_if_needed()   # the previous case's, same words (2026-12-13)
        pg.click("#online-install")
        # want: (the clock's message name, its filled parts...) - Texts.h
        said = wait(lambda: online().get("installsFailed", 0) > failed0 and online().get("state") == "idle"
                    and W().has(want[0], online().get("message", ""), *want[1:]), 120, 0.5)
        check("%s: refused - '%s'" % (name, want[0]), said, online().get("message"))
        # ... and the page's message says so, in place of its "Installing - the clock restarts..." (2026-12-06: that
        # stayed up beside "The download failed" until a click)
        check("... the page's message: the clock's reason", wait(lambda: pg.is_visible("#toast")
              and W().has(want[0], pg.inner_text("#toast"), *want[1:]), 10, 0.2), pg.inner_text("#toast"))
        check("... the clock unchanged, no restart (watched 3 s)", stays(lambda: not restarted() and status()["firmware"] == pv
              and status()["updateState"] == "ok", 3, 0.5), (status()["firmware"], status()["updateState"]))
        # a check after it (the clock's own, 3 min after a start, came 1 ms later once - 2026-11-20):
        # the version still offered, and why the last try failed still said
        o = check_now()
        check("... a check after it: still offered, the reason still said", o.get("available") and W().has(want[0], o.get("message", ""), *want[1:]), o)
        ui.goto(HOME + "/")   # the next case starts from a fresh page
        ui.settings()

    try:
        api_post("/api/config", {"updateFeed": "http://127.0.0.1:%d%s/releases/latest" % (srv.server_address[1], REPO), "autoUpdate": False})
        ui.goto(HOME + "/")
        ui.settings()
        if part == "feed":
            # ── the feed ──
            # A failed check changes nothing about what the clock knew: another section in this lane
            # may have left a version offered (random order, 2026-11-20) - still offered, Install still works
            # ... what it knew is read only once the clock's own first check of this start is over (own_first_check_over: the
            # timer's ask is answered from the feed's default state - 99.0.0 offered - and may fall just after this read)
            own_first_check_over("online_update: the clock's own first check of its feed after its start (before the feed cases)")
            known = online().get("available", "")
            feed(code=500)
            o = check_now()
            check("feed answers 500: said, what was known before unchanged (offered: %r)" % known,
                  W().text("answerOnlineUpdateCouldNotAskForUpdates", W().text("answerOnlineUpdateFeedAnswerCode", 500)) in o.get("message", "") and o.get("available", "") == known
                  and wait(lambda: W().text("answerOnlineUpdateFeedAnswerCode", 500) in pg.inner_text("#online-state"), 10, 0.3), o)
            # GitHub's 404 means "no release yet" or "no such repository" - the clock asks the
            # repository itself and says which (the user, 2026-11-15)
            feed(code=404)
            o = check_now()
            check("feed 404, its repository there (no release yet - the real feed today): said so, nothing offered",
                  o.get("message") == W().text("answerOnlineUpdateFeedHasNoVersionsYet") and not o.get("available") and o.get("lastCheck"), o)
            not_listed_yet("feed")
            not_listed_yet("texts")   # made below, on a restart
            feed(code=404, repo=404)
            o = check_now()
            check("feed 404, its repository not there either: 'The update feed is not there', with the address",
                  W().has("answerOnlineUpdateFeedMissing", o.get("message", "")) and REPO in o.get("message", ""), o)
            # ... and that is said (the user, 2026-11-15): the log and Settings at once; the clock's screen
            # once it has lasted 3 days ("Error - see Settings"), until the feed is back
            today = status()["date"]   # the clock's date (its own record of the day), not this PC's
            check("... said at once: the day it was first found (status), the log",
                  o.get("feedMissingSince") == today and W().has("answerOnlineUpdateFeedMissing", log_text()), o.get("feedMissingSince"))
            check("... at the top of Settings, in red, saying to tell whoever maintains the clock - once, today",
                  wait(lambda: W().has("answerOnlineUpdateFeedNotThereProblem", problem_text(pg, "feed"))
                       and PW().has("problemTimeOnce", problem_text(pg, "feed")) and today in problem_text(pg, "feed"), 15, 0.5),
                  problem_text(pg, "feed") or "not listed")
            ERR = screen_text(jget("/api/texts"), "screenErrorSeeSettings", missing=lambda n: check("the clock lists a screen text %r (/api/texts)" % n, False))
            check("... not on the clock's screen yet (watched 2 rounds)", never_rounds(lambda t: ERR in t, 2), screen()[:100])
            # N days on: the remembered day set back, the clock restarted (it keeps the day over a restart)
            days = jget("/api/tunables")["FEED_MISSING_SCREEN_AFTER_DAYS"]   # the clock's own - asked while it runs
            sep_limit = jget("/api/limits")["textBytes"]["separator"]       # ... as this
            clock.stop()
            day = int(read_clock_text(clock.fs / "feed_missing.txt").splitlines()[0].strip())
            (clock.fs / "feed_missing.txt").write_text("%d\n0\n" % (day - days), encoding="utf-8")
            # ... and a second problem at the same time: a text too long in its settings file
            cf = clock.fs / "config.json"
            c = json.loads(cf.read_text(encoding="utf-8"))
            sep0 = c.get("separator", " • ")
            c["separator"] = longer_than(sep_limit)
            cf.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
            clock.launch()
            must(synced, 90, 1, "online_update: the clock synced after its restart")
            shown, seen_s = screen_shows(lambda t: ERR in t, 240)
            check("... %d days on (kept over a restart): '%s' on the clock's screen" % (days, ERR), shown, seen_s[-3:])
            # "OK, seen" for each problem on its own (the user, 2026-11-15): the screen's line goes only
            # when every one is seen or put right; Settings lists each until put right
            ui.goto(HOME + "/")
            ui.settings()
            check("Settings: both problems, each with its own 'OK, seen'",
                  wait(lambda: pg.is_visible("#seen-feed") and pg.is_visible("#seen-texts"), 15, 0.5))
            feed_tag1 = seen_tag(pg, "feed")
            click_seen(pg, "feed")
            check("... 'OK, seen' for the feed: said so, still listed", wait(lambda: not pg.is_visible("#seen-feed")
                  and PW().text("problemSeenNote") in problem_text(pg, "feed") and problem_seen("feed") is True, 15, 0.5))
            shown2, _ = screen_shows(lambda t: ERR in t, 240)
            check("... the screen still says '%s' (the texts are not seen yet)" % ERR, shown2)
            click_seen(pg, "texts")
            check("... 'OK, seen' for the texts too: said so, still listed", wait(lambda: not pg.is_visible("#seen-texts")
                  and PW().text("problemSeenNote") in problem_text(pg, "texts") and problem_seen("texts") is True, 15, 0.5))
            check("... every problem seen: the screen's line gone (watched 2 rounds)", never_rounds(lambda t: ERR in t, 2), screen()[:100])
            clock.stop()
            clock.launch()
            check("... kept over a restart (seen stays seen)", wait(synced, 90, 1) and never_rounds(lambda t: ERR in t, 2), screen()[:100])
            api_post("/api/config", {"separator": sep0})
            ui.goto(HOME + "/")
            ui.settings()
            feed(code=404, repo=200)
            o = check_now()
            check("... the feed back: the problem gone from the status and Settings",
                  not o.get("feedMissingSince") and wait(lambda: not problem_text(pg, "feed"), 15, 0.5), o)
            check("... and from the clock's screen (watched 2 rounds)", never_rounds(lambda t: ERR in t, 2), screen()[:100])
            check("... and the file is gone", not (clock.fs / "feed_missing.txt").exists())
            # ... and missing again: a new occurrence - the earlier "OK, seen" is not for it, and a page still showing
            # the earlier one can't mark it (the user, 2026-12-06)
            feed(code=404, repo=404)
            check_now()
            check("the feed missing again: listed, NOT seen", wait(lambda: problem_seen("feed") is False and pg.is_visible("#seen-feed"), 15, 0.5),
                  (problem_text(pg, "feed"), problem_seen("feed")))
            code, said = api_post("/api/problems/seen", {"which": "feed", "tag": feed_tag1})
            check("... 'OK, seen' from a page still showing the earlier time: refused, this one stays unseen",
                  code == 409 and W().has("answerProblemChangedSinceShown", said) and problem_seen("feed") is False, (code, said[:100], problem_seen("feed")))
            # ... and put right before anyone saw it: still listed, "put right", until "OK, seen" (the user, 2026-12-06)
            feed(code=404, repo=200)
            check_now()
            rec = problems_now().get("feed") or {}
            check("... the feed back before anyone saw it: still listed, 'put right' with its time, not seen",
                  wait(lambda: PW().has("problemPutRight", problem_text(pg, "feed")) and pg.is_visible("#seen-feed"), 15, 0.5)
                  and rec.get("putRight") is True and rec.get("seen") is False, (problem_text(pg, "feed"), rec))
            check("... not on the clock's screen (it never was: under its days)", never_rounds(lambda t: ERR in t, 2), screen()[:100])
            click_seen(pg, "feed")
            check("... 'OK, seen': gone from the status and Settings", wait(lambda: not problem_text(pg, "feed") and "feed" not in problems_now(), 15, 0.5),
                  problem_text(pg, "feed"))
            feed(code=404, repo=503)
            o = check_now()
            check("feed 404, its repository's answer an error: could not ask", o.get("message") == W().text("answerOnlineUpdateCouldNotAskForUpdates", W().text("answerOnlineUpdateFeedAnswerCode", 503)), o)
            known = online().get("available", "")
            feed(junk=True)
            o = check_now()
            check("feed answer not JSON: said, what was known before unchanged", o.get("message", "") == W().text("answerOnlineUpdateFeedAnswerNotReadable") and o.get("available", "") == known, o)
            # ... and the log says what came instead (2026-12-02), the failed asks as one streak line
            clock_log = log_text()
            check("... the log: what the answer was, and the feed failing (one line for the streak)",
                  W().has("logOnlineUpdateFeedAnswerNotReadable", clock_log) and W().has("logOperationFailing", clock_log, W().text("logOnlineUpdateFeedCheckStreakName")),
                  [ln for ln in clock_log.splitlines() if "OTA" in ln][-4:])
            # The real feed (Config.h UPDATE_FEED_URL, GitHub), asked once - read only: it answers and
            # the clock understands it, whatever it holds (no release yet / up to date / a newer one).
            # Right after "not readable": a check that didn't happen leaves that message, refused here.
            api_post("/api/config", {"updateFeed": ""})
            pg.locator("#online-check").scroll_into_view_if_needed()
            understood = ("answerOnlineUpdateFeedHasNoVersionsYet", "answerOnlineUpdateUpToDate", "answerOnlineUpdateVersionAvailable", "answerOnlineUpdateVersionNotReadyYet")   # the clock's messages (Texts.h)
            # (a feed change is in use at once - OnlineUpdate::useFeed(); before, a press right after it
            # still asked the old feed, up to a second)
            pg.click("#online-check")
            real = wait(lambda: online().get("state") == "idle" and any(W().has(w, online().get("message", "")) for w in understood), 60, 1)
            # (a renamed / deleted repository: "The update feed is not there" - not understood here, fails)
            check("the real update feed on GitHub: answers, understood", real, online())
            api_post("/api/config", {"updateFeed": "http://127.0.0.1:%d%s/releases/latest" % (srv.server_address[1], REPO)})
            feed(tag="v" + pv)
            o = check_now()
            check("feed has this same version: up to date", W().has("answerOnlineUpdateUpToDate", o.get("message", "")) and not o.get("available"), o)
            feed(tag="v%d.0.0" % max(major - 1, 0))
            o = check_now()
            check("feed has an older version: up to date, never offered", W().has("answerOnlineUpdateUpToDate", o.get("message", "")) and not o.get("available"), o)
            for name, k, want in [("package on GitHub state 'starter'", {"state": "starter"}, "answerOnlineUpdatePackageStillBeingUploaded"),
                                  ("package on GitHub state 'open'", {"state": "open"}, "answerOnlineUpdatePackageStillBeingUploaded"),
                                  ("release marked draft", {"draft": True}, "answerOnlineUpdateReleaseIsDraft"),
                                  ("its package of size 0", {"size": 0}, "answerOnlineUpdatePackageUnknownSize")]:
                feed(**k)
                o = check_now()
                check("newer version, %s: not taken - 'not ready yet', Install not offered" % name,
                      not o.get("available") and W().has("answerOnlineUpdateVersionNotReadyYet", o.get("message", ""), None, W().text(want))
                      and wait(lambda: W().has("answerOnlineUpdateVersionNotReadyYet", pg.inner_text("#online-state")), 10, 0.3) and not pg.is_visible("#online-install"), o)
            check("... and logged", W().has("logOnlineUpdateNotTakenYet", log_text(), None, W().text("answerOnlineUpdatePackageStillBeingUploaded")))
            # The log level, followed to the log (a chain, item 9): Debug in Settings -> the update
            # check's own debug lines are in the log; Info -> a check leaves none
            feed(tag="v" + pv)
            pg.select_option("#cfg-log-level", "debug")
            wait(lambda: status()["logLevel"] == "debug", 5)
            n0 = W().count("logOnlineUpdateFeedAnswered", log_text())
            check_now()
            check("Log level Debug: the update check's debug lines go into the log",
                  wait(lambda: W().count("logOnlineUpdateFeedAnswered", log_text()) > n0, 10, 0.5), log_text()[-300:])
            ui.goto(HOME + "/")
            ui.settings()
            pg.select_option("#cfg-log-level", "info")
            wait(lambda: status()["logLevel"] == "info", 5)
            n1 = W().count("logOnlineUpdateFeedAnswered", log_text())
            asked1 = W().count("logAskingUpdateFeedWithRunningVersionAndKey", log_text())
            check_now()
            # Info: the check itself is in the log (its Info line), its debug line not (2026-12-18: the update areas'
            # debug-by-itself of the A -> B -> C phone test removed - C installed itself from B on the family's clock)
            check("... Info: the check happened (its Info line) and left no debug line",
                  wait(lambda: W().count("logAskingUpdateFeedWithRunningVersionAndKey", log_text()) > asked1, 10, 0.5)
                  and stays(lambda: W().count("logOnlineUpdateFeedAnswered", log_text()) == n1, 3)
                  and status()["logLevel"] == "info", log_text()[-300:])
            feed()
            o = check_now()
            check("Check now: the newer version found, Install offered",
                  o.get("available") == "99.0.0" and wait(lambda: pg.is_visible("#online-install"), 10, 0.3)
                  and "99.0.0" in pg.inner_text("#online-install"), o)
            # The switch with nothing newer on offer: switched on in the real install hour (the
            # 03:13 run, 2026-11-20) the clock rightly installed 99.0.0 at once and restarted -
            # the night install itself is part "install"
            feed(tag="v1.0.0")
            check_now()
            fw0 = status()["firmware"]
            for want in (True, False):
                pg.click("#cfg-autoupdate + .sl")
                check("Install new versions at night by themselves: %s - saved" % ("off" if not want else "on"), wait_cfg("autoUpdate", want), cfg().get("autoUpdate"))
            # The clock's own first check of its feed (a timer, FIRST_CHECK_AFTER_MS after its time is known - this part restarted
            # the clock above) may be in flight right now: its state is "checking" until the feed answered (2026-12-25, loop 3
            # pass 1: the read fell inside that ask - 02:05:40.2 - and the detail, read a moment later, said "idle"). What "nothing
            # installed" needs is that the clock ends IDLE - an install would stay "downloading" and this wait would run out.
            ended_idle = wait(lambda: online().get("state") == "idle", 15, 0.3)
            check("... nothing installed meanwhile (nothing newer offered)", bool(ended_idle) and status()["firmware"] == fw0,
                  {"firmware": status()["firmware"], "firmware before": fw0, "online": online()})
        if part == "download":
            # ── the download ──
            # each: the clock's message for it (Texts.h) and its filled parts
            cases = [("download answers 404", {"dl_code": 404}, ("answerOnlineUpdateDownloadFailed", W().text("answerOnlineUpdateFeedAnswerCode", 404))),
                     ("download cut short (half of it)", {"serve": data[:len(data) // 2]}, ("answerOnlineUpdateDownloadWrongSize", None, len(data))),
                     ("download longer than the feed says", {"serve": data + b"\0" * 1000}, ("answerOnlineUpdateDownloadWrongSize", None, len(data))),
                     ("package cut short, the feed saying that size", {"file": data[:len(data) // 2]}, ("answerUpdateRefusedFileIncomplete",)),
                     ("package damaged in the middle", {"file": bytes(damaged)}, ("answerUpdateRefusedDamagedFile",)),
                     ("package signed with another key", {"file": other_key}, ("answerUpdateRefusedSignatureMismatch",)),
                     ("package not signed", {"file": body0}, ("answerUpdateRefusedNotSigned",)),
                     ("package of an older version (the feed's tag says newer)", {"file": as_version("%d.0.0" % max(major - 1, 0))}, ("answerUpdateRefusedOlderVersion",)),
                     ("package two major versions ahead", {"file": as_version("%d.0.0" % (major + 2))}, ("answerUpdateRefusedCannotReadDataInstallIntermediateFirst",))]
            not_listed_yet("install")
            for name, k, want in cases:
                feed(**k)
                check_now()
                install_refused(name, want)
            # ... every one counted, each reason kept, the last first (Problems.h; the user, 2026-12-06: "it happened
            # 3 times" - not only the last one)
            rec = problems_now().get("install") or {}
            keep = jget("/api/tunables")["PROBLEM_REASONS_MAX"]
            newest = W().has(cases[-1][2][0], (rec.get("reasons") or [{}])[0].get("text", ""), *cases[-1][2][1:])
            check("%d failed installs: counted %d times, %d different reasons kept (at most %d), the newest first" % (len(cases), len(cases), min(len(cases), keep), keep),
                  rec.get("count") == len(cases) and len(rec.get("reasons") or []) == min(len(cases), keep) and newest and rec.get("first") and rec.get("last"),
                  {k2: rec.get(k2) for k2 in ("count", "first", "last")})
            check("... Settings says how many times, first and last, and how many reasons",
                  wait(lambda: PW().has("problemTimesMany", problem_text(pg, "install"), len(cases), rec.get("first"), rec.get("last"))
                       and PW().has("problemReasonsCount", problem_text(pg, "install"), min(len(cases), keep)), 10, 0.3), problem_text(pg, "install"))
            # ... "N different reasons" is a link to the reasons, without "OK, seen" (2026-12-22, the user: the reasons
            # showed only after pressing "OK, seen"; and they stood side by side - with 5 or 20 each a sliver)
            link = '[data-problem="install"] [data-reasons-link]'
            shown_n = len(rec.get("reasons") or [])
            reasons_popup = lambda how, label, expect_overflow: reasons_popup_of(pg, "install", how, label, expect_overflow)
            check("... the 'N different reasons' is a button (reached with the keyboard), saying how many the clock lists",
                  wait(lambda: pg.locator(link).count() == 1 and pg.is_visible(link), 10, 0.3)
                  and pg.evaluate("(s) => document.querySelector(s).tagName", link) == "BUTTON"
                  and pg.inner_text(link) == PW().text("problemReasonsCount", shown_n), pg.locator(link).count())

            reasons_popup("click", "the reasons link (window 1280x900)", True)
            reasons_popup("keyboard", "the reasons link, by keyboard (Enter)", True)
            try:
                pg.set_viewport_size(PHONE_VIEWPORT)
                page_settled(pg)
                reasons_popup("click", "the reasons link at 390 px wide", True)
                pg.set_viewport_size({"width": PHONE_VIEWPORT["width"], "height": 500})   # a short window (a phone turned, a keyboard up)
                page_settled(pg)
                reasons_popup("click", "the reasons link in a 390 x 500 px window", True)
            finally:
                pg.set_viewport_size({"width": 1280, "height": 900})
                page_settled(pg)
            # ... and still said after a restart, with when (2026-12-06, the user: a failure at night, the page opened
            # hours or days later - until then a restart forgot it)
            want = cases[-1][2]
            # written by the clock itself, so on a still screen (Display.h goodMomentToWrite: within its longest wait) -
            # by the morning after a night's failure long since; a restart seconds after it is not this case
            kept = lambda: W().has(want[0], read_clock_text(clock.fs / "online_install_failed.txt") if (clock.fs / "online_install_failed.txt").exists() else "", *want[1:])
            check("the last failed install kept in the clock's files (on a still screen)",
                  wait(kept, jget("/api/tunables")["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 30, 0.5))
            check("... after a restart of the clock", restart_clock(ui))
            o = check_now()
            said = lambda m: W().has("answerOnlineUpdateLastTryFailedSuffix", m, None, None) and W().has(want[0], m, *want[1:])
            check("... still said: when it was tried, and why it failed", o.get("available") and said(o.get("message", "")), o)
            check("... on the page too", wait(lambda: said(pg.inner_text("#online-state")), 10, 0.3), pg.inner_text("#online-state"))
            # ... and on the clock itself, until "OK, seen" (the user, 2026-12-06: a night install that failed must
            # reach the family on the clock - nobody opens Settings to look)
            problems = lambda: problem_text(pg, "install")
            listed = lambda: W().has("answerOnlineUpdateInstallFailedProblem", problems(), None, None) and W().has(want[0], problems(), *want[1:])
            check("... listed at the top of Settings, with when and why", wait(listed, 10, 0.3), problems())
            ERR = screen_text(jget("/api/texts"), "screenErrorSeeSettings", missing=lambda n: check("the clock lists a screen text %r (/api/texts)" % n, False))
            shown, seen_s = screen_shows(lambda s: ERR in s, 120)
            check("... the clock's screen: 'Error - see Settings'", bool(shown), seen_s[-2:])
            click_seen(pg, "install")
            check("OK, seen: off the clock's screen, Settings still lists it", never_rounds(lambda s: ERR in s, 2)
                  and wait(lambda: seen_now(pg, "install") and listed(), 10, 0.5), problems())
            check("... 'seen' kept in the clock's files (on a still screen)",
                  wait(lambda: kept_problem("install", clock).get("seen") is True, jget("/api/tunables")["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 30, 0.5),
                  kept_problem("install", clock))
            check("... after a restart: still listed as seen, not back on the screen", restart_clock(ui)
                  and wait(lambda: seen_now(pg, "install") and listed(), 30, 0.5) and never_rounds(lambda s: ERR in s, 2), problems())
            # ... and it fails again (the next night): a new occurrence - the earlier "OK, seen" is not for it, and a
            # page still showing the earlier one can't mark it (the user, 2026-12-06)
            tag1 = int((problems_now().get("install") or {}).get("tag") or 0)
            name, k, want = cases[0]
            feed(**k)
            check_now()
            install_refused(name + ", once more", want)
            again = lambda: W().has("answerOnlineUpdateInstallFailedProblem", problems(), None, None) and W().has(want[0], problems(), *want[1:])
            check("failed again: listed with the new reason, NOT seen - counted from 1 again (the earlier ones were seen)",
                  wait(lambda: again() and problem_seen("install") is False and pg.is_visible("#seen-install")
                       and PW().has("problemTimeOnce", problems()) and problems_now()["install"]["count"] == 1, 15, 0.5),
                  (problems(), problem_seen("install")))
            shown, seen_s = screen_shows(lambda s: ERR in s, 120)
            check("... back on the clock's screen: 'Error - see Settings'", bool(shown), seen_s[-2:])
            code, said = api_post("/api/problems/seen", {"which": "install", "tag": tag1})
            check("... 'OK, seen' from a page still showing the earlier failure: refused, this one stays unseen",
                  code == 409 and W().has("answerProblemChangedSinceShown", said) and problem_seen("install") is False, (code, said[:100], problem_seen("install")))
            click_seen(pg, "install")
            check("... 'OK, seen' for this one: taken", wait(lambda: seen_now(pg, "install"), 10, 0.5), problems())
            # left as found: no page control clears it - it goes when that version (or a newer one) runs: its file as
            # the clock reads it then (the version it names running), the clock started again (the next section's
            # checks must not meet it - 2026-12-06)
            must(lambda: kept_problem("install", clock).get("seen") is True and kept_problem("install", clock).get("count") == 1,
                 jget("/api/tunables")["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 30, 0.5, "online_update install problem: 'seen' written to the clock's file")
            running = status()["firmware"]
            clock.stop()
            lines = read_clock_text(clock.fs / "online_install_failed.txt").split("\n")
            (clock.fs / "online_install_failed.txt").write_text("\n".join([running] + lines[1:]), encoding="utf-8")
            clock.launch()
            must(synced, 90, 1, "online_update install problem: the clock synced after its start")
            ui.goto(HOME + "/")
            ui.settings()
            check("... that version running: put right, and seen already - nothing listed (the section leaves the clock as found)",
                  wait(lambda: "install" not in clock_problems(), 30, 0.5), clock_problems().get("install", ""))
        if part == "install":
            # Update emails (UpdateMail.h, 2026-11-28): the owner told of each update below - a stand-in of
            # the mail service (sim/mail_stand_in.py) confirms an address, then gets the clock's emails
            from mail_stand_in import MailStandIn
            mail = MailStandIn().start()
            feed_notes = ["Made-up line one of this release.", "Made-up line two."]
            mail.whats_new[pv] = feed_notes   # as the feed release's whats-new.txt
            mail_owner = "owner@example.com"
            api_post("/api/config", {"mailService": mail.url})
            api_post("/api/mail/code", {"address": mail_owner})
            # the code, and the clock done with the service's answer (a request is one at a time)
            wait(lambda: mail.code_for(mail_owner) and status().get("mail", {}).get("state") == "idle", 30, 0.5)
            api_post("/api/mail/confirm", {"code": mail.code_for(mail_owner) or ""})
            check("update emails: an address confirmed for this test (the mail service's stand-in)",
                  wait(lambda: cfg().get("mailTo") == mail_owner, 30, 0.5), cfg().get("mailTo"))

            def mail_about(subject_has):
                return [m for m in mail.sent if m["to"] == mail_owner and subject_has in m["subject"]]
            # ── accepted ──
            # One major version ahead, its highest number: still taken (vN reads v(N-1)'s data). The
            # package only SAYS that version (re-signed) - its firmware is this build, so after the
            # restart its web files are discarded as another version's and the clock says that update
            # "failed": that part is this test's doing, cleared at once.
            near = "%d.99.99" % (major + 1)
            feed(tag="v" + near, file=as_version(near))
            check_now()
            watch_restart()
            pg.click("#online-install")
            took = wait(lambda: online().get("state") in ("restarting",) or restarted(), 120, 0.5)
            check("package one major ahead (%s, from %s): accepted, installed, restarts" % (near, pv), took and back_after("online_update: the package one major ahead"),
                  (online(), seen))
            must(synced, 90, 1, "online_update: the clock synced after the one-major-ahead install")
            check("... its owner emailed that the update to %s did not work, the clock back on %s" % (near, pv),
                  wait(lambda: any(("failed " + near + " back to " + pv) in m["body"] for m in mail_about(near)), 120, 1),
                  [m["subject"] for m in mail.sent])
            api_post("/api/update/failed-seen", {})
            feed()
            ui.goto(HOME + "/")
            ui.settings()
            check_now()
            watch_restart()
            pg.click("#online-install")
            check("Install: downloaded (through the redirect), installed, the clock restarts into it - trial passed",
                  back_after("online_update: Install by the button", pv), (status().get("firmware"), status().get("updateState"), seen))
            must(synced, 90, 1, "online_update: the clock synced after Install by the button")
            check("... it said so in the log", W().has("logOnlineUpdateDownloading", log_text(), "99.0.0") and W().has("logUpdateTrialPassedKept", log_text()))
            # the owner's email: the version and its What's new - read by the service from the version's release
            # on the feed (Code.gs whatsNew_(); the stand-in's whats_new), never sent by the clock (2026-11-28).
            # Only a release (x.y.z) has one; a build between releases gets none.
            got = wait(lambda: [m for m in mail_about("now runs version " + pv)], 120, 1) or []
            sent = [r["req"] for r in mail.requests if (r.get("req") or {}).get("action") == "notify"]
            release = bool(re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", pv))
            check("... its owner emailed: now runs %s - What's new from the feed's release%s, none from the clock" % (pv, "" if release else " (none: not a release)"),
                  bool(got) and sent and not any("notes" in r for r in sent)
                  and (all(("- " + n) in got[-1]["body"] for n in feed_notes) if release else "- " not in got[-1]["body"]),
                  (got[-1]["body"][:300] if got else mail.sent))
            # The download's steps in the log at Info, in order (2026-12-18: they were Debug lines, seen only through
            # the phone test's debug-by-itself; the family's night install was read from them)
            lvl = status()["logLevel"]
            lt = log_text()
            # the last of each: earlier installs in this section said the same (the clock's lines, Texts.h)
            order = [W().last_at(n, lt, *f) for n, *f in (("logUpdateDownloadStartedExpectedBytes", "99.0.0"), ("logOnlineUpdateDownloadAnswered", "200"),
                                                         ("logUpdateDownloadEndedWithBytes",), ("logUpdateTrialPassedKept",))]
            check("... the download's steps in the log at %s, in order" % lvl,
                  lvl != "debug" and all(i >= 0 for i in order) and order == sorted(order), order)
            # ── automatic, at night ──
            # from midday on the clock, whatever the real hour: run at 03:xx it would install the
            # moment it heard of the version, before the watch below (2026-11-20, the night run)
            T = jget("/api/tunables")
            # The clock's own first check of its feed after its start (a timer: FIRST_CHECK_AFTER_MS after its time is known) is
            # waited for BEFORE this test's first Check now of this start - never after it. The clock keeps one "check wanted"
            # flag: a press and the timer falling together (the debug time moved below makes the clock fetch that day's calendar,
            # which holds its one network task ~2 s) become ONE ask, and the count "the clock asked more often than this test
            # pressed" then never holds (2026-12-21, loop 1 pass 3: 1 ask for the timer's and the press; 145 s, none more).
            # Waited for first, the log's asks are the timer's alone, and every press after it is an ask of its own.
            own_first_check_over("online_update: the clock's own first check of its feed after its start (before the night)")
            # nights apart: a night's try blocks the next for INSTALL_RETRY_GAP_HOURS (asked; the numbers run moves it) - the
            # same moment of the night, so whole days: at least two (as it was), more when the gap is longer
            nights_apart = max(2, -(-(T["INSTALL_RETRY_GAP_HOURS"] * 60 + 30) // (24 * 60)))
            # The test's own "tonight" lies nights_apart days after the clock's real day (2026-12-21, loop 1 pass 2: the
            # clock started at 02:55 PC time, inside its own night window, and made its night try by itself - recorded in
            # /night_install_try.txt; the test's 03:00 of the SAME day was then blocked by the gap, no night's ask came).
            # A day that far on has no try on record whatever the PC's hour; the rest of the section counts from it.
            today = (clock_today() + datetime.timedelta(days=nights_apart)).isoformat()
            api_post("/api/debug/time", {"local": today + "T12:00"})
            api_post("/api/config", {"autoUpdate": True})
            ui.goto(HOME + "/")
            ui.settings()
            check_now()
            watch_restart()
            # The night's moment is drawn anew each night (AUTO_INSTALL_AT_MINUTES +- SPREAD - asked, the numbers run moves
            # them): at the latest one a night can draw, every night's has come and its window is still open
            latest = T["AUTO_INSTALL_AT_MINUTES"] + T["AUTO_INSTALL_SPREAD_MINUTES"]
            at = "T%02d:%02d" % (latest // 60, latest % 60)
            day0 = datetime.date.fromisoformat(today)
            night_of = lambda days: (day0 + datetime.timedelta(days=days)).isoformat() + at
            nights = lambda: W().count("logOnlineUpdateAutomaticAtNight", log_text())
            nothings = lambda: W().count("logOnlineUpdateNightNothingToInstall", log_text())
            n_night = nights()
            # 1. The feed not answering at night (the user, 2026-12-17): the version the day's check found is installed
            # The refusal counted must be the night's: the clock's own first check after its last start (a timer, FIRST_CHECK_AFTER_MS
            # after its time is known) must be over before the feed is told to refuse - else it takes the refusal and the night's
            # question is answered (then the next own check is a day away, so nothing else is due). It was waited for above, before
            # the first press of this start (its sign: the clock's log has more asks of the feed in this start than the ones this
            # test pressed); the presses since have each been answered by the stand-in (check_now()).
            feed(code=500)
            h = F["hits"]
            armed_at = time.monotonic()   # pc-time-ok: order of this stand-in's own answers
            api_post("/api/debug/time", {"local": today + at})
            # its night's one question refused (one answered after the clock was moved to the night), the feed answers again
            # at once: the build it installs may ask before its trial is over (2026-12-19: quick timers, nudged - told 500
            # then, and its next check is a day later)
            must(lambda: any(t > armed_at for t in F["refused_times"]), T["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 60, 0.2,
                 "online_update: the clock asks its feed at its night moment")
            feed()   # answering again, offering 99.0.0
            check("%s, the feed not answering then, a newer version found during the day, the key: installed by itself, "
                  "the clock restarts into it" % at[1:], back_after("online_update: the install at night", pv), (online(), seen))
            check("... the feed was asked at night first", F["hits"] > h, (F["hits"], h))
            check("... logged as the night's", nights() == n_night + 1, nights() - n_night)
            watch_restart()   # from here: a restart = a second try
            # One try a night, across the restart the install makes (2026-12-06: the try was a timer in memory - after
            # the restart, still in the night's hour, the clock installed again 40 s later; a release failing its trial
            # would go in and back all hour). The feed still offers "99.0.0" (this build's package: still "newer"):
            # once the clock has heard it again after the restart, no second try - watched past the longest a try
            # waits for a still screen to note itself (Display.cpp FLASH_WRITE_MAX_WAIT_MS).
            # counted since the clock's own restart: it may hear it before this test has seen the restart
            heard = wait(lambda: W().has("logUpdateAvailableWhileRunning", W().this_start(log_text()), "99.0.0"),
                         (T["FIRST_CHECK_AFTER_MS"] + T["TRIAL_STABLE_MS"]) / 1000 + 120, 2)
            check("... back up, still in the night's hour, the feed still offering it: heard again", heard, online())
            check("... and not tried again tonight", heard and nights() == n_night + 1 and stays(lambda: nights() == n_night + 1 and not restarted(),
                  T["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 10, 1), (nights() - n_night, online()))
            # 2. The next night, the feed offering nothing newer (a release taken back since the day's check): asked,
            # its answer believed - nothing installed, though the day had found 99.0.0
            check("... the clock knows 99.0.0 before the next night", online().get("available") == "99.0.0", online())
            feed(tag="v" + pv)
            h, n_nothing = F["hits"], nothings()
            # a night past the gap on (the last try was at `at` of day 0)
            api_post("/api/debug/time", {"local": night_of(nights_apart)})
            asked = wait(lambda: F["hits"] > h and nothings() > n_nothing, T["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 60, 1)
            check("a later night, the feed now offering nothing newer: asked at night, 'nothing to install' logged",
                  asked, (F["hits"] - h, nothings() - n_nothing))
            check("... nothing installed, the newer version the day had found forgotten", asked and not online().get("available")
                  and stays(lambda: nights() == n_night + 1 and not restarted(), 15, 1), (nights() - n_night, online()))
            # 3. The night after, a version published since the day's check (none known): found at night and installed
            feed()
            watch_restart()
            h = F["hits"]
            api_post("/api/debug/time", {"local": night_of(2 * nights_apart)})
            check("a night after that, a version the day's check never saw: found at night, installed by itself, the clock "
                  "restarts into it", back_after("online_update: found and installed at night", pv), (online(), seen))
            check("... the feed asked at night, logged as the night's", F["hits"] > h and nights() == n_night + 2,
                  (F["hits"] - h, nights() - n_night))
            api_post("/api/config", {"updateFeed": test_feed()})   # the run's feed stand-in: "nothing newer", as every test clock's
            must(synced, 90, 1, "online_update: the clock synced after the feed was switched off")
            mail_off(mail)
    finally:
        stop_server(srv)
        api_post("/api/debug/time", {"offset": 0})
        api_post("/api/config", {"updateFeed": test_feed(), "autoUpdate": True})
        # A version the stand-in offered stays known to the clock until its next check (in memory) - the feed
        # stand-in is gone now, so a later section moving the time into the night's install hour had the clock
        # try it: "no connection", an install problem on the screen for the sections after (night of
        # 2026-12-13, a 2 a.m. pass). A restart forgets it, as every test clock starts: nothing offered.
        if status().get("online", {}).get("available"):
            restart_clock(ui)


@section
def online_update(ui, clock):
    """Updates from the internet (OnlineUpdate.h), the feed: failing, unreadable, not there (said at
    once; on the screen after 3 days; 'OK, seen' per problem), the real feed on GitHub, nothing newer,
    a release not ready (draft, package still arriving, no size), the log level, Check now, the switch."""
    _online_update(ui, clock, "feed")


@section
def online_update_download(ui, clock):
    """Updates from the internet, the download: failing, cut short, too long, damaged, signed with
    another key, not signed, versions too old / too new - each refused with its reason, no restart."""
    _online_update(ui, clock, "download")


@section
def online_update_install(ui, clock):
    """Updates from the internet, installed: a version one major ahead, Install (through the redirect,
    trial passed, its steps in the log), the night's automatic install without a key and with it."""
    _online_update(ui, clock, "install")


@section
def update_emails(ui, clock):
    """Update emails (UpdateMail.h): Send code (a wrong address refused), a code of the wrong length, a
    wrong one, the right one; the key in the settings file and backup only; Change (the old address told);
    Get log without addresses; the service's waits obeyed (its retryAfter, HTTP 429 Retry-After); Stop."""
    from mail_stand_in import MailStandIn
    pg = ui.page
    stand = MailStandIn().start()
    api_post("/api/config", {"mailService": stand.url})
    watch_done, own_samples = threading.Event(), []   # watch_own_question() below: its looks at the clock's own question
    try:
        ui.goto(HOME + "/")
        ui.settings()
        state = lambda: pg.inner_text("#mail-state")
        # not set - or just stopped, when a section before it in the lane ended with Stop (its status stays)
        check("Update emails: not set at first",
              wait(lambda: PW().has("mailNotSet", state()) or W().has("answerEmailUpdateEmailsStopped", state()), 10, 0.25)
              and pg.is_visible("#mail-send") and not pg.is_visible("#mail-stop"), state())
        check("... the clock's name above the address box (the emails carry it)",
              PW().has("mailForClock", pg.inner_text("#mail-for"), status().get("projectNameText")), pg.inner_text("#mail-for"))
        n = len(stand.requests)
        pg.fill("#mail-address", "not-an-address")
        pg.click("#mail-send")
        check("... a wrong address: refused in the clock's words, the service not asked",
              wait(lambda: W().has("answerEmailNotAnAddress", state(), "not-an-address"), 10, 0.25) and len(stand.requests) == n, state())
        # "Never email this address again" (every code email, the user 2026-11-28): the mailbox is blocked - any
        # spelling of it (Gmail's dots, a +tag, capitals); Undo allows it again
        stand.block_by_link("Never.Me+clock@gmail.com")
        n = len(stand.sent)
        pg.fill("#mail-address", "neverme@gmail.com")
        pg.click("#mail-send")
        check("a blocked mailbox (another spelling of it): refused in the clock's words, no email",
              wait(lambda: W().has("answerEmailAddressBlocked", state()), 30, 0.5) and len(stand.sent) == n, state())
        stand.block_by_link("neverme@gmail.com", on=False)
        pg.click("#mail-send")
        check("... Undo pressed: a code goes there again",
              wait(lambda: stand.code_for("neverme@gmail.com") and W().has("answerEmailCodeSent", state(), "neverme@gmail.com"), 30, 0.5), state())
        pg.click("#mail-change") if pg.is_visible("#mail-change") else None
        dad = "dad@example.com"
        pg.fill("#mail-address", dad)
        pg.click("#mail-send")
        check("Send code: the service mails a code there, the page says so (and where else to look)",
              wait(lambda: stand.code_for(dad) and W().has("answerEmailCodeSent", state(), dad), 30, 0.5), state())
        check("... the code box shown, the address waiting for its code",
              pg.is_visible("#mail-code") and pg.is_visible("#mail-confirm") and cfg().get("mailPending") == dad, cfg().get("mailPending"))
        digits = jget("/api/limits")["mailCodeDigits"]
        pg.fill("#mail-code", "12")
        pg.click("#mail-confirm")
        check("... a code of the wrong length: refused at once", wait(lambda: W().has("answerEmailCodeDigitCount", state(), str(digits)), 10, 0.25), state())
        code = stand.code_for(dad)
        pg.fill("#mail-code", "0" * digits if code != "0" * digits else "1" * digits)
        pg.click("#mail-confirm")
        check("... a wrong code: how many tries are left",
              wait(lambda: W().has("answerEmailWrongCodeTriesLeft", state(), str(stand.L["CODE_TRIES"] - 1)), 30, 0.5), state())
        pg.fill("#mail-code", code)
        pg.click("#mail-confirm")
        check("... the right code: confirmed, the page says where emails go",
              wait(lambda: W().has("answerEmailConfirmedUpdateEmailsGoTo", state(), dad), 30, 0.5) and cfg().get("mailTo") == dad and not cfg().get("mailPending"),
              (state(), cfg().get("mailTo")))
        saved = json.loads(read_clock_text(clock.fs / "config.json"))
        backup = jget("/api/backup")
        check("... its key: in the settings file and the backup, never on the page",
              bool(saved.get("mailKey")) and backup.get("config", {}).get("mailKey") == saved.get("mailKey") and "mailKey" not in cfg())
        cid = next((r["req"]["clockId"] for r in stand.requests if (r.get("req") or {}).get("clockId")), "")
        nvs = clock.state / "nvs_jclock.txt"
        page_text = json.dumps(cfg()) + json.dumps(status()) + json.dumps(backup)
        check("the clock's id: random, kept in the chip's NVS (not its files), never in the backup, settings or status",
              re.fullmatch(r"[0-9a-f]{16}", cid or "") and nvs.exists() and cid in nvs.read_text(encoding="utf-8")
              and cid not in page_text and not any(cid in f.read_text(encoding="utf-8", errors="replace")
                                                   for f in clock.fs.rglob("*") if f.is_file() and f.suffix in (".json", ".txt")),
              (cid, nvs.exists()))
        check("... the row now offers Change and Stop emails",
              pg.is_visible("#mail-change") and pg.is_visible("#mail-stop") and not pg.is_visible("#mail-send"))
        pg.click("#mail-change")
        check("Change: the address box again", pg.is_visible("#mail-address") and pg.is_visible("#mail-send"))
        mom = "mom@example.com"
        pg.fill("#mail-address", mom)
        pg.click("#mail-send")
        wait(lambda: stand.code_for(mom), 30, 0.5)
        # as a person: the page says the code is on its way (Confirm usable) before it is typed in - the email
        # can arrive before the clock has the service's answer (2026-12-03, the 1 s limit)
        wait(lambda: PW().has("mailCodeWaiting", pg.inner_text("#mail-state"), mom), 30, 0.1)
        pg.fill("#mail-code", stand.code_for(mom) or "")
        pg.click("#mail-confirm")
        # ... on the clock AND on the page, as a person sees it - the page's Change comes with its own next answer
        # (2026-12-10: waited for the clock only, Change was still hidden 2 s later on a slow confirmation)
        check("... confirmed: emails go to the new address; the old one is told",
              wait(lambda: cfg().get("mailTo") == mom and W().has("answerEmailConfirmedUpdateEmailsGoTo", state(), mom), 30, 0.5) and any(m["to"] == dad and "another address" in m["subject"] for m in stand.sent),
              [(m["to"], m["subject"]) for m in stand.sent])
        path = download(pg, "button:has-text('Get log')")
        text = path.read_text(encoding="utf-8") if path else ""
        check("Get log: the update emails' address left out", bool(text) and mom not in text and dad not in text, path)
        check("every request names the clock (its own name): one owner's clocks told apart",
              all((r.get("req") or {}).get("name") == status().get("projectNameText")
                  for r in stand.requests if (r.get("req") or {}).get("action") in ("register", "confirm")),
              [(r.get("req") or {}).get("name") for r in stand.requests])
        # The service's waits (the user, 2026-11-28: a server's waits are obeyed - and never "on the first
        # moment": NetHealth::waitUntilMs() adds a margin, asked from the clock): its own retryAfter ...
        t = jget("/api/tunables")
        held_s = lambda s: s + max(t["WAIT_MARGIN_MIN_MS"] / 1000, s * t["WAIT_MARGIN_PERCENT"] / 100)
        held_min = lambda s: -(-held_s(s) // 60)
        first_s = t["MAIL_STATUS_FIRST_MS"] / 1000
        statuses = lambda: sum(1 for r in stand.requests if (r.get("req") or {}).get("action") == "status")
        # The clock's own question to the service (UpdateMail.cpp: the daily "status", first MAIL_STATUS_FIRST_MS after each
        # start) is out for a while, as on a loaded PC (2026-12-22, loop 5 pass 3: it met the test's armed 429 and its click
        # - "Still waiting for the mail service", then a 1-minute wait instead of 2). The step that arms the service for ITS
        # request (or expects its click to be the next one) waits for the clock's own sign first: /api/status mail.questionPending.
        stand.delay_s = {"status": 5}   # long enough to be caught out by the watcher below, short of the clock's own 20 s limit
        mail_pending = lambda: bool((status().get("mail") or {}).get("questionPending"))

        def watch_own_question():
            """While the stand-in holds one of the clock's own questions (a request out, unanswered), ask the clock what it
            says: (questions answered so far, questionPending). A sample counts only if the question stayed held through
            the read - the clock's request was out the whole time, so the marker must be true. In a thread: the question
            comes whenever the clock's wait ends, in the middle of the test's own steps."""
            while not watch_done.is_set():
                if stand.held_now > 0:
                    n_answered = statuses()
                    try:
                        said = mail_pending()
                    except Exception:
                        said = None
                    if said is not None and stand.held_now > 0 and statuses() == n_answered:
                        own_samples.append((n_answered, said))
                watch_done.wait(0.05)
        threading.Thread(target=watch_own_question, daemon=True).start()

        def quiet_service(why):
            """No request out and none about to go on the clock's own: the next request the stand-in gets is the test's."""
            return must(lambda: not mail_pending(), 30, 0.25, "update_emails: the clock's own question to the service done - " + why)

        def own_question_answered(n_before, why):
            """The clock's own daily question after its start (n_before = the stand-in's status questions at that start):
            asked, answered, and the clock says nothing is out or coming any more - never a pause. While it is out (the
            stand-in holds it, delay_s) the clock must say so too: the marker itself is checked, true then, false after."""
            answered = must(lambda: statuses() > n_before, first_s + 120, 0.2, "update_emails: the clock's own daily question %s asked and answered" % why)
            quiet = quiet_service("after its own question %s" % why)
            mine = [s for n, s in own_samples if n >= n_before]   # taken while that question was out
            check("... the clock's own question %s: asked and answered, then none out or coming" % why, bool(answered and quiet),
                  (statuses() - n_before, mail_pending()))
            check("... while that question was out the clock said so on every look (mail.questionPending, %d looks)" % len(mine),
                  bool(mine) and all(mine), mine)
            return bool(answered and quiet and mine and all(mine))

        def kept_through_restart(asked_s, t_set):
            """The service's wait kept across a restart (ServerWaits.h - the user, 2026-12-14: every server's wait):
            in the clock's waits file first (kind 2: the clock has finished), the reset button, then still obeyed -
            nothing asked of the service. Then waited out (the service asked for it) before the next step asks it - and
            the clock's own first question after this start (deferred by that wait, it goes the moment the wait ends)
            asked and answered, so the next step's click and armed answer are not met by it."""
            quiet_service("before the restart")   # no question of the old start still out: its answer would count as the new one's
            n_status = statuses()
            ok = wait(lambda: kept_waits(clock.fs), t["FLASH_WRITE_MAX_WAIT_MS"] / 1000 + 20, 0.25)   # the only wait then: the service's
            ok = bool(ok) and restart_clock(ui)
            n_r = len(stand.requests)
            pg.click("#mail-change")
            pg.fill("#mail-address", "x@example.com")
            pg.click("#mail-send")
            ok = ok and wait(lambda: W().has("answerEmailServiceAskedToWait", state()), 10, 0.25) and stays(lambda: len(stand.requests) == n_r, 4, 0.5)
            time.sleep(max(0.0, t_set + held_s(asked_s) + 1 - time.time()))   # pause-ok: the service's own wait, out before it is asked again
            ok = own_question_answered(n_status, "after this start") and ok
            ui.goto(HOME + "/")   # the page as the next step expects it, as after restart_clock(): the address form closed
            ui.settings()
            return ok
        quiet_service("before the service is armed for the daily-limit answer")
        stand.force = {"error": "rate", "retryAfter": 4}
        pg.click("#mail-change")
        pg.fill("#mail-address", "x@example.com")
        pg.click("#mail-send")
        check("the service's daily limit: said", wait(lambda: W().has("answerEmailTooManyCodesToday", state()), 30, 0.5), state())
        t_set = time.time()   # the wait began before this moment: waited out from here, never too early
        stand.force = None
        n = len(stand.requests)
        pg.click("#mail-send")
        check("... its wait obeyed, with the clock's margin: nothing asked of it, the page says how long",
              wait(lambda: W().has("answerEmailServiceAskedToWait", state(), str(int(held_min(4)))), 10, 0.25) and stays(lambda: len(stand.requests) == n, 8, 0.5),
              (state(), len(stand.requests) - n, held_min(4)))
        check("... a restart doesn't end the wait (still obeyed after it), then waited out", kept_through_restart(4, t_set), state())
        # ... and an HTTP 429 with Retry-After
        quiet_service("before the service is armed for its HTTP 429")   # the restart's own question settled above; nothing else is due
        stand.http_wait = 4
        pg.click("#mail-change")
        pg.fill("#mail-address", "x@example.com")
        pg.click("#mail-send")
        # The clock's own wording around the code (its "HTTP " too) is its words - only the number is ours.
        check("an HTTP 429 from the service: said", wait(lambda: any("429" in g[0] for g in W().values("answerEmailServiceUnreachable", state())), 30, 0.5), state())
        t_set = time.time()
        stand.http_wait = None
        n = len(stand.requests)
        pg.click("#mail-send")
        check("... its Retry-After obeyed, with the margin", wait(lambda: W().has("answerEmailServiceAskedToWait", state(), str(int(held_min(4)))), 10, 0.25)
              and stays(lambda: len(stand.requests) == n, 8, 0.5), (state(), len(stand.requests) - n))
        check("... a restart doesn't end that one either, then waited out", kept_through_restart(4, t_set), state())
        # Stopped with the link in an email (the user, 2026-11-28: the clock must show it): the stand-in's
        # stop page pressed; the clock learns it at its daily question - the first one MAIL_STATUS_FIRST_MS
        # after a start (asked from the clock). A start AFTER the press, and a question counted only after it:
        # the restart above has its own first question, which may come before the press (2026-12-14, quick
        # timers: asked 2 s before it, "ok" - the next one a day later).
        cid = next((r["req"]["clockId"] for r in stand.requests if (r.get("req") or {}).get("clockId")), None)
        not_listed_yet("mail")
        check("the stop page's button pressed (the stand-in, as Code.gs stopFromLink())", stand.stop_by_link(cid))
        check("... its owner told by email, no Stop link in that one",
              any(m["to"] == mom and "stopped" in m["subject"] for m in stand.sent), [(m["to"], m["subject"]) for m in stand.sent])
        quiet_service("before the restart after the press")   # the question of the restart before it is settled: only the new start's counts
        n_status = statuses()
        check("... the clock restarted after the press (its first question comes after a start)", restart_clock(ui))
        t_up = time.time()
        asked = wait(lambda: statuses() > n_status, first_s - (time.time() - t_up) + 60, 1)
        check("the daily question: asked after the start (after the press)", asked, first_s)
        ui.goto(HOME + "/")
        ui.settings()
        stopped_line = lambda: problem_text(pg, "mail")
        check("... answered 'stopped': the address forgotten, Settings says so in red, by the email's link",
              wait(lambda: not cfg().get("mailTo") and W().has("answerEmailStoppedByLink", stopped_line(), mom), 30, 0.5)
              and W().has("answerEmailStoppedByLink", state(), mom) and pg.is_visible("#mail-send") and not pg.is_visible("#mail-stop"),
              (stopped_line(), state()))
        ERR = screen_text(jget("/api/texts"), "screenErrorSeeSettings", missing=lambda n: check("the clock lists a screen text %r (/api/texts)" % n, False))
        shown, seen_s = screen_shows(lambda s: ERR in s, 120)
        check("... the screen: 'Error - see Settings'", bool(shown), seen_s[-2:])
        check("... kept across a restart", restart_clock(ui) and W().has("answerEmailStoppedByLink", stopped_line(), mom), stopped_line())
        click_seen(pg, "mail")
        check("OK, seen: off the clock's screen, Settings still says it", never_rounds(lambda s: ERR in s, 2)
              and wait(lambda: seen_now(pg, "mail") and W().has("answerEmailStoppedByLink", stopped_line(), mom), 10, 0.5), stopped_line())
        codes = lambda: [m for m in stand.sent if m["to"] == mom and m["subject"].startswith("Your JewishClock code")]
        n_codes = len(codes())
        pg.fill("#mail-address", mom)
        pg.click("#mail-send")
        wait(lambda: len(codes()) > n_codes and pg.is_visible("#mail-code") and not pg.is_disabled("#mail-confirm"), 30, 0.2)   # the NEW code (the old one is mailed too)
        pg.fill("#mail-code", stand.code_for(mom) or "")
        pg.click("#mail-confirm")
        check("the address entered again and confirmed: emails go there, the notice gone",
              wait(lambda: cfg().get("mailTo") == mom and not stopped_line(), 30, 0.5), (cfg().get("mailTo"), stopped_line()))
        wait(lambda: pg.is_visible("#mail-stop") and not pg.is_disabled("#mail-stop"), 10, 0.2)   # as the page shows it (see check_now)
        pg.click("#mail-stop")
        check("Stop emails: forgotten here, the service told, the page says so",
              wait(lambda: W().has("answerEmailUpdateEmailsStopped", state()), 10, 0.25) and not cfg().get("mailTo") and not cfg().get("mailPending")
              and wait(lambda: stand.requests and (stand.requests[-1].get("req") or {}).get("action") == "stop", 30, 0.5),
              (state(), cfg().get("mailTo")))
        check("... its owner told by email that it was stopped in Settings",
              wait(lambda: sum(1 for m in stand.sent if m["to"] == mom and "stopped" in m["subject"]) == 2, 10, 0.5),
              [(m["to"], m["subject"]) for m in stand.sent])
    finally:
        watch_done.set()
        # stopped as its sections end (2026-12-10: a section ended early left the address set - settings can't put
        # it back, only Stop): mail_off() - a Stop of nothing is harmless. Its own failure (the clock gone) said, not
        # put in place of the section's.
        try:
            mail_off(stand)
        except Exception as e:
            print("     (update_emails: the emails not stopped at its end - %s: %s)" % (type(e).__name__, e), flush=True)
            stand.stop()


@section
def update_emails_quiet(ui, clock):
    """A clock that goes quiet (the user, 2026-11-28): the mail service's daily round (Code.gs daily(), the
    stand-in's) emails its owner after SILENT_DAYS without a word, again when it is back, warns
    EXPIRE_WARN_DAYS before EXPIRE_DAYS, then ends its emails - which the clock says in Settings at its next
    daily question (asked MAIL_STATUS_FIRST_MS after a start). Days pass on the stand-in's own clock."""
    from mail_stand_in import MailStandIn
    pg = ui.page
    stand = MailStandIn().start()
    api_post("/api/config", {"mailService": stand.url})
    t = jget("/api/tunables")
    first_s = t["MAIL_STATUS_FIRST_MS"] / 1000
    L = stand.L
    owner = "quiet@example.com"
    try:
        ui.goto(HOME + "/")
        ui.settings()
        state = lambda: pg.inner_text("#mail-state")
        pg.click("#mail-change") if pg.is_visible("#mail-change") else None
        pg.fill("#mail-address", owner)
        pg.click("#mail-send")
        wait(lambda: stand.code_for(owner) and pg.is_visible("#mail-code") and not pg.is_disabled("#mail-confirm"), 30, 0.2)
        pg.fill("#mail-code", stand.code_for(owner) or "")
        pg.click("#mail-confirm")
        check("an address confirmed", wait(lambda: cfg().get("mailTo") == owner, 30, 0.5), state())
        about = lambda has: [m for m in stand.sent if m["to"] == owner and has in m["subject"]]
        statuses = lambda: sum(1 for r in stand.requests if (r.get("req") or {}).get("action") == "status")

        def asked_after_restart():
            n = statuses()
            if not restart_clock(ui):
                return False
            return wait(lambda: statuses() > n, first_s + 90, 1)

        stand.days_pass(L["SILENT_DAYS"] - 1)
        stand.daily()
        check("%d day(s) quiet: no email yet" % (L["SILENT_DAYS"] - 1), not about("not been in touch"))
        stand.days_pass(1)
        stand.daily()
        stand.daily()
        check("%d days quiet: its owner emailed once (the next round: not again)" % L["SILENT_DAYS"],
              len(about("not been in touch")) == 1, [m["subject"] for m in stand.sent])
        check("... the clock asks its daily question (after a start): its owner told it is back",
              asked_after_restart() and wait(lambda: about("back in touch"), 10, 0.5), [m["subject"] for m in stand.sent])
        stand.days_pass(L["EXPIRE_DAYS"] - L["EXPIRE_WARN_DAYS"])
        stand.daily()
        check("%d days quiet: warned that its emails end %d days later" % (L["EXPIRE_DAYS"] - L["EXPIRE_WARN_DAYS"], L["EXPIRE_WARN_DAYS"]),
              len(about("update emails end")) == 1 and cfg().get("mailTo") == owner, [m["subject"] for m in stand.sent])
        not_listed_yet("mail")
        stand.days_pass(L["EXPIRE_WARN_DAYS"])
        stand.daily()
        check("%d days quiet: its emails ended, its owner told that the address was removed" % L["EXPIRE_DAYS"],
              len(about("this address was removed")) == 1 and not stand.clocks, [m["subject"] for m in stand.sent])
        stopped_line = lambda: problem_text(pg, "mail")
        check("... the clock learns it at its next question: the address forgotten, Settings says why, in red",
              asked_after_restart() and wait(lambda: not cfg().get("mailTo") and W().has("answerEmailStoppedExpired", stopped_line(), owner), 30, 0.5)
              and W().has("answerEmailStoppedExpired", state(), owner), (stopped_line(), state()))
        # left as found: the address entered again (the notice goes), then stopped (mail_off)
        pg.fill("#mail-address", owner)
        pg.click("#mail-send")
        wait(lambda: len([m for m in stand.sent if m["to"] == owner and "code" in m["subject"]]) == 2 and pg.is_visible("#mail-code") and not pg.is_disabled("#mail-confirm"), 30, 0.2)
        pg.fill("#mail-code", stand.code_for(owner) or "")
        pg.click("#mail-confirm")
        check("entered again: emails go there, the notice gone", wait(lambda: cfg().get("mailTo") == owner and not stopped_line(), 30, 0.5),
              (cfg().get("mailTo"), stopped_line()))
        mail_off(stand)
    finally:
        api_post("/api/config", {"mailService": NO_MAIL})
        stand.stop()


def raw(method, path, base=None, body=None, cookie=None, headers=None, timeout=20):
    """One request as an attacker sends it: no browser, no redirects followed -> (status, headers (lower case), body)."""
    import http.client
    u = urllib.parse.urlparse(base or HOME)
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
    h = dict(headers or {})
    if cookie:
        h["Cookie"] = cookie
    if body is not None and "Content-Type" not in h:
        h["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    except Exception as e:
        return 0, {}, str(e).encode()
    finally:
        c.close()


def form(obj):
    return "body=" + urllib.parse.quote(json.dumps(obj))


def registered_routes():
    """[(need, uri, method)] of every route the firmware registers (Access.h: all through WebUI::route())."""
    out = []
    for f in ("src/WebUI.cpp", "src/WiFiManager.cpp"):
        text = (ROOT / f).read_text(encoding="utf-8")
        out += re.findall(r'route\(Access::Need::(\w+),\s*"([^"]+)",\s*HTTP_(\w+)', text)
    return out


@section
def page_access(ui, clock):
    """Who may use the pages (Access.h, the user 2026-11-28: a page password for every page - "so even a
    direct URL attack won't bypass it" - off by default, the clock's own Wi-Fi password or one of its own;
    a code from the clock's screen for the actions that hand out or replace everything; tested for
    robustness and attacked): every registered route asked without a login, through both networks;
    path and method tricks; forged and outdated cookies; password guessing; uploads that must write
    nothing; "Forgot the password" by the screen code; the screen code on the page, wrong and right."""
    pg = ui.page
    t = jget("/api/tunables")
    L = jget("/api/limits")
    PW1 = "Test-Pass-%04d" % test_random("page_access").randrange(10000)
    state = lambda c=None: json.loads(raw("GET", "/api/access", cookie=c)[2] or b"{}")
    still = lambda: clock_state_reading().get("still", "")   # "no code on the screen" is asked of a clock that answers
    shown_code = lambda: (lambda v: v[0][0].replace(" ", "") if v else "")(W().values("screenAccessCode", still()))
    def code_to_type(ask):
        """The code the clock's screen shows right now, as a person reads it just before typing. Gone (it stays
        SCREEN_CODE_SHOW_MS): ask for a new one with `ask` - again while the clock says wait (its gap, doubled after a code
        not used: 429), as a person would."""
        gap_s = t["SCREEN_CODE_GAP_MS"] / 1000
        end = time.monotonic() + 3 * gap_s + 60   # pc-time-ok: the longest the clock's gap can ask a person to wait
        while time.monotonic() < end:   # pc-time-ok: as above
            c = shown_code()
            if c:
                return c
            ask()
            if wait(lambda: shown_code(), 10, 0.25):
                continue
            time.sleep(1.0)   # pause-ok: the clock's gap before a new code (429) runs out; asked again each second
        return ""

    jar = {"c": ""}   # the test's own logged-in cookie (from the clock's Set-Cookie)
    jc = lambda path: json.loads(raw("GET", path, cookie=jar["c"])[2] or b"{}")   # the test's requests, logged in
    clock_log = lambda: whole_log(lambda path: raw("GET", path, cookie=jar["c"])[2].decode("utf-8", "replace"))

    def cookie_of(h):
        v = h.get("set-cookie", "")
        return "; ".join(part.split(";")[0] for part in re.split(r",(?=\s*jc_)", v) if "=" in part.split(";")[0] and part.split(";")[0].split("=", 1)[1])

    def login(pw):
        st, h, b = raw("POST", "/api/login", body=form({"password": pw}))
        if st == 200:
            jar["c"] = cookie_of(h)
        return st, h, b.decode("utf-8", "replace")

    def all_off():
        for _ in range(3):
            a = state(jar["c"])
            if a.get("lock") == "off" and not a.get("screenCode"):
                return True
            if not a.get("loggedIn"):   # recover by the screen code (as someone at the clock)
                raw("POST", "/api/access/code", body=form({"purpose": "recover"}))
                wait(lambda: shown_code(), 10, 0.3)
                raw("POST", "/api/access/check", body=form({"code": shown_code()}))
                continue
            ck = jar["c"]
            if a.get("screenCode") and not a.get("screenOk"):
                raw("POST", "/api/access/code", body=form({"purpose": "screen"}), cookie=ck)
                wait(lambda: shown_code(), 10, 0.3)
                _, h, _ = raw("POST", "/api/access/check", body=form({"code": shown_code()}), cookie=ck)
                ck = "; ".join(x for x in (ck, cookie_of(h)) if x)
            raw("POST", "/api/access/settings", body=form({"lock": "off", "screenCode": False}), cookie=ck)
        return False

    try:
        a = state()
        check("off by default: no password, no screen code - every page as before",
              a.get("lock") == "off" and a.get("screenCode") is False and raw("GET", "/api/status")[0] == 200, a)
        ui.goto(HOME + "/")
        ui.settings()
        # ── the page password, its own, set on the page ──
        pg.select_option("#access-lock", "own")
        check("Its own: a password box", pg.is_visible("#access-pw"))
        pg.fill("#access-pw", "short")
        pg.click("#access-save")
        check("... too short: refused in the clock's words, nothing changed",
              wait(lambda: W().has("answerAccessPagePasswordLength", pg.inner_text("#toast"), str(L["pagePasswordMinChars"]), str(L["pagePasswordMaxChars"])), 10, 0.25)
              and state().get("lock") == "off", pg.inner_text("#toast"))
        pg.fill("#access-pw", PW1)
        pg.click("#access-save")
        on = wait(lambda: state().get("lock") == "own", 20, 0.25)
        shown = wait(lambda: pg.is_visible("#access-logout"), 20, 0.25)
        st_in = pg.evaluate("fetch('/api/status').then(r => r.status)")
        check("... saved: on, this browser still in (its login came with the save), Log out offered",
              on and shown and st_in == 200, (state(), shown, st_in))
        login(PW1)   # the test's own login too (its requests below that need one)
        ui.goto(HOME + "/")
        ui.settings()
        check("... the page in this browser works as before (a new load)", pg.is_visible("#access-save"), pg.url)
        saved = json.loads(read_clock_text(clock.fs / "config.json"))
        check("... kept only as a salted hash - the password itself in no file of the clock's",
              re.fullmatch(r"[0-9a-f]{64}", saved.get("pagePwHash", "")) and re.fullmatch(r"[0-9a-f]{32}", saved.get("pagePwSalt", ""))
              and not any(PW1.encode() in f.read_bytes() for f in clock.fs.rglob("*") if f.is_file()), sorted(saved))

        # ── every route without a login: refused, through both networks ──
        routes = registered_routes()
        check("the firmware's routes found (%d)" % len(routes), len(routes) > 60, len(routes))
        bad = []
        for base in (HOME, AP):
            for need, uri, method in routes:
                if need == "Open" or method not in ("GET", "POST"):
                    continue
                st, h, b = raw(method, uri, base=base, body=form({}) if method == "POST" else None)
                page = method == "GET" and not uri.startswith("/api/")
                ok = (st == 302 and h.get("location", "").endswith("/login")) if page else (st == 401 and h.get("x-access") == "login")
                if not ok and st != 404:   # 404: a setup-mode route the running clock doesn't have
                    bad.append((base[-4:], method, uri, st, h.get("x-access")))
        check("every route, both networks, without a login: refused (pages to /login, the rest 401 X-Access: login)", not bad, bad[:8])
        tricks = [("GET", "/api/backup/"), ("GET", "//api/backup"), ("GET", "/API/BACKUP"), ("GET", "/api/backup?x=1"),
                  ("GET", "/api/%62ackup"), ("GET", "/api/backup%00"), ("GET", "/api/backup/../backup"), ("HEAD", "/api/backup"),
                  ("OPTIONS", "/api/backup"), ("PUT", "/api/restore"), ("DELETE", "/api/events/list"), ("GET", "/nosuch.html"),
                  ("GET", "/api/nosuch"), ("GET", "/update-safe"), ("GET", "/index.html"), ("GET", "/index.html.gz"),
                  ("GET", "/config.json"), ("GET", "/events.json"), ("GET", "/log/diagnostic_log.txt")]
        leaks = []
        for m, path in tricks:
            st, h, b = raw(m, path)
            if st == 200 or b"wifiPassword" in b or b"mailKey" in b or b"apPassword" in b:
                leaks.append((m, path, st, b[:60]))
        check("path and method tricks (slashes, case, %%-codes, NUL, ../, HEAD/OPTIONS/PUT/DELETE, the files by name): none answered",
              not leaks, leaks[:6])
        # side effects that must not happen
        n0 = starts()
        n_not_update = len(W().values("answerUpdateRefusedNotAClockUpdateFile", clock_log()))
        raw("POST", "/api/factory-reset", body="")
        st, h, b = raw("POST", "/update", body=b"--x\r\nContent-Disposition: form-data; name=\"firmware\"; filename=\"a.jcupdate\"\r\n\r\nNOT AN UPDATE\r\n--x--\r\n",
                       headers={"Content-Type": "multipart/form-data; boundary=x"})
        st2, h2, _ = raw("POST", "/api/images/upload", body=b"--x\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.bmp\"\r\n\r\nBM\r\n--x--\r\n",
                         headers={"Content-Type": "multipart/form-data; boundary=x"})
        check("an update upload without a login: 401 before a byte is looked at (not even 'not an update')",
              st == 401 and h.get("x-access") == "login"
              and stays(lambda: len(W().values("answerUpdateRefusedNotAClockUpdateFile", clock_log())) == n_not_update, 2), (st, h.get("x-access")))
        # watched, not read once: a reset that went through restarts only after its answer left (letAnswersLeave())
        check("... a picture upload neither; a factory reset neither: the clock as it was, no restart (watched 3 s)",
              st2 == 401 and stays(lambda: starts() == n0, 3) and state(jar["c"]).get("lock") == "own" and jc("/api/status").get("synced"),
              (st2, starts() - n0))
        forged = ["jc_login=", "jc_login=0", "jc_login=" + "0" * 32, "jc_login=" + "f" * 32, "jc_login=" + "a" * 500,
                  "jc_login=x; jc_login=" + "0" * 32, "JC_LOGIN=" + "0" * 32]
        refusals = lambda: W().count("logWebRequestRefused", clock_log(), 401, "GET", "/api/config")
        r0 = refusals()
        bad = [c for c in forged if raw("GET", "/api/config", cookie=c)[0] != 401]
        check("forged login cookies: refused", not bad, bad)
        # the log (2026-12-02): every refusal logged, but a flood of the same as one line (the rest counted, "+N like it")
        check("... in the log: refusals of one kind at most one line, not %d" % len(forged),
              wait(lambda: refusals() >= max(r0, 1), 10, 0.5) and refusals() - r0 <= 1, (r0, refusals()))

        # ── guessing ──
        free, first_s = t["LOGIN_FREE_TRIES"], t["LOGIN_WAIT_FIRST_MS"] / 1000
        answers = [login("wrong-%d" % i) for i in range(free)]
        check("%d wrong passwords: 403 each, the clock's words; the last one says how long to wait" % free,
              all(a[0] == 403 for a in answers) and W().has("answerAccessWrongPassword", answers[0][2])
              and W().has("answerAccessWrongPasswordTryAgainIn", answers[-1][2], str(math.ceil(first_s))), [(a[0], a[2]) for a in answers])   # whole seconds, rounded up (Access.cpp)
        st, h, b = login(PW1)
        check("... the right one during the wait: not even tried (429, Retry-After)", st == 429 and h.get("retry-after"), (st, b))
        time.sleep(first_s + 0.5)
        st, h, b = login("wrong-again")
        check("... after the wait, wrong again: the wait doubles", st == 403 and W().has("answerAccessWrongPasswordTryAgainIn", b, str(math.ceil(2 * first_s))), (st, b))
        time.sleep(2 * first_s + 0.5)
        st, h, b = login(PW1)
        check("... then the right one: in, a cookie for this browser (HttpOnly, SameSite=Strict)",
              st == 200 and jar["c"].startswith("jc_login=") and "HttpOnly" in h.get("set-cookie", "") and "SameSite=Strict" in h.get("set-cookie", ""),
              (st, h.get("set-cookie")))
        check("... with it, any page and request", raw("GET", "/api/config", cookie=jar["c"])[0] == 200 and raw("GET", "/", cookie=jar["c"])[0] == 200)
        old = jar["c"]

        # ── the browser: Log out, the login page, wrong and right ──
        pg.click("#access-logout")
        check("Log out: the login page", wait(lambda: pg.url.endswith("/login"), 10, 0.25), pg.url)
        ui.goto(HOME + "/")
        check("... the settings page again: back to the login page", wait(lambda: pg.url.endswith("/login"), 10, 0.25), pg.url)
        pg.fill("#pw", "not-it")
        pg.click("button[type=submit]")
        check("... a wrong password there: the clock's words", wait(lambda: W().has("answerAccessWrongPassword", pg.inner_text("#msg")), 10, 0.25), pg.inner_text("#msg"))
        pg.fill("#pw", PW1)
        pg.click("button[type=submit]")
        # the login page goes on to the main page by itself: wait until that page has LOADED - the address
        # changes when its loading starts, and a click before its script ran did nothing (2026-11-30)
        check("... the right one: the settings page", wait(lambda: not pg.url.endswith("/login"), 10, 0.25), pg.url)
        pg.wait_for_load_state("load")
        ui.settings()

        # ── the clock's own Wi-Fi password ──
        pg.select_option("#access-lock", "ap")
        pg.click("#access-save")
        check("Same as the clock's own Wi-Fi: saved", wait(lambda: state().get("lock") == "ap", 10, 0.25), state())
        check("... the old login no longer counts (another password)", raw("GET", "/api/config", cookie=old)[0] == 401)
        ap_pw = json.loads(read_clock_text(clock.fs / "config.json")).get("apPassword", "")
        st, h, b = login(ap_pw)
        check("... its login: the clock's own Wi-Fi password", st == 200, (st, b))
        pg.select_option("#access-lock", "off")
        pg.click("#access-save")
        check("Off: saved, every page open again", wait(lambda: state().get("lock") == "off", 10, 0.25) and raw("GET", "/api/config")[0] == 200, state())
        pg.select_option("#access-lock", "ap")
        pg.click("#access-save")
        wait(lambda: state().get("lock") == "ap", 10, 0.25)

        # ── Forgot the password: the code on the clock's screen ──
        ui.new_visit()
        ui.goto(HOME + "/login")
        pg.click("#forgot")
        check("Forgot the password: a code on the clock's screen", wait(lambda: shown_code(), 10, 0.25) and pg.is_visible("#code"), still())
        tries = t["SCREEN_CODE_TRIES"]
        ask_again = lambda: pg.click("#forgot")   # a person whose code has gone from the screen asks for a new one
        # The code leaves the screen after SCREEN_CODE_SHOW_MS (30 s on quick builds, 24 s nudged): each step reads what the
        # screen shows right before it types, and a code gone is asked for again (a new code = the count of tries starts again)
        live, wrong = None, 0
        while wrong < tries - 1:
            cur = code_to_type(ask_again)
            if cur != live:
                live, wrong = cur, 0
            pg.fill("#code", "000000" if cur != "000000" else "111111")
            pg.click("#send")
            wait(lambda: W().has("answerAccessWrongCodeTriesLeft", pg.inner_text("#msg"), str(tries - 1 - wrong)), 10, 0.25)
            wrong += 1
        check("... wrong codes: how many tries are left", W().has("answerAccessWrongCodeTriesLeft", pg.inner_text("#msg"), "1"), pg.inner_text("#msg"))
        pg.fill("#code", code_to_type(ask_again))
        pg.click("#send")
        check("... the right one: the password off, the settings page - and nothing more (no screen-code rights)",
              wait(lambda: state().get("lock") == "off" and not pg.url.endswith("/login"), 15, 0.25)
              and "jc_screen" not in json.dumps(ui.ctx.cookies()), (state(), pg.url))
        st, h, b = raw("POST", "/api/access/check", body=form({"code": "123456"}))
        check("... a code used once is gone (no code shown now)", st == 403 and W().has("answerAccessNoCodeShownAskForNew", b.decode()) and wait(lambda: not still(), 10, 0.25), (st, b))
        gap = t["SCREEN_CODE_GAP_MS"] / 1000
        time.sleep(gap + 0.5)   # since the Forgot code
        st1 = raw("POST", "/api/access/code", body=form({"purpose": "screen"}))[0]
        wait(lambda: shown_code(), 10, 0.25)
        code1 = shown_code()
        st2 = raw("POST", "/api/access/code", body=form({"purpose": "screen"}))[0]
        check("a code on the screen; asked again meanwhile: that same one, not a new one",
              st1 == 200 and st2 == 200 and code1 and shown_code() == code1, (st1, st2, code1, shown_code()))
        for _ in range(tries):
            raw("POST", "/api/access/check", body=form({"code": "999999" if shown_code() != "999999" else "888888"}))
        st, h, b = raw("POST", "/api/access/check", body=form({"code": code1}))
        check("... %d wrong tries: that code void (the right one no longer works)" % tries, st == 403 and wait(lambda: not still(), 10, 0.25), (st, b))
        st, h, b = raw("POST", "/api/access/code", body=form({"purpose": "screen"}))
        check("... after a code not typed in right, the next one waits twice as long (%d s; 429, Retry-After)" % (2 * gap),
              st == 429 and abs(int(h.get("retry-after", 0)) - 2 * gap) <= 2 and W().has("answerAccessNewCodeIn", b.decode(), h.get("retry-after", "")),
              (st, h.get("retry-after"), b))
        time.sleep(2 * gap + 0.5)
        st = raw("POST", "/api/access/code", body=form({"purpose": "screen"}))[0]
        wait(lambda: shown_code(), 10, 0.25)
        _, h, _ = raw("POST", "/api/access/check", body=form({"code": shown_code()}))
        check("... then a new one, typed in right: a cookie for the guarded actions (this browser, for a while)",
              st == 200 and "jc_screen=" in h.get("set-cookie", "") and "Max-Age=%d" % (t["SCREEN_OK_MS"] / 1000) in h.get("set-cookie", ""),
              (st, h.get("set-cookie")))
        st, h, b = raw("POST", "/api/access/code", body=form({"purpose": "screen"}))
        check("... after a right one, the next code after %d s again (not doubled)" % gap,
              st == 429 and abs(int(h.get("retry-after", 0)) - gap) <= 2, (st, h.get("retry-after")))

        # ── the screen code for backup, export, restore ... ──
        ui.goto(HOME + "/")
        ui.settings()
        pg.click("#access-code + .sl")
        pg.click("#access-save")
        check("Code from the clock's screen: on", wait(lambda: state().get("screenCode") is True, 10, 0.25), state())
        need_screen = [(m, u) for n, u, m in routes if n == "Screen" and m in ("GET", "POST")]
        bad = [(m, u, st) for m, u in need_screen for st, h, _ in [raw(m, u, body=form({}) if m == "POST" else None)]
               if not (st == 401 and h.get("x-access") == "screen-code")]
        check("its actions without the code (%d: backup, restore, reset, updates...): 401 X-Access: screen-code" % len(need_screen),
              len(need_screen) >= 7 and not bad, bad)
        check("... everything else as before", raw("GET", "/api/config")[0] == 200 and raw("GET", "/api/events/list")[0] == 200)
        check("... a forged screen cookie: refused",
              raw("GET", "/api/backup", cookie="jc_screen=0." + "0" * 32)[0] == 401 and raw("GET", "/api/backup", cookie="jc_screen=99999999999." + "0" * 32)[0] == 401)
        time.sleep(t["SCREEN_CODE_GAP_MS"] / 1000 + 0.5)   # since the last code (typed in right: the gap as it was)
        # Export (settings too = the backup) on the page: the code asked, wrong once, then right
        pg.click("#scope-both")
        with pg.expect_download(timeout=60000) as dl:
            pg.click("button[onclick='downloadData()']")
            check("Export with settings: the page asks for the code on the clock's screen",
                  wait(lambda: pg.is_visible("#screen-code-box") and shown_code(), 15, 0.25), still())
            def ask_export_again():   # the code has gone from the screen: cancel, press Export again - a new code is asked
                if pg.is_visible("#screen-code-box"):
                    pg.click("#cf-buttons button:has-text('Cancel')")
                pg.click("button[onclick='downloadData()']")
                wait(lambda: pg.is_visible("#screen-code-box"), 10, 0.25)
            cur = code_to_type(ask_export_again)
            pg.fill("#screen-code-box", "000000" if cur != "000000" else "111111")
            pg.click("#cf-buttons button:has-text('OK')")
            wait(lambda: pg.is_visible("#screen-code-box") and W().has("answerAccessWrongCodeTriesLeft", pg.inner_text("#cf-body"), str(tries - 1)), 10, 0.25)
            check("... a wrong code: asked again, saying so", W().has("answerAccessWrongCodeTriesLeft", pg.inner_text("#cf-body"), str(tries - 1)), pg.inner_text("#cf-body"))
            pg.fill("#screen-code-box", code_to_type(ask_export_again))
            pg.click("#cf-buttons button:has-text('OK')")
        path = Path(dl.value.path()) if dl.value else None
        check("... the right one: the file downloads", path is not None and path.stat().st_size > 1000, path)
        check("... for a while, no code again (a second backup at once)", raw("GET", "/api/backup", cookie=None)[0] == 401
              and pg.evaluate("fetch('/api/backup').then(r => r.status)") == 200)
        ui.new_visit()
        ui.goto(HOME + "/")
        ui.settings()
        time.sleep(t["SCREEN_CODE_GAP_MS"] / 1000 + 0.5)
        pg.click("#access-code + .sl")
        pg.click("#access-save")
        check("turning it off needs the code too", wait(lambda: pg.is_visible("#screen-code-box"), 15, 0.25))
        pg.click("#cf-buttons button:has-text('Cancel')")
        check("... Cancel: not done, still on, the clock's words", wait(lambda: W().has("answerAccessScreenCodeNeeded", pg.inner_text("#toast")), 10, 0.25)
              and state().get("screenCode") is True, pg.inner_text("#toast"))
    finally:
        check("left as found: no password, no screen code", all_off(), state(jar["c"]))


@section
def clock_name(ui, clock):
    """The clock's name, followed to what it does (a chain, 2026-11-15): Save Wi-Fi with a new name ->
    the clock restarts with it: its own Wi-Fi's name on the radio, /api/status, the page's title, the
    screen's Wi-Fi line (first minutes after the start); then back. Found here: before, the radio
    kept the old name until some later restart while Settings and the screen said the new one."""
    pg = ui.page
    old = cfg()["projectName"]
    new = "UITClock"
    rename = lambda to: rename_clock(ui, to)

    check("Clock name typed, Save Wi-Fi: saved, the clock restarts with it", rename(new) and cfg()["projectName"] == new, cfg()["projectName"])
    check("... its own Wi-Fi is called that on the radio", wait(lambda: clock_state().get("apSsid") == new, 30, 0.5), clock_state().get("apSsid"))
    check("... /api/status says so", status().get("apSsid") == new, status().get("apSsid"))
    check("... the page came back by itself, its title the new name", wait(lambda: new in pg.title(), 60, 0.5), pg.title())
    wifi_line = screen_text(jget("/api/texts"), "screenClocksOwnWifiNameAndPassword", new, missing=lambda n: check("the clock lists a screen text %r (/api/texts)" % n, False))
    shown, seen_s = screen_shows(lambda t: wifi_line in t, 120)   # "Clock's Wi-Fi: <new> - password ..." up to the password
    check("... the screen's Wi-Fi line says the new name - the radio's", shown and clock_state().get("apSsid") == new, seen_s[-2:])
    check("... back to the old name: the clock restarts, the radio too",
          rename(old) and wait(lambda: cfg()["projectName"] == old and clock_state().get("apSsid") == old, 30, 0.5),
          (cfg()["projectName"], clock_state().get("apSsid")))
    n_up = starts()   # restarts counted by starts(), not by the uptime
    check("... the same name saved again: no restart, just 'Saved'", rename(old) and stays(lambda: starts() == n_up, 5, 0.5))
    # A name with Hebrew letters, straight to the clock (not through the page): only whole ASCII letters
    # and digits are kept (StringTools::normalize) - its Wi-Fi name never gets half a letter
    # (2026-11-21: the C library's isalnum() on a plain char was undefined for those bytes)
    n_up = starts()
    api_post("/api/config", {"projectName": "Uit שעון 2"})
    check("a name with Hebrew letters, sent to the clock: kept as its ASCII letters and digits",
          follow_restart(starts, up, n_up, "clock_name: a name with Hebrew letters", log)
          and wait(lambda: cfg()["projectName"] == "Uit2", 90, 1), cfg().get("projectName"))
    check("... its own Wi-Fi named so, whole letters only", wait(lambda: clock_state().get("apSsid") == "Uit2", 30, 0.5), clock_state().get("apSsid"))
    n_up = starts()
    api_post("/api/config", {"projectName": old})
    follow_restart(starts, up, n_up, "clock_name: the old name put back", log)
    must(lambda: cfg()["projectName"] == old, 90, 1, "clock_name: the old name back after its restart")
    must(synced, 90, 1, "clock_name: the clock synced after the old name's restart")
    # Two clocks may not share a name (the user, 2026-11-28): it is their own Wi-Fi's. Another network
    # around (in the simulator's world) with the name asked for: refused when typed ...
    w0 = world()
    twin = {"ssid": "UitTwin", "password": "", "bssid": "02:77:77:77:77:01", "rssi": -70, "channel": 6, "internet": False, "up": True}
    set_world(dict(w0, networks=w0["networks"] + [twin]))
    try:
        ui.goto(HOME + "/")
        ui.settings()
        n_up = starts()
        ui.clear_toast()
        pg.fill("#cfg-name", twin["ssid"])
        pg.click("button:has-text('Save Wi-Fi')")
        said = wait(lambda: W().has("answerClockNameTakenNotSaved", ui.toast(), twin["ssid"]) and ui.toast(), 60, 0.3)
        check("a name another Wi-Fi network nearby has: refused, saying why (the page waited for the clock's scan)",
              bool(said) and cfg()["projectName"] == old and starts() == n_up, (ui.toast(), cfg()["projectName"]))
        # ... and found later: another network appears with this clock's own name - the next scan says it
        not_listed_yet("name")
        set_world(dict(w0, networks=w0["networks"] + [dict(twin, ssid=old)]))
        http(HOME, "/api/wifi/networks?rescan=1")
        probs = lambda: problem_text(pg, "name")
        check("another network with this clock's name heard: Settings says so",
              wait(lambda: W().has("answerClockNameSharedWithNearbyNetwork", probs(), old), 60, 0.5), probs())
        ERR = screen_text(jget("/api/texts"), "screenErrorSeeSettings", missing=lambda n: check("the clock lists a screen text %r (/api/texts)" % n, False))
        shown, seen_s = screen_shows(lambda s: ERR in s, 120)
        check("... the screen: 'Error - see Settings'", bool(shown), seen_s[-2:])
        tag1 = seen_tag(pg, "name")
        click_seen(pg, "name")
        check("OK, seen: off the screen, still in Settings", never_rounds(lambda s: ERR in s, 2)
              and wait(lambda: seen_now(pg, "name") and W().has("answerClockNameSharedWithNearbyNetwork", probs(), old), 10, 0.5), probs())
        set_world(w0)
        http(HOME, "/api/wifi/networks?rescan=1")
        check("... that network gone: the next scan takes the notice away", wait(lambda: not probs(), 60, 0.5), probs())
        # ... and back: a new occurrence - the earlier "OK, seen" is not for it (the user, 2026-12-06: one occurrence
        # never confused with another), and a page still showing the earlier one can't mark this one
        set_world(dict(w0, networks=w0["networks"] + [dict(twin, ssid=old)]))
        http(HOME, "/api/wifi/networks?rescan=1")
        check("that network back: listed again, NOT seen", wait(lambda: problem_seen("name") is False and pg.is_visible("#seen-name"), 60, 0.5),
              (probs(), problem_seen("name")))
        shown, seen_s = screen_shows(lambda s: ERR in s, 120)
        check("... back on the clock's screen: 'Error - see Settings'", bool(shown), seen_s[-2:])
        code, said = api_post("/api/problems/seen", {"which": "name", "tag": tag1})
        check("... 'OK, seen' from a page still showing the first time: refused, this one stays unseen",
              code == 409 and W().has("answerProblemChangedSinceShown", said) and problem_seen("name") is False, (code, said[:100], problem_seen("name")))
        click_seen(pg, "name")
        check("... 'OK, seen' for this one: taken", wait(lambda: seen_now(pg, "name"), 10, 0.5), probs())
        set_world(w0)
        http(HOME, "/api/wifi/networks?rescan=1")
        check("... gone again", wait(lambda: not probs(), 60, 0.5), probs())
    finally:
        set_world(w0)


@section
def storage_problems(ui, clock):
    """Storage problems the clock found by itself (2026-12-02), on the page: a recycle bin it couldn't
    read (kept aside), and settings the flash refused when written (tried again) - each in Settings'
    problems box with its own 'OK, seen', the screen's 'Error - see Settings' until then."""
    pg = ui.page
    probs = lambda which: problem_text(pg, which)
    ERR = screen_text(jget("/api/texts"), "screenErrorSeeSettings", missing=lambda n: check("the clock lists a screen text %r (/api/texts)" % n, False))
    binf = clock.fs / "deleted_events.json"
    bin0 = read_clock_bytes(binf) if binf.exists() else None
    not_listed_yet("unreadable")
    clock.stop()
    binf.write_bytes(b"[{\"name\": \"cut off")
    clock.launch()
    must(synced, 90, 1, "storage_problems: the clock synced after starting with an unreadable bin")
    ui.goto(HOME + "/")
    ui.settings()
    check("a recycle bin the clock can't read: Settings says it's kept aside",
          wait(lambda: W().has("answerFileUnreadableAtStartKeptAside", probs("unreadable")), 30, 0.5), probs("unreadable"))
    shown, seen_s = screen_shows(lambda s: ERR in s, 120)
    check("... the screen: 'Error - see Settings'", bool(shown), seen_s[-2:])
    click_seen(pg, "unreadable")
    check("OK, seen: off the screen, still in Settings", never_rounds(lambda s: ERR in s, 2)
          and wait(lambda: seen_now(pg, "unreadable") and W().has("answerFileUnreadableAtStartKeptAside", probs("unreadable")), 10, 0.5), probs("unreadable"))
    # put back as it was (no page control removes a kept file - the clock keeps it for a repair by hand)
    clock.stop()
    shutil.rmtree(clock.fs / "unreadable", ignore_errors=True)
    (clock.fs / "unreadable_seen.txt").unlink(missing_ok=True)
    if bin0 is None:
        binf.unlink(missing_ok=True)
    else:
        binf.write_bytes(bin0)
    clock.launch()
    must(synced, 90, 1, "storage_problems: the clock synced after the bin was put back")
    ui.goto(HOME + "/")
    ui.settings()
    # settings the flash refuses when written: changed (room enough when asked), the flash full before the write
    T = jget("/api/tunables")
    speed = cfg()["scrollSpeed"]
    saved_speed = lambda: json.loads(read_clock_text(clock.fs / "config.json")).get("scrollSpeed")

    def full_before_its_write(what):
        n = flash_full_before_its_write(clock.fs, lambda: api_post("/api/config", {"scrollSpeed": speed % 9 + 1}),
                                        lambda: api_post("/api/config", {"scrollSpeed": speed}), saved_speed, speed,
                                        T["CONFIG_SAVE_QUIET_MS"] / 1000, stays, wait)
        refused_at[0] = time.monotonic()   # pc-time-ok: a bound on the clock's doubling retry gap, not a decision
        check("%s: the flash full before the clock's write (%s)" % (what, "attempt %d" % n if n else "3 attempts, the clock wrote first each time"), n > 0)

    refused_at = [0.0]   # when the first refused save happened (the clock's retries: FIRST, then twice as long each time)
    not_listed_yet("save")
    full_before_its_write("settings the flash refused")
    try:
        check("settings the flash refused: Settings says so, with the reason",
              wait(lambda: W().has("answerSettingsSaveProblemKeepsTrying", probs("save")), T["CONFIG_SAVE_QUIET_MS"] / 1000 + 70, 0.5), probs("save"))
        shown, seen_s = screen_shows(lambda s: ERR in s, 120)
        check("... the screen: 'Error - see Settings'", bool(shown), seen_s[-2:])
        click_seen(pg, "save")
        check("OK, seen: off the screen, still in Settings", never_rounds(lambda s: ERR in s, 2)
              and wait(lambda: seen_now(pg, "save") and W().has("answerSettingsSaveProblemKeepsTrying", probs("save")), 10, 0.5), probs("save"))
    finally:
        (clock.fs / "filler.bin").unlink(missing_ok=True)
    # The clock's tries (Storage.cpp cfgSaved): at FIRST, then 3 x FIRST, 7 x FIRST... after the first refusal (each gap twice
    # the one before). The next try after room came back is at most one gap away, and a gap is never longer than the time
    # since the first refusal + FIRST: that is the limit (the clock shows no sign of its next try, so it is its rule).
    since_refused_s = time.monotonic() - refused_at[0]   # pc-time-ok: bound of the clock's doubling gap
    check("... room again: saved by the clock's next try, gone from Settings",
          wait(lambda: not probs("save") and json.loads(read_clock_text(clock.fs / "config.json")).get("scrollSpeed") == speed % 9 + 1,
               since_refused_s + T["CFG_RETRY_FIRST_MS"] / 1000 + 90, 1), probs("save"))
    api_post("/api/config", {"scrollSpeed": speed})
    # ... and the clock restarting while its save still fails: those changes are lost - said after the restart (a
    # note in the chip's NVS: memory and LittleFS can't carry it), until "OK, seen" (the user, 2026-12-06)
    wait(lambda: json.loads(read_clock_text(clock.fs / "config.json")).get("scrollSpeed") == speed, 30, 0.5)
    not_listed_yet("lost")
    full_before_its_write("settings refused again")
    try:
        # a new occurrence: the "OK, seen" given for the first one doesn't count for it (the user, 2026-12-06)
        check("settings refused again: listed again, NOT seen - the earlier 'OK, seen' was for the earlier one",
              wait(lambda: W().has("answerSettingsSaveProblemKeepsTrying", probs("save")), T["CONFIG_SAVE_QUIET_MS"] / 1000 + 70, 0.5)
              and problem_seen("save") is False and pg.is_visible("#seen-save"), (probs("save"), problem_seen("save")))
        shown, seen_s = screen_shows(lambda s: ERR in s, 120)
        check("... back on the clock's screen: 'Error - see Settings'", bool(shown), seen_s[-2:])
        check("... and the clock restarts (its reset button) before a try works", restart_clock(ui, writes_can_wait=False), probs("save"))
    finally:
        (clock.fs / "filler.bin").unlink(missing_ok=True)
    lost = lambda: W().has("answerSettingsLostAtRestart", probs("lost"), None, None)
    check("after the restart: Settings says the latest changes were lost, with when and why - and they were",
          wait(lost, 30, 0.5) and cfg()["scrollSpeed"] == speed, (probs("lost"), cfg()["scrollSpeed"]))
    shown, seen_s = screen_shows(lambda s: ERR in s, 120)
    check("... the screen: 'Error - see Settings'", bool(shown), seen_s[-2:])
    click_seen(pg, "lost")
    check("OK, seen: gone from Settings and from the screen", wait(lambda: not lost(), 10, 0.5) and never_rounds(lambda s: ERR in s, 2), probs("lost"))
    check("... and stays gone after another restart", restart_clock(ui) and stays(lambda: not lost(), 10), probs("lost"))


@section
def ap_password_change(ui, clock):
    """The clock's own Wi-Fi password: Settings' Change (2026-11-15) - too short, not plain letters,
    the same one, Cancel; a new one: saved, the clock restarts with it (its own Wi-Fi uses it, the
    setup / status line and Settings say it); back to the old one."""
    pg = ui.page
    lim = jget("/api/limits")
    lo, hi = lim["apPasswordMinChars"], lim["apPasswordMaxChars"]
    old = cfg()["apPassword"]
    btn = "#cf-buttons button >> nth=0"
    ui.goto(HOME + "/")
    ui.settings()
    pg.locator("#cfg-ap-change").scroll_into_view_if_needed()
    pg.click("#cfg-ap-change")
    check("Change: asks for the new password, 'Change and restart' off while empty",
          modal_open(pg, "modal-confirm") and pg.is_visible("#ap-pw-box") and pg.is_disabled(btn))
    pg.fill("#ap-pw-box", "x" * (lo - 1))
    check("... %d characters: said in red, still off" % (lo - 1), pg.is_disabled(btn) and ("%d to %d" % (lo, hi)) in pg.inner_text("#ap-pw-said"),
          pg.inner_text("#ap-pw-said"))
    check("... the box takes at most %d" % hi, pg.get_attribute("#ap-pw-box", "maxlength") == str(hi))
    ui.ask_answer("Cancel")
    check("... Cancel: unchanged", cfg()["apPassword"] == old)
    for label, pw, want in [("Hebrew letters", "סיסמה12345", ("answerClocksOwnWifiPasswordNotChanged", W().text("answerOnlyPlainEnglishCharactersAllowed"))), ("the same one", old, ("answerClocksOwnWifiPasswordSameAsCurrent",))]:
        pg.click("#cfg-ap-change")
        pg.fill("#ap-pw-box", pw)
        ui.clear_toast()
        ui.ask_answer("Change and restart")
        said = ui.wait_toast()
        check("... %s: refused by the clock, saying why" % label, W().has(want[0], said, *want[1:]) and cfg()["apPassword"] == old, said)
    # Every sign of an English keyboard, and a space (the user, 2026-11-15: no angry call about an
    # underscore) - the tricky ones for JSON / the page / the settings file too: " \ ' ` < >
    new = "Aa1 ~!@#$%^&*()_+-=[]{}\\|;:'\",.<>/?`"
    check("... the test password has all 32 signs of a keyboard", sum(1 for c in new if not c.isalnum() and c != " ") == 32, new)
    n_up = starts()   # restarts counted by starts(), not by the uptime
    pg.click("#cfg-ap-change")
    pg.fill("#ap-pw-box", new)
    check("... a good one (%d characters): on" % len(new), not pg.is_disabled(btn) and pg.inner_text("#ap-pw-said") == "%d characters" % len(new))
    ui.ask_answer("Change and restart")
    check("... saved, the clock restarts with it",
          follow_restart(starts, up, n_up, "ap_password_change: Change and restart", log) and wait(synced, 120, 1), (n_up, starts()))
    check("... its settings and file have it", cfg()["apPassword"] == new and
          json.loads(read_clock_text(clock.fs / "config.json")).get("apPassword") == new)
    ui.goto(HOME + "/")
    ui.settings()
    check("... Settings shows it after the restart", wait(lambda: new in pg.inner_text("#cfg-ap"), 30, 0.5), pg.inner_text("#cfg-ap"))
    shown, seen_s = screen_shows(lambda t: W().has("screenClocksOwnWifiNameAndPassword", t, None, new), 120)
    check("... the clock's screen says it (status slide, first minutes after the start)", shown, seen_s[-3:])
    st = clock_state()
    check("... and its own Wi-Fi (the radio stand-in) uses it", st.get("apPass") == new, st.get("apPass"))
    n_up = starts()   # restarts counted by starts(), not by the uptime
    code, said = api_post("/api/ap-password", {"password": old})
    check("... back to the old one", code == 200, said)
    # Its restart waited for, not just the answer: the next section met a clock half-way through
    # it once (connection refused - 2026-11-15)
    check("... the clock restarted with it",
          follow_restart(starts, up, n_up, "ap_password_change: back to the old one", log)
          and wait(lambda: synced() and cfg()["apPassword"] == old, 120, 1), (n_up, starts()))


@section
def update_key(ui, clock):
    """The update key (UpdateKeyState.h, 2026-11-17): its id in Settings, no Clear; Paste a key
    replaces it (asks, names the old key, Cancel / not a key / a new key); a package signed with
    another key refused; the right key back -> installed, the firmware writes its key; a setting
    with no usable key -> the firmware's own at the next start."""
    sys.path.insert(0, str(ROOT / "utils"))
    import update_key as uk
    pub = uk.header_public_der()
    want_id = uk.key_id(pub)
    other_pem = OUT / "files" / "other_update_key.pem"   # a second key, made for this run
    other_pem.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([uk.openssl(), "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(other_pem)], check=True, capture_output=True)
    other = uk.public_der(other_pem)
    other_id = uk.key_id(other)
    pg = ui.page
    pkg, pv = make_package()
    ui.goto(HOME + "/")
    ui.settings()
    check("Settings: the update key's id", wait(lambda: pg.inner_text("#upd-key") == want_id, 10, 0.3) and status().get("updateKeyId") == want_id,
          pg.inner_text("#upd-key"))
    check("... no Clear (no key = nothing installed), Paste a key there", pg.locator("#upd-key-clear").count() == 0 and pg.is_visible("#upd-key-paste"))
    code, _ = api_post("/api/update/key-clear", {})
    check("... nor a Clear route", code == 404 and status().get("updateKeyId") == want_id, code)
    use_btn = "#cf-buttons button >> nth=0"
    pg.locator("#upd-key-paste").scroll_into_view_if_needed()
    pg.click("#upd-key-paste")
    check("Paste a key: asks for it, names the key it replaces, 'Use this key' off",
          modal_open(pg, "modal-confirm") and pg.is_visible("#upd-key-box") and pg.is_disabled(use_btn) and want_id in pg.inner_text("#modal-confirm"))
    ui.ask_answer("Cancel")
    check("... Cancel: the key stays", status().get("updateKeyId") == want_id)
    pg.click("#upd-key-paste")
    pg.fill("#upd-key-box", "not a key")
    check("... not a key: said, still off", wait(lambda: PW().has("answerNotAnUpdateKey", pg.inner_text("#upd-key-said")), 10, 0.3) and pg.is_disabled(use_btn),
          pg.inner_text("#upd-key-said"))
    pg.fill("#upd-key-box", " ".join(other.hex()[i:i + 32] for i in range(0, len(other.hex()), 32)))   # as copied: in lines
    check("... a new key (in pieces, as copied): its id, on", wait(lambda: other_id in pg.inner_text("#upd-key-said"), 10, 0.3) and not pg.is_disabled(use_btn),
          pg.inner_text("#upd-key-said"))
    ui.ask_answer("Use this key")
    check("... used: it replaced the old one, Settings shows it", wait(lambda: status().get("updateKeyId") == other_id and pg.inner_text("#upd-key") == other_id, 10, 0.3),
          pg.inner_text("#upd-key"))
    check("... saved in its settings", wait(lambda: json.loads(read_clock_text(clock.fs / "config.json")).get("updateKey") == other.hex(), 15, 0.5))
    code, said = api_post("/api/update/key-set", {"key": "00" * 91})
    check("a wrong key pasted (route): refused, the key unchanged", code == 400 and W().has("answerNotAnUpdateKey", said.decode("utf-8", "replace")) and status().get("updateKeyId") == other_id, said)
    if pkg:
        ui.goto(HOME + "/update.html")
        check("the update page with a key: no warning", not wait(lambda: pg.is_visible("#nokey"), 3, 0.3))
        pg.set_input_files("#fileInput", str(pkg))
        n0 = starts()
        pg.click("#goBtn")
        # nothing installed = no restart (the test package is this very version: "firmware" says nothing)
        check("... a package signed with the old key: refused, says why, nothing installed",
              wait(lambda: W().has("answerUpdateRefusedSignatureMismatch", pg.inner_text("#msg")), 120, 1) and stays(lambda: starts() == n0, 8, 1),
              pg.inner_text("#msg"))
        code, said = api_post("/api/update/key-set", {"key": pub.hex()})
        check("the right key pasted back (route): set", code == 200 and status().get("updateKeyId") == want_id, said)
        ui.goto(HOME + "/update.html")
        pg.set_input_files("#fileInput", str(pkg))
        n1 = starts()
        pg.click("#goBtn")
        check("... the same package now: installed (Done)", wait(lambda: pg.inner_text("#msg").startswith("Done!"), 400, 2), pg.inner_text("#msg"))
        # kept, not made: the key was set just before - what this proves is that the install (a restart, counted)
        # left it in place (2026-12-13: without the restart counted, it held whether or not anything was installed)
        check("... the clock restarted with it, and kept the key", follow_restart(starts, up, n1, "update_key: the install with the right key", log)
              and wait(lambda: status().get("updateKeyId") == want_id, 30, 1),
              (starts() - n1, status().get("updateKeyId")))
        must(synced, 90, 1, "update_key: the clock synced after the install")
    else:
        api_post("/api/update/key-set", {"key": pub.hex()})
    # A settings file with no usable key (edited by hand, damaged): the firmware writes its own at its start
    for bad in ("", "not hex at all"):
        clock.stop()
        f = clock.fs / "config.json"
        c = json.loads(f.read_text(encoding="utf-8"))
        c["updateKey"] = bad
        f.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
        clock.launch()
        check("a settings file whose key is %s: the firmware's own key at the start" % (repr(bad) if bad else "empty"),
              wait(lambda: status().get("updateKeyId") == want_id, 90, 1)
              and wait(lambda: json.loads(f.read_text(encoding="utf-8")).get("updateKey") == pub.hex(), 30, 1), (wait(status, 2) or {}).get("updateKeyId"))
        must(synced, 90, 1, "update_key: the clock synced after a settings file with a bad key")
    # An older version (agreed 2026-11-13): refused, saying why; the page then offers
    # "install the older version and erase everything" (not done here - the drill does it)
    # The family's version's package: nothing older is tested (the user, 2026-12-10; until then 2.1.2's)
    old_v = (ROOT / "sim" / "family_version.txt").read_text().strip()
    old = Path("C:/pio3/jc_clean/dist/%s/JewishClock-update-%s.jcupdate" % (old_v, old_v))
    check("the family's version's package is there, to be refused as older", old.exists(), str(old))
    if old.exists():
        data = old.read_bytes()
        body = data[:data.rindex(b"JCSIG1")] if b"JCSIG1" in data[-200:] else data
        sig = uk.sign(body)
        signed = OUT / "files" / ("older-%s.jcupdate" % old_v)
        signed.write_bytes(body + b"JCSIG1" + len(sig).to_bytes(2, "little") + sig)
        ui.goto(HOME + "/update.html")
        pg.set_input_files("#fileInput", str(signed))
        pg.click("#goBtn")
        check("an older version from the update page: refused, says why", wait(lambda: W().has("answerUpdateRefusedOlderVersion", pg.inner_text("#msg")), 120, 1), pg.inner_text("#msg"))
        check("... and offers to install it with everything erased", pg.is_visible("#olderBox"))
        pg.check("#eraseOk")
        check("... (ticked: Update with erase on)", pg.is_checked("#eraseOk"))
        pg.uncheck("#eraseOk")
        check("... nothing changed on the clock", status().get("firmware") != old_v)


def clock_local():
    """The clock's local time now (its debug offset included), as a datetime."""
    s = status()
    return datetime.datetime.utcfromtimestamp(s["utcTime"] + s.get("utcOffsetSec", 0))


@section
def debug_time(ui, clock):
    """Debug time: Shift by d/h/min, Set to (Gregorian), Set to (Hebrew) - every month, letters/digits/short years, wrong dates - Back to real time; the screen follows."""
    pg = ui.page
    today = clear_of_midnight()   # before the page loads: its date fields are filled at load (2026-11-30: loaded at
    ui.goto(HOME + "/")           # 23:58, then the wait past midnight - the fields still said yesterday)
    ui.settings()
    real = clock_local()
    # (the Hebrew ones come from the clock's conversion - after midnight it may be busy
    # fetching the new day's calendar: failed once at 00:04 reading them at once)
    wait(lambda: pg.input_value("#dbg-hy") != "" and pg.input_value("#dbg-hd") != "", 10)
    check("the date fields start at today", pg.input_value("#dbg-g")[:10] == today.isoformat() and pg.input_value("#dbg-hy") != "" and pg.input_value("#dbg-hd") != "",
          (pg.input_value("#dbg-g"), pg.input_value("#dbg-hd"), pg.input_value("#dbg-hm"), pg.input_value("#dbg-hy")))
    # Shift
    pg.fill("#dbg-d", "3")
    pg.fill("#dbg-h", "2")
    pg.fill("#dbg-m", "30")
    said, done = ui.click_until_done("button[onclick='debugShift()']", "debugTimeSetDone")
    want = 3 * 86400 + 2 * 3600 + 30 * 60
    check("Shift by 3 d 2 h 30 min", cfg()["debugTimeOffset"] == want and PW().has("debugTimeSet", said), (cfg()["debugTimeOffset"], said))
    check("... then, when the clock reports it, that date's calendar loaded (the message replaced)", PW().has("debugTimeSetDone", done), done)
    d = (clock_local() - real).total_seconds()
    check("... the clock's time moved so", abs(d - want) < 120, d)
    check("... the page says so", "+3 d" in pg.inner_text("#dbg-state") or "3 d" in pg.inner_text("#dbg-state") or pg.inner_text("#dbg-state") != "Real time", pg.inner_text("#dbg-state"))
    # Gregorian
    pg.fill("#dbg-g", "2027-04-23T21:30")
    _, done = ui.click_until_done("button[onclick='debugSetGregorian()']", "debugTimeSetDone")
    check("... its calendar loaded, said when the clock reports it", PW().has("debugTimeSetDone", done), done)
    check("Set to (Gregorian) 23 Apr 2027 21:30", wait(lambda: clock_local().strftime("%Y-%m-%d %H:%M") in ("2027-04-23 21:30", "2027-04-23 21:31"), 10), clock_local())   # pc-time-ok: clock_local() is the clock's time
    pg.fill("#dbg-g", "")
    check("Gregorian empty: says to choose one", "Choose a date" in ui.click_msg("button[onclick='debugSetGregorian()']"))
    # Hebrew: every month of 5787 (a leap year: Adar = Adar I, and Adar II), day 10, at 12:00
    pg.fill("#dbg-ht", "12:00")
    bad = []
    for m in H_MONTHS + ["אדר ב׳"]:
        pg.fill("#dbg-hd", "10")
        pg.select_option("#dbg-hm", m)
        pg.fill("#dbg-hy", "תשפ״ז")
        said, done = ui.click_until_done("button[onclick='debugSetHebrew()']", "debugTimeSetDone")
        want_m = {"אדר": "אדר א׳"}.get(m, m)
        got = wait(lambda: (lambda h: h if h.startswith("י׳ " + want_m) else None)(status()["hebrewDate"]), 10)
        if not got or not PW().has("debugTimeSetDone", done):
            bad.append((m, status()["hebrewDate"], said, done))
    check("Set to (Hebrew): 10 of every month of 5787 (Adar I and II too)", not bad, bad)
    for day, year, want_h in [("ט״ו", "5787", "ט״ו ניסן תשפ״ז"), ("15", "787", "ט״ו ניסן תשפ״ז"), ("15", "פז", "ט״ו ניסן תשפ״ז")]:
        pg.fill("#dbg-hd", day)
        pg.select_option("#dbg-hm", "ניסן")
        pg.fill("#dbg-hy", year)
        _, done = ui.click_until_done("button[onclick='debugSetHebrew()']", "debugTimeSetDone")
        check("Hebrew typed as %s / %s" % (day, year), wait(lambda: status()["hebrewDate"] == want_h, 10) and PW().has("debugTimeSetDone", done),
              (status()["hebrewDate"], done))
    pg.fill("#dbg-hd", "30")
    pg.select_option("#dbg-hm", "אדר ב׳")
    pg.fill("#dbg-hy", "תשפ״ז")
    said = ui.click_msg("button[onclick='debugSetHebrew()']")
    check("a day the month doesn't have: refused, says exactly why, the clock stays", W().has("answerNotADate", said) and W().has("answerMonthHasNoSuchDay", said, None, 30, W().text("answerDaysCount", 29))   # the month's name: the clock's (scrambled too)
          and status()["hebrewDate"] == "ט״ו ניסן תשפ״ז", said)
    pg.fill("#dbg-hd", "10")
    pg.fill("#dbg-hy", "תשפ״ו")
    said = ui.click_msg("button[onclick='debugSetHebrew()']")
    check("a month the year doesn't have (Adar II 5786): refused, says so", W().has("answerNotADate", said) and W().has("answerNoAdarTwoNotLeapYear", said, 5786)
          and status()["hebrewDate"] == "ט״ו ניסן תשפ״ז", said)
    pg.fill("#dbg-hd", "")
    check("no day: says what to type", "Hebrew day" in ui.click_msg("button[onclick='debugSetHebrew()']"))
    pg.fill("#dbg-hd", "5")
    pg.fill("#dbg-hy", "")
    check("no year: says what to type", "Hebrew year" in ui.click_msg("button[onclick='debugSetHebrew()']"))
    pg.fill("#dbg-hd", "5"); pg.select_option("#dbg-hm", "ניסן"); pg.fill("#dbg-hy", "2027")
    pg.click("button[onclick='debugSetHebrew()']")
    check("a Gregorian year in the Hebrew box: 'Did you mean תשפ״ז?'", wait(lambda: modal_open(pg, "modal-confirm") and "Did you mean תשפ״ז" in pg.inner_text("#cf-title"), 10), pg.inner_text("#cf-title"))
    ui.clear_toast()
    ui.ask_answer("Cancel")
    check("... Cancel: says why, nothing set", PW().has("looksGregorian", ui.wait_toast()))
    ui.clear_toast()
    pg.click("button[onclick='debugSetHebrew()']")
    ui.ask_answer("Yes - תשפ״ז")
    done = ui.wait_done("debugTimeSetDone")
    check("... Yes: put in, and the clock goes there", pg.input_value("#dbg-hy") == "תשפ״ז" and wait(lambda: status()["hebrewDate"] == "ה׳ ניסן תשפ״ז", 10)
          and PW().has("debugTimeSetDone", done), (status()["hebrewDate"], done))
    pg.fill("#dbg-hd", "מד")
    check("no such Hebrew day (מד): says so", "is not a Hebrew day" in ui.click_msg("button[onclick='debugSetHebrew()']"))
    dspin = lambda field, d: pg.click(".hspin:has(#%s) button[data-step='%d']" % (field, d))
    pg.fill("#dbg-hd", "ט״ו"); pg.fill("#dbg-hy", "תשפ״ז")
    dspin("dbg-hd", 1); dspin("dbg-hy", 1)
    check("Debug Hebrew ▴: ט״ז, תשפ״ח", (pg.input_value("#dbg-hd"), pg.input_value("#dbg-hy")) == ("ט״ז", "תשפ״ח"),
          (pg.input_value("#dbg-hd"), pg.input_value("#dbg-hy")))
    dspin("dbg-hd", -1); dspin("dbg-hy", -1)
    check("... ▾: ט״ו, תשפ״ז", (pg.input_value("#dbg-hd"), pg.input_value("#dbg-hy")) == ("ט״ו", "תשפ״ז"),
          (pg.input_value("#dbg-hd"), pg.input_value("#dbg-hy")))
    # The screen follows: Omer day 23 (8 Iyar 5787 = 25 Apr 2027 daytime) in the compact wording
    api_post("/api/config", {"omerMode": 4, "rotationMode": 0, "messageDwellSec": 2})
    pg.fill("#dbg-hd", "8")
    pg.select_option("#dbg-hm", "אייר")
    pg.fill("#dbg-hy", "תשפ״ז")
    ui.click_until_done("button[onclick='debugSetHebrew()']", "debugTimeSetDone")
    shown, seen = screen_shows(lambda t: "שבועות" in t and "23" in t, 120)
    check("the clock's screen at that date: Omer 23, compact", shown is not None and "=" in shown, (shown, seen[-12:]))
    api_post("/api/config", {"omerMode": 1})
    # Back to real time
    said, done = ui.click_until_done("button[onclick*='debugTime']", "debugTimeBackDone")
    check("Back to real time", cfg()["debugTimeOffset"] == 0 and abs((clock_local() - real).total_seconds()) < 600 and PW().has("debugTimeBack", said), said)
    check("... then, when the clock reports it, today's calendar loaded (the message replaced)", PW().has("debugTimeBackDone", done), done)


@section
def limits(ui, clock):
    """Limits: the page's sliders and boxes take the clock's (/api/limits); the clock keeps every value inside them."""
    pg = ui.page
    ui.goto(HOME + "/")
    ui.settings()
    page_settled(pg)
    lim = jget("/api/limits")
    # the tunables tests ask (Tunables.h): served, every name once, each a number or a text
    tun = jget("/api/tunables")
    check("/api/tunables: served, no name twice (%d values)" % len(tun),
          len(tun) >= 20 and "duplicates" not in tun and all(isinstance(v, (int, float, str)) for v in tun.values()),
          tun.get("duplicates"))
    # the screen's system messages (Texts.h): served, each a text, the ones the tests ask for there
    tx = jget("/api/texts")
    asked = ("screenNoInternet", "screenClocksOwnWifiNameAndPassword", "screenNoTimeServerForDays", "screenUpdateToVersionFailed", "screenErrorSeeSettings", "screenSetupJoinWifiAndOpenAddress", "screenWaitingForTime", "screenLoading")
    check("/api/texts: served, every entry a text, the situations the tests ask for listed (%d texts)" % len(tx),
          tx and all(isinstance(v, str) and v for v in tx.values()) and all(k in tx for k in asked), [k for k in asked if k not in tx])
    # every box / slider with a limit: its min/max are the clock's
    got = pg.evaluate("""() => [...document.querySelectorAll('[data-limit]')].map(i => [i.id || i.parentNode.id, i.dataset.limit, +i.min, +i.max, +(i.dataset.limitScale || 1)])""")
    bad = [g for g in got if g[1] not in lim["ranges"] or abs(g[2] - lim["ranges"][g[1]][0] * g[4]) > 1e-9 or abs(g[3] - lim["ranges"][g[1]][1] * g[4]) > 1e-9]
    check("every slider and box with a limit: min/max as the clock says (%d of them)" % len(got), len(got) >= 12 and not bad, bad)
    y0, y1 = lim["ranges"]["debugYear"]
    check("Debug time's date: the clock's years", pg.get_attribute("#dbg-g", "min").startswith(str(y0)) and pg.get_attribute("#dbg-g", "max").startswith(str(y1)))
    # what the page still keeps itself must agree with the clock
    check("the page's Wi-Fi slots: as many as the clock keeps", pg.evaluate("WIFI_SLOTS") == lim["wifiNetworks"], (pg.evaluate("WIFI_SLOTS"), lim["wifiNetworks"]))
    check("the page's Hebrew months: the clock's names", pg.evaluate("H_MONTHS") == lim["hebrewMonths"][:12], (pg.evaluate("H_MONTHS"), lim["hebrewMonths"]))
    check("the event type list: the clock's types", pg.eval_on_selector_all("#ev-type option", "os => os.map(o => o.value)") == [t["type"] for t in lim["eventTypes"]])
    # the clock keeps values inside its limits, whoever sends them
    c0 = cfg()
    api_post("/api/config", {"scrollSpeed": 99, "messageDwellSec": 0, "calibTearUs": 99999, "brightPct": -5})
    c = cfg()
    check("values beyond the limits: the clock keeps them inside", (c["scrollSpeed"], c["messageDwellSec"], c["calibTearUs"], c["brightPct"]) ==
          (lim["ranges"]["scrollSpeed"][1], lim["ranges"]["messageDwellSec"][0], lim["ranges"]["calibTearUs"][1], lim["ranges"]["brightPct"][0]),
          (c["scrollSpeed"], c["messageDwellSec"], c["calibTearUs"], c["brightPct"]))
    api_post("/api/config", {"calibX": 300, "calibW": 400})
    c = cfg()
    check("a window past the screen's edge: its size kept, moved back on", c["calibW"] == 400 and c["calibX"] + c["calibW"] <= lim["screenW"], (c["calibX"], c["calibW"]))
    api_post("/api/config", {k: c0[k] for k in ("scrollSpeed", "messageDwellSec", "calibTearUs", "brightPct", "calibX", "calibW")})
    check("... and back as they were", all(cfg()[k] == c0[k] for k in ("scrollSpeed", "messageDwellSec", "calibTearUs", "brightPct", "calibX", "calibW")))
    # events
    w1 = lim["ranges"]["warn"][1]
    add_event(name="UIT Limit", hasG=True, gD=1, gM=1, gY=0, warn=w1 * 10)
    e = find_event("UIT Limit")
    check("an event reminding %d days before: the clock keeps %d" % (w1 * 10, w1), e and e["warn"] == w1, e and e["warn"])
    code, b = api_post("/api/events/upsert", {"name": "UIT Limit2", "hasG": True, "gD": 1, "gM": 1, "gY": lim["ranges"]["gYear"][0] - 1, "hasJ": False,
                                               "jD": 0, "jMonth": "", "jYNum": 0, "type": "other", "icon": "", "warn": 0, "image": ""})
    check("a year before %d: refused, says the range" % lim["ranges"]["gYear"][0], code == 400 and str(lim["ranges"]["gYear"][0]) in b.decode(), (code, b[:120]))
    ui.calendar()
    pg.click("button.fab")
    opened(pg)
    pg.fill("#ev-name", "UIT Limit3")
    pg.fill("#ev-warn", str(w1 + 1))
    said = ui.click_msg("#modal-event button:has-text('Save')")
    check("the dialog: Remind %d days refused, says the most" % (w1 + 1), "at most %d days" % w1 in said and modal_open(pg) and not find_event("UIT Limit3"), said)
    # Texts (2026-11-13): counted in bytes of UTF-8 like the clock; typing stops at the
    # limit with whole letters; the clock refuses a longer one, never cuts it.
    tb = lim["textBytes"]
    check("text limits from the clock", set(tb) >= {"name", "projectName", "wifiSSID", "wifiPassword", "separator"}, tb)
    long_he = "אבגדה" * 30   # 150 letters, 300 bytes
    ui.clear_toast()
    pg.fill("#ev-name", long_he)
    v = pg.input_value("#ev-name")
    check("event name: typing stops at %d bytes, whole Hebrew letters" % tb["name"], tb["name"] - 1 <= len(v.encode()) <= tb["name"] and long_he.startswith(v)
          and PW().has("limitToast", wait(ui.toast, 3) or "", None, PW().text("limitCharsHeb", tb["name"], tb["name"] // 2)), (len(v), len(v.encode()), ui.toast()))
    pg.locator("#modal-event button", has_text="Cancel").click()
    ev = {"name": "א" * (tb["name"] // 2 + 1), "hasG": True, "gD": 1, "gM": 1, "gY": 0, "hasJ": False, "jD": 0, "jMonth": "", "jYNum": 0,
          "type": "other", "icon": "", "warn": 0, "image": ""}
    code, b = api_post("/api/events/upsert", ev)
    check("an event name of %d bytes: the clock refuses it" % len(ev["name"].encode()), code == 400 and W().has("answerAtMostCharactersAndHebrewCount", b.decode(), tb["name"]) and not find_event(ev["name"]), (code, b[:120]))
    before = [e["id"] for e in events()]
    code, b = api_post("/api/events/import", events() + [ev])
    probs = (json.loads(b) if code == 400 and b.startswith(b"{") else {}).get("problems", [])
    check("... in an import: the whole import refused, its row and name given, nothing changed", code == 400
          and any(p["index"] == len(before) and W().has("answerFieldTooLong", p["text"], W().text("answerLabelEventName", W().text("answerLabelEventNumbered", len(before) + 1))
                                                       + ' "%s"' % ev["name"]) for p in probs)
          and [e["id"] for e in events()] == before, (code, b[:160]))
    # Dates (2026-11-14, DateRules.h - one place for every way a date comes in): a day
    # no month has is never a date; 29 Feb / Adar II / 30 Cheshvan only in years that have them,
    # or without a year.
    def upsert_(**kw):
        e_ = {"name": "UIT Date", "hasG": False, "gD": 0, "gM": 0, "gY": 0, "hasJ": False, "jD": 0, "jMonth": "", "jYNum": 0,
              "isAdarII": False, "afterSunset": False, "type": "other", "icon": "", "warn": 0, "image": ""}
        e_.update(kw)
        c_, b_ = api_post("/api/events/upsert", e_)
        return c_, b_.decode(errors="replace")
    for kw, ok_, word, what in (
            (dict(hasG=True, gD=30, gM=2), False, ("answerMonthHasNoSuchDay", None, 30), "30 February, no year"),
            (dict(hasG=True, gD=31, gM=4, gY=2020), False, ("answerMonthHasNoSuchDay", None, 31), "31 April 2020"),
            (dict(hasG=True, gD=29, gM=2, gY=2025), False, ("answerFebruaryNoTwentyNinthNotLeapYear", 2025, 2025), "29 February 2025"),
            (dict(hasG=True, gD=29, gM=2, gY=2024), True, "", "29 February 2024"),
            (dict(hasG=True, gD=29, gM=2), True, "", "29 February, no year"),
            (dict(hasJ=True, jD=10, jMonth="אדר", isAdarII=True, jYNum=5785), False, ("answerNoAdarTwoNotLeapYear", 5785), "Adar II 5785"),
            (dict(hasJ=True, jD=30, jMonth="חשוון", jYNum=5786), False, ("answerHebrewMonthHasNoSuchDay", None, 5786, 29, 30), "30 Cheshvan 5786"),
            (dict(hasJ=True, jD=30, jMonth="חשוון"), True, "", "30 Cheshvan, no year"),
            (dict(hasJ=True, jD=10, jMonth="אדר", isAdarII=True, jYNum=5784), True, "", "Adar II 5784"),
            (dict(hasJ=True, jD=10, jMonth="אדר", isAdarII=True), True, "", "Adar II, no year"),
            (dict(hasJ=True, jD=10, jMonth="אדר", isAdarI=True, jYNum=5785), False, ("answerNoAdarOneNotLeapYear", 5785), "Adar I 5785"),
            (dict(hasJ=True, jD=10, jMonth="אדר", isAdarI=True, jYNum=5784), True, "", "Adar I 5784"),
            (dict(hasJ=True, jD=10, jMonth="אדר", isAdarI=True), True, "", "Adar I, no year"),
            (dict(hasJ=True, jD=30, jMonth="טבת"), False, ("answerMonthHasNoSuchDay", None, 30), "30 Tevet")):
        c_, said_ = upsert_(**kw)
        check("event %s: %s" % (what, "saved" if ok_ else "refused, says why"), (c_ == 200) if ok_ else (c_ == 400 and W().has(word[0], said_, *word[1:])), (c_, said_[:160]))
        if c_ == 200:
            for e_ in events():
                if e_["name"] == "UIT Date":
                    api_post("/api/events/delete", {"id": e_["id"]})
    for body_, word in (({"from": "g", "y": 2026, "m": 40, "d": 1}, ("answerGregorianMonthOutOfRange", 40)), ({"from": "g", "y": 2026, "m": 2, "d": 30}, ("answerMonthHasNoSuchDay", None, 30)),
                        ({"from": "h", "y": 5785, "month": "אדר", "isAdarII": True, "d": 1}, ("answerNoAdarTwoNotLeapYear", 5785)), ({"from": "g", "y": 0, "m": 1, "d": 1}, ("answerYearRange",))):
        c_, b_ = api_post("/api/calendar/convert", body_)
        check("conversion of %s: refused, says why" % json.dumps(body_, ensure_ascii=False), c_ == 400 and W().has("answerNotADate", b_.decode()) and W().has(word[0], b_.decode(), *word[1:]), (c_, b_[:120]))
    dec_ = convert(**{"from": "h", "y": 5787, "month": "כסלו", "d": 25})   # a date in December: the month search must end
    check("conversion of 25 Kislev 5787 -> December 2026 (a guard once made December endless)", dec_.get("m") == 12 and dec_.get("y") == 2026, dec_)
    check("conversion of 29 February 2024: done",convert(**{"from": "g", "y": 2024, "m": 2, "d": 29}).get("d") == 20, convert(**{"from": "g", "y": 2024, "m": 2, "d": 29}))
    # The import, and the page's check before it: each problem with its row and the file's columns
    bad_ = {"name": "UIT Feb", "hasG": True, "gD": 30, "gM": 2, "gY": 0, "hasJ": False, "jD": 0, "jMonth": "", "jYNum": 0, "type": "other", "icon": "", "warn": 0, "image": ""}
    before = [e["id"] for e in events()]
    code, b = api_post("/api/events/import", events() + [bad_])
    probs = (json.loads(b) if code == 400 and b.startswith(b"{") else {}).get("problems", [])
    check("an import with 30 February: refused whole, the event's place and the day field named", code == 400
          and any(p["index"] == len(before) and p["field"] == "gD" and W().has("answerMonthHasNoSuchDay", p["detail"], None, 30) for p in probs)
          and [e["id"] for e in events()] == before, (code, b[:200]))
    code, b = api_post("/api/events/check", [bad_, dict(bad_, gD=29, gY=2025)])
    probs = json.loads(b).get("problems", []) if code == 200 else []
    check("/api/events/check: the same answers, nothing changed", code == 200 and [p["field"] for p in probs] == ["gD", "gD gY"]
          and [e["id"] for e in events()] == before, (code, b[:200]))
    said_ = pg.evaluate("""clockEventProblems({events: [Object.assign({row: 7}, %s)], raw: [{C: 'Feb', D: '30'}],
                                                 headers: {C: 'Gregorian month', D: 'Gregorian day'}})""" % json.dumps(bad_, ensure_ascii=False))
    check("the page's Excel check: the row, the file's own column name, the cell, why",
          len(said_) == 1 and said_[0].startswith('Row 7 (UIT Feb), Gregorian day "30": ')
          and W().has("answerMonthHasNoSuchDay", said_[0], None, 30, W().text("answerFebruaryDaysDescription")), said_)   # the month's name: the clock's
    c0 = cfg()
    for key, val, word in (("projectName", "A" * (tb["projectName"] + 1), W().text("answerLabelClockName")),
                           ("wifiSSID3", "x" * (tb["wifiSSID"] + 1), W().text("answerLabelNetworkName", 3)),
                           ("wifiPassword3", "p" * (tb["wifiPassword"] + 1), W().text("answerLabelNetworkPassword", 3)),
                           ("separator", " • " * 6, W().text("answerLabelSeparator"))):
        code, b = api_post("/api/config", {key: val})
        diff = settings_changed(c0, cfg())
        check("settings: %s of %d bytes - refused, says why, nothing changed" % (key, len(val.encode())), code == 400 and W().has("answerFieldTooLong", b.decode()) and word in b.decode() and not diff, (code, b[:140], diff))
    # Wi-Fi names and passwords: plain characters only (the user, 2026-11-21 - "we do not know what the
    # router supports"): Hebrew in either is refused, saying why, nothing changed
    for key, val, label in (("wifiSSID3", "רשת הבית", W().text("answerLabelNetworkName", 3)), ("wifiPassword3", "סיסמה1234", W().text("answerLabelNetworkPassword", 3)),
                            ("wifiSSID3", "Café", W().text("answerLabelNetworkName", 3))):
        change = {key: val} if key == "wifiSSID3" else {"wifiSSID3": "UIT-Plain", key: val}
        code, b = api_post("/api/config", change)
        diff = settings_changed(c0, cfg())
        check("settings: %s %r (not plain characters) - refused, says why, nothing changed" % (key, val),
              code == 400 and W().has("answerWifiNetworkFieldOnlyPlainCharacters", b.decode(), label) and not diff, (code, b[:160], diff))
    code, b = api_post("/api/config", {"projectName": "A" * (tb["projectName"] + 1), "separator": " • " * 6})
    check("... two too long in one change: both named in one answer", code == 400 and W().text("answerLabelClockName") in b.decode() and W().text("answerLabelSeparator") in b.decode(), (code, b[:200]))
    code, b = api_post("/api/config", {"wifiSSID3": "UIT-Long", "wifiPassword3": "k" * tb["wifiPassword"]})
    check("a password of exactly %d characters (a 64-digit key): taken" % tb["wifiPassword"], code == 200 and cfg().get("wifiSSID3") == "UIT-Long", (code, b[:100]))
    api_post("/api/config", {"wifiSSID3": c0.get("wifiSSID3", ""), "wifiPassword3": ""})
    exact = "•" * (tb["separator"] // 3) + "*" * (tb["separator"] % 3)   # "•" = 3 bytes: exactly the limit
    code, b = api_post("/api/config", {"separator": exact})
    check("... a separator of exactly %d bytes: taken" % tb["separator"], code == 200 and cfg()["separator"] == exact, (code, cfg()["separator"]))
    api_post("/api/config", {"separator": c0["separator"]})
    # In the page: the clock's name and a Wi-Fi name stop at their limits
    ui.settings()
    pg.fill("#cfg-name", "N" * (tb["projectName"] + 10))
    check("the clock's name: typing stops at %d" % tb["projectName"], len(pg.input_value("#cfg-name")) == tb["projectName"], len(pg.input_value("#cfg-name")))
    pg.fill("#cfg-name", c0["projectName"])
    ui.clear_toast()
    # (network 1's box is folded away: typed into as the browser would - same listener)
    typed = "() => { const i = document.getElementById('cfg-pass-1'); i.value = '%s'; i.dispatchEvent(new Event('input', {bubbles: true})); return i.value.length; }"
    n = pg.evaluate(typed % ("p" * (tb["wifiPassword"] + 10)))
    check("a Wi-Fi password: typing stops at %d, says so" % tb["wifiPassword"], n == tb["wifiPassword"]
          and PW().has("limitToast", wait(ui.toast, 3) or "", None, PW().text("limitChars", tb["wifiPassword"])), (n, ui.toast()))
    pg.evaluate(typed % "")
    boxes = pg.evaluate("() => [...document.querySelectorAll('[data-limit-bytes]')].map(i => i.dataset.limitBytes)")
    check("every text box with a byte limit uses one the clock names", boxes and all(k in tb for k in boxes), boxes)
    # The slides' order from outside (an import, a hand-edited file): every slide once,
    # whatever the list holds (2026-11-14: filled slot by slot, a repeat or a missing
    # name could show one slide twice a round and drop another for good)
    order0 = c0["contentOrder"]
    code, b = api_post("/api/config", {"contentOrder": [order0[3], order0[3], "no-such-slide", order0[0]]})
    got = cfg()["contentOrder"]
    check("a slide order with a repeat and an unknown name: every slide once, the named ones first",
          code == 200 and sorted(got) == sorted(order0) and got[:2] == [order0[3], order0[0]], (code, got))
    api_post("/api/config", {"contentOrder": order0})
    check("... and back", cfg()["contentOrder"] == order0)
    # A restore takes settings only (2026-11-18): events in it -> refused, nothing changed
    bk = jget("/api/backup")
    ev_before = [e["id"] for e in events()]
    code, b = api_post("/api/restore", bk)
    said = b.decode()
    check("a restore with events in it: refused (events come in through the Excel import), nothing changed",
          code == 400 and W().has("answerRestoreRefusedSettingsOnly", said) and [e["id"] for e in events()] == ev_before and up(), (code, said[:200]))
    # Settings with a text too long: refused as a whole, said, nothing changed
    bk = {"version": bk.get("version"), "config": dict(bk["config"], separator=longer_than(tb["separator"]))}
    code, b = api_post("/api/restore", bk)
    said = b.decode()
    check("a backup with a separator too long: refused, said, nothing changed",
          code == 400 and W().has("answerRestoreRefusedTooLong", said) and "Separator" in said and cfg()["separator"] == c0["separator"] and up(), (code, said[:300]))
    # Too long in the clock's own file - an older version's, or edited by hand
    # (2026-11-13): kept as far as its field holds, and said in the page until changed
    add_event(name="UIT Cut", hasG=True, gD=1, gM=1)
    clock.stop()
    cf, ef = clock.fs / "config.json", clock.fs / "events.json"
    c, evs = json.loads(cf.read_text(encoding="utf-8")), json.loads(ef.read_text(encoding="utf-8"))
    # longer than the clock takes - from its limits, never typed here (2026-12-05: a nudged limit could pass them)
    long_sep = longer_than(lim["fieldBytes"]["separator"])          # past the separator's field
    c["separator"] = long_sep
    long_name = "UitKept" + longer_than(tb["projectName"], "Long")   # past the name's limit: an older version kept such
    c["projectName"] = long_name
    for e in evs:
        if e["name"] == "UIT Cut":
            e["name"] = "UIT Cut " + long_he   # 308 bytes
            e["gM"] = 40                         # no such month
            e["image"] = "../config"             # not a picture id: a path out of the pictures' folder
            e["hasJ"], e["jD"], e["jM"], e["jYNum"] = True, 10, 13, 5785   # Adar II in a year without one
    cf.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    ef.write_text(json.dumps(evs, ensure_ascii=False), encoding="utf-8")
    clock.launch()
    check("an old file with longer texts: the clock starts", wait(up, 60, 1))
    sep = cfg()["separator"]
    check("... its separator: what fits its field, whole letters", sep == long_sep[:lim["fieldBytes"]["separator"] // 2], sep)
    notes = {n["key"]: n["text"] for n in cfg().get("textNotes", [])}
    check("... the clock says so: the separator in full, the limit, what it uses meanwhile",
          W().has("answerFieldTooLong", notes.get("separator", ""), W().text("answerLabelSeparator") + ' "%s"' % long_sep,
                  W().text("answerAtMostCharactersAndHebrewCount", tb["separator"], tb["separator"] // 2))
          and W().has("answerClockUsesNameMeanwhile", notes.get("separator", ""), sep), notes.get("separator"))
    cut = next((e["name"] for e in events() if e["name"].startswith("UIT Cut ")), "")
    check("... the event's name: what fits, whole letters", ("UIT Cut " + long_he).startswith(cut)
          and lim["fieldBytes"]["name"] - 1 <= len(cut.encode()) <= lim["fieldBytes"]["name"], (len(cut.encode()), cut[-5:]))
    cut_id = next((e["id"] for e in events() if e["name"] == cut), "")
    check("... and said: the name in full, open the event", ("UIT Cut " + long_he[:20]) in notes.get("event:" + cut_id, "")
          and W().has("answerOpenEventAndCorrectIt", notes.get("event:" + cut_id, "")), notes.get("event:" + cut_id))
    cut_ev = next((e for e in events() if e["id"] == cut_id), {})
    all_notes = [n["text"] for n in cfg().get("textNotes", []) if n["key"] == "event:" + cut_id]
    check("... its month 40: said, and taken as not given (the event incomplete, not fed to the date maths)",
          cut_ev.get("gM") == 0 and any(W().has("answerGregorianMonthOutOfRange", t, 40) for t in all_notes), (cut_ev.get("gM"), all_notes))
    check("... its Adar II in 5785 (no leap year): said, the date not taken", cut_ev.get("jD") == 0
          and any(W().has("answerNoAdarTwoNotLeapYear", t, 5785) for t in all_notes), (cut_ev.get("jD"), all_notes))
    check("... its picture id that is a path out of the pictures' folder: not taken", cut_ev.get("image") == "", cut_ev.get("image"))
    # Found with nobody doing anything: the clock's own screen says it too (the user, 2026-11-15)
    TOO_LONG = screen_text(jget("/api/texts"), "screenErrorSeeSettings", missing=lambda n: check("the clock lists a screen text %r (/api/texts)" % n, False))
    shown, seen_s = screen_shows(lambda t: TOO_LONG in t, 120)
    check("... the clock's screen says it: '%s' on the status slide" % TOO_LONG, shown, seen_s[-3:])
    # The clock's name kept longer than the limit (2026-11-13): never shortened by the
    # clock; the page shows it in full, marks it and asks for a shorter one; the
    # clock's own Wi-Fi gets its first 32 letters (more than an SSID can have).
    check("... a clock name of %d letters (from an older version): kept as it is" % len(long_name), cfg()["projectName"] == long_name, cfg()["projectName"])
    check("... its own Wi-Fi named with the first %d" % tb["projectName"], jget("/api/status").get("apSsid") == long_name[:tb["projectName"]], jget("/api/status").get("apSsid"))
    # the page opened on a clock that has finished starting (2026-12-01: opened 10-15 s into the start, its first
    # requests failed and it navigated again around the Settings click)
    must(synced, 90, 1, "limits: the clock synced before the page is opened")
    ui.goto(HOME + "/")
    ui.settings()
    note = wait(lambda: pg.is_visible("#kept-texts") and pg.inner_text("#kept-texts"), 10) or ""
    check("... the page shows it in full and asks for a shorter one", long_name in note and W().has("answerAtMostLettersAndDigits", note, tb["projectName"])
          and "field-missing" in (pg.get_attribute("#cfg-name", "class") or ""), note)
    check("... the page lists the separator and the event too", "Separator" in note and "UIT Cut" in note, note[:300])
    # the problem's several reasons: its "N different reasons" link, in this box (not Settings' other one), opens them
    check("... its 'N different reasons' link is in this box, saying how many the clock lists",
          wait(lambda: pg.locator('#kept-texts [data-reasons-link]').count() == 1, 10, 0.3)
          and PW().has("problemReasonsCount", problem_text(pg, "texts"), len(problems_now().get("texts", {}).get("reasons") or [])), problem_text(pg, "texts"))
    reasons_popup_of(pg, "texts", "click", "the texts problem's reasons link (its own box)")
    code, b = api_post("/api/config", {"projectName": long_name, "use24Hour": c0["use24Hour"]})
    check("... saving with it unchanged still works (it doesn't block the rest), its note stays", code == 200
          and any(n["key"] == "projectName" for n in cfg()["textNotes"]), (code, b[:120]))
    rename_clock(ui, c0["projectName"])   # a new name: the clock restarts with it
    check("... a shorter one saved: its note gone, the others stay", cfg()["projectName"] == c0["projectName"]
          and wait(lambda: long_name not in pg.inner_text("#kept-texts"), 10) and "Separator" in pg.inner_text("#kept-texts"), pg.inner_text("#kept-texts")[:200])
    api_post("/api/config", {"separator": c0["separator"]})
    remove_test_events()
    check("... the separator saved and the event deleted: no notes left", cfg()["textNotes"] == [], cfg()["textNotes"])
    must(synced, 90, 1, "limits: the clock synced after the rename")
    # The rename restarted it: its first minutes show the status slide every round - without that line now
    check("... and the screen no longer says it (watched 2 whole rounds)", never_rounds(lambda t: TOO_LONG in t, 2), screen()[:120])
    remove_test_events()


@section
def advanced(ui, clock):
    """Advanced: NTP server, window calibration (4 numbers, Tear lines, Off/Content/Pattern + live picture), Demo, Freeze screen, Hebcal data, log level, the log."""
    pg = ui.page
    ui.goto(HOME + "/")
    ui.settings()
    c0 = cfg()
    # Time servers (2026-11-13): three boxes; one typed in is checked by the clock first -
    # saved only if it answers; the clock then uses the list (the one in use replaced ->
    # the new first at once: /api/status "ntpServer").
    lim = jget("/api/limits")
    check("three time server boxes, as many as the clock keeps", lim["ntpServerSlots"] == 3 and len(c0["ntpServers"]) == 3, c0["ntpServers"])

    def ntp_type(i, text):
        ui.clear_toast()
        pg.fill("#cfg-ntp%d" % i, text)
        pg.press("#cfg-ntp%d" % i, "Tab")
        return wait(lambda: (lambda t: t if any(w in t for w in ("saved", "Not saved", "needed", "Removed")) else "")(ui.toast()), 30, 0.2) or ""

    said = ntp_type(0, "time.windows.com")
    check("NTP server 1: a real server - checked, saved", PW().has("ntpAnswersSaved", said, "time.windows.com") and cfg()["ntpServers"][0] == "time.windows.com", (said, cfg()["ntpServers"]))
    check("... and the clock uses it at once (the one in use was replaced)", wait(lambda: status().get("ntpServer") == "time.windows.com", 5), status().get("ntpServer"))
    before = cfg()["ntpServers"]
    said = ntp_type(1, "no-such-server.invalid")
    check("NTP server 2: a name with no address - refused, says why, box back", PW().has("ntpNotSaved", said) and W().has("answerTimeServerTestNoAddress", said)
          and cfg()["ntpServers"] == before and pg.input_value("#cfg-ntp1") == before[1], (said, cfg()["ntpServers"]))
    said = ntp_type(1, "example.com")
    check("NTP server 2: a computer that is no time server - refused (no answer)", PW().has("ntpNotSaved", said) and W().has("answerTimeServerTestNoAnswer", said)
          and cfg()["ntpServers"] == before, (said, cfg()["ntpServers"]))
    said = ntp_type(2, "bad name!")
    check("NTP server 3: not a name - refused at once", W().has("answerTimeServerNameInvalid", said) and cfg()["ntpServers"] == before, said)
    check("box: at most the clock's length", pg.evaluate("el('cfg-ntp2').maxLength") == lim["ntpServerMaxChars"])
    said = ntp_type(2, "")
    check("NTP server 3 emptied: saved without a check", "Removed" in said and cfg()["ntpServers"][2] == "", (said, cfg()["ntpServers"]))
    ntp_type(1, "")
    said = ntp_type(0, "")
    check("the last one emptied: refused, at least one stays", "needed" in said and cfg()["ntpServers"][0] == "time.windows.com"
          and pg.input_value("#cfg-ntp0") == "time.windows.com", (said, cfg()["ntpServers"]))
    # Drag to reorder (2026-11-14): server 2 dragged onto 1 - saved in the new order, the
    # boxes keep their places (box 1 is still "NTP server 1"), and the new first is used at once.
    api_post("/api/config", {"ntpServers": ["time.windows.com", "time.cloudflare.com", ""]})
    ui.goto(HOME + "/")
    ui.settings()
    nh = lambda i: pg.locator('#ntp-list .ntp-row[data-i="%d"] .drag-handle' % i)
    nr = lambda i: pg.locator('#ntp-list .ntp-row[data-i="%d"]' % i)
    pg.locator("#cfg-ntp1").scroll_into_view_if_needed()
    ui.clear_toast()
    a_, b_ = nh(1).bounding_box(), nr(0).bounding_box()
    x_, y0_, y1_ = a_["x"] + a_["width"] / 2, a_["y"] + a_["height"] / 2, b_["y"] + b_["height"] * 0.25
    pg.mouse.move(x_, y0_); pg.wait_for_timeout(150); pg.mouse.down(); pg.wait_for_timeout(80)
    for k_ in range(1, 13):
        pg.mouse.move(x_, y0_ + (y1_ - y0_) * k_ / 12); pg.wait_for_timeout(16)
    pg.wait_for_timeout(300); pg.mouse.up()
    said = wait(lambda: (lambda t: t if PW().has("ntpOrderSaved", t) else "")(ui.toast()), 10, 0.2) or ""
    check("drag NTP server 2 onto 1: saved in the new order", PW().has("ntpOrderSaved", said) and cfg()["ntpServers"][:2] == ["time.cloudflare.com", "time.windows.com"], (said, cfg()["ntpServers"]))
    check("... the boxes keep their places, the servers moved", pg.input_value("#cfg-ntp0") == "time.cloudflare.com" and pg.input_value("#cfg-ntp1") == "time.windows.com"
          and pg.evaluate("Array.from(el('ntp-list').children).map(r => r.dataset.i).join()") == "0,1,2", pg.evaluate("Array.from(el('ntp-list').children).map(r => r.dataset.i).join()"))
    check("... and the clock uses the new first at once", wait(lambda: status().get("ntpServer") == "time.cloudflare.com", 5), status().get("ntpServer"))
    # A server that fails while the internet works (2026-11-21, the user): "Not recommended" under its box - the
    # clock's reason in the page's words, the day it began, its good days of the clock's number
    bad = "no-such-server.invalid"
    api_post("/api/config", {"ntpServers": [bad, "time.cloudflare.com", ""]})
    note = lambda i: pg.evaluate("el('cfg-ntp%d-note').textContent" % i) if pg.is_visible("#cfg-ntp%d-note" % i) else ""
    tr = wait(lambda: [x for x in status().get("ntpTrouble", []) if x["server"] == bad], 60, 0.5)
    ui.goto(HOME + "/"); ui.settings()   # the list was changed behind the page's back (as from another window): a reload shows it
    shown = wait(lambda: note(0), 10, 0.5) or ""
    day = pg.evaluate("new Date(%d * 1000).toLocaleDateString()" % tr[0]["since"]) if tr else ""
    check("a time server with no address, the internet working: 'not recommended' under its box",
          bool(tr) and shown == PW().text("ntpNotRecommended", W().text("logTimeReasonNoAddress"), day, 0, tr[0]["needDays"]), (tr, shown))
    check("... the other boxes say nothing", not note(1) and not note(2), (note(1), note(2)))
    # (the next one may have been asked within the minute - by the drag above: waited for, RFC 4330 s5)
    check("... and the time from the next one", wait(lambda: status().get("ntpServer") == "time.cloudflare.com", 90), status().get("ntpServer"))
    code, b = api_post("/api/config", {"ntpServers": ["", "", ""]})
    check("the clock itself refuses an empty list (a settings import, not the page)", code == 400 and W().has("answerAtLeastOneTimeServerNeeded", b.decode("utf-8", "replace")), (code, b[:100]))
    code, b = api_post("/api/config", {"ntpServers": c0["ntpServers"]})
    check("time servers back as before", code == 200 and cfg()["ntpServers"] == c0["ntpServers"], cfg()["ntpServers"])
    ui.goto(HOME + "/"); ui.settings()
    check("... the mark gone with the server (no note)", wait(lambda: not note(0) and not status().get("ntpTrouble"), 10, 0.5),
          (note(0), status().get("ntpTrouble")))
    # A refused (DENY kiss-o'-death) server: "Refused by server" note under its box (2026-11-21).
    # Mini DENY server - echoes the client's originate timestamp so the firmware accepts the packet.
    import struct, threading
    deny_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    deny_sock.bind(("127.0.0.1", 0))
    deny_port = deny_sock.getsockname()[1]
    deny_got = [0]
    def _deny_serve():
        deny_sock.settimeout(1.0)
        while True:
            try:
                q, addr = deny_sock.recvfrom(512)
                deny_got[0] += 1
                p = bytes([(4 << 3) | 4, 0, 6, (-20) & 0xFF]) + struct.pack(">II", 0, 0) + b'DENY'
                p += b'\x00' * 8 + (q[40:48] if len(q) >= 48 else b'\x00' * 8) + b'\x00' * 16
                deny_sock.sendto(p, addr)
            except socket.timeout:
                pass
            except OSError:
                return
    threading.Thread(target=_deny_serve, daemon=True).start()
    # asked until the simulator says "ok" (a single call before its control port answered was lost, 2026-11-21).
    # A mid-run change on a clock that has been running for the whole section - the one use of /ntp-port left: no question
    # to 127.0.0.1 can leave before the next line puts that server on the list (a clock started for a stand-in server gets
    # its port at its start instead: resilience.py Clock(ntp_port=...), JC_NTP_LOCAL_PORT)
    check("the DENY server in place (the simulator answered)", wait(lambda: ctl("/ntp-port?port=%d" % deny_port) == b"ok", 60, 0.5))
    api_post("/api/config", {"ntpServers": ["127.0.0.1", c0["ntpServers"][0], ""]})
    ui.goto(HOME + "/"); ui.settings()
    # 127.0.0.1 is new - no 60 s SAME_SERVER_MIN_MS wait needed; taken only while no question is open ("busy")
    check("... the clock took 'ask the time server now'", wait(lambda: ctl("/ntp-sync") == b"taken", 15, 0.1))
    tr_refused = wait(lambda: next((x for x in status().get("ntpTrouble", []) if x.get("server") == "127.0.0.1" and x.get("refused")), None), 30, 0.5)
    ui.goto(HOME + "/"); ui.settings()
    shown_r = wait(lambda: note(0), 10, 0.5) or ""
    day_r = pg.evaluate("new Date(%d * 1000).toLocaleDateString()" % tr_refused["since"]) if tr_refused else ""
    check("a refused (DENY) server: 'refused by server' note under its box",
          bool(tr_refused) and shown_r == PW().text("ntpRefused", tr_refused["why"], day_r), (tr_refused, shown_r, "asked %d times" % deny_got[0]))
    check("... the other boxes say nothing", not note(1) and not note(2), (note(1), note(2)))
    api_post("/api/config", {"ntpServers": c0["ntpServers"]})
    ctl("/ntp-port?port=0")
    deny_sock.close()
    ui.goto(HOME + "/"); ui.settings()
    check("... the refused mark gone once the server is removed", wait(lambda: not note(0) and not status().get("ntpTrouble"), 10, 0.5),
          (note(0), status().get("ntpTrouble")))
    ui.goto(HOME + "/")
    ui.settings()
    # One step each way that keeps the window on the screen (the clock moves a window past
    # the edge back on - the limits section checks that): the default window ends at the
    # screen's bottom edge, so Y and H go down, not up.
    lim = jget("/api/limits")
    room = {"calibX": lim["screenW"] - c0["calibX"] - c0["calibW"], "calibW": lim["screenW"] - c0["calibX"] - c0["calibW"],
            "calibY": lim["screenH"] - c0["calibY"] - c0["calibH"], "calibH": lim["screenH"] - c0["calibY"] - c0["calibH"]}
    for sel, key in [("#cfg-cal-x", "calibX"), ("#cfg-cal-y", "calibY"), ("#cfg-cal-w", "calibW"), ("#cfg-cal-h", "calibH")]:
        step_ = 1 if room[key] > 0 else -1
        if c0[key] + step_ < lim["ranges"][key][0]:
            step_ = 1
        pg.fill(sel, str(c0[key] + step_))
        check("calibration %s (%+d)" % (key, step_), wait_cfg(key, c0[key] + step_))
        # Followed to the panel (2026-11-15): the window the clock sends its frames to
        want = [c0[k] + (step_ if k == key else 0) for k in ("calibX", "calibY", "calibW", "calibH")]
        check("... the clock's frames go to that window on the panel", wait(lambda: sim_state().get("panelWindow") == want, 10, 0.25),
              (sim_state().get("panelWindow"), want))
        pg.fill(sel, str(c0[key]))
        wait_cfg(key, c0[key])
    check("... the window as it was", all(cfg()[k] == c0[k] for k in ("calibX", "calibY", "calibW", "calibH")),
          [(k, cfg()[k], c0[k]) for k in ("calibX", "calibY", "calibW", "calibH")])
    want = [c0[k] for k in ("calibX", "calibY", "calibW", "calibH")]
    check("... and on the panel", wait(lambda: sim_state().get("panelWindow") == want, 10, 0.25), (sim_state().get("panelWindow"), want))
    press_range(pg, "#cfg-cal-tear-s", ["ArrowRight"] * 3)
    check("Tear lines", wait(lambda: cfg()["calibTearUs"] == round(c0["calibTearUs"] / 100) * 100 + 300, 6) and pg.inner_text("#cfg-cal-tear-lbl") == "%.1f" % ((round(c0["calibTearUs"] / 100) + 3) / 10),
          (cfg()["calibTearUs"], pg.inner_text("#cfg-cal-tear-lbl")))
    press_range(pg, "#cfg-cal-tear-s", ["ArrowLeft"] * 3)
    # The live picture: the next one 0.25 s after a picture of a moving screen (scrolling,
    # animation - its X-Screen-Moving), 1 s after a still one (the user, 2026-11-13).
    # Timed by the browser itself (each request's own timing: its start, its answer's last byte) - the
    # page waits from the picture fully there; Python's event times came in bunches under load and
    # included the download (2026-11-28 night run: a "2.27 s" and a "0.0 s" gap in one mode).
    shots = []   # requests asked (counted)
    done = []    # (start s, answer complete s, moving) - the browser's clock
    moving = {}
    def on_req(r):
        if "/api/debug/screenshot" in r.url:
            shots.append(r.url)
    answered = [0.0]   # when the clock answered the last mode switch
    def on_resp(r):
        if "/api/debug/screenshot" in r.url:
            moving[r.url] = r.headers.get("x-screen-moving")
        if "/api/calibration/" in r.url:
            answered[0] = time.time()
    def on_done(r):
        if "/api/debug/screenshot" in r.url and r.timing.get("responseEnd", -1) >= 0:
            st = r.timing["startTime"] / 1000
            done.append((st, st + r.timing["responseEnd"] / 1000, moving.get(r.url)))
    pg.on("request", on_req)
    pg.on("response", on_resp)
    pg.on("requestfinished", on_done)
    def pg_wait(cond, secs):   # Playwright delivers request events only while it runs - not in time.sleep()
        end = time.time() + secs
        while True:
            if cond():
                return True   # this reading - not another one, which may land on a picture still decoding
            if time.time() >= end:
                return False
            pg.wait_for_timeout(200)
    def mirror_gaps(since):
        # From the first picture asked after the clock took the new mode: the page asks
        # in the new mode's pace only from then (2026-11-16: the switch took over a second
        # under load, and the old mode's last picture was paired with the new one's ask).
        g = {"0": [], "1": []}
        s = sorted(x for x in done if x[0] >= max(since, answered[0]))
        for (_, end0, m), (st1, _, _) in zip(s, s[1:]):   # from a picture fully there to the next ask
            if m in g:
                g[m].append(round(st1 - end0, 2))
        return g
    for mode in ("content", "pattern", "off"):
        if mode == "content":   # single-scroll: the slides always move
            api_post("/api/config", {"rotationMode": 1})
        pg.click("#cal-" + mode)
        t_mode = time.time()
        pg.wait_for_timeout(2500)   # pause-ok: the live picture's own pace (4 a second) watched
        # (4 pictures a second: read at the moment a new one is decoding, it has no
        # width yet - the browser keeps showing the last one meanwhile; failed once so)
        has_pic = lambda: pg.is_visible("#cal-mirror") and pg.evaluate("el('cal-mirror').naturalWidth") > 0
        # shown: a picture there within 3 s (a second look could land on the next one decoding - 2026-12-04);
        # hidden: no picture, 2.5 s after Off
        mirror = pg_wait(has_pic, 3) if mode != "off" else has_pic()
        btn = pg.get_attribute("#cal-" + mode, "class") or ""
        check("Calibrate %s (the live picture of the screen %s)" % (mode, "shows" if mode != "off" else "hides"), mirror == (mode != "off") and "active" in btn,
              "picture %s, button class %r, %d pictures asked" % (mirror, btn, len(shots)))
        if mode == "content":
            pg_wait(lambda: len(mirror_gaps(t_mode + 1)["1"]) >= 3, 10)
            g = mirror_gaps(t_mode + 1)
            mv = pg.evaluate("MIRROR_MOVING_MS") / 1000   # the page's own (index.html)
            check("... scrolling: next picture after ~%.2f s" % mv, len(g["1"]) >= 3 and not g["0"] and all(mv * 0.8 <= x <= mv + 0.35 for x in g["1"]), g)
            api_post("/api/config", {"rotationMode": c0["rotationMode"]})
        if mode == "pattern":   # a still picture (calibration's moving frame doesn't count)
            pg_wait(lambda: len(mirror_gaps(t_mode + 1)["0"]) >= 2, 10)
            g = mirror_gaps(t_mode + 1)
            st = pg.evaluate("MIRROR_STILL_MS") / 1000
            check("... standing still: next picture after ~%.2f s" % st, len(g["0"]) >= 2 and not g["1"] and all(st * 0.95 <= x <= st + 0.4 for x in g["0"]), g)
    n_off = len(shots)
    check("... and none asked for once off", stays(lambda: len(shots) == n_off, 1.5), "%d more" % (len(shots) - n_off))
    pg.remove_listener("request", on_req)
    pg.remove_listener("response", on_resp)
    pg.remove_listener("requestfinished", on_done)
    # Demo
    pg.click("#demo-btn")
    check("Start demo: the clock runs it, the button says Stop", wait(lambda: status()["demo"] is True, 5) and wait(lambda: pg.inner_text("#demo-btn") == "Stop demo", 5))
    pg.click("#demo-btn")
    check("Stop demo", wait(lambda: status()["demo"] is False, 5) and wait(lambda: pg.inner_text("#demo-btn") == "Start demo", 5))
    # Freeze screen
    pg.click("#dl-freeze + .sl")
    check("Freeze screen: the clock stops sending frames", wait(lambda: status()["displayFrozen"] is True, 5) and wait(lambda: "frozen" in pg.inner_text("#dl-blit"), 5), pg.inner_text("#dl-blit"))
    pg.click("#dl-freeze + .sl")
    check("... and goes on", wait(lambda: status()["displayFrozen"] is False, 5) and wait(lambda: "ms" in pg.inner_text("#dl-blit"), 5))
    # Hebcal data
    said, done = ui.click_until_done("button[onclick='refreshCalendarData()']", "calendarRefreshed")
    check("Refresh now: says it is refreshing", PW().has("calendarRefreshing", said), said)
    check("... then, when the clock reports the download done, \"refreshed\" in its place", PW().has("calendarRefreshed", done), done)
    # ... and when it is not done, each way it can end (2026-12-12, the user: not only "...ing" then done):
    refresh = "button[onclick='refreshCalendarData()']"
    w_ok = world()
    # 1. Hebcal not answering: "not refreshed" and the clock's reason in plain words - "the online Hebrew calendar
    # service", never "Hebcal" or a network error code (the user, 2026-12-12: the family doesn't know what Hebcal is)
    set_world(dict(w_ok, blocked=w_ok.get("blocked", []) + ["hebcal.com"]))
    try:
        said, done = ui.click_until_done(refresh, "calendarRefreshed")
        check("Refresh now, Hebcal not answering: \"not refreshed\" in place of \"refreshing\", why in plain words",
              PW().has("calendarNotRefreshed", done, W().text("answerCalendarCauseHebcal")) and "hebcal" not in done.lower(), done)
    finally:
        set_world(w_ok)
    said, done = ui.click_until_done(refresh, "calendarRefreshed")
    check("... Hebcal back: Refresh now refreshes again", PW().has("calendarRefreshed", done), done)
    # 2. The clock off its home network (switched off), its page on the clock's own Wi-Fi: it says it waits for Wi-Fi
    set_world(dict(w_ok, networks=[dict(a, up=False) for a in w_ok["networks"]]))
    try:
        check("(the home network switched off: the clock off it)", wait(lambda: not jget("/api/status", AP).get("ssid"), 60, 1))
        ui.goto(AP + "/")
        ui.settings()
        said, done = ui.click_until_done(refresh, "calendarRefreshed")
        check("Refresh now, the clock not on Wi-Fi (its page on the clock's own Wi-Fi): \"not refreshed\", it waits for Wi-Fi",
              PW().has("calendarNotRefreshed", done, W().text("answerCalendarWaitsForWifi")), done)
    finally:
        set_world(w_ok)
    check("(the network back: the clock on it again)", wait(lambda: status().get("ssid") and up(), 200, 2))
    ui.goto(HOME + "/")
    ui.settings()
    # 3. No report at all - the page losing the clock after it took the ask: said after WORK_REPORT_MAX_MS, never
    # left at "refreshing" (the clock's status answers cut off in the browser, as when the computer leaves the network)
    pg.route("**/api/status*", lambda r: r.abort())
    try:
        said, done = ui.click_until_done(refresh, "workNotReported", timeout=pg.evaluate("WORK_REPORT_MAX_MS") / 1000 + 30)
        check("Refresh now, no report from the clock: after %d s the page says so in place of \"refreshing\""
              % (pg.evaluate("WORK_REPORT_MAX_MS") / 1000), PW().has("workNotReported", done, None), (said, done))
    finally:
        pg.unroute("**/api/status*")
    ui.dialog_answer[0] = False
    n0 = len(ui.dialogs)
    pg.click("button[onclick='clearCalendarCache()']")
    check("Clear cache asks first (No: nothing)", wait(lambda: any("Clear the calendar cache" in m for _, m in ui.dialogs[n0:]), 10))
    ui.dialog_answer[0] = True
    ask0 = status()["calendarDownload"]["ask"]
    said, done = ui.click_until_done("button[onclick='clearCalendarCache()']", "cacheDownloadedAgain")
    check("... Yes: cleared, says it downloads it again", PW().has("cacheClearedDownloading", said), said)
    # the clock's own answer to THIS ask (a number above the one before the click), then its calendar there - not
    # "synced and the screen shows something", both true before the click (2026-12-13)
    d = status()["calendarDownload"]
    check("... then, once the clock reports that download done, \"downloaded again\" in its place",
          PW().has("cacheDownloadedAgain", done) and d["ask"] > ask0 and d["ok"], (done, ask0, d))
    check("... and the calendar is there again (today's Daf Yomi, only a download brings it)", calendar_settled(60))
    # Log level: every level (until restart: not saved), then for how long
    saved = lambda: jget("/api/backup")["config"]
    for lvl in ("debug", "warn", "error", "none", "info"):
        pg.select_option("#cfg-log-level", lvl)
        check("log level %s, until restart (not saved)" % lvl, wait(lambda: status()["logLevel"] == lvl, 5)
              and (lvl == "info" or status()["logLevelKeep"] == "restart") and saved().get("logLevel") == "info", (status()["logLevel"], status().get("logLevelKeep")))
    pg.select_option("#cfg-log-level", "warn")
    for hours in ("1", "24", "168"):
        pg.select_option("#cfg-log-keep", hours)
        until = lambda: saved().get("logLevelUntil", 0)
        check("warn for %s h: saved, with its end" % hours, wait(lambda: saved().get("logLevel") == "warn" and abs(until() - time.time() - int(hours) * 3600) < 300, 6)
              and status()["logLevelKeep"] == "until", (saved().get("logLevel"), until() - time.time()))
        check("... the end shown beside it", wait(lambda: pg.inner_text("#log-keep-note").startswith("until "), 8), pg.inner_text("#log-keep-note"))
    # a restart keeps it until its end: Warn for 1 hour, the reset button, back - the same level and the same end
    # (by signs, not by time: 2026-12-12, the user - the old check passed by itself when the restart outlasted a
    # 45 s end)
    pg.select_option("#cfg-log-keep", "1")
    must(lambda: abs(saved().get("logLevelUntil", 0) - time.time() - 3600) < 300, 6, 0.25, "advanced: Warn for 1 hour saved with its end")
    end_before = saved().get("logLevelUntil", 0)
    back = restart_clock(ui)
    check("after a restart: still warn, its end the same", back and status().get("logLevel") == "warn"
          and status().get("logLevelUntil") == end_before and saved().get("logLevelUntil") == end_before,
          (back, status().get("logLevel"), status().get("logLevelUntil"), end_before))
    # its time up: back to Info by itself. The hour can't be waited for and the clock counts it by its real time
    # (main.cpp, not the debug time), so the end is moved to a few seconds ahead in its file while it is off - the
    # sign waited for is the level going back, with a generous limit for when it never comes
    clock.stop()
    cf = clock.fs / "config.json"
    c = json.loads(cf.read_text(encoding="utf-8"))
    c["logLevelUntil"] = int(time.time()) + 5
    cf.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    clock.launch()
    must(up, 60, 1, "advanced: the clock up after its file was changed")
    check("... its time up: back to Info by itself, saved so", wait(lambda: status()["logLevel"] == "info" and saved().get("logLevel") == "info"
          and saved().get("logLevelUntil") == 0, 150, 2), (status().get("logLevel"), saved().get("logLevel")))
    must(synced, 90, 1, "advanced: the clock synced after the level went back")
    ui.goto(HOME + "/")
    ui.settings()
    # always: Debug asks first (the log fills sooner); other levels don't
    pg.select_option("#cfg-log-level", "debug")
    wait(lambda: status()["logLevel"] == "debug", 5)
    pg.select_option("#cfg-log-keep", "always")
    check("Debug always: asks first, saying why", wait(lambda: modal_open(pg, "modal-confirm") and "older lines" in pg.inner_text("#cf-body"), 10))
    ui.ask_answer("Cancel")
    # the menu goes back when the clock's status answer comes (at the ESP's speed: later) - then it must stay so
    not_saved = lambda: saved().get("logLevel") == "info" and pg.input_value("#cfg-log-keep") == "0"
    check("... Cancel: not saved", wait(not_saved, 10, 0.2) and stays(not_saved, 1.5), (saved().get("logLevel"), pg.input_value("#cfg-log-keep")))
    pg.select_option("#cfg-log-keep", "always")
    ui.ask_answer("Debug always")
    check("... Debug always: saved, no end", wait(lambda: saved().get("logLevel") == "debug" and saved().get("logLevelUntil") == 0 and status()["logLevelKeep"] == "always", 6))
    pg.select_option("#cfg-log-level", "info")
    check("Info always: back to normal, no question", wait(lambda: saved().get("logLevel") == "info", 6) and not modal_open(pg, "modal-confirm"))
    pg.select_option("#cfg-log-keep", "0")
    page_settled(pg)
    # The log: shown by itself when it comes into view; both files, the previous one first
    ui.goto(HOME + "/")
    ui.settings()
    pg.locator("#diag-log-view").scroll_into_view_if_needed()
    check("the log: shown by itself when it comes into view", wait(lambda: len(pg.inner_text("#diag-log-view")) > 200, 10))
    note = lambda m: http(HOME, "/api/debug/diagnostic-log/note", form={"msg": m})
    filler = "x" * 150   # a log line holds up to ~220 bytes
    cur_len = lambda: len(http(HOME, "/api/debug/diagnostic-log"))
    def to_new_file(limit=2000):
        """Notes until the clock starts a new log file (its current one small again)."""
        last, i = cur_len(), 0
        while i < limit:
            for _ in range(25):
                note("UIT filler %04d %s" % (i, filler)); i += 1
            n_ = cur_len()
            if n_ < last:
                return True
            last = n_
        return False
    to_new_file()
    note("UIT-OLD-MARK")
    check("the clock starts a new log file when one is full (%d KB)" % 128, to_new_file())
    note("UIT-NEW-MARK")
    cur = http(HOME, "/api/debug/diagnostic-log").decode("utf-8", "replace")
    old = http(HOME, "/api/debug/diagnostic-log?part=old").decode("utf-8", "replace")
    check("the clock: the mark now in its previous file, the newest in the current one", "UIT-OLD-MARK" in old and "UIT-OLD-MARK" not in cur and "UIT-NEW-MARK" in cur,
          (len(old), len(cur)))
    pg.click("button[onclick='loadDiagLog()']")
    check("... Reload shows both, the previous file first", wait(lambda: "UIT-NEW-MARK" in pg.inner_text("#diag-log-view"), 10)
          and pg.inner_text("#diag-log-view").find("UIT-OLD-MARK") < pg.inner_text("#diag-log-view").find("UIT-NEW-MARK") and "UIT-OLD-MARK" in pg.inner_text("#diag-log-view"))
    pg.fill("#diag-log-filter", "uit-")   # the two marks (the filler above pushed everything else out)
    lines = [l for l in pg.inner_text("#diag-log-view").split("\n") if l.strip()]
    check("... Filter keeps the matching lines", len(lines) == 2 and all("uit-" in l.lower() for l in lines), lines[:3])
    pg.fill("#diag-log-filter", "zzqqxx")
    check("... nothing matching says so", pg.inner_text("#diag-log-view") == "(no matching lines)")
    pg.fill("#diag-log-filter", "")
    # Factory reset: asks (Cancel here - the real one is in setup_and_restore)
    pg.click("button[onclick='factoryReset()']")
    check("Factory reset asks, offering a backup first", modal_open(pg, "modal-confirm") and pg.locator("#cf-buttons button", has_text="Export backup & Reset").count() == 1)
    ui.ask_answer("Cancel")
    check("... Cancel: nothing erased", cfg()["wifiSSID"] != "" and len(events()) > 0)


@section
def settings_search(ui, clock):
    """Settings search: matching rows stay (and work), group titles match, nothing matching says so."""
    pg = ui.page
    ui.goto(HOME + "/")
    ui.settings()
    vis = lambda sel: pg.locator(sel).is_visible()
    pg.fill("#settings-search", "scroll speed")
    check("'scroll speed': that row stays, others go", vis("#cfg-scroll-s") and not vis("#cfg-name") and not vis("#cfg-ntp0"))
    press_range(pg, "#cfg-scroll-s", ["Home"] + ["ArrowRight"] * 2)
    check("... and works there", wait_cfg("scrollSpeed", 3))
    pg.fill("#settings-search", "wifi")
    check("'wifi' (no hyphen) finds the Wi-Fi group", vis("#cfg-name") and not vis("#cfg-scroll-s"))
    pg.fill("#settings-search", "omer")
    check("'omer' finds its Calendar Content row", pg.locator('#content-order-list .content-row[data-type="omer"]').is_visible()
          and not pg.locator('#content-order-list .content-row[data-type="parasha"]').is_visible())
    pg.fill("#settings-search", "brightness")
    check("'brightness' (a word in a tooltip) finds the sliders", vis("#dr-bright"))
    pg.fill("#settings-search", "zzqqxx")
    check("no match: says so", vis("#settings-search-none"))
    pg.fill("#settings-search", "")
    check("cleared: everything back", vis("#cfg-name") and vis("#cfg-scroll-s") and not vis("#settings-search-none"))

def make_package():
    """An update package of the current firmware build, in this run's folder (never the release folder).
    None if the simulator has no build of that version (it runs an update as the clock would: that version's code)."""
    r = subprocess.run([sys.executable, str(ROOT / "utils" / "make_update_package.py"), "--out", str(OUT / "files")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        log("package: %s" % (r.stdout + r.stderr).strip()[-300:])
    pk = sorted((OUT / "files").glob("JewishClock-update-*.jcupdate"))
    if not pk:
        return None, None
    v = pk[-1].name[len("JewishClock-update-"):-len(".jcupdate")]
    return pk[-1], v


def sign_package(body, key=None):
    """A package's body with its signature after it (as make_update_package.py signs; key: another key's .pem)."""
    import struct
    sys.path.insert(0, str(ROOT / "utils"))
    import update_key as uk
    sig = uk.sign(body, key) if key else uk.sign(body)
    return body + b"JCSIG1" + struct.pack("<H", len(sig)) + sig


def package_as_version(data, v):
    """A package (its bytes) saying it is version v - signed again with the real key."""
    body0 = data[:data.rindex(b"JCSIG1")]
    n = body0[6]
    return sign_package(b"JCUPD1" + bytes([len(v)]) + v.encode() + body0[7 + n:])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def in_setup_mode():
    try:
        r = urllib.request.build_opener(_NoRedirect).open(AP + "/wifi-scan", timeout=4)
        b = r.read()
        return r.status == 200 and b.lstrip().startswith(b"{") and b"networks" in b
    except Exception:
        return False


def factory_new(n0):
    """Started again since starts() was n0 (before the reset), in setup mode AND gone from the home network
    (2026-12-04): its own Wi-Fi alone can still be on from an earlier step - a reset that was never sent passed as
    done. The new start counted (2026-12-10): the old one, closing, failed the home network's question too - taken
    for "gone", and the setup page's load 0.1 s later was refused."""
    if starts() <= n0 or not in_setup_mode():
        return False
    try:
        urllib.request.build_opener(_NoRedirect).open(HOME + "/api/status", timeout=3)
        return False
    except urllib.error.HTTPError:   # it answered: still on the home network
        return False
    except Exception:
        return True


def reset_answered(pg):
    """The page's own answer to a factory reset, shown once the clock took it (factoryReset(): after a backup
    it waits for the download first) - a person reads it before leaving the page."""
    return wait(lambda: "ok" in (pg.get_attribute("#data-result", "class") or "") and pg.inner_text("#data-result").strip(), 30, 0.3)


@section
def manuals(ui, clock):
    """Quick start guide and Manual: their contents links, Back to the clock's page."""
    pg = ui.page
    for page in ("/manual.html", "/start.html", "/whats_new.html"):
        ui.goto(HOME + page)
        links = pg.locator("a[href^='#']")
        bad = []
        for i in range(links.count()):
            a = links.nth(i)
            target = a.get_attribute("href")
            a.click()
            pg.wait_for_timeout(150)
            if not pg.evaluate("location.hash") == target:
                bad.append(target)
        check("%s: every contents link goes to its part" % page, not bad, bad)
        if page == "/manual.html":
            pg.click("a[href='/start.html']")
            pg.wait_for_load_state()
            check("the manual's link to the Quick start guide", pg.url.endswith("/start.html"), pg.url)
            # The update feed's page: the repository the clock serves (Config.h UPDATE_FEED_REPO), filled
            # in when viewed. Clicked with GitHub answered here - a test never visits the real page.
            ui.goto(HOME + page)
            want = "https://github.com/%s/releases" % jget("/api/tunables")["UPDATE_FEED_REPO"]
            feeds = pg.locator("a[data-tunable='UPDATE_FEED_REPO']")   # every link to it (feed, rescue tool)

            def links():
                return [(feeds.nth(i).get_attribute("href"), feeds.nth(i).inner_text()) for i in range(feeds.count())]
            check("the manual's update feed links: the clock's repository",
                  wait(lambda: links() and all(h == want and t == want[len("https://"):] for h, t in links()), 10, 0.2),
                  links())
            pg.route(want, lambda r: r.fulfill(status=200, content_type="text/html", body="the update feed"))
            for i in range(feeds.count()):
                if i:
                    ui.goto(HOME + page)
                feeds.nth(i).click()
                check("... link %d opens that page" % (i + 1), wait(lambda: pg.url == want, 10, 0.2), pg.url)
            pg.unroute(want)
            # Hebcal, named with its link where the manual credits it (the user, 2026-12-12: the documentation may,
            # the clock's messages never) - each link clicked, Hebcal answered here
            hebcal = re.compile(r"^https://www\.hebcal\.com/?$")
            pg.route(hebcal, lambda r: r.fulfill(status=200, content_type="text/html", body="Hebcal"))
            ui.goto(HOME + page)
            hebcal_links = pg.locator("a[href='https://www.hebcal.com']")
            check("the manual's links to Hebcal", hebcal_links.count() >= 1, hebcal_links.count())
            for i in range(hebcal_links.count()):
                if i:
                    ui.goto(HOME + page)
                hebcal_links.nth(i).click()
                check("... Hebcal link %d opens its site" % (i + 1), wait(lambda: hebcal.match(pg.url), 10, 0.2), pg.url)
            pg.unroute(hebcal)
            # back on the manual: its Back links below are counted on the page open (left on a stand-in page, the
            # manual's own were counted there - none)
            ui.goto(HOME + page)
        backs = pg.locator("a.back")
        for i in range(backs.count()):
            # Back closes the tab when the clock's page opened it (Settings > Manual), else goes to
            # the clock's page. A tab the user opened can't be closed by a script - but the test
            # tool's own tab can: that is what failed now and then (2026-11-14). So, as a person's
            # tab: close() does nothing here; and a tab the page opened must close.
            ui.goto(HOME + page)
            pg.wait_for_load_state("load")
            pg.evaluate("window.close = () => {}")
            backs.nth(i).click()
            check("%s: Back to the clock's page (%d)" % (page, i + 1),
                  wait(lambda: pg.url.rstrip("/") == HOME and pg.is_visible("#view-calendar"), 30, 0.3), pg.url)
            with ui.ctx.expect_page() as np:
                pg.evaluate("window.open(%s)" % json.dumps(page))
            p2 = np.value
            try:
                p2.wait_for_load_state("load")
                p2.locator("a.back").nth(i).click()
                check("%s: Back in a tab the clock's page opened closes it (%d)" % (page, i + 1), wait(p2.is_closed, 10, 0.2))
            finally:   # (2026-12-16, loops 23/31: left open after a failed click, it throttled the lane's own tab)
                if not p2.is_closed():
                    p2.close()
                    pg.bring_to_front()


@section
def update_page(ui, clock):
    """The update page: Back, choose a file, Update with a wrong file (refused) and a real package (installed, trial, Done); the clock's built-in safe update page too."""
    pg = ui.page
    pkg, pv = make_package()
    ui.goto(HOME + "/update.html")
    # (the page asks the clock after it loads - waited for, as a person sees it come)
    check("the version shown", wait(lambda: pg.inner_text("#curVer") == status()["firmware"], 3, 0.05), pg.inner_text("#curVer"))
    check("Update is off until a file is chosen", pg.is_disabled("#goBtn"))
    choose_file(pg, "#filePick", f("notapic.txt"), settle_after=False)
    check("a file chosen: its name, Update on", pg.inner_text("#filePick") == "notapic.txt" and not pg.is_disabled("#goBtn"))
    pg.click("#goBtn")
    check("a wrong file: refused, nothing changed", wait(lambda: "err" in (pg.get_attribute("#msg", "class") or ""), 20, 0.5), pg.inner_text("#msg"))
    pg.click("a.back")
    check("Back: the clock's page", wait(lambda: pg.url.rstrip("/") == HOME, 10), pg.url)
    if not pkg or not (SIM_VERSIONS / pv / "jcclock.exe").exists():
        check("an update package of this build (pio run, then sim/build_clock.py: the same version)", False, (pkg, pv))
        return
    ui.goto(HOME + "/update.html")
    n0 = starts()
    choose_file(pg, "#filePick", str(pkg), settle_after=False)
    pg.click("#goBtn")
    check("a real package: Done, the new version runs", wait(lambda: pg.inner_text("#msg").startswith("Done!"), 400, 2), pg.inner_text("#msg"))
    # At once, no wait: the page says Done only on "ok", and "ok" = the page files moved too (2026-12-16)
    check("... the clock restarted into it, trial passed, its page files in",
          status()["firmware"] == pv and starts() > n0 and status()["updateState"] == "ok",
          (status()["firmware"], status()["updateState"]))
    must(synced, 90, 1, "update_page: the clock synced after the real package")
    # The built-in page (works even if the web files are broken)
    ui.goto(HOME + "/update-safe")
    pg.set_input_files("input[name=firmware]", f("notapic.txt"))
    pg.click("button[type=submit]")
    # the clock's own refusal, waited for - "fail"/"not" anywhere on the page matched the page before the answer
    # came, and the next upload then met a clock still busy with this one (2026-11-30, realistic timing)
    check("safe update: a wrong file refused", wait(lambda: W().has("answerUpdateRefusedNotAClockUpdateFile", pg.inner_text("body")), 30, 0.5), pg.inner_text("body")[:200])
    ui.goto(HOME + "/update-safe")
    n0 = starts()
    pg.set_input_files("input[name=firmware]", str(pkg))
    pg.click("button[type=submit]")
    check("safe update: a real package installed (restart, trial ok)", follow_restart(starts, up, n0, "update_page: a real package", log)
          and wait(lambda: status()["updateState"] == "ok" and status()["firmware"] == pv, 400, 2),
          status().get("updateState"))
    must(synced, 90, 1, "update_page: the clock synced after its trial")


@section
def chains(ui, clock):
    """Whole chains, page to screen: own icon, edited library picture, reminder / day / Hebrew day, recycle bin, a row Off, 24-hour, Single Scroll, a replaced icon, Excel export -> import, settings import - each to what the clock shows; Hebrew tooltips."""
    # Each step checked on its own passed while the whole chain did not (the user,
    # 2026-11-10: an own emoji icon showed in the page, never on the clock) - so
    # these follow one action all the way to what the clock's screen shows.
    # Parts (--only chains.<part>), grouped in stages: the stage's page steps first,
    # then one watch of the screen for all of them (2026-11-11; a watch per check before).
    # Since 2026-11-15 a stage's screen checks ask the clock for its coming rounds (Parts.settle());
    # that those ARE what its screen shows is watched here once, in real time.
    ok, detail = preview_matches_screen()
    check("the clock's coming round (asked) is what its screen then shows, slide by slide", ok, detail)
    pg = ui.page
    ph = jget("/api/limits")["pictureMaxH"]
    P = Parts("chains")
    remove_test_events()

    def new_event_today(name):
        ui.goto(HOME + "/")
        pg.click("button.fab")
        opened(pg)
        pg.fill("#ev-name", name)
        pg.check("#ev-has-g")          # the + button fills in today; the tick says it counts
        pg.select_option("#ev-type", "other")

    page_errors = []
    pg.on("pageerror", lambda e: page_errors.append(str(e)))

    def save_and_get(name):
        msg = ui.click_msg("#modal-event button:has-text('Save')")
        wait(lambda: find_event(name) is not None, 10, 0.3)
        if find_event(name):
            return find_event(name)
        # evidence only, read - never a second save sent by calling the page (2026-12-12, the user: a test acts only
        # as a person can)
        return {"saveMessage": msg, "pageErrors": page_errors[-3:], "dialogOpen": modal_open(pg),
                "pageStillWaitsFor": open_requests(pg), "messageNow": ui.toast()}

    def with_picture(name, pic_id):
        want = "/images/%s.bmp" % pic_id
        return lambda s: name in s and want in s

    def clock_at(local):
        """The test clock's time: "YYYY-MM-DDTHH:MM" in its zone, or None = real time; waits for that day's calendar."""
        api_post("/api/debug/time", {"local": local} if local else {"offset": 0})
        # (waited for a status field that never existed - always true - and a fixed 3 s, until 2026-11-16)
        must(lambda: status().get("synced"), 60, 1, "chains: the clock synced after its debug time was set")
        calendar_settled()

    def bmp_size(b):
        return int.from_bytes(b[18:22], "little"), abs(int.from_bytes(b[22:26], "little", signed=True))

    got = {}   # what a part made, for the parts that need it

    # ── Stage: today (real time) - new events, each with its own kind of icon/picture ──
    today = P.stage("today", lambda: clock_at(None))

    @P.part("own_emoji", today)
    def _():
        new_event_today("UIT Own")
        pg.fill("#ev-icon-custom", "😍x🎉")
        check("own icon: an emoji and more -> the box keeps the one emoji", pg.input_value("#ev-icon-custom") == "😍", pg.input_value("#ev-icon-custom"))
        e = save_and_get("UIT Own")
        pid = got["own"] = e.get("iconImage", "")
        check("own emoji saved with its picture (iconImage)", e.get("icon") == "😍" and len(pid) == 8, e)
        code, bmp = http(HOME, "/api/images/get?id=" + (pid or "x"), raw=True)
        if code == 200:
            (OUT / "own_icon_emoji.bmp").write_bytes(bmp)   # to look at
        w, h = bmp_size(bmp) if code == 200 else (0, 0)
        check("... the picture is on the clock, as tall as its icons (%d)" % ph, code == 200 and h == ph and 0 < w <= ph * 1.2 + 1, (code, w, h))
        P.expect("... and the clock's screen shows that picture with the event, today",
                 lambda s, f=with_picture("UIT Own", pid): f(s) and "😍" not in s)

    @P.part("own_letters", today)
    def _():
        n = jget("/api/limits")["iconMaxChars"]
        new_event_today("UIT Letters")
        pg.fill("#ev-icon-custom", "אבגדה")
        check("own letters: the box keeps %d" % n, pg.input_value("#ev-icon-custom") == "אבגדה"[:n], pg.input_value("#ev-icon-custom"))
        e2 = save_and_get("UIT Letters")
        pid2 = got["letters"] = e2.get("iconImage", "")
        check("own letters saved with their picture", e2.get("icon") == "אבגדה"[:n] and len(pid2) == 8 and pid2 != got.get("own"), e2)
        code, bmp2 = http(HOME, "/api/images/get?id=" + (pid2 or "x"), raw=True)
        if code == 200:
            (OUT / "own_icon_letters.bmp").write_bytes(bmp2)
        P.expect("... shown as that picture on the clock today", with_picture("UIT Letters", pid2))

    @P.part("library_crop", today)
    def _():
        src = pg.evaluate("""async () => {
            const c = document.createElement('canvas'); c.width = PHOTO_W; c.height = PHOTO_H;
            const g = c.getContext('2d');
            g.fillStyle = '#c00000'; g.fillRect(0, 0, PHOTO_W / 2, PHOTO_H);
            g.fillStyle = '#00c000'; g.fillRect(PHOTO_W / 2, 0, PHOTO_W / 2, PHOTO_H);
            return (await uploadImageOnce(encodeBmp([g.getImageData(0, 0, PHOTO_W, PHOTO_H).data], PHOTO_W, PHOTO_H, 0))).id; }""")
        add_event(name="UIT Couple", hasG=True, gD=1, gM=1, gY=2000, image=src)   # the picture belongs to another event
        new_event_today("UIT Crop")
        pg.click("text=Library")
        # by its id, never its place: the clock's list has no fixed order (2026-12-05, words pass: the place
        # counted from the test's own fetch was another picture in the page's - black preview, then the copy chosen)
        mine = pg.locator('#ev-gallery .gal-item[data-picture="%s"]' % src)
        wait(lambda: mine.count() == 1, 15, 0.2)
        mine.click()
        check("library picture: zoom shown for it", wait(lambda: pg.is_visible("#ev-photo-zoom") and not pg.evaluate("photo.changed"), 10))
        press_range(pg, "#ev-photo-zoom", ["ArrowRight"] * 80)   # x2.6: the red half alone fills the frame once moved
        box = pg.locator("#ev-photo-canvas").bounding_box()
        pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        pg.mouse.down()
        pg.mouse.move(box["x"] + box["width"] * 1.8, box["y"] + box["height"] / 2, steps=12)   # past the edge: the page stops at the picture's edge
        pg.mouse.up()   # beside the dialog
        rg = pg.evaluate("""() => { const d = el('ev-photo-canvas').getContext('2d').getImageData(0, 0, PHOTO_W, PHOTO_H).data;
            let r = 0, g = 0; for (let i = 0; i < d.length; i += 4) { if (d[i] > 150) r++; if (d[i + 1] > 150) g++; } return [r, g]; }""")
        check("... zoomed and moved: the preview now shows only the red half", rg[0] > 0 and rg[1] == 0, rg)
        check("... the drag let go beside the dialog keeps it open, and ends there", modal_open(pg)
              and "dragging" not in (pg.get_attribute("#ev-photo-canvas >> xpath=..", "class") or ""))
        e4 = save_and_get("UIT Crop")
        lib1 = {x["id"] for x in jget("/api/images/list")}
        check("... saved as a new picture; the original stays for its own event", e4.get("image") and e4["image"] != src and e4["image"] in lib1 and src in lib1, (e4, src))
        P.expect("... and the clock shows the cropped picture today", with_picture("UIT Crop", e4.get("image", "x")))
        # unchanged: the same picture, no copy
        new_event_today("UIT Same")
        pg.click("text=Library")
        wait(lambda: mine.count() == 1, 15, 0.2)
        mine.click()
        wait(lambda: pg.evaluate("photo.imageId") == src and not pg.is_visible("#ev-gallery"), 10, 0.2)
        e5 = save_and_get("UIT Same")
        check("library picture not edited: the same one, no copy", e5.get("image") == src and {x["id"] for x in jget("/api/images/list")} == lib1, e5)

    # ── Stage: today, changed - a preset icon again ──
    today2 = P.stage("today, changed")

    @P.part("back_to_preset", today2, needs=["own_letters"])
    def _():
        ui.goto(HOME + "/")
        open_event(pg, "UIT Letters")
        pg.click("#icon-quick-picker .icon-option[data-icon='🎉']")
        save_and_get("UIT Letters")
        wait(lambda: not (find_event("UIT Letters") or {}).get("iconImage"), 10, 0.3)
        e3 = find_event("UIT Letters") or {}
        lib = {x["id"] for x in jget("/api/images/list")}
        check("back to a preset icon: no icon picture, the old one removed from the library",
              not e3.get("iconImage") and got.get("letters") not in lib, (e3, got.get("letters") in lib))
        P.expect("... the clock shows its own Party icon for it", lambda s: "UIT Letters" in s and "/IMG/Party.bmp" in s)

    # ── Stage: Excel export -> delete -> import (today) ──
    excel = P.stage("Excel round trip")

    @P.part("excel_icons", excel, needs=["own_emoji", "back_to_preset"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        pg.click("#scope-events")
        xfile = download(pg, "button[onclick='downloadData()']")
        xml = next((x for n, x in xlsx_sheets(xfile).items() if "UIT Own" in x), "") if xfile else ""
        own_row = re.search(r'<row r="\d+">(?:(?!</row>).)*UIT Own(?:(?!</row>).)*</row>', xml, re.S)
        let_row = re.search(r'<row r="\d+">(?:(?!</row>).)*UIT Letters(?:(?!</row>).)*</row>', xml, re.S)
        check("Excel export: each event's icon in column N (own emoji, a chosen one)",
              own_row and re.search(r'r="N\d+"[^>]*><is><t>😍</t>', own_row.group(0)) and let_row and "🎉" in let_row.group(0) and 'r="N1"' in xml,
              (own_row.group(0)[-160:] if own_row else None))
        old_pic = (find_event("UIT Own") or {}).get("iconImage", "")
        for nm in ("UIT Own", "UIT Letters"):
            e = find_event(nm)
            if e:
                http(HOME, "/api/events/delete", form={"id": e["id"]})
        http(HOME, "/api/events/empty-bin", data=b"")
        check("... deleted, bin emptied: the icon's picture is gone from the clock", old_pic not in {x["id"] for x in jget("/api/images/list")})
        import_file(pg, str(xfile))
        data_button(pg, "Import events")
        wait(lambda: find_event("UIT Own") is not None, 15, 0.5)
        eo, el_ = find_event("UIT Own") or {}, find_event("UIT Letters") or {}
        lib = {x["id"] for x in jget("/api/images/list")}
        check("imported: the own icon is back, drawn again (the same picture)", eo.get("icon") == "😍" and eo.get("iconImage") == old_pic and old_pic in lib,
              (eo.get("icon"), eo.get("iconImage"), old_pic, sorted(lib), http(HOME, "/api/images/get?id=" + old_pic, raw=True)[0],
               pg.inner_text("#data-result")[:300] if pg.is_visible("#data-result") else ""))
        check("... and the chosen icon (not the type's)", el_.get("icon", "").startswith("🎉"), el_)
        P.expect("... the clock shows the own icon again", with_picture("UIT Own", old_pic))
        P.expect("... and the chosen icon", lambda s: "UIT Letters" in s and "/IMG/Party.bmp" in s)

    # ── Stage: a settings file imported - the clock restarts with it, the screen follows ──
    simport = P.stage("settings import")

    @P.part("settings_import", simport)
    def _():
        year = heb_year(clock_hebrew_year())
        month = status()["todayHMonth"]   # the clock's own (after nightfall it is tomorrow's date)
        date_slide = lambda s: month in s and "[" not in s and "UIT" not in s   # plain text: "ב׳ כסלו תשפ״ז"
        was = cfg()["showHebrewYear"]
        ui.goto(HOME + "/")
        ui.settings()
        pg.click("#scope-settings")
        sfile = download(pg, "button[onclick='downloadData()']")
        # the settings sheet keeps each value as text: <t xml:space="preserve">true</t>
        flip = lambda n, x: re.sub(r'(<t xml:space="preserve">showHebrewYear</t></is></c><c r="B\d+"[^>]*><is><t xml:space="preserve">)(true|false)(</t>)',
                                   lambda m: m.group(1) + ("false" if was else "true") + m.group(3), x)
        changed = xlsx_edit(sfile, OUT / "files" / "settings_year.xlsx", flip)
        n0 = starts()
        import_file(pg, changed)
        data_button(pg, "Import settings")
        check("settings file with the Hebrew year switched: imported, the clock restarts with it",
              follow_restart(starts, up, n0, "chains: settings file with the Hebrew year switched", log)
              and wait(lambda: cfg()["showHebrewYear"] == (not was), 60, 1), cfg().get("showHebrewYear"))
        must(synced, 90, 1, "chains: the clock synced after the settings import")
        got["settings_file"], got["year_was"], got["year"], got["month"] = sfile, was, year, month
        if was:
            P.expect_absent("... the clock's date slide without the year (%s)" % year, lambda s: date_slide(s) and year in s)
            P.expect("... the date slide still shows", date_slide)
        else:
            P.expect("... the clock's date slide with the year (%s)" % year, lambda s: date_slide(s) and year in s)

    simport2 = P.stage("settings import, back")

    @P.part("settings_import_back", simport2, needs=["settings_import"])
    def _():
        n0 = starts()
        ui.goto(HOME + "/")
        ui.settings()
        import_file(pg, got["settings_file"])
        data_button(pg, "Import settings")
        check("... the exported file imported again: as before", follow_restart(starts, up, n0, "chains: the exported file imported again", log)
              and wait(lambda: cfg()["showHebrewYear"] == got["year_was"], 60, 1))
        must(synced, 90, 1, "chains: the clock synced after the import again")
        year, month = got["year"], got["month"]   # (just after a restart the clock's status has no Hebrew date yet)
        has_year = lambda s: month in s and "[" not in s and "UIT" not in s and year in s
        if got["year_was"]:
            P.expect("... and the date slide has its year again (%s)" % year, has_year)
        else:
            P.expect_absent("... and the date slide is without the year again", has_year)

    # ── Stage: Friday 12 March 2027, 10:00 - three days before an event; parasha, candles ──
    fri = P.stage("Friday 2027-03-12", lambda: clock_at("2027-03-12T10:00"))
    is24 = [None]
    cand = lambda s: "/IMG/Candles.bmp" in s
    t24 = lambda s: cand(s) and re.search(r"\b(1[3-9]|2[0-3]):\d\d\b", s)
    t12 = lambda s: cand(s) and re.search(r"\b([1-9]|1[0-2]):\d\d\b", s) and not re.search(r"\b(1[3-9]|2[0-3]):\d\d\b", s)
    psel = '#content-order-list .content-row[data-type="parasha"] .content-freq'
    pf = [None]

    @P.part("full_event", fri)
    def _():
        new_event_today("UIT Rem")
        pg.select_option("#ev-type", "birthday")
        y0 = pg.input_value("#ev-j-y")   # today's Hebrew year, until the clock has converted 15/3/2000
        pg.fill("#ev-g-d", "15"); pg.select_option("#ev-g-m", "3"); pg.fill("#ev-g-y", "2000")
        # waited for, not a fixed 1.2 s: under a full run's load the conversion came later, and the
        # event was saved with today's Hebrew date - "Date mismatch" (2026-11-18)
        wait(lambda: pg.input_value("#ev-j-y") not in ("", y0), 15, 0.2)
        pg.check("#ev-has-j")
        pg.fill("#ev-warn", "3")
        er = save_and_get("UIT Rem")
        check("event with both dates and a reminder saved", er.get("hasJ") and er.get("hasG") and er.get("warn") == 3, er)
        P.expect("... 3 days before: the clock shows it with its reminder", lambda s: "UIT Rem" in s and "בעוד 3 ימים" in s)

    @P.part("friday_before", fri)
    def _():
        is24[0] = cfg()["use24Hour"]
        P.expect("Friday: the parasha shows (before)", lambda s: "/IMG/Torah.bmp" in s)
        P.expect("candle lighting shown with its time, as set (%s)" % ("24 h" if is24[0] else "12 h"), t24 if is24[0] else t12)

    fri2 = P.stage("Friday: parasha Off, 24-hour switched")

    @P.part("parasha_off", fri2, needs=["friday_before"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        pf[0] = pg.input_value(psel)
        pg.select_option(psel, "0")
        check("parasha row Off: saved", wait(lambda: cfg()["contentFrequency"].get("parasha") == 0, 6))
        P.expect_absent("parasha Off: the clock stops showing it", lambda s: "/IMG/Torah.bmp" in s)

    @P.part("24_hour", fri2, needs=["friday_before"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        pg.click("#cfg-24h + .sl")
        check("24-hour switched: saved", wait(lambda: cfg()["use24Hour"] != is24[0], 6))
        P.expect("24-hour switched: the candle time on the clock follows (%s)" % ("12 h" if is24[0] else "24 h"), t12 if is24[0] else t24)

    fri3 = P.stage("Friday: back on")

    @P.part("parasha_on", fri3, needs=["parasha_off"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        pg.select_option(psel, pf[0])
        wait(lambda: cfg()["contentFrequency"].get("parasha") == int(pf[0]), 6)
        P.expect("... parasha back on: shown again", lambda s: "/IMG/Torah.bmp" in s)

    @P.part("24_hour_back", fri3, needs=["24_hour"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        pg.click("#cfg-24h + .sl")
        wait(lambda: cfg()["use24Hour"] == is24[0], 6)
        P.expect("... 24-hour back: the candle time as before", t24 if is24[0] else t12)

    fri4 = P.stage("Friday: Single Scroll, Torah icon replaced")

    @P.part("single_scroll", fri4, needs=["friday_before"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        pg.click("#rot-scroll")
        check("Single Scroll: saved", wait(lambda: cfg()["rotationMode"] == 1, 6))
        P.expect("Single Scroll: date and parasha in one scrolling line", lambda s: "Torah.bmp" in s and "2027" in s)

    @P.part("replaced_icon", fri4, needs=["friday_before"])
    def _():
        prob = pg.evaluate("""async () => {
            const w = 70, h = PICTURE_H, c = document.createElement('canvas'); c.width = w; c.height = h;
            const g = c.getContext('2d'); g.fillStyle = '#0040ff'; g.fillRect(0, 0, w, h);
            return await uploadBuiltin('Torah', encodeBmp([g.getImageData(0, 0, w, h).data], w, h, 0)); }""")
        check("Torah icon replaced: saved", not prob, prob)
        P.expect("Torah icon replaced: the clock shows the new one with the parasha", lambda s: "/custom/Torah.bmp" in s)

    # The slide order (Settings' drag), seen in Single Scroll's one line: the Gregorian date
    # dragged above the Hebrew date - the line has it first; dragged back - the Hebrew one first
    def before(s, a, b):
        return a in s and b in s and s.index(a) < s.index(b)
    order_was = []

    fri4b = P.stage("Friday: Single Scroll, the Gregorian date dragged first")

    @P.part("order_dragged", fri4b, needs=["single_scroll"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        order_was[:] = cfg()["contentOrder"]
        drag_content_row(pg, "gregoriandate", "hebrewdate")
        check("slide order: the Gregorian date dragged above the Hebrew date - saved",
              wait(lambda: cfg()["contentOrder"].index("gregoriandate") < cfg()["contentOrder"].index("hebrewdate"), 6), cfg()["contentOrder"])
        P.expect("... the clock's line has the Gregorian date before the Hebrew date", lambda s: before(s, "12 מרץ", "ג׳ אדר ב׳"))

    fri4c = P.stage("Friday: Single Scroll, the order back")

    @P.part("order_back", fri4c, needs=["order_dragged"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        drag_content_row(pg, "hebrewdate", "gregoriandate")
        check("... dragged back: saved as it was", wait(lambda: cfg()["contentOrder"] == order_was, 6), cfg()["contentOrder"])
        P.expect("... the Hebrew date first again", lambda s: before(s, "ג׳ אדר ב׳", "12 מרץ"))

    fri5 = P.stage("Friday: Alternating, Original icon")

    @P.part("alternating", fri5, needs=["single_scroll"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        pg.click("#rot-alt")
        wait(lambda: cfg()["rotationMode"] == 0, 6)
        P.expect("Alternating again: one slide at a time", lambda s: "Torah.bmp" in s and "2027" not in s)

    @P.part("original_icon", fri5, needs=["replaced_icon"])
    def _():
        api_post("/api/builtin/reset?name=Torah", {})
        P.expect("... Original: its own Torah icon again", lambda s: "/IMG/Torah.bmp" in s)

    # ── Item 9 (2026-11-15): the less-used controls, each to the screen and back ──
    # Friday 3 Adar II 5787 = 12 March 2027: "ג׳ אדר ב׳ תשפ״ז", "12 מרץ 2027", parasha, candles.
    HDATE, HDATE_Y, GDATE, GDATE_Y = "ג׳ אדר ב׳", "ג׳ אדר ב׳ תשפ״ז", "12 מרץ", "12 מרץ 2027"
    row = lambda t: '#content-order-list .content-row[data-type="%s"] .content-freq' % t
    was = {}

    def row_set(t, v):
        ui.goto(HOME + "/")
        ui.settings()
        was.setdefault(t, pg.input_value(row(t)))
        pg.select_option(row(t), v)
        return check("%s row set to %s: saved" % (t, "Off" if v == "0" else v),
                     wait(lambda: cfg()["contentFrequency"].get(t) == int(v), 6), cfg()["contentFrequency"].get(t))

    def year_switch(want):
        ui.goto(HOME + "/")
        ui.settings()
        if pg.is_checked("#t-heb-year") != want:
            pg.click("#t-heb-year + .sl")
        return check("Show year %s: saved" % ("on" if want else "off"), wait(lambda: cfg()["showHebrewYear"] == want, 6))

    fri6 = P.stage("Friday: year off, Gregorian date Off")

    @P.part("year_off", fri6, needs=["friday_before"])
    def _():
        year_switch(False)
        P.expect("Show year off: the Hebrew date without its year", lambda s: HDATE in s and "תשפ" not in s)
        P.expect_absent("... never with it", lambda s: HDATE_Y in s)

    @P.part("gregorian_off", fri6, needs=["friday_before"])
    def _():
        row_set("gregoriandate", "0")
        P.expect_absent("Gregorian date row Off: the clock stops showing it", lambda s: GDATE in s)

    fri7 = P.stage("Friday: year on, Gregorian date back")

    @P.part("year_on", fri7, needs=["year_off"])
    def _():
        year_switch(True)
        P.expect("... Show year on: the Hebrew date with its year again", lambda s: HDATE_Y in s)

    @P.part("gregorian_on", fri7, needs=["gregorian_off"])
    def _():
        row_set("gregoriandate", was["gregoriandate"])
        P.expect("... Gregorian date back: shown again, with its year", lambda s: GDATE_Y in s)

    fri8 = P.stage("Friday: candles Off, Hebrew date Off")

    @P.part("candles_off", fri8, needs=["friday_before"])
    def _():
        row_set("candle", "0")
        P.expect_absent("Candle lighting row Off: no candles on the clock", lambda s: "/IMG/Candles.bmp" in s)

    @P.part("hebrew_date_off", fri8, needs=["friday_before"])
    def _():
        row_set("hebrewdate", "0")
        P.expect_absent("Hebrew date row Off: the clock stops showing it", lambda s: HDATE in s)

    # Daf Yomi and Mishnah Yomit: Off in the family's settings - switched on they show (checked on
    # jcsim: "דף יומי: מעילה דף כ״ב", the Mishnah icon with "טהרות ג׳:ב׳-ג׳"), back Off they go
    @P.part("daf_on", fri8, needs=["friday_before"])
    def _():
        row_set("dafyomi", "1")
        P.expect("Daf Yomi row on: the day's daf on the clock", lambda s: "דף יומי:" in s)

    @P.part("mishnah_on", fri8, needs=["friday_before"])
    def _():
        row_set("mishnayomit", "1")
        P.expect("Mishnah Yomit row on: the day's mishnayot on the clock", lambda s: "/IMG/Mishnah.bmp" in s)

    fri9 = P.stage("Friday: candles, Hebrew date back")

    @P.part("daf_back", fri9, needs=["daf_on"])
    def _():
        row_set("dafyomi", was["dafyomi"])
        if was["dafyomi"] == "0":
            P.expect_absent("... Daf Yomi back Off: gone", lambda s: "דף יומי:" in s)

    @P.part("mishnah_back", fri9, needs=["mishnah_on"])
    def _():
        row_set("mishnayomit", was["mishnayomit"])
        if was["mishnayomit"] == "0":
            P.expect_absent("... Mishnah Yomit back Off: gone", lambda s: "Mishnah.bmp" in s)

    @P.part("candles_on", fri9, needs=["candles_off"])
    def _():
        row_set("candle", was["candle"])
        P.expect("... candles back: shown again", lambda s: "/IMG/Candles.bmp" in s)

    @P.part("hebrew_date_on", fri9, needs=["hebrew_date_off"])
    def _():
        row_set("hebrewdate", was["hebrewdate"])
        P.expect("... Hebrew date back: shown again", lambda s: HDATE_Y in s)

    # Shabbat Mevarchim before Nisan 5787 = 3 April 2027: "מברכים חודש ניסן" (jcsim) - its row Off, back
    mev = P.stage("2027-04-03 (Shabbat Mevarchim Nisan)", lambda: clock_at("2027-04-03T10:00"))
    MEV = "מברכים חודש ניסן"

    @P.part("mevarchim_before", mev)
    def _():
        P.expect("Shabbat Mevarchim: 'מברכים חודש ניסן' on the clock", lambda s: MEV in s)

    mev2 = P.stage("Shabbat Mevarchim: its row Off")

    @P.part("mevarchim_off", mev2, needs=["mevarchim_before"])
    def _():
        row_set("mevarchim", "0")
        P.expect_absent("Mevarchim row Off: not on the clock", lambda s: MEV in s)

    mev3 = P.stage("Shabbat Mevarchim: its row back")

    @P.part("mevarchim_on", mev3, needs=["mevarchim_off"])
    def _():
        row_set("mevarchim", was["mevarchim"])
        P.expect("... Mevarchim back: shown again", lambda s: MEV in s)

    # The Fast of Esther, 13 Adar II 5787 = Monday 22 March 2027: "צום: 04:30-18:08", "ערב פורים"
    esther = P.stage("2027-03-22 (Fast of Esther)", lambda: clock_at("2027-03-22T10:00"))
    FAST, EREV_PURIM = "צום: ", "ערב פורים"

    @P.part("esther_before", esther)
    def _():
        P.expect("Fast of Esther: its times shown", lambda s: FAST in s)
        P.expect("... and Erev Purim (the holiday row)", lambda s: EREV_PURIM in s)

    esther2 = P.stage("Fast of Esther: fast Off, holiday Off")

    @P.part("fast_off", esther2, needs=["esther_before"])
    def _():
        row_set("fast", "0")
        P.expect_absent("Fast row Off: no fast times on the clock", lambda s: FAST in s)

    @P.part("holiday_off", esther2, needs=["esther_before"])
    def _():
        row_set("holiday", "0")
        P.expect_absent("Holiday row Off: no Erev Purim on the clock", lambda s: EREV_PURIM in s)

    esther3 = P.stage("Fast of Esther: back on")

    @P.part("fast_on", esther3, needs=["fast_off"])
    def _():
        row_set("fast", was["fast"])
        P.expect("... fast back: its times again", lambda s: FAST in s)

    @P.part("holiday_on", esther3, needs=["holiday_off"])
    def _():
        row_set("holiday", was["holiday"])
        P.expect("... holiday back: Erev Purim again", lambda s: EREV_PURIM in s)

    # The Omer's wording (the row's own choice), day 23 = Shabbat 15 May 2027 - each of the four
    omer_sel = '#content-order-list .content-extra[data-cfg="omerMode"]'
    OMER = {"1": ("23 לעומר", "שבועות"), "4": ("23 = 3 שבועות + 2 ימים", "לעומר"),
            "3": ("23 שהם 3 שבועות + 2 ימים לעומר", None), "2": ("היום שלושה ועשרים יום, שהם שלושה שבועות ושני ימים לעומר", None)}
    omer_stage = P.stage("2027-05-15 (Omer day 23)", lambda: clock_at("2027-05-15T10:00"))

    def omer_part(mode, stage, name, needs):
        @P.part(name, stage, needs=needs)
        def _():
            ui.goto(HOME + "/")
            ui.settings()
            was.setdefault("omerMode", pg.input_value(omer_sel))
            pg.select_option(omer_sel, mode)
            check("Omer wording %s: saved" % mode, wait(lambda: cfg().get("omerMode") == int(mode), 6), cfg().get("omerMode"))
            want, never = OMER[mode]
            # Compared without spaces: wording 4 is fit to the window by measuring
            # (MessageAggregator.cpp: "23 = 3 שבועות + 2 ימים לעומר", without "לעומר", or tight
            # "23=3 שבועות+2 ימים") - any of them is right; the test clock's window takes the tight one
            tight = lambda t: t.replace(" ", "")
            P.expect("Omer wording %s: the clock says '%s'" % (mode, want),
                     lambda s: tight(want) in tight(s) and (never is None or mode == "4" or never not in s))

    prev = []
    for i, mode in enumerate(["1", "4", "2", "3"]):
        st = omer_stage if i == 0 else P.stage("Omer day 23: wording %s" % mode)
        omer_part(mode, st, "omer_%s" % mode, prev[-1:])
        prev.append("omer_%s" % mode)

    # The same Shabbat (still 15 May 2027): the Havdalah and Omer rows Off, then back
    shab = P.stage("Omer day 23: Havdalah Off, Omer Off")

    @P.part("havdalah_off", shab, needs=["omer_3"])
    def _():
        row_set("havdalah", "0")
        P.expect_absent("Havdalah row Off: no Havdalah time on the clock", lambda s: "Havdala.bmp" in s)

    @P.part("omer_off", shab, needs=["omer_3"])
    def _():
        row_set("omer", "0")
        P.expect_absent("Omer row Off: no Omer count on the clock", lambda s: "לעומר" in s)

    shab2 = P.stage("Omer day 23: Havdalah, Omer back")

    @P.part("havdalah_on", shab2, needs=["havdalah_off"])
    def _():
        row_set("havdalah", was["havdalah"])
        P.expect("... Havdalah back: shown again", lambda s: "/IMG/Havdala.bmp" in s)

    @P.part("omer_on", shab2, needs=["omer_off"])
    def _():
        row_set("omer", was["omer"])
        P.expect("... Omer back: the count again", lambda s: "לעומר" in s)

    # The rain/dew row's two choices, on 16 Nisan 5787 = 23 April 2027 (the day after the switch,
    # checked on jcsim 2026-11-15): days 0 -> no slide; 1 or 2 -> "מוריד הטל, ותן ברכה" (Ashkenaz) /
    # "מוריד הטל, ברכנו" (Sefard)
    psel_x = lambda k: '#content-order-list .content-extra[data-cfg="%s"]' % k
    DEW, ASH, SEF = "מוריד הטל", "מוריד הטל, ותן ברכה", "מוריד הטל, ברכנו"

    def extra_set(key, v):
        ui.goto(HOME + "/")
        ui.settings()
        was.setdefault(key, pg.input_value(psel_x(key)))
        pg.select_option(psel_x(key), v)
        return check("%s set to %s: saved" % (key, v), wait(lambda: cfg().get(key) == int(v), 6), cfg().get(key))

    dew0 = P.stage("2027-04-23 (day after the dew switch): days 0", lambda: clock_at("2027-04-23T10:00"))

    @P.part("dew_days_0", dew0)
    def _():
        extra_set("prayerSwitchDays", "0")
        P.expect_absent("Rain/dew days 0 ('only on the day'): nothing the day after", lambda s: DEW in s)

    dew2 = P.stage("day after the dew switch: days 2, Sefard")

    @P.part("dew_days_2_sefard", dew2, needs=["dew_days_0"])
    def _():
        extra_set("prayerSwitchDays", "2")
        extra_set("nusach", "1")
        P.expect("... days 2, Sefard: 'מוריד הטל, ברכנו' the day after", lambda s: SEF in s)

    dew3 = P.stage("day after the dew switch: Ashkenaz")

    @P.part("dew_ashkenaz", dew3, needs=["dew_days_2_sefard"])
    def _():
        extra_set("nusach", "0")
        P.expect("... Ashkenaz: 'מוריד הטל, ותן ברכה'", lambda s: ASH in s)

    dew3b = P.stage("day after the dew switch: its row Off")

    @P.part("dew_row_off", dew3b, needs=["dew_ashkenaz"])
    def _():
        row_set("prayerswitch", "0")
        P.expect_absent("Rain/dew row Off: no wording on the clock", lambda s: DEW in s)

    dew4 = P.stage("day after the dew switch: as before")

    @P.part("dew_back", dew4, needs=["dew_row_off"])
    def _():
        row_set("prayerswitch", was["prayerswitch"])
        extra_set("prayerSwitchDays", was["prayerSwitchDays"])
        extra_set("nusach", was["nusach"])

    # "When an event on a Hebrew date starts" (the events row's choice): an event on 20 Nisan (no
    # year) = Tuesday 27 April 2027; at 21:30 the evening before, after nightfall - shown when it
    # starts the evening before, not when it starts at midnight
    evd = P.stage("2027-04-26 21:30 (evening before 20 Nisan)", lambda: clock_at("2027-04-26T21:30"))
    EVD = "UIT DayChange"

    @P.part("event_evening", evd)
    def _():
        code, b = api_post("/api/events/upsert", {"name": EVD, "hasG": False, "gD": 0, "gM": 0, "gY": 0, "hasJ": True, "jD": 20, "jMonth": "ניסן",
                                                   "jYNum": 0, "type": "other", "icon": "", "warn": 0, "image": ""})
        check("an event on 20 Nisan (no year): saved", code == 200 and find_event(EVD), (code, b[:120]))
        extra_set("eventDayChange", "0")
        P.expect("Hebrew-date events from the evening before: shown at 21:30 the evening before", lambda s: EVD in s)

    evd2 = P.stage("evening before 20 Nisan: events from midnight")

    @P.part("event_midnight", evd2, needs=["event_evening"])
    def _():
        extra_set("eventDayChange", "1")
        P.expect_absent("... from midnight: not yet at 21:30", lambda s: EVD in s)

    evd3 = P.stage("evening before 20 Nisan: as before")

    @P.part("event_daychange_back", evd3, needs=["event_midnight"])
    def _():
        extra_set("eventDayChange", was["eventDayChange"])
        remove_test_events("UIT DayChange")

    # When the timed slides show (their rows' choices), checked on jcsim 2026-11-15:
    # Thursday 11 March 2027 21:00 - candles only "From evening before", as "מחר 17:26" with
    # "Tomorrow" ticked, "17:26" without; Monday 8 March 10:00 - the parasha with "All week",
    # not "From Thu evening"
    tick = lambda k: '#content-order-list .content-tick[data-cfg="%s"]' % k
    CAND = "/IMG/Candles.bmp"
    thu = P.stage("2027-03-11 21:00 (Thursday evening): candles from the evening before", lambda: clock_at("2027-03-11T21:00"))

    @P.part("candles_from_evening", thu)
    def _():
        extra_set("candleFrom", "1")
        ui.goto(HOME + "/")
        ui.settings()
        was.setdefault("candleTomorrow", pg.is_checked(tick("candleTomorrow")))
        if not pg.is_checked(tick("candleTomorrow")):
            pg.check(tick("candleTomorrow"))
        check("... 'Tomorrow' ticked: saved", wait(lambda: cfg().get("candleTomorrow") is True, 6))
        P.expect("Candles from the evening before: shown Thursday evening, 'מחר' before the time", lambda s: CAND in s and "מחר" in s)

    thu2 = P.stage("Thursday evening: 'Tomorrow' off")

    @P.part("candles_no_tomorrow", thu2, needs=["candles_from_evening"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        pg.uncheck(tick("candleTomorrow"))
        check("'Tomorrow' off: saved", wait(lambda: cfg().get("candleTomorrow") is False, 6))
        P.expect("... the time without 'מחר'", lambda s: CAND in s and "מחר" not in s)

    thu3 = P.stage("Thursday evening: candles from midnight")

    @P.part("candles_from_midnight", thu3, needs=["candles_no_tomorrow"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        if pg.is_checked(tick("candleTomorrow")) != was["candleTomorrow"]:
            pg.click(tick("candleTomorrow"))
        wait(lambda: cfg().get("candleTomorrow") == was["candleTomorrow"], 6)
        extra_set("candleFrom", "0")
        P.expect_absent("... from midnight: no candles on Thursday evening", lambda s: CAND in s)

    mon = P.stage("2027-03-08 10:00 (Monday): parasha around Shabbat only", lambda: clock_at("2027-03-08T10:00"))

    @P.part("parasha_around_shabbat", mon)
    def _():
        extra_set("parashaFrom", "1")
        P.expect_absent("Parasha 'From Thu evening': not on a Monday", lambda s: "Torah.bmp" in s)

    mon2 = P.stage("Monday: parasha all week")

    @P.part("parasha_all_week", mon2, needs=["parasha_around_shabbat"])
    def _():
        extra_set("parashaFrom", "2")
        P.expect("... 'All week': on Monday too", lambda s: "/IMG/Torah.bmp" in s)

    mon3 = P.stage("Monday: when the timed slides show, as before")

    @P.part("show_windows_back", mon3, needs=["parasha_all_week", "candles_from_midnight"])
    def _():
        extra_set("candleFrom", was["candleFrom"])
        extra_set("parashaFrom", was["parashaFrom"])

    # "When it stops showing" (candles / Havdalah / fast), checked on jcsim 2026-11-15: just after
    # the moment, "Until <it>" -> gone, "Until midnight" -> still shown; then as before
    def until_chain(key, at, label, marker):
        st0 = P.stage("%s: %s 'Until %s'" % (at, key, label), lambda: clock_at(at))

        @P.part(key + "_until_it", st0)
        def _():
            extra_set(key, "0")
            P.expect_absent("%s 'Until %s': gone just after it (%s)" % (key, label, at), lambda s: marker in s)

        st1 = P.stage("%s: %s 'Until midnight'" % (at, key))

        @P.part(key + "_until_midnight", st1, needs=[key + "_until_it"])
        def _():
            extra_set(key, "1")
            P.expect("... 'Until midnight': still shown then", lambda s: marker in s)

        st2 = P.stage("%s: %s as before" % (at, key))

        @P.part(key + "_until_back", st2, needs=[key + "_until_midnight"])
        def _():
            extra_set(key, was[key])

    until_chain("candleUntil", "2027-03-12T18:30", "lighting", "/IMG/Candles.bmp")
    until_chain("havdalahUntil", "2027-03-13T20:00", "Havdalah", "/IMG/Havdala.bmp")
    until_chain("fastUntil", "2027-03-22T19:00", "fast end", "צום: ")

    omer_back = P.stage("Omer day 23: wording as before")

    @P.part("omer_back", omer_back, needs=["omer_3"])
    def _():
        ui.goto(HOME + "/")
        ui.settings()
        pg.select_option(omer_sel, was["omerMode"])
        check("... Omer wording back as it was: saved", wait(lambda: cfg().get("omerMode") == int(was["omerMode"]), 6))

    # ── Stage: 15 March 2027 - the event's day; deleted / restored ──
    mar15 = P.stage("2027-03-15", lambda: clock_at("2027-03-15T10:00"))

    @P.part("event_day", mar15, needs=["full_event"])
    def _():
        P.expect("... on the day: with its age (27), cake icon", lambda s: "UIT Rem" in s and "(27)" in s and "/IMG/Cake.bmp" in s)

    mar15x = P.stage("2027-03-15: the events row Off")

    @P.part("events_off", mar15x, needs=["event_day"])
    def _():
        row_set("events", "0")
        P.expect_absent("Events row Off: the clock shows no events, not even on the day", lambda s: "UIT Rem" in s)

    mar15y = P.stage("2027-03-15: the events row back")

    @P.part("events_on", mar15y, needs=["events_off"])
    def _():
        row_set("events", was["events"])
        P.expect("... events back: the birthday again", lambda s: "UIT Rem" in s)

    mar15b = P.stage("2027-03-15: deleted")

    @P.part("deleted", mar15b, needs=["full_event"])
    def _():
        ui.goto(HOME + "/")
        open_event(pg, "UIT Rem")
        pg.click("#btn-del")
        if wait(lambda: modal_open(pg, "modal-confirm"), 2, 0.05):
            pg.locator("#cf-buttons button").first.click()
        check("deleted: gone from the events", wait(lambda: find_event("UIT Rem") is None, 10, 0.3))
        P.expect_absent("deleted: the clock no longer shows it on its day", lambda s: "UIT Rem" in s)

    mar15c = P.stage("2027-03-15: restored")

    @P.part("restored", mar15c, needs=["deleted"])
    def _():
        binned = [e for e in jget("/api/events/deleted") if e["name"] == "UIT Rem"]
        http(HOME, "/api/events/restore", form={"id": binned[0]["id"] if binned else "x"})
        P.expect("restored from the bin: the clock shows it again", lambda s: "UIT Rem" in s)

    # ── Stage: its Hebrew day in 2027 ──
    def to_hebrew_day():
        hd = convert(**{"from": "g", "y": 2000, "m": 3, "d": 15})
        g27 = convert(**{"from": "h", "y": 5787, "month": hd["month"], "d": hd["d"], "isAdarII": hd.get("isAdarII", False)})
        got["g27"] = g27
        clock_at("%04d-%02d-%02dT10:00" % (g27["y"], g27["m"], g27["d"]))
    hday = P.stage("its Hebrew day, 2027", to_hebrew_day)

    @P.part("hebrew_day", hday, needs=["full_event"])
    def _():
        g27 = got["g27"]
        P.expect("... on its Hebrew day (%d/%d/%d): with the Hebrew-date mark" % (g27["d"], g27["m"], g27["y"]),
                 lambda s: "UIT Rem" in s and "/IMG/HebrewDate.bmp" in s)

    # ── The page only: the Hebrew boxes' tooltips ──
    page_only = P.stage("page only", lambda: clock_at(None))

    @P.part("tooltips", page_only)
    def _():
        ui.goto(HOME + "/")
        pg.click("button.fab")
        opened(pg)
        pg.check("#ev-has-g")
        pg.fill("#ev-g-d", "22"); pg.select_option("#ev-g-m", "11"); pg.fill("#ev-g-y", "2033")
        hd = convert(**{"from": "g", "y": 2033, "m": 11, "d": 22})
        # (the Hebrew side comes from the clock's conversion: a fixed 1.2 s read the old one under load)
        wait(lambda: (" = %d" % hd["d"]) in (pg.get_attribute("#ev-j-d", "title") or "")
             and ("= %d (" % hd["y"]) in (pg.get_attribute("#ev-j-y", "title") or ""), 10)   # both boxes: the year came later once
        pg.hover("#ev-j-d"); dt = pg.get_attribute("#ev-j-d", "title") or ""
        pg.hover("#ev-j-y"); yt = pg.get_attribute("#ev-j-y", "title") or ""
        check("Hebrew day tooltip: today's value in the box, as a number", (" = %d" % hd["d"]) in dt, dt)
        check("Hebrew year tooltip: the year in the box, with its Gregorian years", ("= %d (%d/%d)" % (hd["y"], hd["y"] - 3761, hd["y"] - 3760)) in yt, yt)
        pg.fill("#ev-g-y", "2040")
        h40 = convert(**{"from": "g", "y": 2040, "m": 11, "d": 22})
        pg.hover("#ev-g-d")
        wait(lambda: ("= %d" % h40["y"]) in (pg.get_attribute("#ev-j-y", "title") or ""), 10)   # was a fixed 1.2 s
        pg.hover("#ev-j-y"); yt2 = pg.get_attribute("#ev-j-y", "title") or ""
        check("... after the date changed, the tooltip follows", ("= %d" % h40["y"]) in yt2 and yt2 != yt, yt2)
        pg.keyboard.press("Escape")

    try:
        P.run()
    finally:
        clock_at(None)
        api_post("/api/builtin/reset?name=Torah", {})
        remove_test_events()
    check("chains: test events removed", not [e for e in events() if e["name"].startswith("UIT")])


def heb_year(y):
    """A Hebrew year as the clock writes it, without the thousands: 5787 -> תשפ״ז."""
    n, out = y % 1000, ""
    for v, ch in ((400, "ת"), (300, "ש"), (200, "ר"), (100, "ק")):
        while n >= v:
            out += ch
            n -= v
    if n in (15, 16):
        out += "ט" + "וז"[n - 15]
        n = 0
    for v, ch in ((90, "צ"), (80, "פ"), (70, "ע"), (60, "ס"), (50, "נ"), (40, "מ"), (30, "ל"), (20, "כ"), (10, "י"),
                  (9, "ט"), (8, "ח"), (7, "ז"), (6, "ו"), (5, "ה"), (4, "ד"), (3, "ג"), (2, "ב"), (1, "א")):
        if n >= v:
            out += ch
            n -= v
    return out[:-1] + "״" + out[-1] if len(out) > 1 else out + "׳"


@section
def setup_and_restore(ui, clock):
    """Reset Wi-Fi -> the setup page (network list, Show, Connect) -> back on the home Wi-Fi; Factory reset (with backup / without) -> Restore from backup."""
    pg = ui.page
    ui.goto(HOME + "/")
    ui.settings()
    c0 = cfg()
    n_ev = len(events())
    home = {c0["wifiSSID"]: next(n["password"] for n in world()["networks"] if n["ssid"] == c0["wifiSSID"])}
    # the setup page's optional email (UpdateMail.h): its code goes out once the clock is online - to a
    # stand-in of the mail service (sim/mail_stand_in.py)
    from mail_stand_in import MailStandIn
    setup_mail = MailStandIn().start()
    api_post("/api/config", {"mailService": setup_mail.url})
    ui.dialog_answer[0] = False
    pg.click("button[onclick='confirmForget()']")
    check("Reset Wi-Fi asks first (No: nothing - watched 3 s)", stays(lambda: cfg()["wifiSSID"] == c0["wifiSSID"] and not in_setup_mode(), 3, 0.5))
    ui.dialog_answer[0] = True
    n_forget = starts()
    pg.click("button[onclick='confirmForget()']")
    check("Reset Wi-Fi: the clock opens its setup Wi-Fi", wait(lambda: factory_new(n_forget), 120, 2))
    # The setup page, on the clock's own Wi-Fi
    ui.goto(AP + "/")
    check("the setup page", "Setup" in pg.inner_text("h2"), pg.inner_text("body")[:100])
    check("... lists the networks around", wait(lambda: pg.locator("#ssidList option").count() >= 2, 30, 1), pg.locator("#ssidList option").count())
    around = pg.eval_on_selector_all("#ssidList option", "os => os.map(o => o.value)")
    pg.fill("#ssidInput", c0["wifiSSID"])
    pg.fill("#passwordInput", home[c0["wifiSSID"]])
    pg.fill("#mailInput", "not-an-address")
    pg.click("form#wifiForm button[type=submit]")
    check("the setup page's email (optional): a wrong address - the browser won't send the form",
          stays(lambda: pg.is_visible("#mailInput") and in_setup_mode(), 2, 0.5)
          and not pg.evaluate("document.getElementById('mailInput').validity.valid"))
    # ... and the clock checks it itself (a browser that sends it anyway)
    try:
        r = urllib.request.urlopen(urllib.request.Request(AP + "/save", data=urllib.parse.urlencode(
            {"ssid": c0["wifiSSID"], "password": home[c0["wifiSSID"]], "mail": "not-an-address"}).encode()), timeout=10)
        answer, code = r.read().decode("utf-8", "replace"), r.status
    except urllib.error.HTTPError as e:
        answer, code = e.read().decode("utf-8", "replace"), e.code
    check("... sent anyway: the clock refuses it, says why, saves nothing",
          code == 400 and W().has("answerEmailNotAnAddress", answer, "not-an-address") and stays(in_setup_mode, 3, 0.5), (code, answer[:200]))
    ui.goto(AP + "/")
    # (the page asks the clock for its scan after it loads: every network seen the first time, waited for)
    opts = lambda: pg.eval_on_selector_all("#ssidList option", "os => os.map(o => o.value)")
    check("... the networks around listed again", wait(lambda: set(around) <= set(opts()), 30, 0.2), (around, opts()))
    for v in opts():
        pg.select_option("#ssidList", v)
        check("choosing %s fills the name" % v, pg.input_value("#ssidInput") == v)
    ssid = c0["wifiSSID"]
    pg.select_option("#ssidList", ssid)   # picked from the list (the name typed: a second round, below)
    check("... the home network picked: its name in the box", pg.input_value("#ssidInput") == ssid, pg.input_value("#ssidInput"))
    pg.fill("#passwordInput", home[ssid])
    pg.click("#togglePassword")
    check("Show: the password readable", pg.get_attribute("#passwordInput", "type") == "text")
    pg.click("#togglePassword")
    check("... Hide", pg.get_attribute("#passwordInput", "type") == "password")
    pg.fill("#mailInput", "setup@example.com")
    host = "%s.local" % c0["projectName"].lower()
    # .local can't be looked up on this PC: sent to the simulated clock
    def to_clock(route):   # as a phone back on the home Wi-Fi: answered once the clock is there
        wait(lambda: up() and synced(), 180, 1)
        route.fulfill(status=302, headers={"Location": HOME + "/"})
    pg.route("http://%s/**" % host, to_clock)
    pg.click("form#wifiForm button[type=submit]")
    check("Connect: saved", wait(lambda: W().has("answerSetupSettingsSaved", pg.inner_text("body")), 10), pg.inner_text("body")[:100])
    # Its link to the clock by name: .local can't be looked up on this PC - it is sent to the simulated clock
    link = pg.locator("a[href*='.local']")
    check("... a link to the clock by its name", link.count() == 1 and link.get_attribute("href") == "http://%s/" % host, link.get_attribute("href") if link.count() else None)
    if link.count():
        link.click(no_wait_after=True)
    check("... the clock joins the home Wi-Fi again", wait(lambda: sim_state().get("ssid") == ssid and up(), 120, 2) and wait(synced, 90, 1))
    try:
        pg.wait_for_url(HOME + "/", timeout=60000)   # lets the browser follow the link (a plain read of the address doesn't)
    except Exception:
        pass
    check("... the link (or the page by itself, its refresh) opens the clock's page", pg.url.rstrip("/") == HOME and wait(lambda: pg.is_visible("#view-calendar"), 10), pg.url)
    check("... the setup page's email: its code sent once the clock is online, the address waiting for it",
          wait(lambda: setup_mail.code_for("setup@example.com"), 60, 1) and cfg().get("mailPending") == "setup@example.com",
          (cfg().get("mailPending"), [m["subject"] for m in setup_mail.sent]))
    mail_off(setup_mail)
    # Once more with the name typed (a network that doesn't show its name is typed in): over the first network the
    # list filled in, as a person would
    ui.goto(HOME + "/")
    ui.settings()
    ui.dialog_answer[0] = True
    n_forget = starts()
    pg.click("button[onclick='confirmForget()']")
    # the restart waited for (factory_new): the clock's own Wi-Fi was still on from the setup just before and answered
    # in_setup_mode() before the restart - the page opened there was the normal one (2026-12-12, loop 1 pass 1)
    check("Reset Wi-Fi again: the setup Wi-Fi", wait(lambda: factory_new(n_forget), 120, 2))
    ui.goto(AP + "/")
    check("... the networks around listed", wait(lambda: pg.locator("#ssidList option").count() >= 2, 30, 1), pg.locator("#ssidList option").count())
    pg.fill("#ssidInput", ssid)
    pg.fill("#passwordInput", home[ssid])
    pg.click("form#wifiForm button[type=submit]")
    check("Connect with the name typed: saved", wait(lambda: W().has("answerSetupSettingsSaved", pg.inner_text("body")), 10), pg.inner_text("body")[:100])
    check("... the clock joins the home Wi-Fi again", wait(lambda: sim_state().get("ssid") == ssid and up(), 120, 2) and wait(synced, 90, 1))
    # the setup page goes on to the clock's page by itself (its refresh) - waited for, as a person would (a page
    # opened over it collided with that move: ERR_ABORTED, 2026-12-12)
    try:
        pg.wait_for_url(HOME + "/", timeout=60000)
    except Exception:
        pass
    check("... the setup page goes on to the clock's own page by itself", pg.url.rstrip("/") == HOME and wait(lambda: pg.is_visible("#view-calendar"), 10), pg.url)
    # Factory reset with a backup first
    ui.goto(HOME + "/")
    ui.settings()
    api_post("/api/config", {"scrollSpeed": 4})
    wait(lambda: cfg().get("scrollSpeed") == 4, 10, 0.25)
    c1 = cfg()
    # the reset's request held in the browser, as on a slow Wi-Fi, until the leave checks below are done
    # (on a fast one the window is ~1.5 s - a person can still try to leave in it; held, the check can't miss it)
    held = []
    pg.route("**/api/factory-reset", lambda r: held.append(r))
    pg.click("button[onclick='factoryReset()']")
    day0 = time.strftime("%Y-%m-%d")   # pc-time-ok: the backup's file name carries the computer's date
    with pg.expect_download(timeout=60000) as d:
        ui.ask_answer("Export backup & Reset")
    days = {day0, time.strftime("%Y-%m-%d")}   # the computer's own date (2026-12-05: the name had UTC's, a day early after midnight); pc-time-ok: as above
    backup = OUT / "files" / d.value.suggested_filename
    d.value.save_as(str(backup))
    check("Export backup & Reset: the backup file first, named with the computer's date",
          backup.exists() and any(backup.name == "JewishClock-backup-%s.xlsx" % x for x in days), (backup.name, days))
    box = lambda: pg.inner_text("#data-result") if pg.is_visible("#data-result") else ""
    check("... the page says it while it waits: backup saved, resetting", wait(lambda: PW().has("resetBackupSaved", box()), 5, 0.1), box())
    check("... the reset's request on its way (held here, as a slow network would)", wait(lambda: held, 10, 0.1))
    asked = len(ui.dialogs)
    ui.dialog_answer[0] = False   # the browser's "Leave site?" - Stay
    pg.close(run_before_unload=True)   # the person closes the tab before the clock answered
    check("... leaving now: the browser asks first (Stay: the page stays)",
          wait(lambda: any(t == "beforeunload" for t, _ in ui.dialogs[asked:]), 10, 0.1) and not pg.is_closed() and PW().has("resetBackupSaved", box()),
          (ui.dialogs[asked:], pg.is_closed()))
    ui.dialog_answer[0] = True
    n_reset = starts()
    held[0].continue_()
    pg.unroute("**/api/factory-reset")
    check("... then the page says the clock took the reset", reset_answered(pg), pg.inner_text("#data-result"))
    # (read, not acted on: a reload here would follow a clock that is going away)
    check("... once it did, leaving is not asked any more", pg.evaluate("underway") == 0)
    check("... then the clock is factory-new (setup Wi-Fi, off the home network)", wait(lambda: factory_new(n_reset), 120, 2))
    # The setup page's Restore from backup
    ui.goto(AP + "/")
    pg.click("a[href='/restore']")
    check("Restore from backup: its page", wait(lambda: pg.is_visible("#restore-view") and not pg.is_visible("#view-calendar"), 10))
    choose_file(pg, "button:has-text('Choose backup file')", f("notapic.txt"), settle_after=False)
    check("not a backup: says so", wait(lambda: "not a backup from this clock" in pg.inner_text("#restore-msg"), 10), pg.inner_text("#restore-msg"))
    newer = "%d.0.0" % (int(xlsx_made_by(backup).split(".")[0]) + 1)
    choose_file(pg, "button:has-text('Choose backup file')", settle_after=False, path=xlsx_restamp(backup, OUT / "files" / "backup_newer.xlsx", newer))
    said = wait(lambda: (lambda t: t if W().has("answerFileMadeByNewerVersion", t) else None)(pg.inner_text("#restore-msg")), 10, 0.3)
    check("a backup made by a newer version (%s): refused, nothing changed, still factory-new" % newer,
          said and PW().has("nothingChanged", said) and in_setup_mode(), pg.inner_text("#restore-msg"))
    # Its clock name heard nearby (another clock): the page asks for another one first - Cancel = nothing changed
    w0 = world()
    set_world(dict(w0, networks=w0["networks"] + [{"ssid": c1["projectName"], "password": "", "bssid": "02:77:77:77:77:03", "rssi": -70,
                                                     "channel": 6, "internet": False, "up": True}]))
    choose_file(pg, "button:has-text('Choose backup file')", str(backup), settle_after=False)
    asked = wait(lambda: pg.is_visible("#name-pick-box"), 60, 0.3)
    check("the backup, its clock name heard nearby: asks for another name (the scan made in setup mode)",
          asked and W().has("answerClockNameTakenNotSaved", pg.inner_text("#cf-body"), c1["projectName"]), pg.inner_text("#cf-body") if asked else pg.inner_text("#restore-msg"))
    ui.ask_answer("Cancel")
    check("... Cancel: nothing changed, still factory-new", wait(lambda: PW().has("nothingChanged", pg.inner_text("#restore-msg")), 10, 0.3) and in_setup_mode())
    set_world(w0)
    held = []   # its last step (the settings) held in the browser, as on a slow network: leaving now = half restored
    pg.route("**/api/restore", lambda r: held.append(r))
    choose_file(pg, "button:has-text('Choose backup file')", str(backup), settle_after=False)
    check("restoring: pictures and events in, the settings on their way", wait(lambda: held, 90, 0.2), pg.inner_text("#restore-msg"))
    asked = len(ui.dialogs)
    ui.dialog_answer[0] = False   # Stay
    pg.close(run_before_unload=True)
    check("... leaving now: the browser asks first (Stay: the page stays)",
          wait(lambda: any(t == "beforeunload" for t, _ in ui.dialogs[asked:]), 10, 0.1) and not pg.is_closed(), (ui.dialogs[asked:], pg.is_closed()))
    ui.dialog_answer[0] = True
    held[0].continue_()
    pg.unroute("**/api/restore")
    check("the backup, that network gone: restored with its own name (no question)",
          wait(lambda: PW().has("restoredAll", pg.inner_text("#restore-msg")), 90, 1) and not pg.is_visible("#name-pick-box"), pg.inner_text("#restore-msg"))
    check("... the clock restarts and joins its Wi-Fi", wait(lambda: sim_state().get("ssid") == c0["wifiSSID"] and up(), 120, 2) and wait(synced, 90, 1))
    c2 = cfg()
    diff = [k for k in c1 if k not in ("debugTimeOffset", "connectedSlot", "places") and c1[k] != c2.get(k)]
    check("... settings as before", not diff, [(k, c1[k], c2.get(k)) for k in diff])
    check("... events as before", len(events()) == n_ev, (len(events()), n_ev))
    # Factory reset without a backup
    ui.goto(HOME + "/")
    ui.settings()
    n_reset = starts()
    pg.click("button[onclick='factoryReset()']")
    ui.ask_answer("Reset without backup")
    check("Reset without backup: the page says the clock took it", reset_answered(pg), pg.inner_text("#data-result"))
    check("Reset without backup: factory-new (setup Wi-Fi, off the home network)", wait(lambda: factory_new(n_reset), 120, 2))
    def no_events():   # in setup mode the clock serves only the setup page: look at its flash
        p = clock.fs / "events.json"
        return not p.exists() or json.loads(p.read_text(encoding="utf-8") or "[]") in ([], {"events": []})
    check("... nothing left (no events on its flash)", wait(no_events, 20, 1))
    # The clock as it was, for the next section (put_back can't reach a factory-new clock): the backup again
    ui.goto(AP + "/")
    pg.click("a[href='/restore']")
    choose_file(pg, "button:has-text('Choose backup file')", str(backup), settle_after=False)
    # (the text kept as read: once the clock is back the page goes on to the clock's own page by itself)
    said = wait(lambda: (lambda t: t if PW().has("restoredAll", t) else None)(pg.inner_text("#restore-msg")), 90, 1) or ""
    check("the backup restored once more: the clock as it was",
          bool(said) and wait(lambda: sim_state().get("ssid") == c0["wifiSSID"] and up(), 120, 2) and wait(synced, 90, 1), said)
    ui.wait_own_reload()


def start_family_clock(d, kind, title, config_change=None):
    """A clock at the family's version (FROM; sim/build_clock.py keeps each release's build), its page files from
    its tag, their settings, events and pictures (Data/), started in folder d on `kind`'s ports. config_change(cfg):
    what a test changes in their settings before the start. Returns its process, log file, pages and starts()."""
    import io
    import tarfile
    exe = SIM_VERSIONS / FROM[0] / "jcclock.exe"
    if not check("the family's version %s has a simulator build" % FROM[0], exe.exists(), exe):
        raise RuntimeError("no build of %s" % FROM[0])
    rmtree(d)
    tar = subprocess.run(["git", "archive", "v" + FROM[0], "Data"], cwd=ROOT, capture_output=True, check=True).stdout
    tarfile.open(fileobj=io.BytesIO(tar)).extractall(d / "from")
    c = {"pages_from": d / "from" / "Data"}
    web_files.stage(c["pages_from"], d / "fs")
    for name in ("config.json", "events.json"):
        shutil.copy2(ROOT / "Data" / name, d / "fs" / name)
    # The one change to their data: Cloudflare first among the time servers. Their version asks only
    # the first, pool.ntp.org - one member of which was silent for minutes three times on 2026-11-20/21
    # (185.18.207.158), and from_family failed at "starts and syncs" on it. Not what it tests.
    cf = d / "fs" / "config.json"
    c_ = json.loads(cf.read_text(encoding="utf-8"))
    c_["ntpServers"] = ["time.cloudflare.com"] + [s for s in c_.get("ntpServers", []) if s != "time.cloudflare.com"][:2]
    if config_change:
        config_change(c_)
    cf.write_text(json.dumps(c_, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for sub in ("images", "custom"):   # not in git, so not in the tag
        if (ROOT / "Data" / sub).is_dir():
            shutil.copytree(ROOT / "Data" / sub, d / "fs" / sub, dirs_exist_ok=True)
    (d / "state").mkdir(parents=True, exist_ok=True)
    # today's simulator as the bootloader, running their version's program from slot 0 (sim_ports.older_version_flash)
    older_version_flash(d / "state", FROM[0])
    shutil.copy2(EXE, d / "jcclock.exe")
    ports_ = ports(kind, PORT_OFF[0])
    c["log"] = open(d / "run.log", "ab")
    # its starts, counted in its log as starts() does (each start's "[sim] JewishClock " line)
    c["starts"] = lambda: (d / "run.log").read_text(encoding="utf-8", errors="replace").count("[sim] JewishClock ")
    c["proc"] = subprocess.Popen([str(d / "jcclock.exe"), "--fs", str(d / "fs"), "--state", str(d / "state"), "--verbose",
                                  "--home-port", str(ports_[0]), "--ap-port", str(ports_[1]), "--control-port", str(ports_[2])],
                                 stdout=c["log"], stderr=subprocess.STDOUT, cwd=str(d), env=dict(os.environ, JC_TITLE=title))
    return c


def stop_family_clock(c, ctl_url):
    """Stops a clock start_family_clock() started (its control port first, then its process)."""
    if c.get("proc"):
        try:
            http(ctl_url, "/stop", data=b"", timeout=5)
        except Exception:
            pass   # it closes the connection as it stops
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(c["proc"].pid)], capture_output=True)
        c["log"].close()


@section
def from_family(ui, clock):
    """The family's path (was utils/ap_tests.py --sim, 2026-11-11): a clock at their version with their
    data, on its own Wi-Fi - the page, the update to this build (everything kept), a restore of the old
    version's backup on a factory-new clock."""
    import gzip
    P = Parts("from_family")
    home, ap, ctl_url = urls("from_family", PORT_OFF[0])
    d = OUT / "family_clock"
    st = {}
    lf = lambda b: b.replace(b"\r\n", b"\n")

    def get(base, path, timeout=30):
        """As the browser sees it: the page files come gzipped (utils/web_files.py)."""
        with urllib.request.urlopen(base + path, timeout=timeout) as r:
            data = r.read()
            return gzip.decompress(data) if r.headers.get("Content-Encoding") == "gzip" else data

    def fam_status():
        try:
            return json.loads(get(home, "/api/status", 5))
        except Exception:
            return {}

    def setup_mode():
        try:
            r = urllib.request.build_opener(_NoRedirect).open(ap + "/wifi-scan", timeout=4)
            b = r.read()
            return r.status == 200 and b.lstrip().startswith(b"{") and b"networks" in b
        except Exception:
            return False

    def snapshot():
        backup = json.loads(get(home, "/api/backup", 60))
        images = sorted(x["id"] for x in json.loads(get(home, "/api/images/list", 60)))
        try:   # pictures of deleted events stay in the recycle bin (since 2.1.2)
            binned = {e["image"] for e in json.loads(get(home, "/api/events/deleted", 30)) if e.get("image")}
        except Exception:
            binned = set()
        return {"config": backup["config"], "events": backup["events"], "images": sorted(set(images) - binned)}

    def unchanged(label):
        before, after = st["before"], snapshot()
        def filled_ntp(old, new):   # an old one-server list gets the defaults after it (Storage::readNtpServers(),
            # 2026-11-13) - written to the file once the clock saves its settings (since 2026-11-14 at once:
            # its own Wi-Fi password goes into them)
            return isinstance(old, list) and isinstance(new, list) and len(old) < len(new) == lim_ntp and new[:len(old)] == old
        lim_ntp = json.loads(get(home, "/api/limits")).get("ntpServerSlots", 3) if before["config"].get("ntpServers") else 0
        def same_places(old, new):   # a newer version may add a field to each place (countryCode, 2026-11-21): the old ones stay
            return (isinstance(old, list) and isinstance(new, list) and len(old) == len(new)
                    and all(isinstance(o, dict) and isinstance(n, dict) and all(n.get(f) == v for f, v in o.items())
                            for o, n in zip(old, new)))
        diffs = ["config.%s: %r -> %r" % (k, before["config"][k], after["config"].get(k)) for k in sorted(before["config"])
                 if k not in ("nightPct", "roomLightPct")   # learned by the clock itself (BrightnessManager.cpp)
                 # the page password before 2.3.0: never usable (no switch anywhere) - Access.h replaced it
                 and not (k in ("pwd", "pwdEnabled") and not before["config"][k] and k not in after["config"])
                 and before["config"][k] != after["config"].get(k)
                 and not (k == "ntpServers" and filled_ntp(before["config"][k], after["config"].get(k)))
                 and not (k == "places" and same_places(before["config"][k], after["config"].get(k)))
                 # the version that wrote the update key: every version rewrites it when it first runs (UpdateKeyState.cpp)
                 and not (k == "updateKeyBy" and after["config"].get(k) == json.loads(get(home, "/api/status")).get("firmware"))]
        def norm(e):   # without "id": an Excel import gives every event a new one
            e = {k: v for k, v in e.items() if k != "id"}
            if not e.get("jYNum") and e.get("jY") == "?":   # a yearless Hebrew date's year text: "?" before 2026-11-18, "" since (28176bc)
                e["jY"] = ""
            return e
        ev = lambda s: sorted(json.dumps(norm(e), sort_keys=True, ensure_ascii=False) for e in s["events"])
        if ev(before) != ev(after):   # without "id": an Excel import gives every event a new one
            diffs.append("events: %d -> %d, %d differ" % (len(before["events"]), len(after["events"]), len(set(ev(before)) ^ set(ev(after)))))
        if before["images"] != after["images"]:
            diffs.append("pictures: %s -> %s" % (before["images"], after["images"]))
        check(label, not diffs, "; ".join(diffs)[:3000] or "settings, events and pictures as at the start")

    def pages_are(data_dir):
        wait(lambda: fam_status().get("synced"), 90, 1)   # before the time sync "/" is the "initializing" page
        return [p for p in ("index.html", "update.html", "sortable.min.js")
                if lf(get(home, "/" if p == "index.html" else "/" + p)) != lf((data_dir / p).read_bytes())]

    def start():
        st.update(start_family_clock(d, "from_family", "Test (from_family)"))
        check("their version starts and syncs", wait(lambda: fam_status().get("synced"), 120, 1), fam_status().get("firmware"))
        st["before"] = snapshot()
        # Its own browser window, outside the coverage count: the old version's page is not this one
        st["ctx"] = ui.browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
        st["pg"] = st["ctx"].new_page()
        st["pg"].set_default_timeout(60000)
        st["errors"] = []
        st["pg"].on("pageerror", lambda e: st["errors"].append(str(e)))
        st["pg"].on("dialog", lambda dl: dl.accept())

    P.stage("their version, their data", start)

    @P.part("page_over_ap", "their version, their data")
    def _():
        pg = st["pg"]
        pg.goto(ap + "/", wait_until="load")
        pg.wait_for_function("document.documentElement.dataset.ready === '1'", timeout=60000)
        check("over the clock's own Wi-Fi: the page with their events", pg.evaluate("events.length") == len(st["before"]["events"]),
              (pg.evaluate("events.length"), len(st["before"]["events"])))
        bad = pages_are(st["pages_from"])
        check("... its page files are their version's", not bad, bad)

    @P.part("export", "their version, their data", needs=("page_over_ap",))
    def _():
        pg = st["pg"]
        pg.click("button.rail-item[data-view=settings]")
        pg.click("#scope-both")
        with pg.expect_download(timeout=120000) as dl:
            pg.click("button:has-text('Export')")
        st["xlsx"] = OUT / "files" / ("family_" + dl.value.suggested_filename)
        st["xlsx"].parent.mkdir(parents=True, exist_ok=True)
        dl.value.save_as(str(st["xlsx"]))
        check("their version's Excel export (Both)", st["xlsx"].stat().st_size > 5000, st["xlsx"].stat().st_size)

    @P.part("update", "their version, their data", needs=("page_over_ap",))
    def _():
        pg = st["pg"]
        if PACKAGE[0]:
            pkg = Path(PACKAGE[0])
            pv = pkg.name[len("JewishClock-update-"):-len(".jcupdate")]
        else:
            pkg, pv = make_package()
        if not check("this build's update package (and its simulator build)", pkg and (SIM_VERSIONS / pv / "jcclock.exe").exists(), (pkg, pv)):
            return
        pg.goto(ap + "/update.html", wait_until="load")
        pg.wait_for_function("el('curVer').textContent !== 'checking...'", timeout=30000)
        check("their update page shows their version", pg.inner_text("#curVer") == FROM[0], pg.inner_text("#curVer"))
        pg.set_input_files("#fileInput", str(pkg))
        pg.click("#goBtn")
        def done():
            try:
                cls, msg = pg.evaluate("[el('msg').className, el('msg').textContent]")
            except Exception:
                return None   # the page in the middle of a reload
            return (cls, msg) if cls in ("ok", "err") and "Sending" not in msg else None
        end = wait(done, 600, 2)
        check("installed over the clock's Wi-Fi by their version's code: Done", end and end[0] == "ok" and end[1].startswith("Done!"), end)
        # At once, no wait: their page says Done only on "ok", and "ok" = trial passed AND every page file moved
        # (2026-12-16: "ok" came before the move, the next request got a 503) - a wait here would hide that again
        s = fam_status()
        check("... the new version runs, its trial passed, its page files in", s.get("firmware") == pv and s.get("updateState") == "ok", (s.get("firmware"), s.get("updateState")))
        unchanged("... their settings, events and pictures kept")
        bad = pages_are(ROOT / "Data")   # in only after the trial passed
        check("... the page files are this version's", not bad, bad)

    @P.part("restore_old_backup", "their version, their data", needs=("export", "update"))
    def _():
        pg = st["pg"]
        http(home, "/api/factory-reset", form={"body": "{}"}, raw=True)
        check("factory reset: the setup Wi-Fi", wait(setup_mode, 120, 2))
        pg.goto(ap + "/restore", wait_until="load")
        n0 = st["starts"]()   # its starts before the restore: one more = it restarted (not an uptime compared, 2026-12-13)
        pg.set_input_files("#restore-file", str(st["xlsx"]))
        msg = wait(lambda: (lambda t: t if re.search(r"^Restored:|not restored|not a backup|no usable|Damaged", t) else None)(pg.inner_text("#restore-msg")), 300, 2)
        check("their old version's backup restored on the new one", bool(msg) and PW(pg).has("restoredAll", msg), msg)
        # Over the clock's own Wi-Fi the page says to choose that Wi-Fi again - once the clock stops
        # answering (it restarted), not together with "Restored" (2026-11-09, /api/status viaAp)
        from ap_trip import CLOCK_AP
        def text():
            try:
                return pg.evaluate("(document.getElementById('restore-msg') || {}).textContent || ''")
            except Exception:
                return ""   # the page on its way to "/"
        said = wait(lambda: (lambda t: t if 'Choose the Wi-Fi "%s" again' % CLOCK_AP in t else None)(text()), 120, 0.1)
        # "once it restarts": by then its start counted, not whether a read every 2 s saw "Restored" alone (2026-12-05:
        # a restart within those 2 s failed a page that was right). The start line is written as it starts; the page
        # says it once the clock stopped answering - shortly before: allowed the few seconds to its line
        restarted = follow_restart(st["starts"], lambda: bool(fam_status()), n0, "from_family: the restore of their old backup", log)
        check("... the page names the clock's Wi-Fi once it restarts", said and restarted,
              ((said or "not said")[-120:], st["starts"]() - n0))
        check("... the clock back on the home Wi-Fi", wait(lambda: fam_status().get("synced"), 240, 2))
        unchanged("... everything as before the update")

    @P.part("no_page_errors", "their version, their data")
    def _():
        check("no script errors on their pages", not st["errors"], st["errors"][:5])

    try:
        P.run()
    finally:
        if st.get("ctx"):
            st["ctx"].close()
        stop_family_clock(st, ctl_url)


@section
def family_night(ui, clock):
    """The family's clock taking releases by itself at night (the user, 2026-12-17): their version, just started
    (the family's restart), learns of this build on ITS feed, downloads and installs it at its night (2.2.1: the
    hour; since 2.2.2: a moment drawn in a window - their version's own tunables say which); this build learns of a
    newer one on ITS feed and installs it at its own night moment - the same night after a version without a
    night-try record (2.2.1), else the next (one try a night, INSTALL_RETRY_GAP_HOURS). Each version asks the feed
    built into it (Config.h UPDATE_FEED_REPO at its tag - read below): until 2.2.1 the old feed, since 2.2.2 the
    public one; a test clock can't reach GitHub, so the clock is pointed at the stand-in's copy (config updateFeed).
    The newer release is this build's package named the next patch version (as online_update's 99.0.0): the clock
    runs this build again after it - what is tested is how this build finds and installs it."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer   # not "import http.server": it hides http()
    import threading
    home, _ap, ctl_url = urls("family_night", PORT_OFF[0])
    if PACKAGE[0]:
        pkg = Path(PACKAGE[0])
        pv = pkg.name[len("JewishClock-update-"):-len(".jcupdate")]
    else:
        pkg, pv = make_package()
    if not check("this build's update package (and its simulator build)", pkg and (SIM_VERSIONS / pv / "jcclock.exe").exists(), (pkg, pv)):
        return
    a, b, c_ = re.match(r"(\d+)\.(\d+)\.(\d+)", pv).groups()
    nv = "%s.%s.%d" % (a, b, int(c_) + 1)
    old_repo, new_repo = "/repos/stand-in/JewishClock-Updates", "/repos/stand-in/JewishClock"
    built_in = subprocess.run(["git", "show", "v%s:include/Config.h" % FROM[0]], cwd=ROOT, capture_output=True,
                              text=True, encoding="utf-8").stdout
    theirs_old = bool(re.search(r'#define UPDATE_FEED_REPO "[^"]*/JewishClock-Updates"', built_in))
    first_repo = old_repo if theirs_old else new_repo   # the feed their version asks
    data = pkg.read_bytes()
    feeds = {old_repo: {"tag": "v" + pv, "file": data, "hits": 0, "downloads": 0},
             new_repo: {"tag": "v" + nv, "file": package_as_version(data, nv), "hits": 0, "downloads": 0}}
    if not theirs_old:   # one feed for both: this build on offer first, the newer one once this build runs
        feeds[new_repo].update(tag="v" + pv, file=data)

    class Feed(BaseHTTPRequestHandler):   # GitHub's shape: <repo>/releases/latest, the asset's download address
        def log_message(self, *a):
            pass
        def do_GET(self):
            port = self.server.server_address[1]
            for repo, f in feeds.items():
                if self.path == repo + "/releases/latest":
                    f["hits"] += 1
                    body = json.dumps({"tag_name": f["tag"], "draft": False, "prerelease": False, "assets": [
                        {"name": "JewishClock-update-%s.jcupdate" % f["tag"][1:], "size": len(f["file"]), "state": "uploaded",
                         "browser_download_url": "http://127.0.0.1:%d%s/download" % (port, repo)}]}).encode()
                    kind = "application/json"
                    break
                if self.path == repo + "/download":
                    f["downloads"] += 1
                    body, kind = f["file"], "application/octet-stream"
                    break
            else:
                self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers(); return
            self.send_response(200); self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    # --real-feed (by hand, once both releases are published): no stand-in - each version asks the feed built into it,
    # on GitHub, and the newer release is the real one (its firmware says nv). What only the stand-in can count
    # (downloads, questions per feed) is then not checked.
    real = REAL_FEED[0]
    srv = None
    if not real:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Feed)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    feed_url = lambda repo: "" if real else "http://127.0.0.1:%d%s/releases/latest" % (srv.server_address[1], repo)
    hits = lambda: (feeds[old_repo]["hits"], feeds[new_repo]["hits"])
    if real:
        log("   on GitHub itself: %s from the old feed, then %s from the new one" % (pv, nv))

    def their_settings(cfg):   # their night install on (as on their clock - their backups of 2026-11-27), their feed
        cfg.update(autoUpdate=True, updateFeed=feed_url(first_repo), mailService=NO_MAIL)
        # Step 1 needs "not its night yet": a pass started at the real night (2026-12-19, 03:41) had the clock
        # downloading at its first time. The clock can't be moved before its first time (409), and at its night it
        # acts at once - so it starts at midday by the saved debug offset (the PC's noon, its own place's within
        # +-8 hours of the PC's); step 1 checks it is out of its window by the clock's own time.
        now = datetime.datetime.now()   # pc-time-ok: only to start the clock at midday, checked by the clock's time below
        cfg["debugTimeOffset"] = int((now.replace(hour=12, minute=0, second=0, microsecond=0) - now).total_seconds())

    def st_():
        try:
            return jget("/api/status", home)
        except Exception:
            return {}

    def clock_day():   # the clock's own date (its debug time included)
        s = st_()
        return datetime.datetime.utcfromtimestamp(s["utcTime"] + s.get("utcOffsetSec", 0)).date().isoformat()

    def log_text():
        return whole_log(lambda path: http(home, path).decode("utf-8", "replace"))

    check("their version %s's feed read from its tag: the %s one" % (FROM[0], "old" if theirs_old else "public"),
          re.search(r'#define UPDATE_FEED_REPO "[^"]*/JewishClock(-Updates)?"', built_in), "UPDATE_FEED_REPO at v" + FROM[0])
    c = start_family_clock(OUT / "family_night_clock", "family_night", "Test (family_night)", their_settings)
    try:
        if not must(lambda: st_().get("synced"), 120, 1, "family_night: their version starts and syncs"):
            return
        T1 = jget("/api/tunables", home)   # their version's own numbers
        # its night (2.2.1: the hour; since 2.2.2: the middle of the window) - the start must be hours away from it
        night_min = T1["AUTO_INSTALL_HOUR"] * 60 if "AUTO_INSTALL_HOUR" in T1 else T1["AUTO_INSTALL_AT_MINUTES"]
        s0 = st_()
        local_min = (s0["utcTime"] + s0.get("utcOffsetSec", 0)) // 60 % (24 * 60)
        if not check("their version starts hours away from its night (its own time)",
                     min(abs(local_min - night_min), 24 * 60 - abs(local_min - night_min)) >= 120,
                     "%02d:%02d, night at %02d:%02d" % (local_min // 60, local_min % 60, night_min // 60, night_min % 60)):
            return
        # 1. Just started (the family's restart): it asks its feed by itself and learns of the next release
        heard = wait(lambda: st_().get("online", {}).get("available") == pv, T1["FIRST_CHECK_AFTER_MS"] / 1000 + 60, 2)
        check("their version, just started: learns of %s on its feed by itself" % pv, heard and (real or feeds[first_repo]["hits"] >= 1),
              (st_().get("online"), hits()))
        if not real:
            check("... downloads nothing yet (it downloads when it installs)", feeds[first_repo]["downloads"] == 0, feeds[first_repo]["downloads"])
        # 2. Its night: 2.2.1 installs in its hour - the clock's time set to two minutes before it; since 2.2.2 at a
        # moment drawn in [AT - SPREAD, AT + SPREAD] (said at Info only since 2.2.5) - set to AT + SPREAD, at or past
        # any moment it drew and still in its window (debug time, its own date)
        if "AUTO_INSTALL_HOUR" in T1:
            when, night = "%02d:58" % ((T1["AUTO_INSTALL_HOUR"] - 1) % 24), "at %02d:00" % T1["AUTO_INSTALL_HOUR"]
        else:
            last = T1["AUTO_INSTALL_AT_MINUTES"] + T1["AUTO_INSTALL_SPREAD_MINUTES"]
            when, night = "%02d:%02d" % (last // 60, last % 60), "in its night window"
        n0 = c["starts"]()
        api_post("/api/debug/time", {"local": "%sT%s" % (clock_day(), when)}, base=home)
        got = must(lambda: c["starts"]() > n0 if real else feeds[first_repo]["downloads"] >= 1, 600, 1,
                   "family_night: their version downloads %s" % night)
        # 3a. This build answers: the stand-in offers the newer release, and the clock is pointed at it, as soon as their
        # version's download has been seen - before the restart is followed: the new build's first check comes
        # FIRST_CHECK_AFTER_MS after its time is known (20-25 s on quick / nudged builds), and a slow follow_restart
        # could lose that race (2026-12-19: asked 5 s before "trial passed", told "up to date", the next check a day later)
        h_old, h_new = hits()
        first_downloads = feeds[first_repo]["downloads"]   # (the same feed is reset below when theirs is the public one)
        if got and not real:
            feeds[new_repo].update(tag="v" + nv, file=package_as_version(data, nv), downloads=0)
            try:   # their version is installing (restarts in seconds): the setting is written once more after the restart if it was lost
                api_post("/api/config", {"updateFeed": feed_url(new_repo)}, base=home)
            except Exception:
                pass
        back = got and follow_restart(c["starts"], lambda: up(home), n0, "family_night: their version's night install", log)
        if back and not real and jget("/api/config", home).get("updateFeed") != feed_url(new_repo):
            api_post("/api/config", {"updateFeed": feed_url(new_repo)}, base=home)
        kept = back and wait(lambda: st_().get("firmware") == pv and st_().get("updateState") == "ok", 400, 2)
        check("%s it downloaded %s from its feed and installed it by itself: restarted into it, trial passed"
              % (night, pv), kept, (st_().get("firmware"), st_().get("updateState"), first_downloads))
        if not kept:
            return
        # 3. This build: the feed built into it is the public one (its stand-in offering the newer release since 3a)
        T2 = jget("/api/tunables", home)
        check("%s asks the public feed (built in)" % pv, str(T2.get("UPDATE_FEED_REPO", "")).endswith("/JewishClock"), T2.get("UPDATE_FEED_REPO"))
        found = wait(lambda: st_().get("online", {}).get("available") == nv, T2["FIRST_CHECK_AFTER_MS"] / 1000 + 60, 2)
        check("%s, a few minutes after its start: learns of %s on the public feed" % (pv, nv), found and (real or hits()[1] > h_new),
              (st_().get("online"), hits()))
        # 4. Its night moment, drawn between AT - SPREAD and AT + SPREAD when a day begins (an Info line). After 2.2.1
        # (no night-try record) the same night; after a version that keeps one, the next - one try a night.
        at, spread, late = T2["AUTO_INSTALL_AT_MINUTES"], T2["AUTO_INSTALL_SPREAD_MINUTES"], T2["AUTO_INSTALL_LATE_MINUTES"]
        day = clock_day()
        if "AUTO_INSTALL_HOUR" not in T1:
            # A night past the last try's INSTALL_RETRY_GAP_HOURS (asked - the numbers run moves it): the last try was
            # their version's, at or before AT + SPREAD of today. The earliest moment a night can draw is AT - SPREAD,
            # so (the gap + the two spreads + a minute and a half's slack) later is a day that always lies past it.
            gap_min = T2["INSTALL_RETRY_GAP_HOURS"] * 60
            days_on = max(1, -(-(gap_min + 2 * spread + 30) // (24 * 60)))
            day = (datetime.date.fromisoformat(day) + datetime.timedelta(days=days_on)).isoformat()
            moments0 = W().count("logOnlineUpdateNightMoment", log_text())
            api_post("/api/debug/time", {"local": day + "T00:05"}, base=home)
            must(lambda: W().count("logOnlineUpdateNightMoment", log_text()) > moments0, 60, 1,
                 "family_night: %s draws the next night's moment as the day begins" % pv)
        drawn = W().values("logOnlineUpdateNightMoment", log_text())
        moment = int(drawn[-1][0]) * 60 + int(drawn[-1][1]) if drawn else at - spread
        check("... its night moment lies in its window, said in the log", bool(drawn) and at - spread <= moment <= at + spread,
              (moment, at, spread, bool(drawn)))
        nights0 = W().count("logOnlineUpdateAutomaticAtNight", log_text())
        n1 = c["starts"]()
        api_post("/api/debug/time", {"local": "%sT%02d:%02d" % (day, (moment - 1) // 60, (moment - 1) % 60)}, base=home)
        wait_s = (at + spread + late - moment + 2) * 60
        got = must(lambda: c["starts"]() > n1 if real else feeds[new_repo]["downloads"] >= 1, wait_s + 300, 1,
                   "family_night: %s downloads %s at its night moment" % (pv, nv))
        back = got and follow_restart(c["starts"], lambda: up(home), n1, "family_night: the new version's night install", log)
        # the night's line is written by the version installing (pv), the new one starts after it
        done = back and wait(lambda: st_().get("updateState") == "ok" and (not real or st_().get("firmware") == nv), 400, 2)
        check("at its night moment it asked the new feed again, downloaded %s and installed it by itself: restarted, trial passed" % nv,
              done and W().count("logOnlineUpdateAutomaticAtNight", log_text()) == nights0 + 1,
              (st_().get("firmware"), st_().get("updateState"), feeds[new_repo]["downloads"],
               W().count("logOnlineUpdateAutomaticAtNight", log_text()) - nights0))
        if not real and theirs_old:
            check("the old feed not asked since %s runs" % pv, hits()[0] == h_old, (h_old, hits()))
    finally:
        stop_family_clock(c, ctl_url)
        if srv:
            stop_server(srv)


@section
def refusals(ui, clock):
    """What the clock refuses from any client - not only from the page, which stops most of it first
    (2026-11-18, from the coverage list: these answers had never been asked for). Each: the answer,
    its words, and nothing changed on the clock. Then the requests it takes with a fix of its own:
    a missing date side filled in, "after sunset" set where only that matches, a Hebrew date
    without a year shown without one, debug time by timestamp and through the settings."""
    def kept():   # the clock's settings and events, to compare
        s = clock_snapshot()
        if "config" in s:
            s["config"] = {k: v for k, v in s["config"].items() if k not in SNAPSHOT_SELF}
        return s
    before = kept()

    def refused(what, code_said, code, words):
        c, b = code_said
        said = b.decode("utf-8", "replace") if isinstance(b, bytes) else str(b)
        check("refused: %s - %d, says why" % (what, code), c == code and all(W().has(w[0], said, *w[1:]) if isinstance(w, tuple) else w in said for w in words), (c, said[:200]))
        check("... nothing changed", kept() == before)

    def ev(**kw):
        e = {"name": "UIT Ref", "hasG": False, "gD": 0, "gM": 0, "gY": 0, "hasJ": False, "jD": 0, "jMonth": "", "jYNum": 0,
             "isAdarII": False, "afterSunset": False, "type": "other", "icon": "", "warn": 0, "image": ""}
        e.update(kw)
        return e

    def upload_icon(name, data):
        boundary = "uitboundary7"
        body = ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"x.bmp\"\r\nContent-Type: image/bmp\r\n\r\n" % boundary).encode()
        body += data + ("\r\n--%s--\r\n" % boundary).encode()
        req = urllib.request.Request(HOME + "/api/builtin/upload?name=" + urllib.parse.quote(name), data=body)
        req.add_header("Content-Type", "multipart/form-data; boundary=" + boundary)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    # ── events ──
    refused("an event that isn't JSON", http(HOME, "/api/events/upsert", form={"body": "{not json"}, raw=True), 400, [("answerInvalidJson",)])
    refused("an event without a name (spaces only)", api_post("/api/events/upsert", ev(name="   ", hasG=True, gD=1, gM=1)), 400,
            [("answerEventNeedsName",)])
    # 14 Mar 1990 is 17 Adar 5750: given with only the Gregorian year, the Hebrew day must be 17 Adar
    refused("Gregorian with a year, Hebrew without, not the same day", api_post("/api/events/upsert",
            ev(hasG=True, gD=14, gM=3, gY=1990, hasJ=True, jD=20, jMonth="אדר")), 400, [("answerDateMismatchGregorianVersusHebrew", "14/3/1990")])
    refused("Hebrew with a year, Gregorian without, not the same day", api_post("/api/events/upsert",
            ev(hasG=True, gD=1, gM=1, hasJ=True, jD=17, jMonth="אדר", jYNum=5750)), 400, [("answerDateMismatchHebrewVersusGregorian", None, None, "1/1")])
    refused("a Hebrew date without its month", api_post("/api/events/upsert", ev(hasJ=True, jD=5, jMonth="")), 400, [("answerHebrewMonthOutOfRange", 0)])
    refused("an import check that isn't a list", http(HOME, "/api/events/check", form={"body": "{}"}, raw=True), 400, [("answerInvalidJsonArray",)])
    refused("an import with a nameless row", api_post("/api/events/import", events() + [ev(name="", hasG=True, gD=2, gM=2)]), 400, [("answerImportRefusedEventsHaveNoName",)])
    refused("deleting an event that isn't there", http(HOME, "/api/events/delete", form={"id": "uit-no-such-id"}, raw=True), 404, [("answerEventNotFound",)])
    refused("restoring an event that isn't in the bin", http(HOME, "/api/events/restore", form={"id": "uit-no-such-id"}, raw=True), 404,
            [("answerEventNotInRecycleBin",)])
    # ── other requests ──
    refused("'seen' for a problem that doesn't exist", api_post("/api/problems/seen", {"which": "uit"}), 400, [("answerUnknownProblem",)])
    refused("debug time on 31 February", api_post("/api/debug/time", {"local": "2026-02-31T10:00"}), 400, [("answerNotADateAndTime", "2026-02-31T10:00")])
    # a year far past any int: the clock's date parsers read with field widths (2026-11-21: "%d" overflow
    # was undefined) - refused, never wrapped into some other year
    refused("debug time in the year 99999999999", api_post("/api/debug/time", {"local": "99999999999-01-01T10:00"}), 400,
            [("answerNotADateAndTime", "99999999999-01-01T10:00")])
    refused("debug time in 1800",api_post("/api/debug/time", {"local": "1800-01-01T10:00"}), 400, [("answerDebugTimeChooseDateBetweenYears",)])
    refused("debug time without a time", api_post("/api/debug/time", {}), 400, [("answerDebugTimeExpectedOffsetLocalOrTimestamp",)])
    icons = jget("/api/builtin/list")["pictures"]
    lim = jget("/api/limits")["iconsMaxBytes"]
    refused("a replaced icon over the icons' room (%d KB)" % (lim // 1024), upload_icon(icons[0]["name"], b"\0" * (lim + 1024)), 400, [("answerReplacedIconsTooBig", lim // 1024)])
    refused("an icon the clock doesn't have", upload_icon("uit-no-such-icon", b"BM" + b"\0" * 64), 400, [("answerNoSuchPicture",)])

    # ── taken, with the clock's own fix ──
    c, b = api_post("/api/events/upsert", ev(name="UIT Ref G", hasG=True, hasJ=True, jD=17, jMonth="אדר", jYNum=5750))
    e = find_event("UIT Ref G") or {}
    check("both dates on, the Gregorian empty: filled from the Hebrew (17 Adar 5750 -> 14/3/1990)",
          c == 200 and (e.get("gD"), e.get("gM"), e.get("gY")) == (14, 3, 1990), (c, b[:120], e))
    c, b = api_post("/api/events/upsert", ev(name="UIT Ref H", hasG=True, gD=14, gM=3, gY=1990, hasJ=True))
    e = find_event("UIT Ref H") or {}
    check("both dates on, the Hebrew empty: filled from the Gregorian (14/3/1990 -> 17 Adar 5750)",
          c == 200 and (e.get("jD"), e.get("jMonth"), e.get("jYNum")) == (17, "אדר", 5750), (c, b[:120], e))
    c, b = api_post("/api/events/upsert", ev(name="UIT Ref S", hasG=True, gD=13, gM=3, gY=1990, hasJ=True, jD=17, jMonth="אדר"))
    e = find_event("UIT Ref S") or {}
    check("13/3/1990 with 17 Adar: they meet only after sunset - saved so", c == 200 and e.get("afterSunset") is True, (c, b[:120], e))
    e = find_event("UIT Ref S") or {}
    check("... a Hebrew date without a year has no year text (was \"?\": '17 אדר ?' in the search)", e.get("jY") == "", e.get("jY"))
    remove_test_events("UIT Ref")
    real = status()["utcTime"]
    c, b = api_post("/api/debug/time", {"timestamp": real + 86400})
    check("debug time by a timestamp (scripts): the clock a day on", c == 200 and wait(lambda: abs(status()["utcTime"] - real - 86400) < 30, 10, 0.5),
          (c, b[:120]))
    c, b = api_post("/api/config", {"debugTimeOffset": 3600})
    check("debug time through the settings (sim/moments.py's way): an hour on, at once",
          c == 200 and cfg()["debugTimeOffset"] == 3600 and wait(lambda: abs(status()["utcTime"] - time.time() - 3600) < 30, 10, 0.5), (c, b[:120]))
    api_post("/api/debug/time", {"offset": 0})
    check("... back to the real time", wait(lambda: cfg()["debugTimeOffset"] == 0 and abs(status()["utcTime"] - time.time()) < 30, 10, 0.5))
    check("the clock as it was at the start", wait(lambda: kept() == before, 10, 1))


# ── odd input from one ordinary person (2026-12-20) ───────────────────────────
# Not a fuzzer: one person typing, pasting and importing things that are a little odd - a name of a thousand letters,
# quote marks and markup characters, a settings file saved wrong, an Excel sheet with a column missing. What matters:
# the clock refuses with a reason, or keeps what is valid (whole letters); the page shows names as TEXT; and nothing
# restarts, half-saves or breaks a file on the way.
ODD_TITLE = "UIT <b>x</b> & \"q\" 'a' \\ שלום 😀"   # markup, an ampersand, both quote marks, a backslash, Hebrew, an emoji


def odd_files_fine(clock):
    """The clock's settings and events files as they lie on its flash, and the backup it serves, all read: (True, "") or
    (False, why). Half-saved = a file that does not parse."""
    why = []
    for name in ("config.json", "events.json"):
        try:
            json.loads((clock.fs / name).read_text(encoding="utf-8"))
        except Exception as e:
            why.append("%s: %s" % (name, str(e)[:80]))
    try:
        bk = jget("/api/backup")
        if not (isinstance(bk, dict) and isinstance(bk.get("config"), dict)):
            why.append("the backup has no settings")
        json.dumps(jget("/api/events/list"))
    except Exception as e:
        why.append("backup / events: %s" % str(e)[:80])
    return not why, "; ".join(why)


def odd_after(clock, label, starts0, restart_ok=False):
    """What every case ends with: the files whole and readable, and (unless the case is one that restarts the clock by
    design) no restart."""
    ok, why = odd_files_fine(clock)
    check("%s: the settings and events files are whole, the backup reads" % label, ok, why)
    if not restart_ok:
        check("%s: the clock did not restart" % label, starts() == starts0, "starts %d -> %d" % (starts0, starts()))


def whole_letters(s):
    """True if the text is made of whole letters: it encodes as UTF-8 (a half emoji, a lone surrogate, does not)."""
    try:
        s.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def odd_events_xlsx(src, dst, fn):
    """A copy of an events export with fn(sheet xml) -> xml applied to the Events sheet only (the one with our events)."""
    return xlsx_edit(src, dst, lambda name, x: fn(x) if "UIT Odd A" in x else x)


def odd_row(x, name):
    """(row number, row xml) of the sheet row whose first cell is `name`."""
    for m in re.finditer(r'<row r="(\d+)"[^>]*>(.*?)</row>', x, re.S):
        if ">%s<" % name in m.group(2):
            return int(m.group(1)), m.group(0)
    return 0, ""


def odd_settings_xlsx(src, dst, fn):
    """A copy of a settings export with fn(sheet xml) -> xml applied to the Settings sheet only."""
    return xlsx_edit(src, dst, lambda name, x: fn(x) if "projectName" in x else x)


def odd_setting_cell(x, key, text, kind=None):
    """The Settings sheet with setting `key`'s value cell as a text `text` (and its kind cell `kind`, if given)."""
    def row(m):
        n, rest = m.group(1), m.group(3)
        rest = re.sub(r'<c r="B%s"[^>]*?(?:/>|>.*?</c>)' % n, "", rest, flags=re.S)
        cell = '<c r="B%s" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (n, text)
        if kind is not None:
            rest = re.sub(r'(<c r="C%s"[^>]*><is><t[^>]*>)[^<]*' % n, lambda c: c.group(1) + kind, rest)
        c_at = rest.find('<c r="C%s"' % n)
        return '<row r="%s">%s%s%s%s</row>' % (n, m.group(2), cell, rest[:c_at] if c_at > 0 else "", rest[c_at:] if c_at >= 0 else rest)
    return re.sub(r'<row r="(\d+)">(<c r="A\1"[^>]*><is><t[^>]*>%s</t></is></c>)(.*?)</row>' % re.escape(key), row, x, flags=re.S)


@section
def odd_input(ui, clock):
    """Odd but reasonable input: a name of 1000 letters (event, clock, place), markup and quote marks in names (stored, shown as text, on the screen), a settings file cut off / wrong type / extra key, an Excel sheet with a column missing, extra, blank rows, a long cell, a date typed as text."""
    pg = ui.page
    today = clear_of_midnight()
    lim = jget("/api/limits")
    tb = lim["textBytes"]
    remove_test_events()
    starts0 = starts()
    c0 = cfg()
    ui.goto(HOME + "/")

    # ── 1. A thousand letters in a name: refused with the reason, or kept cut at the limit on whole letters ──
    def ev_body(name, **kw):
        e = {"name": name, "hasG": True, "gD": 3, "gM": 5, "gY": 1980, "hasJ": False, "jD": 0, "jMonth": "", "jYNum": 0,
             "isAdarII": False, "afterSunset": False, "type": "other", "icon": "", "warn": 0, "image": ""}
        e.update(kw)
        return e

    for label, sent in (("1000 plain letters", "UIT" + "x" * 1000), ("1000 Hebrew letters", "UIT" + "ש" * 1000),
                        ("1000 emoji (4 bytes each)", "UIT" + "😀" * 1000), ("200 words", "UIT" + " word" * 200)):
        n0 = starts()
        code, b = api_post("/api/events/upsert", ev_body(sent))
        said = b.decode("utf-8", "replace")
        stored = [e["name"] for e in events() if e["name"].startswith("UIT") and e["name"] != ODD_TITLE]
        if code == 400:
            ok = W().has("answerAtMostCharactersAndHebrewCount", said, tb["name"]) and not stored
            how = "refused, says the limit"
        else:
            cut = stored[0] if stored else ""
            ok = code == 200 and sent.startswith(cut) and whole_letters(cut) and 0 < len(cut.encode()) <= tb["name"]
            how = "kept cut to %d bytes" % len(cut.encode())
        check("event name of %s, sent to the clock: refused with the reason, or kept cut on whole letters (%s)" % (label, how), ok, (code, said[:140], [s[-6:] for s in stored]))
        odd_after(clock, "event name, " + label, n0)
        remove_test_events()
    # the same typed (pasted) in the page's own dialog: the box stops at the limit on whole letters, and what is saved is what the box holds
    for label, sent in (("plain", "UIT" + "x" * 1000), ("Hebrew", "UIT" + "ש" * 1000), ("emoji", "UIT" + "😀" * 1000)):
        n0 = starts()
        pg.click("button.fab")
        opened(pg)
        pg.fill("#ev-name", sent)
        typed = pg.input_value("#ev-name")
        pg.check("#ev-has-g")
        check("event dialog, %s name of 1000 letters pasted: the box keeps whole letters up to the clock's limit" % label,
              whole_letters(typed) and sent.startswith(typed) and tb["name"] - 4 <= len(typed.encode()) <= tb["name"], (len(typed), len(typed.encode()) if whole_letters(typed) else "broken letters"))
        said = ui.click_msg("#modal-event button:has-text('Save')")
        e = wait(lambda: find_event(typed), 8)
        check("... saved as the box held it, the dialog closed (message: %s)" % said[:40], bool(e) and wait(lambda: not modal_open(pg), 8), (said, [x["name"][-6:] for x in events() if x["name"].startswith("UIT")]))
        odd_after(clock, "event dialog, " + label, n0)
        remove_test_events()
    n0 = starts()
    for label, sent in (("1000 plain letters", "N" * 1000), ("1000 digits", "9" * 1000), ("a name of 1000 spaced words", "word " * 200)):
        code, b = api_post("/api/config", {"projectName": sent})
        diff = settings_changed(c0, cfg())
        check("clock name of %s: refused, says it is too long, nothing changed" % label,
              code == 400 and W().has("answerFieldTooLong", b, None) and W().text("answerLabelClockName") in b.decode("utf-8", "replace") and not diff, (code, b[:140], diff))
        odd_after(clock, "clock name, " + label, n0)
    # a name with no English letter or digit at all (Hebrew only, signs only, empty): refused with the reason - never "Saved" for a name that was not kept
    for label, sent in (("Hebrew only", "שעון הבית"), ("signs only", "!? - _ ."), ("empty", "")):
        code, b = api_post("/api/config", {"projectName": sent})
        diff = settings_changed(c0, cfg())
        check("clock name, %s: refused, says it needs an English letter or digit, nothing changed" % label,
              code == 400 and W().has("answerClockNameNeedsEnglishLetterOrDigit", b, W().text("answerLabelClockName")) and not diff, (code, b[:140], diff))
        odd_after(clock, "clock name, " + label, n0)
    ui.settings()
    pg.fill("#cfg-name", "N" * 1000)
    check("the clock's name box in Settings: 1000 letters pasted, the box stops at the limit", len(pg.input_value("#cfg-name")) == tb["projectName"], len(pg.input_value("#cfg-name")))
    pg.fill("#cfg-name", "שעון הבית")
    said = ui.click_msg("button:has-text('Save Wi-Fi')")
    check("the clock's name box in Settings: Hebrew only, Save Wi-Fi: the page shows the reason, not 'Saved'",
          W().has("answerClockNameNeedsEnglishLetterOrDigit", said, W().text("answerLabelClockName")) and cfg()["projectName"] == c0["projectName"], (said, cfg()["projectName"]))
    pg.fill("#cfg-name", c0["projectName"])
    # a place of 1000 letters: slot 1's place, sent to the clock as a script would
    ui.goto(HOME + "/")
    place0 = cfg()["places"][0]
    n0 = starts()
    body = {"slot": 0, "city": "ש" * 1000, "country": place0.get("country", ""), "lat": place0.get("lat"), "lon": place0.get("lon"),
            "tzid": place0.get("tzid", ""), "offsetSec": place0.get("offsetSec", 0)}
    code, b = api_post("/api/location/place", body)
    got = wait(lambda: (lambda c: c if c != place0.get("city") else None)(cfg()["places"][0].get("city")), 10, 0.5) if code == 200 else None
    check("a place name of 1000 letters, sent to the clock: refused with a reason, or kept cut on whole letters",
          (code == 400 and len(b) > 0 and cfg()["places"][0].get("city") == place0.get("city"))
          or (code == 200 and got and body["city"].startswith(got) and whole_letters(got) and len(got.encode()) < len(body["city"].encode())), (code, b[:120], (got or "")[-8:]))
    odd_after(clock, "place name", n0)
    api_post("/api/location/place", dict(body, city=place0.get("city", "")))
    wait(lambda: cfg()["places"][0].get("city") == place0.get("city"), 10, 0.5)
    # ... and the city search: sent to the clock as a script would, each case says its own reason; typed in the page, the box stops at the limit
    n0 = starts()
    for label, sent, reason in (("1000 Hebrew letters", "ש" * 1000, "answerPlaceSearchTooLong"), ("1000 plain letters", "x" * 1000, "answerPlaceSearchTooLong"),
                                ("nothing but spaces", "   ", "answerPlaceSearchTooShort")):
        code, b = api_post("/api/location/search", {"q": sent})
        said = b.decode("utf-8", "replace")
        other = "answerPlaceSearchTooShort" if reason == "answerPlaceSearchTooLong" else "answerPlaceSearchTooLong"
        check("the city search with %s, sent to the clock: refused with its own reason (too %s)" % (label, "long" if "Long" in reason else "short"),
              code == 400 and W().has(reason, said, None) and not W().has(other, said, None), (code, said[:140]))
    code, b = api_post("/api/location/search", {"q": "x" * tb["placeSearch"]})
    check("... the longest search the clock takes is not refused for its length", code == 200, (code, b[:100]))
    if code == 200:   # let that search end before the next step (it asks the place service)
        ask = json.loads(b)["ask"]
        wait(lambda: (lambda r: r.get("ask") == ask and r.get("state") not in ("running", "waiting", None))(jget("/api/location/search-result")), 30, 0.5)
    check("... one byte more is", api_post("/api/location/search", {"q": "x" * (tb["placeSearch"] + 1)})[0] == 400)
    ui.settings()
    row_menu(pg, 1, "place-change-1")
    pg.fill("#place-q-1", "ש" * 1000)
    typed = pg.input_value("#place-q-1")
    check("the city search box in Settings: 1000 Hebrew letters pasted, the box stops at the clock's limit, on whole letters",
          whole_letters(typed) and ("ש" * 1000).startswith(typed) and tb["placeSearch"] - 2 <= len(typed.encode()) <= tb["placeSearch"], (len(typed), len(typed.encode())))
    check("... and says so", PW().has("limitToast", wait(ui.toast, 3) or "", None, PW().text("limitCharsHeb", tb["placeSearch"], tb["placeSearch"] // 2)), ui.toast())
    row_menu(pg, 1, "place-change-1")
    odd_after(clock, "city search", starts0)
    ui.goto(HOME + "/")

    # ── 2. Names with markup, quotes, an ampersand, a backslash, Hebrew, an emoji: kept as typed, shown as text ──
    n0 = starts()
    add_event(name=ODD_TITLE, hasG=True, gD=today.day, gM=today.month, gY=0, type="other")
    e = find_event(ODD_TITLE)
    check("a name with markup, both quote marks, &, a backslash, Hebrew and an emoji: stored exactly as sent", bool(e), [x["name"] for x in events() if x["name"].startswith("UIT")])
    ui.goto(HOME + "/")
    pill = pg.locator(".pill", has_text="<b>x</b>")
    check("the calendar's chip shows it as text", wait(lambda: pill.count() == 1, 10, 0.25) and ODD_TITLE in pill.inner_text(), pill.all_inner_texts())
    check("... not as markup (no bold element made of the name)", pill.count() == 1 and pill.locator("b").count() == 0 and "<b>x</b>" not in pill.inner_html(), pill.inner_html()[:200] if pill.count() else "")
    pg.fill("#search-input", "UIT <b>")
    item = pg.locator("#search-results .search-item")
    check("search finds it, shows it as text", wait(lambda: item.count() == 1, 10, 0.25) and ODD_TITLE in item.inner_text()
          and item.locator("bdi b").count() == 0 and "<b>x</b>" not in item.inner_html(), item.all_inner_texts())
    item.click()
    check("the event's dialog holds it as typed", wait(lambda: modal_open(pg) and pg.input_value("#ev-name") == ODD_TITLE, 10))
    pg.click("#modal-event button:has-text('Save')")
    check("... saved again unchanged (no quote or backslash doubled or lost)", wait(lambda: not modal_open(pg), 8) and find_event(ODD_TITLE) is not None
          and len([x for x in events() if x["name"].startswith("UIT")]) == 1, [x["name"] for x in events() if x["name"].startswith("UIT")])
    shown, seen_s = screen_shows(lambda s: ODD_TITLE in s or "UIT <b>x</b>" in s, 90)
    check("the clock's own screen shows it too (today)", shown, seen_s[-3:])
    # the Excel file: written escaped, read back whole; the page's answer box shows the names as text
    ui.settings()
    pg.click("#scope-events")
    xfile = download(pg, "button[onclick='downloadData()']")
    check("Export events with that name: a file", bool(xfile), xfile)
    if xfile:
        renamed = xlsx_edit(xfile, OUT / "files" / "odd_renamed.xlsx", lambda n, x: x.replace(">UIT &lt;b&gt;x&lt;/b&gt;", ">UIT2 &lt;b&gt;x&lt;/b&gt;"))
        said = import_file(pg, renamed)
        offered = pg.locator("#data-result button", has_text="Import events").count() == 1
        if offered:
            data_button(pg, "Import events")
        box = pg.inner_html("#data-result") if pg.is_visible("#data-result") else ""
        check("the renamed file imports; the answer box names both as text, with no markup made of them",
              offered and "<b>x</b>" not in box and "&lt;b&gt;x&lt;/b&gt;" in box and find_event("UIT2 <b>x</b> & \"q\" 'a' \\ שלום 😀") is not None, (said[:160], box[:200]))
        if offered:
            data_button(pg, "Undo this import")
            check("... undone: the first name is back, exactly", wait(lambda: find_event(ODD_TITLE) and not find_event("UIT2 <b>x</b> & \"q\" 'a' \\ שלום 😀"), 15), [x["name"] for x in events()][-3:])
        data_button(pg, "Close") if pg.locator("#data-result button", has_text="Close").count() else None
    # deleted: the recycle bin lists it as text too
    http(HOME, "/api/events/delete", form={"id": find_event(ODD_TITLE)["id"]}, raw=True)
    ui.goto(HOME + "/")
    ui.settings()
    check("the recycle bin lists the deleted event as text", wait(lambda: pg.locator("[data-bin-sel]").count() >= 1, 10, 0.25)
          and pg.evaluate("[...document.querySelectorAll('[data-bin-sel]')].some(i => i.parentElement.textContent.includes('<b>x</b>') && !i.parentElement.querySelector('b'))"), "")
    remove_test_events()
    odd_after(clock, "markup in names", n0)

    # ── 3. A settings file cut off, one with a wrong value type, one with an unknown extra key - through Import ──
    ui.goto(HOME + "/")
    ui.settings()
    pg.click("#scope-settings")
    sfile = download(pg, "button[onclick='downloadData()']")
    check("Export settings: a file to damage", bool(sfile), sfile)
    if sfile:
        sc = lim["ranges"]["scrollSpeed"]
        raw = Path(sfile).read_bytes()
        cut = OUT / "files" / "settings_cut.xlsx"
        cut.write_bytes(raw[:len(raw) * 6 // 10])
        n0 = starts()
        said = import_file(pg, str(cut))
        check("a settings file cut off in the middle (the download stopped): refused, says it is not a file from this clock, nothing changed",
              PW().has("notExported", said) and PW().has("nothingChanged", said) and pg.locator("#data-result button", has_text="Import").count() == 0, said[:200])
        data_button(pg, "Close")
        odd_after(clock, "settings file cut off", n0)
        whole_json = json.dumps({"version": status()["firmware"], "config": jget("/api/backup")["config"]}, ensure_ascii=False)
        # (the clock first asks whether the backup's clock name is free to take - a wait for its Wi-Fi scan, answered 503 with
        # Retry-After: asked again then, as the page does)
        for _ in range(16):
            code, b = http(HOME, "/api/restore", form={"body": whole_json[:len(whole_json) * 3 // 5]}, raw=True)
            if code != 503:
                break
            wait(lambda: False, 2, 0.5)
        check("the same cut off on its way to the clock (the JSON ends in the middle): refused, says why", code == 400 and W().has("answerInvalidBackupFormat", b), (code, b[:120]))
        odd_after(clock, "settings JSON cut off", n0)
        halved = odd_settings_xlsx(sfile, OUT / "files" / "settings_half_sheet.xlsx", lambda x: x[:len(x) // 2])
        said = import_file(pg, halved)
        offered = pg.locator("#data-result button", has_text="Import settings").count()
        check("the settings sheet itself cut off in the middle: nothing is imported, the box says so", offered == 0 and bool(said.strip()) and not settings_changed(c0, cfg()), (offered, said[:200]))
        data_button(pg, "Cancel") if pg.locator("#data-result button", has_text="Cancel").count() else data_button(pg, "Close")
        odd_after(clock, "settings sheet cut off", n0)
        # a number typed as text where the file says "number": the page names the row
        words = odd_settings_xlsx(sfile, OUT / "files" / "settings_number_word.xlsx", lambda x: odd_setting_cell(x, "scrollSpeed", "fast"))
        said = import_file(pg, words)
        row = odd_row(next(v for v in xlsx_sheets(words).values() if "projectName" in v), "scrollSpeed")[0]
        check("a number cell holding a word (the kind says number): refused, row and setting named, Import settings not offered",
              "scrollSpeed" in said and ("row %d" % row) in said.lower() and pg.locator("#data-result button", has_text="Import settings").count() == 0, (row, said[:240]))
        data_button(pg, "Cancel")
        check("... nothing changed", not settings_changed(c0, cfg()))
        odd_after(clock, "a word in a number cell", n0)
        # a setting whose kind says text, holding a word where the clock keeps a number: taken in (restart), the clock stays valid
        for label, fn, expect_keys in (
                ("a number setting saved as text (kind text, value a word)", lambda x: odd_setting_cell(x, "scrollSpeed", "fast", "text"), {"scrollSpeed"}),
                ("an unknown extra setting row", lambda x: x.replace("</sheetData>", '<row r="9999"><c r="A9999" t="inlineStr"><is><t xml:space="preserve">uitUnknownSetting</t></is></c>'
                                                                  '<c r="B9999" t="inlineStr"><is><t xml:space="preserve">hello</t></is></c><c r="C9999" t="inlineStr"><is><t xml:space="preserve">text</t></is></c></row></sheetData>'), set())):
            variant = odd_settings_xlsx(sfile, OUT / "files" / "settings_variant.xlsx", fn)
            said = import_file(pg, variant)
            offered = pg.locator("#data-result button", has_text="Import settings").count() == 1
            n0 = starts()
            if not offered:
                check("%s: refused with a reason (nothing offered), nothing changed, no restart" % label,
                      bool(said.strip()) and not settings_changed(c0, cfg()) and stays(lambda: starts() == n0, 3, 0.5), said[:200])
                data_button(pg, "Cancel")
                odd_after(clock, label, n0)
                continue
            if expect_keys:   # a word in a number's place: the clock refuses the restore and names the setting (it was taken as the default, unsaid, until 2026-12-20)
                data_button(pg, "Import settings")
                box = lambda: pg.inner_text("#data-result") if pg.is_visible("#data-result") else ""
                wait(lambda: W().has("answerRestoreRefusedWrongKindOfValue", box(), None), 30, 0.25)   # (first the clock's name is checked: "Making sure this name is available...")
                said = box()
                check("%s: the clock refuses it, says the kind of value that was expected and names the setting, nothing changed, no restart" % label,
                      W().has("answerRestoreRefusedWrongKindOfValue", said, None) and W().has("answerSettingWrongKindOfValue", said, "scrollSpeed", None, None)
                      and not settings_changed(c0, cfg()) and stays(lambda: starts() == n0, 3, 0.5), said[:240])
                data_button(pg, "Close")
                odd_after(clock, label, n0)
                continue
            data_button(pg, "Import settings")
            restarted = follow_restart(starts, up, n0, "odd_input: %s" % label, log)
            check("%s: taken in, the clock restarts as for any settings import" % label, restarted)
            check("... and the page reloads by itself", wait(lambda: pg.evaluate("performance.now() < 60000 && !!document.getElementById('view-calendar')"), 90, 1))
            must(synced, 90, 1, "odd_input: the clock synced after %s" % label)
            c1 = cfg()
            moved = {k for k, _, _ in settings_changed(c0, c1)}
            check("... every setting valid afterwards (scroll speed a number inside %s), only what the file changed differs" % (sc,),
                  isinstance(c1.get("scrollSpeed"), int) and sc[0] <= c1["scrollSpeed"] <= sc[1] and moved <= expect_keys | {"textNotes"}, (c1.get("scrollSpeed"), moved))
            check("... the unknown setting is not shown as a setting of the clock", "uitUnknownSetting" not in c1, [k for k in c1 if k.startswith("uit")])
            odd_after(clock, label, starts0, restart_ok=True)
            api_post("/api/config", {"scrollSpeed": c0["scrollSpeed"]})
            ui.goto(HOME + "/")
            ui.settings()

    # the same sent to the clock as a script would: a restore holding a value of the wrong kind (a word for a number, text for true/false,
    # a number for text) is refused whole, each such setting named; a right one (the clock's own backup) is not
    n0 = starts()
    own = jget("/api/backup")["config"]
    for label, key, value, want in (("a word for a number", "scrollSpeed", "fast", ("scrollSpeed", "answerValueKindNumber", "answerValueKindText")),
                                    ("text for true/false", "use24Hour", "yes", ("use24Hour", "answerValueKindTrueOrFalse", "answerValueKindText")),
                                    ("a number for text", "language", 5, ("language", "answerValueKindText", "answerValueKindNumber"))):
        code, b = api_post("/api/restore", {"version": status()["firmware"], "config": dict(own, **{key: value})})
        said = b.decode("utf-8", "replace")
        check("a restored settings file with %s in '%s': refused, the kinds said" % (label, key),
              code == 400 and W().has("answerRestoreRefusedWrongKindOfValue", said, None)
              and W().has("answerSettingWrongKindOfValue", said, want[0], W().text(want[1]), W().text(want[2]))
              and not settings_changed(c0, cfg()), (code, said[:200]))
        odd_after(clock, "restore, " + label, n0)
    code, b = api_post("/api/restore", {"version": status()["firmware"], "config": dict(own, scrollSpeed="fast", use24Hour=7)})
    said = b.decode("utf-8", "replace")
    check("... two wrong kinds: both are said at once", code == 400 and "scrollSpeed" in said and "use24Hour" in said, (code, said[:200]))
    odd_after(clock, "restore, two wrong kinds", n0)

    # ── 4. An Excel events file with something wrong in it - through Import ──
    ui.goto(HOME + "/")
    add_event(name="UIT Odd A", hasG=True, gD=14, gM=3, gY=1990, type="birthday")
    add_event(name="UIT Odd B", hasJ=True, jD=7, jMonth="אב", jYNum=5740, jY="תש״מ", type="yahrzeit")
    ui.settings()
    pg.click("#scope-events")
    efile = download(pg, "button[onclick='downloadData()']")
    check("Export events: a file to damage", bool(efile), efile)
    if efile:
        snap = lambda: sorted(ev_key(e) for e in events())
        before = snap()
        sheet = next(v for v in xlsx_sheets(efile).values() if "UIT Odd A" in v)
        row_a, row_b = odd_row(sheet, "UIT Odd A")[0], odd_row(sheet, "UIT Odd B")[0]

        def refused_file(label, path, want_rows):
            n0 = starts()
            ids = [e["id"] for e in events()]   # (an import that was taken gives every event a new id)
            said = import_file(pg, path)
            check("%s: nothing can be imported, every problem said with its row (%s)" % (label, ", ".join("row %d" % r for r in want_rows)),
                  pg.locator("#data-result button", has_text="Import events").count() == 0 and all(("Row %d" % r) in said for r in want_rows), said[:400])
            data_button(pg, "Cancel")
            check("... the events before and after are as they were", snap() == before and [e["id"] for e in events()] == ids)
            odd_after(clock, label, n0)
            return said

        def accepted_file(label, path):
            n0 = starts()
            said = import_file(pg, path)
            offered = pg.locator("#data-result button", has_text="Import events").count() == 1
            check("%s: taken (the page offers the import)" % label, offered, said[:300])
            if offered:
                data_button(pg, "Import events")
                check("... the events after the import are the same as before", wait(lambda: snap() == before, 15, 0.5), len(events()))
                data_button(pg, "Close") if pg.locator("#data-result button", has_text="Close").count() else None
            else:
                data_button(pg, "Cancel")
            odd_after(clock, label, n0)

        # a missing column (the Gregorian month): the rows with a Gregorian date are named
        no_month = odd_events_xlsx(efile, OUT / "files" / "odd_no_month.xlsx", lambda x: re.sub(r'<c r="C\d+"[^>]*?(?:/>|>.*?</c>)', "", x, flags=re.S))
        refused_file("Excel with the Gregorian month column missing", no_month, [row_a])
        # an extra column nobody asked for
        extra_col = odd_events_xlsx(efile, OUT / "files" / "odd_extra_col.xlsx", lambda x: re.sub(
            r'(<row r="(\d+)"[^>]*>.*?)</row>', lambda m: m.group(1) + '<c r="Z%s" t="inlineStr"><is><t>%s</t></is></c></row>' % (m.group(2), "Remarks" if m.group(2) == "1" else "a note"), x, flags=re.S))
        accepted_file("Excel with an unknown extra column", extra_col)

        # blank rows between the events: the rows renumbered, an empty row in every gap
        def blank_rows(x):
            def spread(m):
                r = int(m.group(1))
                if r < 3:   # the heading and the first event stay where they are
                    return m.group(0)
                body = re.sub(r'(<c r="[A-Z]+)%d"' % r, lambda c: c.group(1) + '%d"' % (2 * r - 2), m.group(3))
                return '<row r="%d"></row><row r="%d"%s>%s</row>' % (2 * r - 3, 2 * r - 2, m.group(2), body)
            return re.sub(r'<row r="(\d+)"([^>]*)>(.*?)</row>', spread, x, flags=re.S)
        accepted_file("Excel with a blank row between the events", odd_events_xlsx(efile, OUT / "files" / "odd_blank_rows.xlsx", blank_rows))

        # a cell of 1000 letters (the name), and one in the type column, in two rows at once: both named
        def long_cells(x):
            x = x.replace(">UIT Odd A<", ">UIT Odd A" + "x" * 1000 + "<", 1)
            return re.sub(r'(<row r="%d"[^>]*>.*?<c r="B%d"[^>]*><is><t>)[^<]*' % (row_b, row_b), lambda m: m.group(1) + "yahrzeit" * 125, x, count=1, flags=re.S)
        said = refused_file("Excel with a name of 1000 letters (one row) and 1000 letters in the type column (another)",
                            odd_events_xlsx(efile, OUT / "files" / "odd_long_cells.xlsx", long_cells), [row_a, row_b])
        check("... the too-long name is said to be too long, the type cell is said not to be a type", PW().has("cellTooLong", said) and PW().has("notOneOf", said), said[:300])

        # dates typed as text: the day a word, and a whole date in the month cell
        def day_word(x):
            r, rowx = odd_row(x, "UIT Odd A")
            return x.replace(rowx, re.sub(r'<c r="D%d"[^>]*>.*?</c>' % r, '<c r="D%d" t="inlineStr"><is><t>fourteenth</t></is></c>' % r, rowx, count=1, flags=re.S))

        def date_in_month_cell(x):
            r, rowx = odd_row(x, "UIT Odd A")
            return x.replace(rowx, re.sub(r'<c r="C%d"[^>]*>.*?</c>' % r, '<c r="C%d" t="inlineStr"><is><t>14/03/1990</t></is></c>' % r, rowx, count=1, flags=re.S))
        refused_file("Excel with the Gregorian day typed as a word", odd_events_xlsx(efile, OUT / "files" / "odd_day_word.xlsx", day_word), [row_a])
        refused_file("Excel with a whole date typed as text in the month cell", odd_events_xlsx(efile, OUT / "files" / "odd_date_text.xlsx", date_in_month_cell), [row_a])
    remove_test_events()


# ── the pages at a phone's size (2026-12-20) ──────────────────────────────────
# One browser engine (Chrome and Edge both are Chromium; no other browser is installed for this): a phone-sized window,
# touch, a mobile user agent, on the same clock. Judged in the page itself: sideways scrolling, a control outside the
# window or under another element, a button's text cut off or running over its edge.
PHONE_VIEWPORT = {"width": 390, "height": 844}
PHONE_AGENT = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36")
PHONE_SCAN_JS = r"""(scope) => {
  const root = scope ? document.querySelector(scope) : document.body;
  const vw = document.documentElement.clientWidth;
  const out = {vw, scrollW: document.documentElement.scrollWidth, n: 0, hidden: 0, outside: [], covered: [], cut: [], spill: [], small: [], keys: [], offenders: []};
  if (!root) { out.missing = true; return out; }
  const SEL = 'button, a[href], select, textarea, input:not([type=hidden]), [onclick], summary, [role=button]';
  const visible = e => { for (let p = e; p && p.nodeType === 1; p = p.parentElement) { const c = getComputedStyle(p);
      if (c.display === 'none' || c.visibility === 'hidden') return false; }
    const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const scroller = e => { for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) { const o = getComputedStyle(p).overflowX;
      if ((o === 'auto' || o === 'scroll') && p.scrollWidth > p.clientWidth + 1) return true; } return false; };
  const target = e => (e.type === 'checkbox' || e.type === 'radio') ? ((e.parentElement && e.parentElement.querySelector('.sl')) || e.nextElementSibling || e) : e;
  const name = e => e.id ? '#' + e.id : ((e.getAttribute('onclick') || '').slice(0, 40) || (e.tagName.toLowerCase() + ':' + String(e.getAttribute('aria-label') || e.title || e.textContent || e.placeholder || e.className).trim().replace(/\s+/g, ' ').slice(0, 30)));
  const describe = e => e ? (e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\s+/).join('.') : '')) : 'nothing';
  const done = new Set();
  for (const e of root.querySelectorAll(SEL)) {
    const t = target(e);
    if (done.has(t)) continue;
    done.add(t);
    if (!visible(t) || getComputedStyle(t).pointerEvents === 'none') { out.hidden++; continue; }
    const key = name(e);
    out.n++; out.keys.push(key + (t.closest('.wide-only') ? ' [wide-only]' : ''));
    let r = t.getBoundingClientRect();
    const chip = t.classList.contains('pill');   // (a calendar chip: judged by its own check in the test - it sits in a row that clips it)
    if ((r.left < -1 || r.right > vw + 1) && !scroller(t) && !chip) out.outside.push([key, Math.round(r.left), Math.round(r.right)]);
    if (r.width < 24 || r.height < 24) out.small.push([key, Math.round(r.width), Math.round(r.height)]);
    t.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
    r = t.getBoundingClientRect();
    const first = [...t.getClientRects()].find(x => x.width > 0 && x.height > 0) || r;   // (a link wrapped over two lines: its first line)
    const cx = Math.min(Math.max(first.left + first.width / 2, 1), vw - 1), cy = Math.min(Math.max(first.top + first.height / 2, 1), innerHeight - 1);
    const top = document.elementFromPoint(cx, cy), lab = t.closest('label');
    if (!chip && (!top || !(t.contains(top) || (lab && lab.contains(top))))) out.covered.push([key, describe(top)]);
    if (t.matches('button, .mbtn, .rail-item, .icobtn, .arrow, a.mbtn')) {
      const c = getComputedStyle(t);
      if (((c.overflowX !== 'visible' || c.textOverflow === 'ellipsis') && t.scrollWidth > t.clientWidth + 1) || (c.overflowY !== 'visible' && t.scrollHeight > t.clientHeight + 3)) out.cut.push([key, t.scrollWidth, t.clientWidth, t.scrollHeight, t.clientHeight]);
      const rg = document.createRange(); rg.selectNodeContents(t); const tr = rg.getBoundingClientRect();
      if (tr.width && (tr.right > r.right + 1 || tr.left < r.left - 1)) out.spill.push([key, Math.round(tr.left - r.left), Math.round(tr.right - r.right)]);
    }
  }
  for (const e of root.querySelectorAll('*')) {
    if (!visible(e) || scroller(e) || getComputedStyle(e).position === 'fixed') continue;
    const r = e.getBoundingClientRect();
    if (r.right > vw + 1 && e.children.length === 0) out.offenders.push([describe(e), Math.round(r.right)]);
  }
  out.offenders = out.offenders.slice(0, 8);
  window.scrollTo(0, 0);
  return out;
}"""


def phone_check(mp, label, scope=None, menu_open=False):
    """One state of a page, looked at in the phone-sized window: no sideways scrolling, nothing outside the window, no control
    under another element, no button text cut off or running over its edge. Targets under 24 px (WCAG 2.2's smallest) are
    listed, not failed. Returns the scan."""
    r = mp.evaluate(PHONE_SCAN_JS, scope)
    if r.get("missing"):
        check("phone, %s: the part of the page is there (%s)" % (label, scope), False)
        return r
    # (a row's open menu rightly lies over the next rows' ⋯ buttons)
    covered = [c for c in r["covered"] if not (menu_open and c[0] == "toggleRowMenu(this)")]
    failed0 = sum(1 for x in results if not x[2])
    check("phone, %s: no sideways scrolling (page %d px wide in a %d px window; %d controls looked at)" % (label, r["scrollW"], r["vw"], r["n"]),
          r["scrollW"] <= r["vw"] + 1 and r["n"] > 0, r["offenders"])
    check("phone, %s: every control inside the window" % label, not r["outside"], r["outside"][:6])
    check("phone, %s: no control under another element (by hit test at its middle)" % label, not covered, covered[:6])
    check("phone, %s: no button text cut off or running over its edge" % label, not r["cut"] and not r["spill"], (r["cut"][:4], r["spill"][:4]))
    if sum(1 for x in results if not x[2]) > failed0:   # what the phone showed, to look at
        try:
            mp.screenshot(path=str(OUT / ("phone_%s.png" % re.sub(r"\W+", "_", label)[:60])), timeout=5000)
        except Exception:
            pass
    if r["small"]:
        log("   phone, %s: %d of %d controls under 24 px: %s" % (label, len(r["small"]), r["n"], json.dumps(r["small"][:8], ensure_ascii=False)))
    return r


def phone_trial(mp, label, selectors):
    """Playwright's own actionability on the main controls: visible, stable, enabled and not covered (a click that is only tried)."""
    for sel in selectors:
        try:
            mp.locator(sel).first.click(trial=True)
            check("phone, %s: %s can be pressed (visible, enabled, nothing over it)" % (label, sel), True)
        except Exception as e:
            check("phone, %s: %s can be pressed (visible, enabled, nothing over it)" % (label, sel), False, str(e).splitlines()[0][:160] + " | " + " / ".join(str(e).splitlines()[1:6])[:200])


def phone_tap(mp, selector):
    """A touch on a control, as a person's finger: the page settled before and after."""
    page_settled(mp)
    mp.locator(selector).first.tap()
    page_settled(mp)


@section
def phone(ui, clock):
    """The pages in a phone-sized window (390x844, touch, mobile browser): calendar (Greg / Heb, search, long and Hebrew names), the event dialog, Settings, the Wi-Fi rows and a place's fields, the restore page, the setup page - no sideways scrolling, nothing covered or cut off."""
    today = clear_of_midnight()
    st = status()
    lim = jget("/api/limits")
    tb = lim["textBytes"]
    remove_test_events()

    def fit(text):   # the text, cut to what the clock keeps in a name (whole letters)
        while len(text.encode("utf-8")) > tb["name"]:
            text = text[:-1]
        return text
    other_days = [d for d in (5, 6, 10, 11) if d != today.day][:2]   # two more days of this month, for the longest names
    for nm in ("UIT כהן לוי שפירא", "UIT Phone mixed (123) שלום"):   # an ordinary day: two names as the family has them
        add_event(name=nm, hasG=True, gD=today.day, gM=today.month, gY=0, type="other")
    add_event(name=fit("UIT Phone " + "ordinary words " * 12), hasG=True, gD=other_days[0], gM=today.month, gY=0, type="other")   # as long as the clock keeps
    add_event(name=fit("UITPhoneLong" + "W" * 200), hasG=True, gD=other_days[1], gM=today.month, gY=0, type="other")   # ... and without a space
    add_event(name="UIT Phone Hebrew day", hasJ=True, jD=int(st["todayHDay"]), jMonth=st["todayHMonth"], jYNum=0, type="other")
    ctx = ui.browser.new_context(viewport=PHONE_VIEWPORT, device_scale_factor=3, is_mobile=True, has_touch=True, user_agent=PHONE_AGENT, accept_downloads=True)
    try:
        for js in (ACTIVITY_JS, DIALOG_TIMING_JS):
            ctx.add_init_script(js)
        ctx.set_default_timeout(ACTION_MS)
        ctx.set_default_navigation_timeout(30000)
        mp = ctx.new_page()
        ui._hook(mp)
        mp.goto(HOME + "/", wait_until="load")
        ready(mp)
        check("phone: the page asks for a phone (a mobile window, touch, narrower than the page's breakpoint)",
              mp.evaluate("matchMedia('(max-width:760px)').matches && ('ontouchstart' in window) && /Mobile/.test(navigator.userAgent)"))
        shape = {}
        # ── Calendar ──
        wait(lambda: mp.locator(".pill").count() >= 5, 15, 0.25)
        r = phone_check(mp, "calendar", "#view-calendar")
        shape["calendar"] = r["keys"]
        phone_trial(mp, "calendar", ["button.rail-item[data-view=calendar]", "button.rail-item[data-view=settings]", "button.fab", "#search-input", "button.arrow",
                                     "#month-select", "button.icobtn", "#btn-view-g", "#btn-view-h", ".pill >> nth=0", ".dayrow >> nth=3"])
        # the page's end: the last day's row can be scrolled clear of the bottom bar
        low = mp.evaluate("""() => { window.scrollTo(0, document.documentElement.scrollHeight); const rows = [...document.querySelectorAll('.dayrow')];
            const last = rows[rows.length - 1].getBoundingClientRect(), rail = document.getElementById('rail').getBoundingClientRect();
            const gap = rail.top - last.bottom; window.scrollTo(0, 0); return [Math.round(last.bottom), Math.round(rail.top), Math.round(gap)]; }""")
        check("phone, calendar: scrolled to the end, the last day's row stands clear of the bottom bar", low[2] >= -1, low)
        clipped = lambda text: mp.evaluate("""(text) => [...document.querySelectorAll('.pill')].filter(p => p.textContent.includes(text)).map(p => {
            const row = p.closest('.pill-row').getBoundingClientRect(), b = p.getBoundingClientRect();
            return [Math.round(b.right), Math.round(row.right), p.scrollWidth > p.clientWidth + 1]; })""", text)
        failed_chips = sum(1 for x in results if not x[2])
        two = clipped("UIT Phone mixed") + clipped("UIT כהן")
        check("phone, calendar: a day with two ordinary events (as the family has) shows both chips whole", len(two) == 2 and all(c[0] <= c[1] + 1 for c in two), two)
        for what, text in (("as long as the clock keeps (with spaces)", "UIT Phone ordinary"), ("as long as the clock keeps, without a space", "UITPhoneLong")):
            got = clipped(text)
            check("phone, calendar: a name %s: its chip ends inside its row (shrunk with an ellipsis, or wrapped), not run on past the window's edge" % what,
                  len(got) == 1 and got[0][0] <= got[0][1] + 1, got)
        if sum(1 for x in results if not x[2]) > failed_chips:   # what the phone showed, to look at
            mp.locator(".pill", has_text="UIT Phone ordinary").first.scroll_into_view_if_needed()
            mp.screenshot(path=str(OUT / "phone_calendar_chips.png"), timeout=5000)
        # Hebrew view: the days in letters
        phone_tap(mp, "#btn-view-h")
        wait(lambda: mp.locator(".daylbl").first.inner_text() == "א׳", 10, 0.25)
        phone_check(mp, "calendar, Hebrew view (days in letters)", "#view-calendar")
        check("phone, calendar: the Hebrew view's day rows read right to left as letters", mp.locator(".daylbl").first.inner_text() == "א׳", mp.locator(".daylbl").first.inner_text())
        phone_tap(mp, "#btn-view-g")
        # search
        mp.fill("#search-input", "UIT")
        wait(lambda: mp.locator("#search-results .search-item").count() >= 4, 10, 0.25)
        phone_check(mp, "search results", "#search-results")
        sr = mp.evaluate("[document.documentElement.scrollWidth, document.getElementById('search-results').getBoundingClientRect().right]")
        check("phone, search results: the list ends inside the window", sr[1] <= 391 and sr[0] <= 391, sr)
        mp.fill("#search-input", "")
        # ── The event dialog ──
        phone_tap(mp, "button.fab")
        opened(mp)
        r = phone_check(mp, "event dialog (new)", "#modal-event")
        mp.fill("#ev-name", "UIT Phone typed שלום עולם")
        mp.fill("#ev-j-d", "טו")
        mp.select_option("#ev-j-m", "ניסן")
        mp.fill("#ev-j-y", "תשנ")
        mp.click("#ev-name")
        page_settled(mp)
        r = phone_check(mp, "event dialog with Hebrew in the name and the Hebrew date", "#modal-event")
        phone_trial(mp, "event dialog", ["#ev-name", "#ev-g-d", "#ev-j-d", "#ev-j-m", "#modal-event button:has-text('Save')", "#modal-event button:has-text('Cancel')", "#modal-event .close-x"])
        mp.locator("#modal-event button", has_text="Cancel").click()
        check("phone, event dialog: Cancel closes it", wait(lambda: not modal_open(mp), 8))
        mp.locator(".pill", has_text="UITPhoneLong").first.click()
        opened(mp)
        phone_check(mp, "event dialog of the long name", "#modal-event")
        mp.click("#modal-event .close-x")
        check("phone, event dialog: ✕ closes it", wait(lambda: not modal_open(mp), 8))
        # ── Settings ──
        phone_tap(mp, "button.rail-item[data-view=settings]")
        wait(lambda: mp.is_visible("#view-settings"), 10, 0.2)
        r = phone_check(mp, "settings", "#view-settings")
        shape["settings"] = r["keys"]
        phone_trial(mp, "settings", ["#settings-search", "#cfg-name", "button:has-text('Save Wi-Fi')", "#scope-events", "#scope-settings", "#scope-both",
                                     "button[onclick='downloadData()']", "button[onclick=\"el('data-upload-input').click()\"]", "button[onclick='confirmForget()']",
                                     "button[onclick='factoryReset()']", "#wifi-networks .rowmenu-btn"])
        # ── The Wi-Fi rows: the menu, a network's fields, a place's fields ──
        mp.locator("#wifi-networks .rowmenu-btn").first.click()
        wait(lambda: mp.locator("#wifi-networks .rowmenu").first.is_visible(), 5, 0.2)
        r = phone_check(mp, "Wi-Fi rows, a row's menu open", "#wifi-networks", menu_open=True)
        mr = mp.evaluate("(() => { const m = [...document.querySelectorAll('#wifi-networks .rowmenu')].find(x => x.offsetParent); if (!m) return null; const b = m.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.right), innerWidth]; })()")
        check("phone, Wi-Fi rows: the row's menu lies inside the window", mr is not None and mr[0] >= 0 and mr[1] <= mr[2], mr)
        mp.click("#cfg-wifi-change-1")
        page_settled(mp)
        phone_check(mp, "Wi-Fi rows, network 1's fields open", "#wifi-networks")
        mp.locator("#wifi-networks .rowmenu-btn").first.click()
        mp.click("#place-change-1")
        page_settled(mp)
        phone_check(mp, "Wi-Fi rows, a place's fields open", "#wifi-networks")
        phone_trial(mp, "place fields", ["#place-q-1", "#place-edit-1 button:has-text('Search')"])
        # ── The restore page (the same page the clock's setup page links to) ──
        mp.goto(HOME + "/restore", wait_until="load")
        ready(mp)
        r = phone_check(mp, "the restore page", "#restore-view")
        # ── The setup page, as the firmware has it (the clock only serves it while it has no Wi-Fi - set up here from the firmware's own text) ──
        src = (ROOT / "src" / "WiFiManager.cpp").read_text(encoding="utf-8")
        html = src.split('R"rawliteral(', 1)[1].split(')rawliteral"', 1)[0]
        # the tokens the clock fills when it serves the page: the hints are its own texts, as it escapes them (an attribute's value)
        import html as html_lib
        for k, v in (("<<PROJECT_NAME>>", "Jewish Clock"), ("<<SSID_MAX>>", "32"), ("<<PASS_MAX>>", "64"), ("<<MAIL_MAX>>", "80"),
                     ("<<PASS_HINT>>", html_lib.escape(W().text("answerSetupPagePasswordLabelNoneForOpenNetwork"), quote=True)),
                     ("<<MAIL_HINT>>", html_lib.escape(W().text("answerSetupPageEmailForUpdateNoticesLabel"), quote=True))):
            html = html.replace(k, v)
        check("phone, the setup page: every <<token>> of the page is one this test fills (a new one would show as written)", "<<" not in html, re.findall(r"<<\w+>>", html))
        mp.set_content(html)
        mp.evaluate("""() => { const l = document.getElementById('ssidList');
          for (const [n, r] of [['Home network', -45], ['A very long network name with spaces in it - second floor', -61], ['x'.repeat(32), -70], ['שם רשת בעברית', -75], ['Guest', -80], ['Neighbour 5G', -85]]) {
            const o = document.createElement('option'); o.value = n; o.textContent = n + ' (' + r + ' dBm locked)'; l.append(o); } }""")
        r = phone_check(mp, "the setup page", None)
        holders = mp.evaluate("[...document.querySelectorAll('input')].map(i => i.placeholder)")
        check("phone, the setup page: the boxes' hints are words (none is left as the name of a text in the program)", not any("::" in h for h in holders), holders)
        check("phone, the setup page: the password and email boxes hint with the clock's own texts",
              holders[1:3] == [W().text("answerSetupPagePasswordLabelNoneForOpenNetwork"), W().text("answerSetupPageEmailForUpdateNoticesLabel")], holders)
        check("phone, the setup page: the password box and Show lie side by side inside the window",
              mp.evaluate("(() => { const a = document.getElementById('passwordInput').getBoundingClientRect(), b = document.getElementById('togglePassword').getBoundingClientRect(); return b.right <= innerWidth && a.right <= b.left + 1; })()"))
        # ── what the desktop page shows, the phone page shows too (apart from what the page marks wide-only) ──
        pg = ui.page
        for view, opener in (("calendar", ui.calendar), ("settings", ui.settings)):
            ui.goto(HOME + "/")
            opener()
            page_settled(pg)
            d = pg.evaluate(PHONE_SCAN_JS, "#view-" + view)
            gone = sorted(set(k for k in d["keys"] if "[wide-only]" not in k) - set(k.replace(" [wide-only]", "") for k in shape[view]))
            log("   phone, %s: %d controls on the desktop page, %d on the phone page; on the desktop only: %s" % (view, len(d["keys"]), len(shape[view]), json.dumps(gone[:12], ensure_ascii=False)))
            check("phone, %s: every control the desktop page shows is also on the phone page (%d of them)" % (view, len(d["keys"])), not gone, gone[:10])
    finally:
        try:
            ctx.close()
        except Exception:
            pass
        remove_test_events()
        ui.goto(HOME + "/")


#SECTIONS_HERE


# ── main ──────────────────────────────────────────────────────────────────────
def report_coverage():
    seen = {k: v for k, v in SEEN.items() if k not in KNOWN_UNTESTABLE}
    unc = sorted(k for k in seen if k not in USED)
    log("COVERAGE: %d controls seen, %d used, %d uncovered, %d known untestable"
        % (len(seen), len(seen) - len(unc), len(unc), len(KNOWN_UNTESTABLE)))
    for k in unc:
        log("  UNCOVERED %-70s (%s %s)" % (k, seen[k]["where"], seen[k]["text"]))
    (OUT / "coverage.json").write_text(json.dumps({"seen": SEEN, "used": USED, "uncovered": unc}, ensure_ascii=False, indent=1), encoding="utf-8")
    return unc


LANE_PORTS = 1000   # --jobs: lane k's clock on the ui ports + k * this (9060.., clear of family 8070 / dev 8081)


def run_side_by_side(only, jobs, base_off, args):
    """The sections shared out over `jobs` lanes - each its own process, clock, browser and
    ports - by the last run's section times (longest first, to the lane with least so far);
    each lane keeps the sections' usual order (setup_and_restore, with its factory reset,
    stays last in its lane). Coverage: every lane's seen/used merged, judged once (2026-11-11)."""
    import re
    # Each section's newest time over the last 30 runs (2026-12-04: the newest run alone - a run of two sections
    # left every other one at the 60 s guess, and one lane took 1430 s of a pass whose lanes were meant ~690 each;
    # resilience.py last_durations() does the same per drill)
    took = {}
    for d in sorted(OUT.parent.glob("*/sections.json"), reverse=True)[:30]:
        try:
            for name, s in json.loads(d.read_text(encoding="utf-8")).items():
                took.setdefault(name, s)
        except ValueError:
            pass
    # Which sections share a lane and their order in it: at random each run (its seed, 2026-11-20) -
    # every section starts on the clock as it was (put_back), so any neighbour must do; still
    # balanced (longest first, +-40 %, to the lane with least so far)
    rnd = test_random("web-ui lanes")
    lanes = [[] for _ in range(jobs)]
    load = [0] * jobs
    for name in sorted(only, key=lambda n: -took.get(n, 60) * rnd.uniform(0.6, 1.4)):
        k = load.index(min(load))
        lanes[k].append(name)
        load[k] += took.get(name, 60)
    procs = []
    for k, lane in enumerate(l for l in lanes if l):
        rnd.shuffle(lane)
        lane.sort(key=lambda n: n in LAST_IN_LANE)   # stable: the factory reset still last
        d = OUT / ("lane%d" % k)
        d.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, str(Path(__file__).resolve()), "--only", ",".join(lane), "--port-offset", str(base_off + LANE_PORTS * k),
               "--out", str(d), "--lane", "--from", FROM[0]] + (["--package", PACKAGE[0]] if PACKAGE[0] else []) \
            + [a for a in args if a in ("--show",)] \
            + (["--js-coverage", args[args.index("--js-coverage") + 1]] if "--js-coverage" in args else [])
        if procs:   # the lane before: its browser up (LANE_BROWSER_UP), or it ended
            _k, prev_d, prev_p = procs[-1]
            if not wait(lambda: (prev_d / LANE_BROWSER_UP).exists() or prev_p.poll() is not None, LANE_START_WAIT_S, 0.2):
                log("lane %d: lane %d's browser not up within %d s - starting anyway" % (k, _k, LANE_START_WAIT_S))
        (d / LANE_BROWSER_UP).unlink(missing_ok=True)
        log("lane %d (~%d s last time): %s" % (k, sum(took.get(n, 60) for n in lane), ", ".join(lane)))
        procs.append((k, d, subprocess.Popen(cmd, stdout=open(d / "out.txt", "wb"), stderr=subprocess.STDOUT)))
    sections = {}
    for k, d, p in procs:
        p.wait()
        text = (d / "summary.txt").read_text(encoding="utf-8") if (d / "summary.txt").exists() else ""
        with open(OUT / "summary.txt", "a", encoding="utf-8") as f:
            f.write("== lane %d ==\n%s" % (k, text))
        print(text, end="", flush=True)
        failed_here = 0
        for line in text.splitlines():
            m = re.match(r"\d\d:\d\d:\d\d (PASS|FAIL) \[([^\]]+)\] (.*)", line)
            if m:
                results.append((m.group(2), m.group(3), m.group(1) == "PASS", ""))
                failed_here += m.group(1) == "FAIL"
        if not re.search(r"RESULT: \d+ checks", text):
            results.append(("lane%d" % k, "lane ran to the end (exit %s, see %s)" % (p.returncode, d / "out.txt"), False, ""))
        elif p.returncode and not failed_here:   # 2026-11-28 sweep: a lane failing after its RESULT line counted as passed
            results.append(("lane%d" % k, "lane ended well (exit %s, see %s)" % (p.returncode, d / "out.txt"), False, ""))
        lj = d / "lane.json"
        if lj.exists():
            j = json.loads(lj.read_text(encoding="utf-8"))
            for kk, v in j["seen"].items():
                SEEN.setdefault(kk, v)
            for kk, v in j["used"].items():
                USED[kk] = USED.get(kk, 0) + v
            sections.update(j["sections"])
            WAITS.extend(j.get("waits", []))
            SLOW.extend(j.get("slow", []))
    (OUT / "sections.json").write_text(json.dumps(sections, indent=1), encoding="utf-8")
    CURRENT[0] = "coverage"
    report_waits(WAITS)
    whole = sorted(only) == sorted(f.__name__ for f in SECTIONS)
    unc = report_coverage() if whole else []
    failed = [r for r in results if not r[2]]
    log("RESULT: %d checks, %d failed%s" % (len(results), len(failed), ", %d uncovered" % len(unc) if whole else ""))
    for r in failed:
        log("  FAILED [%s] %s" % (r[0], r[1][:200]))
    sys.exit(1 if failed or unc else 0)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ensure_relay()   # the test clocks' own time server (run alone; under run_all_tests: its)
    args = sys.argv[1:]
    names = [f.__name__ for f in SECTIONS]
    if "--list" in args:
        import inspect
        for f in SECTIONS:
            print("%-20s %s" % (f.__name__, (f.__doc__ or "").strip().split("\n")[0]))
            parts = re.findall(r'@P\.part\("(\w+)"', inspect.getsource(f))
            if parts:
                print("%-20s parts: %s" % ("", " ".join(parts)))
        return
    only = names
    if "--only" in args:   # SECTION or SECTION.PART, comma-separated
        only = []
        for item in args[args.index("--only") + 1].split(","):
            sec, _, part = item.partition(".")
            if sec not in names:
                sys.exit("no section %s (--list)" % sec)
            only.append(sec)
            if part:
                ONLY_PARTS.setdefault(sec, []).append(part)
    if "--port-offset" in args:   # beside another run of the tests (run_all_tests.py --port-offset)
        global PORT_HOME, PORT_AP, PORT_CTL, HOME, AP, CTL
        off = int(args[args.index("--port-offset") + 1])
        PORT_OFF[0] = off
        PORT_HOME, PORT_AP, PORT_CTL = ports("web_ui", off)
        HOME, AP, CTL = ("http://127.0.0.1:%d" % p for p in (PORT_HOME, PORT_AP, PORT_CTL))
    if "--from" in args:   # the family's version (from_family; default sim/family_version.txt)
        FROM[0] = args[args.index("--from") + 1]
    if "--package" in args:
        PACKAGE[0] = args[args.index("--package") + 1]
    REAL_FEED[0] = "--real-feed" in args   # family_night on GitHub itself (never in a test run: by hand, after a release)
    global OUT
    if "--out" in args:   # one lane of a --jobs run
        OUT = Path(args[args.index("--out") + 1])
    OUT.mkdir(parents=True, exist_ok=True)
    jobs = int(args[args.index("--jobs") + 1]) if "--jobs" in args else 1
    if jobs > 1 and len(only) > 1 and not ONLY_PARTS:
        run_side_by_side(only, jobs, int(args[args.index("--port-offset") + 1]) if "--port-offset" in args else 0, args)
        return
    from playwright.sync_api import sync_playwright
    if "--js-coverage" in args:
        JSCOV[0] = JsCoverage(args[args.index("--js-coverage") + 1])
    FILESDIR[0] = make_files()
    clock = Clock()
    CLOCK[0] = clock
    try:
        if not wait(synced, 120, 1):
            sys.exit("the test clock did not come up synced - see %s" % (clock.dir / "run.log"))
        with sync_playwright() as pw:
            ui = UI(pw, show="--show" in args)
            ui._hook(ui.page)
            # a lane runs its sections in the order it was given (random, run_side_by_side); alone: as defined
            given = only if "--lane" in args else [f.__name__ for f in SECTIONS]
            for f in sorted(SECTIONS, key=lambda f: (f.__name__ in LAST_IN_LANE, given.index(f.__name__) if f.__name__ in given else 0)):
                if f.__name__ not in only:
                    continue
                CURRENT[0] = f.__name__
                t_sec = time.time()
                log("── %s: %s" % (f.__name__, (f.__doc__ or "").strip().split("\n")[0]))
                # Each section starts on a clock that has today's calendar - whatever the one
                # before did to its date (debug_time then chains, 2026-11-16)
                # (2026-11-28 sweep: only logged - the section then ran on a clock it doesn't expect, uncounted)
                check("%s: started on a clock with today's calendar" % f.__name__, calendar_settled(), "no download within 60 s")
                before = clock_snapshot()
                try:
                    probs0 = clock_problems()   # Settings' problems: the section may leave none of its own (below)
                except Exception as e:
                    probs0 = None
                    log("   (Settings' problems not read before: %s)" % e)
                try:
                    air0 = world()   # the networks around this clock (sim_wifi.cpp g_world) - put back below
                except Exception:
                    air0 = None
                try:
                    f(ui, clock)
                except Exception as e:
                    check("section ran to the end", False, "%s: %s" % (type(e).__name__, e))
                    log(traceback.format_exc())
                    section_failed_evidence(ui, f.__name__)
                clock.running_again()
                if JSCOV[0]:
                    JSCOV[0].take(f.__name__)
                if os.environ.get("JC_COV_DIR"):   # code coverage: the clock's counts so far under this section's name
                    try:
                        ctl("/coverage?name=web-ui." + f.__name__)
                    except Exception as e:
                        log("   (coverage counts not written: %s)" % e)
                # the networks around the clock, as the section found them (2026-12-01: export_import ended early
                # while a network with the clock's own name was "nearby"; the next section couldn't take that name)
                try:
                    if air0 is not None and world() != air0:
                        log("   left changed by %s, put back: the networks around the clock" % f.__name__)
                        set_world(air0)
                        check("%s: the networks around the clock put back" % f.__name__, world() == air0)
                except Exception as e:
                    log("   (the networks around the clock not compared: %s)" % e)
                # Settings' problems: none the section made may stay - the next section's checks would meet it
                # (2026-12-06: clock_name read online_update_download's failed install as its own). A section
                # clears what it made itself (no page control clears most of them): nothing is put back here.
                if probs0 is not None:
                    try:
                        probs1 = clock_problems()
                        new = {k: v for k, v in probs1.items() if k not in probs0}
                        check("%s: left no problem of its own in Settings" % f.__name__, not new, json.dumps(new, ensure_ascii=False)[:300])
                    except Exception as e:
                        check("%s: Settings' problems read after it" % f.__name__, False, str(e))
                left = snapshot_diff(before, clock_snapshot())
                if left:
                    log("   left changed by %s, put back: %s" % (f.__name__, "; ".join(left)))
                    put_back(before)
                    still = snapshot_diff(before, clock_snapshot())
                    # a failed check, not just a log line (2026-11-28: setup_and_restore's leftovers went unread for
                    # weeks - its clock couldn't even be read at this point, and nothing counted it)
                    check("%s: the clock left as it was (put back)" % f.__name__, not still, "; ".join(still))
                harvest(ui.page)
                SECTION_S[f.__name__] = round(time.time() - t_sec)
            ui.close()
    finally:
        if "--keep" not in args:
            clock.stop()
    (OUT / "lane.json").write_text(json.dumps({"seen": SEEN, "used": USED, "sections": SECTION_S, "waits": WAITS, "slow": SLOW}, ensure_ascii=False), encoding="utf-8")
    if "--lane" in args:   # the parent reports coverage for the whole run
        restart_report(log)   # this lane's slow restarts (the parent's own list has none of them)
        failed = [r for r in results if not r[2]]
        log("RESULT: %d checks, %d failed" % (len(results), len(failed)))
        sys.exit(1 if failed else 0)
    CURRENT[0] = "coverage"
    report_waits(WAITS)
    whole = only == names and not ONLY_PARTS   # coverage only means something for a whole run
    unc = report_coverage() if whole else []
    failed = [r for r in results if not r[2]]
    log("RESULT: %d checks, %d failed%s" % (len(results), len(failed), ", %d uncovered" % len(unc) if whole else ""))
    for r in failed:
        log("  FAILED [%s] %s %s" % (r[0], r[1], r[3][:200]))
    sys.exit(1 if failed or unc else 0)


if __name__ == "__main__":
    main()
