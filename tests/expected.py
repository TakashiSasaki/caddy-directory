"""Independent expectations from Caddy's local admin API for operator-only tests."""

import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT/"status"), str(ROOT/"dns")]
import build
import caddy_source
import configure
import discovery
import status

HOST = build.DIRECTORY_HOST
SITE = "https://" + HOST + "/"
BROWSER = os.environ.get("CADDY_DIRECTORY_TEST_BROWSER")
JAILS = build.settings.PUBLIC_JAILS
scope, pins = configure.load()
ASSETS = build.files()
active = build.read_config()
saved = (lambda: caddy_source.adapt(build.settings.CADDYFILE)) if build.settings.CADDYFILE else None
catalog = discovery.Catalog(scope, pins, config=lambda: active, saved=saved)
directory = catalog.read()
assert directory.available
upstreams = status.inventory(status.admin("/reverse_proxy/upstreams"), directory.targets)
unlisted = int(os.environ.get("CADDY_EXPECT_UNLISTED", "0"))
if unlisted:
    # Exercise the warning state without suppressing changes to reviewed targets.
    routes = build.inventory(active, pins)
    extra = [(host, target[1]) for host, target in routes if isinstance(target, tuple)]
    build.verify(active, pins, extra)
    assert len({addr for _, addr in extra} - set(directory.targets)) == unlisted
    assert not directory.verified and not upstreams["matches"]
    assert upstreams["count"] == len(directory.targets) + unlisted
    print("Checking an explicit upstream discrepancy", unlisted)
else:
    assert directory.verified and upstreams["matches"], "Check new routes or unexpected drift"
SITES = dict(sorted((build.SITES | directory.additions).items()))
LANDINGS = build.LANDINGS | directory.pages.keys()
counts = directory.counts()
OUT = build.CHECKS
OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
(OUT / "overview").mkdir(mode=0o700, exist_ok=True)
for name in os.environ.get("CADDY_EXPECT_AUTOMATIC", "").split():
    assert name in directory.additions, f"Expected automatic entry for {name}"
