"""Synthetic process and access records, no connection to production."""

import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "status"))
import status  # noqa: E402
import traffic  # noqa: E402

NOW = 1_800_000_000
CONFIG = {
    "hosts": [status.DOMAIN, "test.example.test"],
    "logs": ["sample.log"],
    "upstreams": ["private-address"],
}
METRICS = b"""# HELP ignored
process_start_time_seconds 1.79999000090e+09
process_resident_memory_bytes 5.11232e+07
process_open_fds 18
process_max_fds 1.048576e+06
go_goroutines 30
random_label{client="private"} 9
"""


def entry(offset, code=200, duration=0.025, size=123):
    return (
        json.dumps(
            {
                "ts": NOW + offset,
                "status": code,
                "size": size,
                "duration": duration,
                "request": {
                    "uri": "private-path",
                    "remote_ip": "192.0.2.1",
                    "headers": {"Authorization": ["private"]},
                },
            }
        ).encode()
        + b"\n"
    )


class TrafficTests(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root = Path(box.name)
        self.path = self.root / "sample.log"

    def load(self):
        return traffic.traffic(self.root, [self.path.name], NOW + 47)

    def test_new_site_only_if_first_event_present(self):
        first = {self.path.name: NOW - 602}

        def observed():
            return traffic.traffic(self.root, [self.path.name], NOW, first)["day"]

        self.path.write_bytes(entry(-500))
        self.assertEqual(observed()["logs_complete"], 0)
        self.path.write_bytes(entry(-602) + entry(-500))
        self.assertEqual(observed()["logs_complete"], 1)
        self.assertEqual(observed()["logs_added"], 1)
        self.assertEqual(self.load()["day"]["logs_complete"], 0)
        self.path.write_bytes(entry(-602) + b"bad row\n" + entry(-500))
        self.assertEqual(observed()["logs_complete"], 0)
        self.assertEqual(observed()["logs_added"], 0)

    def test_time_range_and_response_classes(self):
        self.path.write_bytes(
            b"".join(
                [
                    entry(-86401),
                    entry(-86400, 201),
                    entry(-3601, 304),
                    entry(-3600, 200),
                    entry(-300, 302),
                    entry(-299, 401),
                    entry(-202, 500),
                    entry(-90, 0),
                    entry(-0.1, 503),
                    entry(0, 502),
                    entry(10, 403),
                ]
            )
        )
        data = self.load()
        hour, day = data["hour"], data["day"]
        self.assertEqual(hour["buckets"][0], [1, 0, 0, 0, 0])
        self.assertEqual(hour["buckets"][-1], [0, 1, 1, 2, 1])
        self.assertEqual(day["buckets"][0][0], 1)
        self.assertEqual(day["buckets"][-2][1], 1)
        self.assertEqual(hour["until"], NOW)
        self.assertEqual(day["from"], NOW - 86400)
        self.assertEqual(hour["bytes"], 123 * 6)
        self.assertEqual(day["bytes"], 123 * 8)
        self.assertNotIn("private", json.dumps(data))
        self.assertNotIn("192.0", json.dumps(data))
        self.assertEqual(hour["logs_complete"], 1)

    def test_empty_ranges_and_nearest_rank(self):
        self.path.write_bytes(entry(-90000))
        hour = self.load()["hour"]
        self.assertIsNone(hour["p95_ms"])
        self.assertEqual(hour["logs_complete"], 1)
        self.path.write_bytes(
            entry(-90000)
            + b"".join(entry(-50 + n, duration=n / 1000) for n in range(1, 21))
        )
        self.assertEqual(self.load()["hour"]["p95_ms"], 19)

    def test_rotated_logs_and_duplicates(self):
        self.path.write_bytes(entry(-120))
        archive = self.root / "sample-2026-12-12T11-04-09.512.log"
        archive.write_bytes(entry(-88000) + entry(-3900, 404) + entry(-500, 503))
        self.assertEqual(self.load()["hour"]["logs_complete"], 1)
        archive.with_suffix(".log.gz").write_bytes(gzip.compress(archive.read_bytes()))
        self.assertEqual(self.load()["day"]["bytes"], 3 * 123)
        archive.unlink()
        self.assertEqual(self.load()["hour"]["bytes"], 2 * 123)
        with patch.object(traffic, "ARCHIVE", 100):
            self.assertEqual(self.load()["hour"]["logs_complete"], 0)

    def test_recent_rotation_and_missing_data(self):
        self.path.write_bytes(entry(-3900) + entry(-90))
        item = self.load()
        self.assertEqual(item["day"]["logs_complete"], 0)
        self.assertEqual(item["hour"]["logs_complete"], 1)
        self.path.write_bytes(entry(-90000) + b"not-json\n" + entry(-100))
        self.assertEqual(self.load()["hour"]["logs_complete"], 0)
        self.path.write_bytes(
            entry(-90000) + entry(-200, duration=float("nan")) + entry(-100, 502)
        )
        self.assertEqual(self.load()["day"]["logs_complete"], 0)
        self.assertEqual(self.load()["hour"]["bytes"], 123)

    def test_truncated_and_unreadable_sources(self):
        self.assertEqual(self.load()["hour"]["logs_complete"], 0)
        self.path.write_bytes(entry(-90000) + entry(-200) + entry(-10))
        with patch.object(traffic, "TAIL", len(entry(-10)) + 1):
            self.assertEqual(self.load()["hour"]["logs_complete"], 0)
        with patch.object(traffic, "MAX_ROWS", 1):
            self.assertEqual(self.load()["day"]["logs_complete"], 0)
        self.path.rename(self.root / "other.log")
        self.path.symlink_to(self.root / "other.log")
        self.assertEqual(self.load()["hour"]["logs_complete"], 0)
        self.assertEqual(self.load()["hour"]["bytes"], 0)


class StatusTests(unittest.TestCase):
    def test_metrics_allowlist_and_types(self):
        actual = status.process_info(METRICS, NOW)
        self.assertEqual(actual["started_at"], 1799990000)
        self.assertEqual(actual["rss_bytes"], 51123200)
        self.assertEqual(set(actual), set(status.METRICS.values()))
        self.assertNotIn("private", json.dumps(actual))
        for payload in (
            b"",
            METRICS.replace(b" 18", b" NaN"),
            METRICS.replace(b" 18", b" -1"),
            METRICS.replace(b" 18", b" Inf"),
        ):
            with self.assertRaises(ValueError):
                status.process_info(payload, NOW)

    def test_inventory_is_a_set_and_no_private_values_escape(self):
        row = json.dumps([{"address": "private-address", "num_requests": 1}])
        self.assertEqual(
            status.inventory(row, ["private-address"]), {"count": 1, "matches": True}
        )
        self.assertEqual(
            status.inventory(row, ["another-private-address"]),
            {"count": 1, "matches": False},
        )
        with self.assertRaises(ValueError):
            status.inventory('[{"address":"a"},{"address":"a"}]', ["a"])

    def test_closed_scope(self):
        for key, value in (
            ("logs", ["/tmp/sample.log"]),
            ("logs", ["../sample.log"]),
            ("hosts", [status.DOMAIN, "hidden.onion"]),
            ("hosts", [status.DOMAIN, status.DOMAIN]),
            ("upstreams", []),
        ):
            with self.assertRaises(ValueError):
                status.scope({**CONFIG, key: value})
        with self.assertRaises(ValueError):
            status.admin("/config/")
        with self.assertRaises(ValueError):
            status.certificate("other.example.org")

    def test_invalid_and_failed_certificates(self):
        with patch.object(
            status,
            "certificate",
            side_effect=[NOW + 1800, NOW + 3600, NOW - 1, OSError()],
        ):
            values = status.certificates(["a", "b", "c", "d"], NOW)
        self.assertEqual(
            values,
            {"valid": 2, "expected": 4, "checked_at": NOW, "expires_first": NOW + 1800},
        )

    def test_cache_and_failure_isolation(self):
        ts = NOW
        svc = status.Snapshot(CONFIG, clock=lambda: ts)

        def get(path):
            if path == "/metrics":
                return METRICS
            raise OSError("No service or credentials")

        with (
            patch.object(status, "admin", side_effect=get),
            patch.object(status, "check_front", side_effect=TimeoutError),
            patch.object(status, "traffic", return_value=None),
            patch.object(status, "certificate", return_value=NOW + 36000) as tls,
        ):
            self.assertIsNone(svc.read(head=True))
            launch = svc.read()
            self.assertIsNone(launch["upstreams"])
            self.assertIsNone(launch["https"])
            self.assertEqual(launch["process"]["open_files"], 18)
            for marker in [
                "private",
                "credentials",
                "sample.log",
                "192.0.2.1",
                "onion",
            ]:
                self.assertNotIn(marker, json.dumps(launch))
            ts += 9
            self.assertIs(svc.read(force=True), launch)
            ts += 2
            self.assertIs(svc.read(), launch)
            second = svc.read(force=True)
            self.assertEqual(second["checked_at"], ts)
            self.assertEqual(tls.call_count, 2)
            ts += 32
            self.assertIs(svc.read(head=True), second)
            self.assertNotEqual(svc.read()["checked_at"], second["checked_at"])
            self.assertEqual(tls.call_count, 2)
            ts += 300
            svc.read()
            self.assertEqual(tls.call_count, 4)


if __name__ == "__main__":
    unittest.main()
