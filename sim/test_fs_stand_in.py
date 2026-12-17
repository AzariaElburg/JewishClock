"""
The full simulator's flash stand-in (sim/sim_fs.cpp) against what LittleFS promises and the clock's
code relies on - the mount and its damaged-flash marker, inline files, appending at the end, a full
flash refusing what needs a new block (files and folders), "used" never above "total", rename
replacing its target: builds sim/test_fs_stand_in.cpp and runs it. ~2 s.

    python sim/test_fs_stand_in.py

Why: 2026-12-02, an appended file's position read 0 until its first write, so a full flash took the
log's growth anyway and the clock's free-room count wrapped - every room check passed (resilience
flash_full, only when the log stood near a block's end). Exit code 1 on any wrong result.
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build  # noqa: E402 - same compiler as the simulator


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    cov = bool(os.environ.get("JC_COV_DIR"))   # a measuring run (run_all_tests --coverage), as test_brightness.py
    if cov and "--coverage" not in sys.argv:
        sys.argv.append("--coverage")
    exe = build.OUT / ("test_fs_stand_in_cov.exe" if cov else "test_fs_stand_in.exe")
    build.OUT.mkdir(parents=True, exist_ok=True)
    cmd = build.compiler(["c++", "-std=c++17", "-O1", *build.debug_info(exe), "-target", "x86_64-windows-gnu",
           "-include", str(build.SIM / "stubs" / "sim_force.h"),
           "-I", str(build.SIM / "stubs"), "-I", str(build.SIM), "-I", str(build.ROOT / "include"),
           "-DARDUINO=10819", "-Wno-deprecated-declarations", "-Wno-unused-command-line-argument"] + build.WARNINGS) + [
           str(build.SIM / "test_fs_stand_in.cpp"), str(build.SIM / "sim_fs.cpp"), str(build.SIM / "sim_win.cpp")]
    if not build.link(cmd, exe):
        sys.exit("BUILD FAILED")
    r = subprocess.run([str(exe), str(build.OUT.parent / "fs_stand_in_test")])   # outside the project
    if r.returncode not in (0, 1):
        print("CRASHED (exit 0x%08X)" % (r.returncode & 0xFFFFFFFF))
    sys.exit(0 if r.returncode == 0 else 1)


if __name__ == "__main__":
    main()
