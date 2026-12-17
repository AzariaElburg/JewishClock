"""The parents' clock installs a version from the internet (the update feed), pressed as in Settings - Check
now, then Install now - over its own Wi-Fi, and checked (2026-11-27, 2.2.0 -> 2.2.1). One trip
(utils/ap_trip.py: this PC is cut off from the internet meanwhile, and always comes back); the clock itself
downloads over the home Wi-Fi.

    C:/pio3/jc_clean/venv/Scripts/python utils/parents_online_update.py --version 2.2.1

Then: the clock on that version with its trial over, every old setting value kept (parents_install.kept),
events identical, its own Wi-Fi password unchanged, the version's What's new page served and stamped.
Out: reference/visit-<date>/online-<version>/ (SUMMARY.txt, backups, status series).
"""
import argparse
import datetime
import gzip
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "utils"))
import ap_trip            # noqa: E402
import parents_install    # noqa: E402
import parents_visit      # noqa: E402


def post(base, path):
    req = urllib.request.Request(base + path, data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True, help="the version the feed offers")
    a = ap.parse_args()
    out = ROOT / "reference" / ("visit-" + datetime.date.today().isoformat()) / ("online-" + a.version)
    out.mkdir(parents=True, exist_ok=True)
    summary = out / "SUMMARY.txt"
    series = open(out / "status_series.jsonl", "a", encoding="utf-8")

    def say(ok, what, detail=""):
        line = "%s %-8s %s%s" % (time.strftime("%H:%M:%S"), "OK" if ok else "FAILED", what, ("  - " + detail) if detail else "")
        ap_trip.log(line)
        with open(summary, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        return ok

    def status(base):
        try:
            st = parents_install.jget(base, "/api/status")
        except Exception as e:
            st = {"error": str(e)}
        series.write(json.dumps({"t": time.strftime("%H:%M:%S"), "s": st}) + "\n")
        series.flush()
        return st

    def stay_on_clock(base, away):
        """The clock's restart drops its Wi-Fi; Windows may move to the home network - back, as a person would."""
        if ap_trip._connected_ssid() != ap_trip.CLOCK_AP:
            away[0] = away[0] or time.time()
            if time.time() - away[0] > 30:
                try:
                    ap_trip._join(ap_trip.CLOCK_AP, lambda: ap_trip._reachable(base + "/api/status"), 60)
                except RuntimeError as e:
                    ap_trip.log(str(e))
                away[0] = None
        else:
            away[0] = None

    with ap_trip.on_clock_ap() as base:
        st0 = status(base)
        b0 = parents_visit.backup(base)
        (out / "backup_before.json").write_text(json.dumps(b0, ensure_ascii=False), encoding="utf-8")
        pw0 = parents_install.jget(base, "/api/config").get("apPassword", "")
        say(True, "before: version %s, %d events, online: %s" % (st0.get("firmware"), len(b0.get("events", [])), st0.get("online")))

        code, body = post(base, "/api/update/check")
        say(code == 200, "Check now", "%s %s" % (code, body))
        t0, st = time.time(), {}
        while time.time() - t0 < 180:
            st = status(base)
            if (st.get("online") or {}).get("available") == a.version:
                break
            time.sleep(5)
        if not say((st.get("online") or {}).get("available") == a.version, "the clock found %s on the feed" % a.version,
                   json.dumps(st.get("online"))):
            return 1

        code, body = post(base, "/api/update/install")
        if not say(code == 200, "Install now", "%s %s" % (code, body)):
            return 1
        t0, last, away = time.time(), None, [None]
        while time.time() - t0 < 20 * 60:
            stay_on_clock(base, away)
            st = status(base)
            now = (st.get("firmware"), st.get("updateState"), (st.get("online") or {}).get("state"),
                   (st.get("online") or {}).get("message"), "error" in st)
            if now != last:
                ap_trip.log("at %+.0f s: %s" % (time.time() - t0, now))
                last = now
            if st.get("firmware") == a.version and st.get("updateState") == "ok":
                break
            if st.get("updateFailed") == a.version:
                break
            time.sleep(5)
        say(st.get("firmware") == a.version and st.get("updateState") == "ok", "the clock runs %s, trial over" % a.version,
            "after %.0f s: %s, %s, failed: %r" % (time.time() - t0, st.get("firmware"), st.get("updateState"), st.get("updateFailed")))
        time.sleep(30)   # the page files go in after the trial
        stay_on_clock(base, away)
        with urllib.request.urlopen(base + "/whats_new.html", timeout=30) as r:   # sent gzipped (sendWebFile)
            raw = r.read()
            wn = (gzip.decompress(raw) if r.headers.get("Content-Encoding") == "gzip" else raw).decode("utf-8", "replace")
        say('class="fwver">%s<' % a.version in wn, "What's new is on the clock, for %s" % a.version)

        b1 = parents_visit.backup(base)
        (out / "backup_after.json").write_text(json.dumps(b1, ensure_ascii=False), encoding="utf-8")
        c0, c1 = b0.get("config", {}), b1.get("config", {})
        changed = sorted(k for k in c0 if k not in parents_install.MAY_CHANGE and not parents_install.kept(c0[k], c1.get(k)))
        say(not changed, "settings kept", ("changed or gone: %s" % changed) if changed else "new keys: %s" % sorted(set(c1) - set(c0)))
        say(b1.get("events") == b0.get("events"), "events kept", "%d events" % len(b1.get("events", [])))
        pw1 = parents_install.jget(base, "/api/config").get("apPassword", "")
        say(pw1 == pw0 and c1.get("apPassword") == pw0, "the clock's own Wi-Fi password unchanged (the printed guide's)")
    print("\n" + summary.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
