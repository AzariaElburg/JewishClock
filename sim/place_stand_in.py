"""
The test clocks' place services (2026-12-06, the user's OK): every simulated clock of a test run asks this
one, on the PC, for its place (ip-api.com - "where is this internet connection") and for a city search
(open-meteo's geocoding), instead of the real services - a few minutes of ip-api silence stopped a QA loop
(loop 1, pass 5). The simulator sends those two requests here when JC_PLACE_STAND_IN is set (sim_platform.cpp
HTTPClient::GET; the world's blocks and fake answers still come first), as "/<host>/<path>?<query>".

The answers: sim/place_answers.json - real answers of the city search, recorded once by
sim/make_place_answers.py, and a made-up place for "this PC" (never this PC's real one). A search not recorded
is answered 500 with the reason (what to record) - never a quiet "nothing found". One check a run still asks the
real services (make_place_answers.check(), web_ui wifi): their answers must still look like the recorded ones.

    from place_stand_in import ensure_place_stand_in; ensure_place_stand_in()   # once per run (time_relay does it)
"""
import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ANSWERS = Path(__file__).with_name("place_answers.json")
LOOKUP_HOST = "ip-api.com"
SEARCH_HOST = "geocoding-api.open-meteo.com"


def search_key(language, name):
    return "%s|%s" % (language, name)


def answers():
    return json.loads(ANSWERS.read_text(encoding="utf-8"))


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):   # quiet: the clock logs what it gets
        pass

    def _send(self, code, obj, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        host, _, rest = self.path.lstrip("/").partition("/")
        data = answers()
        if host == LOOKUP_HOST:
            # as ip-api.com answers: the fields asked for, its rate-limit headers (a full minute left)
            self._send(200, data["lookup"], {"X-Rl": "44", "X-Ttl": "60"})
        elif host == SEARCH_HOST:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit("/" + rest).query)
            key = search_key(q.get("language", ["en"])[0], q.get("name", [""])[0])
            if key in data["search"]:
                self._send(200, data["search"][key])
            else:   # loud: the test fails with this reason (the clock says it), never "Not found"
                self._send(500, {"error": True, "reason": "search %r not recorded in sim/place_answers.json - "
                                 "record it: python sim/make_place_answers.py --add %s %s" % (key, *key.split("|", 1))})
        else:
            self._send(404, {"error": True, "reason": "not a place service: " + host})


def ensure_place_stand_in():
    """The stand-in of this run: started once (a thread of this process) unless one is already named by
    JC_PLACE_STAND_IN (a parent process's - the lanes and drills inherit it). Returns its port."""
    if os.environ.get("JC_PLACE_STAND_IN"):
        return int(os.environ["JC_PLACE_STAND_IN"])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    os.environ["JC_PLACE_STAND_IN"] = str(port)
    return port
