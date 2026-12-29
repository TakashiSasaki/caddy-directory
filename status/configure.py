"""Prepare private reference files or check the active catalog as an operator."""

import argparse
from fnmatch import fnmatchcase
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "status")]
import build
import caddy_source
import discovery
import settings

BASE = Path("/etc/caddy-directory")


def private(path):
    if path not in {BASE / f for f in ("scope.json", "reference.json", "pins.json")}:
        raise ValueError("Unknown credential")
    credentials = os.environ.get("CREDENTIALS_DIRECTORY")
    if credentials:
        return json.loads((Path(credentials) / path.name).read_bytes(), object_pairs_hook=settings.unique)
    try:
        data = path.read_bytes()
    except PermissionError:
        data = subprocess.check_output(["sudo", "-n", "cat", path], stderr=subprocess.DEVNULL)
    return json.loads(data, object_pairs_hook=settings.unique)


def load():
    settings.require_live()
    if settings.CADDYFILE:
        return settings.public_scope(), None
    scope = private(BASE / "scope.json")
    pins = private(BASE / "pins.json")
    if set(private(BASE / "reference.json")["hosts"]) != set(scope["hosts"]):
        raise ValueError("Different reviewed DNS scope")
    return scope, pins


def catalog():
    return discovery.Catalog(*load())


def documents(pins, addresses):
    if settings.CADDYFILE:
        if pins is not None:
            raise ValueError("Omit --targets when using a saved Caddyfile")
    elif (not isinstance(pins, dict) or set(pins) != build.TARGET_IDS or
            not all(isinstance(x, str) and 0 < len(x) <= 512 and x.isprintable() for x in pins.values()) or
            len(pins) != len(set(pins.values()))):
        raise ValueError("Provide one distinct dial address for each configured target ID")
    if not isinstance(addresses, list) or not addresses or not all(isinstance(x, str) for x in addresses):
        raise ValueError("Expected a JSON list of public addresses")
    ips = [ipaddress.ip_address(x) for x in addresses]
    if any(not ip.is_global or ip.is_multicast for ip in ips):
        raise ValueError("Expected public addresses")
    reference = {"expected": sorted({str(ip) for ip in ips}), "reference_time": int(time.time())}
    if settings.CADDYFILE:
        return {"reference.json": reference}
    scope = settings.public_scope()
    scope["upstreams"] = sorted(pins.values())
    reference["hosts"] = scope["hosts"]
    discovery.Catalog(scope, pins)
    return {"scope.json": scope, "reference.json": reference, "pins.json": pins}


def prepare(out, targets, addresses):
    if settings.SOURCE is None:
        raise ValueError("Select the site with CADDY_DIRECTORY_CONFIG")
    if out.resolve().is_relative_to(ROOT):
        raise ValueError("Keep deployment inputs outside the source checkout")
    data = documents(json.loads(targets.read_bytes(), object_pairs_hook=settings.unique) if targets else None,
                     json.loads(addresses.read_bytes()))
    os.umask(0o077)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, value in data.items():
        with (out / name).open("x") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")
    print("Prepared private reference files for", len(build.SITES), "fixed hosts")


EXPLANATIONS = {
    "manual": "This label is in the reviewed profile. Check its routes with the full inventory check.",
    "listed": "Eligible for automatic listing.",
    "listed_restricted": "Eligible for a restricted MCP guide. Check access controls separately.",
    "inventory_unavailable": "Check admin access, saved source, static dials and the site limit.",
    "config_mismatch": "The saved and active HTTP servers differ. Review edits and reload state.",
    "listener": "Expected one HTTPS server on :443 without client authentication.",
    "ambiguous_route": "A catch-all, wildcard or ambiguous route stopped discovery.",
    "duplicate": "More than one route claims this label.",
    "not_found": "No exact host route found in the configured domain.",
    "route_shape": "Check the static root, exact endpoint, local upstream and restricted guide rules.",
    "fetch_failed": "Check loopback HTTPS, the certificate and response time.",
    "response": "Expected anonymous HTML 200 without redirects, challenges, cookies or refresh.",
    "private_header": "A response header excludes this page from discovery.",
    "page_size": "Expected a nonempty page of at most 512 KiB.",
    "private_meta": "A directory or robots meta tag excludes this page.",
    "content": "Page contains a blocked element or text such as a login or error message.",
    "heading": "Check the title and visible h1.",
    "markup": "Check UTF-8 and the page markup.",
    "consent": "A restricted guide requires explicit public consent in the page.",
    "mcp_title": "The title must contain MCP as a separate word.",
    "endpoint": "No matching endpoint documented in visible text.",
    "shared_target": "The backend is reserved or shared. Listing requires separate review.",
}


def explain(label, direct=False):
    if not settings.LABEL.fullmatch(label) or label.startswith("xn--"):
        sys.exit("Expected one lowercase site label")
    try:
        result = discovery.Catalog(*load(), saved=source(direct)).explain(label)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        result = "inventory_unavailable"
    if result not in EXPLANATIONS:
        result = "inventory_unavailable"
    print(result, EXPLANATIONS[result])
    return 0 if result in {"manual", "listed", "listed_restricted"} else 1


def source(direct):
    saved = None
    if direct:
        if not settings.CADDYFILE:
            raise ValueError("Configure a Caddyfile for direct comparison")
        saved = lambda: caddy_source.adapt(settings.CADDYFILE)
    return saved


def check_live(direct=False, show_routes=False):
    import status
    saved = source(direct)
    scope, pins = load()
    config = build.read_config()
    directory = discovery.Catalog(scope, pins, config=lambda: config, saved=saved).read()
    print("Directory", directory.counts())
    if not directory.available:
        if directory.configuration_matches is False:
            sys.exit("Saved and active HTTP servers differ. Check pending edits or reload state.")
        sys.exit("Inventory unavailable. Check the saved source, adapter and HTTP server configuration.")
    live = status.inventory(status.admin("/reverse_proxy/upstreams"), directory.targets)
    print("Runtime upstreams", live["count"], "address set matches", live["matches"],
          "directory routes match", directory.verified)
    if show_routes:
        routes = build.inventory(config, complete=True)
        public = {name + build.DOMAIN: [entry[-1] for entry in entries]
                  for name, entries in (build.SITES | directory.additions).items()}
        for (host, _), paths in sorted(routes.items(), key=lambda row: str(row[0][0])):
            covered = any(fnmatchcase(p, pattern) for p in public.get(host, ()) for pattern in paths)
            print("listed" if covered else "inventory-only", json.dumps([host, sorted(paths)], ensure_ascii=True))
    if not (directory.verified and live["matches"]):
        sys.exit("Review the upstream and public route discrepancies")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", type=Path, metavar="NEW_DIRECTORY")
    parser.add_argument("--targets", type=Path, help="JSON map of service IDs to Caddy dial addresses")
    parser.add_argument("--addresses", type=Path, help="JSON list of expected public IP addresses")
    parser.add_argument("--direct", action="store_true", help="run the trusted adapter locally instead of the socket")
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--routes", action="store_true", help="list host and path matches on a private terminal")
    view.add_argument("--explain", metavar="LABEL", help="check one label without printing any host or route")
    args = parser.parse_args()
    if any((args.prepare, args.targets, args.addresses)):
        if args.direct or args.routes or args.explain is not None or not all((args.prepare, args.addresses)):
            parser.error("Specify --prepare and --addresses together without inspection options")
        if bool(args.targets) == bool(settings.CADDYFILE):
            parser.error("Use --targets only in fixed inventory mode, where it is required")
        prepare(args.prepare, args.targets, args.addresses)
    elif args.explain is not None:
        sys.exit(explain(args.explain, args.direct))
    else:
        check_live(args.direct, args.routes)
