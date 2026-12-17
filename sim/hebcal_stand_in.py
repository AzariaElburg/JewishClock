"""
The test clocks' Hebcal (2026-12-10, the user's OK): every simulated clock of a test run asks this one, on the
PC, for its calendar and prayer times (www.hebcal.com /hebcal and /zmanim) - a few minutes of Hebcal refusing
(2026-12-07, ~04:00) failed three checks of a QA loop that had set up no outage. The simulator sends those
requests here when JC_HEBCAL_STAND_IN is set (sim_platform.cpp HTTPClient::GET; the world's blocks and fake
answers still come first - the outage drills block Hebcal there), as "/<host>/<path>?<query>".

The answers are Hebcal's own: a question not asked before is asked of the real Hebcal once and its answer kept
on disk (CACHE - shared by every run, the URL its key); the same question again is answered from there. Hebcal's
answers for a date range and place don't change (the weekly hebcal-reference monitor would see it if they did);
a kept answer older than CACHE_DAYS is asked again, and kept if Hebcal can't answer then. A question never
asked while Hebcal is down: tried again for MISS_TRY_S, then no answer at all (a dropped connection - what the
clock met for real), never a made-up calendar. Every question to the real Hebcal is a line in CACHE/asks.log.

    from hebcal_stand_in import ensure_hebcal_stand_in; ensure_hebcal_stand_in()   # once per run (time_relay does it)
"""
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CACHE = Path("C:/pio3/jc_clean/hebcal_cache")
HOST = "www.hebcal.com"
CACHE_DAYS = 30      # a kept answer older than this: asked again (kept if Hebcal can't answer)
MISS_TRY_S = 120     # a question not kept yet while Hebcal fails: tried again this long
ASK_TIMEOUT_S = 30
USER_AGENT = "JewishClock test run (Hebcal stand-in; each question asked once)"

_locks = {}
_locks_guard = threading.Lock()


def _lock_for(key):
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _note(line):
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(CACHE / "asks.log", "a", encoding="utf-8") as f:
        f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line))   # pc-time-ok: a log line's own time


def _ask_real(url):
    """(status, content type, body bytes) of the real Hebcal, or None when no answer came."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=ASK_TIMEOUT_S) as r:
            body = r.read()
            _note("%d %d bytes %.1f s %s" % (r.status, len(body), time.time() - t0, url))
            return r.status, r.headers.get("Content-Type", "application/json"), body
    except urllib.error.HTTPError as e:   # an answer, not a 200: handed over as it is (429/503 with its wait)
        body = e.read()
        _note("%d %d bytes %.1f s %s" % (e.code, len(body), time.time() - t0, url))
        return e.code, e.headers.get("Content-Type", "text/plain"), body, dict(e.headers)
    except (OSError, ValueError) as e:
        _note("no answer (%s) %.1f s %s" % (e, time.time() - t0, url))
        return None


KEPT_TOOK_S = 0.6    # an answer kept before its time was (2026-12-13): served after this - Hebcal's typical (asks.log)


def usable(url, body):
    """A body worth keeping: Hebcal's JSON with what the clock reads from that path - not merely "status 200" (2026-12-13:
    a captive portal's page or an error object answered 200 would have been kept and handed out for 30 days)."""
    try:
        doc = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False
    if not isinstance(doc, dict):
        return False
    if "/zmanim" in url:
        return isinstance(doc.get("times"), dict) and bool(doc["times"])
    return isinstance(doc.get("items"), list)


def _served_kept(kept):
    """A kept answer, in the time the real one took (a stand-in keeps the real thing's timing - CLAUDE.md kind 8:
    answering at once hid races the real service's half second shows)."""
    time.sleep(min(kept.get("took", KEPT_TOOK_S), ASK_TIMEOUT_S))   # pause-ok: the real service's own answer time
    return 200, kept["type"], kept["body"].encode("utf-8"), {}


def answer(path_and_query):
    """The answer to "/www.hebcal.com/<path>?<query>": (status, content type, body, headers) or None (no answer)."""
    url = "https://" + path_and_query.lstrip("/")
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()
    kept_file = CACHE / (key + ".json")
    with _lock_for(key):   # one question to Hebcal per URL at a time - the others wait for its answer
        kept = None
        if kept_file.exists():
            try:
                kept = json.loads(kept_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                kept = None
        if kept and not usable(url, kept["body"].encode("utf-8")):
            _note("kept answer not usable - asked again %s" % url)   # kept before 2026-12-13 checked anything
            kept = None
        if kept and time.time() - kept["at"] < CACHE_DAYS * 86400:
            return _served_kept(kept)
        deadline = time.time() + MISS_TRY_S
        wait_s = 5
        while True:
            t0 = time.time()
            got = _ask_real(url)
            took = time.time() - t0
            if got and got[0] == 200:
                status, ctype, body = got[0], got[1], got[2]
                if not usable(url, body):   # handed over as it came (the clock judges it), never kept
                    _note("not kept (not a usable calendar) %s" % url)
                    return status, ctype, body, {}
                try:
                    text = body.decode("utf-8")
                    CACHE.mkdir(parents=True, exist_ok=True)
                    tmp = kept_file.with_suffix(".tmp%d" % os.getpid())
                    tmp.write_text(json.dumps({"url": url, "at": time.time(), "took": round(took, 2), "type": ctype, "body": text}),
                                   encoding="utf-8")
                    os.replace(tmp, kept_file)
                except (OSError, UnicodeDecodeError) as e:
                    _note("not kept (%s) %s" % (e, url))
                return status, ctype, body, {}
            if kept:   # Hebcal can't answer now: the older kept answer still is Hebcal's
                return _served_kept(kept)
            if got and len(got) > 3 and time.time() + wait_s >= deadline:   # its own refusal, handed over
                return got[0], got[1], got[2], {k: v for k, v in got[3].items() if k.lower() in ("retry-after",)}
            if time.time() + wait_s >= deadline:
                return None
            time.sleep(wait_s)   # pause-ok: the real Hebcal asked again after a failure, growing
            wait_s = min(wait_s * 2, 30)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):   # quiet: the clock logs what it gets
        pass

    def do_GET(self):
        host = self.path.lstrip("/").partition("/")[0]
        if host != HOST:
            body = json.dumps({"error": "not Hebcal: " + host}).encode("utf-8")
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        got = answer(self.path)
        if got is None:   # no answer at all, as the clock met it from the real one
            self.close_connection = True
            return
        status, ctype, body, headers = got
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


def ensure_hebcal_stand_in():
    """The stand-in of this run: started once (a thread of this process) unless one is already named by
    JC_HEBCAL_STAND_IN (a parent process's - the lanes and drills inherit it). Returns its port."""
    if os.environ.get("JC_HEBCAL_STAND_IN"):
        return int(os.environ["JC_HEBCAL_STAND_IN"])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    os.environ["JC_HEBCAL_STAND_IN"] = str(port)
    return port
