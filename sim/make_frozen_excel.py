"""A frozen Excel file (the user, 2026-12-03: next to the clock exporting and importing its own file, "a
frozen excel we know"): one Excel export made by a RELEASED version's simulator from made-up settings, events
and a picture, kept in sim/frozen/ with what that clock held when it made it:

    sim/frozen/excel-<version>.xlsx    the export (Both), exactly as that version's page made it
    sim/frozen/excel-<version>.json    {"version", "config": the Settings sheet's keys as the clock held them,
                                        "events": without "id", "pictures": {id: the picture's pixels (bmp_pixels_hash)},
                                        "networks": the made-up Wi-Fi networks (for the drill's world)}

resilience drill `frozen_excel` imports every one through today's page (events, then settings) and compares;
one today's version may not read (VersionRule.h) must be refused with its reason. Made once per release, from
its kept simulator build (sim/versions/<v>/) and its tag's page - never again for the same version: the file
not changing is the point. Made-up data only: these files go into git and the public copy.

    C:/pio3/jc_clean/venv/Scripts/python sim/make_frozen_excel.py VERSION     (at that release, from its own build)
"""
import io
import json
import os
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sim"))
sys.path.insert(0, str(ROOT / "utils"))
from local_dirs import LOCAL, SIM_VERSIONS  # noqa: E402
import web_files  # noqa: E402
from sim_ports import ports, no_real_feed  # noqa: E402
from time_relay import ensure_relay  # noqa: E402
from resilience import bmp16, bmp_pixels_hash  # noqa: E402 - the drills' BMP and its picture's fingerprint

FROZEN = ROOT / "sim" / "frozen"
WORK = LOCAL / "sim" / "frozen_make"
HOME, AP, CTL = ports("frozen")
BASE = "http://127.0.0.1:%d" % HOME

# Made up. Values away from the defaults where a mix-up between two settings would show.
NETWORKS = [{"ssid": "FrozenHome", "password": "frozen-sample-1"}, {"ssid": "FrozenCousins", "password": "frozen-sample-2"}]
# (no passwords here: the clock keeps them encrypted - given below as the page gives them, /api/config)
CONFIG = {"projectName": "FrozenClock", "setupComplete": True, "wifiLastNetwork": 0,
          "wifiSSID": NETWORKS[0]["ssid"], "wifiPassword": "", "wifiSSID2": NETWORKS[1]["ssid"], "wifiPassword2": "",
          "messageDwellSec": 6, "scrollSpeed": 3, "use24Hour": True}
# Each network's place, set: without one the clock looks it up from the internet address - this PC's real
# place (2026-12-03: the first file had it - caught by utils/clean/check.py). Jerusalem, as manual_shots.py.
JERUSALEM = {"set": True, "confirmed": True, "city": "Jerusalem", "country": "Israel", "countryCode": "IL",
             "lat": 31.7683, "lon": 35.2137, "tzid": "Asia/Jerusalem", "tzPOSIX": "IST-2IDT,M3.4.4/26,M10.5.0", "offsetSec": 7200}
CONFIG.update(places=[JERUSALEM, JERUSALEM, dict(JERUSALEM, set=False, confirmed=False, city="", country="", countryCode="",
                                                   lat=0, lon=0, tzid="", tzPOSIX="", offsetSec=0)],
              **{k: JERUSALEM[k] for k in ("city", "country", "lat", "lon", "tzid", "tzPOSIX")}, inIsrael=True)
FLIP = ("showFasts", "showRoshChodesh", "showHebrewYear", "showShabbatShalom", "showSpecialShabbat", "showLiturgical")


def events(picture):
    """Each kind of date the Events sheet carries (jM: 1 = Tishrei ... 6 = Adar / Adar I, 13 = Adar II)."""
    def ev(name, kind, **d):
        e = {"name": name, "type": kind, "hasG": False, "gD": 0, "gM": 0, "gY": 0, "afterSunset": False,
             "hasJ": False, "jD": 0, "jM": 0, "jYNum": 0, "jY": "", "icon": "", "image": "", "warn": 0}
        e.update(d)
        return e
    return [
        ev("Dana Frozen", "birthday", hasG=True, gD=14, gM=3, gY=1990, warn=2, icon="🎂"),
        ev("Yosef Frozen", "yahrzeit", hasJ=True, jD=10, jM=5, jYNum=5750, icon="🕯️"),
        ev("Purim Katan Frozen", "other", hasJ=True, jD=14, jM=13, jYNum=5784),
        ev("Lea Frozen", "birthday", hasG=True, gD=2, gM=11, gY=1975, hasJ=True, jD=28, jM=2, jYNum=5736, afterSunset=True),
        ev("Anniversary Frozen", "wedding", hasG=True, gD=29, gM=2, gY=0, warn=7, icon="💍"),
        ev("Yearless Frozen", "other", hasJ=True, jD=30, jM=3, image=picture),
        ev("שמחה קפואה", "birthday", hasG=True, gD=1, gM=1, gY=2001, icon="AB"),
    ]


def http(path, data=None, headers=None, timeout=30):
    if isinstance(data, (dict, list)):
        data = urllib.parse.urlencode({"body": json.dumps(data, ensure_ascii=False)}).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
    req = urllib.request.Request(BASE + path, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def ctl(path, data=b""):
    try:
        return urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d%s" % (CTL, path), data=data), timeout=5).read()
    except Exception:
        return b""


def settings_keys(xlsx):
    import openpyxl
    ws = openpyxl.load_workbook(xlsx, read_only=True)["Settings"]
    return [str(r[0]).strip() for r in ws.iter_rows(values_only=True) if r and r[0] and str(r[0]).strip()]


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    v = sys.argv[1]
    out_x, out_j = FROZEN / ("excel-%s.xlsx" % v), FROZEN / ("excel-%s.json" % v)
    if out_x.exists():
        sys.exit("%s exists - a frozen file is never made again" % out_x.name)
    exe = SIM_VERSIONS / v / "jcclock.exe"
    if not exe.exists():
        sys.exit("no simulator build of %s (%s)" % (v, exe))
    clean = ROOT.parent / "JewishClock_clean" / "Data" / "config.json"   # the blank sample settings (no family values)
    if not clean.exists():
        sys.exit("needs the clean copy's sample settings: %s" % clean)
    ensure_relay()
    ctl("/stop")
    time.sleep(2)
    web_files.remove_tree(WORK)
    tar = subprocess.run(["git", "archive", "v" + v, "Data"], cwd=ROOT, capture_output=True, check=True).stdout
    tarfile.open(fileobj=io.BytesIO(tar)).extractall(WORK / "tag")
    fs = WORK / "fs"
    web_files.stage(WORK / "tag" / "Data", fs)
    cfg = json.loads(clean.read_text(encoding="utf-8"))
    cfg.update(CONFIG)
    for k in FLIP:
        if k in cfg:
            cfg[k] = not cfg[k]
    (fs / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (fs / "events.json").write_text("[]", encoding="utf-8")
    no_real_feed(fs)
    (WORK / "state").mkdir(parents=True)   # its world: made by the simulator from these settings (as the clock reads them)
    log = open(WORK / "run.log", "wb")
    p = subprocess.Popen([str(exe), "--fs", str(fs), "--state", str(WORK / "state"), "--verbose",
                          "--home-port", str(HOME), "--ap-port", str(AP), "--control-port", str(CTL)],
                         stdout=log, stderr=subprocess.STDOUT, cwd=str(WORK), env=dict(os.environ, JC_TITLE="Frozen Excel " + v))
    def synced(s=180):
        for _ in range(s):
            try:
                if json.loads(http("/api/status")).get("synced"):
                    return True
            except Exception:
                pass
            time.sleep(1)
        sys.exit("the clock didn't sync - see %s" % (WORK / "run.log"))
    try:
        synced()
        # The Wi-Fi passwords: first the networks have them, then the clock is given them as the page does
        w = json.loads(ctl("/world", None))
        for n in w["networks"]:
            n["password"] = next(x["password"] for x in NETWORKS if x["ssid"] == n["ssid"])
        ctl("/world", json.dumps(w).encode())
        http("/api/config", {"wifiPassword": NETWORKS[0]["password"], "wifiPassword2": NETWORKS[1]["password"]})
        time.sleep(5)
        synced()
        held_cfg = json.loads(http("/api/backup"))["config"]
        if held_cfg.get("wifiPassword") in ("", NETWORKS[0]["password"]):
            sys.exit("the clock didn't keep the Wi-Fi password encrypted")
        if held_cfg.get("city") != JERUSALEM["city"] or any(p.get("city") not in ("", JERUSALEM["city"]) for p in held_cfg.get("places", [])):
            sys.exit("the clock has another place than the made-up one (looked up from this PC?): %s" % held_cfg.get("city"))
        boundary = "----frozen"
        body = (("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"picture.bmp\"\r\n"
                 "Content-Type: image/bmp\r\n\r\n") % boundary).encode() + bmp16(72, 96, 11) + ("\r\n--%s--\r\n" % boundary).encode()
        pic = json.loads(http("/api/images/upload", body, {"Content-Type": "multipart/form-data; boundary=" + boundary}))["id"]
        evs = events(pic)
        said = http("/api/events/import?madeBy=" + urllib.parse.quote(v), evs)
        held = json.loads(http("/api/events/list"))
        if len(held) != len(evs):
            sys.exit("the clock kept %d of %d events: %s" % (len(held), len(evs), said[:300]))
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            b = pw.chromium.launch(channel="msedge", headless=True)
            pg = b.new_context(accept_downloads=True).new_page()
            pg.goto(BASE + "/", wait_until="load")
            # (2.2.1's file, made 2026-12-03 from a page without this mark, waited for its events instead - not needed since)
            pg.wait_for_function("document.documentElement.dataset.ready === '1'", timeout=60000)
            pg.click("button.rail-item[data-view=settings]")
            pg.click("#scope-both")
            with pg.expect_download(timeout=120000) as dl:
                pg.click("button:has-text('Export')")
            FROZEN.mkdir(exist_ok=True)
            dl.value.save_as(str(out_x))
            b.close()
        config = json.loads(http("/api/backup"))["config"]
        keys = settings_keys(out_x)
        pictures = {i["id"]: bmp_pixels_hash(http("/api/images/get?id=" + urllib.parse.quote(i["id"])))
                    for i in json.loads(http("/api/images/list"))}
        out_j.write_text(json.dumps({"version": v, "made": time.strftime("%Y-%m-%d"),
                                     "config": {k: config[k] for k in keys if k in config},
                                     "events": [{k: x for k, x in e.items() if k != "id"} for e in held],
                                     "pictures": pictures,
                                     "networks": NETWORKS},
                                    ensure_ascii=False, indent=1), encoding="utf-8")
        print("made %s (%d bytes) and %s: %d settings, %d events, %d picture(s)" % (
            out_x.name, out_x.stat().st_size, out_j.name, len(keys), len(held), len(pictures)))
    finally:
        ctl("/stop")
        time.sleep(2)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)


if __name__ == "__main__":
    main()
