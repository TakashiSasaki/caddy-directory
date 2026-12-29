"""Exercise Caddyfile comparison without exposing any real host settings."""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "status"), str(ROOT / "deploy")]
import caddy_source
import configure
import release
import settings
import status


class SavedSource(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root = Path(box.name)
        self.source = {"binary": "/usr/bin/caddy", "path": "/etc/caddy/Caddyfile",
                       "runtime_directory": "/run/example"}
        self.example = settings.load(ROOT / "examples/site.json")
        self.example["caddyfile"] = self.source

    def test_private_check_reads_systemd_credentials_without_sudo(self):
        with patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(self.root)}), \
                patch.object(subprocess, "check_output") as sudo:
            (self.root / "pins.json").write_text('{"sample":"dial"}')
            self.assertEqual(configure.private(configure.BASE / "pins.json"), {"sample": "dial"})
            with self.assertRaises(FileNotFoundError):
                configure.private(configure.BASE / "scope.json")
            with self.assertRaises(ValueError):
                configure.private(self.root / "pins.json")
            sudo.assert_not_called()

    def test_explanation_output_is_limited_to_fixed_messages(self):
        with patch.object(configure, "load", return_value=({}, None)), \
                patch.object(configure.discovery, "Catalog") as catalog, patch("builtins.print") as output:
            for code in ("listed", "listed_restricted", "manual", "not_found", "sensitive/path"):
                catalog.return_value.explain.return_value = code
                expected = "inventory_unavailable" if "/" in code else code
                self.assertEqual(configure.explain("demo"), int(expected in {"not_found", "inventory_unavailable"}))
                output.assert_called_with(expected, configure.EXPLANATIONS[expected])
            with self.assertRaises(SystemExit):
                configure.explain("other.demo")

    def test_profile_inputs(self):
        settings.validate(self.example)
        for src in ({"path": "/missing"}, self.source | {"binary": "tool"},
                    self.source | {"path": "/etc/../var"}, self.source | {"environment": {}},
                    self.source | {"runtime_directory": "/run/context\nbad"}):
            with self.assertRaises(ValueError):
                settings.validate(self.example | {"caddyfile": src})
        for bad in ({"access_log": "../private.log"}, {"access_log": "notes-access.log"},
                    {"first_entry": True}, {"first_entry": float("nan")}):
            self.example["sites"]["atlas"] = {"services": self.example["sites"]["atlas"]["services"], **bad}
            with self.assertRaises(ValueError):
                settings.validate(self.example)

    def test_no_duplicate_inventory_inputs(self):
        self.example["sites"]["atlas"].update(access_log="sample.log", first_entry=100.5)
        with patch.object(settings, "CADDYFILE", self.source), patch.object(settings, "SITE", self.example):
            files = configure.documents(None, ["1.1.1.1"])
            self.assertEqual(set(files), {"reference.json"})
            self.assertNotIn("hosts", files["reference.json"])
            with self.assertRaises(ValueError):
                configure.documents({"unused":"a"}, ["1.1.1.1"])
            with patch.object(settings, "require_live"), patch.object(configure, "private") as reader:
                scope, pins = configure.load()
                reader.assert_not_called()
                self.assertIsNone(pins)
                self.assertEqual(scope["first_entry"], {"sample.log":100.5})
                self.assertEqual(status.scope(scope)["upstreams"], ())
            units = release.units(settings.DEFAULT_SYSTEM)
            self.assertEqual(len(units), 11)
            self.assertIn(b"SocketMode=0600", units["caddy-directory-source.socket"])
            helper = units["caddy-directory-source@.service"]
            for text in (b"PrivateNetwork=yes", b"StandardInput=null", b"StandardOutput=socket", b"User=caddy"):
                self.assertIn(text, helper)
            self.assertIn(b"caddy-directory-source.socket", units["caddy-status.service"])
            for hidden in (b"pins.json", b"scope.json", b"@FIXED_CREDENTIALS@", b"@SOURCE_SOCKET@"):
                self.assertNotIn(hidden, units["caddy-status.service"])

    def test_canonical_map_order_and_route_order(self):
        def digest(value):
            return caddy_source.fingerprint({"apps":{"http":{"servers":value}}})

        ordered = {"alpha":{"routes":[1,2]}, "beta":{}}
        self.assertEqual(digest(ordered),digest(dict(reversed(ordered.items()))))
        self.assertNotEqual(digest(ordered),digest({"alpha":{"routes":[2,1]}, "beta":{}}))
        for empty in (None, {}, []):
            with self.assertRaises(ValueError):
                digest(empty)

    def test_adapter_receives_only_expected_arguments(self):
        json_bytes = b'{"apps":{"http":{"servers":{"one":{"secret":"fixture"}}}}}'
        with patch.dict(os.environ, {"FAKE_EXTRA_ENV": "ignore"}), patch.object(subprocess, "run") as run:
            run.return_value.stdout = json_bytes
            self.assertEqual(len(caddy_source.adapt(self.source)),64)
            args, opts = run.call_args
            self.assertEqual(args[0],["/usr/bin/caddy","adapt","--adapter","caddyfile",
                                      "--config","/etc/caddy/Caddyfile"])
            self.assertEqual(opts["env"]["XDG_RUNTIME_DIR"], "/run/example")
            self.assertNotIn("FAKE_EXTRA_ENV",opts["env"])
            self.assertEqual(opts["stderr"],subprocess.DEVNULL)
            for error in (subprocess.TimeoutExpired(["secret"], 4), OSError("private failure")):
                run.side_effect = error
                with self.assertRaisesRegex(ValueError, "^Saved HTTP configuration unavailable$"):
                    caddy_source.adapt(self.source)

    def test_only_one_digest_crosses_the_socket(self):
        for raw in (b"b"*64+b"\n", b"x"*64+b"\n", b"", b"b"*64, b"b"*64+b"\nextra"):
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as listener:
                path = self.root / "adapter.sock"
                listener.bind(str(path))
                listener.listen(1)
                def respond():
                    conn,_=listener.accept()
                    with conn:
                        conn.sendall(raw)
                t = Thread(target=respond,daemon=True)
                t.start()
                if raw == b"b"*64+b"\n":
                    self.assertEqual(caddy_source.read(str(path)), "b"*64)
                else:
                    with self.assertRaises(ValueError):
                        caddy_source.read(str(path))
                t.join(timeout=2)
                path.unlink()
        with patch.object(settings,"require_live"), patch.object(caddy_source,"adapt") as adapt, \
                patch.object(caddy_source.os,"write") as output:
            adapt.return_value="b"*64
            self.assertEqual(caddy_source.main(),0)
            output.assert_called_once_with(1,b"b"*64+b"\n")
            output.reset_mock()
            adapt.side_effect=ValueError("operator diagnostic")
            self.assertEqual(caddy_source.main(),1)
            output.assert_not_called()

    @unittest.skipUnless(shutil.which("caddy"), "Caddy unavailable")
    def test_adapt_expands_imports_and_runtime_directory(self):
        source = self.source | {"binary": shutil.which("caddy"), "path": str(self.root / "Caddyfile")}
        (self.root / "Caddyfile").write_text("sample.example.test {\n import proxy.caddy\n}\n")
        include = self.root / "proxy.caddy"
        include.write_text("reverse_proxy /sample unix/{$XDG_RUNTIME_DIR}/private.sock\n")
        value = caddy_source.adapt(source)
        self.assertEqual(value,caddy_source.adapt(source))
        self.assertNotEqual(value,caddy_source.adapt(source | {"runtime_directory":"/run/other"}))
        include.write_text("reverse_proxy /other unix/{$XDG_RUNTIME_DIR}/private.sock\n")
        self.assertNotEqual(value,caddy_source.adapt(source))
        include.unlink()
        with self.assertRaises(ValueError):
            caddy_source.adapt(source)
