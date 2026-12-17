"""
The USB rescue tool (utils/rescue/usb_rescue.py), everything but the USB cable itself:

- the chip's parts: the partition table the firmware build makes, which firmware slot
  runs (otadata as ESP-IDF writes it - its checksum checked against ESP-IDF's known
  value), the version marker in a real firmware.bin;
- picking the clock program for a version (exact, older of the same major, none);
- the whole tool, for the family's version and for this build: a clock's files (their
  version's page files, this project's settings, events and pictures, and a file the
  clock set aside as unreadable) -> a LittleFS image as on the chip -> the tool run on
  that image as the family would run it (it starts the clock program, the test exports
  "Both" in its page as a person would, the tool copies the file from Downloads) ->
  every file came out byte for byte, the unreadable one named in about.txt, and the
  Excel file is the same, part for part, as the one the same version exports on the
  original files. The rescue clock asked no time server and downloaded nothing; its
  work folder (with the networks the simulator wrote) is gone afterwards.

    C:/pio3/jc_clean/venv/Scripts/python sim/test_usb_rescue.py [--only family|this] [--exe the built tool]

Reading over USB (esptool) needs a clock on the cable: not tested here.
"""
import io
import os
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sim"))
sys.path.insert(0, str(ROOT / "utils"))
sys.path.insert(0, str(ROOT / "utils" / "rescue"))
import usb_rescue as R  # noqa: E402
import web_files  # noqa: E402
from sim_ports import ports  # noqa: E402
from start_clock import rmtree  # noqa: E402  (read-only files from git too)
from local_dirs import FIRMWARE_BUILD, CODE_TREE  # noqa: E402 - the pass's firmware and code (quick timers: another copy)

PY = "C:/pio3/jc_clean/venv/Scripts/python"
OUT = Path("C:/pio3/jc_clean/sim/test_usb_rescue")
from local_dirs import SIM_VERSIONS as VERSIONS  # noqa: E402
FAILED = []
EXE = [None]   # --exe PATH: the built tool (make_rescue_tool.py) instead of usb_rescue.py, with its own clock programs


def check(name, ok, evidence=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "  -- %s" % (evidence,)), flush=True)
    if not ok:
        FAILED.append(name)


# ── The chip's parts ────────────────────────────────────────────────────────────
def ota_entry(seq, state=2):
    e = struct.pack("<I", seq) + b"\xff" * 20 + struct.pack("<I", state)
    return e + struct.pack("<I", zlib.crc32(e[:4], 0xFFFFFFFF))


def otadata(*entries):
    blob = bytearray(b"\xff" * 0x2000)
    for i, e in enumerate(entries):
        if e:
            blob[i * 0x1000:i * 0x1000 + 32] = e
    return bytes(blob)


def chip_parts():
    parts_bin = FIRMWARE_BUILD / "esp32s3" / "partitions.bin"
    parts = R.parse_partitions(parts_bin.read_bytes())
    data = R.data_partition(parts)
    csv = (ROOT / "partitions_forClock.csv").read_text()
    want = next(l.split(",") for l in csv.splitlines() if l.strip().startswith("spiffs"))
    check("partition table: the data storage where partitions_forClock.csv puts it",
          data and data["offset"] == int(want[3], 16) and data["size"] == int(want[4], 16), (data, want))
    check("partition table: two firmware slots", len(R.app_slots(parts)) == 2, R.app_slots(parts))
    check("otadata: ESP-IDF's checksum (sequence 1 = 0x4743989A)", ota_entry(1)[28:32] == bytes.fromhex("9a984347"), ota_entry(1).hex())
    cases = [("erased", otadata(), 0), ("sequence 1", otadata(ota_entry(1)), 0), ("sequence 2", otadata(ota_entry(1), ota_entry(2)), 1),
             ("sequence 3 in the second sector", otadata(ota_entry(2), ota_entry(3)), 0),
             ("newer entry a failed trial (aborted)", otadata(ota_entry(1), ota_entry(2, state=4)), 0),
             ("newer entry with a wrong checksum", otadata(ota_entry(1), ota_entry(2)[:28] + b"\0\0\0\0"), 0)]
    for name, blob, slot in cases:
        check("which firmware runs: %s -> slot %d" % (name, slot), R.running_slot(blob, 2) == slot, R.running_slot(blob, 2))
    fw = (FIRMWARE_BUILD / "esp32s3" / "firmware.bin").read_bytes()
    want_v = (CODE_TREE / "src" / "Version.cpp").read_text().split('FIRMWARE_VERSION[] = "')[1].split('"')[0]
    check("the version marker in firmware.bin", R.find_version(fw) == want_v, (R.find_version(fw), want_v))
    av = {"2.2.0": 1, "2.2.1": 1, "2.3.0": 1}
    for v, want_b in (("2.2.1", "2.2.1"), ("2.2.1-67-gdb4f684", "2.2.1"), ("2.2.5", "2.2.1"), ("2.4.0", "2.3.0"), ("2.1.2", "2.3.0"), ("3.0.0", None), (None, None)):
        check("clock program for a clock at %s: %s" % (v, want_b), R.pick_build(v, av)[0] == want_b, R.pick_build(v, av))


# ── The whole tool ──────────────────────────────────────────────────────────────
def tag_data(version, dest):
    import tarfile
    tar = subprocess.run(["git", "archive", "v" + version, "Data"], cwd=ROOT, capture_output=True, check=True).stdout
    tarfile.open(fileobj=io.BytesIO(tar)).extractall(dest)
    return dest / "Data"


def clock_files(page_data, dest):
    web_files.stage(page_data, dest)
    for f in ("config.json", "events.json"):
        shutil.copy2(ROOT / "Data" / f, dest / f)
    for d in ("images", "custom"):
        if (ROOT / "Data" / d).is_dir():
            shutil.copytree(ROOT / "Data" / d, dest / d, dirs_exist_ok=True)
    (dest / "unreadable").mkdir()
    (dest / "unreadable" / "events.json").write_bytes(b'{"events": [ cut off')   # as FileTools::setAside() keeps one


def littlefs_image(folder):
    import littlefs
    fs = littlefs.LittleFS(block_size=4096, block_count=0x3E0000 // 4096, read_size=1, prog_size=1)
    for p in sorted(folder.rglob("*")):
        rel = "/" + p.relative_to(folder).as_posix()
        if p.is_dir():
            fs.makedirs(rel, exist_ok=True)
        else:
            with fs.open(rel, "wb") as h:
                h.write(p.read_bytes())
    return bytes(fs.context.buffer)


def export_both(url, dest):
    """Settings > Both > Export in the clock's page, as a person; the file saved in dest."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge")   # as web_ui.py: the installed Edge
        pg = b.new_page()
        pg.goto(url, wait_until="load")
        pg.wait_for_function("typeof events !== 'undefined' && events.length > 0 && el('cfg-name').value !== ''", timeout=60000)
        pg.click("button.rail-item[data-view=settings]")
        pg.click("#scope-both")
        with pg.expect_download(timeout=60000) as dl:
            pg.click("button:has-text('Export')")
        f = Path(dest) / dl.value.suggested_filename
        dl.value.save_as(str(f))
        b.close()
    return f


def xlsx_parts(f):
    with zipfile.ZipFile(f) as z:
        return {n: z.read(n) for n in z.namelist()}


def whole_tool(label, version, exe, page_data):
    d = OUT / label
    rmtree(d)
    src, builds, dl, tmp, out = d / "source", d / "builds" / version, d / "downloads", d / "tmp", d / "out"
    for x in (builds, dl, tmp):
        x.mkdir(parents=True)
    clock_files(page_data, src)
    shutil.copy2(exe, builds / "jcclock.exe")

    # The clock as it was: it ran on these files (and wrote what a clock writes - its own Wi-Fi's
    # password made at its first start, its log...), its export is the reference, and its files
    # afterwards are what the chip holds.
    ref = R.RescueClock(exe, src, d / "source_clock", ports("rescue_source"))   # the same world and time as the rescue clock
    try:
        check("%s: the clock on the original files starts" % label, bool(ref.wait_up()))
        ref_xlsx = export_both(ref.url, d)
    finally:
        ref.stop()
    src = d / "source_clock" / "fs"
    (d / "clock-data.bin").write_bytes(littlefs_image(src))

    # The tool, as the family would run it
    tool = [EXE[0]] if EXE[0] else [PY, str(ROOT / "utils" / "rescue" / "usb_rescue.py")]
    p = subprocess.Popen(tool + ["--image", str(d / "clock-data.bin"), "--version", version,
                          "--out", str(out), "--no-browser"] + ([] if EXE[0] else ["--builds", str(d / "builds")]) + [   # the .exe: its own clock programs
                          "--ports", ",".join(map(str, ports("rescue"))), "--downloads", str(dl), "--once"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=dict(os.environ, TMP=str(tmp), TEMP=str(tmp)))
    lines, url = [], None
    for line in p.stdout:
        lines.append(line.rstrip())
        if line.startswith("The clock's page: "):
            url = line.split(": ", 1)[1].strip()
            break
    check("%s: the tool starts the clock's program and names its page" % label, bool(url), "\n".join(lines))
    if not url:
        p.kill()
        return
    st = R.get_json(url + "api/status")
    check("%s: the rescue clock is version %s" % (label, version), st.get("firmware") == version, st.get("firmware"))
    world = R.get_json("http://127.0.0.1:%d/world" % ports("rescue")[2])
    check("%s: the rescue clock is on its own network with every download, update check and email cut (sim_wifi.cpp 'blocked')" % label,
          "http" in world.get("blocked", []) and world.get("networks"), world.get("blocked"))
    check("%s: ... its time from the PC (its page needs one)" % label, R.get_json(url + "api/status").get("synced") is True)
    check("%s: ... its work folder in the temporary folder while it runs" % label, bool(list(tmp.glob("jc-rescue-*"))), list(tmp.iterdir()))
    export_both(url, dl)
    rest, _ = p.communicate(timeout=60)
    lines += rest.splitlines()
    check("%s: the tool finished after copying the Excel file" % label, p.returncode == 0, "\n".join(lines[-8:]))

    got = sorted(f for f in out.glob("JewishClock-*.xlsx"))
    check("%s: the Excel file is in the rescue folder" % label, len(got) == 1, list(out.iterdir()))
    if got:
        a, b = xlsx_parts(ref_xlsx), xlsx_parts(got[0])
        diff = sorted(n for n in set(a) | set(b) if a.get(n) != b.get(n))
        check("%s: the Excel file is the one the clock exports, part for part (%d parts)" % (label, len(a)), not diff, diff)
    want = {"/" + f.relative_to(src).as_posix(): f.read_bytes() for f in src.rglob("*") if f.is_file()}
    have = {"/" + f.relative_to(out / "clock-files").as_posix(): f.read_bytes() for f in (out / "clock-files").rglob("*") if f.is_file()}
    bad = sorted(n for n in set(want) | set(have) if want.get(n) != have.get(n))
    check("%s: every file came out byte for byte (%d)" % (label, len(want)), not bad, bad[:10])
    about = (out / "about.txt").read_text(encoding="utf-8")
    check("%s: about.txt names the file the clock set aside" % label, "could not read" in about and "/unreadable/events.json" in about, about[-300:])
    check("%s: the rescue clock's work folder is gone" % label, not list(tmp.glob("jc-rescue-*")), list(tmp.iterdir()))
    check("%s: the raw storage is kept" % label, (out / "clock-data.bin").read_bytes() == (d / "clock-data.bin").read_bytes())


def main():
    only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
    if "--exe" in sys.argv:
        EXE[0] = sys.argv[sys.argv.index("--exe") + 1]
    OUT.mkdir(parents=True, exist_ok=True)
    if not only:
        chip_parts()
    if only in (None, "family"):
        fam = (ROOT / "sim" / "family_version.txt").read_text().strip()
        rmtree(OUT / ("tag_" + fam))
        whole_tool("family", fam, VERSIONS / fam / "jcclock.exe", tag_data(fam, OUT / ("tag_" + fam)))
    if only in (None, "this"):
        r = subprocess.run([PY, str(ROOT / "sim" / "build_clock.py"), "--rescue"], capture_output=True, text=True)
        check("this build: the rescue build (no simulator-only secrets)", r.returncode == 0, r.stdout[-500:] + r.stderr[-500:])
        line = next((l for l in r.stdout.splitlines() if "rescue build, version" in l or "reused" in l), "")
        exe = Path(line.split("OK: ", 1)[1].split(" (")[0]) if "OK: " in line else None
        v = R.find_version(exe.read_bytes()) if exe and exe.exists() else None
        if v:
            import make_rescue_tool
            lk = make_rescue_tool.leaks(exe.read_bytes())
            check("this build: the rescue program holds no full path and not this PC's user name", not lk, lk[:5])
            whole_tool("this", v, exe, ROOT / "Data")
    print("\nusb rescue test: %d failed" % len(FAILED) + ("".join("\n  " + f for f in FAILED)))
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
