# Simulator-only secrets never reach the firmware or the public copy (the user, 2026-11-28: "we cannot
# overprotect this"). The private project's simulator has a test-only route that hands out the Wi-Fi
# passwords unscrambled (sim/sim_secrets.inc - read its head). Defined here once, used by:
#   - every firmware build: check_rules.py (before: source_hits) and its post-build step (firmware_hits
#     on firmware.bin - pio run, upload and every update package's firmware);
#   - utils/make_update_package.py (firmware_hits again, on the exact bytes it packs);
#   - utils/clean/snapshot.py + check.py (clean_hits: the public copy);
#   - sim/test_secret_guards.py: proves each of these trips on a planted copy.
import os
import re

SIM_ONLY_FILE = "sim/sim_secrets.inc"
# In the firmware's bytes: the include's marker, or the route's name as a C string
FIRMWARE_FORBIDDEN = (b"JC-SIM-ONLY-NEVER-IN-FIRMWARE", b"/secrets\x00")
# The one function that unscrambles a stored Wi-Fi password, and the only files that may call it
DECRYPT_CALL = re.compile(r"\bdecryptPassword\s*\(")
DECRYPT_ALLOWED = {"src/Storage.cpp", "include/Storage.h"}
SOURCE_EXT = (".cpp", ".h", ".c", ".hpp", ".inc", ".ino")


def firmware_hits(data):
    """What of FIRMWARE_FORBIDDEN is in a firmware image's bytes."""
    return [f.decode("ascii", "replace").rstrip("\x00") for f in FIRMWARE_FORBIDDEN if f in data]


def source_hits(root, folders=("src", "include", "lib")):
    """Firmware sources: the sim-only include, or a decryptPassword() call outside Storage."""
    hits = []
    for folder in folders:
        for dirpath, _, files in os.walk(os.path.join(root, folder)):
            for name in files:
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, root).replace("\\", "/")
                if name == os.path.basename(SIM_ONLY_FILE):
                    hits.append("%s: the simulator-only secrets file inside the firmware's sources" % rel)
                    continue
                if not name.endswith(SOURCE_EXT) or rel in DECRYPT_ALLOWED:
                    continue
                with open(path, encoding="utf-8", errors="replace") as f:
                    for n, line in enumerate(f, 1):
                        if DECRYPT_CALL.search(line) or "sim_secrets" in line:
                            hits.append("%s:%d: unscrambles a stored password outside Storage (secret_guard.py)\n    %s"
                                        % (rel, n, line.strip()))
    return hits


def clean_hits(rel, text):
    """One file of the public copy: the sim-only file itself, or any decryptPassword() outside Storage."""
    rel = rel.replace("\\", "/")
    if rel == SIM_ONLY_FILE or rel.endswith("/" + SIM_ONLY_FILE):
        return ["the simulator-only secrets file (never public)"]
    if rel in DECRYPT_ALLOWED or any(rel.endswith("/" + a) for a in DECRYPT_ALLOWED):
        return []
    if rel.endswith(SOURCE_EXT) and DECRYPT_CALL.search(text):
        return ["decryptPassword() outside Storage (unscrambles a stored password)"]
    if rel != "scripts/secret_guard.py" and FIRMWARE_FORBIDDEN[0].decode() in text:
        return ["the simulator-only marker"]
    return []
