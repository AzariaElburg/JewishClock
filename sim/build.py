"""
Builds the JewishClock simulator (C:/pio3/jc_clean/sim/build/jcsim.exe) with Zig's C++
compiler - a single portable download, no installation:
https://ziglang.org/download/ (tested with 0.13.0), unpacked anywhere;
point ZIG at zig.exe or put it on PATH.

    python sim/build.py

The clock's own source files (CLOCK_SOURCES) are compiled unchanged; only
sim/*.cpp and the headers in sim/stubs are simulator-specific.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "utils"))
from local_dirs import SIM_BUILD, LIBDEPS  # noqa: E402 - outside the OneDrive folder
ROOT = Path(__file__).resolve().parent.parent
SIM = ROOT / "sim"
OUT = SIM_BUILD
CODE = ROOT   # the clock's src/ and include/ (--tree: another copy)
ARDUINOJSON = LIBDEPS / "esp32s3" / "ArduinoJson" / "src"

# The clock's code that decides and draws what is on screen - unchanged.
CLOCK_SOURCES = ["Calendar", "MessageAggregator", "JewishDateEngine", "Display", "Font",
                 "lang", "Storage", "SettingsLock", "TimeText", "FileTools", "LogLevel", "GeolocationService", "SunTimes", "ImageLibrary", "Tunables", "NetHealth", "LogTools", "Problems", "ServerWaits", "HealthRecord"]
SIM_SOURCES = ["sim_main", "sim_platform", "sim_fs", "sim_modules", "sim_win", "sim_coverage"]


def find_zig():
    for cand in (os.environ.get("ZIG"), shutil.which("zig"),
                 str(Path.home() / ".local" / "zig-windows-x86_64-0.13.0" / "zig.exe")):
        if cand and Path(cand).exists():
            return cand
    sys.exit("Zig not found: set ZIG to zig.exe (see the top of this file).")


# --coverage (2026-11-16): the same program with line counting - llvm-mingw's clang (Zig lacks the
# counting runtime), -fprofile-instr-generate; sim_coverage.cpp writes the counts. A measuring
# build only: run_all_tests.py --coverage, then a normal build again.
LLVM_MINGW = Path(os.environ.get("LLVM_MINGW", "C:/pio3/llvm-mingw/llvm-mingw-20261104-ucrt-x86_64"))


def compiler(flags):
    """[compiler] + flags - Zig normally; with --coverage, llvm-mingw's clang with counting."""
    if "--coverage" not in sys.argv:
        return [find_zig()] + flags
    clang = LLVM_MINGW / "bin" / "x86_64-w64-mingw32-clang++.exe"
    if not clang.exists():
        sys.exit("llvm-mingw not found at %s (set LLVM_MINGW)" % LLVM_MINGW)
    rest = [f for i, f in enumerate(flags) if f != "c++" and f != "-target" and (i == 0 or flags[i - 1] != "-target")]
    return [str(clang)] + rest + ["-fprofile-instr-generate", "-fcoverage-mapping", "-DJC_COVERAGE=1", "-static"]


def link(cmd, exe):
    """Compiles/links `cmd` (everything but "-o") into `exe` - through a new file swapped in, so a
    program file held for a moment (2026-11-20: "Permission denied" writing jcsim.exe right after a
    PC restart - most likely the virus scanner on the fresh file) is waited for, up to 30 s. Every
    simulator and test program is linked through here. False: the build failed.
    Made in a folder of its own under the program's own name, so its .pdb (debug_info()) carries
    the name the program looks for, and moves along with it."""
    import subprocess as sp
    import time
    # A test program asked only to build (run_all_tests' "build-tests" step, every pass): the same command over the same
    # sources and headers as its last build here = it builds - not built again (2026-12-20: 5 programs, ~1 min of every
    # pass, as the simulators' builds are reused by fingerprint). Any other caller builds as ever; every link notes
    # what it was made from (a failed one leaves no claim).
    build_only = "--build-only" in sys.argv and Path(sys.argv[0]).stem != "build"
    marker = exe.with_suffix(".linked")
    # (the version file counts only for a program that names it - a test program's folder holds it without compiling it)
    fp = fingerprint(cmd, command_inputs(cmd), skip=() if any(str(c).endswith(VERSION_FILE) for c in cmd) else (VERSION_FILE,))
    if build_only and exe.exists() and marker.exists() and marker.read_text(encoding="utf-8").strip() == fp:
        print("OK: built %s (unchanged since its last build - reused)" % exe)
        sys.exit(0)
    marker.unlink(missing_ok=True)
    tmp = exe.parent / ".new"
    tmp.mkdir(parents=True, exist_ok=True)
    new = tmp / exe.name
    if sp.run(cmd + ["-o", str(new)]).returncode != 0:
        return False
    for _ in range(30):
        try:
            os.replace(new, exe)
            break
        except PermissionError:
            time.sleep(1)
    else:
        print("%s held by another program for 30 s (one still running?)" % exe)
        return False
    pdb, new_pdb = exe.with_suffix(".pdb"), new.with_suffix(".pdb")
    if new_pdb.exists():
        os.replace(new_pdb, pdb)
    elif pdb.exists():
        pdb.unlink()   # an older build's: its names would not fit this one
    try:
        marker.write_text(fp, encoding="utf-8")
    except OSError:
        pass   # no claim: the next build-only asks the compiler again
    # A test program asked only to build (run_all_tests' "build-tests" step, 2026-12-06: a test's own build broke
    # with a change and was found only when the test ran, an hour into a loop): built - not run.
    if "--build-only" in sys.argv and Path(sys.argv[0]).stem != "build":
        print("OK: built %s" % exe)
        sys.exit(0)
    return True


CODE_SUFFIXES = {".c", ".cpp", ".cc", ".h", ".hpp", ".inc", ".ipp"}   # what a compiler reads (a file named alone counts whatever it is)


VERSION_FILE = "Version.cpp"   # src/: written by every build from the version it was told (scripts/gen_version.py, build_clock.py)


def fingerprint(cmd, roots=(), extra="", skip=()):
    """What a build makes its program from (2026-11-30: an unchanged build is reused, not redone - ~1.5 min of
    every test pass): the whole command, and the contents of every source/header file in `roots` (the -I folders,
    the sources' folders - a folder named in the command counts by its files; ArduinoJson by its path, pinned)
    plus `extra` (e.g. the pinned version). Any change - a file, a flag, a define, another --tree - changes it.
    `skip`: file names left out - VERSION_FILE for what doesn't compile it (the screen simulator) or names its version
    in `extra` (the firmware): the version file is rewritten by every other build of another version name (a loop's
    real-timer firmware build, a copy of the project over it) and made those builds look changed - jcsim, the
    firmware of a pass and the quick firmware were built again for nothing (2026-12-20)."""
    import hashlib
    h = hashlib.sha256()
    h.update("\0".join(str(c) for c in cmd).encode("utf-8"))
    h.update(extra.encode("utf-8"))
    seen = set()
    for root in roots:
        root = Path(root)
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in CODE_SUFFIXES)
        for p in files:
            if p.name in skip:
                continue
            key = str(p.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            h.update(key.encode("utf-8"))
            h.update(p.read_bytes())
    return h.hexdigest()


def command_inputs(cmd):
    """What a compile command reads, for fingerprint(): every -I folder, every code file named in it (sources and
    -include headers) and the folder of each source (a quoted #include is looked for there first). ArduinoJson (-isystem)
    is pinned by its path, as in every build's fingerprint."""
    roots = []
    for i, c in enumerate(cmd):
        c = str(c)
        if c == "-I" and i + 1 < len(cmd):
            roots.append(str(cmd[i + 1]))
        elif Path(c).suffix in CODE_SUFFIXES and Path(c).is_file():
            roots += [c, str(Path(c).parent)]
    return roots


def up_to_date(exe, fp):
    """True when `exe` was built from exactly `fp` (its .inputs file, written by built())."""
    marker = Path(exe).with_suffix(".inputs")
    return Path(exe).exists() and marker.exists() and marker.read_text(encoding="utf-8").strip() == fp


def built(exe, fp):
    Path(exe).with_suffix(".inputs").write_text(fp, encoding="utf-8")


def debug_info(exe):
    """Flags for a simulator whose crash report names functions, files and lines (2026-11-30,
    sim_win.cpp simCrashReport): -g writes the .pdb beside the program (link()), and the program
    also looks for it where it was built - a copy elsewhere (a test's own folder) finds it there.
    -O1 stays: the code runs as before, only the build writes more."""
    return ["-g", "-DJC_SIM_PDB_DIR=\"%s\"" % exe.parent.as_posix()]


def copy_program(src, dest):
    """A simulator program copied (dest: a file or a folder) together with its .pdb if it has one -
    a copy that crashes still names where (simCrashReport), even after a newer build."""
    src, dest = Path(src), Path(dest)
    if dest.is_dir():
        dest = dest / src.name
    shutil.copy2(src, dest)
    if src.with_suffix(".pdb").exists():
        shutil.copy2(src.with_suffix(".pdb"), dest.with_suffix(".pdb"))
    return dest


# Every warning stops a simulator build too (the user, 2026-12-12 - as the firmware's, pioarduino.ini build_src_flags):
# measured on the whole build that day, 0 left once the real ones were put right. Every simulator and test program
# builds with these (build_clock.py, the test_*.py programs). Left out: unused parameters (the stand-ins' empty
# functions - 257 of them, all in sim/stubs); ArduinoJson as a system header (its own warnings are its own).
WARNINGS = ["-Wall", "-Wextra", "-Wno-unused-parameter", "-Wshadow", "-Wnull-dereference", "-Wformat=2", "-Wcast-align",
            "-Wimplicit-fallthrough", "-Wmissing-declarations", "-Werror"]


def main():
    # --tree DIR: the clock's code from another copy (sim/scrambled_build.py) - the stand-ins stay these
    global CODE
    if "--tree" in sys.argv:
        CODE = Path(sys.argv[sys.argv.index("--tree") + 1]).resolve()
    if not ARDUINOJSON.exists():
        sys.exit("ArduinoJson not found - run `pio run` once so PlatformIO downloads the libraries.")
    if subprocess.call([sys.executable, str(ROOT / "scripts" / "check_rules.py")]):
        sys.exit("build stopped: scripts/check_rules.py")   # as the firmware build
    OUT.mkdir(parents=True, exist_ok=True)
    exe = Path(sys.argv[sys.argv.index("--exe") + 1]).resolve() if "--exe" in sys.argv else OUT / "jcsim.exe"
    flags =["c++", "-std=c++17", "-O1", *debug_info(exe), "-target", "x86_64-windows-gnu",
             "-include", str(SIM / "stubs" / "sim_force.h"),
             "-I", str(SIM / "stubs"), "-I", str(SIM), "-I", str(CODE / "include"), "-isystem", str(ARDUINOJSON),
             "-DARDUINO=10819", "-DARDUINOJSON_ENABLE_PROGMEM=0",
             "-Wno-deprecated-declarations", "-Wno-unused-command-line-argument",
             "-Werror=format"] + WARNINGS   # a log line whose values don't match its text (DiagnosticLog.h record()) stops the build
    sources = [str(SIM / (s + ".cpp")) for s in SIM_SOURCES] + [str(CODE / "src" / (s + ".cpp")) for s in CLOCK_SOURCES]
    # --exe PATH (above): build somewhere else (e.g. while a test is using jcsim.exe).
    fp = fingerprint(flags + sources, [SIM, CODE / "src", CODE / "include"], skip=(VERSION_FILE,))   # not compiled here (sim_modules.cpp has its own)
    if up_to_date(exe, fp) and "--force" not in sys.argv:
        print("OK:", exe, "(unchanged since its last build - reused)")
        return
    print("building", exe, "...")
    marker = exe.with_suffix(".inputs")
    if marker.exists():
        marker.unlink()   # a build that fails half-way leaves no claim to be current
    if not link(compiler(flags) + sources, exe):
        sys.exit("BUILD FAILED")
    built(exe, fp)
    print("OK:", exe)


if __name__ == "__main__":
    main()
