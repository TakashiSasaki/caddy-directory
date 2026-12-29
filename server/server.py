"""Serve a bounded set of WebP images over a private, socket-activated HTTP service."""

import hashlib
import json
import os
import re
import socket
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

root = Path(__file__).resolve().parent
version_dir = f"python{sys.version_info.major}.{sys.version_info.minor}"
sys.path[:0] = [str(root), str(root.parent),
                str(Path("/opt/caddy-previews/venv/lib") / version_dir / "site-packages")]
import feed  # noqa: E402
import settings
from capture import LIMIT, PAGES, REVISIONS, render  # noqa: E402

DAY = 86400
RETRY = 3600
PATH = re.compile(r"/previews/([a-z0-9-]+)\.webp(?:\?v=[0-9a-f]{16})?")
INDEX = "/previews.json"


def replace(path, data):
    staging = path.with_suffix(".part")
    try:
        staging.write_bytes(data)
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


def version(data):
    return hashlib.sha256(data).hexdigest()[:16]


class Cache:
    def __init__(self, root, renderer=render, clock=time.time, additions=None):
        self.root = root
        self.renderer = renderer
        self.clock = clock
        self.busy = threading.Lock()
        self.additions = additions
        self.index = root / "index.json"
        try:
            saved = json.loads(self.index.read_bytes())
        except (FileNotFoundError, ValueError):
            saved = {}
        self.pages = self.approved()
        self.records = {
            name: saved.get(name, {})
            if self.file(name).exists()
            else {k: saved.get(name, {}).get(k, 0) for k in ("attempt", "revision")}
            for name in (*PAGES, *self.pages)
        }

    def approved(self, *, required=False):
        if not self.additions:
            return {}
        try:
            data = feed.validate(self.additions())
        except (TypeError, ValueError, OSError):
            if required:
                raise
            return {}
        return {name: page for name, page in data.items()
                if name not in settings.SITE["sites"]}

    def revision(self, name):
        return self.pages[name]["digest"] if name in self.pages else REVISIONS.get(name, 0)

    def allowed(self, name, pages):
        if name in PAGES:
            return True
        return (name in pages and self.records.get(name, {}).get("revision") == pages[name]["digest"]
                and self.records.get(name, {}).get("checked"))

    def reconcile(self):
        # A temporary transport failure must hide unverified names without
        # being treated as explicit removal of all generated thumbnails.
        pages = self.approved(required=True)
        current = self.records
        self.pages = pages
        self.records = {name: current.get(name, {}) for name in (*PAGES, *pages)}
        # Retire only this cache's own single-image entries. Never serve a
        # stale approved document under a changed or withdrawn hostname.
        for name, old in current.items():
            if name in PAGES:
                continue
            if name not in pages or old.get("revision") != pages[name]["digest"]:
                if name in pages:
                    self.records[name] = {}
                (self.root / (name + ".webp")).unlink(missing_ok=True)
        if self.records != current:
            replace(self.index, json.dumps(self.records, separators=(",", ":")).encode())

    def file(self, label):
        if label not in PAGES and label not in self.pages:
            raise ValueError("Unknown page")
        return self.root / (label + ".webp")

    def store(self, name, record):
        new = {**self.records, name: record}
        replace(self.index, json.dumps(new, separators=(",", ":")).encode())
        self.records = new

    def due(self, label):
        row = self.records[label]
        now = int(self.clock())
        if row.get("revision", 0) != self.revision(label):
            return True
        checked = row.get("checked", 0)
        attempt = row.get("attempt", 0)
        if attempt and now - attempt < RETRY:
            return False
        return (
            not checked
            or attempt > checked
            or now - checked >= DAY
            or not self.file(label).is_file()
        )

    def refresh(self):
        updated = []
        if not self.busy.acquire(blocking=False):
            return updated
        try:
            self.reconcile()
            labels = [name for name in self.records if self.due(name)]
            if not labels:
                return updated
            for label in labels:
                self.store(
                    label,
                    {
                        **self.records[label],
                        "attempt": int(self.clock()),
                        "revision": self.revision(label),
                    },
                )
            images = self.renderer(labels, self.pages) if self.additions else self.renderer(labels)
            for label, data in images:
                if label not in labels or not (0 < len(data) <= LIMIT):
                    continue
                if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
                    continue
                previous = self.records[label]
                path = self.file(label)
                now = int(self.clock())
                changed = not path.exists() or path.read_bytes() != data
                if changed:
                    replace(path, data)
                    updated.append(label)
                self.store(
                    label,
                    {
                        "revision": self.revision(label),
                        "checked": now,
                        "attempt": now,
                        "size": len(data),
                        "changed": now if changed else previous.get("changed", now),
                        "version": version(data),
                    },
                )
                print("Updated" if changed else "Unchanged", label, len(data))
        except Exception as error:
            print("Preview refresh failed", type(error).__name__)
        finally:
            self.busy.release()
        return updated

    def manifest(self, updated=()):
        pages = self.approved()
        result = {
            name: {k: row[k] for k in ("checked", "changed", "size", "version") if k in row}
            for name, row in self.records.items()
            if row.get("checked") and self.allowed(name, pages)
            and (self.root / (name + ".webp")).is_file()
        }
        updated = [n for n in updated if n in result]
        return json.dumps(
            {"interval": DAY, "pages": result, "updated": updated}, separators=(",", ":")
        ).encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def reply(self, status, body=b"", mime="text/plain", tag=None):
        self.send_response_only(status)
        if tag:
            self.send_header("ETag", tag)
        if status != 304:
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command == "GET" and status != 304:
            self.wfile.write(body)

    def do_GET(self):
        cache = self.server.cache
        if self.path == INDEX:
            updated = cache.refresh() if self.command == "GET" else ()
            return self.reply(200, cache.manifest(updated), "application/json")
        match = PATH.fullmatch(self.path)
        if match and (match[1] in PAGES or cache.allowed(match[1], cache.approved())):
            try:
                body = cache.file(match[1]).read_bytes()
            except (FileNotFoundError, ValueError):
                return self.reply(404)
            tag = '"' + version(body) + '"'
            if self.headers.get("If-None-Match") == tag:
                return self.reply(304, tag=tag)
            return self.reply(200, body, "image/webp", tag)
        return self.reply(404)

    do_HEAD = do_GET


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    slots = threading.BoundedSemaphore(24)

    def process_request(self, request, client_address):
        self.slots.acquire()
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        print("Request ended", sys.exc_info()[0].__name__)


def main():
    settings.require_live()
    if not settings.PREVIEWS_ENABLED:
        raise RuntimeError("Previews disabled in the site profile")
    if int(os.environ["LISTEN_PID"]) != os.getpid() or os.environ.get("LISTEN_FDS") != "1":
        raise RuntimeError("One private socket is required")
    with Server("", Handler, bind_and_activate=False) as server:
        server.socket.close()
        server.socket = socket.socket(fileno=3)
        server.cache = Cache(Path(os.environ["CACHE_DIRECTORY"]), additions=lambda: feed.read(strict=True))
        server.serve_forever()


if __name__ == "__main__":
    main()
