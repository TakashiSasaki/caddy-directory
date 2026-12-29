"""Compare approved directory hostnames across two public DNS resolvers."""

import http.client
import ipaddress
import json
import os
import re
import socket
import socketserver
import ssl
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import feed  # noqa: E402
import settings

RESOLVERS = {
    "google": ("dns.google", "8.8.8.8", "/resolve"),
    "cloudflare": ("cloudflare-dns.com", "1.1.1.1", "/dns-query"),
}
TYPES = {"A": 1, "AAAA": 28}
AGE, RECHECK = 300, 60
BUDGET = 7.5
HOST = settings.HOST
CONTEXT = ssl.create_default_context()
VALID = {"answer", "nodata", "nxdomain"}


@dataclass(frozen=True)
class Answer:
    status: str
    addresses: frozenset = frozenset()
    aliases: tuple = ()

    def public(self, expected, reviewed):
        row = {"status": self.status}
        if self.addresses:
            row["count"] = len(self.addresses)
            row["matching"] = len(self.addresses & expected)
        if self.aliases:
            row["via"] = [a if a in reviewed else None for a in self.aliases]
        return row


def dns_name(value):
    if not isinstance(value, str) or not value or len(value) > 254:
        raise ValueError("Bad DNS name")
    return value.lower().removesuffix(".")


def parse(payload, host, kind):
    """Only accept terminal A/AAAA records belonging to this question's CNAME chain."""
    qtype = TYPES[kind]
    (question,) = payload["Question"]
    if dns_name(question["name"]) != host or question["type"] != qtype:
        raise ValueError("Mismatched DNS response")
    if payload.get("TC") is not False:
        raise ValueError("Missing or truncated DNS response")
    code = payload["Status"]
    if type(code) is not int:
        raise ValueError("Bad DNS status")
    if code not in (0, 3):
        return Answer({2: "servfail", 5: "refused"}.get(code, "error"))
    records = payload.get("Answer", [])
    if not isinstance(records, list):
        raise ValueError("Bad DNS records")
    aliases, seen = [], {host}
    owner = host
    while True:
        owned = [r for r in records if dns_name(r["name"]) == owner]
        names = {dns_name(r["data"]) for r in owned if r["type"] == 5}
        addresses = frozenset(ipaddress.ip_address(r["data"]) for r in owned if r["type"] == qtype)
        if not names:
            break
        if len(names) != 1 or addresses or len(aliases) >= 16:
            raise ValueError("Invalid CNAME chain")
        owner = names.pop()
        if owner in seen:
            raise ValueError("CNAME loop")
        seen.add(owner)
        aliases.append(owner)
    if any(ip.version != (4 if kind == "A" else 6) for ip in addresses):
        raise ValueError("Wrong address family")
    if code == 3 and addresses:
        raise ValueError("Address in NXDOMAIN answer")
    if addresses:
        state = "answer"
    elif code == 3:
        state = "nxdomain"
    else:
        # Reject referrals and incomplete alias-only replies as inconclusive.
        if not any(rr.get("type") == 6 for rr in payload.get("Authority", [])):
            return Answer("error", aliases=tuple(aliases))
        state = "nodata"
    return Answer(state, addresses, tuple(aliases))


def summarize(results, expected, reviewed):
    answers = [results[p][k] for p in RESOLVERS for k in TYPES]
    addresses = frozenset().union(*(a.addresses for a in answers))
    types = [k for k in TYPES if any(results[p][k].addresses for p in RESOLVERS)]
    partial = any(a.status not in VALID for a in answers)
    differs = any(len({results[p][k] for p in RESOLVERS}) != 1 for k in TYPES)
    contradictory = any(a.status == "nxdomain" for a in answers) and not all(
        a.status == "nxdomain" for a in answers
    )
    if partial:
        status = "partial" if any(a.status in VALID for a in answers) else "unknown"
    elif differs or contradictory or len({a.aliases for a in answers}) != 1:
        status = "disagree"
    elif not addresses:
        status = "nxdomain" if answers[0].status == "nxdomain" else "nodata"
    elif addresses <= expected:
        status = "match"
    elif addresses & expected:
        status = "mixed"
    else:
        status = "different"
    # Distinguish address availability from reaching the expected host.
    positive = [any(v.addresses for v in pair.values()) for pair in results.values()]
    resolved = True if all(positive) else (None if any(positive) or partial else False)
    return {
        "status": status,
        "resolved": resolved,
        "families": types,
        "answers": {
            p: {k: a.public(expected, reviewed) for k, a in pair.items()}
            for p, pair in results.items()
        },
    }


class Client(http.client.HTTPSConnection):
    def __init__(self, provider):
        host, self.address, self.path = RESOLVERS[provider]
        super().__init__(host, timeout=2.4, context=CONTEXT)

    def connect(self):
        raw = socket.create_connection((self.address, 443), timeout=self.timeout)
        self.sock = CONTEXT.wrap_socket(raw, server_hostname=self.host)

    def query(self, host, kind, timeout):
        if not HOST.fullmatch(host) or kind not in TYPES:
            raise ValueError("Unlisted query")
        self.timeout = timeout
        if self.sock:
            self.sock.settimeout(timeout)
        params = {"name": host, "type": kind}
        if self.host == "dns.google":
            params["edns_client_subnet"] = "0.0.0.0/0"
        self.request(
            "GET",
            self.path + "?" + urlencode(params),
            headers={"Accept": "application/dns-json", "Accept-Encoding": "identity"},
        )
        reply = self.getresponse()
        if reply.status != 200 or reply.headers.get_content_type() not in (
            "application/json",
            "application/dns-json",
        ):
            raise ValueError("Unexpected resolver response")
        data = reply.read(65537)
        if not data or len(data) > 65536:
            raise ValueError("Unexpected DNS response length")
        return parse(json.loads(data), host, kind)


def batch(provider, tasks, until):
    client = Client(provider)
    output = {}
    try:
        for host, kind in tasks:
            key = (host, provider, kind)
            for attempt in range(2):
                remaining = until - time.monotonic()
                if remaining <= 0:
                    output[key] = Answer("timeout")
                    break
                try:
                    output[key] = client.query(host, kind, min(2.4, remaining))
                except TimeoutError:
                    client.close()
                    output[key] = Answer("timeout")
                except (OSError, http.client.HTTPException):
                    client.close()
                    output[key] = Answer("error")
                    if not attempt:  # a reused HTTP connection may have been closed
                        continue
                except (ValueError, KeyError, TypeError, AttributeError):
                    client.close()
                    output[key] = Answer("error")
                break
    finally:
        client.close()
    return output


def observe(hosts, expected):
    tasks = [(host, k) for host in hosts for k in TYPES]
    deadline = time.monotonic() + BUDGET
    raw = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [pool.submit(batch, p, tasks[i::4], deadline) for p in RESOLVERS for i in range(4)]
        for job in jobs:
            raw.update(job.result())
    return {
        host: summarize(
            {p: {k: raw[host, p, k] for k in TYPES} for p in RESOLVERS}, expected, hosts
        )
        for host in hosts
    }


def encode(data):
    return json.dumps(data, separators=(",", ":"), allow_nan=False).encode()


class Snapshot:
    def __init__(self, config, path, lookup=observe, clock=time.time, additions=None):
        self.hosts = tuple(config["hosts"])
        if (
            not 1 <= len(self.hosts) <= 64
            or len(set(self.hosts)) != len(self.hosts)
            or not all(HOST.fullmatch(h) for h in self.hosts)
        ):
            raise ValueError("Invalid DNS scope")
        self.baseline = frozenset(self.hosts)
        self.additions = additions
        if additions:
            self.hosts = self.names()
        self.expected = frozenset(ipaddress.ip_address(a) for a in config["expected"])
        if not self.expected or any(not a.is_global for a in self.expected):
            raise ValueError("Expected global addresses")
        self.reference = int(config["reference_time"])
        self.path, self.lookup, self.clock = path, lookup, clock
        self.lock = threading.Lock()
        self.latest = None
        try:
            data = json.loads(path.read_bytes())
            if (
                data["version"] == 1
                and data["reference_time"] == self.reference
                and set(data["hosts"]) == set(self.hosts)
                and type(data["checked_at"]) is int
            ):
                self.latest = data
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def names(self):
        extra = feed.validate(self.additions())
        names = self.baseline | {label + feed.DOMAIN for label in extra}
        if len(names) > 64 or not all(HOST.fullmatch(name) for name in names):
            raise ValueError("Outside DNS scope")
        return tuple(sorted(names))

    def read(self, force=False, head=False):
        with self.lock:
            if self.additions:
                names = self.names()
                if names != self.hosts:
                    self.hosts, self.latest = names, None
            prev = self.latest
            if head:
                return prev
            if prev:
                age = int(self.clock()) - prev["checked_at"]
                if 0 <= age < (RECHECK if force else prev["lifetime"]):
                    return prev
            rows = self.lookup(self.hosts, self.expected)
            incomplete = any(v["status"] in {"unknown", "partial"} for v in rows.values())
            now = int(self.clock())
            current = {
                "version": 1,
                "checked_at": now,
                "reference_time": self.reference,
                "lifetime": RECHECK if incomplete else AGE,
                "min_refresh": RECHECK,
                "hosts": rows,
            }
            self.latest = current
            temp = self.path.with_suffix(".tmp")
            try:
                temp.write_bytes(encode(current))
                os.replace(temp, self.path)
            except OSError:
                print("DNS response kept in memory only")
            print(
                "DNS check",
                len(rows),
                "hosts",
                sum(r["status"] == "match" for r in rows.values()),
                "matching",
            )
            return current


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def do_GET(self):
        if self.path not in ("/dns.json", "/dns.json?refresh=1"):
            return self.reply(404)
        try:
            current = self.server.snapshot.read(
                self.path.endswith("?refresh=1"), self.command == "HEAD"
            )
            if not current:
                return self.reply(503)
            body = encode(current)
        except Exception as e:
            print("DNS check unavailable", type(e).__name__)
            return self.reply(503)
        self.reply(200, body)

    do_HEAD = do_GET

    def reply(self, code, body=b""):
        self.send_response_only(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)


class Server(socketserver.UnixStreamServer):
    def handle_error(self, request, client_address):
        print("Request disconnected")


def main():
    settings.require_live()
    if int(os.environ["LISTEN_PID"]) != os.getpid() or os.environ.get("LISTEN_FDS") != "1":
        raise RuntimeError("One private socket is required")
    config = json.loads((Path(os.environ["CREDENTIALS_DIRECTORY"]) / "reference.json").read_text())
    if settings.CADDYFILE:
        config["hosts"] = settings.public_scope()["hosts"]
    with Server("", Handler, bind_and_activate=False) as server:
        server.socket.close()
        server.socket = socket.socket(fileno=3)
        server.snapshot = Snapshot(config, Path(os.environ["CACHE_DIRECTORY"]) / "latest.json",
                                   additions=feed.read)
        server.serve_forever()


if __name__ == "__main__":
    main()
