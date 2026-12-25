"""A stand-in for the update emails' service (utils/mail_script/Code.gs) on this PC, for the tests (2026-11-28).

It answers as the Google script does - the same actions, answers, errors and waits (retryAfter), through
the same 302 redirect Google's web apps answer with - and keeps the emails it would send in `sent`
instead of mailing anyone. Its limits are read from Code.gs itself (never a copy). A test can make it
answer "wait" (`force`), or as down (`down`).

    stand = MailStandIn(); stand.start(); url = stand.url   # config mailService = url
    stand.sent       -> [{"to", "subject", "body"}...]       stand.requests -> every request it got
    stand.code_for("dad@example.com")                        the last code mailed there
    stand.force = {"error": "rate", "retryAfter": 120}       the next answers; None = as the script
    stand.http_wait = 90                                     the next answers: HTTP 429 + Retry-After
    stand.delay_s = {"status": 5}                            that kind of question held 5 s before it is taken up
                                                             (as a loaded PC); stand.held_now = how many wait now
    stand.stop_by_link(clock_id)                             the "Stop these emails" page's button pressed
    stand.block_by_link(email, on=True)                      a code email's "Never email this address again" (on=False: Undo)
    stand.whats_new["2.3.0"] = [lines]                       that release's whats-new.txt on the update feed
    stand.days_pass(n); stand.daily()                        n days without a word from anyone; the daily round
"""
import json
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE_GS = ROOT / "utils" / "mail_script" / "Code.gs"


def script_limits():
    """LIMITS of Code.gs, as numbers."""
    text = CODE_GS.read_text(encoding="utf-8")
    block = re.search(r"const LIMITS = \{(.*?)\};", text, re.S).group(1)
    return {k: int(v) for k, v in re.findall(r"(\w+):\s*(\d+)", block)}


def script_version_rule():
    text = CODE_GS.read_text(encoding="utf-8")
    return re.compile(re.search(r"const VER = /(.*?)/;", text).group(1))


class MailStandIn:
    def __init__(self):
        self.L = script_limits()
        self.ver = script_version_rule()
        self.sent, self.requests = [], []
        self.clocks, self.pending, self.counts, self.stopped = {}, {}, {}, {}
        self.blocked = set()   # mailboxes (Code.gs mailboxId_())
        self.whats_new = {}    # version -> its release's What's new lines (Code.gs whatsNew_())
        self.offset_s = 0      # days_pass(): the stand-in's clock moved on
        self.force = None
        self.http_wait = None
        self.delay_s = {}      # action -> seconds a question of that kind is held before it is answered (off: {})
        self.held_now = 0      # questions held by delay_s right now (the clock's request is out, unanswered)
        self.lock = threading.Lock()
        self.srv = None
        self.url = None

    # ── as Code.gs ──
    def now(self):
        return time.time() + self.offset_s

    @staticmethod
    def mailbox(email):   # as Code.gs mailbox_(): the inbox an address reaches
        e = str(email).strip().lower()
        at = e.rfind("@")
        if at < 1:
            return e
        local, domain = e[:at].split("+")[0], e[at + 1:]
        if domain == "googlemail.com":
            domain = "gmail.com"
        if domain == "gmail.com":
            local = local.replace(".", "")
        return local + "@" + domain

    def _count(self, name, mx):
        n = self.counts.get(name, 0)
        if n >= mx:
            return False
        self.counts[name] = n + 1
        return True

    def _send(self, to, subject, lines):
        self.sent.append({"to": to, "subject": subject, "body": "\n".join(lines)})

    def answer(self, req):
        if self.force:
            return dict(self.force, ok=False)
        a = req.get("action")
        cid = req.get("clockId")
        valid_id = isinstance(cid, str) and re.fullmatch(r"[0-9a-f]{16}", cid or "")
        if a == "register":
            if not valid_id:
                return {"ok": False, "error": "bad_request"}
            email = str(req.get("email", "")).strip().lower()
            if len(email) > 254 or not re.fullmatch(r"""[^\s@<>()",;:]+@[^\s@<>()",;:]+\.[a-z]{2,}""", email):
                return {"ok": False, "error": "bad_email"}
            if self.mailbox(email) in self.blocked:
                return {"ok": False, "error": "blocked"}
            if not (self._count("code-all", self.L["CODES_PER_DAY"]) and
                    self._count("code-email:" + self.mailbox(email), self.L["CODES_PER_EMAIL_DAY"]) and
                    self._count("code-clock:" + cid, self.L["CODES_PER_CLOCK_DAY"])):
                return {"ok": False, "error": "rate", "retryAfter": 3600}
            code = "%06d" % (100000 + secrets.randbelow(900000))
            self.pending[cid] = {"email": email, "code": code, "until": self.now() + self.L["CODE_MINUTES"] * 60, "tries": 0}
            self._send(email, "Your JewishClock code: " + code, ["The code is: " + code, "Not you? Never email this address again: (link)"])
            return {"ok": True, "minutes": self.L["CODE_MINUTES"]}
        if a == "confirm":
            if not valid_id:
                return {"ok": False, "error": "bad_request"}
            p = self.pending.get(cid)
            if not p:
                return {"ok": False, "error": "no_code"}
            if self.now() > p["until"]:
                del self.pending[cid]
                return {"ok": False, "error": "expired"}
            if str(req.get("code", "")).strip() != p["code"]:
                p["tries"] += 1
                if p["tries"] >= self.L["CODE_TRIES"]:
                    del self.pending[cid]
                return {"ok": False, "error": "wrong_code", "triesLeft": max(0, self.L["CODE_TRIES"] - p["tries"])}
            del self.pending[cid]
            self.stopped.pop(cid, None)
            old = self.clocks.get(cid)
            key = secrets.token_hex(32)
            self.clocks[cid] = {"email": p["email"], "key": key, "seen": self.now()}
            self._name(self.clocks[cid], req)
            if old and old["email"] != p["email"]:
                self._send(old["email"], "JewishClock update emails now go to another address", ["moved"])
            self._send(p["email"], "JewishClock update emails are set up", ["set up"])
            return {"ok": True, "key": key, "email": p["email"]}
        if a not in ("notify", "status", "stop"):
            return {"ok": False, "error": "bad_request"}
        if not valid_id:
            return {"ok": False, "error": "bad_request"}
        rec = self.clocks.get(cid)
        key = req.get("key")
        if not rec or not key or key != rec["key"]:
            gone = self.stopped.get(cid)
            if gone and key and key == gone["key"]:
                return {"ok": True} if a == "stop" else {"ok": False, "error": "stopped", "how": gone["how"]}
            return {"ok": False, "error": "bad_key"}
        if a == "notify":
            v, f = str(req.get("version", "")), str(req.get("from", ""))
            if not self.ver.fullmatch(v) or (f and not self.ver.fullmatch(f)) or req.get("result") not in ("installed", "failed"):
                return {"ok": False, "error": "bad_request"}
            if not self._count("notify:" + cid, self.L["NOTIFY_PER_CLOCK_DAY"]):
                return {"ok": False, "error": "rate", "retryAfter": 3600}
            self._heard(rec, req)
            # What's new from the release on the feed (Code.gs whatsNew_()) - never the clock's own words
            notes = self.whats_new.get(v, []) if re.fullmatch(r"\d+\.\d+\.\d+", v) and req["result"] == "installed" else []
            if req["result"] == "installed":
                self._send(rec["email"], "Your JewishClock%s now runs version %s" % (self._label(rec), v), ["installed " + v] + ["- " + n for n in notes])
            else:
                self._send(rec["email"], "JewishClock%s: the update to version %s did not work" % (self._label(rec), v), ["failed " + v + " back to " + f])
            return {"ok": True}
        if a == "status":
            if not self._count("status:" + cid, self.L["STATUS_PER_CLOCK_DAY"]):
                return {"ok": False, "error": "rate", "retryAfter": 3600}
            self._heard(rec, req)
            return {"ok": True}
        self._stop(cid, "clock")
        return {"ok": True}

    def _heard(self, rec, req):   # as Code.gs heard_()
        self._name(rec, req)
        was = rec.pop("silentSent", None)
        rec.pop("expiryWarned", None)
        rec["seen"] = self.now()
        if was:
            self._send(rec["email"], "Your JewishClock%s is back in touch" % self._label(rec), ["back"])

    def days_pass(self, n):
        with self.lock:
            self.offset_s += n * 86400

    def daily(self):   # as Code.gs daily() / checkSilent_()
        day = 86400
        with self.lock:
            for cid, rec in list(self.clocks.items()):
                quiet = self.now() - rec["seen"]
                if quiet >= self.L["EXPIRE_DAYS"] * day:
                    self._stop(cid, "expired")
                elif quiet >= (self.L["EXPIRE_DAYS"] - self.L["EXPIRE_WARN_DAYS"]) * day and not rec.get("expiryWarned"):
                    rec["expiryWarned"] = True
                    self._send(rec["email"], "Your JewishClock%s: update emails end on (date)" % self._label(rec), ["warned"])
                elif quiet >= self.L["SILENT_DAYS"] * day and not rec.get("silentSent"):
                    rec["silentSent"] = True
                    self._send(rec["email"], "Your JewishClock%s has not been in touch" % self._label(rec), ["silent"])

    def block_by_link(self, email, on=True):
        """A code email's "Never email this address again" page: its button (on) or Undo (Code.gs blockFromLink())."""
        with self.lock:
            (self.blocked.add if on else self.blocked.discard)(self.mailbox(email))

    def _name(self, rec, req):
        n = str(req.get("name") or "").strip()   # as Code.gs clockName_(): letters and digits, else none
        if re.fullmatch(r"[A-Za-z0-9]{1,%d}" % self.L["NAME_CHARS"], n):
            rec["name"] = n

    @staticmethod
    def _label(rec):
        return ' "%s"' % rec["name"] if rec.get("name") else ""

    def _stop(self, cid, how):   # as Code.gs stopClock_(): the owner told
        rec = self.clocks.pop(cid)
        self.stopped[cid] = {"key": rec["key"], "how": how}
        subject = ("JewishClock update emails ended - this address was removed" if how == "expired"
                   else "JewishClock update emails stopped")  # copy-ok: the mail script's words (Code.gs), which this stand-in plays
        self._send(rec["email"], subject, ["stopped " + how])

    def stop_by_link(self, cid):
        """The "Stop these emails" page's button, pressed (Code.gs stopFromLink())."""
        with self.lock:
            if cid not in self.clocks:
                return False
            self._stop(cid, "link")
            return True

    def code_for(self, email):
        for m in reversed(self.sent):
            if m["to"] == email and m["subject"].startswith("Your JewishClock code: "):
                return m["subject"].rsplit(" ", 1)[1]
        return None

    # ── the web app: POST /exec -> 302 -> GET /result/<n> (as Google's script.googleusercontent.com) ──
    def start(self):
        stand = self
        results = {}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    asked = json.loads(body)
                except ValueError:
                    asked = {}
                # As a loaded PC or a slow service: the question is out for this long before it is taken up - what
                # `force` / `http_wait` set meanwhile then meets it (an instant stand-in hid that race, 2026-12-22)
                late = stand.delay_s.get(asked.get("action") if isinstance(asked, dict) else None)
                if late:
                    with stand.lock:
                        stand.held_now += 1
                    try:
                        time.sleep(late)   # the delay itself (the service's pace), not a test's wait
                    finally:
                        with stand.lock:
                            stand.held_now -= 1
                if stand.http_wait:
                    self.send_response(429)
                    self.send_header("Retry-After", str(stand.http_wait))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    with stand.lock:
                        stand.requests.append({"http": 429})
                    return
                try:
                    req = json.loads(body)
                except ValueError:
                    req = {}
                with stand.lock:
                    ans = stand.answer(req)
                    stand.requests.append({"req": req, "answer": ans})
                    n = len(results)
                    results[n] = json.dumps(ans)
                self.send_response(302)
                self.send_header("Location", "%s/result/%d" % (stand.url.rsplit("/", 1)[0], n))   # whole, as Google's
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                # As Google's script.googleusercontent.com (tried 2026-12-18): a GET announcing a body that
                # isn't there (Content-Length above 0) is refused 400 - what the core's HTTPClient sends when
                # it follows the 302 itself; Content-Type alone, or Content-Length: 0, is answered.
                if int(self.headers.get("Content-Length") or 0) > 0:
                    with stand.lock:
                        stand.requests.append({"http": 400})
                    self.send_response(400)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    self.close_connection = True
                    return
                m = re.match(r"/result/(\d+)$", self.path)
                data = results.get(int(m.group(1))) if m else None
                if data is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                b = data.encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d/exec" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self

    def stop(self):
        if self.srv:
            from sim_ports import stop_server   # sim/ is on the path where this is used (web_ui.py)
            stop_server(self.srv)
