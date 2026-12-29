"""Exercise throwaway stdio children behind the local Go dev proxy only."""

from contextlib import contextmanager
import http.client
import json
import os
import signal
import subprocess
import time
from urllib.parse import urlsplit

from integration_checks import PROTOCOL, JSON_HEADERS, require


@contextmanager
def proxy(binary, work, env, role, command):
    # No hosted profile, user credentials, public listener or persistent log.
    # The command consists only of names under our generated /tmp directory.
    metadata = work / (role + ".json")
    args = [binary, "dev", "proxy", "--backend", "go", "--duration", "60s",
            "--mcp-command", command, "--url-file", metadata, "--print-json"]
    with subprocess.Popen(args, cwd=work, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
        try:
            for _ in range(300):
                require(child.poll() is None, f"{role} dev proxy exited; check tunnel-client dev proxy --help")
                try:
                    info = json.loads(metadata.read_bytes())
                    break
                except (FileNotFoundError, json.JSONDecodeError):
                    time.sleep(0.05)
            else:
                raise TimeoutError("Waiting for dev proxy metadata")
            url = urlsplit(info["mcp_url"])
            require(url.scheme == "http" and url.hostname == "127.0.0.1" and url.port and
                    not url.username and not url.password and not url.fragment, "Expected loopback dev proxy")
            yield url
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()


def catalog(entries):
    result = {}
    for entry in entries:
        item = entry.copy()
        # The HTTP server alone can advertise HTTP authentication.
        meta = dict(item.pop("_meta", None) or {})
        meta.pop("securitySchemes", None)
        if meta:
            item["_meta"] = meta
        require(item["name"] not in result, "Duplicate tool")
        result[item["name"]] = item
    return result


def exercise(url, role, expected):
    path = url.path + ("?" + url.query if url.query else "")
    headers = JSON_HEADERS.copy()
    ids = iter(range(1, 20))

    def rpc(method, params, notify=False):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            message["id"] = next(ids)
        conn = http.client.HTTPConnection("127.0.0.1", url.port, timeout=15)
        try:
            conn.request("POST", path, json.dumps(message), headers)
            reply = conn.getresponse()
            raw = reply.read(1 << 20)
            require(reply.status in ((200, 202) if notify else (200,)), f"{role} {method} transport")
            if notify:
                return
            if method == "initialize" and reply.getheader("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = reply.getheader("Mcp-Session-Id")
            data = json.loads(raw)
            require(data.get("id") == message["id"] and "result" in data, f"{role} {method} failed")
            return data["result"]
        finally:
            conn.close()

    def call(name, fields, reject=False):
        result = rpc("tools/call", {"name": name, "arguments": fields})
        require(bool(result.get("isError")) == reject, f"{role} {name} unexpected result")
        if not reject:
            return result["structuredContent"]

    info = rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                              "clientInfo": {"name": "directory-lab", "version": "1"}})
    names = {"netstate": "netstate-mcp", "all": "threadpaste-admin", "board": "threadpaste-alpha"}
    require(info["protocolVersion"] == PROTOCOL and info["serverInfo"]["name"] == names[role],
            "Wrong stdio server or protocol")
    headers["MCP-Protocol-Version"] = PROTOCOL
    rpc("notifications/initialized", {}, notify=True)
    tools = rpc("tools/list", {})
    items = catalog(tools["tools"])
    require(not tools.get("nextCursor") and len(items) == (10 if role == "all" else 8),
            "Unexpected stdio catalog")
    if expected is not None:
        require(items == catalog(expected), f"{role} HTTPS and stdio definitions differ")
    if role == "netstate":
        view = call("net_overview", {})
        require(view["observed"]["display"] == "masked", "Expected masked output")
        detail = call("net_inspect", {"snapshot_id": view["snapshot_id"], "section": "routes", "limit": 1})
        require(detail["snapshot_id"] == view["snapshot_id"], "Snapshot not preserved")
    else:
        if role == "all":
            require([b["board_id"] for b in call("list_boards", {})["boards"]] == ["alpha"], "Board list")
        call("board_status", {"board_id": "missing"}, reject=True)
        status = call("board_status", {"board_id": "alpha"} if role == "all" else {})
        require(status["board_id"] == "alpha", "Unexpected board")
    print("PASS local tunnel stdio", names[role], len(items), "tools",
          "matching HTTPS" if expected is not None else "(add --check-oauth to compare HTTPS)")


def check(tunnel, work, board, env, catalogs):
    commands = {"netstate": f"{work}/netstate-mcp -stdio-profile restricted -topology"}
    for role, example in (("board", "stdio-board.example.json"), ("all", "stdio.example.json")):
        path = work / f"stdio-{role}.json"
        path.write_bytes((board / "deploy" / example).read_bytes())
        commands[role] = f"{work}/threadpaste -mcp-stdio -boards {path}"
    for role, command in commands.items():
        with proxy(tunnel, work, env, role, command) as url:
            exercise(url, role, catalogs.get(role))
