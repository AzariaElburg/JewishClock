"""Installs Hebcal's own date library (the exact version in package.json here) outside the project folder,
for the offline date checks (sim/hebcal_dates.js). Once per PC, and again when package.json changes - the
tests say so when it's missing or another version.

    C:/pio3/jc_clean/venv/Scripts/python sim/hebcal_check/install.py
"""
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "utils"))
from local_dirs import HEBCAL_NODE  # noqa: E402


def main():
    HEBCAL_NODE.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HERE / "package.json", HEBCAL_NODE / "package.json")
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm:
        sys.exit("npm not found - install Node.js")
    r = subprocess.run([npm, "install", "--no-audit", "--no-fund", "--save-exact"], cwd=HEBCAL_NODE)
    if r.returncode:
        sys.exit("npm install failed")
    print("OK: Hebcal's date library in %s" % HEBCAL_NODE)


if __name__ == "__main__":
    main()
