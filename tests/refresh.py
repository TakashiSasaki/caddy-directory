"""Observe real foreground refreshes in a temporary Chromium context."""

from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

import expected as exp
site = exp.SITE
with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=exp.BROWSER)
    ctx = b.new_context(locale="ja-JP")
    page = ctx.new_page()
    requests = []
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)[:100]))

    def fetched(r):
        path = urlsplit(r.url).path
        if path in ["/dns.json", "/status.json", "/previews.json"]:
            requests.append((path, monotonic(), r.status))

    page.on("response", fetched)
    page.goto(site, wait_until="networkidle", timeout=40000)
    page.wait_for_selector('#overview[data-ready="yes"]', timeout=20000)
    page.locator("[data-range=day]").click()
    initial = page.locator("#timestamp").inner_text()
    print("First snapshot", initial)
    page.wait_for_function(
        "previous=>document.querySelector('#timestamp').innerText!==previous && document.querySelector('#overview').dataset.ready==='yes'",
        arg=initial,
        timeout=85000,
    )
    assert page.locator("#bars button").count() == 24
    next_time = page.locator("#timestamp").inner_text()
    print("Second snapshot", next_time)
    assert not any(p == "/previews.json" for p, _, _ in requests)
    for p in ("/status.json", "/dns.json"):
        events = [t for path, t, code in requests if path == p and code == 200]
        assert len(events) == 2 and 55 < events[1] - events[0] < 80, (p, events)
        print(p, round(events[1] - events[0], 2), "seconds between responses")
    ctx.set_offline(True)
    expect(page.locator("#verdict")).to_have_text("オフライン")
    expect(page.locator("#total")).to_have_text("—")
    ctx.set_offline(False)
    page.wait_for_selector('#overview[data-ready="yes"]', timeout=25000)
    assert page.locator("#bars button").count() == 24
    assert not errors, errors
    print(
        "PASS automatic refresh, selected period retained, no preview requests, reconnect"
    )
    b.close()
