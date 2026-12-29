"""Local-only preview of the dashboard with synthetic data and no upstream requests."""

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build
import discovery
import settings


def sample_catalog():
    if settings.SOURCE is not None:
        raise ValueError("Unset the site and credential environment variables before running the demo")
    # Feed a mock Caddy configuration to the same discovery code used in production.
    pins = {key: "fixture-" + key for key in build.TARGET_IDS}
    routes = []
    for label, items in build.SITES.items():
        pairs = [(key, path) for key, _, _, path in items]
        if label in build.PROBE_PATHS:
            pairs.append((build.PROBE_TARGET, build.PROBE_PATHS[label]))
        handlers = [{"match": [{"path": [path]}],
                     "handle": [{"handler": "reverse_proxy", "upstreams": [{"dial": pins[key]}]}]}
                    for key, path in pairs]
        routes.append({"match": [{"host": [label + build.DOMAIN]}], "terminal": True,
                       "handle": [{"handler": "subroute", "routes": handlers}]})
    host = "harbor" + build.DOMAIN
    routes.append({"match": [{"host": [host]}], "terminal": True, "handle": [
        {"handler": "subroute", "routes": [
            {"match": [{"path": ["/mcp"]}], "handle": [
                {"handler": "reverse_proxy", "upstreams": [{"dial": "unix//run/example/harbor.sock"}]}]},
            {"handle": [{"handler": "file_server"}]}]}]})
    server = {"listen": [":443"], "routes": routes, "logs": {"logger_names": {host: ["sample"]}}}
    writer = {"output": "file", "filename": settings.SYSTEM["log_dir"] + "/harbor-access.log"}
    config = {"apps": {"http": {"servers": {"demo": server}}},
              "logging": {"logs": {"sample": {"writer": writer}}}}
    scope = {"hosts": [n + build.DOMAIN for n in build.SITES], "upstreams": list(pins.values()),
             "logs": [name + "-access.log" for name in build.SITES if name != settings.DIRECTORY]}
    return discovery.Catalog(scope, pins, config=lambda: config,
                             fetch=lambda _: b"<title>Harbor MCP</title><h1>Harbor</h1><code>/mcp</code>")


def sample_status(directory, now):
    def window(seconds, size):
        end = now - now % 60
        buckets = [[(110 + i * 37 % 133 + 40 * (i % 4)) * (seconds // 300), i % 4, i % 6, 0, 0]
                   for i in range(size)]
        return {"from": end - seconds*size, "until": end, "seconds": seconds, "buckets": buckets,
                "bytes": sum(sum(x) for x in buckets)*3807, "p95_ms": 18, "logs_added": 0,
                "logs_expected": len(directory.logs), "logs_complete": len(directory.logs)}

    return {"version": 1, "checked_at": now, "directory": directory.counts(),
            "process": {"started_at": now-938000, "rss_bytes": 64912384, "open_files": 53,
                        "file_limit": 4096, "goroutines": 45},
            "upstreams": {"count": len(directory.targets), "matches": directory.verified},
            "redirect": {"ok": True, "code": 308}, "https": {"ok": True, "code": 200},
            "certificates": {"expected": len(directory.hosts), "valid": len(directory.hosts),
                             "expires_first": now+3600*24*46, "checked_at": now},
            "traffic": {"hour": window(300, 12), "day": window(3600, 24)}}


def sample_dns(directory, now):
    addresses = {"A": {"status": "answer", "count": 1, "matching": 1, "via": []},
                 "AAAA": {"status": "nodata", "count": 0, "matching": 0, "via": []}}
    summary = {"status": "match", "resolved": True, "families": ["A"],
               "answers": {"google": addresses, "cloudflare": addresses}}
    return {"version": 1, "checked_at": now, "reference_time": now-800, "lifetime": 300,
            "min_refresh": 60, "hosts": dict.fromkeys(directory.hosts, summary)}


def illustration(label, index):
    color = ["#126351", "#234c78", "#59569d", "#655441"][index % 4]
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 360" width="640" height="360">'
            f'<rect width="640" height="360" fill="{color}"/>'
            '<g fill="white"><path d="M50 74h160v15H50zm0 182h314v9H50z" opacity=".55"/>'
            f'<text x="48" y="205" font-family="sans-serif" font-size="76">{label.title()}</text></g>'
            '</svg>').encode()


def mark(data):
    note = """<p role="note" class="wrap">DEMO　架空のデータを表示しています。</p>
    <dialog id="demo-link" aria-label="サンプルのリンク">
      <p>デモに表示しているサイトとエラー履歴は架空のものです。</p>
      <p><code></code></p><form method="dialog"><button>閉じる</button></form>
    </dialog>
    <script src="/demo-links.js" defer></script>"""
    return data.replace(b"<header>", note.encode() + b"<header>", 1)


class Demo(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        if self.headers.get("Host") != "127.0.0.1:" + str(self.server.server_port):
            return self.send_error(400)
        path = url.path
        now = int(time.time())
        directory = self.server.catalog.read()
        if path in ("/proxies/", "/proxies/index.html"):
            return self.reply(200, mark(directory.html()), "text/html; charset=utf-8")
        if path == "/status.json" and url.query == "view=fail2ban":
            names = dict(zip(settings.PUBLIC_JAILS, [1, 2, 0, 4]))
            return self.data({"version": 1, "checked_at": now, "summary": {
                "jails": names, "unique": 6, "other_bans": 0, "other_jails": 0}})
        if path == "/status.json":
            return self.data(sample_status(directory, now))
        if path == "/dns.json":
            return self.data(sample_dns(directory, now))
        if path == "/previews.json":
            records = {k: {"checked": now, "changed": now, "size": len(v),
                           "version": hashlib.sha256(v).hexdigest()[:16]}
                       for k, v in self.server.images.items()}
            return self.data({"pages": records, "interval": 86400, "updated": []})
        for name, blob in self.server.images.items():
            if path == "/previews/" + name + ".webp":
                return self.reply(200, blob, "image/svg+xml")
        name = path.removeprefix("/") + ("index.html" if path.endswith("/") else "")
        if name not in self.server.files:
            return self.reply(404, b"", "text/plain")
        body = self.server.files[name]
        if name.endswith(".html"):
            body = mark(body)
        return self.reply(200, body, mimetypes.guess_type(name)[0] or "application/octet-stream")

    do_HEAD = do_GET

    def data(self, data):
        self.reply(200, json.dumps(data).encode(), "application/json")

    def reply(self, code, body, mime):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if mime == "application/json" else "no-cache")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.path == "/proxies/":
            self.send_header("X-Directory-Page", "public")
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(body)


def create(port=0):
    catalog = sample_catalog()
    server = ThreadingHTTPServer(("127.0.0.1", port), Demo)
    server.files = build.files()
    server.files["demo-links.js"] = (ROOT / "examples/demo-links.js").read_bytes()
    server.catalog = catalog
    names = sorted(build.LANDINGS | catalog.read().pages.keys())
    server.images = {name: illustration(name, i) for i, name in enumerate(names)}
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    with create(parser.parse_args().port) as server:
        print(f"Demo: http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
