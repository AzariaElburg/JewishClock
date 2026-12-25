"""
How late the HTTPClient stand-in's watcher (sim_win.cpp simRunWatched) ends curl, measured under load (2026-12-23).

The test (test_http_client_stand_in.py) requires: last data -> the watcher ending curl = N ms .. N + Sim::HTTP_WATCH_PRECISION_MS.
That bound failed in a night loop (loop 4 pass 4: 1166 ms for N = 1000) and twice on 2026-12-21. This file measures the
interval in the conditions of a pass - the test program started below-normal, as run_all_tests.py starts a display step,
while CPU burners (sim/cpu_burner.py) keep every core busy - and prints the distribution per condition, so the bound is
set from data, never from a guess. The program's measuring mode: the same silent POST (24 bytes, setTimeout 1000 ms) again
and again, one line each (test_http_client_stand_in.cpp, 10th argument).

    python sim/http_watch_load.py [--runs 200] [--conditions idle,n8,n16,above24] [--old] [--only-old]

--old also measures the watcher of git's HEAD (what was in the loops) beside the working tree's; the conditions:
    idle     - nothing else (the PC's own load)
    n4, n6   - 4 / 6 normal-priority burners (a pass's own load: 40-80% of this PC's 8 cores)
    n8       - 8 normal-priority burners  (= every core of this 8-core PC)
    n16      - 16 normal-priority burners
    above24  - 24 above-normal burners
    b8, b16  - 8 / 16 burners at the test's own priority (below normal: a pass's other display steps)
    n3b8, n4b16 - normal and below-normal burners together (a pass: browsers at normal beside the jcsim programs)
The burners are started and stopped here (each also ends by itself); nothing else is touched.
"""
import argparse
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build  # noqa: E402
import test_http_client_stand_in as t  # noqa: E402

BELOW_NORMAL = subprocess.BELOW_NORMAL_PRIORITY_CLASS
ABOVE_NORMAL = 0x00008000   # ABOVE_NORMAL_PRIORITY_CLASS (not in Python's subprocess module before 3.x on every build)
NORMAL = 0x00000020
# condition -> [(how many burners, their priority class), ...]
CONDITIONS = {"idle": [], "n4": [(4, NORMAL)], "n6": [(6, NORMAL)], "n8": [(8, NORMAL)], "n16": [(16, NORMAL)],
              "above24": [(24, ABOVE_NORMAL)],
              # what a pass has: the other display steps' jcsim programs run at the test's own priority (below normal)
              "b8": [(8, BELOW_NORMAL)], "b16": [(16, BELOW_NORMAL)], "n3b8": [(3, NORMAL), (8, BELOW_NORMAL)],
              "n4b16": [(4, NORMAL), (16, BELOW_NORMAL)]}
OVER_MS = 6   # Sim::HTTP_WATCH_PRECISION_MS (sim_platform.h) - how many runs went over it (--over-ms; 115 was the bound until 2026-12-23)
TIMEOUT_MS = 1000


class SilentServer:
    """Takes every connection and never says a word - held open until the end (a connection left in the backlog and
    closed fills it up in a long loop)."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(128)
        self.held = []
        self.stop = False
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self):
        self.sock.settimeout(0.2)
        while not self.stop:
            try:
                c, _ = self.sock.accept()
                self.held.append(c)
            except OSError:
                continue

    def url(self):
        return "http://127.0.0.1:%d/" % self.sock.getsockname()[1]

    def close(self):
        self.stop = True
        self.thread.join()
        for c in self.held:
            c.close()
        self.sock.close()


def measure(exe, server, runs, burners, cache, cap_s):
    """Starts the burners ([(count, class)]), runs `runs` measured calls below-normal, stops the burners. -> list of dicts."""
    procs = []
    try:
        for count, burner_class in burners:
            for _ in range(count):
                procs.append(subprocess.Popen([sys.executable, str(Path(__file__).resolve().parent / "cpu_burner.py"), "1800"],
                                              creationflags=burner_class | subprocess.CREATE_NO_WINDOW))
        if burners:
            threading.Event().wait(2.0)   # pause-ok: the burners need a moment to take every core before the first call
        out = []
        r = subprocess.Popen([str(exe), server.url(), "http://127.0.0.1:1/", "x", "x", "x", "x", str(cache), "500", str(runs)],
                             stdout=subprocess.PIPE, text=True, creationflags=BELOW_NORMAL)
        # a condition that starves the program itself (every core busy at normal priority and the test below normal: curl.exe
        # waited 5+ s to start, measured 2026-12-23) runs for at most `cap_s`; what was measured till then is reported
        cap = threading.Timer(cap_s, lambda: subprocess.run(["taskkill", "/F", "/T", "/PID", str(r.pid)], capture_output=True))   # it and its curl only
        cap.start()
        for line in r.stdout:
            p = line.split()
            if p and p[0] == "RUN":
                d = dict(zip(p[2::2], p[3::2]))
                out.append({k: int(v) for k, v in d.items()})
        r.wait()
        cap.cancel()
        return out
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait()


def describe(label, rows):
    if not rows:
        return "%-34s no runs" % label
    late = sorted((r["watched_us"] - TIMEOUT_MS * 1000) / 1000.0 for r in rows)
    outside = max(r["outside_ms"] for r in rows)
    bad = sum(1 for r in rows if r["code"] != -11 or r["killed"] != 1)
    fb = max(r["fallbacks"] for r in rows)
    p99 = late[min(len(late) - 1, int(len(late) * 0.99))]
    over = sum(1 for x in late if x > OVER_MS) + sum(1 for r in rows if r["watched_us"] < TIMEOUT_MS * 1000 and r["killed"])   # too late, or early
    tail = max(r["tail_us"] for r in rows) // 1000
    return ("%-34s n %3d  late ms: min %7.1f  median %7.1f  p99 %7.1f  max %7.1f  over %d ms: %d  | tail max %d ms, outside max %d ms, "
            "startup %d..%d ms, not -11/killed %d, fallbacks %d" % (
                label, len(rows), late[0], statistics.median(late), p99, late[-1], OVER_MS, over, tail, outside,
                min(r["startup_us"] for r in rows) // 1000, max(r["startup_us"] for r in rows) // 1000, bad, fb))


def main():
    global OVER_MS
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=200)
    ap.add_argument("--conditions", default="idle,n4,n6,b8,b16,n3b8,n4b16")
    ap.add_argument("--old", action="store_true", help="also measure the sim_win.cpp of git HEAD")
    ap.add_argument("--only-old", action="store_true")
    ap.add_argument("--over-ms", type=float, default=OVER_MS, help="count the runs later than this (default: the test's bound)")
    ap.add_argument("--cap-seconds", type=int, default=480, help="at most this long per condition and program (a starving one reports what it got)")
    a = ap.parse_args()
    OVER_MS = a.over_ms
    wanted = a.conditions.split(",")
    exes = []
    if not a.only_old:
        exes.append(("working tree", t.build_exe()))
    if a.old or a.only_old:
        old = Path(tempfile.mkdtemp(prefix="jc_old_watcher_")) / "sim_win.cpp"
        old.write_bytes(subprocess.run(["git", "show", "HEAD:sim/sim_win.cpp"], cwd=build.ROOT, capture_output=True, check=True).stdout)
        exes.append(("git HEAD", t.build_exe("test_http_client_stand_in_head.exe", sim_win=old)))
    cache = build.OUT.parent / "http_client_stand_in_test"
    cache.mkdir(parents=True, exist_ok=True)
    server = SilentServer()
    try:
        for cond in wanted:
            for name, exe in exes:
                rows = measure(exe, server, a.runs, CONDITIONS[cond], cache, a.cap_seconds)
                print(describe("%s / %s" % (name, cond), rows), flush=True)
    finally:
        server.close()


if __name__ == "__main__":
    main()
