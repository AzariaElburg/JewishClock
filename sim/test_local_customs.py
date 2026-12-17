"""
Local customs by place, on the screen (simulated time, 2026-12-12 - the user's decisions; include/LocalCustoms.h):
candle lighting 40 minutes before sunset inside Jerusalem, 30 inside Haifa and Zikhron Yaakov, Hebcal's own (20 in
Israel) everywhere else - "inside" = the city's municipal boundary (LocalCustomsAreas.h; the user: follow halacha,
Mevaseret Zion is not Jerusalem). The minutes are asked of the clock (/api/tunables, LOCAL_*_CANDLE_MINUTES), never
copied; the places on each side of every line are the ones utils/make_custom_areas.py checked the boundary with (one
list). Each place twice: as the user approved it, and only looked up from the internet address - both alike (the
user, 2026-12-12: "a clock's location is where it is, and according to it it displays things - all things"). The
measure: Hebcal's own candle time for the same spot and day (asked once, kept in the work folder): the clock's must
be (minutes - 20) earlier inside a city, the same outside.

    C:/pio3/jc_clean/venv/Scripts/python sim/test_local_customs.py      (after sim/build.py)
"""
import json
import re
import shutil
import subprocess
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from clock_facts import jcsim_tunables  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "utils"))
import web_files  # noqa: E402 - remove_tree: a work folder really gone, or an error
from local_dirs import SIM_EXE, SIM_WORK  # noqa: E402 - never a copy of these paths
import make_custom_areas  # noqa: E402 - the places on each side of every city's line: one list

ROOT = Path(__file__).resolve().parent.parent
WORK = SIM_WORK / "test_local_customs"
REFERENCE = SIM_WORK / "test_local_customs_hebcal"   # Hebcal's own answers, kept across runs
MOMENT = "2026-12-18 12:00:00"   # a Friday
HEBCAL_ISRAEL_MINUTES = 20       # Hebcal's own in Israel (hebcal.com/home/94/how-accurate-are-candle-lighting-times) - not the clock's
fails = []


def candle_time(tag, lat, lon, approved=True):
    """The candle time the clock shows at that place, in minutes after midnight (None: no candle slide).
    approved: the place as the user set or approved it; False = looked up from the internet address only."""
    for text in slide_texts(tag, lat, lon, approved, MOMENT):
        m = re.search(r"(\d\d):(\d\d)", text) if "Candles" in text else None
        if m:
            return int(m.group(1)) * 60 + int(m.group(2))
    return None


def hebcal_own_candles(lat, lon):
    """Hebcal's own candle time (no b=, Israel) at that spot on MOMENT's day, in minutes after midnight - asked as the
    clock asks (4 decimals, Israel on), kept in the work folder: a fixed day's answer doesn't change."""
    day = MOMENT[:10]
    keep = REFERENCE / ("%.4f_%.4f_%s.json" % (lat, lon, day))
    if not keep.exists():
        url = ("https://www.hebcal.com/hebcal?v=1&cfg=json&start=%s&end=%s&geo=pos&latitude=%.4f&longitude=%.4f"
               "&tzid=Asia/Jerusalem&c=on&i=on" % (day, day, lat, lon))
        req = urllib.request.Request(url, headers={"User-Agent": "JewishClock-test/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
        REFERENCE.mkdir(parents=True, exist_ok=True)
        keep.write_bytes(body)
    for item in json.loads(keep.read_text(encoding="utf-8")).get("items", []):
        if item.get("category") == "candles":
            hh, mm = item["date"][11:16].split(":")
            return int(hh) * 60 + int(mm)
    return None


def slide_texts(tag, lat, lon, approved, moment):
    """Every slide's text the clock shows in its first minute at that place and moment."""
    fs = WORK / tag / "fs"
    web_files.remove_tree(WORK / tag)
    shutil.copytree(ROOT / "Data", fs)
    (fs / "jewish_calendar_data.json").unlink(missing_ok=True)
    cfg = json.loads((fs / "config.json").read_text(encoding="utf-8"))
    cfg.update({"language": "he", "rotationMode": 0, "lat": lat, "lon": lon, "city": tag, "inIsrael": True,
                "tzid": "Asia/Jerusalem"})
    for p in cfg.get("places", []):
        if p.get("set"):
            p.update({"lat": lat, "lon": lon, "city": tag, "tzid": "Asia/Jerusalem", "confirmed": approved})
    (fs / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    out = WORK / tag / "out"
    subprocess.run([str(SIM_EXE), "--fs", str(fs), "--time", moment, "--seconds", "60", "--out", str(out),
                    "--instant-boot", "--http-cache", str(WORK / "http_cache")], capture_output=True)
    return [line.split("\t")[-1] for line in (out / "slides.txt").read_text(encoding="utf-8").splitlines()]


def check(what, ok, detail):
    print("  %s  %s%s" % ("ok  " if ok else "FAIL", what, "" if ok else "  -> %s" % (detail,)))
    if not ok:
        fails.append(what)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if not SIM_EXE.exists():
        sys.exit("build the screen simulator first: python sim/build.py")
    T = jcsim_tunables(SIM_EXE)
    clock_cities = sorted(k[len("LOCAL_"):-len("_CANDLE_MINUTES")] for k in T
                          if k.startswith("LOCAL_") and k.endswith("_CANDLE_MINUTES"))
    key = lambda name: re.sub(r"\W+", "_", name).upper()
    ours = {key(name): (ins, outs) for name, _q, ins, outs in make_custom_areas.CITIES}
    check("the clock names its cities (LOCAL_*_CANDLE_MINUTES)", bool(clock_cities), sorted(T)[:5])
    check("the same cities as the boundary script's", sorted(ours) == clock_cities, (sorted(ours), clock_cities))
    runs = []
    for c in clock_cities:
        for lat, lon, why in ours.get(c, ([], []))[0] + ours.get(c, ([], []))[1]:
            inside = (lat, lon, why) in ours[c][0]
            for approved in (True, False):
                runs.append((c, why, inside, approved, lat, lon))
    WORK.mkdir(parents=True, exist_ok=True)
    tag = lambda r: re.sub(r"\W+", "_", "%s_%s_%s" % (r[0], r[1], "approved" if r[3] else "looked_up"))
    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(lambda r: candle_time(tag(r), r[4], r[5], r[3]), runs))
    hhmm = lambda t: "none" if t is None else "%02d:%02d" % divmod(t, 60)
    for (c, why, inside, approved, lat, lon), shown in zip(runs, got):
        own = hebcal_own_candles(lat, lon)
        want = T["LOCAL_%s_CANDLE_MINUTES" % c] - HEBCAL_ISRAEL_MINUTES if inside else 0
        how = "approved" if approved else "only looked up"
        print("%s, %s (%s, %s): shown %s, Hebcal's own %s" % (c, why, "inside" if inside else "outside", how, hhmm(shown), hhmm(own)))
        check("%s, %s (%s): a candle time shown, and Hebcal's own known" % (c, why, how), None not in (shown, own), (shown, own))
        if None not in (shown, own):
            check("%s, %s (%s, %s): %d minutes earlier than Hebcal's own" % (c, why, "inside" if inside else "outside", how, want),
                  own - shown == want, own - shown)
    # Purim (the user, 2026-12-12: Hebcal's own names; Shushan Purim and the three-day Purim's Sunday only in Jerusalem -
    # the clock hides Hebcal's minor holidays elsewhere; approved or only looked up alike). 15 Adar 5786 = 4 Mar 2026; 16 Adar 5785 = 16 Mar 2025,
    # Sunday of a three-day Purim (Hebcal's "Purim Meshulash", in Israel). Hebcal's Hebrew names, as it sends them.
    jer, haifa = ours["JERUSALEM"][0][0], ours["HAIFA"][0][0]
    purim = [("15 Adar 5786", "2026-03-04 12:00:00", "שושן פורים"), ("16 Adar 5785, three-day Purim", "2025-03-16 12:00:00", "פורים משולש")]
    places = [("Jerusalem, approved", jer, True, True), ("Jerusalem, only looked up", jer, False, True),
              ("Haifa, approved", haifa, True, False), ("Haifa, only looked up", haifa, False, False)]
    runs = [(what, day, word, where, p, approved, shown) for what, day, word in purim for where, p, approved, shown in places]
    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(lambda r: slide_texts(re.sub(r"\W+", "_", r[0] + "_" + r[3]), r[4][0], r[4][1], r[5], r[1]), runs))
    for (what, day, word, where, _p, _a, shown), texts in zip(runs, got):
        has = any(word in t for t in texts)
        check("%s (%s), %s: %s" % (what, day[:10], where, "shown" if shown else "not shown"), has == shown,
              [t for t in texts if "פורים" in t] or texts[:6])
    print("local customs test: " + ("ALL CORRECT" if not fails else "%d FAILED" % len(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
