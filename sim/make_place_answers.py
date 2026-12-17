"""
Records the answers sim/place_stand_in.py gives the test clocks (sim/place_answers.json, 2026-12-06):

    python sim/make_place_answers.py            # every search in SEARCHES asked again, recorded (the lookup kept)
    python sim/make_place_answers.py --add en Haifa   # one more search (language, name as the clock sends it)
    python sim/make_place_answers.py --check    # the real services still answer like the recorded ones

The city search's answers are the real service's (open-meteo geocoding - public place data). The place lookup's
("where is this internet connection", ip-api.com) is made up - a real one would say where this PC is: LOOKUP
below, never this PC's answer. --check asks the real lookup only for its shape (the fields, "success"), and
never prints or keeps what it said.
"""
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from place_stand_in import ANSWERS, LOOKUP_HOST, SEARCH_HOST, search_key  # noqa: E402

# the searches the tests make (language, name) - the clock asks in Hebrew when a Hebrew letter is in it
SEARCHES = [("en", "Haifa"), ("en", "Jerusalem"), ("en", "London"), ("en", "Qqxxzzvvyy"), ("he", "תל אביב")]
# made up: a place no test machine is told it is in by the real service - as ip-api.com answers the fields the clock asks
LOOKUP = {"status": "success", "country": "Israel", "countryCode": "IL", "city": "Jerusalem",
          "lat": 31.7683, "lon": 35.2137, "timezone": "Asia/Jerusalem", "offset": 7200}
TIMEOUT_S = 20


def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "test-recorder"}), timeout=TIMEOUT_S) as r:
        return json.loads(r.read().decode("utf-8"))


def search_url(language, name):
    return "https://%s/v1/search?count=8&language=%s&format=json&name=%s" % (SEARCH_HOST, language, urllib.parse.quote(name))


def record(searches):
    data = json.loads(ANSWERS.read_text(encoding="utf-8")) if ANSWERS.exists() else {"search": {}}
    data["lookup"] = LOOKUP
    for language, name in searches:
        a = _get(search_url(language, name))
        a.pop("generationtime_ms", None)   # differs on every answer: nothing a test reads
        data["search"][search_key(language, name)] = a
        print("recorded %s|%s: %d result(s)" % (language, name, len(a.get("results", []))))
    ANSWERS.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def check():
    """The real services against the recorded answers: (ok, why). Searches: the same first result (name,
    country, time zone), or none as recorded; the lookup: "success" with the recorded fields."""
    data = json.loads(ANSWERS.read_text(encoding="utf-8"))
    problems = []
    for key, rec in data["search"].items():
        language, name = key.split("|", 1)
        try:
            real = _get(search_url(language, name))
        except Exception as e:
            problems.append("%s: %s" % (key, e))
            continue
        first = lambda a: {k: (a.get("results") or [{}])[0].get(k) for k in ("name", "country", "timezone")}
        if first(real) != first(rec):
            problems.append("%s: now %s, recorded %s" % (key, first(real), first(rec)))
    try:
        real = _get("http://%s/json/?fields=%s" % (LOOKUP_HOST, ",".join(sorted(data["lookup"]))))
        if real.get("status") != "success" or set(real) != set(data["lookup"]):
            problems.append("lookup: fields %s, status %s (recorded: %s)" % (sorted(real), real.get("status"), sorted(data["lookup"])))
    except Exception as e:
        problems.append("lookup: %s" % e)
    return not problems, "; ".join(problems)


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["--check"]:
        ok, why = check()
        print("as recorded" if ok else "DIFFERENT: " + why)
        sys.exit(0 if ok else 1)
    record([tuple(a[1:3])] if a[:1] == ["--add"] else SEARCHES)
