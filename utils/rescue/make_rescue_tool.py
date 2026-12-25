"""
Makes the USB rescue tool (usb_rescue.py) as one .exe:

    python utils/rescue/make_rescue_tool.py [--work]

-> <dist>/JewishClock-USB-rescue-<newest version it carries>.exe, then tested
   (sim/test_usb_rescue.py --only this --exe: end to end, as the family would run it).

It carries the clock program (the full simulator) of every release of the newest major from
the first one after LAST_WITHOUT on (the user, 2026-12-03: one tool per release, kept on its
GitHub release, carrying all of N.*.*; an older major's clock: that release's own tool).
Each release's program is its rescue build (`python sim/build_clock.py --rescue` at its tag,
see CLAUDE.md). --work: also the current work build's (testing before such a release exists).

The tool leaves this PC, so every program it carries, and the finished .exe, is checked:
scripts/secret_guard.py (simulator-only secrets), utils/clean/check.py (private values), and
leaks(): no full path of any PC and not this PC's user name (the user, 2026-12-03: "paths
should not be full or hardcoded anywhere") - a hit stops it.
"""
import marshal
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "utils"))
import secret_guard  # noqa: E402
from local_dirs import DIST, RESCUE, RESCUE_CLOCKS  # noqa: E402

# 2.2.1 and before have no rescue build: their simulators carry this PC's paths (and 2.2.0 the
# family's own-Wi-Fi password) - the family's 2.2.1 is not covered (the user, 2026-12-03).
LAST_WITHOUT = (2, 2, 1)
# The only texts allowed to contain the owner's names: GitHub paths of the update feed's account (Config.h
# UPDATE_FEED_REPO, "<account>/<repository>"), e.g. api.github.com/repos/<account>/<repository>/...
FEED_REPO = re.search(r'#define UPDATE_FEED_REPO "([^"]+)"', (ROOT / "include" / "Config.h").read_text(encoding="utf-8")).group(1)
GITHUB_PATH = re.compile(r"(?<![\w-])" + re.escape(FEED_REPO.split("/")[0]) + r"/[\w.-]+")


def private_hits(data):
    """The private values utils/clean/check.py knows (live settings, fingerprints) among a program's strings."""
    sys.path.insert(0, str(ROOT / "utils" / "clean"))
    import check
    fp = check.load_fp()
    idx, allowed = check.build_index(fp)
    text = "\n".join(s.decode("latin-1") for s in re.findall(rb"[\x20-\x7e]{3,}", data))
    hits = []
    check.check_text("program", text, idx, allowed, fp["salt"], hits)
    return sorted({h[3] for h in hits if h[2] == "private-value"})


def this_pcs_names():
    """What would name this PC or its user - asked from the PC, never written here: the user name, the home
    folder's name, and the folders of this project, its generated files and the compiler."""
    sys.path.insert(0, str(ROOT / "sim"))
    from build import find_zig
    from local_dirs import LOCAL
    names = {n for n in (os.environ.get("USERNAME", ""), Path.home().name) if len(n) >= 3}
    # the owner's first name and surname, as git knows them (the user, 2026-12-03: refused everywhere but GitHub paths)
    who = subprocess.run(["git", "config", "user.name"], cwd=ROOT, capture_output=True, text=True).stdout
    names |= {n for n in re.split(r"[\s.]+", who) if len(n) >= 3}
    for p in (ROOT, LOCAL, Path.home(), Path(find_zig()).parent):
        names |= {str(p), p.as_posix()}
    return sorted({n.lower() for n in names}, key=len, reverse=True)


def leaks(data, ours=True):
    """This PC's names (this_pcs_names()) in a file's bytes, ASCII and UTF-16; ours=True (the clock programs,
    the tool's own scripts): any full path at all too. Only the update feed's address may hold the user name."""
    texts = [data.decode("latin-1"), data.decode("utf-16-le", "replace"), data[1:].decode("utf-16-le", "replace")]
    found = set()
    for t in texts:
        t = GITHUB_PATH.sub("", t)
        if ours:
            for m in re.finditer(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][\w .()-]{2,}|[\\/]Users[\\/]\w+", t):
                found.add(m.group(0)[:60])
        low = t.lower()
        for n in this_pcs_names():
            for m in re.finditer(re.escape(n), low):
                found.add(t[max(0, m.start() - 20):m.end() + 20].replace("\x00", "."))
    return sorted(found)


def tool_contents(exe):
    """Every file packed into the PyInstaller .exe, unpacked (code objects as marshalled) - (name, bytes)."""
    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
    arch = CArchiveReader(str(exe))
    out = []
    for name in arch.toc:
        data = arch.extract(name)
        if name.endswith("PYZ.pyz") or name == "PYZ-00.pyz" or (data[:4] == b"PYZ\x00"):
            tmp = RESCUE / "pyz.tmp"
            tmp.write_bytes(data)
            pyz = ZlibArchiveReader(str(tmp))
            for mod in pyz.toc:
                code = pyz.extract(mod)
                out.append(("PYZ:" + mod, marshal.dumps(code) if code is not None and not isinstance(code, bytes) else (code or b"")))
            tmp.unlink()
        else:
            out.append((name, data or b""))
    return out


def releases():
    tags = subprocess.run(["git", "tag", "--list", "v*"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    vs = sorted(tuple(map(int, m.groups())) for t in tags for m in [re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", t)] if m)
    newest_major = vs[-1][0] if vs else 0
    return ["%d.%d.%d" % v for v in vs if v > LAST_WITHOUT and v[0] == newest_major]


def program_problems(v, exe):
    data = exe.read_bytes()
    out = []
    if secret_guard.firmware_hits(data):
        out.append("%s: has the simulator-only secrets - build it with: python sim/build_clock.py --rescue (at its tag)" % v)
    if private_hits(data):
        out.append("%s: holds %d private value(s) (utils/clean/check.py)" % (v, len(private_hits(data))))
    lk = leaks(data)
    if lk:
        out.append("%s: full paths / the user name in it: %s" % (v, lk[:5]))
    return out


def main():
    stage = RESCUE / "stage" / "clocks"
    shutil.rmtree(stage.parent, ignore_errors=True)
    wanted = releases()
    if "--work" in sys.argv:
        sys.path.insert(0, str(ROOT / "sim"))
        import build_clock
        wanted.append(build_clock.version())
    if not wanted:
        sys.exit("nothing to carry: no release after %d.%d.%d yet (--work: the current work build)" % LAST_WITHOUT)
    problems = []
    for v in wanted:
        exe = RESCUE_CLOCKS / v / "jcclock.exe"
        if not exe.exists():
            problems.append("%s: no rescue build - at its tag: python sim/build_clock.py --rescue" % v)
            continue
        found = program_problems(v, exe)
        if found:
            problems += found
            continue
        (stage / v).mkdir(parents=True)
        shutil.copy2(exe, stage / v / "jcclock.exe")
        print("carries %s" % v)
    if problems:
        sys.exit("not made:\n  " + "\n  ".join(problems))
    name = "JewishClock-USB-rescue-%s" % wanted[-1]
    r = subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--console", "--name", name,
                        "--distpath", str(DIST), "--workpath", str(RESCUE / "build"), "--specpath", str(RESCUE),
                        "--paths", str(ROOT / "sim"), "--hidden-import", "time_relay", "--hidden-import", "pc_time",
                        # the test stand-ins time_relay can start: never in the tool (usb_rescue asks for the time only)
                        "--exclude-module", "place_stand_in", "--exclude-module", "hebcal_stand_in",
                        "--exclude-module", "name_stand_in", "--exclude-module", "feed_stand_in",
                        "--collect-data", "esptool", "--collect-submodules", "esptool", "--collect-all", "littlefs",
                        "--add-data", "%s;clocks" % stage,
                        str(ROOT / "utils" / "rescue" / "usb_rescue.py")], cwd=str(RESCUE.parent))
    exe = DIST / (name + ".exe")
    if r.returncode or not exe.exists():
        sys.exit("PyInstaller failed")
    bad = []
    ours = {"usb_rescue", "PYZ:time_relay", "PYZ:pc_time"}   # the tool's own scripts (the clock programs: checked above)
    names = [n for n, _ in tool_contents(exe)]
    missing = [o for o in ours if o not in names]
    if missing:
        bad.append("the tool's own scripts not found inside to check: %s" % missing)
    for part, data in tool_contents(exe):   # every packed file unpacked: the packed .exe hides its compressed parts
        if secret_guard.firmware_hits(data):
            bad.append("%s: the simulator-only secrets" % part)
        lk = leaks(data, ours=part in ours or part.startswith("clocks"))
        if lk:
            bad.append("%s: %s" % (part, lk[:3]))
    if bad:
        exe.unlink()
        sys.exit("the tool was removed - inside it:\n  " + "\n  ".join(bad[:30]))
    print("made %s (%.1f MB), no full path or user name inside - testing it" % (exe, exe.stat().st_size / 1e6))
    t = subprocess.run([sys.executable, str(ROOT / "sim" / "test_usb_rescue.py"), "--only", "this", "--exe", str(exe)])
    if t.returncode:
        sys.exit("the tool failed its test (sim/test_usb_rescue.py --exe) - not for handing over")
    print("OK: %s" % exe)


if __name__ == "__main__":
    main()
