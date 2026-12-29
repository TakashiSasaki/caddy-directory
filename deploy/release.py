"""Build an immutable deployment from a clean Git commit and an external site profile.

This command does not start services, change credentials or reload Caddy.
"""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build
import settings


def units(system):
    automatic = bool(settings.CADDYFILE)
    values = {
        "@ACCOUNT@": system["account"], "@GROUP@": system["group"],
        "@LOG_DIR@": system["log_dir"], "@PREVIEW_DIR@": system["preview_dir"],
        "@HIDE_DIRS@": "".join("-" + p + " " for p in system.get("hide_dirs", [])),
        "@SOURCE_SOCKET@": ("\nWants=caddy-directory-source.socket\nAfter=caddy-directory-source.socket"
                            if automatic else ""),
        "@FIXED_CREDENTIALS@": ("" if automatic else
                                "LoadCredential=pins.json:/etc/caddy-directory/pins.json\n"
                                "LoadCredential=scope.json:/etc/caddy-directory/scope.json"),
    }
    result = {}
    for file in sorted((ROOT / "deploy/units").glob("*.in")):
        if not settings.PREVIEWS_ENABLED and file.name.startswith("caddy-previews."):
            continue
        if not automatic and file.name.startswith("caddy-directory-source"):
            continue
        text = file.read_text()
        for marker, val in values.items():
            text = text.replace(marker, val)
        if re.search(r"@[A-Z_]+@", text):
            raise ValueError("Unexpanded unit variable")
        result[file.stem] = text.encode()
    return result


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def git(*args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=ROOT)


def clean(sha):
    check(re.fullmatch(r"[a-f0-9]{40}", sha) and git("rev-parse", "HEAD").decode().strip() == sha,
          "Select a full HEAD commit ID")
    check(not git("status", "--porcelain", "--untracked-files=all"), "Commit pending changes first")


def hashes(folder):
    files = {}
    for file in sorted(folder.rglob("*")):
        check(not file.is_symlink(), "Unexpected release symlink")
        name = file.relative_to(folder).as_posix()
        if file.is_file() and name != "RELEASE.json":
            files[name] = hashlib.sha256(file.read_bytes()).hexdigest()
    return files


def verify(folder, sha):
    marker = folder / "RELEASE.json"
    check(not folder.is_symlink() and not marker.is_symlink(), "Expected an immutable release directory")
    data = json.loads(marker.read_bytes())
    check(sha == data["revision"] and data["files"] == hashes(folder), "Release manifest mismatch")


def package(sha, output):
    clean(sha)
    check(settings.SOURCE is not None, "Set CADDY_DIRECTORY_CONFIG to an explicit site profile")
    check(not output.resolve().is_relative_to(ROOT), "Keep staged releases outside the checkout")
    check(not os.path.lexists(output), "Choose a new output path")
    os.umask(0o077)
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        source = Path(tmp) / "source"
        source.mkdir()
        with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", sha))) as archive:
            check(all(m.isfile() or m.isdir() for m in archive.getmembers()), "Unexpected archive member")
            archive.extractall(source, filter="data")
        # Always run synthetic tests on the archive, even when building for a live deployment.
        env = {k: v for k, v in os.environ.items() if k not in ("CADDY_DIRECTORY_CONFIG", "CREDENTIALS_DIRECTORY")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
                       cwd=source, env=env, check=True)
        # Ignore untracked assets, settings and other inputs outside the commit.
        # Send the validated site configuration through a pipe, never copy the input file.
        env["CADDY_DIRECTORY_CONFIG"] = "/dev/stdin"
        subprocess.run([sys.executable, "-IB", "build.py"], cwd=source, env=env, check=True,
                       input=json.dumps(settings.SITE, ensure_ascii=False).encode())
        build.generate(source / "web", check=True)
        rendered = source / "units"
        rendered.mkdir()
        for name, data in units(settings.SYSTEM).items():
            (rendered / name).write_bytes(data)
        artifact = {"revision": sha, "files": hashes(source)}
        (source / "RELEASE.json").write_text(json.dumps(artifact, indent=2) + "\n")
        verify(source, sha)
        clean(sha)
        check(not os.path.lexists(output), "Output already exists")
        source.rename(output)
    print("Verified release", sha, "at", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commit")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path, help="new directory outside this repository")
    group.add_argument("--verify", type=Path, help="verify an existing deployment against its local manifest")
    options = parser.parse_args()
    if options.output:
        package(options.commit, options.output)
    else:
        verify(options.verify, options.commit)
        print("Verified local manifest", options.commit)
