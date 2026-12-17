"""
A release onto GitHub (2026-11-09), after the tag, the package, the documents,
the source bundle and the clean snapshot are made (CLAUDE.md "Every release"):

    python utils/github_release.py 2.3.0
    python utils/github_release.py 2.2.2 --bridge     (that one release only - CLAUDE.md "One public repository")

1. This project (remote origin): main moves to tag v<version> (main = released
   versions only, ai-assisted = work in progress); main, ai-assisted and the tag
   are pushed.
2. The clean copy (the folder next to this one, ending in _clean): its main and
   its tag v<version> are pushed - it must already have that tag (snapshot.py --tag).
3. A release page on each, for the tag:
   - this project: what the family gets (<dist>/<version>/: the update
     package and the PDFs);
   - the clean copy - the public page and, since 2.2.2, the update feed the clocks ask: the
     source bundle and build kit (<dist>/sources/<version>/), the simulator, the USB rescue
     tool, the update package and its whats-new.txt;
   - --bridge: the package and whats-new.txt on the old feed too, for clocks up to 2.2.1.
   A file already there with the same size is skipped, so a broken run can be
   repeated.

Signs in with what Git Credential Manager stored (signed in once, in a window of
its own); the token is never printed. GitHub owner and repo names are read from
each folder's remote, never written here.
"""
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLEAN = ROOT.parent / (ROOT.name.rsplit("_", 1)[0] + "_clean")
sys.path.insert(0, str(ROOT / "utils"))
from local_dirs import DIST  # noqa: E402
# The update feed clocks up to 2.2.1 ask (until then a repository of its own). --bridge: 2.2.2 put there too, so
# they reach it; it asks the clean copy. Remove this (and --bridge) once the old feed is deleted (CLAUDE.md).
OLD_FEED_REPO = "AzariaElburg/JewishClock-Updates"

FAMILY_TEXT = """The version for the family.

- `JewishClock-update-{v}.jcupdate` - the update, installed from the clock's settings page (Firmware Update)
- `JewishClock-install-guide-{v}.pdf` - how to install it, step by step
- `JewishClock-{v}-whats-new.pdf` - what changed
- `JewishClock-manual-{v}.pdf` - the printed manual

Source package and build kit for this version: the {v} release of the clean copy.
"""
UPDATES_TEXT = """Jewish Clock {v} - the update package. Clocks with automatic updates install it at night;
any clock can install it from Settings > Clock software. Signed: a clock installs only packages its firmware's key confirms.

The update key (key id {key_id}) - for a clock that needs it (a new key, or none): Settings > Clock software > Update key > Paste a key:

```
{key_hex}
```
"""
CLEAN_TEXT = """Jewish Clock {v}.

- `sources-{v}.zip` - the exact source of every library and of the Arduino core this version is built with
- `build-kit-{v}-*.zip` - compiler, ESP-IDF libraries, platform and Python packages, to rebuild this version offline
- `BUILD-KIT-{v}.txt` - how to use the kit
- `JewishClock-Simulator-{v}.zip` - the clock on a Windows PC, no hardware: unpack, double-click Start.cmd
- `JewishClock-USB-rescue-{v}.exe` - when a clock's page can't be reached: connect the clock to a Windows PC by USB and run it; it copies everything off the clock (read only) and makes the Excel backup. For clocks of version 2.2.2 up to {v}.

Licence of this software: © Azaria Elburg, all rights reserved. The licence is yet to be decided; until then nobody may use, copy, change or redistribute it without written permission from Azaria.

Third-party licenses: `THIRD_PARTY_LICENSES/` in the code, and `Data/licenses.txt` (also on the clock: Settings > Clock software > Licenses).
"""


def git(folder, *args):
    r = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True)
    if r.returncode:
        sys.exit("git %s failed in %s:\n%s" % (" ".join(args), folder, r.stderr.strip()))
    return r.stdout.strip()


def owner_repo(folder):
    m = re.search(r"github\.com[:/]([^/]+)/(.+?)(\.git)?$", git(folder, "remote", "get-url", "origin"))
    if not m:
        sys.exit("%s: origin is not a GitHub repository" % folder)
    return m.group(1), m.group(2)


def token():
    out = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                         capture_output=True, text=True, env=dict(os.environ, GCM_INTERACTIVE="never"))
    for line in out.stdout.splitlines():
        if line.startswith("password="):
            return line[len("password="):]
    sys.exit("no GitHub sign-in stored - push once from a window of its own to sign in")


def call(method, host, path, tok, body=None, headers=None, size=None):
    c = http.client.HTTPSConnection(host, timeout=600)
    h = {"Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json",
         "User-Agent": "jewishclock-release", "X-GitHub-Api-Version": "2022-11-28"}
    h.update(headers or {})
    if size is not None:
        h["Content-Length"] = str(size)
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    return r.status, (json.loads(data) if data else None)


class _NoAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """GitHub redirects an asset download to its file store with a signed address; the sign-in
    must not go along (the store refuses two ways of signing in, and it is not its business)."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.remove_header("Authorization")
        return new


def read_back(owner, repo, asset_id, tok):
    """An asset's bytes as anyone downloads them (GitHub redirects to its file store)."""
    req = urllib.request.Request("https://api.github.com/repos/%s/%s/releases/assets/%d" % (owner, repo, asset_id),
                                 headers={"Authorization": "Bearer " + tok, "Accept": "application/octet-stream",
                                          "User-Agent": "jewishclock-release"})
    with urllib.request.build_opener(_NoAuthOnRedirect).open(req, timeout=600) as r:
        return r.read()


def release(folder, tag, title, text, files, tok, where=None):
    """A release page with these files. Made as a DRAFT and published only once every file is
    up and read back byte for byte (2026-11-15): a clock asking the update feed never sees a
    release whose package is still arriving (OnlineUpdate.cpp takes only "uploaded" ones too)."""
    owner, repo = where or owner_repo(folder)
    st, rel = call("GET", "api.github.com", "/repos/%s/%s/releases/tags/%s" % (owner, repo, tag), tok)
    if st == 404:   # a draft has no tag yet as far as this lookup goes: find it in the list
        st2, rels = call("GET", "api.github.com", "/repos/%s/%s/releases?per_page=100" % (owner, repo), tok)
        rel = next((r for r in rels or [] if r.get("draft") and r.get("tag_name") == tag), None) if st2 == 200 else None
        st = 200 if rel else 404
    if st == 404:
        body = json.dumps({"tag_name": tag, "name": title, "body": text, "draft": True})
        st, rel = call("POST", "api.github.com", "/repos/%s/%s/releases" % (owner, repo), tok, body.encode(),
                       {"Content-Type": "application/json"})
        if st != 201:
            sys.exit("%s: release not created: %s %s" % (repo, st, rel))
        print("release page made (draft until its files are up):", rel["html_url"])
    elif st == 200:
        print("release page there%s:" % (" (draft)" if rel.get("draft") else ""), rel["html_url"])
    else:
        sys.exit("%s: %s %s" % (repo, st, rel))
    have = {a["name"]: a for a in rel.get("assets", [])}
    for f in files:
        size = f.stat().st_size
        a = have.get(f.name)
        if a and a["size"] == size and a.get("state") == "uploaded":
            print("  already there:", f.name)
            continue
        if a:   # a broken earlier try (wrong size, never finished): away with it
            call("DELETE", "api.github.com", "/repos/%s/%s/releases/assets/%d" % (owner, repo, a["id"]), tok)
        with open(f, "rb") as fh:
            st, a = call("POST", "uploads.github.com", "/repos/%s/%s/releases/%d/assets?name=%s" % (
                owner, repo, rel["id"], urllib.parse.quote(f.name)), tok, fh,
                {"Content-Type": "application/octet-stream"}, size)
        if st != 201:
            sys.exit("  %s not uploaded: %s %s" % (f.name, st, a))
        have[f.name] = a
        print("  uploaded: %s (%.1f MB)" % (f.name, size / 1e6), flush=True)
    # Read back what a clock would download - exactly the file made here?
    for f in files:
        a = have[f.name]
        if f.suffix != ".jcupdate":
            continue   # the big zips: their size is GitHub's own check; the packages are what clocks take
        got = read_back(owner, repo, a["id"], tok)
        if hashlib.sha256(got).digest() != hashlib.sha256(f.read_bytes()).digest():
            sys.exit("  %s: what GitHub gives back is not the file sent (%d bytes) - the release stays a draft" % (f.name, len(got)))
        print("  read back, the same bytes:", f.name)
    if rel.get("draft"):
        st, rel = call("PATCH", "api.github.com", "/repos/%s/%s/releases/%d" % (owner, repo, rel["id"]), tok,
                       json.dumps({"draft": False, "make_latest": "true"}).encode(), {"Content-Type": "application/json"})
        if st != 200:
            sys.exit("%s: not published: %s %s" % (repo, st, rel))
        print("published:", rel["html_url"])


def feed_part(v, tag, package):
    """What the update feed needs on the page: the package and its What's new - (files, key id, key hex). Checked
    before anything is pushed: no compiled-in Wi-Fi password, the feed is the clean copy, Code.gs asks it first,
    and Data/whats_new.html at the tag has this version on top."""
    sys.path.insert(0, str(ROOT / "utils"))
    import update_key
    from check_feed import feed_repo, package_checks
    import web_files
    # the package by its content: this version, its firmware this version, signed with the clocks' key -
    # never by its file name (the daily monitor's same check, before clocks could see it)
    bad = [what for ok, what in package_checks(Path(package).read_bytes(), v) if not ok]
    if bad:
        sys.exit("%s is not this version's package: %s" % (package, "; ".join(bad)))
    cfg_h = git(ROOT, "show", tag + ":include/Config.h")
    if re.search(r'#define AP_PASSWORD_DEFAULT\s+"[^"]+"', cfg_h):
        sys.exit("this firmware still has a compiled-in Wi-Fi password (AP_PASSWORD_DEFAULT) - never on a public page")
    if feed_repo() != "/".join(owner_repo(CLEAN)):
        sys.exit("Config.h UPDATE_FEED_REPO (%s) is not the clean copy %s" % (feed_repo(), "/".join(owner_repo(CLEAN))))
    gs = (ROOT / "utils" / "mail_script" / "Code.gs").read_text(encoding="utf-8")
    m = re.search(r"const FEED_REPOS = \[([^\]]*)\]", gs)
    repos = re.findall(r"'([^']+)'", m.group(1)) if m else []
    if not repos or repos[0] != feed_repo():
        sys.exit("utils/mail_script/Code.gs FEED_REPOS does not start with the feed %s (Config.h UPDATE_FEED_REPO)" % feed_repo())
    if "--bridge" in sys.argv and OLD_FEED_REPO not in repos:
        sys.exit("utils/mail_script/Code.gs FEED_REPOS lacks the old feed %s - 2.2.2's What's new is only there" % OLD_FEED_REPO)
    # The update emails' What's new (Code.gs whatsNew_() reads this file of the release - the clock sends
    # none, 2026-11-28): the tag's own Data/whats_new.html, its newest section - which must be this version's
    wn = web_files.whats_new_text(git(ROOT, "show", tag + ":Data/whats_new.html"))
    first = wn.splitlines()[0] if wn else ""
    if first != v:
        sys.exit("Data/whats_new.html at %s: its newest section is %r, not %s - not on the feed" % (tag, first, v))
    wn_file = DIST / v / "whats-new.txt"
    wn_file.write_bytes(wn.encode("utf-8"))
    pub = update_key.header_public_der()
    return [package, wn_file], update_key.key_id(pub), pub.hex()


def main():
    args = [a for a in sys.argv[1:] if a != "--bridge"]
    if len(args) != 1 or not re.fullmatch(r"\d+\.\d+\.\d+", args[0]):
        sys.exit(__doc__)
    v = args[0]
    bridge = "--bridge" in sys.argv
    tag = "v" + v
    family = [DIST / v / n for n in ("JewishClock-update-%s.jcupdate" % v, "JewishClock-install-guide-%s.pdf" % v,
                                     "JewishClock-%s-whats-new.pdf" % v, "JewishClock-manual-%s.pdf" % v)]
    src = DIST / "sources" / v
    sources = sorted(src.glob("sources-%s.zip" % v)) + sorted(src.glob("BUILD-KIT-%s.txt" % v)) + \
        sorted(src.glob("build-kit-%s-*.zip" % v))
    missing = [str(f) for f in family if not f.is_file()] + ([] if len(sources) >= 3 else [str(src) + " (sources, kit)"])
    if missing:
        sys.exit("missing:\n  " + "\n  ".join(missing))
    git(ROOT, "rev-parse", "--verify", tag + "^{commit}")
    if not git(CLEAN, "tag", "-l", tag):
        sys.exit("the clean copy has no tag %s - utils/clean/snapshot.py --ref %s --commit MSG --tag %s first" % (tag, tag, tag))
    # The simulator download (2026-11-14): built from the clean copy at the tag - nothing private in it
    sim_zip = DIST / ("JewishClock-Simulator-%s.zip" % v)
    if not sim_zip.is_file():
        if git(CLEAN, "rev-parse", "HEAD") != git(CLEAN, "rev-parse", tag + "^{commit}"):
            sys.exit("the clean copy is not at %s - check it out there to build the simulator download" % tag)
        subprocess.run([sys.executable, str(ROOT / "utils" / "make_sim_download.py"), "--tree", str(CLEAN)], check=True)
    if not sim_zip.is_file():
        sys.exit("no %s - the simulator download names another version (is the clean copy exactly at %s?)" % (sim_zip, tag))
    sources.append(sim_zip)
    rescue = DIST / ("JewishClock-USB-rescue-%s.exe" % v)   # utils/rescue/make_rescue_tool.py, at the tag
    if not rescue.is_file():
        sys.exit("no %s - at the tag: python sim/build_clock.py --rescue, then python utils/rescue/make_rescue_tool.py" % rescue)
    sources.append(rescue)
    feed_files, key_id, key_hex = feed_part(v, tag, family[0])
    tok = token()

    git(ROOT, "branch", "-f", "main", tag)
    git(ROOT, "push", "origin", "main", "ai-assisted", tag)
    print("pushed: main (= %s), ai-assisted, %s" % (tag, tag))
    git(CLEAN, "push", "origin", "main", tag)
    print("clean copy pushed: main,", tag)
    release(ROOT, tag, v, FAMILY_TEXT.format(v=v), family, tok)
    # The clean copy's page is also the update feed the clocks ask (Config.h UPDATE_FEED_REPO, since 2.2.2 -
    # the user, 2026-12-03: one public repository): sources, kit, simulator, rescue tool, and the package
    # with its What's new - published only once all is up and the package read back (release()).
    release(CLEAN, tag, v, CLEAN_TEXT.format(v=v) + "\n" + UPDATES_TEXT.format(v=v, key_id=key_id, key_hex=key_hex),
            sources + feed_files, tok)
    if bridge:   # 2.2.2 only: clocks up to 2.2.1 ask the old feed - this version (asking the clean copy) put there too
        release(None, tag, v, UPDATES_TEXT.format(v=v, key_id=key_id, key_hex=key_hex), feed_files, tok,
                where=tuple(OLD_FEED_REPO.split("/")))
    print("OK")


if __name__ == "__main__":
    main()
