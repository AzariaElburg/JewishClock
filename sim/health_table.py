"""
The hourly health record's file read as the table it is (include/HealthRecord.h, docs/health_record.md): line 1 the
column names, every later line one hour. Shared by sim/test_health_record.py and the resilience drill health_record.
The column names of the clock's own values (the registered gauges and counters) are never listed here - they come
from the file's header; only the format's own words are: the fixed columns and the five suffixes of a gauge / stream.
"""
from pathlib import Path

HOUR, SPAN, UPTIME, NOTE, LOST, FIRMWARE, REASON = "unixHour", "spanSeconds", "uptimeSeconds", "note", "hoursLost", "firmware", "resetReason"
FIXED = [HOUR, SPAN, UPTIME, NOTE, LOST, FIRMWARE, REASON]
GAUGE_PARTS = ["min", "max", "median", "count", "last"]
STREAM_PARTS = ["min", "max", "median", "count", "average"]


class Table:
    """A record file: header cells, and each row as {column name: cell text} (rows of another width are in .odd)."""

    def __init__(self, d=None, rel="log/health_record.txt", file=None):
        f = Path(file) if file else Path(d) / "fs" / rel
        self.exists = f.exists()
        self.raw = f.read_bytes() if self.exists else b""
        text = self.raw.decode("utf-8", errors="replace")
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        self.header = lines[0].split("\t") if lines else []
        self.cells = [ln.split("\t") for ln in lines[1:]]
        self.rows = [dict(zip(self.header, c)) for c in self.cells]
        self.whole_width = all(len(c) == len(self.header) for c in self.cells)
        self.odd = [c for c in self.cells if len(c) != len(self.header)]
        self.size = len(self.raw)

    def hours(self):
        return [int(r[HOUR]) if r.get(HOUR, "") != "" else None for r in self.rows]

    def columns_of(self, name):
        """The header's columns of one value: its name before the dot (a counter's is the bare name)."""
        return [c for c in self.header if c == name or c.startswith(name + ".")]

    def gauge(self, r, name, parts=GAUGE_PARTS):
        v = [r.get("%s.%s" % (name, p), "") for p in parts]
        return None if all(x == "" for x in v) else [int(x) for x in v]
