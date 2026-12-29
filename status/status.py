"""Read-only public summaries from Caddy's local process, TLS listener and access logs."""

import http.client
import json
import math
import os
import re
import socket
import socketserver
import ssl
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import discovery  # noqa: E402
import feed  # noqa: E402
import settings
from traffic import LOG, traffic  # noqa: E402
from jail_view import JailView  # noqa: E402

DOMAIN = settings.DIRECTORY + settings.DOMAIN
HOST = settings.HOST
ROOT = Path("/opt/caddy-status-logs")
LIFETIME = 30
RECHECK = 10
CERT_LIFETIME = 300
CONTEXT = ssl.create_default_context()
METRICS = {
    "process_start_time_seconds": "started_at",
    "process_resident_memory_bytes": "rss_bytes",
    "process_open_fds": "open_files",
    "process_max_fds": "file_limit",
    "go_goroutines": "goroutines",
}


def scope(data):
    hosts, logs, targets = data["hosts"], data["logs"], data["upstreams"]
    if (
        not 1 <= len(hosts) <= 64
        or DOMAIN not in hosts
        or not all(HOST.fullmatch(x) for x in hosts)
        or len(logs) != len(hosts) - 1
        or not all(LOG.fullmatch(x) for x in logs)
        or not (len(targets) == 0 if settings.CADDYFILE else 1 <= len(targets) <= 128)
        or not all(isinstance(x, str) and x for x in targets)
        or any(len(items) != len(set(items)) for items in (hosts, logs, targets))
    ):
        raise ValueError("Invalid private inventory")
    first = data.get("first_entry", {})
    if not isinstance(first, dict) or any(
        name not in logs or type(ts) not in (int, float) or not 0 < ts < 2**53
        for name, ts in first.items()
    ):
        raise ValueError("Invalid first log entries")
    return {
        **{k: tuple(data[k]) for k in ("hosts", "logs", "upstreams")},
        "first_entry": first,
    }


def admin(path):
    if path not in ("/metrics", "/reverse_proxy/upstreams"):
        raise ValueError("Unsupported admin resource")
    conn = http.client.HTTPConnection("127.0.0.1", 2019, timeout=1.5)
    try:
        conn.request("GET", path, headers={"Accept-Encoding": "identity"})
        res = conn.getresponse()
        data = res.read(262145)
        if res.status != 200 or len(data) > 262144:
            raise ValueError("Unexpected admin response")
        return data
    finally:
        conn.close()


def process_info(data, now):
    values = {}
    for row in data.decode("utf-8").splitlines():
        key, _, value = row.partition(" ")
        if key in METRICS:
            number = float(value)
            if not math.isfinite(number) or not 0 <= number < 2**53:
                raise ValueError("Invalid process metric")
            values[METRICS[key]] = int(number)
    if (
        values.keys() != set(METRICS.values())
        or not 0 < values["started_at"] <= now
        or not values["rss_bytes"]
        or not values["file_limit"]
    ):
        raise ValueError("Missing process metrics")
    return values


def inventory(data, expected):
    items = json.loads(data)
    if not isinstance(items, list) or len(items) > 1024:
        raise ValueError("Unexpected upstream inventory")
    actual = {r["address"] for r in items}
    if len(actual) != len(items) or not all(isinstance(v, str) and v for v in actual):
        raise ValueError("Invalid upstream list")
    return {"count": len(actual), "matches": set(expected) == actual}


def check_front(tls):
    # Both probes go to this machine only. Never follow the redirect or read a body.
    raw = socket.create_connection(("127.0.0.1", 443 if tls else 80), timeout=1.5)
    try:
        conn = CONTEXT.wrap_socket(raw, server_hostname=DOMAIN) if tls else raw
        with conn:
            conn.sendall(
                f"HEAD / HTTP/1.1\r\nHost: {DOMAIN}\r\nConnection: close\r\n\r\n".encode(
                    "ascii"
                )
            )
            with http.client.HTTPResponse(conn, method="HEAD") as response:
                response.begin()
                if tls:
                    return {"code": response.status, "ok": response.status == 200}
                exact = response.getheader("Location") == f"https://{DOMAIN}/"
                return {"code": response.status, "ok": exact and response.status == 308}
    finally:
        raw.close()


def certificate(host):
    if not HOST.fullmatch(host):
        raise ValueError("Unexpected TLS hostname")
    with socket.create_connection(("127.0.0.1", 443), timeout=1.1) as raw:
        with CONTEXT.wrap_socket(raw, server_hostname=host) as sock:
            return int(ssl.cert_time_to_seconds(sock.getpeercert()["notAfter"]))


def optional(fn, *args):
    try:
        return fn(*args)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
        http.client.HTTPException,
        RecursionError,
    ):
        return None


def certificates(hosts, now):
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda host: optional(certificate, host), hosts))
    valid = [ts for ts in results if ts and ts > now]
    return {
        "checked_at": now,
        "expected": len(hosts),
        "valid": len(valid),
        "expires_first": min(valid, default=None),
    }


class Snapshot:
    """One in-memory response per process. Serial service coalesces simultaneous reads."""

    def __init__(self, config, clock=time.time, catalog=None):
        self.scope = scope(config)
        self.clock = clock
        self.catalog = catalog
        self.directory = None
        self.latest = self.tls = None

    def read(self, force=False, head=False):
        now = int(self.clock())
        if head:
            return self.latest
        if self.catalog:
            current = self.catalog.read()
            if self.directory != current:
                if not self.directory or self.directory.hosts != current.hosts:
                    self.tls = None
                self.directory = current
                self.scope.update(hosts=current.hosts, upstreams=current.targets, logs=current.logs)
                self.latest = None
        if self.latest and 0 <= now - self.latest["checked_at"] < (
            RECHECK if force else LIFETIME
        ):
            return self.latest
        if self.tls:
            age = now - self.tls["checked_at"]
            good = self.tls["valid"] == self.tls["expected"]
            if age < 0 or age >= (60 if force or not good else CERT_LIFETIME):
                self.tls = None
        # The individual indicators are intentionally independent. A timeout
        # must not become a zero or hide the rest of the page.
        with ThreadPoolExecutor(max_workers=6) as pool:
            metrics = pool.submit(
                optional, lambda: process_info(admin("/metrics"), now)
            )
            targets = pool.submit(
                optional,
                lambda: inventory(
                    admin("/reverse_proxy/upstreams"), self.scope["upstreams"]
                ),
            )
            redirect = pool.submit(optional, check_front, False)
            https = pool.submit(optional, check_front, True)
            stats = pool.submit(
                optional,
                traffic,
                ROOT,
                self.scope["logs"],
                now,
                self.scope["first_entry"],
            )
            if self.tls is None:
                self.tls = optional(certificates, self.scope["hosts"], now)
        self.latest = {
            "version": 1,
            "checked_at": now,
            "process": metrics.result(),
            "upstreams": targets.result(),
            "redirect": redirect.result(),
            "https": https.result(),
            "certificates": self.tls,
            "traffic": stats.result(),
        }
        if self.directory:
            self.latest["directory"] = self.directory.counts()
            if not self.directory.available:
                self.latest["upstreams"] = None
            elif not self.directory.verified and self.latest["upstreams"]:
                self.latest["upstreams"]["matches"] = False
        return self.latest


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def do_GET(self):
        if self.path.partition("?")[0] in ("/proxies/", "/proxies/index.html"):
            directory = self.server.snapshot.catalog.read()
            return self.reply(200, directory.html(), "text/html; charset=utf-8")
        if self.path == "/status.json?view=fail2ban" and settings.PUBLIC_JAILS:
            current = self.server.jails.read()
            return self.reply(200, json.dumps(current, separators=(",", ":")).encode())
        if self.path not in ("/status.json", "/status.json?refresh=1"):
            return self.reply(404)
        try:
            current = self.server.snapshot.read(
                force=self.path.endswith("?refresh=1"), head=self.command == "HEAD"
            )
            if current is None:
                return self.reply(503)
            data = json.dumps(current, separators=(",", ":"), allow_nan=False).encode()
        except Exception as error:
            print("Status unavailable", type(error).__name__)
            return self.reply(503)
        self.reply(200, data)

    do_HEAD = do_GET

    def reply(self, status, body=b"", mime="application/json"):
        self.send_response_only(status)
        self.send_header("Content-Type", mime)
        if mime.startswith("text/html"):
            self.send_header("X-Directory-Page", "public")
        # Caddy sets the public no-store header on this route.
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command == "GET":
            self.wfile.write(body)


class Server(socketserver.UnixStreamServer):
    def handle_error(self, *_):
        print("Status request ended")


class Feed(socketserver.BaseRequestHandler):
    """Write a tiny approved projection. Never receive client data."""
    def handle(self):
        self.request.settimeout(1)
        directory = self.server.catalog.read()
        if not directory.available:
            return
        raw = json.dumps(directory.pages, separators=(",", ":")).encode()
        if len(raw) <= feed.MAX_SIZE:
            self.request.sendall(raw)


def listener(sock, handler):
    server = Server("", handler, bind_and_activate=False)
    server.socket.close()
    server.socket = sock
    return server


def main():
    settings.require_live()
    if (
        int(os.environ["LISTEN_PID"]) != os.getpid()
        or os.environ.get("LISTEN_FDS") != "2"
    ):
        raise RuntimeError("Both private systemd sockets are required")
    base = Path(os.environ["CREDENTIALS_DIRECTORY"])
    if settings.CADDYFILE:
        config, pins = settings.public_scope(), None
    else:
        config = json.loads((base / "scope.json").read_bytes())
        pins = json.loads((base / "pins.json").read_bytes())
    catalog = discovery.Catalog(scope(config), pins)
    sockets = {s.getsockname(): s for s in (socket.socket(fileno=3), socket.socket(fileno=4))}
    with (listener(sockets["/run/caddy-status.sock"], Handler) as server,
          listener(sockets["/run/caddy-directory/feed.sock"], Feed) as local):
        local.catalog = catalog
        threading.Thread(target=local.serve_forever, daemon=True).start()
        server.snapshot = Snapshot(config, catalog=catalog)
        server.jails = JailView()
        server.serve_forever()


if __name__ == "__main__":
    main()
