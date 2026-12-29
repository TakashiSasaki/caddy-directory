"""Exercise three trusted source trees over disposable loopback HTTPS on Linux."""

import argparse
from contextlib import contextmanager, ExitStack
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
LABELS = ("directory", "netstate", "threadpaste", "alpha")
DOMAIN = ".example.test"
SOCKETS = {
    "/run/caddy-status.sock": "status.sock",
    "/run/caddy-dns.sock": "dns.sock",
    "/run/user/1000/netstate-http/mcp.sock": "netstate/mcp.sock",
    "/run/user/1000/threadpaste-admin/mcp.sock": "admin/mcp.sock",
    "/run/threadpaste-web-bbs/web.sock": "web/web.sock",
}


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


@contextmanager
def running(args, work, ready, env):
    with subprocess.Popen(args, env=env, cwd=work, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            for _ in range(200):
                require(process.poll() is None, f"{Path(args[0]).name} exited during startup")
                if ready.is_socket():
                    break
                time.sleep(0.05)
            else:
                raise TimeoutError(f"Waiting for {ready.name}")
            yield
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()


def prepare(work, net, board):
    import build
    build.generate(work / "directory")
    for name, repo in (("netstate-mcp", net), ("threadpaste", board)):
        print("Building", name, flush=True)
        subprocess.run(["go", "build", "-mod=readonly", "-trimpath", "-o", work / name, "."],
                       cwd=repo, env=dict(os.environ, GOWORK="off"), check=True, timeout=600)
    for name in ("netstate", "web", "admin", "landing", "public"):
        (work / name).mkdir(mode=0o700)
    for source, dest, files in (
        (net / "web", work / "public", ("index.html", "style.css", "app.js", "favicon.svg", "robots.txt")),
        (board / "landing", work / "landing", ("index.html", "style.css", "site.js", "favicon.svg")),
        (board / "deploy", work, ("admin-all.caddy", "admin.caddy", "landing.caddy", "web.caddy")),
    ):
        for name in files:
            shutil.copyfile(source / name, dest / name)
    (work / "allowed.caddy").write_text("remote_ip 127.0.0.1 ::1\n")
    web = json.loads((board / "deploy/web.example.json").read_bytes())
    admin = json.loads((board / "deploy/admin.example.json").read_bytes())
    require(admin["admin_all"]["allow_loopback"] is False, "Anonymous administration must be off")
    admin["admin_host"] = "threadpaste" + DOMAIN
    admin["admin_all"]["oauth"].update(issuer="https://auth.example.test", jwks_socket=str(work / "issuer.sock"))
    admin["boards"][0]["admin"] = True
    site = web["boards"][0]
    site["web_hosts"] = ["alpha" + DOMAIN]
    # No SVG renderer or installed PWA needed for this exercise.
    site.pop("pwa_hosts", None)
    site.pop("svg_icon", None)
    for name, profile in (("web", web), ("admin", admin)):
        (work / name / "boards.json").write_text(json.dumps(profile))
    tokens = (secrets.token_hex(32), secrets.token_hex(32))
    (work / "netstate/token").write_text(tokens[0] + "\n")
    (work / "admin/alpha.token").write_text(tokens[1])
    return tokens


def template(work, net, modern):
    import render_site
    import render_caddy
    text = render_site.render(global_metrics=modern)
    text = text.replace("/opt/caddy-directory/current/web", str(work / "directory"))
    text += "\n" + render_caddy.render(net / "deploy/netstate.caddy.in", "netstate" + DOMAIN,
                                        work / "public", "/run/user/1000/netstate-http/mcp.sock",
                                        work / "netstate-access.log")
    threadpaste = (ROOT / "examples/Caddyfile.threadpaste.example").read_text()
    text += "\n" + (threadpaste.replace("/opt/threadpaste/deploy/", "")
                     .replace("/etc/threadpaste/allowed.caddy", "allowed.caddy")
                     .replace("/opt/threadpaste/landing", str(work / "landing")))
    text = text.replace("{\n", "{\n\tadmin unix/" + str(work) + "/control.sock {\n\t\torigins localhost\n\t}\n"
                        "\tauto_https off\n\tpersist_config off\n", 1)
    for label in LABELS:
        marker = label + DOMAIN + " {"
        require(text.count(marker) == 1, "Expected one site per name")
        text = text.replace(marker, marker + f"\n\ttls {work}/cert.pem {work}/key.pem")
    return text


def adapt(caddy, path, text, env):
    path.write_text(text)
    cmd = [caddy, "adapt", "--config", path, "--adapter", "caddyfile"]
    return json.loads(subprocess.check_output(cmd, env=env, cwd=path.parent,
                                              stderr=subprocess.DEVNULL, timeout=10))


def admin(work, path):
    # Connect only to this lab's private control socket.
    conn = http.client.HTTPConnection("localhost", timeout=4)
    try:
        conn.sock = socket.socket(socket.AF_UNIX)
        conn.sock.settimeout(4)
        conn.sock.connect(str(work / "control.sock"))
        conn.request("GET", path)
        response = conn.getresponse()
        require(response.status == 200, f"Temporary Caddy admin returned {response.status}")
        return response.read()
    finally:
        conn.close()


def server(config):
    (only,) = config["apps"]["http"]["servers"].values()
    return only


def lab_config(work, caddy, text, port, env):
    # The reference file is adapted only. Never launch its :443 listener or /run dials.
    # Keep the same filename: Caddy adds it to file_server's hide list.
    import caddy_source
    reference = work / "Caddyfile"
    expected = adapt(caddy, reference, text, env)
    digest = caddy_source.adapt({"binary": caddy, "path": str(reference)})
    require(server(expected)["listen"] == [":443"], "Expected the standard HTTPS listener")
    local = text.replace("\tauto_https off", f"\tdefault_bind 127.0.0.1\n\thttps_port {port}\n\tauto_https off")
    for original, relative in SOCKETS.items():
        local = local.replace(original, str(work / relative))
    config = adapt(caddy, work / "Caddyfile", local, env)
    require(server(config)["listen"] == [f"127.0.0.1:{port}"], "Refusing a non-loopback listener")
    require(config["admin"]["listen"] == "unix/" + str(work / "control.sock"), "Expected a private admin socket")
    import build
    targets = {dial for _, dial in build.inventory(config, complete=True)}
    require(targets == {"unix/" + str(work / value) for value in SOCKETS.values()}, "Unexpected dial")
    return digest, targets


def projection(work, caddy, port, targets):
    import caddy_source
    import status
    import build
    live = json.loads(admin(work, "/config/"))
    saved = caddy_source.adapt({"binary": caddy, "path": str(work / "Caddyfile")})
    require(caddy_source.fingerprint(live) == saved, "Saved and active lab HTTP configurations differ")
    require(status.inventory(admin(work, "/reverse_proxy/upstreams"), targets)["matches"],
            "Runtime upstream mismatch")
    # Normalize only the lab's high port and five exact socket names. The
    # classifier must still agree with an independent adaptation of the reference.
    require(server(live)["listen"] == [f"127.0.0.1:{port}"], "Unexpected live listener")
    server(live)["listen"] = [":443"]
    reverse = {"unix/" + str(work / rel): "unix/" + key for key, rel in SOCKETS.items()}

    def restore(value):
        if isinstance(value, dict):
            if "dial" in value:
                value["dial"] = reverse[value["dial"]]
            for child in value.values():
                restore(child)
        elif isinstance(value, list):
            for child in value:
                restore(child)

    restore(server(live))
    require({dial for _, dial in build.inventory(live, complete=True)} == set(reverse.values()),
            "Incomplete socket mapping")
    print("PASS saved/active HTTP configuration and 5 runtime upstreams")
    return live


class LocalClient:
    def __init__(self, work, port, env):
        self.port = port
        names = ",".join("DNS:" + label + DOMAIN for label in LABELS)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=directory.example.test", "-addext", "subjectAltName=" + names,
                        "-keyout", "key.pem", "-out", "cert.pem"], cwd=work, env=env,
                       check=True, stderr=subprocess.DEVNULL, timeout=20)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.load_verify_locations(cafile=work / "cert.pem")

    @contextmanager
    def response(self, label, path, method="GET", headers=None, body=None):
        require(label in LABELS, "Unexpected lab label")
        host = label + DOMAIN
        conn = http.client.HTTPSConnection(host, context=self.context, timeout=6)
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=6) as raw:
                conn.sock = self.context.wrap_socket(raw, server_hostname=host)
                conn.auto_open = False
                conn.request(method, path, body=body, headers=headers or {})
                with conn.getresponse() as result:
                    yield result
        finally:
            conn.close()

    def fetch(self, label):
        import feed
        with self.response(label, "/") as response:
            return feed.read_root_response(response)

    def request(self, label, path, expected=200, **kwargs):
        with self.response(label, path, **kwargs) as response:
            require(response.status == expected, f"{label} {path} received {response.status}, expected {expected}")
            return response.headers, response.read()


def run(work, net, board, caddy, modern, oauth=None, tunnel=None):
    import caddy_source
    import discovery
    import settings
    import status
    import integration_checks
    env = {"HOME": str(work), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "NETSTATE_GEOIP_DB": "off",
           **{f"XDG_{key}_HOME": str(work / key.lower()) for key in ("CONFIG", "DATA", "STATE")}}
    tokens = prepare(work, net, board)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    client = LocalClient(work, port, env)
    text = template(work, net, modern)
    digest, targets = lab_config(work, caddy, text, port, env)
    with ExitStack() as stack:
        for role, flag, sock in (("web", "-socket", work / "web/web.sock"),
                                 ("admin", "-mcp-socket", work / "admin/mcp.sock")):
            args = [work / "threadpaste", "-boards", work / role / "boards.json", flag, sock]
            stack.enter_context(running(args, work, sock, env))
        sock = work / "netstate/mcp.sock"
        args = [work / "netstate-mcp", "-http-host", "netstate" + DOMAIN, "-http-socket", sock,
                "-http-token-file", work / "netstate/token", "-topology"]
        if oauth:
            policy = json.loads((net / "deploy/oauth.example.json").read_bytes())
            policy.update(client_ids=["directory-lab"], jwks_socket=str(work / "issuer.sock"))
            config = work / "netstate/oauth.json"
            config.write_text(json.dumps(policy))
            args.extend(["-http-oauth-file", config])
        stack.enter_context(running(args, work, sock, env))
        for file, mode in (("admin/mcp.sock", 0o600), ("netstate/mcp.sock", 0o600), ("web/web.sock", 0o660)):
            require((work / file).stat().st_mode & 0o777 == mode, "Wrong socket permissions")
        stack.enter_context(running([caddy, "run", "--config", work / "Caddyfile", "--adapter", "caddyfile"],
                                    work, work / "control.sock", env))
        # The control socket can appear before routing and TLS are ready.
        for _ in range(100):
            try:
                client.request("directory", "/")
                break
            except ConnectionRefusedError:
                time.sleep(0.05)
        else:
            raise TimeoutError("Waiting for loopback HTTPS")
        live = projection(work, caddy, port, targets)
        require(caddy_source.fingerprint(live) == digest, "Reference differs after port and socket mapping")
        catalog = discovery.Catalog(settings.public_scope(), None, config=lambda: live,
                                    saved=lambda: digest, fetch=client.fetch)
        api = stack.enter_context(status.Server(str(work / "status.sock"), status.Handler))
        api.snapshot = SimpleNamespace(catalog=catalog)
        thread = Thread(target=api.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        stack.callback(thread.join, 2)
        stack.callback(api.shutdown)
        catalogs = integration_checks.https(client, tokens, catalog)
        if oauth:
            catalogs["all"] = oauth(client, work, catalogs["netstate"])
        else:
            client.request("netstate", "/.well-known/oauth-protected-resource/mcp", 404)
        if tunnel:
            import tunnel_check
            tunnel_check.check(tunnel, work, board, env, catalogs)
        changed = text.replace('== "/mcp"', '== "/mcp" || {http.request.uri} == "/oauth/mcp"')
        extra = adapt(caddy, work / "extra.caddy", changed, env)
        integration_checks.eligibility(live, digest, extra, client)
    print("PASS integration complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--netstate", type=Path, default=ROOT.parent / "netstate-mcp")
    parser.add_argument("--threadpaste", type=Path, default=ROOT.parent / "threadpaste")
    parser.add_argument("--caddy", default="caddy")
    parser.add_argument("--check-oauth", action="store_true", help="test both OAuth resource servers with a local JWKS fixture")
    parser.add_argument("--check-tunnel", action="store_true",
                        help="exercise both stdio servers with a local tunnel-client dev proxy")
    args = parser.parse_args()
    tunnel = None
    if args.check_tunnel:
        tunnel = shutil.which("tunnel-client")
        if not tunnel:
            parser.error("Add tunnel-client to PATH to run --check-tunnel")
        tunnel = str(Path(tunnel).resolve())
    if not sys.platform.startswith("linux") or os.geteuid() == 0:
        parser.error("Run as a non-root Linux user")
    caddy = shutil.which(args.caddy)
    if not (caddy and shutil.which("go") and shutil.which("openssl")):
        parser.error("Install Go, Caddy and OpenSSL")
    caddy = str(Path(caddy).resolve())
    version = subprocess.check_output([caddy, "version"], timeout=10).decode().split()[0]
    match = re.match(r"v?2\.(\d+)\.", version)
    if not match or int(match[1]) < 8:
        parser.error("Use a tested Caddy version (2.8.4, 2.10.2 or 2.11.2)")
    print("Using Caddy", version, flush=True)
    net, board = args.netstate.resolve(), args.threadpaste.resolve()
    if not all((repo / "go.mod").is_file() for repo in (net, board)):
        parser.error("Set --netstate and --threadpaste to trusted source directories")
    os.umask(0o077)
    os.environ.pop("CREDENTIALS_DIRECTORY", None)
    os.environ["CADDY_DIRECTORY_CONFIG"] = str(ROOT / "examples/automatic-basic.json")
    sys.path[:0] = [str(ROOT / name) for name in ("", "examples", "deploy", "status")] + [str(net / "scripts")]
    oauth = None
    if args.check_oauth:
        try:
            from oauth_check import check as oauth
        except ImportError:
            parser.error("Install PyJWT and cryptography as described in docs/integration.ja.md")
    with TemporaryDirectory(prefix="directory-lab-", dir="/tmp") as temp:
        run(Path(temp), net, board, caddy, int(match[1]) >= 10, oauth, tunnel)


if __name__ == "__main__":
    main()
