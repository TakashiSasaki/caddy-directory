"""Verify the policy against real Caddyfile adaptation with fake data only."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import discovery
import feed

CADDY = shutil.which("caddy")


@unittest.skipUnless(CADDY, "Caddy unavailable for local Caddyfile adapter test")
class AdaptedRoutes(unittest.TestCase):
    def check_site(self, directives, expect):
        text = "synthetic" + feed.DOMAIN + " {\n" + directives + "\n}\n"
        with tempfile.TemporaryDirectory() as tmp:
            output = subprocess.run([CADDY, "adapt", "--adapter", "caddyfile", "--config", "/dev/stdin"],
                                    input=text.encode(), capture_output=True, cwd=tmp, check=True, timeout=10)
        self.assertEqual(set(discovery.candidates(json.loads(output.stdout))),
                         {"synthetic"} if expect else set())

    def test_directives_and_handles(self):
        self.check_site("""root * /example
reverse_proxy /mcp 127.0.0.1:19090
file_server""", True)
        self.check_site("""handle /mcp {
  reverse_proxy 127.0.0.1:19090
}
handle {
  root * /example
  file_server
}""", True)
        self.check_site("""@landing {
  method GET HEAD
  path / /style.css
}
handle @landing {
  root * /example
  file_server
}
handle /mcp {
  reverse_proxy 127.0.0.1:19090
}
respond 404""", True)

    def test_access_restriction_or_proxied_home(self):
        self.check_site("""root * /example
@safe {
  remote_ip 127.0.0.1
  path /
}
file_server @safe
reverse_proxy /mcp 127.0.0.1:19090""", False)
        self.check_site("""handle /mcp {
  reverse_proxy 127.0.0.1:19090
}
handle {
  reverse_proxy 127.0.0.1:19091
}""", False)
