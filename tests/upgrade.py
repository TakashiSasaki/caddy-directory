"""Exercise a controlled PWA upgrade and host changes against a loopback origin."""

from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import sys
from threading import Thread
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build

DYNAMIC = {"example-service": [("", "MCP", "Example Service", "/mcp")]}
now = datetime.now(UTC)
new = {"/" + name.removesuffix("index.html"): data for name, data in build.files().items()}
previous = os.environ.get("CADDY_UPGRADE_WEB")
if previous:
    old = {key:(Path(previous) / (key[1:] + ("index.html" if key.endswith("/") else ""))).read_bytes()
           for key in new}
else:
    old = dict(new)
    old["/sw.js"] = re.sub(rb'const CACHE = PREFIX \+ ".*?"', b'const CACHE = PREFIX + "fixture"', old["/sw.js"])
new["/proxies/"] = build.render(now, DYNAMIC).encode()


def cache_name(site):
    return "caddy-directory-shell-" + re.search(rb'const CACHE = PREFIX \+ "(.*?)"', site["/sw.js"])[1].decode()


class Site(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        doc = self.server.files.get(path)
        if doc is None:
            self.send_error(503)
            return
        self.send_response(200)
        if path == "/proxies/" and self.server.files is new:
            self.send_header("X-Directory-Page", "public")
        mime = "text/html" if path.endswith("/") else mimetypes.guess_type(path)[0]
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(doc)))
        self.end_headers()
        self.wfile.write(doc)


def test(browser, site):
    origin = "http://127.0.0.1:" + str(site.server_port)
    ctx = browser.new_context(locale="ja-JP")
    page = ctx.new_page()
    page.set_default_timeout(15000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(origin + "/proxies/")
    page.wait_for_function("!!navigator.serviceWorker.controller")
    assert page.evaluate("caches.keys()") == [cache_name(old)]
    assert not page.locator(".discovered").count()
    site.files = new
    assert cache_name(new) != cache_name(old)
    page.evaluate("async () => {const r=await navigator.serviceWorker.getRegistration();await r.update()}")
    page.wait_for_function("""async name => {
      const r=await navigator.serviceWorker.getRegistration();
      return !r.installing && !r.waiting && r.active?.state==="activated" &&
        (await caches.keys()).join(",")===name
    }""", arg=cache_name(new))
    page.reload()
    expect(page.locator(".discovered")).to_have_count(1)
    expect(page.locator("article[data-host^=example-service] h2 a")).to_have_attribute(
        "href", "https://example-service" + build.DOMAIN + "/")
    page.goto(origin + "/proxies/#host-example-service")
    expect(page.locator("article:target")).to_have_count(1)
    app = ctx.new_page()
    app.add_init_script("Object.defineProperty(navigator,'standalone',{value:true})")
    app.goto(origin + "/")
    expect(page.locator("#installed")).to_be_visible()
    app.close()
    page.reload()
    expect(page.locator("#installed")).to_be_hidden()
    page.evaluate('window.dispatchEvent(new Event("appinstalled"))')
    expect(page.locator("#installed")).to_have_text("✓ インストール済み")
    expect(page.locator("#install")).to_be_hidden()
    for width in (320, 380, 450, 910, 1140):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
    # Keep the worker running. The next live navigation must replace the
    # cached list without another build or service-worker update.
    new["/proxies/"] = build.render(now).encode()
    page.reload(wait_until="networkidle")
    expect(page.locator(".discovered")).to_have_count(0)
    assert "example-service" not in page.content()
    new["/proxies/"] = build.render(now, DYNAMIC).encode()
    page.reload(wait_until="networkidle")
    expect(page.locator(".discovered")).to_have_count(1)
    keys = page.evaluate("""async ()=> (await (await caches.open((await caches.keys())[0])).keys())
        .map(r=>new URL(r.url).pathname)""")
    assert len(keys) == 20 and not any(k.startswith(("/previews", "/dns.json", "/status.json")) for k in keys)
    ctx.set_offline(True)
    page.reload(wait_until="domcontentloaded")
    expect(page.locator("#dns-total")).to_have_text("オフライン")
    expect(page.locator(".discovered")).to_have_count(1)
    ctx.set_offline(False)
    new["/dns.json"] = json.dumps({"version": 1, "hosts": {}}).encode()
    page.reload(wait_until="networkidle")
    expect(page.locator("#dns-note a")).to_have_attribute("href", "/proxies/")
    assert not errors, errors
    ctx.close()
    print("PASS old worker to", cache_name(new), "20 cached files, installed badge, additions,"
          " withdrawal, offline fallback, scope change")


with ThreadingHTTPServer(("127.0.0.1", 0), Site) as site, sync_playwright() as pw:
    site.files = old
    Thread(target=site.serve_forever, daemon=True).start()
    executable = os.environ.get("CADDY_DIRECTORY_TEST_BROWSER")
    browser = pw.chromium.launch(executable_path=executable)
    try:
        test(browser, site)
    finally:
        browser.close()
        site.shutdown()
