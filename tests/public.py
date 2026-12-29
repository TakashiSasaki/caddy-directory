"""Validate deployed public data against the actual host and the reviewed local site."""

import http.client
import json
import re
import ssl
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import expected as exp
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "server")]
import build  # noqa: E402
import server  # noqa: E402

HOST = exp.HOST
SITE = "https://" + HOST
LINK = build.settings.SITE.get("header_link")
CLIENT = ssl.create_default_context()


def request(path, status=200, method="GET", host=HOST, tls=True, headers=None):
    connection = (
        http.client.HTTPSConnection(host, timeout=90, context=CLIENT)
        if tls
        else http.client.HTTPConnection(host, timeout=5)
    )
    try:
        connection.request(method, path, headers=headers or {})
        reply = connection.getresponse()
        assert reply.status == status, (host, path, reply.status)
        return reply.headers, reply.read()
    finally:
        connection.close()


for host in (HOST, HOST.capitalize()):
    for path in ("/", "/proxies/", "/directory.css?check=1"):
        target = urlsplit(request(path, 308, tls=False, host=host)[0]["location"])
        assert target.hostname == HOST and target.scheme == "https"
        assert (
            target.path == urlsplit(path).path and target.query == urlsplit(path).query
        )
        assert request(path, host=host)[1]
print("PASS HTTP 308 to the same HTTPS host, path and query, then 200")
assets = {
    "index.html",
    "overview.css",
    "overview.js",
    "proxies/index.html",
    "directory.css",
    "directory.js",
    "dns.js",
    "install.js",
    "sw.js",
    "manifest.webmanifest",
    "favicon.svg",
    "favicon.ico",
    "icons/favicon-32.png",
    "icons/app-192.png",
    "icons/app-512.png",
    "icons/apple-touch-icon.png",
    "icons/maskable.svg",
    "icons/maskable-512.png",
}
if exp.JAILS:
    assets.update({"fail2ban/index.html", "fail2ban.css", "fail2ban.js"})
assert assets == set(exp.ASSETS)
for name in sorted(assets):
    path = "/" + name.removesuffix("index.html")
    headers, data = request(path)
    if path == "/proxies/":
        assert headers["X-Directory-Page"] == "public" and "no-cache" in headers["Cache-Control"]
        stamp = datetime.fromisoformat(re.search(rb'<time datetime="([^"]+)"', data)[1].decode())
        assert data == build.render(stamp, exp.directory.additions).encode()
        assert data.count(b'class="discovered"') == exp.counts["automatic"]
    else:
        assert data == exp.ASSETS[name]
    assert headers["X-Robots-Tag"] == "noindex, nofollow"
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert not re.search(
        rb"(?:\d{1,3}\.){3}\d{1,3}|unix//|/home/|/run/|\.onion|ocid1\.", data
    )
    if name == "sw.js":
        assert headers["Service-Worker-Allowed"] == "/"
        assert "worker-src 'self'" in headers["Content-Security-Policy"]
    if name == "manifest.webmanifest":
        assert headers.get_content_type() == "application/manifest+json"
        manifest = json.loads(data)
        assert manifest["display"] == "standalone" and manifest["start_url"] == "/"
        assert all(icon["src"].lstrip("/") in assets for icon in manifest["icons"])
    if path == "/":
        if LINK:
            assert ('href="' + LINK["url"] + '"').encode() in data
        assert b'id="overview"' in data and b"<article " not in data
        assert b'href="/proxies/"' in data
    if path in ("/", "/proxies/", "/fail2ban/"):
        assert (b'href="/fail2ban/"' in data) == bool(exp.JAILS)
    if path == "/proxies/":
        assert b'href="/"' in data
        assert all(v.encode() not in data for v in build.PROBE_PATHS.values())
        assert data.count(b'class="thumb"') == (len(exp.LANDINGS) if build.settings.PREVIEWS_ENABLED else 0)
        assert (b'id="preview-note"' in data) == build.settings.PREVIEWS_ENABLED
        assert data.count(b"<article ") == len(exp.SITES)
        assert data.count(b"<li data-kind=") == sum(map(len, exp.SITES.values()))
assert set(server.PAGES) | exp.directory.pages.keys() == exp.LANDINGS
assert request("/proxies/", method="HEAD")[1] == b""
assert request("/proxies/index.html")[0]["X-Directory-Page"] == "public"
for label in exp.LANDINGS:
    assert request("/", host=label + build.DOMAIN)[0].get_content_type() == "text/html"
print("PASS asset bytes, headers, optional header link and all public top-level pages")
for route in ("/install", "/install.html"):
    assert request(route, 302)[0]["location"] == "/#install"
assert request("/proxies", 308)[0]["location"] == "/proxies/"
headers, raw_status = request("/status.json")
assert headers.get_content_type() == "application/json" and headers.get_all(
    "cache-control"
) == ["no-store"]
status = json.loads(raw_status)
assert set(status) == {
    "version",
    "directory",
    "checked_at",
    "process",
    "upstreams",
    "certificates",
    "redirect",
    "https",
    "traffic",
}
assert status["version"] == 1 and 0 <= time.time() - status["checked_at"] <= 35
assert status["directory"] == {**exp.counts, "checked_at": status["directory"]["checked_at"]}
assert 0 <= time.time() - status["directory"]["checked_at"] <= 70
assert (
    status["process"]["started_at"] < status["checked_at"]
    and status["process"]["rss_bytes"] > 0
)
assert status["upstreams"] == exp.upstreams
assert status["https"] == {"code": 200, "ok": True}
assert status["redirect"] == {"code": 308, "ok": True}
assert status["certificates"]["expected"] == len(exp.SITES)
for period, n in (("hour", 12), ("day", 24)):
    traffic = status["traffic"][period]
    assert len(traffic["buckets"]) == n and all(
        len(row) == 5 for row in traffic["buckets"]
    )
    assert traffic["logs_expected"] == exp.counts["logs"]
    assert traffic["until"] - traffic["from"] == n * traffic["seconds"]


def safe_types(item):
    if isinstance(item, dict):
        return all(
            (re.fullmatch("[a-z_0-9]+", key) or key in {"Web", "MCP", "API"}) and safe_types(val)
            for key, val in item.items()
        )
    if isinstance(item, list):
        return all(safe_types(x) for x in item)
    return type(item) in {float, int, bool} or item is None


assert safe_types(status)
if "--negative-http" in sys.argv:
    request("/status.json", 405, method="POST")
assert request("/status.json", method="HEAD")[1] == b""
assert len(request("/status.json?refresh=1")[1]) < 8192
print(
    "PASS status fields, times, HTTPS response, redirect, log windows and numeric-only payload"
)
if exp.JAILS:
    headers, raw_jails = request("/status.json?view=fail2ban")
    assert headers.get_content_type() == "application/json"
    assert headers.get_all("cache-control") == ["no-store"]
    counts = json.loads(raw_jails)
    assert set(counts) == {"version", "checked_at", "summary"} and counts["version"] == 1
    assert 0 <= time.time() - counts["checked_at"] <= 15
    summary = counts["summary"]
    assert set(summary) == {"unique", "jails", "other_jails", "other_bans"}
    assert set(summary["jails"]) == set(exp.JAILS)
    assert all(type(x) is int and x >= 0 for x in [summary["unique"], summary["other_bans"],
        summary["other_jails"], *summary["jails"].values()])
    assert request("/status.json?view=fail2ban", method="HEAD")[1] == b""
    print("PASS Fail2ban aggregate schema, timestamps, headers and GET/HEAD")
else:
    request("/status.json?view=fail2ban", 404)
    request("/fail2ban/", 404)
headers, raw_dns = request("/dns.json")
assert headers.get_content_type() == "application/json" and headers.get_all(
    "cache-control"
) == ["no-store"]
assert not re.search(
    rb"(?:\d{1,3}\.){3}\d{1,3}|unix//|/home/|/run/|\.onion|ocid1\.", raw_dns
)
dns = json.loads(raw_dns)
assert dns["version"] == 1 and dns["min_refresh"] == 60 and dns["lifetime"] in (60, 300)
assert 0 <= time.time() - dns["checked_at"] <= dns["lifetime"] + 1
assert set(dns["hosts"]) == {label + build.DOMAIN for label in exp.SITES}
for item in dns["hosts"].values():
    assert item["status"] in {
        "match",
        "mixed",
        "different",
        "disagree",
        "nxdomain",
        "nodata",
        "partial",
        "unknown",
    }
    assert set(item["answers"]) == {"google", "cloudflare"}
    for answers in item["answers"].values():
        assert set(answers) == {"A", "AAAA"}
        for answer in answers.values():
            assert set(answer) <= {"status", "count", "matching", "via"}
            assert all(
                alias is None or alias in dns["hosts"]
                for alias in answer.get("via", [])
            )
assert request("/dns.json", method="HEAD")[1] == b""
if "--negative-http" in sys.argv:
    request("/dns.json", 405, method="POST")
print("PASS", len(assets), "PWA files, install links, DNS data and response scope")
for path in (
    "/dns.json?name=example.org",
    "/reference.json",
    "/status.json?name=example.org",
    "/status.json?refresh=2",
    "/scope.json",
    "/status.py",
    "/traffic.py",
    "/metrics",
    "/reverse_proxy/upstreams",
    "/dns_status.py",
    "/local-targets.md",
    "/index.json",
    "/Caddyfile",
    "/config/",
    "/api/status",
    "/server.py",
    "/previews/",
    "/previews.json?host=unknown",
    "/previews/.webp",
    "/previews/invalid.webp",
    "/previews/invalid.webp?url=invalid",
):
    if "--negative-http" in sys.argv:
        request(path, 404)
if not build.settings.PREVIEWS_ENABLED:
    request("/previews.json", 404)
    for label in exp.LANDINGS:
        request(f"/previews/{label}.webp", 404)
    print("PASS previews disabled, manifest and image routes absent")
    sys.exit(0)
for path in ["/previews.json", *(f"/previews/{v}.webp" for v in sorted(exp.LANDINGS)[:1])]:
    if "--negative-http" in sys.argv:
        request(path, 405, method="POST")
    assert request(path, method="HEAD")[1] == b""
if "--negative-http" in sys.argv:
    print("PASS restricted data absent and invalid route and method rejected")


def image(item):
    label, record = item
    path = f"/previews/{label}.webp"
    headers, content = request(path)
    assert 0 < len(content) == record["size"] <= server.LIMIT
    assert headers.get_content_type() == "image/webp" and content[8:12] == b"WEBP"
    assert server.version(content) == record["version"]
    assert headers["ETag"] == '"' + record["version"] + '"'
    request(path, 304, headers={"If-None-Match": headers["ETag"]})
    assert request(path + "?v=" + record["version"])[1] == content
    process = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-f",
            "webp_pipe",
            "-show_entries",
            "stream=width,height,codec_name",
            "-of",
            "csv=p=0",
            "pipe:0",
        ],
        input=content,
        capture_output=True,
        check=True,
    )
    assert process.stdout.strip() == b"webp,640,360"
    return len(content)


current = json.loads(request("/previews.json")[1])
assert set(current["pages"]) == exp.LANDINGS
assert current["interval"] == 86400
with ThreadPoolExecutor(max_workers=4) as pool:
    sizes = list(pool.map(image, current["pages"].items()))
    reloads = list(
        pool.map(lambda _: json.loads(request("/previews.json")[1]), range(12))
    )
assert all(
    not item["updated"] and item["pages"] == current["pages"] for item in reloads
)
print(
    "PASS",
    len(sizes),
    "WebP images 640x360,",
    sum(sizes),
    "bytes, largest",
    max(sizes, default=0),
    "bytes. All ETags valid. 12 repeat requests used cache.",
)
