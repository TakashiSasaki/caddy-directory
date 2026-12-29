"""Optional local authorization checks using a single ephemeral test issuer."""

from http.server import BaseHTTPRequestHandler
import json
from socketserver import UnixStreamServer
from threading import Thread
import time

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from integration_checks import JSON_HEADERS, require, tools


def check(client, work, fixed_netstate):
    # Only this test knows the private key. Both servers see one public key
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
            common = {"iss": "https://auth.example.test", "sub": "replace-with-owner-sub",
                      "client_id": "directory-lab", "jti": "lab-only", "iat": now - 30, "exp": now + 120}
            catalogs = {}
            for label, scope in (("threadpaste", "threadpaste:admin"), ("netstate", "netstate:read")):
                resource = f"https://{label}.example.test/mcp"
                discovery = "/.well-known/oauth-protected-resource"
                for path in (discovery, discovery + "/mcp"):
                    reply, raw = client.request(label, path)
                    meta = json.loads(raw)
                    require(meta["resource"] == resource and meta["authorization_servers"] == [common["iss"]]
                            and meta["scopes_supported"] == [scope] and "no-store" in reply["Cache-Control"],
                            "Unexpected OAuth metadata")
                    require(not client.request(label, path, method="HEAD")[1], "Expected empty HEAD")
                hdr, _ = client.request(label, "/mcp", 401, method="POST", headers=JSON_HEADERS, body=b"{}")
                challenge = hdr["WWW-Authenticate"]
                require(f'resource_metadata="https://{label}.example.test{discovery}/mcp"' in challenge and
                        f'scope="{scope}"' in challenge, "Wrong OAuth challenge")
                other = "threadpaste" if label == "netstate" else "netstate"
                cases = [({}, 200), ({"sub": "other"}, 403), ({"scope": "unrelated"}, 403),
                         ({"aud": f"https://{other}.example.test/mcp"}, 401), ({"exp": now - 1}, 401)]
                if label == "netstate":
                    cases.append(({"client_id": "unlisted-client"}, 403))
                for change, expected in cases:
                    claims = common | {"aud": resource, "scope": scope} | change
                    token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "lab", "typ": "at+jwt"})
                    if expected == 200:
                        catalogs[label] = tools(client, label, "/mcp", token)
                    else:
                        headers = JSON_HEADERS | {"Authorization": "Bearer " + token}
                        _, raw = client.request(label, "/mcp", expected, method="POST", headers=headers, body=b"{}")
                        require(token.encode() not in raw, "Token echoed")
            # OAuth advertises a consent scope. Input and output schemas,
            # descriptions and permissions must otherwise stay the same.
            netstate = [entry.copy() for entry in catalogs["netstate"]]
            for entry in netstate:
                require(entry.pop("_meta", None) == {
                    "securitySchemes": [{"type": "oauth2", "scopes": ["netstate:read"]}]
                }, "Missing Netstate OAuth scope")
            require(netstate == fixed_netstate, "Fixed and OAuth Netstate tools differ")
        finally:
            issuer.shutdown()
            worker.join(timeout=2)
    print("PASS synthetic OAuth access token, owner, scope, audience and expiration")
    print("PASS Netstate OAuth client allowlist, fixed-token parity and masked route inspection")
    return catalogs["threadpaste"]
