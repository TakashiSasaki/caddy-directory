"""Prepare private reference files or check the active catalog as an operator."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build
import discovery
import settings

BASE = Path("/etc/caddy-directory")


def private(path):
    if path not in {BASE / f for f in ("scope.json", "reference.json", "pins.json")}:
        raise ValueError("Unknown credential")
    try:
        data = path.read_bytes()
    except PermissionError:
        data = subprocess.check_output(["sudo", "-n", "cat", path], stderr=subprocess.DEVNULL)
    return json.loads(data, object_pairs_hook=settings.unique)


def load():
    settings.require_live()
    scope = private(BASE / "scope.json")
    pins = private(BASE / "pins.json")
    if set(private(BASE / "reference.json")["hosts"]) != set(scope["hosts"]):
        raise ValueError("Different reviewed DNS scope")
    return scope, pins


def catalog():
    return discovery.Catalog(*load())


def documents(pins, addresses):
    if (not isinstance(pins, dict) or set(pins) != build.TARGET_IDS or
            not all(isinstance(x, str) and 0 < len(x) <= 512 and x.isprintable() for x in pins.values()) or
            len(pins) != len(set(pins.values()))):
        raise ValueError("Provide one distinct dial address for each configured target ID")
    if not isinstance(addresses, list) or not addresses or not all(isinstance(x, str) for x in addresses):
        raise ValueError("Expected a JSON list of public addresses")
    ips = [ipaddress.ip_address(x) for x in addresses]
    if any(not ip.is_global or ip.is_multicast for ip in ips):
        raise ValueError("Expected public addresses")
    hosts = sorted(label + build.DOMAIN for label in build.SITES)
    logs = sorted(label + "-access.log" for label in build.SITES if label != settings.DIRECTORY)
    scope = {"hosts": hosts, "logs": logs, "upstreams": sorted(pins.values())}
    reference = {"hosts": hosts, "expected": sorted({str(ip) for ip in ips}), "reference_time": int(time.time())}
    discovery.Catalog(scope, pins)
    return {"scope.json": scope, "reference.json": reference, "pins.json": pins}


def prepare(out, targets, addresses):
    if settings.SOURCE is None:
        raise ValueError("Select the site with CADDY_DIRECTORY_CONFIG")
    if out.resolve().is_relative_to(ROOT):
        raise ValueError("Keep deployment inputs outside the source checkout")
    data = documents(json.loads(targets.read_bytes(), object_pairs_hook=settings.unique),
                     json.loads(addresses.read_bytes()))
    os.umask(0o077)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, value in data.items():
        with (out / name).open("x") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")
    print("Prepared private reference files for", len(build.SITES), "fixed hosts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", type=Path, metavar="NEW_DIRECTORY")
    parser.add_argument("--targets", type=Path, help="JSON map of service IDs to Caddy dial addresses")
    parser.add_argument("--addresses", type=Path, help="JSON list of expected public IP addresses")
    args = parser.parse_args()
    if any((args.prepare, args.targets, args.addresses)):
        if not all((args.prepare, args.targets, args.addresses)):
            parser.error("Specify --prepare, --targets and --addresses together")
        prepare(args.prepare, args.targets, args.addresses)
    else:
        d = catalog().read()
        print("Scope", d.counts(), "matches", d.verified)
        if not d.verified:
            sys.exit("Review discrepancies before changing the baseline")
