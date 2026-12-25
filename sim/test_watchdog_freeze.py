"""
The simulated clock's task watchdog (sim/sim_clock_main.cpp watchdogThread) excuses the PC's freezes - and only
those (2026-12-19, the user: "make sure it doesn't allow too much, so it keeps catching any real issue"). Proved
on a real jcclock, in both directions, with the clock's own watchdog timeout (asked: /api/tunables
WDT_TIMEOUT_SEC - never a copy), by faults of the simulator's control port (sim_disk_call.h):

 1. a disk/console call of the main loop held for timeout + 5 s (stands in for Windows' snapshot holding it): the
    clock is NOT restarted, and the watchdog's "not counted" line says which marker excused it;
 2. a genuine hang of loop() for timeout + 5 s while the freeze probe's file write is ALSO held (the old rule excused
    any stall meanwhile): the clock IS restarted by the watchdog ("did not come back");
 3. a plain hang of the same length, nothing held: restarted;
 4. the main loop waiting for the flash stand-in's lock while another task's disk call holds it for timeout + 5 s:
    NOT restarted (the PC's freeze, one step removed).
Each says its "before" state first (what loop() was inside, whether the probe was held) from the watchdog's own
evidence line - a check that was already true before its action proves nothing.

    C:/pio3/jc_clean/venv/Scripts/python sim/test_watchdog_freeze.py     (~3 min)
"""
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sim"))
sys.path.insert(0, str(ROOT / "utils"))
import web_files  # noqa: E402
from local_dirs import CLOCK_EXE  # noqa: E402 - the clock program of this pass (never a copy of the path)
from restart_watch import follow_restart  # noqa: E402 - every wait for a restart
from sim_ports import no_real_feed, urls  # noqa: E402
from start_clock import rmtree  # noqa: E402
from time_relay import ensure_relay  # noqa: E402 - the test clocks' time server

OFFSET = int(sys.argv[sys.argv.index("--port-offset") + 1]) if "--port-offset" in sys.argv else 0   # run_all_tests: beside another run
HOME, AP, CTL = urls("watchdog_freeze", OFFSET)
OUT = Path("C:/pio3/jc_clean/sim/test_watchdog_freeze")
FAILED = []


def check(name, ok, evidence=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  -- %s" % (evidence,)), flush=True)
    if not ok:
        FAILED.append(name)
    return ok


def get(base, path, timeout=10, data=None):
    with urllib.request.urlopen(urllib.request.Request(base + path, data=data), timeout=timeout) as r:
        return r.read()


def ctl(path):
    try:
        return get(CTL, path)
    except Exception:
        return b""


def wait(cond, timeout, step=0.5):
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


def port_taken(url):
    s = socket.socket()
    try:
        return s.connect_ex(("127.0.0.1", int(url.rsplit(":", 1)[1]))) == 0
    finally:
        s.close()


class Clock:
    def __init__(self):
        if port_taken(HOME) or port_taken(CTL):
            sys.exit("port %s or %s is taken - another run of this test?" % (HOME, CTL))
        rmtree(OUT)
        self.fs, self.state = OUT / "fs", OUT / "state"
        web_files.stage(ROOT / "Data", self.fs)
        import shutil
        for f in ("config.json", "events.json"):
            shutil.copy2(ROOT / "Data" / f, self.fs / f)
        ensure_relay()   # the run's time server stand-in, as every test clock has (first: the feed stand-in's address goes into the config)
        no_real_feed(self.fs)
        self.state.mkdir(parents=True)
        self.logf = open(OUT / "run.log", "wb")
        ports = ["--home-port", HOME.rsplit(":", 1)[1], "--ap-port", AP.rsplit(":", 1)[1], "--control-port", CTL.rsplit(":", 1)[1]]
        self.p = subprocess.Popen([str(CLOCK_EXE), "--fs", str(self.fs), "--state", str(self.state), "--verbose"] + ports,
                                  stdout=self.logf, stderr=subprocess.STDOUT, cwd=str(OUT),
                                  env=dict(os.environ, JC_TITLE="Test (watchdog freeze)"))

    def log(self):
        self.logf.flush()
        with open(OUT / "run.log", encoding="utf-8", errors="replace", newline="") as f:
            return f.read()

    def starts(self):
        return self.log().count("[sim] JewishClock ")

    def up(self):
        try:
            return bool(get(HOME, "/api/status", timeout=3))
        except Exception:
            return False

    def stop(self):
        ctl("/stop")
        try:
            self.p.wait(15)
        except subprocess.TimeoutExpired:
            pass
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.p.pid)], capture_output=True)
        self.logf.close()


def probe_held_ms(line):
    """The probe's state in a watchdog line: ms its write has been under way, None = not held (a write in its few ms counts as not held)."""
    m = re.search(r"freeze probe's write has been under way (\d+) ms", line)
    return int(m.group(1)) if m and int(m.group(1)) >= 1000 else None


def line_with(text, *needles):
    return next((l for l in text.splitlines() if all(n in l for n in needles)), None)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    c = Clock()
    try:
        timeout_s = wait(lambda: json.loads(get(HOME, "/api/tunables")).get("WDT_TIMEOUT_SEC"), 120)
        if not check("the clock serves its watchdog timeout (/api/tunables WDT_TIMEOUT_SEC)", timeout_s, timeout_s):
            return
        hang_ms = (int(timeout_s) + 5) * 1000   # longer than the watchdog allows, by a margin of the clock's own
        started = wait(lambda: ctl("/state"), 120)   # answers once setup() is over: the main loop runs
        check("the main loop is running (control /state answers)", started)
        get(HOME, "/api/config", data=urllib.parse.urlencode({"body": json.dumps({"rotationMode": 1})}).encode())   # scrolling: frames go out all the time (the hung step of 2 and 3)
        time.sleep(3)   # pause-ok: frames go out for a while before the first fault

        # 1. a disk/console call of loop() held - the PC's freeze: excused, no restart
        text0, n0 = c.log(), c.starts()
        check("1. before: no 'not counted' line yet, one start", "not counted" not in text0 and n0 == 1, n0)
        ctl("/hold-next-disk-call?ms=%d" % hang_ms)
        counted = wait(lambda: line_with(c.log()[len(text0):], "not counted"), timeout_s + 30)
        check("1. the watchdog says it did not count the held call, and which", counted and "the clock's own disk/console call" in counted
              and "inside a disk/console call" in counted, counted)
        back = wait(lambda: ctl("/state"), 40)
        new = c.log()[len(text0):]
        check("1. the held disk call: loop() came back, the clock was NOT restarted", back and c.starts() == n0 and "restarting" not in new, new[-300:])

        # the held call is also said in the probe's own line (what the night loop reads), with the call named after it
        held = wait(lambda: line_with(c.log()[len(text0):], "the PC held disk writes for", "- the clock's"), 30)
        m = re.search(r"\[sim\] the PC held disk writes for (\d+) ms \(until \d\d:\d\d:\d\d, PC time\) - the clock's (.+)", held or "")
        check("1. the held call is said in the probe's line format, with its target, as long as it was held",
              m and int(m.group(1)) >= timeout_s * 1000, held)

        # 2. a genuine hang while the probe's write is also held (the old rule excused it): restarted
        text0, n0 = c.log(), c.starts()
        ctl("/hold-probe?ms=%d" % hang_ms)
        time.sleep(1.5)   # pause-ok: the probe thread wakes every 250 ms - its write is under way (what the old rule looked at) before the hang starts
        ctl("/panel-stuck?ms=%d" % hang_ms)
        ok = follow_restart(c.starts, c.up, n0, "watchdog_freeze: a hang during a held probe", print)
        new = c.log()[len(text0):]
        line = line_with(new, "did not come back")
        check("2. a genuine hang while the PC holds a write: the watchdog restarts the clock", ok and line, new[-400:])
        check("2. (before-state, from the watchdog's own line) the probe's write WAS held, loop() was in no disk or console call",
              line and (probe_held_ms(line) or 0) >= 1000 and "not inside any disk or console call" in line, line)
        check("2. nothing was excused", "not counted" not in new, line_with(new, "not counted"))
        wait(c.up, 120)
        wait(lambda: ctl("/state"), 60)
        time.sleep(3)   # pause-ok: frames again before the next hang

        # 3. a plain hang, nothing held: restarted
        text0, n0 = c.log(), c.starts()
        ctl("/panel-stuck?ms=%d" % hang_ms)
        ok = follow_restart(c.starts, c.up, n0, "watchdog_freeze: a plain hang", print)
        new = c.log()[len(text0):]
        line = line_with(new, "did not come back")
        check("3. a plain hang: the watchdog restarts the clock", ok and line, new[-400:])
        check("3. (before-state) nothing was held: the probe free, loop() in no disk or console call",
              line and probe_held_ms(line) is None and "not inside any disk or console call" in line, line)
        wait(c.up, 120)
        wait(lambda: ctl("/state"), 60)
        time.sleep(3)   # pause-ok: the clock runs again before the last fault

        # 4. loop() waits for the flash lock while another task's disk call holds it: excused
        text0, n0 = c.log(), c.starts()
        ctl("/hold-next-fs-call-elsewhere?ms=%d" % hang_ms)
        def ask_page():
            try:
                get(HOME, "/", timeout=timeout_s + 40)
            except Exception:
                pass
        threading.Thread(target=ask_page, daemon=True).start()   # a page: the web task's flash call is the one held
        time.sleep(1.5)   # pause-ok: the web task is inside its held call before loop() reaches for the flash
        ctl("/touch-flash?ms=%d" % ((timeout_s + 25) * 1000))
        counted = wait(lambda: line_with(c.log()[len(text0):], "not counted"), timeout_s + 40)
        check("4. the watchdog says it did not count the wait behind another task's held disk call", counted and "waits behind" in counted
              and "waiting" in counted and "flash lock" in counted, counted)
        back = wait(lambda: ctl("/state"), 40)
        new = c.log()[len(text0):]
        check("4. the flash lock held by a disk call: loop() came back, the clock was NOT restarted",
              back and c.starts() == n0 and "restarting" not in new, new[-300:])
    finally:
        c.stop()
    print("watchdog freeze test: ALL CORRECT" if not FAILED else "watchdog freeze test: %d FAILED: %s" % (len(FAILED), "; ".join(FAILED)))
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
