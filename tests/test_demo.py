"""The local demo uses the catalog without any live Caddy configuration."""

import http.client
import json
from pathlib import Path
import sys
from threading import Thread
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))
import demo


class DemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = demo.create()
        cls.worker = Thread(target=cls.site.serve_forever, args=(0.02,), daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.site.shutdown()
        cls.worker.join(timeout=2)
        cls.site.server_close()

    def read(self, path, *, host=None, method="GET", status=200):
        conn = http.client.HTTPConnection("127.0.0.1", self.site.server_port, timeout=3)
        try:
            conn.request(method, path, headers={"Host": host} if host else {})
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            data = response.read()
            if method != "HEAD":
                self.assertEqual(len(data), int(response.getheader("content-length")))
            return data
        finally:
            conn.close()

    def test_synthetic_addition_and_status(self):
        self.assertEqual(self.site.server_address[0], "127.0.0.1")
        directory = self.site.catalog.read()
        self.assertTrue(directory.verified)
        self.assertEqual(set(directory.additions), {"harbor"})
        self.assertNotIn("harbor", demo.build.SITES)
        body = self.read("/proxies/")
        self.assertIn(b"DEMO", body)
        self.assertIn(b'id="host-harbor"', body)
        self.assertNotIn(b"unix//", body)
        self.assertEqual(body, self.read("/proxies/index.html"))
        status = json.loads(self.read("/status.json"))
        self.assertEqual(status["directory"]["hosts"], 5)
        self.assertEqual(status["directory"]["automatic"], 1)
        self.assertEqual(len(json.loads(self.read("/dns.json"))["hosts"]), 5)
        self.assertEqual(json.loads(self.read("/status.json?view=fail2ban"))["summary"]["unique"], 6)
        self.assertEqual(self.read("/status.json", method="HEAD"), b"")

    def test_expose_only_demo_outputs(self):
        for name in ("", "proxies/", "fail2ban/"):
            self.assertIn(b"DEMO", self.read("/" + name))
        self.assertIn(b"<svg", self.read("/previews/harbor.webp"))
        for path in ("/mcp", "/site.json", "/private/site.json", "/../settings.py",
                     "/previews/restricted.webp", "/examples/site.json", "/RELEASE.json"):
            self.read(path, status=404)
        self.read("/", host="other.example.test", status=400)
        self.read("/", method="POST", status=501)

    def test_external_profile_refused(self):
        with patch.object(demo.settings, "SOURCE", demo.settings.EXAMPLE):
            with self.assertRaises(ValueError):
                demo.sample_catalog()
