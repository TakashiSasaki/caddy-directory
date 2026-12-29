"""Print a Caddyfile for the selected directory profile. Never write or reload it."""

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import settings


def render(*, site_only=False, global_metrics=False):
    text = (ROOT / "deploy/Caddyfile.example").read_text()
    options, marker, site = text.partition("directory.example.test {")
    if not marker or not options.endswith("}\n\n"):
        raise ValueError("Invalid directory site template")
    if site_only:
        options = ""
    elif global_metrics:
        options = "{\n\tmetrics\n}\n\n"
    if not settings.PREVIEWS_ENABLED:
        start = site.index("\t\t# Begin optional previews\n")
        end = site.index("\t\t# End optional previews\n", start) + len("\t\t# End optional previews\n")
        site = site[:start] + site[end:]
    return options + settings.DIRECTORY + settings.DOMAIN + " {" + site


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--site-only", action="store_true", help="omit the global options block")
    options.add_argument("--global-metrics", action="store_true", help="use the global metrics option for newer Caddy")
    args = parser.parse_args()
    if settings.SOURCE is None:
        parser.error("Select site.json with CADDY_DIRECTORY_CONFIG")
    print(render(**vars(args)), end="")
