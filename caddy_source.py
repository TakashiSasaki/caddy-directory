"""Compare Caddy's saved and live HTTP settings without serving either document."""

import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import settings

SOCKET = "/run/caddy-directory-source.sock"
MAX_CONFIG = 4 * 1024 * 1024


def fingerprint(config):
    # Mapping order is immaterial. Array order, matchers, imports expanded by
    # the adapter and all reverse proxy handlers affect the comparison.
    servers = config["apps"]["http"]["servers"]
    if not isinstance(servers, dict) or not servers:
        raise ValueError("No HTTP servers")
    body = json.dumps(servers, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode()).hexdigest()


def adapt(source):
    """Run only in the dedicated offline helper or as a local operator."""
    try:
        env = {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        if "runtime_directory" in source:
            env["XDG_RUNTIME_DIR"] = source["runtime_directory"]
        out = subprocess.run(
            [source["binary"], "adapt", "--adapter", "caddyfile", "--config", source["path"]],
            cwd=source.get("working_directory", str(Path(source["path"]).parent)),
            env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=4, check=True,
        ).stdout
        if len(out) > MAX_CONFIG:
            raise ValueError
        return fingerprint(json.loads(out, object_pairs_hook=settings.unique))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("Saved HTTP configuration unavailable") from None


def read(path=SOCKET):
    """The local socket accepts no request body and returns exactly one digest."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(path)
        with client.makefile("rb") as stream:
            raw = stream.read(66)
    if not re.fullmatch(rb"[a-f0-9]{64}\n", raw):
        raise ValueError("Invalid saved configuration digest")
    return raw[:-1].decode("ascii")


def main():
    try:
        settings.require_live()
        digest = adapt(settings.CADDYFILE)
        os.write(1, (digest + "\n").encode("ascii"))
    except Exception:
        # Never send Caddy output, filenames, configuration, or diagnostics.
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
