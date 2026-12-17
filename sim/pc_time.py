"""
The PC's time, precise to the microsecond - for every time a test compares with the clock's or hands to
it as the true time (time servers, readings of the clock's time). 2026-11-30: Python 3.10's time.time()
on Windows is GetSystemTimeAsFileTime - it moves in ticks of up to 15.6 ms (time.get_clock_info("time")),
so a reading is up to 15.6 ms late. The fake time servers and the drill's readings of the clock both
used it: up to ~31 ms between them - a clock judged 28 ms off that wasn't (resilience ntp, "left as it is").
GetSystemTimePreciseAsFileTime is the same clock, read exactly. Timeouts and durations need none of this.

    from pc_time import now   # seconds since 1970, like time.time()
"""
import time

try:
    import ctypes
    from ctypes import wintypes

    _precise = ctypes.windll.kernel32.GetSystemTimePreciseAsFileTime
    _precise.argtypes = [ctypes.POINTER(wintypes.FILETIME)]
    _precise.restype = None
    _EPOCH_DIFF_100NS = 116444736000000000   # 1601-01-01 -> 1970-01-01

    def now():
        ft = wintypes.FILETIME()
        _precise(ctypes.byref(ft))
        return (((ft.dwHighDateTime << 32) | ft.dwLowDateTime) - _EPOCH_DIFF_100NS) / 1e7
except (AttributeError, OSError):   # not Windows: time.time() is precise there
    now = time.time
