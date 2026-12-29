"""Exercise the public dashboard and a staging copy without making probe requests to applications."""

import copy
import mimetypes
import json
import sys
import time
from pathlib import Path
import expected as exp
from urllib.parse import urlsplit
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
out = exp.OUT / "overview"
sys.path[:0] = [str(ROOT / "status"), str(ROOT)]
import build  # noqa: E402
import status  # noqa: E402

site = exp.SITE
staged = "--stage" in sys.argv
prefix = "trial-" if staged else ""
sizes = [
    320,
    340,
    375,
    376,
    390,
    405,
    445,
    511,
    560,
    561,
    670,
    740,
    741,
    770,
    771,
    801,
    890,
    891,
    960,
    1010,
    1011,
    1024,
    1090,
    1091,
    1160,
    1280,
    1440,
]
if staged:
    import dns_status
    status.ROOT = Path(build.settings.SYSTEM["log_dir"])
    data = status.Snapshot(exp.scope, catalog=exp.catalog).read()
    dns = dns_status.Snapshot(exp.configure.private(exp.configure.BASE/"reference.json"),
                              out/"trial.json", additions=lambda: exp.directory.pages).read()
else:
    dns = json.load(urlopen(site + "dns.json", timeout=20))
    data = json.load(urlopen(site + "status.json", timeout=20))
assert data["upstreams"] == exp.upstreams
assert data["https"]["ok"] and data["redirect"]["ok"]
assert data["certificates"]["expected"] == len(exp.SITES)
assert data["traffic"]["hour"]["logs_complete"] > 0


def fit(page):
    for width in sizes:
        page.set_viewport_size({"width": width, "height": 900})
        result = page.evaluate("""()=>{
          const elements=document.querySelectorAll('body,header,.bar,.title-line,.heading,.number,.tile,.panel,.measures strong,.checks dd,.checks dt,nav,#codes tr,.periods,.totals,.summary,.kinds,.notes,#timestamp,.readout');
          return [document.documentElement.scrollWidth, [...elements].filter(e=>{
           const r=e.getBoundingClientRect();
           return e.clientWidth>0 && (r.left<-.5 || r.right>innerWidth+1 || e.scrollWidth-e.clientWidth>2)
          }).map(e=>[e.tagName,e.id,e.className,e.scrollWidth-e.clientWidth]).slice(0,5)]
        }""")
        assert result[0] <= width and not result[1], (width, result)


def run(b):
    page = b.new_page(
        locale="ja-JP", service_workers="block", viewport={"width": 1280, "height": 975}
    )
    page.set_default_timeout(6500)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)[:150]))
    changes = {}

    def handle(route):
        url = urlsplit(route.request.url)
        if url.netloc != exp.HOST or route.request.method != "GET":
            return route.abort()
        if url.path in changes:
            val = changes[url.path]
            return (
                route.fulfill(status=503, body="")
                if val is None
                else route.fulfill(json=val)
            )
        if not staged:
            return route.continue_()
        if url.path == "/status.json":
            return route.fulfill(json=data)
        if url.path == "/dns.json":
            return route.fulfill(json=dns)
        if url.path == "/proxies/":
            return route.fulfill(content_type="text/html; charset=utf-8", body=exp.directory.html())
        path = url.path.lstrip("/")
        if url.path.endswith("/"):
            path += "index.html"
        if path not in exp.ASSETS:
            return route.fulfill(status=404, body="")
        return route.fulfill(body=exp.ASSETS[path], content_type=mimetypes.guess_type(path)[0])

    page.route("**/*", handle)
    page.goto(site, wait_until="networkidle", timeout=35000)
    if errors:
        raise RuntimeError(errors)
    page.wait_for_selector('#overview[data-ready="yes"]')
    expect(page.locator("#host-total")).to_have_text(str(len(exp.SITES)))
    expect(page.locator("#target-total")).to_have_text(str(exp.counts["targets"]))
    expect(page.locator("#automatic")).to_contain_text(str(exp.counts["automatic"]))
    if not exp.upstreams["matches"]:
        expect(page.locator("#catalog-status")).to_contain_text("差異")
        expect(page.locator("#verdict")).to_have_text("要確認")
    elif exp.counts.get("configuration_matches"):
        expect(page.locator("#catalog-status")).to_contain_text("保存設定と稼働設定が一致")
        expect(page.locator("#catalog-status")).to_contain_text(str(exp.upstreams["count"]) + " 接続先")
    assert page.locator("article,#q,#dns-panel").count() == 0
    assert page.locator("#bars button").count() == 12
    assert page.locator("nav a[aria-current]").get_attribute("href") == "/"
    assert page.locator(".open-proxies").get_attribute("href") == "/proxies/"
    assert page.evaluate(
        "new Set(Array.from(document.querySelectorAll('[id]'),n=>n.id)).size===document.querySelectorAll('[id]').length"
    )
    print(
        "Normal dashboard",
        page.locator("#verdict").inner_text(),
        page.locator("#total").inner_text(),
        page.locator("#catalog-status").inner_text(),
    )
    page.screenshot(path=out / (prefix + "desktop.png"), full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    page.screenshot(path=out / (prefix + "mobile.png"), full_page=True)
    fit(page)
    page.locator("[data-range=day]").click()
    assert page.locator("#bars button").count() == 24
    expect(page.locator("#coverage")).to_contain_text("1時間ごと")
    page.locator("#bars button").nth(8).click()
    page.keyboard.press("ArrowLeft")
    assert page.locator("#bars button").nth(7).get_attribute("aria-pressed") == "true"
    page.keyboard.press("End")
    assert page.locator("#bars button").last.get_attribute("aria-pressed") == "true"
    page.mouse.move(2, 2)
    page.emulate_media(color_scheme="dark")
    page.set_viewport_size({"width": 1280, "height": 950})
    page.screenshot(path=out / (prefix + "day.png"), full_page=True)
    fit(page)
    page.emulate_media(color_scheme="light")
    print("PASS", len(sizes), "widths in both periods, chart, keyboard and dark mode")

    def refresh():
        page.locator("#refresh-status").click()
        expect(page.locator("#refresh-status")).to_have_attribute("aria-busy", "false")

    def altered():
        sample = copy.deepcopy(data)
        sample["checked_at"] = int(time.time())
        for key in ("hour", "day"):
            w = sample["traffic"][key]
            w["until"] = sample["checked_at"] // 60 * 60
            w["from"] = w["until"] - w["seconds"] * len(w["buckets"])
        sample["certificates"]["checked_at"] = sample["checked_at"]
        changes["/status.json"] = sample
        return sample

    if exp.counts.get("logs_excluded"):
        count = exp.counts["logs_excluded"]
        expect(page.locator("#coverage")).to_contain_text(f"記録対象外 {count} ホスト")
        simulated = altered()
        missing = simulated["directory"].pop("logs_excluded")
        refresh()
        expect(page.locator("#warning")).to_contain_text("一部のホストのログ設定")
        simulated["directory"]["logs_excluded"] = missing
        refresh()
        expect(page.locator("#coverage")).to_contain_text(f"記録対象外 {count} ホスト")

    simulated = altered()
    simulated["directory"].update(configuration_matches=False, available=False)
    simulated["upstreams"] = None
    refresh()
    expect(page.locator("#verdict")).to_have_text("要確認")
    expect(page.locator("#catalog-status")).to_contain_text("保存設定と稼働設定に差異")
    simulated = altered()
    simulated["directory"].update(configuration_matches=None, available=False)
    simulated["upstreams"] = None
    refresh()
    expect(page.locator("#catalog-status")).to_contain_text("照合は未確認")

    simulated = altered()
    simulated["certificates"]["expires_first"] = int(time.time()) + 3600 * 24 * 5
    simulated["traffic"]["hour"]["buckets"][-1][3] = 2
    simulated["traffic"]["day"]["logs_complete"] = max(0, exp.counts["logs"] - 1)
    simulated["upstreams"]["matches"] = False
    refresh()
    expect(page.locator("#verdict")).to_have_text("要確認")
    expect(page.locator("#warning")).to_contain_text("14日")
    expect(page.locator("#warning")).to_contain_text("5xx")
    expect(page.locator("#coverage")).to_contain_text("一部欠測")
    assert page.locator("#bars button").count() == 24
    page.locator("[data-range=hour]").click()
    simulated = altered()
    simulated["process"] = None
    simulated["traffic"] = None
    simulated["https"] = {"code": 503, "ok": False}
    refresh()
    expect(page.locator("#verdict")).to_have_attribute("data-state", "bad")
    expect(page.locator("#memory")).to_have_text("—")
    expect(page.locator("#total")).to_have_text("—")
    simulated = altered()
    simulated["checked_at"] -= 1200
    changes["/dns.json"] = None
    refresh()
    expect(page.locator("#verdict")).to_have_text("確認不能")
    expect(page.locator("#uptime")).to_have_text("—")
    simulated = altered()
    simulated["traffic"]["hour"]["buckets"] = [[0] * 5 for _ in range(12)]
    simulated["traffic"]["hour"]["p95_ms"] = None
    refresh()
    expect(page.locator("#dns-value")).to_have_text("—")
    expect(page.locator("#error-rate")).to_have_text("—")
    expect(page.locator("#latency")).to_have_text("—")
    assert "正常" not in page.locator("#verdict").inner_text()
    issue = copy.deepcopy(dns)
    issue["checked_at"] = int(time.time())
    next(iter(issue["hosts"].values())).update(status="different", resolved=True)
    changes["/dns.json"] = issue
    refresh()
    expect(page.locator("#dns-card")).to_have_attribute("href", "/proxies/#issues")
    page.locator("#dns-card").click()
    page.wait_for_url(site + "proxies/#issues")
    expect(page.locator("#only-issues")).to_be_checked()
    expect(page.locator("article:visible")).to_have_count(1)
    changes.clear()
    page.locator('nav a[href="/"]').click()
    page.wait_for_selector('#overview[data-ready="yes"]')
    page.locator(".open-proxies").click()
    page.wait_for_url(site + "proxies/")
    page.wait_for_selector("#dns-panel[data-ready=yes]")
    assert page.locator("article:visible").count() == len(exp.SITES)
    assert not errors, errors
    print(
        "PASS partial logs, certificate expiry, 5xx, setting drift, unavailable metrics, stale data, zero totals, DNS issue link and navigation"
    )
    page.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=exp.BROWSER)
    try:
        run(browser)
    finally:
        browser.close()
