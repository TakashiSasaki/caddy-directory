"""Check the Fail2ban page, responsive navigation, and synthetic failure modes."""

import copy
import mimetypes
import expected as exp
from email.utils import formatdate
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
OUT = Path.home() / ".local/state/caddy-directory/checks/fail2ban"
OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
BASE = exp.SITE.rstrip("/")
API = "/status.json?view=fail2ban"
STAGED = "--stage" in sys.argv
PREFIX = "staged-" if STAGED else "live-"
EXE = exp.BROWSER
WIDTHS = [320, 340, 355, 356, 370, 371, 375, 390, 400, 401, 430, 445, 446, 512, 580,
          581, 640, 740, 741, 768, 880, 881, 920, 950, 951, 960, 1024, 1130, 1131, 1280, 1440]


def widths(page):
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 830})
        over = page.evaluate("""() => [...document.querySelectorAll(
        'html,body,header,.bar,nav,.title-line,.panel,.state,.footer,table,th,td,dd,.proportion,progress'
        )].filter(e=>e.offsetWidth && (e.scrollWidth>e.clientWidth+1 || e.getBoundingClientRect().right > innerWidth+1))
        .map(e=>[e.tagName,e.className,e.scrollWidth,e.clientWidth])""")
        assert not over, (width, over)
        if width in (320, 390, 768, 1280):
            page.screenshot(path=OUT / f"{PREFIX}{width}.png", full_page=True)
    print("PASS layout and navigation", len(WIDTHS), "widths")


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=EXE, headless=True)
    context = browser.new_context(service_workers="block", locale="ja-JP")
    page = context.new_page()
    page.set_default_timeout(8500)
    errors = []
    page.on("pageerror", lambda e: errors.append(type(e).__name__))
    live = json.load(urlopen(BASE + API, timeout=12))
    assert set(live["summary"]["jails"].keys()) == set(exp.JAILS)
    cases = {}
    requests = []

    def serve(route):
        url = urlsplit(route.request.url)
        assert url.netloc == exp.HOST
        if url.path == "/status.json":
            requests.append(route.request.url)
            assert route.request.url == BASE + API
            if cases or STAGED:
                if cases.get("network"):
                    return route.abort()
                if cases.get("html"):
                    return route.fulfill(status=503, content_type="text/html", body="PRIVATE")
                body = copy.deepcopy(cases.get("reply", live))
                body["checked_at"] = int(time.time()) - cases.get("age", 0)
                return route.fulfill(json=body, headers={"date":formatdate(usegmt=True)})
        elif STAGED:
            file = url.path.lstrip("/") + ("index.html" if url.path.endswith("/") else "")
            return route.fulfill(body=exp.ASSETS[file], content_type=mimetypes.guess_type(file)[0])
        return route.continue_()

    page.route("**/*", serve)
    page.goto(BASE + "/fail2ban/")
    expect(page.locator("#verdict")).to_have_text("稼働中")
    assert page.locator("nav a[aria-current]").get_attribute("href") == "/fail2ban/"
    assert len(requests) == 1
    assert page.locator("#jail-list th").count() == len(exp.JAILS)
    assert page.locator("#unique").inner_text() == f'{live["summary"]["unique"]:,}'
    assert page.locator("#active").inner_text() == "4"
    assert page.locator("#warning").is_hidden()
    widths(page)
    page.emulate_media(color_scheme="dark")
    page.screenshot(path=OUT / f"{PREFIX}dark.png", full_page=True)
    page.emulate_media(color_scheme="light")

    def refresh(**options):
        cases.clear()
        cases.update(options)
        with page.expect_request(BASE + API):
            page.locator("#refresh-status").click()
        expect(page.locator("#refresh-status")).to_be_enabled()

    sample = copy.deepcopy(live)
    s = sample["summary"]
    s["jails"] = dict.fromkeys(["demo-auth","demo-login","demo-web","demo-http"], 0)
    s.update(unique=0, other_jails=0, other_bans=0)
    refresh(reply=sample)
    expect(page.locator("#unique")).to_have_text("0")
    expect(page.locator("#occupied")).to_have_text("0")
    expect(page.locator("#verdict")).to_have_text("稼働中")
    assert "NaN" not in page.inner_text("body")
    s["jails"].update({"demo-web": 3, "demo-auth": 2, "demo-login": None})
    s["unique"] = 4
    refresh(reply=sample)
    expect(page.locator("#verdict")).to_have_text("要確認")
    expect(page.locator("#unique")).to_have_text("4")
    expect(page.locator("#active")).to_have_text("3")
    expect(page.locator("#total")).to_contain_text("5")
    assert page.locator(".state.absent").count() == 1
    s["jails"] = dict.fromkeys(s["jails"])
    s["unique"] = 0
    refresh(reply=sample)
    expect(page.locator("#warning")).to_be_visible()
    expect(page.locator("#active")).to_have_text("0")
    expect(page.locator("#unique")).to_have_text("—")
    s["jails"] = dict.fromkeys(s["jails"], 0)
    s.update(unique=8, other_jails=1, other_bans=8)
    refresh(reply=sample)
    expect(page.locator("#active")).to_have_text("5")
    expect(page.locator("#unique")).to_have_text("8")
    assert "その他" in page.locator("#jail-list").inner_text()
    s["jails"]["demo-web"] = "PRIVATE"
    for cause in ({"network":True}, {"reply":sample}, {"reply":{"version":1,"summary":None}},
                  {"html":True}, {"age":120}):
        refresh(**cause)
        expect(page.locator("#verdict")).to_have_text("確認できません")
        expect(page.locator("#unique")).to_have_text("—")
        assert page.locator("#jail-list th").count() == 0 and "PRIVATE" not in page.inner_text("body")
    refresh(reply=live)
    expect(page.locator("#verdict")).to_have_text("稼働中")
    context.set_offline(True)
    expect(page.locator("#verdict")).to_have_text("オフライン")
    expect(page.locator("#unique")).to_have_text("—")
    context.set_offline(False)
    expect(page.locator("#verdict")).to_have_text("稼働中")
    assert not errors, errors
    print("PASS zero bans, overlapping bans, missing/empty jails, grouped additions, invalid snapshots, stale responses, offline and recovery")
    browser.close()
