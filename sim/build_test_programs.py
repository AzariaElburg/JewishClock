"""
Builds every test program made from the clock's code - none is run (2026-12-06, the user: "whenever you make a
change you must verify that it builds, not wait for loops to fail"). The settings lock moved into code the
brightness test builds on its own; the firmware and both simulators built, and the break was found only when
that test ran in a loop, an hour later.

Found by themselves: every sim/test_*.py that links a program through build.link() - a new one needs no list.
Each is run with --build-only (build.link() exits after a good build). Step "build-tests" of run_all_tests'
build group, beside the simulators' builds; alone:

    python sim/build_test_programs.py

Exit code 1 if any did not build.
"""
import subprocess
import sys
from pathlib import Path

SIM = Path(__file__).resolve().parent


def programs():
    return sorted(p for p in SIM.glob("test_*.py") if "build.link(" in p.read_text(encoding="utf-8"))


# The full simulator's variants a test asks for: built here, before any test runs - never by the test while the
# others run (2026-12-11: drill ap_own_password compiled its variant for 1.5 min in the middle of a run, and a
# web-ui lane's browser clicks timed out meanwhile; the rule since 2026-12-04: nothing compiles beside the tests).
# The test still asks build_clock.py for it (alone it builds; here it answers "reused").
CLOCK_VARIANTS = [("clean-ap", "--clean-ap"),    # resilience drill ap_own_password
                  ("rescue", "--rescue")]        # test_usb_rescue.py, "this build"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    bad = []
    for p in programs():
        r = subprocess.run([sys.executable, str(p), "--build-only"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        ok = r.returncode == 0 and "OK: built" in r.stdout
        print("%-4s %s" % ("ok" if ok else "FAIL", p.name))
        if not ok:
            bad.append(p.name)
            print((r.stdout + r.stderr)[-3000:])
    for name, flag in CLOCK_VARIANTS:
        r = subprocess.run([sys.executable, str(SIM / "build_clock.py"), flag], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        ok = r.returncode == 0 and "OK:" in r.stdout
        print("%-4s the full simulator, %s" % ("ok" if ok else "FAIL", name))
        if not ok:
            bad.append("build_clock.py " + flag)
            print((r.stdout + r.stderr)[-3000:])
    if bad:
        sys.exit("BUILD FAILED: " + ", ".join(bad))
    print("OK: %d test programs built, %d simulator variants" % (len(programs()), len(CLOCK_VARIANTS)))


if __name__ == "__main__":
    main()
