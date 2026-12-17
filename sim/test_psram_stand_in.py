"""
The full simulator's PSRAM stand-in (sim/sim_heap.cpp) against ESP-IDF's promises, and the
calendar's JSON parse (ArduinoJson + the clock's PsramJsonAllocator) at every amount of free
PSRAM from none to enough: builds sim/test_psram_stand_in.cpp and runs it. ~2 s.

    python sim/test_psram_stand_in.py [--heap FILE]   (--heap: another sim_heap.cpp, e.g. an older one)

Why: 2026-11-30, the stand-in's realloc failed a shrink with PSRAM full (the real heap trims in
place) and the simulated clock crashed inside ArduinoJson - once in ~80 full runs. Exit code 1
on any wrong result (a crash of the program included).
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build  # noqa: E402 - same compiler as the simulator


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    heap = Path(sys.argv[sys.argv.index("--heap") + 1]) if "--heap" in sys.argv else build.SIM / "sim_heap.cpp"
    cov = bool(os.environ.get("JC_COV_DIR"))   # a measuring run (run_all_tests --coverage), as test_brightness.py
    if cov and "--coverage" not in sys.argv:
        sys.argv.append("--coverage")
    exe = build.OUT / ("test_psram_stand_in_cov.exe" if cov else "test_psram_stand_in.exe")
    build.OUT.mkdir(parents=True, exist_ok=True)
    cmd = build.compiler(["c++", "-std=c++17", "-O1", *build.debug_info(exe), "-target", "x86_64-windows-gnu",
           "-include", str(build.SIM / "stubs" / "sim_force.h"), "-include", str(build.SIM / "clock_stubs" / "clock_force.h"),
           "-I", str(build.SIM / "clock_stubs"), "-I", str(build.SIM / "stubs"), "-I", str(build.SIM),
           "-I", str(build.ROOT / "include"), "-isystem", str(build.ARDUINOJSON),
           "-DARDUINO=10819", "-DARDUINOJSON_ENABLE_PROGMEM=0", "-DJC_FULL_SIM=1",
           "-Wno-deprecated-declarations", "-Wno-unused-command-line-argument"] + build.WARNINGS) + [
           str(build.SIM / "test_psram_stand_in.cpp"), str(heap), str(build.SIM / "sim_win.cpp")]
    if not build.link(cmd, exe):
        sys.exit("BUILD FAILED")
    r = subprocess.run([str(exe)])
    if r.returncode not in (0, 1):
        print("CRASHED (exit 0x%08X) - the stand-in broke a promise the clock's code relies on" % (r.returncode & 0xFFFFFFFF))
    sys.exit(0 if r.returncode == 0 else 1)


if __name__ == "__main__":
    main()
