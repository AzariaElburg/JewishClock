# Rules the compiler can't enforce, checked before every build (pioarduino.ini
# extra_scripts, and sim/build.py / sim/build_clock.py). A hit stops the build.
#
# 1. No millis() / micros() outside include/Uptime.h (2026-11-14): they are
#    32-bit and start over every 49.7 days / 71 minutes; the clock runs for
#    years. Uptime::ms() / us() and Timer are 64-bit (292,000 years).
# 1b. No restart except through include/Restart.h (2026-11-21): it writes the log's waiting
#    lines first - a failed trial's rollback lost its own line once.
# 1c. No C-library character classes (2026-11-21): StringTools::ascii*() instead.
# 1d. Every web route through WebUI::route() / notFound() (Access.h, 2026-11-28): no server->on(),
#    onNotFound() or serveStatic() anywhere else - a route registered past it would skip the page
#    password and the screen code. Only route()'s own lines (marked ROUTE_ITSELF) may.
# 1e. Every refused request through WebUI::refuse() (2026-12-02): no ->send(4xx/5xx ...) elsewhere -
#    it logs what was refused, from whom and why. A response built by hand: WebUI::logRefusal()
#    before it, its send's line marked REFUSAL_LOGGED.
# 1f. Every rename / remove of a file through FileTools (2026-12-04): esp_littlefs answers EBUSY while
#    another task has the file open - the web task and the main loop share files.
# 1g. Never decide by a text's wording (2026-12-13, CLAUDE.md "Decide by the real marker" 4): no strcmp /
#    startsWith / == against a Texts:: text in the clock's code - a code or flag next to the text; and no
#    page script acting on an answer being 'OK' - its status (apiSend().ok).
# 1h. No Texts:: name inside a raw string literal (2026-12-20): the compiler leaves it as plain text, and the setup
#    page showed "Texts::answerSetup..." in its boxes. A <<TOKEN>> there, filled when the page is served.
# 2. Tests never keep their own copy of the clock's words (the user, 2026-11-20):
#    a literal in a test script that matches a text of include/Texts.h - the whole
#    text with anything where the clock fills in ({}, or a LOG text's %s/%d...), or a fixed piece of 12+
#    characters with a space (or one of its sentences / clauses) - stops the build: the test asks the clock instead
#    (sim/clock_facts.py screen_text(), /api/texts). A test's own descriptions
#    (docstrings, the label of a check / log line) don't count, nor a line whose comment says
#    "copy-ok: <why>" (a tool reading an older version, which has no list to ask). Since 2026-12-05 the
#    same for every text NOT on the list that the compliance run scrambles (code_texts(), its own choice,
#    comments left out): move it to the list and ask. The compliance run stays as the safety net.
#    The same for the web page's own messages (Data/index.html PAGE_TEXTS - the tests read
#    them from the page: sim/web_ui.py PW()).
#
# 3. Simulator-only secrets never in the firmware (the user, 2026-11-28; scripts/secret_guard.py):
#    no decryptPassword() call in src/include/lib outside Storage, no sim_secrets file there - and,
#    after every firmware build, firmware.bin is searched for the simulator-only route and marker.
#
# Runs as a PlatformIO pre-script (Import("env") present) or on its own:
#   python scripts/check_rules.py      -> exit 1 and the hits on a violation.
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.path.join(os.getcwd(), "scripts"))
import secret_guard  # noqa: E402 - simulator-only secrets never in the firmware (rule 3)

RULES = [
    (re.compile(r"\b(millis|micros)\s*\(\s*\)"),
     "use Uptime::ms() / Uptime::us() or a Timer (include/Uptime.h) - millis()/micros() are 32-bit and wrap",
     {"include/Uptime.h"}),
    (re.compile(r"\bESP\.restart\s*\(|\besp_restart\s*\(|\besp_ota_mark_app_invalid_rollback_and_reboot\s*\("),
     "restart through Restart::now() / Restart::rollback() (include/Restart.h): the waiting log lines are written first",
     {"include/Restart.h"}),
    (re.compile(r"(->|\.)\s*(on|onNotFound|serveStatic|addHandler)\s*\(\s*(\"|\[|[A-Za-z_])"),
     "register a web route through WebUI::route() / WebUI::notFound() (Access.h) - else it skips the page password",
     set()),
    (re.compile(r"(?<![\w:.])(isdigit|isalpha|isalnum|isspace|isupper|islower|isxdigit|ispunct|toupper|tolower)\s*\("),
     "use StringTools::ascii*() - the C library's character classes are undefined for a Hebrew letter's (negative) bytes",
     set()),
    (re.compile(r"\bLittleFS\s*\.\s*(rename|remove)\s*\("),
     "rename / remove through FileTools::rename() / remove() - esp_littlefs refuses either while another task has the "
     "file open (EBUSY); they wait for it briefly and log it",
     {"src/FileTools.cpp"}),
    (re.compile(r"\bstrcmp\s*\(\s*Texts::|\bstrcmp\s*\([^,;()]*,\s*Texts::"
                r"|\.\s*(startsWith|endsWith|indexOf|equals|equalsIgnoreCase)\s*\(\s*(String\s*\()?Texts::"
                r"|[!=]=\s*(String\s*\()?Texts::"),
     "decide by a code or flag next to the text, never by its wording (CLAUDE.md 'Decide by the real marker' 4) - "
     "a rewording keeps its name and would change the decision",
     set()),
    (re.compile(r"->\s*send\s*\(\s*[45]\d\d\b"),
     "refuse a request through WebUI::refuse() - it logs it (a response built by hand: WebUI::logRefusal() before it, "
     "and mark the send's line REFUSAL_LOGGED)",
     set()),
]


def strip_comments(line, in_block):
    out, i = "", 0
    while i < len(line):
        if in_block:
            j = line.find("*/", i)
            if j < 0:
                return out, True
            i, in_block = j + 2, False
        elif line.startswith("//", i):
            break
        elif line.startswith("/*", i):
            in_block, i = True, i + 2
        elif line[i] == '"':   # skip string literals
            j = i + 1
            while j < len(line) and line[j] != '"':
                j += 2 if line[j] == "\\" else 1
            out += '""'
            i = j + 1
        else:
            out += line[i]
            i += 1
    return out, in_block


def check(root):
    hits = []
    for folder in ("src", "include"):
        for dirpath, _, files in os.walk(os.path.join(root, folder)):
            for name in files:
                if not name.endswith((".cpp", ".h", ".c", ".hpp")):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, root).replace("\\", "/")
                in_block = False
                with open(path, encoding="utf-8", errors="replace") as f:
                    for n, line in enumerate(f, 1):
                        code, in_block = strip_comments(line, in_block)
                        for rx, why, allowed in RULES:
                            if "ROUTE_ITSELF" in line and "WebUI::route" in why:
                                continue   # route()'s own registration (rule 1d)
                            if "REFUSAL_LOGGED" in line and "WebUI::refuse" in why:
                                continue   # logged by WebUI::logRefusal() just before (rule 1e)
                            if rel not in allowed and rx.search(code):
                                hits.append("%s:%d: %s\n    %s" % (rel, n, why, line.strip()))
    return hits


TEST_SCRIPTS = ("sim", "utils/ap_tests.py")
TEXT_ENTRY = re.compile(r'X\((\w+),\s*"((?:[^"\\]|\\.)*)"\)')
PY_LITERAL = re.compile(r'"((?:[^"\\\n]|\\.)*)"|' + r"'((?:[^'\\\n]|\\.)*)'")
# a literal right after one of these is a test's own description of a check, not a comparison
LABEL_BEFORE = re.compile(r"(?:\bcheck|\.expect|\.expect_absent|\.stage|\blog|\bprint)\(\s*$")


# where the clock fills something in: {} (Texts::fill) or a printf specifier (a LOG text) - as
# sim/clock_facts.py _FILLED; a piece between two of them is a fixed part a test may not copy either
FILLED = re.compile(r"\{\}|%[-+ #0]*\d*(?:\.\d+)?(?:hh|h|ll|l|z|j|t|L)?[diouxXeEfgGcsp]")
# a fixed piece's own sentences and clauses: a test copying just "Requesting in background" of
# "Fetch conditions met. Requesting in background: %s" is a copy too (2026-11-22, test_midnight)
CLAUSE = re.compile(r"[.:;!?]\s+|\s+-\s+|\s*[()]\s*")
PAGE_BLOCK = re.compile(r"const PAGE_TEXTS = \{(.*?)\n\};", re.S)
PAGE_ENTRY = re.compile(r"""^\s*(\w+):\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)"),?\s*$""", re.M)


def code_texts(root):
    """Every text the compliance run scrambles (sim/scrambled_build.py, its own choice: message-like literals
    of src/ and include/, minus sim/scramble_keep.txt) - so a test copying words kept anywhere in the clock's
    code, not only on its list, stops the build instead of failing a whole loop's words pass (2026-12-05:
    two drills read the update's log lines by their English words)."""
    sim = os.path.join(root, "sim")
    if not os.path.exists(os.path.join(sim, "scrambled_build.py")):
        return []
    if sim not in sys.path:
        sys.path.insert(0, sim)
    import scrambled_build
    keep, found = scrambled_build.keep_list(), []
    for folder in ("src", "include"):
        for dirpath, _, files in os.walk(os.path.join(root, folder)):
            for name in files:
                if name.endswith((".cpp", ".h")) and name != "Texts.h":   # Texts.h: its entries by name, above
                    with open(os.path.join(dirpath, name), encoding="utf-8", errors="replace") as f:
                        scrambled_build.scramble_file(without_comments(f.read()), keep, found)
    return sorted(set(found))


def without_comments(text):
    """The code with its comments blanked and its string literals kept (words quoted in a comment are no text
    of the clock's)."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            out.append("\n" * text.count("\n", i, n if j < 0 else j))
            i = n if j < 0 else j + 2
        elif text[i] in "\"'":
            q, j = text[i], i + 1
            while j < n and text[j] != q and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def text_rules(root):
    """[(regex, (whose, how to ask))] for the texts of include/Texts.h and the page's PAGE_TEXTS (rule 2)."""
    rules = []
    entries = []
    path = os.path.join(root, "include", "Texts.h")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            entries += [("the clock's", "W().has(%r, ...)" % n, t) for n, t in TEXT_ENTRY.findall(f.read())]
    path = os.path.join(root, "Data", "index.html")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            m = PAGE_BLOCK.search(f.read())
        if m:
            entries += [("the page's", "PW().has(%r, ...)" % n, a or b) for n, a, b in PAGE_ENTRY.findall(m.group(1))]
    entries += [("the clock's (not on its list)", "move them to include/Texts.h, then W().has(NAME, ...)", t)
                for t in code_texts(root)]
    for whose, ask, text in entries:
        name = (whose, ask)
        pieces = FILLED.split(text.replace("%%", "%"))
        if len("".join(pieces).strip()) >= 12:   # short ones ("answer {}") would match any sentence
            rules.append((re.compile(".+".join(re.escape(p) for p in pieces)), name))
        for piece in pieces:
            for part in {piece.strip()} | {c.strip() for c in CLAUSE.split(piece)}:
                if len(part) >= 12 and " " in part:
                    rules.append((re.compile(re.escape(part)), name))
    return rules


def check_test_copies(root):
    rules = text_rules(root)
    files = []
    for entry in TEST_SCRIPTS:
        p = os.path.join(root, entry)
        if os.path.isdir(p):
            files += [os.path.join(p, f) for f in sorted(os.listdir(p)) if f.endswith(".py")]
        elif os.path.exists(p):
            files.append(p)
    hits = []
    for path in files:
        rel = os.path.relpath(path, root).replace("\\", "/")
        in_doc = False
        with open(path, encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                if line.count('"""') % 2 == 1:   # a docstring starts or ends here: a description
                    in_doc = not in_doc
                    continue
                if line.count('"""'):   # a one-line docstring
                    continue
                if in_doc or line.lstrip().startswith("#"):
                    continue
                spans = [m.span() for m in PY_LITERAL.finditer(line)]
                hashes = [i for i, ch in enumerate(line) if ch == "#" and not any(a <= i < b for a, b in spans)]
                code_end = hashes[0] if hashes else len(line)   # a comment after the code: a description too
                if "copy-ok:" in line[code_end:]:   # a deliberate copy, its reason in the comment (a tool for an older clock)
                    continue
                for m in PY_LITERAL.finditer(line):
                    if m.start() >= code_end or LABEL_BEFORE.search(line[:m.start()]):
                        continue
                    s = m.group(1) if m.group(1) is not None else m.group(2)
                    for rx, (whose, ask) in rules:
                        if rx.search(s):
                            hits.append("%s:%d: %s words copied (%r) - ask: %s\n    %s"
                                        % (rel, n, whose, s[:50], ask, line.strip()))
                            break
    return hits


# Rule 2b (2026-12-05): a test never sets one of the clock's own named numbers itself (NAME = 60000,
# "NAME": 5000) - it asks /api/tunables or /api/limits (clock_facts). The two builds that CHANGE the clock's
# values on purpose (quick timers, nudged numbers) are where such lines belong.
NUMBER_SETTERS = {"sim/quick_build.py", "sim/nudged_build.py"}
NUM_DEF = re.compile(r"^\s*#define\s+([A-Z][A-Z0-9_]{2,})\s+[-(0-9]", re.M)
NUM_CONST = re.compile(r"\b(?:static\s+)?(?:inline\s+)?(?:constexpr|const)\s+[\w:<>]+(?:\s+const)?\s+([A-Z][A-Z0-9_]{2,})\s*=\s*[-(0-9]")
NUM_SET = [re.compile(r"^\s*([A-Z][A-Z0-9_]{2,})\s*=\s*[-(0-9]"), re.compile(r"""["']([A-Z][A-Z0-9_]{2,})["']\s*:\s*[-(0-9]""")]


def check_number_copies(root):
    names = set()
    for folder in ("src", "include"):
        for dirpath, _, files in os.walk(os.path.join(root, folder)):
            for name in files:
                if name.endswith((".cpp", ".h")):
                    with open(os.path.join(dirpath, name), encoding="utf-8", errors="replace") as f:
                        t = f.read()
                    names |= set(NUM_DEF.findall(t)) | set(NUM_CONST.findall(t))
    hits = []
    for entry in TEST_SCRIPTS:
        p = os.path.join(root, entry)
        files = [os.path.join(p, f) for f in sorted(os.listdir(p)) if f.endswith(".py")] if os.path.isdir(p) else [p] if os.path.exists(p) else []
        for path in files:
            rel = os.path.relpath(path, root).replace("\\", "/")
            if rel in NUMBER_SETTERS:
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                for n, line in enumerate(f, 1):
                    if "copy-ok:" in line:
                        continue
                    for rx in NUM_SET:
                        m = rx.search(line)
                        if m and m.group(1) in names:
                            hits.append("%s:%d: the clock's number %s set here - ask: tunables() / limits (/api/tunables, "
                                        "/api/limits; TUNABLE_SHARED in its file)\n    %s" % (rel, n, m.group(1), line.strip()))
    return hits


# Rule 2c (the user, 2026-12-06: "wait properly for what we should have been waiting for"): the tests that drive
# the full simulator in real time never guess. A fixed pause of half a second or more (time.sleep(2),
# wait_for_timeout(800)) stands for "it's done by now" - wait for the sign instead: page_settled() / opened() (the
# page has its answers), wait(cond) / steady() / saved_config() (the clock has finished), stays(cond, T) (must not
# change). The PC's date or time as "today" / "now": clock_today(), the clock's restart count. A pause that IS the
# point (time passing on purpose, a person's timing, a must-not window counted out) says why: "pause-ok: <why>",
# "pc-time-ok: <why>" in its line. How tests are written in the first place: CLAUDE.md "Waiting in tests".
WAIT_RULE_FILES = ("sim/web_ui.py", "sim/resilience.py")
GUESSED_PAUSE = re.compile(r"\b(?:time\.sleep\(\s*(\d+(?:\.\d+)?)\s*\)|wait_for_timeout\(\s*(\d+)\s*\))")
PC_TODAY = re.compile(r"datetime\.date\.today\(\)|datetime\.datetime\.now\(\)|strftime\(\s*\"%Y-%m-%d")


def check_test_waits(root):
    hits = []
    for rel in WAIT_RULE_FILES:
        path = os.path.join(root, rel)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                # the code part: texts emptied first (a "#id" selector is not a comment), then the comment cut off
                masked = re.sub(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'', lambda m: '"' + "x" * (len(m.group(0)) - 2) + '"', line)
                code = line[:masked.find("#")] if "#" in masked else line
                if "pause-ok:" not in line:
                    for m in GUESSED_PAUSE.finditer(code):
                        s = float(m.group(1)) if m.group(1) else int(m.group(2)) / 1000
                        if s >= 0.5:
                            hits.append("%s:%d: a guessed pause (%g s) - wait for the sign it stands for (page_settled, "
                                        "wait(cond), steady, stays), or say why it is the point: pause-ok: <why>\n    %s"
                                        % (rel, n, s, line.strip()))
                if "pc-time-ok:" not in line and PC_TODAY.search(code):
                    hits.append("%s:%d: the PC's date/time as the test's \"today/now\" - ask the clock (clock_today()), or "
                                "say why the PC's is meant: pc-time-ok: <why>\n    %s" % (rel, n, line.strip()))
    return hits


PAGE_OK = re.compile(r"[!=]==?\s*['\"]OK['\"]|['\"]OK['\"]\s*[!=]==?")


def check_page_ok(root):
    """Rule 1g, the pages: success by the answer's status (apiSend().ok), never by its words being 'OK'."""
    hits = []
    data = os.path.join(root, "Data")
    for name in sorted(os.listdir(data)) if os.path.isdir(data) else []:
        if not name.endswith(".html"):
            continue
        with open(os.path.join(data, name), encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                if PAGE_OK.search(line):
                    hits.append("Data/%s:%d: success by the answer's status (apiSend().ok), never by its words being 'OK' "
                                "(CLAUDE.md 'Decide by the real marker' 4)\n    %s" % (name, n, line.strip()))
    return hits


# Rule 1h (2026-12-20): no C++ name inside a raw string literal. A page held in R"html(...)html" is plain text to the
# compiler: `placeholder=Texts::answerSetup...` in it reached the family's setup page word for word (2.2.2 to 2.2.4).
# A text of the list goes into such a page as a quoted <<TOKEN>> filled when it is served (WiFiManager.cpp
# portal route; StringTools::htmlAttr() for an attribute's value).
RAW_STRING = re.compile(r'R"([A-Za-z0-9_]{0,16})\((.*?)\)\1"', re.S)
C_PLUS_PLUS_NAME = re.compile(r"\bTexts::\w+")


def check_raw_strings(root):
    hits = []
    for folder in ("src", "include"):
        for dirpath, _, files in os.walk(os.path.join(root, folder)):
            for name in files:
                if not name.endswith((".cpp", ".h", ".c", ".hpp")):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, root).replace("\\", "/")
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                for m in RAW_STRING.finditer(text):
                    for hit in C_PLUS_PLUS_NAME.finditer(m.group(2)):
                        n = text.count("\n", 0, m.start(2) + hit.start()) + 1
                        hits.append("%s:%d: %s inside a raw string literal reaches the page as plain text - put a "
                                    "<<TOKEN>> there and fill it where the page is served (rule 1h)\n    %s"
                                    % (rel, n, hit.group(0), text.splitlines()[n - 1].strip()))
    return hits


def main(root):
    hits = (check(root) + check_raw_strings(root) + check_test_copies(root) + check_number_copies(root)
            + check_test_waits(root) + check_page_ok(root) + secret_guard.source_hits(root))
    for h in hits:
        print("check_rules: " + h)
    return 1 if hits else 0


try:
    Import("env")  # noqa: F821 - PlatformIO's SCons
    _root = env.subst("$PROJECT_DIR")  # noqa: F821
    if main(_root):
        sys.exit("check_rules: build stopped (see above)")

    def _firmware_guard(target, source, env):   # rule 3, on the very bytes that get flashed / packed
        for t in target:
            with open(str(t), "rb") as f:
                bad = secret_guard.firmware_hits(f.read())
            if bad:
                os.remove(str(t))   # never left behind for an upload or a package
                sys.exit("check_rules: firmware holds simulator-only %s - removed, build stopped "
                         "(scripts/secret_guard.py)" % ", ".join(bad))
    env.AddPostAction("$BUILD_DIR/${PROGNAME}.bin", _firmware_guard)  # noqa: F821
except NameError:
    if __name__ == "__main__":
        sys.exit(main(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
