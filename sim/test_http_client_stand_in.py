"""
The full simulator's HTTPClient stand-in (sim/sim_platform.cpp, curl.exe) against what the library's HTTPClient
promises and the clock relies on: setTimeout() / setConnectTimeout() kept; a server that takes the connection and
never answers is given up on after the clock's own timeout (-11), a closed port at once (-1), an answering server
answers, an answer that keeps coming is not cut by a total limit. The timeout is judged on the stand-in's own
measure of the interval it controls (Sim::httpWatched, sim_platform.h): N ms after the request (a POST: its body) or the
answer's last byte, within Sim::HTTP_WATCH_PRECISION_MS, plus that the rest of a call's time is accounted for (startup,
server pace) - never a bound on the call's wall time, which a loaded PC stretches by seconds. For GET and POST bodies
of 3-6000 bytes, an answer that stops half way, a redirect to a silent server. Builds
sim/test_http_client_stand_in.cpp, starts the servers it asks, runs it. ~25 s.

    python sim/test_http_client_stand_in.py

Why: 2026-12-19, the stand-in ignored both timeouts (curl -m 60 / -m 300) - a request to a stand-in server that had
only shut its loop down hung the clock's one download task 84 s, where the real clock gives up after its own 20 s.
Exit code 1 on any wrong result (a crash of the program included).
"""
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build  # noqa: E402 - same compiler as the simulator
from sim_ports import stop_server  # noqa: E402


STALL_PAUSE_S = 0.5   # the /stall server's pause between its headers and its 10 bytes (the test is told it)


class Handler(BaseHTTPRequestHandler):
    silent_url = ""        # where /redirect sends the client (set in main)
    finished = threading.Event()   # set at the end: a held-open handler lets go

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/stall":   # the headers, then 10 of 40 bytes 0.5 s later, then nothing (held open until the test ends)
            self.send_response(200)
            self.send_header("Content-Length", "40")
            self.end_headers()
            time.sleep(STALL_PAUSE_S)   # pause-ok: the server's own pace is the test
            self.wfile.write(b"x" * 10)
            self.wfile.flush()
            self.finished.wait(30)
            return
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", self.silent_url)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/trickle":   # 80 bytes, 20 a second: moving all the time, longer in all than a 2 s timeout
            self.send_response(200)
            self.send_header("Content-Length", "80")
            self.end_headers()
            for _ in range(4):
                self.wfile.write(b"x" * 20)
                self.wfile.flush()
                time.sleep(1)   # pause-ok: the server's own pace is the test
            return
        self.send_response(200)
        self.send_header("Content-Length", "5")
        self.end_headers()
        self.wfile.write(b"hello")


def build_exe(exe_name="test_http_client_stand_in.exe", sim_win=None):
    """Builds the test program and returns its path. exe_name / sim_win (another sim_win.cpp, e.g. an older one) only for
    sim/http_watch_load.py, which measures the watcher old against new - the test itself builds the normal one."""
    exe = build.OUT / exe_name
    build.OUT.mkdir(parents=True, exist_ok=True)
    cmd = build.compiler(["c++", "-std=c++17", "-O1", *build.debug_info(exe), "-target", "x86_64-windows-gnu",
           "-include", str(build.SIM / "stubs" / "sim_force.h"),
           "-I", str(build.SIM / "stubs"), "-I", str(build.SIM), "-I", str(build.ROOT / "include"), "-isystem", str(build.ARDUINOJSON),
           "-DARDUINO=10819", "-DARDUINOJSON_ENABLE_PROGMEM=0", "-Wno-deprecated-declarations", "-Wno-unused-command-line-argument"] + build.WARNINGS) + [
           str(build.SIM / "test_http_client_stand_in.cpp")] + [
                   str(sim_win) if (s == "sim_win" and sim_win) else str(build.SIM / (s + ".cpp"))
                   for s in build.SIM_SOURCES if s not in ("sim_main", "sim_coverage")] + [
                   str(build.ROOT / "src" / (s + ".cpp")) for s in build.CLOCK_SOURCES]
    if not build.link(cmd, exe):
        sys.exit("BUILD FAILED")
    return exe


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    exe = build_exe()
    # a server that has the connection in its backlog and never answers (what a stopped stand-in's socket was)
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(8)
    closed = socket.socket()   # a port nothing listens on
    closed.bind(("127.0.0.1", 0))
    closed_port = closed.getsockname()[1]
    closed.close()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    silent_url = "http://127.0.0.1:%d/" % silent.getsockname()[1]
    Handler.silent_url = silent_url
    try:
        cache = build.OUT.parent / "http_client_stand_in_test"
        cache.mkdir(parents=True, exist_ok=True)
        r = subprocess.run([str(exe), silent_url, "http://127.0.0.1:%d/" % closed_port,
                            base + "/", base + "/trickle", base + "/stall", base + "/redirect", str(cache),
                            str(int(STALL_PAUSE_S * 1000))], timeout=120)
    finally:
        Handler.finished.set()
        stop_server(srv)
        silent.close()
    if r.returncode not in (0, 1):
        print("CRASHED (exit 0x%08X)" % (r.returncode & 0xFFFFFFFF))
    sys.exit(0 if r.returncode == 0 else 1)


if __name__ == "__main__":
    main()
