"""Check live responsive layouts, navigation, filters, copy, and fallback states."""

import sys
from pathlib import Path
import expected as exp
from playwright.sync_api import expect, sync_playwright

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import build  # noqa: E402

site = exp.SITE
directory = site + "proxies/"
out = exp.OUT
exe = exp.BROWSER
sizes = (
    320,
    330,
    350,
    351,
    360,
    375,
    380,
    381,
    390,
    430,
    480,
    520,
    640,
    670,
    671,
    725,
    740,
    741,
    760,
    785,
    786,
    800,
    850,
    925,
    926,
    960,
    990,
    991,
    1024,
    1100,
    1120,
    1121,
    1200,
    1280,
    1440,
)


def fit(page, what):
    for w in sizes:
        page.set_viewport_size({"width": w, "height": 845})
        result = page.evaluate(
            """what=>{
          const box = e=>e.getBoundingClientRect();
          const bad = [...document.querySelectorAll(what)].filter(e=>{
            const r=box(e);
            return r.width>0 && (r.left < -1 || r.right > innerWidth+1 ||
              (e.tagName!=='INPUT' && e.scrollWidth-e.clientWidth > 2 && e.clientWidth>0));
          });
          return [document.documentElement.scrollWidth, bad.map(e=>e.className+' '+e.tagName).slice(0,3)];
        }""",
            what,
        )
        assert result[0] <= w and not result[1], (w, result)
    page.set_viewport_size({"width": 1280, "height": 920})


def run(browser):
    errors = []
    page = browser.new_page(viewport={"width": 1280, "height": 920}, locale="ja-JP")
    page.set_default_timeout(10000)
    page.context.grant_permissions(
        ["clipboard-read", "clipboard-write"], origin=site.rstrip("/")
    )
    page.on("pageerror", lambda error: errors.append(str(error)[:200]))
    page.on(
        "console", lambda m: errors.append(m.text[:150]) if m.type == "error" else None
    )
    response = page.goto(site, wait_until="networkidle", timeout=50000)
    assert response.ok
    link = build.settings.SITE.get("header_link")
    if link:
        expect(page.locator(".related")).to_have_attribute("href", link["url"])
    else:
        expect(page.locator(".related")).to_have_count(0)
    page.wait_for_selector('#overview[data-ready="yes"]')
    page.locator('nav a[href="/proxies/"]').click()
    page.wait_for_url(directory)
    page.wait_for_selector("#storage:not(:empty)")
    page.wait_for_function("Array.from(document.querySelectorAll('img[data-preview]')).every(i=>i.naturalWidth)")
    assert page.evaluate(
        "new Set(Array.from(document.querySelectorAll('[id]'),n=>n.id)).size===document.querySelectorAll('[id]').length"
    )
    assert f"{len(exp.LANDINGS)} 枚" in page.locator("#storage").text_content()
    assert page.locator("a.thumb").count() == len(exp.LANDINGS)
    assert page.locator(".blank").count() == len(exp.SITES) - len(exp.LANDINGS)
    assert page.locator("#count").text_content() == f"{len(exp.SITES)} ホスト · {exp.counts['targets']} 転送先"
    assert not errors, errors
    fit(
        page,
        "#tools,.filters,.filters button,article,article h2,li,.name,code,.copy,.bar,#count,.labels",
    )
    print("PASS dashboard navigation and layout at", len(sizes), "widths")
    page.locator("img[loading=lazy]").evaluate_all(
        "images=>images.forEach(i=>i.loading='eager')"
    )
    for image in page.locator(".thumb img").all():
        expect(image).to_have_js_property("naturalWidth", 640)
        expect(image).to_have_js_property("naturalHeight", 360)
    for category, n in [*exp.counts["kinds"].items(), ("", exp.counts["targets"])]:
        page.locator(f'button[data-filter="{category}"]').click()
        assert page.locator("li:visible").count() == n
    q = page.locator("#q")
    assert page.locator("article .discovered").count() == len(exp.directory.additions)
    for label, rows in exp.directory.additions.items():
        q.fill(label)
        item = page.locator(f'article[data-host="{label + build.DOMAIN}"]')
        assert item.is_visible() and item.locator(".discovered").is_visible()
        assert item.get_attribute("id") == "host-" + label
        address = "https://" + label + build.DOMAIN
        assert item.locator("h2 a").get_attribute("href") == address + "/"
        item.locator(".copy").first.click()
        expect(item.locator(".copy").first).to_have_class("copy done")
        assert page.evaluate("navigator.clipboard.readText()") == address + rows[0][-1]
        item.locator(".thumb").click()
        assert page.locator("#open").get_attribute("href") == address + "/"
        page.locator("#close").click()
    q.fill("")
    matched = next(iter(exp.SITES))
    address = "https://" + matched + build.DOMAIN
    q.fill("".join(chr(ord(c) + 0xfee0) for c in address) + "/")
    expect(page.locator("article:visible")).to_have_count(1)
    page.locator(".copy:visible").first.click()
    assert page.evaluate("navigator.clipboard.readText()") == address + exp.SITES[matched][0][-1].removesuffix("*")
    for label, rows in exp.SITES.items():
        for i, row in enumerate(rows):
            if row[-1].endswith("*"):
                q.fill("")
                page.locator("#host-" + label + " .copy").nth(i).click()
                assert page.evaluate("navigator.clipboard.readText()") == (
                    "https://" + label + build.DOMAIN + row[-1][:-1])
    q.fill("no such host in directory")
    assert page.locator("#empty").is_visible()
    page.locator("#reset").click()
    assert page.locator("article:visible").count() == len(exp.SITES) and q.input_value() == ""
    print(
        "PASS filters, Japanese full-width letters, search, reset, clipboard and prefix handling"
    )
    for host, entries in exp.SITES.items():
        item = page.locator(f'article[data-host="{host + build.DOMAIN}"]')
        assert item.locator("li").count() == len(entries)
        assert item.locator("h2 a").count() == int(host in exp.LANDINGS)
        assert item.locator(".thumb").count() == int(host in exp.LANDINGS)
    gallery = sorted(exp.LANDINGS)
    head = page.locator("#preview-title")
    if gallery:
        first = page.locator("a.thumb:visible").first
        first.click()
        page.wait_for_selector("#viewer[open]")
        assert head.inner_text() == gallery[0] + build.DOMAIN
        assert "UTC" in page.locator("#taken").inner_text()
        expect(page.locator("#large")).to_have_js_property("naturalWidth", 640)
        page.screenshot(path=out / "dialog.png")
        if len(gallery) > 1:
            page.keyboard.press("ArrowLeft")
            assert head.inner_text() == gallery[-1] + build.DOMAIN
            page.locator("#next").click()
            assert head.inner_text() == gallery[0] + build.DOMAIN
            page.keyboard.press("ArrowRight")
            assert head.inner_text() == gallery[1] + build.DOMAIN
            page.locator("#prev").click()
        page.keyboard.press("Escape")
        assert first.evaluate("n=>document.activeElement===n")
        api_hosts = [name for name in gallery if any(row[1] == "API" for row in exp.SITES[name])]
        if api_hosts:
            page.locator('button[data-filter="API"]').click()
            page.locator("a.thumb:visible").first.click()
            page.set_viewport_size({"width": 320, "height": 680})
            assert page.locator("#viewer").evaluate("e=>e.scrollWidth <= e.clientWidth")
            if len(api_hosts) > 1:
                page.locator("#next").click()
                assert head.inner_text() == api_hosts[1] + build.DOMAIN
                expect(page.locator("#open")).to_have_attribute("href", "https://" + api_hosts[1] + build.DOMAIN + "/")
            page.locator("#close").click()
            page.locator('button[data-filter=""]').click()
        q.fill("https://" + gallery[0] + build.DOMAIN + "/")
        first.click()
        assert page.locator("#pager").is_hidden()
        page.locator("#close").click()
        q.fill("")
    print("PASS labels, keyboard and filtered gallery", len(gallery))
    for w in (320, 390, 960, 1280):
        page.set_viewport_size({"width": w, "height": 850})
        page.screenshot(path=out / f"directory-{w}.png")
    assert not errors, errors
    page.close()
    bare = browser.new_page(java_script_enabled=False)
    bare.goto(directory)
    assert bare.locator("li:visible").count() == exp.counts["targets"] and bare.locator("#tools").is_hidden()
    bare.close()
    sample = browser.new_page(service_workers="block")
    sample.route("**/previews.json", lambda r: r.abort())
    if build.LANDINGS:
        fixed = sorted(build.LANDINGS)[0]
        sample.route(f"**/previews/{fixed}.webp", lambda r: r.abort())
    sample.goto(directory, wait_until="networkidle")
    if build.LANDINGS:
        sample.locator("#host-" + fixed).scroll_into_view_if_needed()
    expect(sample.locator(".unavailable")).to_have_count(int(bool(build.LANDINGS)) + len(exp.directory.pages))
    assert "取得できません" in sample.locator("#preview-note").inner_text()
    assert sample.locator("li:visible").count() == exp.counts["targets"]
    sample.close()
    print("PASS JavaScript disabled and unavailable image service")


with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=str(exe) if exe else None)
    try:
        run(browser)
    finally:
        browser.close()
