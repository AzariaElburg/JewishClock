"""
The hourly health record as the clock serves it (GET /api/debug/health, ?part=old; docs/health_record.md): a tab-separated
table, line 1 the column names, every later line one hour. The scripts that fetch it (sync_from_device.py,
parents_visit.py, clock_diag_trip.py) ask this one place whether an answer IS the record - never a copy of a column name:
an older clock answers an unknown path with its page (HTML), a clock with no record yet with a short text or nothing.
"""


def is_record(body: bytes) -> bool:
    """True when the answer is a record: its first line holds tabs (the header's columns) and is not the page's markup."""
    first = body.split(b"\n", 1)[0]
    return b"\t" in first and not first.lstrip().startswith(b"<")


def rows(body: bytes) -> int:
    """How many hours the record holds (its lines, the header not counted)."""
    return max(0, body.count(b"\n") - 1)
