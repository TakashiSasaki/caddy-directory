"""Bounded access log aggregation. Only anonymous, fixed-width totals leave this module."""

import gzip
import json
import math
import os
import re
import stat
import time
import zlib
from pathlib import Path

# Log files rotate independently. Inspect the current tails first, followed by
# recent archives for the longer range. Always label incomplete time windows.
TAIL = 4 << 20
ARCHIVE = 12 << 20
MAX_LINE = 128 << 10
MAX_ROWS = 80000
MAX_SECONDS = 2.5
LOG = re.compile(r"[a-z0-9-]+\.log")


class Window:
    def __init__(self, end, width, n, expected):
        self.end = end
        self.start = end - width * n
        self.width = width
        self.expected = expected
        self.rows = [[0] * 5 for _ in range(n)]
        self.durations = []
        self.size = self.complete = self.joined = 0

    def add(self, ts, code, duration, size):
        if self.start <= ts < self.end:
            bucket = int((ts - self.start) // self.width)
            category = code // 100
            index = category - 2 if 2 <= category <= 5 else 4
            self.rows[bucket][index] += 1
            self.durations.append(duration)
            self.size += size

    def public(self):
        durations = sorted(self.durations)
        p95 = durations[math.ceil(0.95 * len(durations)) - 1] if durations else None
        return {
            "from": self.start,
            "until": self.end,
            "seconds": self.width,
            "buckets": self.rows,
            "bytes": self.size,
            "p95_ms": None if p95 is None else round(p95 * 1000, 2),
            "logs_complete": self.complete,
            "logs_added": self.joined,
            "logs_expected": self.expected,
        }


def log_fields(line):
    record = json.loads(line)
    ts, status, duration, size = (
        record[k] for k in ("ts", "status", "duration", "size")
    )
    if (
        type(ts) not in (float, int)
        or not math.isfinite(ts)
        or ts <= 0
        or type(status) is not int
        or not 0 <= status < 600
        or type(duration) not in (float, int)
        or not math.isfinite(duration)
        or not 0 <= duration <= 31536000
        or type(size) is not int
        or not 0 <= size < 2**53
    ):
        raise ValueError("Invalid access record")
    return ts, status, duration, size


def read_tail(path, archived):
    fd = os.open(path, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Expected a regular log file")
        if path.suffix == ".gz":
            if info.st_size > ARCHIVE:
                raise ValueError("Oversize archive")
            with gzip.GzipFile(fileobj=f) as archive:
                buf = archive.read(ARCHIVE + 1)
            if len(buf) > ARCHIVE:
                raise ValueError("Oversize log")
            return buf, False
        cap = ARCHIVE if archived else TAIL
        start = max(0, info.st_size - cap)
        f.seek(start)
        data = f.read(cap)
        return (data.partition(b"\n")[2] if start else data), bool(start)


def files(path):
    yield path
    # Caddy uses sortable rotation timestamps and optionally compresses files.
    pattern = re.compile(re.escape(path.stem) + r"-\d{4}-[\dT.-]+\.log(?:\.gz)?")
    candidates = sorted(
        (
            item
            for item in path.parent.glob(path.stem + "-*.log*")
            if pattern.fullmatch(item.name)
        ),
        reverse=True,
    )
    emitted = set()
    for item in candidates:
        stem = item.name.removesuffix(".gz")
        if stem not in emitted and len(emitted) < 2:
            emitted.add(stem)
            yield item


def traffic(root, names, now, first_entry=None):
    end = int(now) // 60 * 60
    hour = Window(end, 300, 12, len(names))
    day = Window(end, 3600, 24, len(names))
    until = time.monotonic() + MAX_SECONDS
    seen = 0
    for name in names:
        if not LOG.fullmatch(name) or seen >= MAX_ROWS or time.monotonic() >= until:
            break
        oldest = end
        first = (first_entry or {}).get(name)
        reached_first = False
        bad_since = None
        try:
            for i, path in enumerate(files(Path(root) / name)):
                data, truncated = read_tail(path, i > 0)
                for line in reversed(data.splitlines()):
                    if seen >= MAX_ROWS or (
                        seen % 128 == 0 and time.monotonic() >= until
                    ):
                        raise TimeoutError
                    seen += 1
                    try:
                        if len(line) > MAX_LINE:
                            raise ValueError
                        ts, code, duration, size = log_fields(line)
                    except (
                        KeyError,
                        ValueError,
                        TypeError,
                        OverflowError,
                        RecursionError,
                    ):
                        # Retain known totals and mark potentially affected ranges.
                        if bad_since is None:
                            bad_since = oldest
                        continue
                    if ts == first:
                        reached_first = True
                    oldest = min(oldest, ts)
                    if ts < day.start - 120:
                        break
                    hour.add(ts, code, duration, size)
                    day.add(ts, code, duration, size)
                if truncated or oldest <= day.start:
                    break
        except (OSError, EOFError, ValueError, zlib.error):
            pass
        for window in (hour, day):
            new = reached_first and window.start < first < window.end
            if (oldest <= window.start or new) and (
                bad_since is None or bad_since < window.start
            ):
                window.complete += 1
                if new:
                    window.joined += 1
    return {"hour": hour.public(), "day": day.public()}
