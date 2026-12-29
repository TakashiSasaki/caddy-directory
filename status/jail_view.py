"""Unprivileged client for the local, output-only Fail2ban summary socket."""

import json
import socket
import time

from jail_counts import PUBLIC

SOCKET = "/run/caddy-jail-counts.sock"
MAX_AGE = 10


def checked(value):
    # Reconstruct the public response exclusively from known names and counts.
    def count(n):
        if type(n) is not int or not 0 <= n <= 1_000_000:
            raise ValueError
        return n

    if type(value) is not dict or set(value) != {"unique", "jails", "other_jails", "other_bans"}:
        raise ValueError
    items = value["jails"]
    if type(items) is not dict or set(items) != set(PUBLIC):
        raise ValueError
    jails = {k: None if items[k] is None else count(items[k]) for k in PUBLIC}
    unique = count(value["unique"])
    other_jails = count(value["other_jails"])
    other_bans = count(value["other_bans"])
    values = [n for n in jails.values() if n is not None]
    if (other_jails > 256 or other_bans > unique * other_jails
            or unique > sum(values) + other_bans or max(values, default=0) > unique):
        raise ValueError
    return dict(unique=unique, jails=jails, other_jails=other_jails, other_bans=other_bans)


def query():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(4.5)
        sock.connect(SOCKET)
        # No HTTP bytes, client header, query parameter or input crosses this boundary.
        with sock.makefile("rb") as stream:
            data = stream.read(1025)
    if len(data) > 1024:
        raise ValueError
    return checked(json.loads(data))


class JailView:
    def __init__(self, read_counts=query, clock=time.time):
        self.read_counts = read_counts
        self.clock = clock
        self.latest = None

    def read(self):
        now = int(self.clock())
        if self.latest and 0 <= now - self.latest["checked_at"] < MAX_AGE:
            return self.latest
        try:
            result = self.read_counts()
        except (OSError, ValueError, TypeError, RecursionError, OverflowError):
            result = None
        self.latest = dict(version=1, checked_at=int(self.clock()), summary=result)
        return self.latest
