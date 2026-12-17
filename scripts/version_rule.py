"""The firmware's version from git - one rule for the firmware build (scripts/gen_version.py) and the
simulators' (sim/build_clock.py); two copies of it had to be kept alike by hand until 2026-12-13.

  a release is a git tag "v<a.b.c>"; a build of exactly that tag, firmware sources committed -> "2.0.1";
  anything else -> "2.0.1-3-g1a2b3c4" (3 commits after it, at commit 1a2b3c4), plus "-dirty" if the
  firmware sources have changes not committed - a NEW file not yet added counts too (2026-12-13: a build
  holding a file that is not in the tag was still called by the tag's name). Ignored files (src/Version.cpp)
  don't count. No git (or no tag): "0.0.0-unknown".
"""
import subprocess

FIRMWARE_PATHS = ["src", "include", "lib", "scripts", "pioarduino.ini"]


def version_from_git(folder):
    def git(*args):
        r = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None

    desc = git("describe", "--tags", "--long", "--match", "v[0-9]*")   # v2.0.1-3-g1a2b3c4
    if not desc:
        return "0.0.0-unknown"
    tag, commits, sha = desc.rsplit("-", 2)
    dirty = bool(git("status", "--porcelain", "--untracked-files=normal", "--", *FIRMWARE_PATHS))
    version = tag[1:]
    if commits != "0" or dirty:
        version += "-%s-%s" % (commits, sha)
    if dirty:
        version += "-dirty"
    return version
