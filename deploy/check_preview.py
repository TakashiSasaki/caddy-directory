"""Check a staged preview runtime using one synthetic page and no web requests."""

import argparse
from importlib import metadata
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HTML = """<!doctype html><meta charset="utf-8">
<title>Harbor MCP</title><h1>公開案内のプレビュー</h1>
<p>Harbor MCP · <code>/mcp</code></p>""".encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path, help="directory containing venv/ and chromium/")
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("Run as the unprivileged operator")
    base = args.runtime.resolve()
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    packages = base / "venv/lib" / version / "site-packages"
    binary = base / "chromium/chrome-headless-shell"
    installed = Path("/opt/caddy-previews/chromium/chrome-headless-shell")
    if not os.access(binary, os.X_OK) or (installed.is_file() and not binary.samefile(installed)):
        parser.error("Check the staged executable and any existing /opt/caddy-previews mount")
    pins = (ROOT / "deploy/requirements.txt").read_text().splitlines()
    versions = {dist.metadata["Name"].lower().replace("-", "_"): dist.version
                for dist in metadata.distributions(path=[str(packages)])}
    for pin in pins:
        name, expected = pin.split("==")
        if versions.get(name.replace("-", "_")) != expected:
            parser.error("Expected " + pin + " under " + str(packages))
    if not subprocess.check_output(["fc-list", ":lang=ja", "family"], timeout=10).strip():
        parser.error("Install a Japanese font and update fontconfig")
    os.environ.pop("CREDENTIALS_DIRECTORY", None)
    os.environ["CADDY_DIRECTORY_CONFIG"] = str(ROOT / "examples/automatic.json")
    os.environ["CADDY_DIRECTORY_CHROMIUM"] = str(binary)
    sys.path[:0] = [str(ROOT), str(ROOT / "server"), str(packages)]
    import capture
    import feed

    def asset(label, path, discovered):
        if label == "harbor" and path == "/":
            return "text/html", HTML
        raise ValueError("Unexpected fixture request")

    page = {"styles": [], "digest": feed.Landing(HTML).digest}
    with patch.object(capture, "asset", asset):
        images = dict(capture.render(["harbor"], {"harbor": page}))
    if "harbor" not in images:
        sys.exit("Could not render the synthetic page")
    print("PASS staged packages, Japanese font, isolated Chromium and WebP output",
          len(images["harbor"]), "bytes")


if __name__ == "__main__":
    main()
