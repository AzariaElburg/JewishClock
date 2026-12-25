"""
One busy loop for sim/http_watch_load.py: keeps one core of the PC busy, then ends by itself (so a burner left behind by a
crashed harness never runs longer than `seconds`).

    python sim/cpu_burner.py SECONDS
"""
import sys
import time

end = time.monotonic() + float(sys.argv[1] if len(sys.argv) > 1 else 60)
n = 0
while time.monotonic() < end:
    for _ in range(100000):
        n += 1
