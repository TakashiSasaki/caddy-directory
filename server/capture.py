"""Capture public pages only, with no user URL, credentials, or network in the browser."""

import base64
import hashlib
import http.client
import re
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import feed  # noqa: E402
import settings

LIMIT = 64 * 1024
PROFILES = settings.PREVIEWS
PAGES = {label: (row["title"], tuple(row.get("assets", ()))) for label, row in PROFILES.items()}
REVISIONS = {label: row.get("revision", 0) for label, row in PROFILES.items()}
REQUIRED = {label: row["wait_for_number"] for label, row in PROFILES.items() if "wait_for_number" in row}
SENSITIVE = re.compile(
    r"(?:\d{1,3}\.){3}\d{1,3}|::1\b|/home/|/run/user/|\.onion\b|ocid1\.|"
    r"\b(?:unauthorized|forbidden|access denied|sign in|log in|bad gateway)\b|"
    r"認証が必要|ログインしてください",
    re.I,
)
ROOT = Path(__file__).resolve().parent


class LocalHTTPS(http.client.HTTPSConnection):
    def connect(self):
        # Connect only to Caddy on this host, with normal SNI and certificate checks.
        raw = socket.create_connection(("127.0.0.1", 443), timeout=4)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def asset(label, path, discovered=None):
    if discovered is not None:
        feed.validate({label: discovered})
        allowed = ("/", *discovered["styles"])
    else:
        allowed = ("/", "/favicon.svg", *PAGES[label][1])
    if path not in allowed:
        raise ValueError("Unlisted asset")
    if discovered is not None and path == "/":
        data = feed.fetch_root(label)
        if hashlib.sha256(data).hexdigest() != discovered["digest"]:
            raise ValueError("Landing page changed since discovery")
        return "text/html", data
    connection = LocalHTTPS(label + feed.DOMAIN, timeout=4)
    try:
        connection.request("GET", path, headers={"Accept-Encoding": "identity"})
        response = connection.getresponse()
        mime = response.headers.get_content_type()
        if response.status != 200 or "Set-Cookie" in response.headers:
            raise ValueError("Public resource check failed")
        if discovered is not None and mime != "text/css":
            raise ValueError("Expected a stylesheet")
        if path == "/" and mime != "text/html":
            raise ValueError("Unexpected landing page")
        if mime not in {
            "text/html",
            "image/svg+xml",
            "application/javascript",
            "text/javascript",
            "application/json",
            "text/css",
        }:
            raise ValueError("Unexpected content type")
        content = response.read(1_048_577)
        if len(content) > 1_048_576:
            raise ValueError("Oversize asset")
        return mime, content
    finally:
        connection.close()


def capture(browser, label, discovered=None):
    if discovered is not None:
        feed.validate({label: discovered})
        if label in settings.SITE["sites"]:
            raise ValueError("Reserved host")
        marker, extras = "", discovered["styles"]
    else:
        marker, extras = PAGES[label]
    options = PROFILES.get(label, {})
    host = label + feed.DOMAIN
    context = browser.new_context(
        viewport={"width": 1200, "height": 675},
        color_scheme="light",
        locale="ja-JP",
        reduced_motion="reduce",
        offline=not options.get("online_events", False),
        service_workers="block",
        accept_downloads=False,
        java_script_enabled=discovered is None and options.get("javascript", False),
    )
    try:
        cache = {}
        failed = []

        def respond(route):
            request = route.request
            url = urlsplit(request.url)
            path = url.path
            if url.scheme != "https" or url.netloc != host or request.method != "GET":
                return route.abort("blockedbyclient")
            if discovered is not None and (url.query or url.fragment or path not in ("/", *extras)):
                return route.abort("blockedbyclient")
            path = options.get("aliases", {}).get(path, path)
            if (
                path not in ("/", "/favicon.svg", *extras)
                or request.resource_type
                not in {"document", "image", "script", "stylesheet", "fetch", "xhr"}
                or (
                    request.resource_type == "document"
                    and (path != "/" or "/" in cache)
                )
            ):
                return route.abort("blockedbyclient")
            try:
                if path not in cache:
                    cache[path] = asset(label, path, discovered)
                mime, data = cache[path]
            except Exception:
                if path != "/favicon.svg":
                    failed.append(path)
                return route.abort()
            return route.fulfill(body=data, content_type=mime)

        context.route("**/*", respond)
        page = context.new_page()
        page.set_default_timeout(8000)
        page.goto("https://" + host + "/", wait_until="load", timeout=15000)
        if marker not in page.title() or not page.locator("h1").first.is_visible():
            raise ValueError("Title or heading mismatch")
        if label in REQUIRED:
            page.wait_for_function(
                "s => /[0-9]/.test(document.querySelector(s)?.innerText || '')",
                arg=REQUIRED[label],
                timeout=4800,
            )
        if label == settings.DIRECTORY and options.get("javascript"):
            page.wait_for_function(
                "document.querySelector('#overview').dataset.ready === 'yes'"
            )
            page.wait_for_selector("#bars button", timeout=5000)
        page.evaluate("document.fonts.ready")
        if failed or not set(x for x in extras if x.endswith(".css")) <= set(cache):
            raise ValueError("Incomplete resources")
        text = page.locator("body").inner_text()
        if discovered is not None:
            # Documentation networks in diagrams are synthetic. Authentication
            # guidance in the connection section does not gate the public page.
            text = re.sub(r"(?<![\d.])(?:192\.0\.2|198\.51\.100|203\.0\.113)\.(?:25[0-5]|2[0-4]\d|1?\d?\d)\b", "", text)
            if page.locator("#connect").count() and "/mcp" in page.locator("#connect").first.inner_text():
                text = text.replace("認証が必要です", "")
        if (
            page.url != "https://" + host + "/"
            or page.locator('input[type="password"], iframe, object, embed').count()
            or SENSITIVE.search(text)
        ):
            raise ValueError("Public page check failed")
        cdp = context.new_cdp_session(page)
        for quality in (80, 65, 48, 32):
            image = base64.b64decode(
                cdp.send(
                    "Page.captureScreenshot",
                    {
                        "format": "webp",
                        "quality": quality,
                        "fromSurface": True,
                        "clip": {
                            "x": 0,
                            "y": 0,
                            "width": 1200,
                            "height": 675,
                            "scale": 640 / 1200,
                        },
                    },
                )["data"]
            )
            if (
                image[:4] == b"RIFF"
                and image[8:12] == b"WEBP"
                and 500 < len(image) <= LIMIT
            ):
                return image
        raise ValueError("WebP size out of bounds")
    finally:
        context.close()


def render(labels, additions=None):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as api:
        browser = api.chromium.launch(
            executable_path=str(ROOT / "browser"),
            headless=True,
            timeout=12000,
            args=[
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--disable-background-networking",
            ],
        )
        try:
            for label in labels:
                try:
                    image = capture(browser, label, (additions or {}).get(label))
                except Exception as error:
                    print(
                        "Skipped",
                        label,
                        type(error).__name__,
                        str(error) if isinstance(error, ValueError) else "",
                        flush=True,
                    )
                    continue
                yield label, image
        finally:
            browser.close()
