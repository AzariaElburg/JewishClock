"""
Following a clock through a restart, in every test (2026-12-14, the user): a restart is the clock going down and
coming up again - watched by fast samples, with a long watch, so a slow restart is seen for what it is, marked, and the
test goes on; only a clock not back at all within the watch fails.

The proof of a restart is the clock's own new start (the caller's starts(): its "[sim] JewishClock" lines) - never
"it stopped answering" alone: a clock the PC froze for 20 s stops answering and answers again without restarting
(2026-12-14: drill boot_line took that as the watchdog's restart). Going down is recorded, not required: a start that
was seen and answers is back, however quick.

    from restart_watch import follow_restart
    back = follow_restart(starts, up, n0, "settings imported", log)   # n0 = starts() before the action

RESTART_EXPECTED_S: a simulated clock's start, measured 2026-12-14 over 1235 starts of the test runs: setup 4.7 s
(at most 6.5), Wi-Fi joined 13.3 s (at most 20.2) - 26.7 s at the very most, plus its process starting. Over it: marked.
RESTART_WATCH_S: how long a test waits for the clock to be back at all - long, so a slow restart is told apart from
none, and its time is known. SAMPLE_S: how often the clock is asked meanwhile.
"""
import time

RESTART_EXPECTED_S = 40
RESTART_WATCH_S = 240
SAMPLE_S = 0.1
SLOW_RESTARTS = []   # [what, seconds back, seconds down after the action (None: never seen down)]


def follow_restart(starts, up, n0, what, log, expected_s=RESTART_EXPECTED_S, watch_s=RESTART_WATCH_S):
    """True once the clock has started again since starts() was n0 and answers (up()), within watch_s; a restart
    slower than expected_s is marked (SLOW_RESTARTS, the log) - not failed. False (said in the log) if not back."""
    t0 = time.time()
    down_s = None
    asked_at = 0.0   # starts() reads the clock's whole run.log: while it was never seen down, at most once a second
    while time.time() - t0 < watch_s:
        answering = up()
        if not answering and down_s is None:
            down_s = time.time() - t0
        if answering and (down_s is not None or time.time() - asked_at >= 1) and (asked_at := time.time()) and starts() > n0:
            took = time.time() - t0
            if took > expected_s:
                SLOW_RESTARTS.append([what, round(took, 1), None if down_s is None else round(down_s, 1)])
                log("  SLOW RESTART (over the %d s expected): %s - back after %.1f s%s" % (
                    expected_s, what, took, "" if down_s is None else ", down after %.1f s" % down_s))
            return True
        time.sleep(SAMPLE_S)
    log("  RESTART NOT BACK: %s - no new start answering within %d s (%s)" % (
        what, watch_s, "never seen down" if down_s is None else "down after %.1f s" % down_s))
    return False


def report(log):
    """The run's slow restarts, at its end (each was also said when it happened)."""
    log("  slow restarts (over the %d s expected - passed, to find why): %d" % (RESTART_EXPECTED_S, len(SLOW_RESTARTS)))
    for what, took, down in sorted(SLOW_RESTARTS, key=lambda x: -x[1])[:12]:
        log("    %.1f s  %s" % (took, what))
