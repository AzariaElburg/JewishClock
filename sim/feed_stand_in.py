"""
The update feed's stand-in for test clocks (2026-12-19, the user: fix at the cause, with real markers).

Until now every test clock's config pointed updateFeed at a closed port (sim_ports.NO_FEED): the clock's own
first ask of the feed (OnlineUpdate.cpp FIRST_CHECK_AFTER_MS, 3 minutes after its time is known) was refused at
once, and a request that gets no answer makes the clock check the internet (feedGet -> NetHealth::requestEnded) - a
check no drill had caused, landing in the middle of the drills that count them.

This answers as GitHub's API does for a repository whose latest release is older than the asking clock:
    GET <repo>/releases/latest -> 200, JSON, a published release (not draft, not pre-release) with its package
                                  uploaded, tagged v0.0.1 - no version is older, so the clock says "up to date",
                                  offers nothing, and logs no problem (OnlineUpdate.cpp doCheck(); VersionRule::newer)
    GET <repo>                 -> 200, the repository (the clock asks it only after a 404)
    anything else              -> 404, as GitHub's for a path it doesn't have
with the headers GitHub sends along (Content-Type, X-RateLimit-*) - the clock reads only the rate-limit ones, and
only on a 429 / 403. Nothing here is a shortcut for the clock: it asks, gets an answer, parses it.

Not for tests of the feed itself (sim/web_ui.py online_update has its own, with every wrong answer a feed can give).

    from feed_stand_in import ensure_feed_stand_in; ensure_feed_stand_in()   # once per run (time_relay does it)
    sim_ports.no_real_feed(fs) then points a clock's config at it; with none running it points at the closed
    port - a test clock never falls back to the real GitHub.
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = "/repos/test-feed/stand-in"      # GitHub's shape: <repo>/releases/latest
TAG = "v0.0.1"                           # older than every version a test clock runs: never "newer"
PACKAGE = "JewishClock-update-0.0.1.jcupdate"


def release_body(port):
    """GitHub's latest-release answer, cut to what the clock reads (OnlineUpdate.cpp doCheck()'s filter) and a little
    more of what GitHub adds. The package's address is on this stand-in: a clock asks it only for a NEWER version."""
    return json.dumps({
        "url": "http://127.0.0.1:%d%s/releases/1" % (port, REPO),
        "tag_name": TAG,
        "name": TAG,
        "draft": False,
        "prerelease": False,
        "assets": [{"name": PACKAGE, "content_type": "application/octet-stream", "state": "uploaded", "size": 1024,
                    "browser_download_url": "http://127.0.0.1:%d/download/%s" % (port, PACKAGE)}],
    }).encode("utf-8")


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):   # quiet: the clock logs what it gets
        pass

    def _send(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-RateLimit-Limit", "60")
        self.send_header("X-RateLimit-Remaining", "59")
        self.send_header("X-RateLimit-Reset", str(int(time.time()) + 3600))   # pc-time-ok: a header of this stand-in, as GitHub's
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        port = self.server.server_address[1]
        if self.path == REPO + "/releases/latest":
            self._send(200, release_body(port))
        elif self.path == REPO:
            self._send(200, json.dumps({"full_name": REPO[len("/repos/"):], "private": False}).encode("utf-8"))
        else:
            self._send(404, json.dumps({"message": "Not Found"}).encode("utf-8"))


def url(port):
    """The address a test clock's config updateFeed holds (Config.h UPDATE_FEED_URL's own shape)."""
    return "http://127.0.0.1:%d%s/releases/latest" % (port, REPO)


def ensure_feed_stand_in():
    """The stand-in of this run: started once (a thread of this process) unless one is already named by
    JC_FEED_STAND_IN (a parent process's - the lanes and drills inherit it). Returns its port."""
    if os.environ.get("JC_FEED_STAND_IN"):
        return int(os.environ["JC_FEED_STAND_IN"])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    os.environ["JC_FEED_STAND_IN"] = str(port)
    return port


if __name__ == "__main__":   # a quick look: python sim/feed_stand_in.py
    p = ensure_feed_stand_in()
    print(url(p))
    import urllib.request
    with urllib.request.urlopen(url(p)) as r:
        print(r.status, dict(r.headers)); print(r.read().decode())
