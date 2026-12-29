"""Verify the policy against real Caddyfile adaptation with fake data only."""

import json
from pathlib import Path
import re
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
    def check_site(self, directives, expect, *, allow_restricted=False):
        text = "synthetic" + feed.DOMAIN + " {\n" + directives + "\n}\n"
        with tempfile.TemporaryDirectory() as tmp:
            output = subprocess.run([CADDY, "adapt", "--adapter", "caddyfile", "--config", "/dev/stdin"],
                                    input=text.encode(), capture_output=True, cwd=tmp, check=True, timeout=10)
        self.assertEqual(set(discovery.candidates(json.loads(output.stdout), allow_restricted=allow_restricted)),
                         {"synthetic"} if expect else set())

    def test_separate_landing_with_protected_endpoint(self):
        config = """log_skip /mcp
handle /private/* {
  reverse_proxy unix//run/demo/service.sock
}
handle /mcp {
  route {
    @denied not remote_ip 127.0.0.1
    respond @denied 403
    @browser header Origin *
    respond @browser 403
    reverse_proxy unix//run/demo/service.sock
  }
}
@landing {
  path / /style.css
  method GET HEAD
}
handle @landing {
  root * /example
  header X-Caddy-Directory-MCP restricted
  file_server
}
handle {
  respond 404
}"""
        # Caddy renamed skip_log in 2.8. Keep the production spelling on
        # current versions and exercise the same route on older packages.
        version = subprocess.check_output([CADDY, "version"], timeout=10)
        if re.match(rb"v?2\.[0-7]\.", version):
            config = config.replace("log_skip /mcp", "skip_log /mcp")
        self.check_site(config, True, allow_restricted=True)
        self.check_site(config, False)
        self.check_site(config.replace("header X-Caddy-Directory-MCP restricted", ""),
                        False, allow_restricted=True)
        self.check_site(config.replace("method GET HEAD", "method GET HEAD\n  remote_ip 127.0.0.1"),
                        False, allow_restricted=True)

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
