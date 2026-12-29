"""Render the original reviewed catalog and the current verified additions."""

import argparse
import hashlib
import http.client
import sys
import json
from collections import Counter, defaultdict
from fnmatch import fnmatchcase
from html import escape
from pathlib import Path
from string import Template

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import settings

WEB = HERE / "web"
ASSETS = HERE / "assets"
CHECKS = Path.home() / ".local/state/caddy-directory/checks"
DOMAIN = settings.DOMAIN
DIRECTORY_HOST = settings.DIRECTORY + DOMAIN
SITES = {
    name: [(row["id"], row["kind"], row["name"], row["path"]) for row in spec["services"]]
    for name, spec in settings.SITE["sites"].items()
}
PROBE_TARGET = settings.SITE.get("probe", {}).get("id")
PROBE_PATHS = settings.SITE.get("probe", {}).get("paths", {})
NAMED_ROUTES = settings.SITE.get("named_routes", {})
LANDINGS = set(settings.PREVIEWS)
TARGET_IDS = {t for rows in SITES.values() for t, *_ in rows}
if PROBE_TARGET:
    TARGET_IDS.add(PROBE_TARGET)


def read_config():
    settings.require_live()
    # One fixed loopback request, no proxy, redirects, remote input or logging.
    c = http.client.HTTPConnection("127.0.0.1", 2019, timeout=1.5)
    try:
        c.request("GET", "/config/", headers={"Accept-Encoding": "identity"})
        r = c.getresponse()
        payload = r.read(4_194_305)
        if r.status != 200 or len(payload) > 4_194_304:
            raise ValueError("Caddy configuration unavailable")
        return json.loads(payload)
    finally:
        c.close()


def inventory(config, pins=None, *, complete=False):
    """Collect static upstream dials, including non-public routes in complete mode."""
    if complete and pins is not None:
        raise ValueError("Choose one inventory source")
    aliases = {v: k for k, v in (pins or {}).items()}
    found = defaultdict(set)

    servers = config["apps"]["http"]["servers"]

    def visit(obj, hosts=(), paths=(), *, tls_policy=False):
        if isinstance(obj, list):
            for item in obj:
                visit(item, hosts, paths, tls_policy=tls_policy)
        elif isinstance(obj, dict):
            match = obj.get("match", [])
            # Request matchers are arrays. An explicit certificate also
            # produces a TLS SNI matcher, which never supplies a route host.
            if isinstance(match, dict):
                sni = (tls_policy and set(match) == {"sni"} and isinstance(match["sni"], list)
                       and match["sni"] and all(settings.hostname(h) for h in match["sni"]))
                if not sni and set(match) != {"status_code"}:
                    raise ValueError("Review the response matcher")
                match = []
            if complete and match:
                # The match sets are alternatives. Anonymous and wildcard sites
                # count towards the private inventory, not the public catalog.
                hosts = tuple(dict.fromkeys(h for m in match for h in m.get("host", hosts)))
            for matcher in match:
                if not complete:
                    hosts = tuple(matcher.get("host", hosts))
                paths += tuple(matcher.get("path", []))
                # Some deployments match MCP endpoints with a CEL expression.
                if "/mcp" in str(matcher.get("expression", "")):
                    paths += ("/mcp",)
            if obj.get("handler") == "reverse_proxy":
                if (
                    (not complete and len(hosts) != 1)
                    or not obj.get("upstreams")
                    or "dynamic_upstreams" in obj
                ):
                    raise ValueError(
                        "Review the new proxy configuration before publishing"
                    )
                for upstream in obj["upstreams"]:
                    target = upstream["dial"]
                    if (not isinstance(target, str) or not 0 < len(target) <= 512
                            or not target.isprintable() or "{" in target or "}" in target):
                        raise ValueError("Static dial address required")
                    ref = aliases.get(target, ("unreviewed", target)) if pins else target
                    for host in hosts or (None,):
                        found[(host, ref)].update(paths or ("/",))
            for key, item in obj.items():
                if key == "named_routes":
                    # A named route may reuse an already reviewed service.
                    # Do not classify it as another public host.
                    for name, node in item.items():
                        if not complete and name not in NAMED_ROUTES:
                            raise ValueError("Review the named routes")
                        visit(node, (("named", name),), ())
                else:
                    policy = key == "tls_connection_policies" and any(obj is s for s in servers.values())
                    visit(item, hosts, paths, tls_policy=policy)

    visit(servers)
    if complete:
        if not found or len({target for _, target in found}) > 1024:
            raise ValueError("Invalid Caddy upstream count")
        return found
    for key in list(found):
        host, target = key
        if isinstance(host, tuple):
            registered = {label + DOMAIN for label, rows in SITES.items() for row in rows if row[0] == target}
            if target != NAMED_ROUTES[host[1]] or not any((h, target) in found for h in registered):
                raise ValueError("Review the shared backend")
            del found[key]
    return found


def upstream_count():
    return len(TARGET_IDS)


def verify(config, pins=None, extra=()):
    actual = inventory(config, pins)
    for host, target in extra:
        if not actual.pop((host, ("unreviewed", target)), None):
            raise ValueError("Missing discovered route")
    for label, path in PROBE_PATHS.items():
        if label not in SITES or actual.pop((label + DOMAIN, PROBE_TARGET), None) != {path}:
            raise ValueError(f"Review the shared uptime route for {label}")
    expected = {
        (label + DOMAIN, target): path
        for label, entries in SITES.items()
        for target, _, _, path in entries
    }
    if len(expected) != sum(map(len, SITES.values())) or not LANDINGS <= SITES.keys():
        raise ValueError("Invalid catalog")
    if expected.keys() != actual.keys():
        raise ValueError(
            f"Review targets before rebuilding ({len(actual.keys() - expected.keys())} new, "
            f"{len(expected.keys() - actual.keys())} missing)."
        )
    for key, path in expected.items():
        if not any(fnmatchcase(path, pattern) for pattern in actual[key]):
            raise ValueError(
                f"Review the representative path for {key[0]} before rebuilding"
            )


def icon(name):
    return f'<svg aria-hidden="true"><use href="#{name}"/></svg>'


def thumbnail(label, landings):
    if label in landings:
        if not settings.PREVIEWS_ENABLED:
            return f'<span class="blank">{icon("protocol")}画像なし</span>'
        src = "src" if label in LANDINGS else "data-preview"
        return (
            f'<a class="thumb" href="/previews/{label}.webp" '
            f'aria-label="{label} の画面を拡大">'
            f'<img width="640" height="360" {src}="/previews/{label}.webp" '
            f'loading="lazy" alt="{label} の画面">{icon("zoom")}</a>'
        )
    private = label in settings.RESTRICTED
    only_mcp = all(kind == "MCP" for _, kind, _, _ in SITES[label])
    text = "接続制限" if private else ("MCP 専用" if only_mcp else "画像なし")
    symbol = "private" if private else "protocol"
    return f'<span class="blank">{icon(symbol)}{text}</span>'


def layout(page, body):
    shared = '<link rel="stylesheet" href="/overview.css">'
    pages = {
        "overview": (
            "Caddy ステータス",
            [shared, '<script src="/overview.js" defer></script>'],
        ),
        "proxies": (
            "リバースプロキシ一覧 · Caddy",
            [
                '<script src="/directory.js" defer></script>',
                '<script src="/dns.js" defer></script>',
            ],
        ),
        "fail2ban": (
            "Fail2ban の稼働状況 · Caddy",
            [
                shared,
                '<link rel="stylesheet" href="/fail2ban.css">',
                '<script src="/fail2ban.js" defer></script>',
            ],
        ),
    }
    title, assets = pages[page]
    link = settings.SITE.get("header_link")
    header_link = ""
    if link:
        header_link = (
            f'<a class="related" href="{escape(link["url"])}">{escape(link["label"])}'
            f'{icon("arrow")}</a>'
        )
    jail_link = ""
    if settings.PUBLIC_JAILS:
        jail_link = Template((HERE / "jail-link.html").read_text().strip()).substitute(
            fail2ban_active=' aria-current="page"' if page == "fail2ban" else "")
    head = Template((HERE / "shell.html").read_text()).substitute(
        directory_host=DIRECTORY_HOST,
        header_link=header_link,
        jail_link=jail_link,
        service_title="Caddy と Fail2ban " if settings.PUBLIC_JAILS else "Caddy ",
        page=page,
        title=title,
        assets="\n  ".join(assets),
        **{
            key + "_active": ' aria-current="page"' if key == page else ""
            for key in pages
        },
    )
    return head + body


def fail2ban():
    return layout("fail2ban", (HERE / "fail2ban.html").read_text())


def overview():
    history = settings.SITE.get("history_path")
    history_link = (f'<a class="history-link" href="{escape(history)}">{icon("clock")}エラー履歴'
                    f'{icon("arrow")}</a>') if history else ""
    note = ("保存した Caddyfile から読み取った HTTP 設定と稼働設定を比較し、転送先のアドレスを稼働中の接続先と照合します。"
            if settings.CADDYFILE else "登録した接続先と自動検出分を合わせて稼働中の接続先と照合します。")
    return layout("overview", Template((HERE / "overview.html").read_text()).substitute(
        history_link=history_link, inventory_note=note))


def render(checked, additions=None, available=True):
    additions = additions or {}
    landings = LANDINGS | additions.keys()
    groups, counts = [], Counter()
    for label, entries in sorted((SITES | additions).items()):
        host = label + DOMAIN
        domain = f"<b>{label}</b><span>{DOMAIN}</span>"
        if label in landings:
            domain = f'<a href="https://{host}/">{domain}{icon("arrow")}</a>'
        targets = []
        for target, kind, name, path in entries:
            counts[kind] += 1
            key = f"{host}{path.removesuffix('*')}"
            action = "URLの先頭をコピー" if path.endswith("*") else "URLをコピー"
            title = f"https://{key} の{action}"
            targets.append(
                f'<li data-kind="{kind}"><span class="badge">{kind}</span>'
                f'<span class="name">{escape(name)}</span><code>{path}</code>'
                f'<button type="button" class="copy" hidden title="{title}" aria-label="{title}">'
                f"{icon('copy')}</button></li>"
            )
        tag = '<span class="discovered">自動検出</span>' if label in additions else ""
        groups.append(
            f'<article data-host="{host}" id="host-{label}">{thumbnail(label, landings)}<div class="host"><h2>{domain}</h2>{tag}'
            '<button class="dns-badge" type="button" aria-haspopup="dialog" hidden disabled>'
            "DNS 確認中</button></div>"
            f'<ul aria-label="{host} の転送先">' + "".join(targets) + "</ul></article>"
        )
    total = sum(counts.values())
    tabs = "".join(
        f'<button type="button" data-filter="{kind}" '
        f'aria-pressed="{str(not kind).lower()}">{kind or "すべて"} <span>{num}</span></button>'
        for kind, num in [("", total), *((k, counts[k]) for k in ("MCP", "Web", "API"))]
    )
    stamp = (f'<time datetime="{checked:%Y-%m-%dT%H:%M:%SZ}">{checked:%Y-%m-%d %H:%M UTC}</time>'
             if checked else "")
    html = Template((HERE / "template.html").read_text()).substitute(
        stamp=stamp,
        preview_info=('<div id="preview-note">公開トップページの画像は各ホストの最新1枚のみ保存します。'
                      '撮影から24時間経過後の最初の閲覧時に更新します。</div>\n      <div id="storage"></div>'
                      if settings.PREVIEWS_ENABLED else ''),
        stats=f"{len(SITES) + len(additions)} ホスト · {total} 転送先",
        source=(f"自動検出 {len(additions)} ホスト" if available else
                "自動検出は現在利用できません。登録済みのホストのみ表示しています。"),
        filters=tabs,
        groups="\n".join(groups),
    )
    return layout("proxies", html)


def files():
    # Copy only the release assets. An editor backup or operator file in
    # the source directory is never implicitly a public response.
    names = ("directory.css", "directory.js", "dns.js",
             "favicon.ico", "favicon.svg", "install.js", "overview.css", "overview.js",
             "icons/app-192.png", "icons/app-512.png", "icons/apple-touch-icon.png",
             "icons/favicon-32.png", "icons/maskable-512.png", "icons/maskable.svg")
    result = {name: (ASSETS / name).read_bytes() for name in names}
    result["index.html"] = overview().encode()
    if settings.PUBLIC_JAILS:
        for name in ("fail2ban.css", "fail2ban.js"):
            result[name] = (ASSETS / name).read_bytes()
        result["fail2ban/index.html"] = fail2ban().encode()
    result["proxies/index.html"] = render(None, available=False).encode()
    manifest = json.loads((ASSETS / "manifest.webmanifest").read_text())
    if not settings.PUBLIC_JAILS:
        manifest["description"] = "Caddy の稼働時間やアクセス状況、TLS 証明書、公開 DNS、リバースプロキシの転送先を確認できます。"
    manifest["related_applications"] = [
        {"platform": "webapp", "url": f"https://{DIRECTORY_HOST}/manifest.webmanifest"}
    ]
    result["manifest.webmanifest"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode()
    worker = (ASSETS / "sw.js").read_bytes().replace(
        b'"__JAIL_ASSETS__",', b'"/fail2ban/", "/fail2ban.css", "/fail2ban.js",' if settings.PUBLIC_JAILS else b"")
    revision = hashlib.sha256(worker)
    for name, value in sorted(result.items()):
        revision.update(name.encode() + b"\0" + hashlib.sha256(value).digest())
    result["sw.js"] = worker.replace(b"__ASSET_REVISION__", revision.hexdigest()[:16].encode())
    return result


def generate(out, check=False):
    data = files()
    if out.is_symlink() or any(p.is_symlink() for p in out.rglob("*")):
        raise ValueError("Unexpected symlink in web output")
    existing = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()}
    if existing - data.keys():
        raise ValueError("Unmanaged files in web output")
    if not check:
        for path, value in data.items():
            f = out / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(value)
    for path, value in data.items():
        if (out / path).read_bytes() != value:
            raise ValueError(f"Rebuild {path}")
    return len(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--output", type=Path, default=WEB)
    args = parser.parse_args()
    print("Verified", generate(args.output, args.check), "public assets")


if __name__ == "__main__":
    main()
