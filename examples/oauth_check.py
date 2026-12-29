"""Optional local Threadpaste authorization test with an ephemeral signing key."""

from http.server import BaseHTTPRequestHandler
import json
from socketserver import UnixStreamServer
from threading import Thread
import time

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from integration_checks import JSON_HEADERS, require, tools


def check(client, work):
    # Only this test knows the private key. Threadpaste sees one public key
    # over the fixture's private Unix socket. No external issuer is contacted.
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    public.update(kid="lab", alg="RS256", use="sig")
    data = json.dumps({"keys": [public]}).encode()

    class Keys(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if (self.path != "/.well-known/jwks.json" or self.headers.get("Host") != "auth.example.test"
                    or "Authorization" in self.headers):
                self.send_error(404)
                return
            self.send_response_only(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with UnixStreamServer(str(work / "issuer.sock"), Keys) as issuer:
        worker = Thread(target=issuer.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            now = int(time.time())
            claims = {"iss": "https://auth.example.test", "sub": "replace-with-owner-sub",
                      "aud": "https://threadpaste.example.test/mcp", "scope": "threadpaste:admin",
                      "client_id": "directory-lab", "jti": "lab-only", "iat": now - 30, "exp": now + 120}
            for change, expected in (({}, 200), ({"sub": "other"}, 403), ({"scope": "unrelated"}, 403),
                                     ({"aud": "https://alpha.example.test/mcp"}, 401), ({"exp": now - 1}, 401)):
                token = jwt.encode(claims | change, key, algorithm="RS256", headers={"kid": "lab", "typ": "at+jwt"})
                if expected == 200:
                    catalog = tools(client, "threadpaste", "/mcp", token)
                else:
                    headers = JSON_HEADERS | {"Authorization": "Bearer " + token}
                    _, raw = client.request("threadpaste", "/mcp", expected, method="POST",
                                            headers=headers, body=b"{}")
                    require(token.encode() not in raw, "Token echoed")
        finally:
            issuer.shutdown()
            worker.join(timeout=2)
    print("PASS synthetic OAuth access token, owner, scope, audience and expiration")
    return catalog
