"""
Dates that a year doesn't have, on the screen (simulated time, 2026-12-12 - the user's decisions):
  - 29 February in a common year -> 28 February, for everyone;
  - Hebrew dates move as Hebcal moves them (30 Adar A in a common year: a birthday to 1 Nisan, a yahrzeit
    to 30 Shevat; 30 Cheshvan / 30 Kislev; plain Adar in a leap year: a birthday to Adar B, a yahrzeit stays
    in Adar A; Adar B in a common year to Adar) - with or without the event's year;
  - Adar A by name without a year (isAdarI) stays Adar A; a yahrzeit from a common year's Adar in a leap year
    follows the family's custom (setting adarYahrzeit: Adar A - the Rema, Adar B - the Shulchan Aruch, or both);
  - a date that really moved says so after the name: "(במקום <date>)" / "(instead of <date>)", or the short
    form "(במקום 29.2)" / "(for 29 Feb)" when only that fits the window; neither fits -> the full one.
    Gregorian days always in digits. Adar A -> Adar B (and back) is no move: the same month in that year.
Every day here was checked with Hebcal's own library (@hebcal/hdate getBirthdayHD / getYahrzeitHD); the
every-date comparison itself is in sim/test_own_calculations_vs_hebcal.py.

    C:/pio3/jc_clean/venv/Scripts/python sim/test_moved_dates.py      (after sim/build.py)
"""
import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "utils"))
import web_files  # noqa: E402 - remove_tree: a work folder really gone, or an error
from local_dirs import SIM_EXE, SIM_WORK  # noqa: E402 - never a copy of these paths

ROOT = Path(__file__).resolve().parent.parent
WORK = SIM_WORK / "test_moved_dates"
fails = []


def ev(i, name, typ, **k):
    e = dict(id=i, name=name, type=typ, icon="", image="", hasG=False, gD=0, gM=0, gY=0, hasJ=False, jD=0, jM=0,
             jY="", jYNum=0, afterSunset=False, warn=0)
    e.update(k)
    return e


def greg(i, name, typ, d, m, y=0):
    return ev(i, name, typ, hasG=True, gD=d, gM=m, gY=y)


def heb(i, name, typ, d, m, y=0, **k):
    return ev(i, name, typ, hasJ=True, jD=d, jM=m, jYNum=y, **k)


ADAR, ADAR_B, CHESHVAN, KISLEV = 6, 13, 2, 3

# (case, language, event, moment, the event's slide must contain (None = not shown that day), and must not contain
#  [, settings])
# The note's words are lang.cpp's (the language table) - hand-checked here like every other screen word.
NOTE_HE, NOTE_EN, SHORT_EN = "(במקום ", "(instead of ", "(for "
CASES = [
    # 29 February
    ("feb29 he full", "he", greg(1, "דניאל", "birthday", 29, 2), "2027-02-28 12:00", "דניאל (במקום 29 פברואר)", None),
    ("feb29 he short", "he", greg(1, "ד", "birthday", 29, 2), "2027-02-28 12:00", "ד (במקום 29.2)", None),
    ("feb29 he age", "he", greg(1, "דניאל", "birthday", 29, 2, 2000), "2027-02-28 12:00", "דניאל (27) (במקום 29 פברואר)", None),
    ("feb29 not on 1 March", "he", greg(1, "דניאל", "birthday", 29, 2), "2027-03-01 12:00", None, None),
    ("feb29 leap year: its own day", "he", greg(1, "דניאל", "birthday", 29, 2), "2028-02-29 12:00", "דניאל", NOTE_HE),
    ("feb29 leap year: not on 28th", "he", greg(1, "דניאל", "birthday", 29, 2), "2028-02-28 12:00", None, None),
    ("feb29 wedding", "he", greg(1, "אברהם ושרה", "wedding", 29, 2, 2000), "2027-02-28 12:00", "(במקום 29 פברואר)", None),
    ("feb29 en full", "en", greg(1, "Daniel", "birthday", 29, 2), "2027-02-28 12:00", "Daniel (instead of 29 February)", None),
    ("feb29 en short", "en", greg(1, "D", "birthday", 29, 2), "2027-02-28 12:00", "D (for 29 Feb)", None),
    ("28 Feb itself: no note", "he", greg(1, "דניאל", "birthday", 28, 2), "2027-02-28 12:00", "דניאל", NOTE_HE),
    # 30 Adar (A), without its year: as in a leap year (the user: "like Hebcal")
    ("30 Adar birthday, leap year", "he", heb(2, "רותי", "birthday", 30, ADAR), "2027-03-09 12:00", "רותי", NOTE_HE),
    ("30 Adar birthday, common year -> 1 Nisan", "he", heb(2, "רותי", "birthday", 30, ADAR), "2028-03-28 12:00",
     "רותי (במקום ל׳ אדר א׳)", None),
    ("30 Adar birthday, common year: not on 29 Adar", "he", heb(2, "רותי", "birthday", 30, ADAR), "2028-03-27 12:00", None, None),
    ("30 Adar other event -> 1 Nisan", "he", heb(2, "פגישה", "other", 30, ADAR), "2028-03-28 12:00", "(במקום ל׳ אדר א׳)", None),
    ("30 Adar yahrzeit, common year -> 30 Shevat", "he", heb(3, "משה", "yahrzeit", 30, ADAR), "2028-02-27 12:00",
     "(במקום ל׳ אדר א׳)", None),
    ("30 Adar yahrzeit, leap year", "he", heb(3, "משה", "yahrzeit", 30, ADAR), "2027-03-09 12:00", "משה", NOTE_HE),
    ("30 Adar en", "en", heb(2, "Ruthie", "birthday", 30, ADAR), "2028-03-28 12:00", "Ruthie (instead of 30 Adar I)", None),
    # ... with its year (5784: a leap year)
    ("30 Adar A 5784 birthday in 5788 -> 1 Nisan", "he", heb(2, "רותי", "birthday", 30, ADAR, 5784), "2028-03-28 12:00",
     "(במקום ל׳ אדר א׳)", None),
    ("30 Adar A 5784 yahrzeit in 5788 -> 30 Shevat", "he", heb(3, "משה", "yahrzeit", 30, ADAR, 5784), "2028-02-27 12:00",
     "(במקום ל׳ אדר א׳)", None),
    ("30 Adar A 5784 birthday in 5787 (leap): 30 Adar A", "he", heb(2, "רותי", "birthday", 30, ADAR, 5784), "2027-03-09 12:00", "רותי", NOTE_HE),
    ("30 Adar A 5784 yahrzeit in 5787 (leap): 30 Adar A", "he", heb(3, "משה", "yahrzeit", 30, ADAR, 5784), "2027-03-09 12:00", "משה", NOTE_HE),
    # 30 Adar A by name, without a year (the user, 2026-12-12: test it, in common and leap years)
    ("30 Adar A by name birthday, leap year", "he", heb(2, "רותי", "birthday", 30, ADAR, isAdarI=True), "2027-03-09 12:00", "רותי", NOTE_HE),
    ("30 Adar A by name birthday, common year -> 1 Nisan", "he", heb(2, "רותי", "birthday", 30, ADAR, isAdarI=True), "2028-03-28 12:00",
     "רותי (במקום ל׳ אדר א׳)", None),
    ("30 Adar A by name yahrzeit, leap year", "he", heb(3, "משה", "yahrzeit", 30, ADAR, isAdarI=True), "2027-03-09 12:00", "משה", NOTE_HE),
    ("30 Adar A by name yahrzeit, common year -> 30 Shevat", "he", heb(3, "משה", "yahrzeit", 30, ADAR, isAdarI=True), "2028-02-27 12:00",
     "(במקום ל׳ אדר א׳)", None),
    # ... the yahrzeit custom never moves a 30th (only Adar A has one)
    ("30 Adar yahrzeit, custom Adar B, leap year: 30 Adar A", "he", heb(3, "משה", "yahrzeit", 30, ADAR), "2027-03-09 12:00", "משה", NOTE_HE,
     {"adarYahrzeit": 1}),
    ("30 Adar yahrzeit, custom both, common year -> 30 Shevat", "he", heb(3, "משה", "yahrzeit", 30, ADAR), "2028-02-27 12:00",
     "(במקום ל׳ אדר א׳)", None, {"adarYahrzeit": 2}),
    # plain Adar / Adar B: the month that year has - no move, no note
    ("15 Adar birthday, leap year -> Adar B", "he", heb(4, "שרה", "birthday", 15, ADAR), "2027-03-24 12:00", "שרה", NOTE_HE),
    ("15 Adar birthday, leap year: not in Adar A", "he", heb(4, "שרה", "birthday", 15, ADAR), "2027-02-22 12:00", None, None),
    ("15 Adar yahrzeit, leap year -> Adar A (keep)", "he", heb(5, "יעקב", "yahrzeit", 15, ADAR), "2027-02-22 12:00", "יעקב", NOTE_HE),
    ("15 Adar yahrzeit, leap year: not in Adar B", "he", heb(5, "יעקב", "yahrzeit", 15, ADAR), "2027-03-24 12:00", None, None),
    ("15 Adar 5785 birthday in 5787 -> Adar B", "he", heb(4, "שרה", "birthday", 15, ADAR, 5785), "2027-03-24 12:00", "שרה", NOTE_HE),
    ("15 Adar B birthday, common year -> Adar", "he", heb(6, "לאה", "birthday", 15, ADAR_B), "2028-03-13 12:00", "לאה", NOTE_HE),
    ("15 Adar B 5784 birthday in 5788 -> Adar", "he", heb(6, "לאה", "birthday", 15, ADAR_B, 5784), "2028-03-13 12:00", "לאה", NOTE_HE),
    # 30 Cheshvan / 30 Kislev in a year without them
    ("30 Cheshvan birthday -> 1 Kislev", "he", heb(7, "יוסף", "birthday", 30, CHESHVAN), "2028-11-19 12:00", "(במקום ל׳ חשוון)", None),
    ("30 Kislev birthday -> 1 Tevet", "he", heb(8, "רחל", "birthday", 30, KISLEV), "2029-12-07 12:00", "(במקום ל׳ כסלו)", None),
    # Adar A by name, without a year: a leap year's first Adar (the user, 2026-12-12: "Adar A stays Adar A")
    ("15 Adar A birthday, leap year: Adar A", "he", heb(9, "מרים", "birthday", 15, ADAR, isAdarI=True), "2027-02-22 12:00", "מרים", NOTE_HE),
    ("15 Adar A birthday, leap year: not in Adar B", "he", heb(9, "מרים", "birthday", 15, ADAR, isAdarI=True), "2027-03-24 12:00", None, None),
    ("15 Adar A birthday, common year: Adar", "he", heb(9, "מרים", "birthday", 15, ADAR, isAdarI=True), "2028-03-13 12:00", "מרים", NOTE_HE),
    # A yahrzeit from a common year's Adar in a leap year: the family's custom (OC 568:7)
    ("Adar yahrzeit, custom Adar B: in Adar B", "he", heb(5, "יעקב", "yahrzeit", 15, ADAR), "2027-03-24 12:00", "יעקב", NOTE_HE,
     {"adarYahrzeit": 1}),
    ("Adar yahrzeit, custom Adar B: not in Adar A", "he", heb(5, "יעקב", "yahrzeit", 15, ADAR), "2027-02-22 12:00", None, None,
     {"adarYahrzeit": 1}),
    ("Adar yahrzeit, custom both: in Adar A", "he", heb(5, "יעקב", "yahrzeit", 15, ADAR), "2027-02-22 12:00", "יעקב", NOTE_HE,
     {"adarYahrzeit": 2}),
    ("Adar yahrzeit, custom both: and in Adar B", "he", heb(5, "יעקב", "yahrzeit", 15, ADAR), "2027-03-24 12:00", "יעקב", NOTE_HE,
     {"adarYahrzeit": 2}),
    ("Adar 5785 yahrzeit, custom Adar B: in Adar B of 5787", "he", heb(5, "יעקב", "yahrzeit", 15, ADAR, 5785), "2027-03-24 12:00",
     "יעקב", NOTE_HE, {"adarYahrzeit": 1}),
    ("Adar A 5784 yahrzeit (a leap year's), custom Adar B: stays Adar A", "he", heb(5, "יעקב", "yahrzeit", 15, ADAR, 5784),
     "2027-02-22 12:00", "יעקב", NOTE_HE, {"adarYahrzeit": 1}),
    ("Adar A yahrzeit by name, custom Adar B: stays Adar A", "he", heb(5, "יעקב", "yahrzeit", 15, ADAR, isAdarI=True),
     "2027-02-22 12:00", "יעקב", NOTE_HE, {"adarYahrzeit": 1}),
    ("Adar yahrzeit, custom both, a common year: Adar once", "he", heb(5, "יעקב", "yahrzeit", 15, ADAR), "2028-03-13 12:00",
     "יעקב", NOTE_HE, {"adarYahrzeit": 2}),
]


def slides(case, lang, event, moment, settings=None):
    tag = "".join(c if c.isalnum() else "_" for c in case)
    fs = WORK / tag / "fs"
    web_files.remove_tree(WORK / tag)
    shutil.copytree(ROOT / "Data", fs)
    (fs / "jewish_calendar_data.json").unlink(missing_ok=True)
    cfg = json.loads((fs / "config.json").read_text(encoding="utf-8"))
    cfg.update({"language": lang, "rotationMode": 0}, **(settings or {}))
    (fs / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    (fs / "events.json").write_text(json.dumps([event], ensure_ascii=False), encoding="utf-8")
    out = WORK / tag / "out"
    subprocess.run([str(SIM_EXE), "--fs", str(fs), "--time", moment + ":00", "--seconds", "40", "--out", str(out),
                    "--instant-boot"], capture_output=True)
    texts = []
    for line in (out / "slides.txt").read_text(encoding="utf-8").splitlines():
        text = line.split("\t")[-1]
        if text not in texts:
            texts.append(text)
    return texts


def check(case, ok, detail):
    print("  %s  %s%s" % ("ok  " if ok else "FAIL", case, "" if ok else "  -> %s" % (detail,)))
    if not ok:
        fails.append(case)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if not SIM_EXE.exists():
        sys.exit("build the screen simulator first: python sim/build.py")
    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(lambda c: slides(*c[:4], *c[6:]), CASES))
    for (case, lang, event, moment, want, never, *_), texts in zip(CASES, got):
        mine = [t for t in texts if event["name"] in t]
        if want is None:
            check(case, not mine, mine)
        else:
            check(case, any(want in t and not (never and never in t) for t in mine), mine or texts[:8])
    print("moved dates test: " + ("ALL CORRECT" if not fails else "%d FAILED" % len(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
