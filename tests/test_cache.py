"""Clock-controlled tests. Never change the host clock or the production cache."""

import copy
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root / "server")]
import build  # noqa: E402
import capture  # noqa: E402
import server  # noqa: E402

GOOD = b"RIFF" + bytes(4) + b"WEBP" + b"a" * 256
CHANGED = GOOD + b"b"


class ReadThrough(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.path = Path(box.name)
        self.ts = 1_735_000_000
        self.data = {name: GOOD for name in capture.PAGES}
        self.calls = []
        self.cache = self.start()
        logs = redirect_stdout(io.StringIO())
        logs.__enter__()
        self.addCleanup(logs.__exit__, None, None, None)

    def start(self):
        return server.Cache(self.path, self.renderer, lambda: self.ts)

    def renderer(self, labels):
        self.calls.append(list(labels))
        for name in labels:
            if name in self.data:
                yield name, self.data[name]

    def test_interval_and_restart(self):
        self.assertEqual(set(self.cache.refresh()), set(capture.PAGES))
        self.ts += server.DAY - 1
        self.cache = self.start()
        self.assertEqual(self.cache.refresh(), [])
        self.assertEqual(len(self.calls), 1)
        self.ts += 1
        self.assertEqual(self.cache.refresh(), [])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.cache.records["directory"]["checked"], self.ts)
        self.assertEqual(self.cache.records["directory"]["changed"], self.ts - server.DAY)

    def test_unchanged_does_not_rewrite(self):
        self.cache.refresh()
        before = self.cache.file("atlas").stat().st_ino
        self.ts += server.DAY
        self.data["notes"] = CHANGED
        self.assertEqual(self.cache.refresh(), ["notes"])
        self.assertEqual(self.cache.file("atlas").stat().st_ino, before)
        self.assertEqual(self.cache.file("notes").read_bytes(), CHANGED)
        self.assertEqual(self.cache.records["notes"]["version"], server.version(CHANGED))
        self.assertEqual(self.cache.records["notes"]["changed"], self.ts)

    def test_year_of_changes_constant_file_count(self):
        for index in range(366):
            self.data["notes"] = GOOD + index.to_bytes(2, "big")
            self.cache.refresh()
            self.ts += server.DAY
        self.assertEqual(len(list(self.path.glob("*.webp"))), len(capture.PAGES))
        self.assertEqual(len(list(self.path.iterdir())), len(capture.PAGES) + 1)
        self.assertLessEqual(
            sum(f.stat().st_size for f in self.path.glob("*.webp")),
            len(capture.PAGES) * server.LIMIT,
        )

    def test_failed_host_retains_image_retries_alone(self):
        self.cache.refresh()
        self.ts += server.DAY
        self.data.pop("notes")
        self.cache.refresh()
        self.assertEqual(self.cache.records["notes"]["checked"], self.ts - server.DAY)
        self.assertEqual(self.cache.file("notes").read_bytes(), GOOD)
        self.ts += server.RETRY - 1
        self.cache = self.start()
        self.cache.refresh()
        self.assertEqual(len(self.calls), 2)
        self.ts += 1
        self.data["notes"] = CHANGED
        self.assertEqual(self.cache.refresh(), ["notes"])
        self.assertEqual(self.calls[-1], ["notes"])

    def test_size_and_format(self):
        self.cache.refresh()
        self.ts += server.DAY
        self.data["atlas"] = GOOD + bytes(server.LIMIT)
        self.data["notes"] = b"<html>error</html>"
        self.data["directory"] = GOOD.ljust(server.LIMIT, b"x")
        self.assertEqual(self.cache.refresh(), ["directory"])
        for name in ("atlas", "notes"):
            self.assertEqual(self.cache.file(name).read_bytes(), GOOD)
        self.assertEqual(self.cache.file("directory").stat().st_size, server.LIMIT)

    def test_request_single_flight(self):
        with self.cache.busy:
            self.assertEqual(self.cache.refresh(), [])
            self.assertEqual(self.calls, [])
        self.cache.refresh()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(
            set(json.loads(self.cache.manifest())["pages"]), set(capture.PAGES)
        )

    def test_atomic_replace_failure(self):
        self.cache.refresh()
        with patch.object(
            server.os, "replace", side_effect=OSError("storage unavailable")
        ):
            with self.assertRaises(OSError):
                server.replace(self.cache.file("directory"), CHANGED)
        self.assertEqual(self.cache.file("directory").read_bytes(), GOOD)
        self.assertFalse(list(self.path.glob("*.part")))

    def test_capture_change_refreshes_only_one_host(self):
        self.cache.refresh()
        self.ts += 120
        with patch.dict(capture.REVISIONS, {"directory": capture.REVISIONS["directory"] + 1}):
            self.cache.refresh()
            self.assertEqual(self.calls[-1], ["directory"])
            self.assertEqual(self.start().refresh(), [])
            self.assertEqual(len(self.calls), 2)

    def test_allowlist(self):
        self.assertEqual(build.LANDINGS, set(capture.PAGES))
        for item in (
            "invalid",
            "restricted",
            "unlisted",
            "other",
            "atlas/../other",
            "notes.invalid",
            "../file",
        ):
            with self.assertRaises(ValueError):
                self.cache.file(item)
        with patch.object(capture, "LocalHTTPS") as conn:
            for path in (
                "/api/myip",
                "/mcp",
                "/previews.json",
                "/api/status",
                "https://example.org/",
            ):
                with self.assertRaises(ValueError):
                    capture.asset("directory", path)
            for label in ("atlas", "notes"):
                self.assertEqual(capture.PAGES[label][1], ("/landing.css",))
                for path in ("/mcp", "/healthz", "/_ready", "/landing.js"):
                    with self.assertRaises(ValueError):
                        capture.asset(label, path)
            conn.assert_not_called()

    def test_directory_requires_review_after_changes(self):
        routes = []
        for label, entries in build.SITES.items():
            for target, _, _, path in entries:
                routes.append(
                    {
                        "match": [{"host": [label + build.DOMAIN], "path": [path]}],
                        "handle": [
                            {
                                "handler": "reverse_proxy",
                                "upstreams": [{"dial": target}],
                            }
                        ],
                    }
                )
        for label, path in build.PROBE_PATHS.items():
            routes.append({
                "match": [{"host": [label + build.DOMAIN], "path": [path]}],
                "handle": [{
                    "handler": "reverse_proxy", "upstreams": [{"dial": build.PROBE_TARGET}]
                }],
            })
        block = {"apps": {"http": {"servers": {"test": {"routes": routes}}}}}
        build.verify(block)
        shared = copy.deepcopy(block)
        server = shared["apps"]["http"]["servers"]["test"]
        notice = {
            "handler": "reverse_proxy",
            "upstreams": [{"dial": "desk.web"}],
        }
        server["named_routes"] = {"shared_page": {"handle": [notice]}}
        server["routes"][0]["handle"][0]["handle_response"] = [
            {"match": {"status_code": [4, 5]}}
        ]
        build.verify(shared)
        notice["upstreams"][0]["dial"] = "unexpected"
        with self.assertRaises(ValueError):
            build.verify(shared)
        other = copy.deepcopy(block)
        other["apps"]["http"]["servers"]["test"]["routes"][0]["match"][0]["path"] = [
            "/elsewhere"
        ]
        with self.assertRaises(ValueError):
            build.verify(other)
        changed = copy.deepcopy(block)
        changed["apps"]["http"]["servers"]["test"]["routes"][-1]["match"][0]["path"] = [
            "/another", "/extra"
        ]
        with self.assertRaises(ValueError):
            build.verify(changed)
        self.assertEqual(
            len({target for _, target in build.inventory(block)}), build.upstream_count()
        )
        probe = routes.pop()
        with self.assertRaises(ValueError):
            build.verify(block)
        routes.append(probe)
        routes.pop(0)
        with self.assertRaises(ValueError):
            build.verify(block)
