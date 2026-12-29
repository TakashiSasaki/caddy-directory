"""Verify real DNS and browser-only simulated failures, without modifying the service."""

from pathlib import Path
import sys
import expected as exp
from playwright.sync_api import sync_playwright

site = exp.SITE
out = exp.OUT / "overview"
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=exp.BROWSER)
    page = browser.new_page(locale="ja-JP", service_workers="block")
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)[:180]))
    page.goto(site + "proxies/", wait_until="networkidle")
    page.wait_for_selector('#dns-panel[data-ready="yes"]')
    assert page.locator("article[data-dns=match]").count() == len(exp.SITES)
    page.locator(".dns-badge").first.click()
    for w in [320, 375, 390, 520, 670, 740, 741, 825, 920, 921, 1050, 1280]:
        page.set_viewport_size({"width": w, "height": 860})
        assert page.evaluate(
            "document.documentElement.scrollWidth<=innerWidth && document.querySelector('#dns-info').scrollWidth<=document.querySelector('#dns-info').clientWidth"
        )
        if w == 390:
            page.screenshot(path=out / "proxy-details.png")
    page.keyboard.press("Escape")
    page.evaluate("document.activeElement.blur()")
    page.screenshot(path=out / "proxy-desktop.png")
    page.set_viewport_size({"width": 390, "height": 840})
    page.screenshot(path=out / "proxy-mobile.png")
    data = page.request.get(site + "dns.json").json()
    assert set(data["hosts"]) == set(
        page.locator("article").evaluate_all("a=>a.map(e=>e.dataset.host)")
    )
    if "--negative-http" in sys.argv:
        assert not page.request.get(site + "dns.json?name=example.org").ok
        assert page.request.post(site + "dns.json").status == 405
    assert page.request.get(site + "dns.json").headers["cache-control"] == "no-store"
    issues = ["nxdomain", "nodata", "different", "mixed", "disagree", "unknown", "partial"][:len(data["hosts"])]
    for idx, key in enumerate(issues):
        item = list(data["hosts"].values())[idx]
        item["status"] = key
        item["resolved"] = True if key in ("different", "mixed") else None
    page.route("**/dns.json*", lambda route: route.fulfill(json=data))
    page.locator("#refresh-dns").click()
    page.wait_for_selector('[data-dns="nxdomain"]')
    page.locator("#only-issues").check()
    assert page.locator("article:visible").count() == len(issues)
    page.locator("#q").fill("https://" + next(iter(data["hosts"])) + "/")
    assert page.locator("article:visible").count() == 1
    page.locator("#q").fill("invalid.example.invalid")
    page.locator("#reset").click()
    assert page.locator("article:visible").count() == len(exp.SITES)
    assert not page.locator("#only-issues").is_checked()
    data["checked_at"] -= 600
    page.locator("#refresh-dns").click()
    page.wait_for_selector("article[data-dns=unavailable]")
    assert "期限切れ" in page.locator("#dns-total").inner_text()
    page.unroute("**/dns.json*")
    page.route("**/dns.json*", lambda r: r.fulfill(status=503, body=""))
    page.locator("#refresh-dns").click()
    page.locator("#dns-total").filter(has_text="取得できません").wait_for()
    assert page.locator("article[data-dns=match]").count() == 0
    assert page.locator("li:visible").count() == exp.counts["targets"]
    assert not errors, errors
    print(
        "PASS DNS details, 12 widths, simulated negatives, resolver errors and disagreement, stale data, filters, service failure"
    )
    browser.close()
