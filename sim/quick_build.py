"""
Quick timers (the user, 2026-12-03): 10 test loops took ~24 h, much of it the full simulator waiting out the
clock's own timers in real time (3 min after a start before the update check, the 5-min update trial, ...).
This builds a copy of the project with those timers shortened, into its OWN folders - the normal build stays
where it is, for the few tests that keep the real values, and both can run at the same time. Tests ask the
clock for every timer (/api/tunables), so they follow by themselves; a test that breaks here keeps its own copy
of a value or assumes one - the same lesson as the numbers run (sim/nudged_build.py, whose lookup this shares).

    C:/pio3/jc_clean/venv/Scripts/python sim/quick_build.py [--show]
    -> prints the environment a test run on it needs (JC_VERSION, JC_SIM_BUILD, JC_FIRMWARE_BUILD)

Its own version name, "<version>-quick" (2026-12-03): an update on a test clock starts the new version's program
by the version in the firmware it received (sim_ota.cpp simImageVersion), looked up in the versions folder - and
an older version's program (the family's - the update drills start from it too) has that folder built in. So the quick program is
kept there under its own name, and its firmware - built from the same copy, quick timers and all - carries that
name into the update package. Same name as the normal build: whichever was built last would have run for both.

QUICK below: each timer, its quick value, and what holds it there - a timer must still outlast what it waits
for (a start, a Wi-Fi join, a restart, under a full run's load). Never shortened: the time servers' and other
outside services' politeness (theirs, not ours to change: SAME_SERVER_MIN_MS, the kiss-o'-death waits, the rest
of a failing server, Hebcal's and the place lookup's spacing) - and every day-long timer, which no test waits for.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "sim"))
sys.path.insert(0, str(ROOT / "utils"))
from nudged_build import tunable_names  # noqa: E402 - where each shared tunable is defined
from local_dirs import SIM_VERSIONS  # noqa: E402
from build import VERSION_FILE  # noqa: E402 - the name of the version file, the one place

QUICK_DIR = Path("C:/pio3/jc_clean/quick")
TREE = QUICK_DIR / "tree"          # a whole copy of the project (the firmware build's scripts read utils/, Data/, sim/)
BUILD = QUICK_DIR / "build"        # its simulators
FIRMWARE = QUICK_DIR / "pio"       # its firmware
PY = sys.executable
PIO = [os.path.expandvars(r"%USERPROFILE%\.pioarduino\venv\Scripts\pio.exe"), "run", "-c", "pioarduino.ini"]

# name -> (quick value in ms, why that much and no less). Real values: /api/tunables of the normal build.
QUICK = {
    "FIRST_CHECK_AFTER_MS": (25000, "after a start, once the time is known: a simulated clock has it in ~5-10 s"),
    "MAIL_STATUS_FIRST_MS": (25000, "as the update check: after the start's own traffic"),  # copy-ok: a description of the value, not the clock's words
    "NAME_CHECK_FIRST_MS": (25000, "a Wi-Fi scan after the start: a scan takes a few seconds"),
    "BOOT_OVERLAY_MS": (60000, "the clock's own Wi-Fi shown after a start: a start, its sync and the offline notice "
                               "(OFFLINE_NOTICE_AFTER_MS) still fit inside, nudged both ways (48 vs 25 s; at 45 the "
                               "numbers run left 11 s - drill wifi_all_down came 1 s late, 2026-12-11)"),
    "TRIAL_CONNECT_DEADLINE_MS": (75000, "the new version must start and join Wi-Fi: ~10-20 s, up to ~40 s under load"),
    "TRIAL_STABLE_MS": (20000, "up this long on trial: well past a start's own work"),
    "PORTAL_RETRY_MS": (40000, "setup mode tries the home network again: a join attempt takes ~10 s"),
    "OFFLINE_NOTICE_AFTER_MS": (20000, "offline this long before the notice: past a brief drop's reconnect"),
    "PROBE_MIN_GAP_MS": (20000, "the internet check at most this often: one small request to our own test server"),
    "CFG_RETRY_FIRST_MS": (15000, "a failed settings save tried again: the flash stand-in answers at once"),
    "MAIL_RETRY_FIRST_MS": (60000, "a failed update email tried again: the mail stand-in is local"),
    "SCREEN_CODE_SHOW_MS": (30000, "the screen code shown: typing it takes a test a second"),
    "ROAM_WEAK_FOR_MS": (10000, "weak this long before a roam scan: several signal samples"),
    "FLASH_WRITE_MAX_WAIT_MS": (15000, "a write waits for a still screen at most this long: rounds still pass"),
}


# --variant: the night loop's words / numbers pass on quick timers - (its build script, its arguments)
VARIANT = sys.argv[sys.argv.index("--variant") + 1] if "--variant" in sys.argv else None
SEED = sys.argv[sys.argv.index("--seed") + 1] if "--seed" in sys.argv else "1"
# "both" (the user, 2026-12-11: one pass instead of two - the two changes don't touch each other): the scrambled tree,
# then that tree nudged and built. Each step: (script, its arguments); the scrambled one's tree is the next one's --src.
VARIANTS = {"words": [("scrambled_build.py", [])], "numbers": [("nudged_build.py", ["--seed", SEED])],
            "both": [("scrambled_build.py", ["--no-build"]),
                     ("nudged_build.py", ["--seed", SEED, "--src", "C:/pio3/jc_clean/scrambled/tree"])]}
VBUILD = QUICK_DIR / "vbuild"      # the variant's full simulator from the quick copy, before it replaces VOUT's
# A variant's programs go to their own folder (2026-12-11): in BUILD they replaced the plain quick ones, and the next
# plain pass rebuilt everything (2-3 min) though nothing had changed. night_loop.py takes them from here.
VOUT = QUICK_DIR / "vout"
if VARIANT and VARIANT not in VARIANTS:
    sys.exit("quick_build: --variant is one of %s" % ", ".join(VARIANTS))


def quick_version():
    """The pass's version (JC_VERSION, as every build of a test pass) or the project's from git, + "-quick"
    (+ the variant: its program differs again, so it may not share the name)."""
    import build_clock
    base = os.environ.get("JC_VERSION") or build_clock.version()
    base = base.split("-quick")[0]
    return base + "-quick" + ("-" + VARIANT if VARIANT else "")


def copy_project():
    """The project as it is now, uncommitted edits too (as the night loop's runtree), without git's own folder
    and the real clock's recordings. robocopy /MIR: only what changed is copied, so the builds stay incremental."""
    r = subprocess.run(["robocopy", str(ROOT), str(TREE), "/MIR", "/XD", str(ROOT / ".git"), str(ROOT / ".claude"),
                        str(ROOT / "reference"), "/XF", ".git", "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/R:2", "/W:1"],
                       capture_output=True, text=True)
    if r.returncode >= 8:
        sys.exit("quick_build: robocopy failed (%d): %s" % (r.returncode, r.stdout[-500:]))


def shorten():
    where = dict(tunable_names())
    done = []
    for name, (ms, why) in QUICK.items():
        src = where.get(name)
        if src is None:
            sys.exit("quick_build: %s is not a shared tunable (TUNABLE_SHARED) - tests can't ask for it" % name)
        dest = TREE / src.relative_to(ROOT)
        text = dest.read_text(encoding="utf-8")
        m = re.search(r"(\b%s\s*=\s*)([^;]+?)(\s*;)" % name, text)
        if not m:
            sys.exit("quick_build: %s - no 'NAME = value;' in %s" % (name, src.name))
        text = text[:m.start(2)] + "%dLL" % ms + text[m.end(2):]
        dest.write_text(text, encoding="utf-8", newline="")
        done.append("%-28s %s -> %d ms  (%s)" % (name, m.group(2).strip(), ms, why))
    (QUICK_DIR / "quick.txt").write_text("\n".join(done) + "\n", encoding="utf-8")
    return done


def firmware_inputs(ver):
    """What the quick firmware is made of, as one text: its version name and every file of the copy that the firmware
    build reads (code, libraries, build scripts, the project file) with its size and content hash."""
    import hashlib
    h = hashlib.sha256(ver.encode("utf-8"))
    # (not src/Version.cpp: the build writes it from `ver`, which is in the hash - and every copy of the project over this
    # tree puts the project's own file back, which made the firmware "changed" after each real-timer build, 2026-12-20)
    files = [TREE / "pioarduino.ini", TREE / "partitions_forClock.csv"] + sorted(p for sub in ("src", "include", "lib", "scripts")
                                               for p in (TREE / sub).rglob("*") if p.is_file() and p.name != VERSION_FILE)
    for p in files:
        if p.exists():
            h.update(str(p.relative_to(TREE)).encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return ver + " " + h.hexdigest()


def main():
    copy_project()
    done = shorten()
    ver = quick_version()
    print("%d timers shortened, version %s:" % (len(done), ver))
    print("\n".join("  " + d for d in done))
    if "--show" in sys.argv:
        return 0
    env = dict({k: v for k, v in os.environ.items() if k != "JC_CODE_TREE"}, JC_VERSION=ver, JC_SIM_BUILD=str(BUILD), JC_FIRMWARE_BUILD=str(FIRMWARE),
               PLATFORMIO_BUILD_DIR=str(FIRMWARE), PLATFORMIO_CORE_DIR="C:/pio3")
    # The firmware: the update package's (its JCVER= names the program an updating test clock goes on to).
    # Built only when what goes into it changed since its last build here (2026-12-11: PlatformIO's own check of an
    # unchanged tree still took most of a minute, every pass).
    stamp, made = FIRMWARE / "quick_stamp.txt", firmware_inputs(ver)
    fw = FIRMWARE / "esp32s3" / "firmware.bin"
    if fw.exists() and stamp.exists() and stamp.read_text(encoding="utf-8") == made:
        print("OK: firmware", fw, "(unchanged since its last build - reused)")
    else:
        stamp.unlink(missing_ok=True)
        r = subprocess.run(PIO, cwd=str(TREE), env=env, capture_output=True, text=True)
        if "[SUCCESS]" not in r.stdout:
            print(r.stdout[-3000:], r.stderr[-2000:])
            sys.exit("quick_build: the firmware build FAILED")
        stamp.write_text(made, encoding="utf-8")
        print("OK: firmware", fw)
    # The full simulator from the copy: kept as SIM_VERSIONS/<ver> (by build_clock.py, and below for a variant's) -
    # where every version's program, old ones included, looks for the one to update to.
    sys.path.insert(0, str(ROOT / "sim"))
    from build import copy_program
    out = BUILD
    if VARIANT:
        # The words / numbers pass on quick timers: its changed copy made twice, by its own script(s) - from the project
        # (the screen simulator, which keeps the real timers - see below - and a full simulator, replaced next) and
        # from the quick copy (the full simulator), the same seed both times. Each script's tree is its own fixed one.
        out = VOUT
        # Each chain builds only what is taken from it (2026-12-20: both used to build both programs, and the project's
        # full simulator and the copy's screen simulator were thrown away - ~4 of ~9 minutes of the pass's start).
        steps = VARIANTS[VARIANT]
        for where, build_dir, only in ((ROOT, VOUT, "--no-clock"), (TREE, VBUILD, "--no-sim")):
            for i, (script, args) in enumerate(steps):
                last = i == len(steps) - 1   # the script that builds (the one before it only makes the tree)
                r = subprocess.run([PY, str(where / "sim" / script)] + args + ([only] if last else []), cwd=str(where),
                                   env=dict(env, JC_SIM_BUILD=str(build_dir)))
                if r.returncode:
                    return r.returncode
        copy_program(VBUILD / "jcclock.exe", VOUT / "jcclock.exe")
    else:
        r = subprocess.run([PY, str(TREE / "sim" / "build_clock.py")], cwd=str(TREE), env=env)
        if r.returncode:
            return r.returncode
        # The screen simulator (jcsim) from the UNCHANGED project: it runs on simulated time, quick timers gain nothing
        # there (2026-12-03: built from the copy, its offline notice came after 20 s - two screen checks failed on that).
        r = subprocess.run([PY, str(ROOT / "sim" / "build.py")], cwd=str(ROOT), env=env)
        if r.returncode:
            return r.returncode
    (SIM_VERSIONS / ver).mkdir(parents=True, exist_ok=True)
    copy_program(out / "jcclock.exe", SIM_VERSIONS / ver / "jcclock.exe")
    (SIM_VERSIONS / ver / "SOURCE.txt").write_text("quick timers (sim/quick_build.py) - %s\n" % QUICK_DIR, encoding="utf-8")
    print("tests on it: JC_VERSION=%s JC_SIM_BUILD=%s JC_FIRMWARE_BUILD=%s JC_CODE_TREE=%s  "
          "run_all_tests.py --skip build-firmware build-jcsim build-clock ..." % (ver, out, FIRMWARE, TREE))
    return 0


if __name__ == "__main__":
    sys.exit(main())
