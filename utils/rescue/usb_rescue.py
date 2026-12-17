"""
JewishClock USB rescue - copies everything off a clock over its USB cable, read-only,
and makes the same Excel backup the clock's page exports (importable on a reset clock).

For when the clock's page can't be reached. The clock is only READ: nothing on it is
written or erased (esptool's read commands only), and it restarts as usual afterwards.

What it makes (a dated folder on the Desktop):
    clock-data.bin      the clock's whole data storage, byte for byte (the safest copy)
    clock-files/        every file in it - settings, events, pictures, log, and the files
                        the clock could not read and set aside (unreadable/)
    about.txt           the clock's version, what was read, the list of files
    JewishClock-Both-<date>.xlsx   the Excel backup, once exported in the page

How the Excel file is made: the clock's own program runs here on the PC (the simulator
build of the SAME version, bundled in this tool), on a copy of the files, with no network
at all; the clock's own page exports it, as on the clock. One export code, the page's -
nothing here writes Excel. Same version on purpose: a clock refuses a backup made by a
newer version than its own (include/VersionRule.h). A clock whose version this tool
doesn't carry: the nearest older one of the same major version is used and said; none
of the same major: the files are copied, no Excel file.

    usb_rescue.exe                      find the clock, read it, export
    usb_rescue.exe --port COM5          that port
    usb_rescue.exe --image FILE --version 2.2.1   from a saved clock-data.bin (no board)

Built by utils/rescue/make_rescue_tool.py (each release); tested by sim/test_usb_rescue.py.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import webbrowser
import zlib
from pathlib import Path

if not getattr(sys, "frozen", False):   # the tool's .exe carries it (make_rescue_tool.py)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "sim"))
import time_relay  # noqa: E402  (the PC's time for the clock program, as for the test clocks)

# === TUNABLES ===
BAUD_FAST = 921600          # after connecting at the ROM's 115200 (CLAUDE.md: CP2102 runs 921600)
VERSION_SCAN_STEP_BYTES = 0x40000   # the firmware is read in pieces until its version marker shows
VERSION_SCAN_MAX_BYTES = 0x300000   # (2.2.1: the marker at ~440 KB; firmware ~2 MB)
CLOCK_START_S = 90          # the clock program answering its page after its start
SERIAL_VIDS = {0x10C4: "CP210x", 0x1A86: "CH34x", 0x303A: "Espressif", 0x0403: "FTDI"}

PART_MAGIC = 0x50AA
TYPE_APP, TYPE_DATA = 0, 1
SUB_OTA, SUB_SPIFFS, SUB_LITTLEFS = 0x00, 0x82, 0x83
OTA_INVALID, OTA_ABORTED = 3, 4
VERSION_MARKER = re.compile(rb"JCVER=([0-9A-Za-z.+\-]{1,40});")


def say(*a):
    print(*a, flush=True)


# ── What is on the chip ─────────────────────────────────────────────────────────
def parse_partitions(blob):
    """The partition table (flash 0x8000): [{name, type, subtype, offset, size}]."""
    out = []
    for i in range(0, len(blob) - 31, 32):
        magic, ptype, sub, off, size = struct.unpack_from("<HBBII", blob, i)
        if magic != PART_MAGIC:
            break
        name = blob[i + 12:i + 28].split(b"\0")[0].decode("ascii", "replace")
        out.append({"name": name, "type": ptype, "subtype": sub, "offset": off, "size": size})
    return out


def data_partition(parts):
    for p in parts:
        if p["type"] == TYPE_DATA and p["subtype"] in (SUB_SPIFFS, SUB_LITTLEFS):
            return p
    return None


def app_slots(parts):
    return sorted((p for p in parts if p["type"] == TYPE_APP and 0x10 <= p["subtype"] < 0x20), key=lambda p: p["subtype"])


def running_slot(otadata, n_slots):
    """Which app slot the bootloader starts, as ESP-IDF decides it: the valid otadata
    entry with the highest sequence number, slot (seq - 1) % n; none = the first slot.
    An entry marked invalid/aborted (a failed trial) doesn't count."""
    best = None
    for i in range(2):
        e = otadata[i * 0x1000:i * 0x1000 + 32]
        if len(e) < 32:
            continue
        seq, = struct.unpack_from("<I", e, 0)
        state, crc = struct.unpack_from("<II", e, 24)
        # ESP-IDF: esp_rom_crc32_le(UINT32_MAX, &seq, 4) = zlib's crc32 started at 0xFFFFFFFF (seq 1 -> 0x4743989A)
        if seq in (0, 0xFFFFFFFF) or crc != zlib.crc32(e[:4], 0xFFFFFFFF):
            continue
        if state in (OTA_INVALID, OTA_ABORTED):
            continue
        if best is None or seq > best:
            best = seq
    return 0 if best is None or n_slots == 0 else (best - 1) % n_slots


def find_version(firmware):
    m = VERSION_MARKER.search(firmware)
    return m.group(1).decode("ascii") if m else None


def extract(image, dest):
    """Every file of the clock's LittleFS image into dest; returns their paths ('/a/b')."""
    import littlefs
    fs = littlefs.LittleFS(block_size=4096, block_count=len(image) // 4096, read_size=1, prog_size=1, mount=False)
    fs.context.buffer = bytearray(image)
    fs.mount()
    got = []
    for root, _dirs, files in fs.walk("/"):
        for f in files:
            src = (root.rstrip("/") + "/" + f)
            out = Path(dest) / src.lstrip("/")
            out.parent.mkdir(parents=True, exist_ok=True)
            with fs.open(src, "rb") as h:
                out.write_bytes(h.read())
            got.append(src)
    return sorted(got)


# ── Reading over USB (read-only) ────────────────────────────────────────────────
def candidate_ports(port):
    if port:
        return [port]
    from serial.tools import list_ports
    ports = list(list_ports.comports())
    known = [p.device for p in ports if p.vid in SERIAL_VIDS]
    return known or [p.device for p in ports]


def read_clock(port):
    """Connects (the clock restarts into its download mode - nothing is written), reads
    the partition table, which firmware runs, its version and the data storage."""
    from esptool import cmds
    tried = []
    for p in candidate_ports(port):
        say("Looking for the clock on %s ..." % p)
        try:
            esp = cmds.detect_chip(p, 115200)
        except Exception as e:   # not an ESP32 there, or the port is busy
            tried.append("%s: %s" % (p, str(e).splitlines()[0] if str(e) else type(e).__name__))
            continue
        try:
            say("Found %s on %s." % (esp.CHIP_NAME, p))
            esp = cmds.run_stub(esp)
            try:
                esp.change_baud(BAUD_FAST)
            except Exception:
                say("(staying at the slower speed)")
            cmds.attach_flash(esp)
            parts = parse_partitions(cmds.read_flash(esp, 0x8000, 0xC00, no_progress=True))
            data = data_partition(parts)
            if not data:
                raise SystemExit("This chip has no data storage partition - is it a JewishClock?")
            slots = app_slots(parts)
            ota = next((q for q in parts if q["type"] == TYPE_DATA and q["subtype"] == SUB_OTA), None)
            slot = running_slot(cmds.read_flash(esp, ota["offset"], ota["size"], no_progress=True) if ota else b"", len(slots))
            version, fw = None, b""
            if slots:
                app = slots[slot]
                say("Reading which version it runs ...")
                while version is None and len(fw) < min(app["size"], VERSION_SCAN_MAX_BYTES):
                    fw += cmds.read_flash(esp, app["offset"] + len(fw), VERSION_SCAN_STEP_BYTES, no_progress=True)
                    version = find_version(fw[-VERSION_SCAN_STEP_BYTES - 64:])
            say("Reading the clock's data storage (%d KB, about a minute) ..." % (data["size"] // 1024))
            image = cmds.read_flash(esp, data["offset"], data["size"])
            return {"port": p, "chip": esp.CHIP_NAME, "partitions": parts, "slot": slot, "version": version, "image": image}
        finally:
            try:
                cmds.reset_chip(esp, "hard-reset")   # the clock starts again as usual
            except Exception:
                pass
            try:
                esp._port.close()
            except Exception:
                pass
    raise SystemExit("No clock found. Is the USB cable connected (a data cable, not a charging-only one)?\n"
                     "Is something else using the port (a serial monitor)?\n  " + "\n  ".join(tried or ["no serial ports"]))


# ── Which clock program ─────────────────────────────────────────────────────────
def vtuple(v):
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", v or "")
    return tuple(int(x) for x in m.groups()) if m else None


def pick_build(version, available):
    """(build, note): the bundled clock program for this clock's version. Exact; else the
    newest one not newer of the same major (a backup it makes is importable on the clock's
    version); else the newest of the same major (this tool is older than the clock);
    else (None, why)."""
    if version in available:
        return version, ""
    want = vtuple(version)
    if not want:
        return None, "the clock's version could not be read"
    same = sorted((vtuple(v), v) for v in available if vtuple(v) and vtuple(v)[0] == want[0])
    if not same:
        return None, "this tool has no clock program of version %d.x" % want[0]
    older = [v for t, v in same if t <= want]
    if older:
        return older[-1], "the clock runs %s, this tool carries %s - used instead" % (version, older[-1])
    return same[-1][1], ("the clock runs %s, newer than this tool (%s) - a newer rescue tool may be needed "
                         "if the backup is refused" % (version, same[-1][1]))


def bundled_builds(builds_dir):
    d = Path(builds_dir)
    return {p.parent.name: p for p in d.glob("*/jcclock.exe")} if d.is_dir() else {}


# ── Running it ──────────────────────────────────────────────────────────────────
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def get_json(url, timeout=3):
    return json.loads(urllib.request.urlopen(url, timeout=timeout).read())


class RescueClock:
    """The clock's program on a copy of its files, cut off from the internet: it joins its
    own home network as usual (the simulator makes it from the clock's settings -
    sim_wifi.cpp simDefaultWorld), but every download, update check and email is
    "blocked" (sim_wifi.cpp: "http"), so it sends nothing anywhere. Its time comes from
    the PC (sim/time_relay.py, as the test clocks' - the simulator hands every time
    question to it): without a time the clock serves only "initializing" instead of its
    page. Its page is on the home network's port (without a network the clock is in setup
    mode, its page only through its own Wi-Fi). The work folder (the simulator writes the
    networks there) is deleted afterwards."""
    BLOCKED = ["http"]

    def __init__(self, exe, files, work, ports=None):
        self.work = Path(work)
        self.fs, self.state = self.work / "fs", self.work / "state"
        shutil.copytree(files, self.fs)
        self.state.mkdir(parents=True)
        (self.state / "world.json").write_text(json.dumps({"networks": [], "blocked": self.BLOCKED}), encoding="utf-8")
        shutil.copy2(exe, self.work / "jcclock.exe")
        self.home, self.ap, self.ctl = ports or (free_port(), free_port(), free_port())   # tests: sim/sim_ports.py's
        self.url = "http://127.0.0.1:%d/" % self.home
        self.log = open(self.work / "run.log", "wb")
        relay = time_relay.ensure_relay(stand_ins=False)   # the PC's time only: no test stand-in on the family's laptop
        self.p = subprocess.Popen([str(self.work / "jcclock.exe"), "--fs", str(self.fs), "--state", str(self.state),
                                   "--home-port", str(self.home), "--ap-port", str(self.ap), "--control-port", str(self.ctl)],
                                  cwd=str(self.work), stdout=self.log, stderr=subprocess.STDOUT,
                                  env=dict(os.environ, JC_TITLE="Rescue", JC_NTP_RELAY=str(relay)),
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def wait_up(self):
        """The clock's status once it has its time (its page shows "initializing" until then)."""
        end = time.time() + CLOCK_START_S
        while time.time() < end:
            if self.p.poll() is not None:
                return None
            try:
                st = get_json(self.url + "api/status")
                if st.get("synced"):
                    return st
            except Exception:
                pass
            time.sleep(0.5)
        return None

    def screen(self):
        try:
            s = get_json("http://127.0.0.1:%d/state" % self.ctl)
            return s.get("screen")
        except Exception:
            return None

    def stop(self):
        try:
            urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/stop" % self.ctl, data=b""), timeout=5)
        except Exception:
            pass
        try:
            self.p.wait(10)
        except Exception:
            self.p.kill()
        self.log.close()


def downloads_dir():
    try:   # the user's real Downloads folder (it can be moved)
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as k:
            return Path(winreg.QueryValueEx(k, "{374DE290-123F-4565-9164-39C4925E467B}")[0])
    except Exception:
        return Path.home() / "Downloads"


def default_out():
    desk = Path.home() / "Desktop"
    if not desk.is_dir():
        od = os.environ.get("OneDrive")
        desk = Path(od) / "Desktop" if od and (Path(od) / "Desktop").is_dir() else Path.cwd()
    return desk / ("JewishClock rescue " + datetime.datetime.now().strftime("%Y-%m-%d %H-%M"))


def write_about(out, info, files, build, note):
    lines = ["JewishClock rescue, %s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
             "Read from: %s" % info.get("source"),
             "Clock version: %s" % (info.get("version") or "not readable"),
             "Running firmware slot: %s" % info.get("slot", "-"),
             "Clock program used for the Excel file: %s%s" % (build or "none", (" (" + note + ")") if note else ""),
             "", "Partitions:"]
    for p in info.get("partitions", []):
        lines.append("  %-10s type %d/%#04x at %#08x, %d KB" % (p["name"], p["type"], p["subtype"], p["offset"], p["size"] // 1024))
    unread = [f for f in files if f.startswith("/unreadable/")]
    lines += ["", "Files (%d):" % len(files)] + ["  " + f for f in files]
    if unread:
        lines += ["", "Files the clock could not read and set aside (%d) - in clock-files/unreadable/:" % len(unread)] + ["  " + f for f in unread]
    (out / "about.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def watch_export(clock, since, out, dl, once=False):
    """Shows the clock's screen when it changes (a code it asks for is shown there) and
    copies a new JewishClock-*.xlsx from Downloads (dl) into the rescue folder - until
    Enter is pressed (once: until the first file is copied)."""
    seen_screen, got = None, None
    say("")
    say("When the Excel file is saved, it is copied here as well. Press Enter here to finish.")
    import threading
    done = threading.Event()
    if not once:
        threading.Thread(target=lambda: (input(), done.set()), daemon=True).start()
    while not done.is_set():
        scr = clock.screen()
        if scr and scr != seen_screen:
            seen_screen = scr
            say("The clock's screen shows: %s" % scr)
        for f in dl.glob("JewishClock-*.xlsx") if dl.is_dir() else []:
            if f.stat().st_mtime >= since and f.name != (got.name if got else None):
                time.sleep(1)   # the browser finishing the file
                shutil.copy2(f, out / f.name)
                got = f
                say("Copied: %s" % (out / f.name))
                if once:
                    done.set()
        if clock.p.poll() is not None:
            say("The clock program stopped (see run.log).")
            break
        done.wait(1)
    return got


def main(argv=None):
    ap = argparse.ArgumentParser(description="Copy everything off a JewishClock over USB (read-only) and make its Excel backup.")
    ap.add_argument("--port", help="the serial port (found by itself otherwise)")
    ap.add_argument("--image", help="a saved clock-data.bin instead of a clock")
    ap.add_argument("--version", help="with --image: the clock's version")
    ap.add_argument("--out", help="the rescue folder (default: on the Desktop)")
    ap.add_argument("--builds", help="the clock programs (default: bundled)")
    ap.add_argument("--no-browser", action="store_true", help="start the clock program, don't open the page")
    ap.add_argument("--files-only", action="store_true", help="copy the files only, no Excel file")
    # sim/test_usb_rescue.py: sim_ports.py's ports, its own Downloads folder, done after one file
    ap.add_argument("--ports", help=argparse.SUPPRESS)
    ap.add_argument("--downloads", help=argparse.SUPPRESS)
    ap.add_argument("--once", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)

    here = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    builds = bundled_builds(a.builds or here / "clocks")
    out = Path(a.out) if a.out else default_out()

    if a.image:
        info = {"source": a.image, "version": a.version, "image": Path(a.image).read_bytes()}
    else:
        info = read_clock(a.port)
        info["source"] = "%s on %s" % (info["chip"], info["port"])
    out.mkdir(parents=True, exist_ok=True)   # only once there is something to keep
    (out / "clock-data.bin").write_bytes(info["image"])
    say("Saved the clock's data storage: %s" % (out / "clock-data.bin"))
    try:
        files = extract(info["image"], out / "clock-files")
    except Exception as e:
        write_about(out, info, [], None, "")
        raise SystemExit("The files could not be taken out of the data storage (%s). clock-data.bin is kept - "
                         "send it to whoever looks after the clock." % e)
    say("Copied %d files into %s" % (len(files), out / "clock-files"))
    unread = [f for f in files if f.startswith("/unreadable/")]
    if unread:
        say("Among them %d the clock could not read (kept in clock-files/unreadable)." % len(unread))
    say("The clock's version: %s" % (info.get("version") or "not readable"))
    build, note = (None, "files only") if a.files_only else pick_build(info.get("version"), builds)
    write_about(out, info, files, build, note)
    if not build:
        say("No Excel file: %s. Everything is copied in %s." % (note, out))
        return 0
    if note:
        say("Note: " + note)
    work = Path(tempfile.mkdtemp(prefix="jc-rescue-"))
    clock = RescueClock(builds[build], out / "clock-files", work, tuple(int(x) for x in a.ports.split(",")) if a.ports else None)
    try:
        say("Starting the clock's program (version %s) on a copy of its files ..." % build)
        st = clock.wait_up()
        if not st:
            shutil.copy2(work / "run.log", out / "clock-program-run.log")
            say("The clock's program did not start - its log: %s. The files are copied in %s." % (out / "clock-program-run.log", out))
            return 1
        since = time.time() - 2
        say("")
        say("The clock's page: %s" % clock.url)
        say("In it: Settings > Export & import: click Both, then Export.")
        say("(If it asks for a password: the clock's page password.)")
        if not a.no_browser:
            webbrowser.open(clock.url)
        got = watch_export(clock, since, out, Path(a.downloads) if a.downloads else downloads_dir(), once=a.once)
        say("")
        say("Done. Everything is in %s%s" % (out, "" if got else " (no Excel file was saved)"))
        return 0
    finally:
        clock.stop()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as e:
        if e.code not in (None, 0) and not isinstance(e.code, int):
            say("")
            say(str(e.code))
            code = 1
        else:
            code = e.code or 0
    if getattr(sys, "frozen", False):   # a double-clicked .exe: its window would close at once
        try:
            input("\nPress Enter to close this window.")
        except EOFError:   # no keyboard (run by a test)
            pass
    sys.exit(code)
