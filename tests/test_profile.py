"""Deployment boundaries exercised exclusively with synthetic inputs."""

from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "status"), str(ROOT / "deploy")]
import build
import configure
import release
import settings


class ProfileTests(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root = Path(box.name)
        self.example = settings.load(ROOT / "examples/site.json")
        self.minimal = settings.load(ROOT / "examples/minimal.json")

    def run_example(self, args, check=True, **env):
        clean = {k: v for k, v in os.environ.items()
                 if k not in ("CADDY_DIRECTORY_CONFIG", "CREDENTIALS_DIRECTORY")}
        return subprocess.run([sys.executable, "-IB", *args], env=clean | env,
                              cwd=ROOT, capture_output=True, check=check, timeout=12)

    def test_default_and_credential_precedence(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(settings.configuration())
            os.environ["CADDY_DIRECTORY_CONFIG"] = str(settings.EXAMPLE)
            self.assertEqual(settings.configuration(), settings.EXAMPLE)
            os.environ["CREDENTIALS_DIRECTORY"] = str(self.root)
            self.assertEqual(settings.configuration(), self.root / "site.json")
        out = self.root / "public"
        sources = dict(CADDY_DIRECTORY_CONFIG=str(settings.EXAMPLE), CREDENTIALS_DIRECTORY=str(self.root))
        result = self.run_example(["build.py", "--output", out], check=False, **sources)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(out.exists())
        (self.root / "site.json").write_text(json.dumps(self.minimal))
        self.run_example(["build.py", "--output", out], **sources)
        self.assertNotIn(b"atlas.example.test", (out / "proxies/index.html").read_bytes())
        self.assertFalse((out / "fail2ban/index.html").exists())
        self.assertNotIn(b"/fail2ban/", (out / "index.html").read_bytes())
        self.assertNotIn(b"fail2ban.css", (out / "sw.js").read_bytes())
        self.assertNotIn(b"__JAIL_ASSETS__", (out / "sw.js").read_bytes())

    def test_demo_cannot_start_live_readers(self):
        for filename in (None, settings.EXAMPLE):
            with patch.object(settings, "SOURCE", filename), patch.object(settings, "SITE", self.example):
                with self.assertRaises(ValueError):
                    settings.require_live()
                with patch("http.client.HTTPConnection") as connect:
                    with self.assertRaises(ValueError):
                        build.read_config()
                    connect.assert_not_called()

    def test_bad_documents(self):
        file = self.root / "bad.json"
        for raw in (b'{"domain":"a.test","domain":"b.test"}', b" " * 262145, b"[]", b"{}"):
            file.write_bytes(raw)
            with self.assertRaises(ValueError):
                settings.load(file)

    def test_reject_invalid_fields(self):
        invalid = [
            ("domain", "bad.example.test:8443"), ("domain", "www..test"),
            ("directory", "outside"), ("sites", {}), ("unknown", None),
            ("header_link.url", "https://user@foo.test/"),
            ("header_link.url", "https://foo.test/?private=value"),
            ("history_path", "//example.test"), ("system.account", "root"),
            ("system.group", "user\nUser=root"), ("system.preview_dir", "/var/../root"),
            ("system.hide_dirs", ["/"]), ("jails", ["demo", "demo"]),
            ("sites.atlas.restricted", True), ("sites.atlas.preview.assets", ["/mcp"]),
            ("sites.atlas.preview.assets", ["/previews/other.webp"]),
            ("sites.atlas.preview.assets", ["/valid.css?secret"]),
            ("sites.atlas.preview.javascript", "yes"),
            ("sites.atlas.preview.aliases", {"/local.css": "/not-on-list.css"}),
            ("sites.atlas.preview.revision", True), ("sites.atlas.preview.wait_for_number", "*"),
            ("probe.id", "dns"), ("probe.paths", {"missing": "/_health"}),
            ("named_routes", {"missing": "undefined"}),
        ]
        for field, bad in invalid:
            with self.subTest(field=field):
                record = deepcopy(self.example)
                target = record
                *prefix, key = field.split(".")
                for name in prefix:
                    target = target[name]
                target[key] = bad
                with self.assertRaises(ValueError):
                    settings.validate(record)

    def test_basic_automatic_site_without_browser(self):
        basic = ROOT / "examples/automatic-basic.json"
        opts = {"CADDY_DIRECTORY_CONFIG": str(basic)}
        example = settings.load(basic)
        for change in ({"previews": "false"}, {"sites": self.minimal["sites"]},
                       {"sites": self.example["sites"]}):
            with self.assertRaises(ValueError):
                settings.validate(example | change)
        out = self.root / "web"
        self.run_example(["build.py", "--output", out], **opts)
        self.assertNotIn("preview-note", (out / "proxies/index.html").read_text())
        with patch.object(settings, "PREVIEWS_ENABLED", False):
            self.assertFalse(any(k.startswith("caddy-previews.") for k in release.units(settings.DEFAULT_SYSTEM)))
            page = build.render(None, {"demo": [("", "MCP", "Demo", "/mcp")]})
            self.assertIn('href="https://demo.example.test/"', page)
            self.assertNotIn('class="thumb"', page)
        caddy = shutil.which("caddy")
        for mode, token in (([], b"servers {"), (["--site-only"], None), (["--global-metrics"], b"\tmetrics")):
            config = self.run_example(["deploy/render_site.py", *mode], **opts).stdout
            self.assertNotIn(b"preview", config)
            if token:
                self.assertIn(token, config)
            else:
                self.assertTrue(config.startswith(b"directory.example.test {"))
            if caddy and not mode:
                subprocess.run([caddy, "adapt", "--config", "/dev/stdin", "--adapter", "caddyfile"],
                               input=config, capture_output=True, check=True, timeout=10)

    def test_site_rendering_uses_the_selected_domain(self):
        config = self.root / "site.json"
        config.write_text(json.dumps(self.minimal | {"domain": "docs.example.org"}))
        site = self.run_example(["deploy/render_site.py"], CADDY_DIRECTORY_CONFIG=str(config)).stdout
        self.assertIn(b"directory.docs.example.org {", site)
        self.assertIn(b"caddy-previews.sock", site)
        self.assertNotIn(b"example.test", site)
        self.assertNotEqual(self.run_example(["deploy/render_site.py"], check=False).returncode, 0)

    def test_service_rows_and_escaping(self):
        row = self.example["sites"]["atlas"]["services"][0]
        for field, bad in (("id", "health"), ("path", "/token?value"), ("path", "/../"),
                           ("kind", "URL"), ("name", "title\nline")):
            original = row[field]
            row[field] = bad
            with self.assertRaises(ValueError):
                settings.validate(self.example)
            row[field] = original
        row["name"] = "<script>demo</script>"
        self.example["header_link"]["label"] = "<b>demo</b>"
        config = self.root / "site.json"
        config.write_text(json.dumps(self.example))
        out = self.root / "web"
        args = ["build.py", "--output", out]
        opts = dict(CADDY_DIRECTORY_CONFIG=str(config))
        self.run_example(args, **opts)
        self.run_example([*args, "--check"], **opts)
        body = (out / "proxies/index.html").read_text()
        self.assertIn("&lt;script&gt;demo&lt;/script&gt;", body)
        self.assertIn("&lt;b&gt;demo&lt;/b&gt;", body)
        self.assertNotIn("<script>demo", body)
        for value in ("/_ready", "/var/log/caddy", "atlas.docs", "shared_page",
                      "/opt/directory-browser", "demo-auth", "/landing.css"):
            self.assertNotIn(value, body)
        (out / "index.html").write_text("altered")
        self.assertNotEqual(self.run_example([*args, "--check"], check=False, **opts).returncode, 0)

    def test_unmanaged_files_and_symlinks_refused(self):
        out = self.root / "public"
        out.mkdir()
        private = out / "site.json"
        private.write_text("preserve this file")
        with self.assertRaises(ValueError):
            build.generate(out)
        self.assertEqual(private.read_text(), "preserve this file")
        other = self.root / "other"
        other.mkdir()
        (other / "index.html").symlink_to(private)
        with self.assertRaises(ValueError):
            build.generate(other)
        self.assertEqual(private.read_text(), "preserve this file")

    def test_private_reference_shape(self):
        pins = {t: "fixture-" + t for t in build.TARGET_IDS}
        public = ["1.1.1.1"]
        documents = configure.documents(pins, public)
        self.assertEqual(set(documents), {"scope.json", "reference.json", "pins.json"})
        self.assertEqual(set(documents["scope.json"]["hosts"]),
                         {k + build.DOMAIN for k in build.SITES})
        self.assertEqual(documents["reference.json"]["expected"], public)
        for bad in ([], ["127.0.0.1"], ["::1"], ["224.0.0.1"], ["not-an-address"]):
            with self.assertRaises(ValueError):
                configure.documents(pins, bad)
        for targets in ({}, dict.fromkeys(pins, "same"), pins | {"unknown": "other"}):
            with self.assertRaises(ValueError):
                configure.documents(targets, public)

    def test_units_and_local_manifest(self):
        units = release.units(settings.DEFAULT_SYSTEM | {"hide_dirs": ["/srv/private"]})
        self.assertEqual(len(units), 9)
        services = [v for k, v in units.items() if k.endswith(".service")]
        self.assertEqual(len(services), 4)
        for body in services:
            self.assertIn(b"LoadCredential=site.json:/etc/caddy-directory/site.json", body)
            self.assertNotIn(b"@ACCOUNT@", body)
        self.assertIn(b"-/srv/private ", units["caddy-status.service"])
        self.assertNotIn(b"example.test", b"".join(services))
        (self.root / "test").write_text("original")
        marker = {"revision": "a" * 40, "files": release.hashes(self.root)}
        (self.root / "RELEASE.json").write_text(json.dumps(marker))
        release.verify(self.root, "a" * 40)
        with self.assertRaises(RuntimeError):
            release.verify(self.root, "b" * 40)
        (self.root / "test").write_text("changed")
        with self.assertRaises(RuntimeError):
            release.verify(self.root, "a" * 40)

    @unittest.skipUnless(shutil.which("caddy"), "Caddy unavailable")
    def test_minimal_caddyfile_and_profile_agree(self):
        config = subprocess.check_output(
            ["caddy", "adapt", "--adapter", "caddyfile", "--config", ROOT / "deploy/Caddyfile.example"],
            cwd=self.root, timeout=10)
        (self.root / "config.json").write_bytes(config)
        code = """
import json, sys
sys.path.insert(0, ".")
import build
from pathlib import Path
actual = json.loads(Path(sys.argv[1]).read_bytes())
pins = json.loads(Path("examples/targets.example.json").read_bytes())
build.verify(actual, pins)
assert set(pins) == build.TARGET_IDS
"""
        self.run_example(["-c", code, self.root / "config.json"],
                         CADDY_DIRECTORY_CONFIG=str(ROOT / "examples/minimal.json"))
