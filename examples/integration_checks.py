"""Expected HTTPS, MCP and discovery behavior for examples/integration.py."""

from copy import deepcopy
import json
import re

import caddy_source
import discovery
import settings
from verify_web import check_tools, require

JSON_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
PROTOCOL = "2025-11-25"


def tools(client, label, path, token):
    headers = JSON_HEADERS | {"Authorization": "Bearer " + token}

    def rpc(method, params, seq):
        data = {"jsonrpc": "2.0", "method": method, "params": params}
        if seq:
            data["id"] = seq
        reply, raw = client.request(label, path, 200 if seq else 202, method="POST",
                                    headers=headers, body=json.dumps(data))
        require(token.encode() not in raw and "no-store" in reply.get("Cache-Control", ""), "Check private response")
        if not seq:
            return
        result = json.loads(raw)
        require(result.get("id") == seq and "result" in result, f"{label} {method} failed")
        return reply, result["result"]

    info, intro = rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                     "clientInfo": {"name": "directory-lab", "version": "1"}}, 1)
    require(intro["protocolVersion"] == PROTOCOL, "MCP protocol mismatch")
    headers["MCP-Protocol-Version"] = PROTOCOL
    if label == "netstate":
        headers["Mcp-Session-Id"] = info["Mcp-Session-Id"]
        require(headers["Mcp-Session-Id"], "Missing Netstate session")
    try:
        rpc("notifications/initialized", {}, None)
        result = rpc("tools/list", {}, 2)[1]["tools"]
        if label == "netstate":
            check_tools(result, public_lookups=False)
            view = rpc("tools/call", {"name": "net_overview", "arguments": {}}, 3)[1]["structuredContent"]
            require(view["observed"]["display"] == "masked", "Expected a masked HTTP observation")
            args = {"snapshot_id": view["snapshot_id"], "section": "routes", "limit": 1}
            routes = rpc("tools/call", {"name": "net_inspect", "arguments": args}, 4)[1]["structuredContent"]
            require(routes["snapshot_id"] == view["snapshot_id"], "HTTP snapshot not preserved")
        elif path == "/mcp":
            names = {entry["name"] for entry in result}
            require(len(result) == len(names) == 10 and "list_boards" in names, "Expected all-board tools")
            boards = rpc("tools/call", {"name": "list_boards", "arguments": {}}, 3)[1]
            require([row["board_id"] for row in boards["structuredContent"]["boards"]] == ["alpha"],
                    "Unexpected board list")
        else:
            names = {entry["name"] for entry in result}
            require(len(result) == len(names) == 8 and "board_status" in names, "Expected scoped tools")
            board = rpc("tools/call", {"name": "board_status", "arguments": {}}, 3)[1]
            require(board["structuredContent"]["board_id"] == "alpha", "Wrong board")
    finally:
        if label == "netstate":
            client.request(label, path, 204, method="DELETE", headers=headers)
    print("PASS", label, path, len(result), "authenticated tools")
    return result


def https(client, tokens, catalog):
    for name in ("netstate", "threadpaste"):
        headers, body = client.request(name, "/")
        require(headers.get_content_type() == "text/html" and b"/mcp" in body, "Missing guide")
        if name == "threadpaste":
            require(headers.get("X-Caddy-Directory-MCP") == "restricted", "Missing guide declaration")
        client.request(name, "/", method="HEAD")
        reply, _ = client.request(name, "/mcp", 401, method="POST", headers=JSON_HEADERS, body=b"{}")
        require(reply.get("WWW-Authenticate", "").startswith("Bearer"), "Missing authentication challenge")
        client.request(name, "/mcp", 403, method="POST",
                       headers=JSON_HEADERS | {"Origin": "https://alpha.example.test"}, body=b"{}")
        client.request(name, "/mcp/", 404, method="POST", body=b"{}")
        for path in ("/boards.json", "/allowed.caddy", "/token", "/key.pem", "/unknown"):
            client.request(name, path, 404)
    _, metadata = client.request("threadpaste", "/.well-known/oauth-protected-resource/mcp")
    require(json.loads(metadata)["resource"] == "https://threadpaste.example.test/mcp", "Wrong OAuth resource")
    require("一行掲示板".encode() in client.request("alpha", "/")[1], "Missing board")
    for path in ("/mcp", "/bbs/alpha/mcp"):
        client.request("alpha", path, 404, method="POST", body=b"{}")
    scoped = "/bbs/alpha/mcp"
    client.request("threadpaste", scoped, 401, method="POST", headers=JSON_HEADERS, body=b"{}")
    print("PASS guides 200, anonymous MCP 401, browser Origin 403, board management paths 404")
    net = tools(client, "netstate", "/mcp", tokens[0])
    board = tools(client, "threadpaste", scoped, tokens[1])
    client.request("directory", "/previews.json", 404)
    headers, body = client.request("directory", "/proxies/")
    require(headers.get("X-Directory-Page") == "public" and body == catalog.read().html(), "Expected live catalog")
    require(body.count(b'class="discovered"') == 2 and "接続制限".encode() in body, "Check eligibility")
    for hidden in ("/bbs/", "alpha.example.test", "unix//", "issuer.sock", "class=\"thumb\"", *tokens):
        require(hidden.encode() not in body, "Private data or unexpected preview in the directory")
    print("PASS /proxies/ shows Netstate and restricted Threadpaste only as additions")
    return {"netstate": net, "board": board}


def eligibility(live, digest, extra, client):
    """Change one input at a time. No rejected candidate gets a network request."""
    pages = {label: client.fetch(label) for label in ("netstate", "threadpaste")}

    def check(name, reason, *, config=live, saved=digest, page=None, label="threadpaste"):
        data = dict(pages)
        if page is not None:
            data["threadpaste"] = page.encode()
        catalog = discovery.Catalog(settings.public_scope(), None, config=lambda: config,
                                    saved=lambda: saved, fetch=data.__getitem__)
        view = catalog.read()
        available = reason != "config_mismatch"
        expected = set(pages)
        if reason in ("config_mismatch", "ambiguous_route"):
            expected.clear()
        elif not reason.startswith("listed"):
            expected.remove(label)
        require(view.available == view.verified == view.configuration_matches == available, name)
        require(set(view.additions) == expected and "directory.example.test" in view.hosts, name)
        require(catalog.explain(label) == reason, f"{name} diagnostic mismatch")
        print("PASS", name, reason, "additions", ",".join(sorted(expected)) or "-")

    check("combined", "listed_restricted")
    check("config-mismatch", "config_mismatch", saved="0" * 64)
    original = pages["threadpaste"].decode()
    check("private", "private_meta", page=original.replace('content="public"', 'content="private"'))
    for name, title, reason in (("title-adjacent", "管理用MCP", "mcp_title"),
                                ("title-separated", "管理用 MCP", "listed_restricted")):
        check(name, reason, page=re.sub(r"<title>.*?</title>", f"<title>{title}</title>", original))
    check("filtered-word", "content", page=original.replace("</body>", "<p>HTTP 403 Forbidden</p></body>"))
    check("extra-expression", "route_shape", config=extra, saved=caddy_source.fingerprint(extra), label="netstate")
    changed = deepcopy(live)
    (server,) = changed["apps"]["http"]["servers"].values()
    server["routes"].insert(0, {"match": [{"host": ["*.example.test"]}],
                                "handle": [{"handler": "static_response", "status_code": 404}]})
    check("wildcard-first", "ambiguous_route", config=changed, saved=caddy_source.fingerprint(changed))
