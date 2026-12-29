"""Browse only synthetic data. Optional screenshots are safe to include in documentation."""

import argparse
import os
from pathlib import Path
import sys
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))
import demo


def run(site, output):
    if output:
        output.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("CADDY_DIRECTORY_TEST_BROWSER"))
        ctx = browser.new_context(locale="ja-JP", service_workers="block")
        page = ctx.new_page()
        page.set_default_timeout(5500)
        errors, requests = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda req: requests.append(req.url))
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(site)
                   else route.abort())
        for slug, name in (("", "dashboard"), ("proxies/", "directory"), ("fail2ban/", "jails")):
            page.goto(site + slug, wait_until="networkidle")
            expect(page.get_by_role("note")).to_contain_text("DEMO")
            if not slug:
                expect(page.locator("#host-total")).to_have_text("5")
                expect(page.locator("#target-total")).to_have_text("8")
                expect(page.locator("#verdict")).to_have_text("正常稼働")
                for selector in (".related", ".history-link"):
                    page.locator(selector).click()
                    expect(page.locator("#demo-link")).to_be_visible()
                    page.keyboard.press("Escape")
                page.evaluate("document.activeElement.blur()")
            elif slug == "proxies/":
                expect(page.locator("#host-harbor .discovered")).to_have_text("自動検出")
                expect(page.locator("article[data-dns=match]")).to_have_count(5)
                expect(page.locator("#host-restricted h2 a")).to_have_count(0)
                expect(page.locator("#host-harbor img")).to_have_js_property("naturalWidth", 640)
                page.locator("#q").fill("Ｈａｒｂｏｒ")
                expect(page.locator("li:visible")).to_have_count(1)
                page.locator("#q").fill("")
                page.locator("#q").blur()
            else:
                expect(page.locator("#unique")).to_have_text("6")
            for width in (320, 390, 960, 1280):
                page.set_viewport_size({"width": width, "height": 870})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if output:
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=output / (name + ".png"), full_page=True)
        assert not errors, errors
        assert all(url.startswith(site) and urlsplit(url).path != "/mcp" for url in requests)
        ctx.close()
        browser.close()
        print("PASS three synthetic views, mobile and desktop, zero upstream requests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with demo.create() as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            run(f"http://127.0.0.1:{server.server_port}/", args.screenshots)
        finally:
            server.shutdown()
