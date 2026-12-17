"""
Builds the FULL simulator, jcclock.exe: every src/*.cpp of the clock unchanged
(main.cpp's setup()/loop() included, NTPManager.cpp asking real time servers),
on PC stand-ins for the hardware only (sim/clock_stubs, then the screen
simulator's sim/stubs). Same compiler as sim/build.py (Zig).

    python sim/build_clock.py

-> C:/pio3/jc_clean/sim/build/jcclock.exe, and a copy as
   C:/pio3/jc_clean/sim/versions/<version>/jcclock.exe - the build an update to
   that version runs (sim/sim_clock_main.cpp). The version is src/Version.cpp's,
   i.e. the last firmware build's: build the firmware first (pio run), so the
   simulator and the firmware.bin of an update package are the same version.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import compiler, link, debug_info, copy_program, ARDUINOJSON, OUT, ROOT, SIM, fingerprint, up_to_date, built, WARNINGS  # noqa: E402

sys.path.insert(0, str(ROOT / "utils"))
from local_dirs import RESCUE_CLOCKS, CODE_TREE, SIM_VERSIONS  # noqa: E402 - --rescue builds, one per version (make_rescue_tool.py)
# Every version's program, in the one folder every simulated clock looks in (2026-12-04: was "next to OUT" - the same
# folder for the normal build, but a second one, read by nothing, for the quick-timers copy's build)
VERSIONS = SIM_VERSIONS
NOT_ON_PC = {"UpdateSignature"}   # the clock's files a stand-in replaces on the PC (sim_signature.cpp)
SIM_SOURCES = ["sim_clock_main", "sim_platform", "sim_fs", "sim_web", "sim_wifi", "sim_ota", "sim_heap", "sim_ntp", "sim_net", "sim_win", "sim_coverage"]




TREE = ROOT   # the clock's code (src/, include/) - --tree: another checkout, e.g. an older version


SCRAMBLED = "--scrambled" in sys.argv   # sim/scrambled_build.py: the tree is a changed copy of this project's code


def git(*args):
    r = subprocess.run(["git", *args], cwd=ROOT if SCRAMBLED else TREE, capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def version():
    """The version as scripts/gen_version.py makes it - from git, NOW (src/Version.cpp
    is only refreshed by a firmware build: reading it labelled uncommitted code
    with the last release's name and overwrote that release's build, 2026-11-06).
    JC_VERSION set: that one - a test pass's own, the same for all its builds (scripts/gen_version.py)."""
    if os.environ.get("JC_VERSION") and (TREE == ROOT or SCRAMBLED):   # never an older version's --tree
        return os.environ["JC_VERSION"]
    sys.path.insert(0, str(ROOT / "scripts"))
    import version_rule   # the one rule, as the firmware build's
    return version_rule.version_from_git(ROOT if SCRAMBLED else TREE)


def write_version_cpp(v):
    """src/Version.cpp as gen_version.py writes it (compiled into the simulator too)."""
    text = ('// Written by scripts/gen_version.py - not in git, don\'t edit.\n#include "Version.h"\n'
            'const char FIRMWARE_VERSION[] = "%s";\n'
            'extern "C" __attribute__((used)) const char kJcVersionMarker[] = "JCVER=%s;";\n' % (v, v))
    p = TREE / "src" / "Version.cpp"
    if not p.exists() or p.read_text(encoding="utf-8") != text:
        p.write_text(text, encoding="utf-8", newline="\n")


def rescue_flags(flags):
    """The rescue build's flags (it leaves this PC - the user, 2026-12-03: no full path, no user name in it):
    no simulator-only secrets, no debug information (-g and the .pdb folder out, stripped), and every
    source folder written as a short relative name (__FILE__, assert texts). utils/rescue/make_rescue_tool.py
    refuses a program with any full path left in it."""
    out = [f for f in flags if f != "-g" and not f.startswith("-DJC_SIM_PDB_DIR")]
    maps = [(TREE, "jc"), (SIM, "sim"), (ARDUINOJSON.parents[1], "libdeps"), (Path(compiler([])[0]).parent, "zig")]
    return out + ["-DJC_NO_SIM_SECRETS=1", "-s"] + ["-ffile-prefix-map=%s=%s" % (p.as_posix(), name) for p, name in maps] \
        + ["-ffile-prefix-map=%s=%s" % (str(p), name) for p, name in maps]


def main():
    if not ARDUINOJSON.exists():
        sys.exit("ArduinoJson not found - run `pio run` once so PlatformIO downloads the libraries.")
    global TREE
    # JC_CODE_TREE (local_dirs.CODE_TREE): a test pass on another copy of the project - the quick-timers one,
    # sim/quick_build.py. A test's own build (the clean-copy and rescue variants) is that copy's build, made by
    # that copy's script (2026-12-03: made from here, it wrote the pass's version into this project's
    # src/Version.cpp and gave a quick pass programs with the real timers).
    if CODE_TREE != ROOT and "--tree" not in sys.argv:
        sys.exit(subprocess.call([sys.executable, str(CODE_TREE / "sim" / "build_clock.py")] + sys.argv[1:], cwd=str(CODE_TREE)))
    if "--tree" in sys.argv:   # e.g. git worktree add C:/pio3/jc_clean/wt v2.1.0 -> today's stand-ins, that version's clock code
        TREE = Path(sys.argv[sys.argv.index("--tree") + 1]).resolve()
    if TREE == ROOT and subprocess.call([sys.executable, str(ROOT / "scripts" / "check_rules.py")]):
        sys.exit("build stopped: scripts/check_rules.py")   # as the firmware build (an older --tree had its own rules)
    OUT.mkdir(parents=True, exist_ok=True)
    ver = version()
    write_version_cpp(ver)
    clock = sorted(p for p in (TREE / "src").glob("*.cpp") if p.stem not in NOT_ON_PC)
    sources = [str(SIM / (s + ".cpp")) for s in SIM_SOURCES] + [str(p) for p in clock]
    if (TREE / "src" / "UpdateSignature.cpp").exists():   # signed updates (2026-11-14): Windows' crypto stands in for mbedtls
        sources.append(str(SIM / "sim_signature.cpp"))
    exe = OUT / ("jcclock.exe" if TREE == ROOT or SCRAMBLED else "jcclock_tree.exe")   # scrambled: where the tests take it
    flags = ["c++", "-std=c++17", "-O1", *debug_info(exe), "-target", "x86_64-windows-gnu",
             "-include", str(SIM / "stubs" / "sim_force.h"), "-include", str(SIM / "clock_stubs" / "clock_force.h"),
             "-I", str(SIM / "clock_stubs"), "-I", str(SIM / "stubs"), "-I", str(SIM), "-I", str(TREE / "include"),
             "-isystem", str(ARDUINOJSON),
             "-DARDUINO=10819", "-DARDUINOJSON_ENABLE_PROGMEM=0", "-DJC_FULL_SIM=1",
             "-Wno-deprecated-declarations", "-Wno-unused-command-line-argument", "-Wno-invalid-offsetof",
             "-Werror=format"]   # a log line whose values don't match its text (DiagnosticLog.h record()) stops the build
    # Every warning stops it (sim/build.py WARNINGS) - this code's; an older version's tree builds as it always did
    if TREE == ROOT or SCRAMBLED:
        flags += WARNINGS
    # --clean-ap: built as the clean copy is - no fixed password for the clock's own
    # Wi-Fi, each clock makes its own (Config.h AP_PASSWORD_DEFAULT ""). A test
    # build only: not kept as a version.
    clean_ap = "--clean-ap" in sys.argv
    if clean_ap:
        flags.append('-DAP_PASSWORD_DEFAULT=""')
        exe = OUT / "jcclock_cleanap.exe"
    # --rescue: the USB rescue tool's copy of this version (utils/rescue/make_rescue_tool.py) - it leaves
    # this PC, so never the simulator-only secrets (sim_secrets.inc); kept in RESCUE_CLOCKS/<version>/,
    # checked by scripts/secret_guard.py here and again when the tool is made.
    rescue = "--rescue" in sys.argv
    if rescue:
        exe = OUT / "jcclock_rescue.exe"
        flags = rescue_flags(flags)
    cmd = flags + sources + ["-lws2_32", "-lbcrypt", "-liphlpapi"]
    fp = fingerprint(cmd, [SIM, TREE / "src", TREE / "include"])
    dest = VERSIONS / ver
    if rescue:
        dest = RESCUE_CLOCKS / ver
    if up_to_date(exe, fp) and "--force" not in sys.argv and (clean_ap or "--coverage" in sys.argv or (dest / "jcclock.exe").exists()):
        print("OK:", exe, "(version %s, unchanged since its last build - reused)" % ver)
        return
    print("building", exe, "...")
    marker = exe.with_suffix(".inputs")
    if marker.exists():
        marker.unlink()   # a build that fails half-way leaves no claim to be current
    if not link(compiler(flags) + sources + ["-lws2_32", "-lbcrypt", "-liphlpapi"], exe):
        sys.exit("BUILD FAILED")
    built(exe, fp)
    if rescue:
        sys.path.insert(0, str(ROOT / "scripts"))
        import secret_guard
        hits = secret_guard.firmware_hits(exe.read_bytes())
        if hits:
            exe.unlink()
            sys.exit("build stopped: the rescue build has %s (scripts/secret_guard.py)" % ", ".join(hits))
        dest = RESCUE_CLOCKS / ver
        dest.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(exe, dest / "jcclock.exe")   # no .pdb: it goes to the family
        (dest / "SOURCE.txt").write_text("commit %s\nbuilt %s\n" % (git("rev-parse", "HEAD"), time.strftime("%Y-%m-%d %H:%M")), encoding="utf-8")
        print("OK:", dest / "jcclock.exe", "(rescue build, version %s)" % ver)
        return
    if clean_ap or "--coverage" in sys.argv:   # a test / measuring build: never kept as a version
        print("OK:", exe)
        return
    dest = VERSIONS / ver
    # A release's build is kept as it was (the family's clock runs it - complaints
    # are looked at on exactly that build): never replaced, unless --force. Before
    # 2026-11-07 a withdrawn "2.1.1" kept running under the name of the new one.
    commit = git("rev-parse", "HEAD")
    source = dest / "SOURCE.txt"
    if "-" not in ver and source.exists() and "--force" not in sys.argv:
        print("OK:", exe, "(version %s; the kept release build %s stays as it is - %s)"
              % (ver, dest / "jcclock.exe", source.read_text(encoding="utf-8").split("\n")[0]))
        return
    dest.mkdir(parents=True, exist_ok=True)
    copy_program(exe, dest / "jcclock.exe")   # with its .pdb: a crash of that version names where
    source.write_text("commit %s\nbuilt %s\n" % (commit, time.strftime("%Y-%m-%d %H:%M")), encoding="utf-8")
    print("OK:", exe, "(version %s, also %s)" % (ver, dest / "jcclock.exe"))


if __name__ == "__main__":
    main()
