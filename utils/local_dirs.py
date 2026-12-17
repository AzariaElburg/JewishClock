"""Where generated files go: outside the project folder (2026-10-30).

The project folder is backed up by OneDrive; builds rewrite thousands of files
(the simulator's test files alone are over 1 GB), which OneDrive would upload
again and again and sometimes lock mid-build. Everything here can be rebuilt.
pioarduino.ini names the same folder for the firmware build (build_dir).
"""
import os
from pathlib import Path

LOCAL = Path("C:/pio3/jc_clean")
LIBDEPS = LOCAL / "pio" / "libdeps"          # firmware libraries (pioarduino.ini libdeps_dir)
# pioarduino.ini build_dir. JC_FIRMWARE_BUILD moves it (2026-12-03: the quick-timers build, sim/quick_build.py, has its
# own firmware - its update package must carry the quick program's version, and the normal firmware stays for the rest).
FIRMWARE_BUILD = Path(os.environ["JC_FIRMWARE_BUILD"]) if os.environ.get("JC_FIRMWARE_BUILD") else LOCAL / "pio" / "build"
# The simulators' build: JC_SIM_BUILD moves it (another copy of the project building beside a running test loop,
# 2026-11-30) - every script takes it from here, never its own copy of the path (15 had one; a test then ran the
# loop's build instead of the copy's).
SIM_BUILD = Path(os.environ["JC_SIM_BUILD"]) if os.environ.get("JC_SIM_BUILD") else LOCAL / "sim" / "build"
# The clock's code a test pass builds and runs: this project, or another copy of it - JC_CODE_TREE (2026-12-03: the
# quick-timers copy, sim/quick_build.py; sim/build_clock.py hands its builds over to that copy's own script).
CODE_TREE = Path(os.environ["JC_CODE_TREE"]).resolve() if os.environ.get("JC_CODE_TREE") else Path(__file__).resolve().parent.parent
SIM_EXE = SIM_BUILD / "jcsim.exe"
CLOCK_EXE = SIM_BUILD / "jcclock.exe"        # the full simulator (sim/build_clock.py)
SIM_VERSIONS = LOCAL / "sim" / "versions"    # each version's jcclock.exe, kept (build_clock.py)
# A simulated clock that updates runs the new version's program from here (sim_clock_main.cpp exeFor():
# JC_VERSIONS, else "versions" next to the program itself - the program names no folder of this PC).
os.environ.setdefault("JC_VERSIONS", str(SIM_VERSIONS))
RESCUE = LOCAL / "rescue"                    # the USB rescue tool's builds (utils/rescue/make_rescue_tool.py)
RESCUE_CLOCKS = RESCUE / "clocks"            # each version's rescue program (sim/build_clock.py --rescue)
SIM_WORK = LOCAL / "sim" / "work"            # simulator file system, downloads, results
DIST = LOCAL / "dist"                        # update packages (make_update_package.py)
FS_STAGE = LOCAL / "fs"                      # Data/ as uploadfs puts it on the clock (web_files.py)
HEBCAL_NODE = LOCAL / "hebcal_node"          # Hebcal's date library for offline date checks (sim/hebcal_check/install.py)
