"""Proves the guards that keep the simulator's unscrambled test passwords (sim/sim_secrets.inc) out of
the firmware and out of the public copy (the user, 2026-11-28: "we cannot overprotect this") - each guard
is shown to trip on a planted copy, and the real firmware / clean copy are checked as they are.

    python sim/test_secret_guards.py     -> exit 1 on any failed check

Part of run_all_tests (group display, step secret-guards). Private project only (utils/clean/ is).
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "utils"), os.path.join(ROOT, "utils", "clean")]
import secret_guard  # noqa: E402
import check_rules  # noqa: E402
from local_dirs import FIRMWARE_BUILD  # noqa: E402

failed = 0


def check(label, ok, detail=""):
    global failed
    print(("  ok    " if ok else "  FAIL  ") + label + ("" if ok else "  " + str(detail)))
    failed += not ok


MARKER = secret_guard.FIRMWARE_FORBIDDEN[0]
INC = os.path.join(ROOT, *secret_guard.SIM_ONLY_FILE.split("/"))

print("The simulator-only file itself")
check("it is there (the private simulator's tests need it)", os.path.exists(INC))
with open(INC, encoding="utf-8") as f:
    inc = f.read()
check("it carries the marker the firmware scan looks for", MARKER.decode() in inc)
check("it serves the route the firmware scan looks for",
      ('"%s"' % secret_guard.FIRMWARE_FORBIDDEN[1].rstrip(b"\0").decode()) in inc)

print("Firmware sources (every build, check_rules.py rule 3)")
check("the real sources: nothing", secret_guard.source_hits(ROOT) == [], secret_guard.source_hits(ROOT))
check("check_rules as a build runs it: passes", check_rules.main(ROOT) == 0)
with tempfile.TemporaryDirectory() as t:
    os.makedirs(os.path.join(t, "src"))
    with open(os.path.join(t, "src", "Leak.cpp"), "w") as f:
        f.write('void x(){ char p[9]; Storage::decryptPassword("00", p, 9); }\n')
    check("a decryptPassword() call outside Storage: caught", len(secret_guard.source_hits(t)) == 1)
    os.remove(os.path.join(t, "src", "Leak.cpp"))
    shutil.copy(INC, os.path.join(t, "src", os.path.basename(INC)))
    check("the simulator-only file copied into src/: caught", len(secret_guard.source_hits(t)) >= 1)
    os.makedirs(os.path.join(t, "include"))
    with open(os.path.join(t, "include", "X.h"), "w") as f:
        f.write('#include "../sim/sim_secrets.inc"\n')
    check("an include of it from include/: caught",
          any("include/X.h" in h for h in secret_guard.source_hits(t)))

print("Firmware bytes (after every firmware build, and in make_update_package.py)")
fw = os.path.join(str(FIRMWARE_BUILD), "esp32s3", "firmware.bin")
if os.path.exists(fw):
    with open(fw, "rb") as f:
        data = f.read()
    check("the last built firmware.bin: clean", secret_guard.firmware_hits(data) == [], secret_guard.firmware_hits(data))
else:
    check("a built firmware.bin to check (run pio run first)", False, fw)
    data = b""
check("a firmware with the marker planted: caught", secret_guard.firmware_hits(data + MARKER) != [])
check("a firmware with the route's name planted: caught",
      secret_guard.firmware_hits(data + secret_guard.FIRMWARE_FORBIDDEN[1]) != [])

print("The public copy (utils/clean/snapshot.py, check.py)")
import snapshot  # noqa: E402
import check as clean_check  # noqa: E402
check("the snapshot leaves the file out", snapshot.excluded(secret_guard.SIM_ONLY_FILE))
with tempfile.TemporaryDirectory() as t:
    os.makedirs(os.path.join(t, "sim"))
    shutil.copy(INC, os.path.join(t, "sim", os.path.basename(INC)))
    with open(os.path.join(t, "sim", "other.cpp"), "w") as f:
        f.write('Storage::decryptPassword(a, b, c);\n')
    hits, _ = clean_check.check_paths([t], clean_check.load_fp())
    kinds = [h for h in hits if h[2] == "sim-only-secret"]
    check("check.py, the file there anyway: refused", any("sim_secrets" in h[0] for h in kinds), kinds)
    check("check.py, a decryptPassword() call outside Storage: refused", any("other.cpp" in h[0] for h in kinds), kinds)
if os.path.isdir(snapshot.CLEAN_DIR):
    leaked = []
    for d, dirs, fs in os.walk(snapshot.CLEAN_DIR):
        dirs[:] = [x for x in dirs if x != ".git"]
        for fn in fs:
            p = os.path.join(d, fn)
            rel = os.path.relpath(p, snapshot.CLEAN_DIR).replace("\\", "/")
            with open(p, encoding="utf-8", errors="replace") as f:
                leaked += [(rel, w) for w in secret_guard.clean_hits(rel, f.read())]
    check("the clean copy as it is now: none of it", leaked == [], leaked)

print("%s - %d failed" % ("PASSED" if not failed else "FAILED", failed))
sys.exit(1 if failed else 0)
