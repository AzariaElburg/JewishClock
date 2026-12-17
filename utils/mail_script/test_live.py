"""Tries the published update-email script (Code.gs) from this PC, as a clock would - one step per call:

    C:/pio3/jc_clean/venv/Scripts/python utils/mail_script/test_live.py URL register EMAIL
    C:/pio3/jc_clean/venv/Scripts/python utils/mail_script/test_live.py URL confirm CODE
    C:/pio3/jc_clean/venv/Scripts/python utils/mail_script/test_live.py URL notify installed|failed
    C:/pio3/jc_clean/venv/Scripts/python utils/mail_script/test_live.py URL status       # the daily question
    C:/pio3/jc_clean/venv/Scripts/python utils/mail_script/test_live.py URL stop         # (then: status = "stopped")
    C:/pio3/jc_clean/venv/Scripts/python utils/mail_script/test_live.py URL bad          # refusals: wrong key, bad input

A made-up clock id (TEST_ID); the key "confirm" gives is kept in C:/pio3/jc_clean/mail_test_state.json (not in the project).
"""
import json
import sys
import urllib.request
from pathlib import Path

TEST_ID = "00000000000000aa"
NAME = "TestClock"   # the clock's name, as a clock sends it
STATE = Path("C:/pio3/jc_clean/mail_test_state.json")


def call(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:   # Apps Script answers through a redirect (followed as GET)
        return json.loads(r.read())


def main():
    url, step = sys.argv[1], sys.argv[2]
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    if step == "register":
        print(call(url, {"action": "register", "clockId": TEST_ID, "email": sys.argv[3], "name": NAME}))
    elif step == "confirm":
        r = call(url, {"action": "confirm", "clockId": TEST_ID, "code": sys.argv[3], "name": NAME})
        if r.get("ok"):
            state["key"] = r.pop("key")
            STATE.write_text(json.dumps(state))
            r["key"] = "(kept)"
        print(r)
    elif step == "notify":
        notes = ["Every new version now comes with a \"What's new\" page on the clock: Settings → Clock software → \"What's new\".",
                 "A rare problem when the clock checks its time is fixed."]
        print(call(url, {"action": "notify", "clockId": TEST_ID, "key": state.get("key", ""), "result": sys.argv[3],
                         "version": "9.9.9-2-gabc1234", "from": "9.9.8", "notes": notes, "name": NAME}))
    elif step == "status":
        print(call(url, {"action": "status", "clockId": TEST_ID, "key": state.get("key", ""), "name": NAME}))
    elif step == "stop":
        print(call(url, {"action": "stop", "clockId": TEST_ID, "key": state.get("key", "")}))
    elif step == "bad":
        for what, body in [("wrong key", {"action": "notify", "clockId": TEST_ID, "key": "x" * 64, "result": "installed", "version": "1.2.3"}),
                           ("bad clock id", {"action": "register", "clockId": "zz", "email": "a@b.cd"}),
                           ("bad email", {"action": "register", "clockId": TEST_ID, "email": "not-an-address"}),
                           ("unknown action", {"action": "nothing"}),
                           ("no code asked", {"action": "confirm", "clockId": "00000000000000bb", "code": "123456"})]:
            print("%-15s" % what, call(url, body))


if __name__ == "__main__":
    main()
