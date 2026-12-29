"""Operator-only verification of the public HTML and the dynamic directory."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "status")]
import build
import configure
import discovery
import feed


def roots(node):
    if isinstance(node, list):
        for item in node:
            yield from roots(item)
    elif isinstance(node, dict):
        if node.get("handler") in ("file_server", "vars") and "root" in node:
            yield Path(node["root"])
        for key in ("handle", "routes"):
            yield from roots(node.get(key))


def get(label, path):
    conn = feed.LocalHTTPS(label + feed.DOMAIN, timeout=10)
    try:
        conn.request("GET", path, headers={"Accept-Encoding": "identity"})
        response = conn.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "text/html":
            raise ValueError("Unexpected HTML response")
        return response.read(2_097_153)
    finally:
        conn.close()


def match(item):
    label, route = item
    body = get(label, "/")
    paths = [
        path for folder in sorted(set(roots(route))) if folder.is_absolute()
        for path in folder.glob("*.html")
        if path.is_file() and path.stat().st_size == len(body) and path.read_bytes() == body
    ]
    if len(paths) != 1:
        raise ValueError(f"Expected exactly one matching HTML file for {label}")
    return label, paths[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paths", action="store_true", help="show the local paths on a private terminal")
    args = parser.parse_args()
    config = build.read_config()
    directory = discovery.Catalog(*configure.load(), config=lambda: config).read()
    if not directory.verified:
        raise ValueError("Unexpected upstream drift")
    labels = build.LANDINGS | directory.pages.keys()
    selected = [(label, r) for server in config["apps"]["http"]["servers"].values()
                for r in server["routes"] if (label := discovery.exact_host(r)) in labels]
    if len(selected) != len(labels) or {h for h, _ in selected} != labels:
        raise ValueError("Missing or ambiguous landing routes")
    with ThreadPoolExecutor(max_workers=4) as pool:
        matches = sorted(pool.map(match, selected))
    page = get(build.settings.DIRECTORY, "/proxies/")
    stamp = datetime.fromisoformat(re.search(rb'<time datetime="([^"]+)"', page)[1].decode())
    if page != build.render(stamp, directory.additions).encode():
        raise ValueError("Directory differs from the approved catalog")
    if args.paths:
        for label, path in matches:
            print(label, path.resolve())
    print("PASS", len(matches), "HTML files and dynamic /proxies/ match the reviewed sources")


if __name__ == "__main__":
    main()
