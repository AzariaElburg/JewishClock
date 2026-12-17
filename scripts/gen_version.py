# PlatformIO pre-build script: the firmware version, from git, into
# src/Version.cpp (declared in include/Version.h).
#
# The version (2026-10-26) - git describe, the usual way:
#   a release is a git tag "v<a.b.c>"            e.g. git tag v2.0.1
#   a build of exactly that tag, firmware sources committed  -> "2.0.1"
#   anything else -> "2.0.1-3-g1a2b3c4" (3 commits after it, at commit
#   1a2b3c4), plus "-dirty" if the firmware sources (src include lib scripts
#   pioarduino.ini) have uncommitted changes or new files. Data/config.json and events.json
#   don't count: they hold the clock's synced values and are always modified.
# No git (or no tag): "0.0.0-unknown". The rule itself: scripts/version_rule.py.
#
# A generated source file, not a compiler define: a define that changes made
# PlatformIO recompile everything - libraries and the whole Arduino core
# included, 5-9 minutes per build. PlatformIO's own advice:
# https://community.platformio.org/t/extra-scripts-and-imprintig-fw-ver-in-code-rebuild-all-files-always/40245
# The file is rewritten only when the version changes, so a build without
# changes compiles nothing.

Import("env")
import os
import sys

project_dir = env.get("PROJECT_DIR")
out_path = os.path.join(project_dir, "src", "Version.cpp")
sys.path.insert(0, os.path.join(project_dir, "scripts"))
import version_rule   # the one rule (scripts/version_rule.py) - sim/build_clock.py asks it too


def firmware_version():
    # One version for a whole test pass (2026-11-30): sim/run_all_tests.py works it out once and hands it to
    # every build of that pass (firmware, simulators, a drill's own build) - a commit during the pass changed it
    # for the builds after it, and the pass then failed against itself. Unset: from git, as always.
    if os.environ.get("JC_VERSION"):
        return os.environ["JC_VERSION"]
    return version_rule.version_from_git(project_dir)


version = firmware_version()
print("Firmware version: %s" % version)

text = (
    "// Written by scripts/gen_version.py - not in git, don't edit.\n"
    '#include "Version.h"\n'
    'const char FIRMWARE_VERSION[] = "%s";\n'
    'extern "C" __attribute__((used)) const char kJcVersionMarker[] = "JCVER=%s;";\n'
    % (version, version)
)
old = open(out_path).read() if os.path.exists(out_path) else None
if old != text:
    with open(out_path, "w", newline="\n") as f:
        f.write(text)
