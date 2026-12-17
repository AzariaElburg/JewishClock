"""
The clock's own calculations against Hebcal's real answers: builds
sim/test_own_calculations_vs_hebcal.cpp with the clock's src/JewishDateEngine.cpp and
src/SunTimes.cpp (unchanged) and runs it on sim/hebcal_reference.json (made by
sim/make_hebcal_reference.py, compared with Hebcal weekly by .github/workflows/
hebcal-reference-monitor.yml - no network here), and on every date from Hebcal's own
library (sim/hebcal_dates.mjs; once per PC: python sim/hebcal_check/install.py). About 10 seconds.

    python sim/test_own_calculations_vs_hebcal.py

Exit code 1 on any wrong result.
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build  # noqa: E402 - same compiler and flags as the simulator


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    # A measuring run (run_all_tests --coverage sets JC_COV_DIR): built with line counting, under
    # its own name - its counts written at exit to LLVM_PROFILE_FILE (coverage_report.py reads it).
    cov = bool(os.environ.get("JC_COV_DIR"))
    if cov and "--coverage" not in sys.argv:
        sys.argv.append("--coverage")   # build.compiler() looks there
    exe = build.OUT / ("test_own_calculations_vs_hebcal_cov.exe" if cov else "test_own_calculations_vs_hebcal.exe")
    build.OUT.mkdir(parents=True, exist_ok=True)
    cmd = build.compiler(["c++", "-std=c++17", "-O1", "-g0", "-target", "x86_64-windows-gnu",
           "-include", str(build.SIM / "stubs" / "sim_force.h"),
           "-I", str(build.SIM / "stubs"), "-I", str(build.SIM), "-I", str(build.ROOT / "include"),
           "-isystem", str(build.ARDUINOJSON), "-DARDUINO=10819", "-DARDUINOJSON_ENABLE_PROGMEM=0",
           "-Wno-deprecated-declarations", "-Wno-unused-command-line-argument"] + build.WARNINGS) + [
           str(build.SIM / "test_own_calculations_vs_hebcal.cpp"), str(build.ROOT / "src" / "JewishDateEngine.cpp"),
           str(build.ROOT / "src" / "SunTimes.cpp"), str(build.SIM / "sim_platform.cpp"), str(build.SIM / "sim_fs.cpp"), str(build.SIM / "sim_win.cpp"),
           str(build.ROOT / "src" / "Tunables.cpp")]   # sim_platform.cpp shares its connect timeout (Tunables.h)
    if not build.link(cmd, exe):
        sys.exit("BUILD FAILED")
    sys.exit(subprocess.run([str(exe), str(build.SIM / "hebcal_reference.json"), str(every_date_file())]).returncode)


def every_date_file():
    """Every date from Hebcal's own library (sim/hebcal_dates.mjs), made here each run - offline, under a second."""
    import json
    import shutil
    sys.path.insert(0, str(build.ROOT / "utils"))
    from local_dirs import HEBCAL_NODE
    want = json.loads((build.SIM / "hebcal_check" / "package.json").read_text(encoding="utf-8"))["dependencies"]["@hebcal/hdate"]
    have = HEBCAL_NODE / "node_modules" / "@hebcal" / "hdate" / "package.json"
    got = json.loads(have.read_text(encoding="utf-8"))["version"] if have.exists() else None
    if got != want:
        sys.exit("Hebcal's date library %s needed (here: %s) - run: python sim/hebcal_check/install.py" % (want, got or "none"))
    out = build.OUT / "hebcal_every_date.json"
    node = shutil.which("node") or sys.exit("node not found - install Node.js")
    r = subprocess.run([node, str(build.SIM / "hebcal_dates.mjs"), str(HEBCAL_NODE), str(out)])
    if r.returncode:
        sys.exit("sim/hebcal_dates.mjs failed")
    return out


if __name__ == "__main__":
    main()
