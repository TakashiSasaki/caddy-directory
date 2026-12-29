"""Run the example site through a disposable, HTTP-only Caddy on loopback."""

import http.client
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
CADDY = shutil.which("caddy")


class Backend(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.requests.append((self.path, self.headers.get("Cookie"), self.headers.get("Authorization")))
        self.send_response_only(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(b"{}")

    do_HEAD = do_GET


@unittest.skipUnless(CADDY and hasattr(socket, "AF_UNIX"), "Caddy and Unix sockets required")
class ExampleSite(unittest.TestCase):
    def test_loopback_routes(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            # Local socket paths are length limited, even when TMPDIR is long.
            if len(os.fsencode(folder)) > 80:
                self.skipTest("Temporary path too long for a Unix socket")
            env = {"PATH": os.environ["PATH"], "HOME": temp, "XDG_CONFIG_HOME": temp,
                   "XDG_DATA_HOME": temp, "CADDY_DIRECTORY_CONFIG": str(ROOT / "examples/minimal.json")}
            static = folder / "web"
            subprocess.run([sys.executable, "-IB", "build.py", "--output", static], cwd=ROOT, env=env,
                           check=True, capture_output=True, timeout=10)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            config = (ROOT / "deploy/Caddyfile.example").read_text()
            config = config.replace("servers {", "admin off\n\tauto_https off\n\tservers {", 1)
            config = config.replace("directory.example.test {",
                                    f"http://directory.example.test:{port} {{\n\tbind 127.0.0.1")
            config = config.replace("/opt/caddy-directory/current/web", f'"{static}"')
            for name in ("status", "dns", "previews"):
                config = config.replace(f"unix//run/caddy-{name}.sock", f'"unix/{folder}/api.sock"')
            (folder / "Caddyfile").write_text(config)
            with socketserver.UnixStreamServer(str(folder / "api.sock"), Backend) as api:
                api.requests = []
                worker = Thread(target=api.serve_forever, args=(0.02,), daemon=True)
                worker.start()
                proc = subprocess.Popen([CADDY, "run", "--adapter", "caddyfile", "--config", "Caddyfile"],
                                        cwd=folder, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                try:
                    self.check_responses(port, proc, api)
                finally:
                    proc.terminate()
                    try:
                        proc.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.communicate()
                    api.shutdown()
                    worker.join(timeout=2)

    def check_responses(self, port, proc, api):
        def get(path, method="GET", code=200):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request(method, path, headers={
                    "Host": "directory.example.test", "Cookie": "demo=1", "Authorization": "fixture"})
                r = conn.getresponse()
                self.assertEqual(r.status, code, (path, r.status))
                return r.headers, r.read()
            finally:
                conn.close()

        deadline = time.monotonic() + 6
        while True:
            if proc.poll() is not None:
                self.fail(proc.stderr.read().decode()[-1000:])
            try:
                _, home = get("/")
                break
            except ConnectionRefusedError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.02)
        self.assertIn(b"directory.example.test", home)
        self.assertNotIn(b"/fail2ban/", home)
        self.assertEqual(get("/proxies", code=308)[0]["Location"], "/proxies/")
        self.assertEqual(get("/install", code=302)[0]["Location"], "/#install")
        self.assertEqual(get("/sw.js")[0]["Service-Worker-Allowed"], "/")
        get("/site.json", code=404)
        get("/fail2ban/", code=404)
        for path in ("/status.json", "/dns.json", "/previews.json",
                     "/proxies/", "/proxies/index.html", "/previews/example.webp"):
            headers, data = get(path)
            self.assertEqual(data, b"{}")
            if path.endswith(".json"):
                self.assertEqual(headers.get_all("Cache-Control"), ["no-store"])
            self.assertEqual(api.requests[-1], (path, None, None))
            self.assertEqual(get(path, "HEAD")[1], b"")
            before = len(api.requests)
            get(path, "POST", 405)
            self.assertEqual(len(api.requests), before)
