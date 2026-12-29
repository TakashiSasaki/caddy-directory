"""Exercise installation and offline behavior in a disposable Chromium profile only."""

import json
import os
import sys
from pathlib import Path
import expected as exp
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

base = exp.SITE.rstrip("/")
exe = os.environ.get("CADDY_DIRECTORY_TEST_CHROME")
with TemporaryDirectory(prefix="caddy-pwa-") as root, sync_playwright() as pw:
    env = {"HOME": root, "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
    for key in [
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_RUNTIME_DIR",
        "XDG_STATE_HOME",
    ]:
        value = Path(root) / key
        value.mkdir(mode=0o700)
        env[key] = str(value)
    for key in ("DISPLAY", "XAUTHORITY"):
        if key in os.environ:
            env[key] = os.environ[key]
    ctx = pw.chromium.launch_persistent_context(
        user_data_dir=Path(root) / "profile",
        executable_path=exe or pw.chromium.executable_path,
        headless="DISPLAY" not in env,
        env=env,
        locale="ja-JP",
        args=[
            "--no-default-browser-check",
            "--no-first-run",
            "--disable-background-networking",
        ],
        no_viewport=True,
    )
    page = ctx.pages[0]
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)[:120]))
    page.on(
        "console",
        lambda e: errs.append(e.text[:120])
        if e.type == "error" and "Failed to load resource" not in e.text
        else None,
    )
    cdp = ctx.new_cdp_session(page)
    cdp.send("Page.enable")
    page.goto(base + "/", wait_until="networkidle", timeout=50000)
    assert page.evaluate(
        "async()=>{await navigator.serviceWorker.ready;return !!navigator.serviceWorker.controller}"
    )
    page.wait_for_selector('#overview[data-ready="yes"]', timeout=20000)
    assert page.locator("#bars button").count() == 12
    print(
        "Checked",
        page.locator("#verdict").inner_text(),
        page.locator("#dns-match").inner_text(),
    )
    manifest = cdp.send("Page.getAppManifest")
    print("Manifest", manifest["url"], manifest["errors"])
    assert not manifest["errors"]
    assert manifest["url"] == base + "/manifest.webmanifest"
    assert json.loads(manifest["data"])["start_url"] == "/"
    checks = cdp.send("Page.getInstallabilityErrors")["installabilityErrors"]
    print("Installability", checks)
    assert not checks, checks
    icon = cdp.send("Page.getManifestIcons")["primaryIcon"]
    assert len(icon) > 100
    print(
        "Browser icon selected",
        len(icon),
        "native control",
        page.locator("#install").get_attribute("data-mode"),
    )
    images = page.evaluate("""async ()=>{
      const mf=await fetch("/manifest.webmanifest").then(r=>r.json());
      const icons=[...mf.icons.map(i=>i.src),"/favicon.svg","/favicon.ico","/icons/favicon-32.png","/icons/apple-touch-icon.png"];
      return await Promise.all(icons.map(async src=>{const im=new Image();im.src=src;await im.decode();return [src,im.naturalWidth,im.naturalHeight]}))
    }""")
    print("Icons", images)
    assert all(x[1] > 0 and x[2] > 0 for x in images)
    mask = page.evaluate("""async ()=>{
        const icon=new Image();
        icon.src="/icons/maskable-512.png";
        await icon.decode();
        const canvas=document.createElement("canvas");
        const w=icon.naturalWidth;
        canvas.width=w;canvas.height=w;
        const ctx=canvas.getContext("2d");
        ctx.drawImage(icon,0,0);
        const a=ctx.getImageData(0,0,w,w).data;
        let maxRadius=0,transparent=0;
        for(let i=0;i<w*w;i++){
          if(a[i*4+3]!==255)transparent++;
          if(a[i*4]===a[0] && a[i*4+1]===a[1] && a[i*4+2]===a[2])continue;
          maxRadius=Math.max(maxRadius,Math.hypot(i%w+0.5-w/2,Math.floor(i/w)+0.5-w/2)/w);
        }
        return {maxRadius,transparent}
    }""")
    print("Maskable icon", mask)
    assert mask["transparent"] == 0 and 0.2 < mask["maxRadius"] < 0.4
    cache = page.evaluate("""async()=>{const paths=[]; for (const k of await caches.keys()){
        for(const req of await (await caches.open(k)).keys()) paths.push(new URL(req.url).pathname);
        }return paths.sort()}""")
    assert "/" in cache and "/directory.js" in cache and "/dns.js" in cache
    assert "/proxies/" in cache and "/overview.js" in cache and "/overview.css" in cache
    assert not any(
        p.startswith(("/dns.json", "/status.json", "/previews")) for p in cache
    )
    fields = set(cache)
    assert {"/fail2ban/", "/fail2ban.js", "/fail2ban.css"} <= fields
    assert len(fields) == 20, cache
    print(
        "PASS offline shell",
        len(fields),
        "assets; zero status, DNS or thumbnail cache entries",
    )
    page.locator('nav a[href="/proxies/"]').click()
    page.wait_for_selector('#dns-panel[data-ready="yes"]', timeout=20000)
    page.locator(".dns-badge").first.click()
    expect(page.locator("#dns-rows tr")).to_have_count(2)
    expect(page.locator("#dns-info")).to_be_visible()
    page.keyboard.press("Escape")
    page.locator("#refresh-dns").click()
    page.wait_for_selector('#refresh-dns[aria-busy="false"]')
    page.locator("#only-issues").check()
    assert page.locator('article[data-dns="match"]:visible').count() == 0
    page.locator("#only-issues").uncheck()
    page.locator('nav a[href="/"]').click()
    page.wait_for_selector('#overview[data-ready="yes"]', timeout=20000)
    ctx.set_offline(True)
    page.reload(wait_until="domcontentloaded")
    expect(page.locator("#verdict")).to_have_text("オフライン")
    expect(page.locator("#uptime")).to_have_text("—")
    expect(page.locator("#memory")).to_have_text("—")
    page.locator('nav a[href="/fail2ban/"]').click()
    expect(page.locator("#verdict")).to_have_text("オフライン")
    expect(page.locator("#unique")).to_have_text("—")
    assert page.locator("#jail-list th").count() == 0
    page.locator('nav a[href="/proxies/"]').click()
    page.wait_for_url(base + "/proxies/")
    print("PASS offline overview clears metrics and connects to the cached directory")
    expect(page.locator("#dns-total")).to_have_text("オフライン")
    assert page.locator("article[data-dns=match]").count() == 0
    assert page.locator("li:visible").count() == exp.counts["targets"]
    label = next(iter(exp.SITES))
    page.locator("#q").fill("https://" + label + exp.build.DOMAIN + "/")
    assert page.locator("article:visible").count() == 1
    assert page.locator("button.copy:visible").count() == len(exp.SITES[label])
    reports_offline = not page.evaluate("navigator.onLine")
    ctx.set_offline(False)
    if not reports_offline:
        page.locator("#refresh-dns").click()
    page.wait_for_selector('#dns-panel[data-ready="yes"]', timeout=20000)
    assert page.locator("article[data-dns=match]").count() == len(exp.SITES)
    print("PASS per-host DNS data, issue filter, disconnected search, online recovery")
    page.goto(base + "/install.html", wait_until="networkidle")
    assert page.url == base + "/#install"
    if not page.locator("#install-help").is_visible():
        page.reload(wait_until="networkidle")
    assert page.locator("#install-help").is_visible()
    page.locator("#install-help button").click()
    assert not page.locator("#install-help").is_visible()
    assert not [e for e in errs if "net::ERR_INTERNET_DISCONNECTED" not in e], errs
    print("PASS offline, recovery, install guide")
    if "--exercise-install" in sys.argv:
        browser_cdp = cdp
        key = {"manifestId": base + "/"}
        installed = False
        try:
            browser_cdp.send("PWA.install", key)
            installed = True
            print("Installed in disposable profile")
            browser_cdp.send(
                "PWA.changeAppUserSettings", {**key, "displayMode": "standalone"}
            )
            with ctx.expect_page(timeout=8000) as launched:
                target = browser_cdp.send("PWA.launch", key)
            print("App target", bool(target.get("targetId")))
            app = launched.value
            if app:
                app.wait_for_selector('#overview[data-ready="yes"]', timeout=20000)
                app.wait_for_load_state("networkidle", timeout=45000)
                print(
                    "app location",
                    app.url,
                    "display mode",
                    app.evaluate(
                        '[ "standalone","browser","fullscreen","minimal-ui" ].filter(x=>matchMedia("(display-mode: "+x+")").matches)'
                    ),
                )
                print(
                    "Standalone",
                    app.evaluate('matchMedia("(display-mode: standalone)").matches'),
                    "install hidden",
                    app.locator("#install").is_hidden(),
                )
                assert app.evaluate('matchMedia("(display-mode: standalone)").matches')
                assert app.locator("#install").is_hidden()
                expect(app.locator("#installed")).to_have_text("✓ インストール済み")
                assert app.locator("#installed").is_visible()
                expect(page.locator("#installed")).to_be_visible()
                assert page.locator("#install").is_hidden()
                other = ctx.new_page()
                other.goto(base + "/proxies/")
                expect(other.locator("#installed")).to_be_visible()
                assert other.locator("#install").is_hidden()
                other.close()
                print("PASS installation visible in both existing and new tabs alongside the active app")
                app.close()
        finally:
            if installed:
                browser_cdp.send("PWA.uninstall", key)
                print("Removed from disposable profile")
    ctx.close()
