"""
Every simulated clock's ports - web (home), its own Wi-Fi (ap), control - in
one place (2026-11-08). Each kind of clock has its own, so no test lands on
another clock: the drills (resilience) used the work simulator's ports by default, wrote
into it and switched it off, and the Wi-Fi trips (which factory-reset their
clock) would have wiped it. --port-offset shifts a test clock's ports, for
two runs side by side.
"""
PORTS = {
    "family": (8070, 8071, 8079),   # sim/start_clock.py family: the parents' exact build
    # sim/start_clock.py dev: the working build - the plain address http://localhost and, from the home network,
    # this PC's address (the user, 2026-12-12). Port 80 is refused to every other clock (sim_clock_main.cpp).
    "dev":    (80, 8081, 8090),
    "web_ui": (8060, 8061, 8069),   # sim/web_ui.py
    "resilience": (8180, 8181, 8190),   # sim/resilience.py
    "trips":  (8380, 8381, 8390),   # utils/ap_tests.py --sim (the trips against a simulator by hand)
    "from_family": (8480, 8481, 8490),   # sim/web_ui.py from_family: a clock at the family's version, updated
    "simulator_validity": (8680, 8681, 8690),   # run_all_tests.py: the clock compare_web.py checks against the real clock's answers
    "guide":  (8580, 8581, 8590),   # utils/make_install_guide.py: a clock at the family's version, updated for the screenshots
    "manual": (8780, 8781, 8790),   # utils/manual_shots.py: a clock with made-up data, for the screenshots in Data/manual.html
    "rescue": (8880, 8881, 8890),   # sim/test_usb_rescue.py: the rescue tool's clock (on the PC it takes free ports)
    "rescue_source": (8980, 8981, 8990),   # sim/test_usb_rescue.py: the clock the rescued files came from
    "frozen": (9080, 9081, 9090),   # sim/make_frozen_excel.py: a released version's clock exporting the frozen Excel file
    "watchdog_freeze": (9280, 9281, 9290),   # sim/test_watchdog_freeze.py: the clock whose watchdog is tried with held calls and hangs
    "family_night": (9180, 9181, 9190),   # sim/web_ui.py family_night: the family's version taking two releases by itself in one night
}


def stop_server(srv):
    """Stops a test's stand-in HTTP server (http.server) the way a real server going away does: shutdown() only ends
    its loop - the listening socket stays open, the kernel keeps accepting connections into a backlog nobody answers,
    and a late request of the clock hangs until ITS timeout (2026-12-19: the update email's follow-up GET hung the
    clock's one download task 84 s and the calendar download queued behind it). server_close() refuses at once.
    Every test server a test stops goes through here."""
    srv.shutdown()
    srv.server_close()


def ports(kind, offset=0):
    """(home, ap, control) of that kind of clock, shifted by offset."""
    return tuple(p + offset for p in PORTS[kind])


def urls(kind, offset=0):
    """http://127.0.0.1:<port> for (home, ap, control)."""
    return tuple("http://127.0.0.1:%d" % p for p in ports(kind, offset))


# A test clock never asks the real update feed by itself (2026-11-16): every clock asks
# 3 minutes after its start (OnlineUpdate.cpp FIRST_CHECK_AFTER_MS), a full run starts dozens,
# and eight runs in a row used up GitHub's 60 questions an hour - the one test meant for the
# real feed then got 403. Since 2026-12-19 the feed they ask is the run's stand-in (sim/feed_stand_in.py,
# started with the time relay, its port in JC_FEED_STAND_IN): GitHub's own answer for "nothing newer" - a refused
# ask was a request without an answer, and made the clock check the internet at a moment no drill had chosen.
# With no stand-in running the address below is what a clock gets: it refuses at once ("Could not ask for
# updates", nothing on the screen) - never the real GitHub. A test that wants a feed sets its own (config
# updateFeed, /api/config).
NO_FEED = "http://127.0.0.1:9/no-update-feed-in-tests"
# Likewise the update emails' service (2026-11-28): a test clock never mails anyone through the real
# Gmail script (UpdateMail.h); a test that wants one starts sim/mail_stand_in.py (config mailService).
NO_MAIL = "http://127.0.0.1:9/no-mail-service-in-tests"


def test_feed():
    """The update feed a test clock asks: the run's stand-in (sim/feed_stand_in.py, JC_FEED_STAND_IN) - NO_FEED
    (a closed port, refused at once) when none runs, never the real one."""
    import os
    port = os.environ.get("JC_FEED_STAND_IN")
    if not port:
        return NO_FEED
    from feed_stand_in import url
    return url(int(port))


def no_real_feed(fs):
    """Points the clock whose flash folder is fs at test_feed() and NO_MAIL (its config.json, before it starts)."""
    import json
    from pathlib import Path
    f = Path(fs) / "config.json"
    cfg = json.loads(f.read_text(encoding="utf-8"))
    cfg["updateFeed"] = test_feed()
    cfg["mailService"] = NO_MAIL
    f.write_text(json.dumps(cfg, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def older_version_flash(state, version):
    """A test clock that starts at an older version: today's simulator is started as the bootloader, with this
    (a fresh state folder) saying slot 0 holds `version` - it then runs that version's program (JC_VERSIONS).
    The chip's bootloader is not part of an update, so the newest one's stand-in is the right one (2026-12-05:
    an old version's own simulated bootloader replaced its slot states with a plain rename - once refused unseen,
    "on trial" was lost; the drill's power cut then found nothing to roll back)."""
    import json
    from pathlib import Path
    flash = Path(state) / "flash"
    flash.mkdir(parents=True, exist_ok=True)
    (flash / "ota.json").write_text(json.dumps({"boot": 0, "slots": [{"version": version, "state": "valid"},
                                                                   {"version": "", "state": ""}]}), encoding="utf-8")
