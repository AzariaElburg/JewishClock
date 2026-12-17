"""A test's own reference from an outside service (Hebcal's converter, its calendar...): asked by the PC, not the
clock - so a connection the PC's internet dropped is not the clock's failure (2026-12-05, loop 3, words pass: a TLS
handshake to hebcal.com cut off - Python on Windows then says "[Errno 2] No such file or directory" - and
test_random_moments ended with a traceback, the clock never in question).

One helper for every such request: tried again when the connection fails (waits growing), a server's "wait"
(429/503 + Retry-After) obeyed, any other answer is the answer - an HTTP error fails at once, said with its code.
Never for what the clock itself asks or answers: those failures are what the tests are there to catch."""
import json
import time
import urllib.error
import urllib.request

# === TUNABLES ===
RETRY_WAITS_S = (5, 15, 45)    # between tries after a failed connection: ~1 min in all, past a brief drop
RETRY_AFTER_MAX_S = 120        # a server's "wait" obeyed up to this long; longer = failed, saying so


class ReferenceUnreachable(Exception):
    pass


def get_json(url, user_agent):
    """The service's JSON answer for url, or ReferenceUnreachable saying what happened on each try."""
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    tried = []
    for wait_s in RETRY_WAITS_S + (None,):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            after = e.headers.get("Retry-After") if e.code in (429, 503) else None
            if after is None or not after.strip().isdigit() or int(after) > RETRY_AFTER_MAX_S or wait_s is None:
                raise ReferenceUnreachable("%s answered HTTP %d%s (tries: %s)" % (
                    url.split("/")[2], e.code, ", wait %ss" % after if after else "", "; ".join(tried) or "none before"))
            tried.append("HTTP %d, waited %ss" % (e.code, after))
            print("  (reference %s: HTTP %d - waiting %s s as it asks)" % (url.split("/")[2], e.code, after), flush=True)
            time.sleep(int(after))
        except (urllib.error.URLError, OSError) as e:   # no answer at all: the connection
            reason = getattr(e, "reason", e)
            tried.append("%s: %s" % (type(reason).__name__, reason))
            if wait_s is None:
                break
            print("  (reference %s: no answer - %s: %s; again in %d s)" % (url.split("/")[2], type(reason).__name__, reason, wait_s), flush=True)
            time.sleep(wait_s)
    raise ReferenceUnreachable("%s: no answer after %d tries (%s)" % (url.split("/")[2], len(tried), "; ".join(tried)))
