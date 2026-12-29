"""Synthetic route and lifecycle tests. No DNS, MCP, root access or external traffic."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
import json
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / d) for d in ("", "server", "dns", "status")]
import build
import capture
import discovery
import dns_status
import feed
import server
import status

HOST = "demo" + feed.DOMAIN
PAGE = b"""<html><head><title>Demo MCP</title><link rel="stylesheet" href="/style.css">
<link rel="stylesheet" href="https://outside.invalid/x.css"></head>
<body><h1>Demo</h1><code>/mcp</code></body></html>"""
TARGET = "unix//run/demo/sensitive.sock"
CHECK = {"styles": ["/style.css"], "digest": feed.Landing(PAGE).digest}
WEBP = b"RIFF" + bytes(4) + b"WEBP" + bytes(800)
PINS = {target: "old-" + target for rows in build.SITES.values() for target, *_ in rows}
PINS["probe"] = "old-probe"
SCOPE = {"hosts": [n + feed.DOMAIN for n in build.SITES], "upstreams": list(PINS.values()),
         "logs": [n + ".log" for n in build.SITES if n != "directory"]}


def proxy(target):
    return {"handler": "reverse_proxy", "upstreams": [{"dial": target}]}


def candidate():
    return {"terminal": True, "match": [{"host": [HOST]}], "handle": [
        {"handler": "subroute", "routes": [
            {"handle": [{"handler": "headers"}]},
            {"match": [{"expression": {"name": "mcp", "expr": '{http.request.uri} == "/mcp"'}}],
             "handle": [{"handler": "subroute", "routes": [{"handle": [proxy(TARGET)]}]}]},
            {"match": [{"method": ["GET", "HEAD"], "path": ["/", "/style.css", "/app.js"]}],
             "handle": [{"handler": "subroute", "routes": [
                {"handle": [{"handler": "vars", "root": "/private/root"}]},
                {"handle": [{"handler": "file_server"}]}]}]},
            {"handle": [{"handler": "error", "status_code": 404}]}
        ]}
    ]}


def fixture():
    routes = []
    for name, entries in build.SITES.items():
        paths = [(i, p) for i, _, _, p in entries]
        if name in build.PROBE_PATHS:
            paths.append(("probe", build.PROBE_PATHS[name]))
        subroutes = [{"match": [{"path": [p]}], "handle": [proxy(PINS[i])]} for i, p in paths]
        routes.append({"terminal": True, "match": [{"host": [name + feed.DOMAIN]}],
                       "handle": [{"handler": "subroute", "routes": subroutes}]})
    routes.append(candidate())
    return {"apps": {"http": {"servers": {"srv": {
        "listen": [":443"], "routes": routes, "logs": {"logger_names": {HOST: ["demo"]}}
    }}}}, "logging": {"logs": {"demo": {"writer": {
        "output": "file", "filename": "/var/log/caddy/demo-access.log"}}}}}


class Discovery(unittest.TestCase):
    def setUp(self):
        self.now = 1800000000
        self.config = fixture()
        self.routes = self.config["apps"]["http"]["servers"]["srv"]["routes"]
        self.route = self.routes[-1]
        self.branches = self.route["handle"][0]["routes"]
        self.reader = Mock(return_value=self.config)
        self.fetch = Mock(return_value=PAGE)
        self.source = discovery.Catalog(SCOPE, PINS, self.reader, self.fetch, lambda: self.now)

    def refresh(self):
        self.now += discovery.WINDOW
        return self.source.read()

    def test_public_projection_and_checks(self):
        d = self.source.read()
        self.assertTrue(d.verified)
        self.assertIn(HOST, d.hosts)
        self.assertIn(TARGET, d.targets)
        self.assertIn("demo-access.log", d.logs)
        self.assertEqual(d.counts()["automatic"], 1)
        self.assertEqual(d.pages, {"demo": CHECK})
        public = d.html() + json.dumps(d.counts()).encode() + json.dumps(d.pages).encode()
        self.assertIn(('href="https://' + HOST + '/"').encode(), public)
        for secret in (TARGET, "unix//", "/private", "_ready", "/home/", "demo-access.log",
                       "outside.invalid", "old-", "127.0.0.1"):
            self.assertNotIn(secret.encode(), public)
        self.fetch.assert_called_once_with("demo")
        self.config["logging"]["logs"]["demo"]["writer"]["filename"] = "/tmp/demo-access.log"
        self.assertNotIn("demo-access.log", self.refresh().logs)

    def test_lifecycle_and_single_flight(self):
        with ThreadPoolExecutor(max_workers=8) as workers:
            views = list(workers.map(lambda _: self.source.read(), range(24)))
        self.assertTrue(all(x is views[0] for x in views))
        self.reader.assert_called_once()
        self.refresh()
        self.fetch.assert_called_once()
        self.routes.pop()
        self.assertEqual(self.refresh().pages, {})
        self.routes.append(self.route)
        self.assertEqual(self.refresh().pages, {"demo": CHECK})
        self.assertEqual(self.fetch.call_count, 2)
        self.branches[2]["match"][0]["remote_ip"] = {"ranges": ["127.0.0.1"]}
        self.assertEqual(self.refresh().pages, {})
        self.assertEqual(self.fetch.call_count, 2)

    def test_unreviewed_route_is_never_fetched(self):
        def public(host):
            return host["handle"][0]["routes"][2]
        def proxy_route(host):
            return host["handle"][0]["routes"][1]
        for mutate in (
            lambda r: r.update(terminal=False),
            lambda r: r["match"][0].update(host=["*.example.test"]),
            lambda r: r["match"][0].update(host=["demo.example.org"]),
            lambda r: r["match"][0].update(host=["demo.sub.example.test"]),
            lambda r: r["match"][0].update(host=["-bad.example.test"]),
            lambda r: r["match"][0].update(host=[HOST, HOST]),
            lambda r: r["match"][0].update(header={"X-Private": ["yes"]}),
            lambda r: public(r)["match"][0].update(remote_ip={}),
            lambda r: public(r)["match"][0].update(method=["HEAD"]),
            lambda r: public(r).update(handle=[{"handler": "authentication"}, {"handler": "file_server"}]),
            lambda r: public(r).update(handle=[proxy(TARGET)]),
            lambda r: proxy_route(r).update(handle=[proxy("other.example.org:123")]),
            lambda r: proxy_route(r).update(handle=[dict(proxy(TARGET), dynamic_upstreams={".": "x"})]),
            lambda r: proxy_route(r).update(match=[{"expression": 'path("/internal/mcp")'}]),
            lambda r: proxy_route(r).update(match=[{"path": ["/_ready", "/private"]}]),
            lambda r: proxy_route(r).update(match=[{"path": ["/mcp"], "method": ["GET"]}]),
            lambda r: public(r)["handle"][0]["routes"][-1]["handle"][0].update(pass_thru=True),
            lambda r: r["handle"][0]["routes"].insert(0, {"match": [{"path": ["/mcp"]}],
                                                        "handle": [{"handler": "error"}]}),
            lambda r: r["handle"][0]["routes"].insert(0, {"match": [{"not": []}], "handle": [{"handler":"error"}]}),
        ):
            with self.subTest(mutate=mutate):
                self.routes[-1] = deepcopy(self.route)
                mutate(self.routes[-1])
                self.assertFalse(self.refresh().pages)
        self.fetch.assert_not_called()

    def test_domain_isolation_and_ambiguous_listener(self):
        other = deepcopy(self.route)
        other["match"] = [{"host": ["unrelated.example.org"]}]
        self.routes.insert(0, other)
        self.assertTrue(self.source.read().pages)
        servers = self.config["apps"]["http"]["servers"]
        servers["other"] = {"listen": ["127.0.0.1:443"]}
        self.assertFalse(self.refresh().pages)
        del servers["other"]
        servers["srv"]["tls_connection_policies"] = [{"client_authentication": {}}]
        self.assertFalse(self.refresh().pages)
        self.fetch.assert_called_once()

    def test_own_url_as_documentation(self):
        for origin, valid in ((HOST, True), ("another.example.org", False)):
            self.fetch.return_value = PAGE.replace(b"/mcp", ("https://" + origin + "/mcp").encode())
            self.now += discovery.PAGE_AGE
            self.assertEqual(bool(self.refresh().pages), valid)

    def test_page_not_public(self):
        for raw in (
            b"<html>unauthorized</html>",
            PAGE.replace(b"/mcp", b"/secret/mcp"),
            PAGE.replace(b"<h1>", b"<meta name='robots' content='noindex'><h1>"),
            PAGE.replace(b"<h1>", b"<meta hidden name='robots' content='noindex'><h1>"),
            PAGE.replace(b"<h1>", b"<meta name='caddy-directory' content='private'><h1>"),
            PAGE.replace(b"<h1>", b"<form><input type='password'></form><h1>"),
            PAGE.replace(b"Demo</h1>", b"Sign in</h1>"),
            PAGE.replace(b"Demo</h1>", b"</h1>"),
            PAGE.replace(b"Demo</h1>", b"Authentication required</h1>"),
            PAGE.replace(b"<code>", b"<code hidden>"),
            PAGE.replace(b"<code>", b"<code aria-hidden='true'>"),
            PAGE.replace(b"<code>", b"<code style='display: none'>"),
            PAGE.replace(b"/mcp", b"<template><script></script>/mcp</template>"),
            PAGE.replace(b"/mcp", b"").replace(b"</title>", b" /mcp</title>"),
            PAGE.replace(b"Demo MCP", b"Unrelated"),
        ):
            self.fetch.return_value = raw
            self.assertFalse(self.refresh().pages)
        self.fetch.side_effect = TimeoutError()
        self.assertFalse(self.refresh().pages)

    def test_anonymous_request_and_denied_headers(self):
        with patch.object(feed, "LocalHTTPS") as client:
            conn = client.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = PAGE
            headers = Message()
            headers["Content-Type"] = "text/html"
            response.headers = headers
            self.assertEqual(feed.fetch_root("demo"), PAGE)
            conn.request.assert_called_once_with("GET", "/", headers={"Accept-Encoding": "identity"})
            client.assert_called_once_with(HOST, timeout=1.25)
            for key, value in (("Set-Cookie","session=x"), ("WWW-Authenticate","Basic"),
                               ("Refresh","5"), ("Location","https://outside.invalid"),
                               ("X-Robots-Tag","noindex"), ("Cache-Control","private"),
                               ("X-Caddy-Directory","off")):
                headers[key] = value
                with self.assertRaises(ValueError):
                    feed.fetch_root("demo")
                del headers[key]
            response.status = 302
            with self.assertRaises(ValueError):
                feed.fetch_root("demo")
            self.assertEqual(response.read.call_count, 1)

    def test_explain_header_body_and_status_refusals_hide_response_values(self):
        source = discovery.Catalog(SCOPE, PINS, self.reader)
        with patch.object(feed, "LocalHTTPS") as client:
            response = client.return_value.getresponse.return_value
            response.headers = Message()
            response.headers["Content-Type"] = "text/html"
            response.status = 200
            response.headers["X-Caddy-Directory"] = "private-example"
            self.assertEqual(source.explain("demo"), "private_header")
            del response.headers["X-Caddy-Directory"]
            response.status = 401
            self.assertEqual(source.explain("demo"), "response")
            response.read.assert_not_called()
            response.status = 200
            response.read.return_value = b"x" * 524289
            self.assertEqual(source.explain("demo"), "page_size")
            response.read.assert_called_once_with(524289)

    def test_read_error_suppresses_dynamic_content(self):
        self.assertTrue(self.source.read().pages)
        self.reader.side_effect = TimeoutError("sensitive")
        d = self.refresh()
        self.assertFalse(d.pages or d.available or d.verified)
        self.assertNotIn(HOST.encode(), d.html())
        self.assertNotIn(b"sensitive", d.html())
        self.reader.side_effect = None
        self.assertTrue(self.refresh().verified)

    def test_page_expiry_and_changed_root(self):
        self.assertTrue(self.source.read().verified)
        self.fetch.return_value = b"login"
        self.now += discovery.PAGE_AGE
        self.assertFalse(self.source.read().pages)
        self.fetch.return_value = PAGE
        self.assertTrue(self.refresh().pages)
        self.fetch.side_effect = OSError()
        self.branches[2]["handle"][0]["routes"][0]["handle"][0]["root"] = "/replaced"
        self.assertFalse(self.refresh().pages)

    def test_name_and_path_not_taken_from_page_text(self):
        self.fetch.return_value = PAGE.replace(b"Demo MCP", b"Untrusted &lt;img&gt; MCP")
        d = self.source.read()
        self.assertTrue(d.verified)
        self.assertNotIn(b"Untrusted", d.html())

    def test_pinned_target_drift_is_visible(self):
        self.routes[0]["handle"][0]["routes"][0]["handle"][0] = proxy("unknown")
        d = self.source.read()
        self.assertFalse(d.verified)
        self.assertTrue(d.available)
        self.assertNotIn(b"unknown", d.html())

    def test_combined_matcher_deduplicates_one_proxy(self):
        self.branches[1]["match"][0]["expression"]["expr"] += (
            ' || ({http.request.uri} == "/status.json" && {http.request.method} in ["GET", "HEAD"])')
        self.assertEqual(len(self.source.read().additions["demo"]), 1)

    def test_explicit_api_and_css_scope(self):
        self.branches[1]["match"] = [{"path": ["/api/status"]}]
        self.fetch.return_value = PAGE.replace(b"/mcp", b"/api/status").replace(
            b"<head>", b"<head><meta name='caddy-directory' content='public'>"
            b"<link rel='stylesheet' href='/unlisted.css'>")
        d = self.source.read()
        self.assertTrue(d.verified)
        self.assertEqual(d.pages["demo"]["styles"], ["/style.css"])
        self.assertEqual(d.additions["demo"][0][1], "API")

    def test_feed_only_returns_the_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "feed.sock"
            with status.Server(str(path), status.Feed) as writer:
                writer.catalog = self.source
                t = threading.Thread(target=writer.handle_request)
                t.start()
                self.assertEqual(feed.read(path), {"demo": CHECK})
                t.join(timeout=2)
                self.assertFalse(t.is_alive())
            self.assertEqual(feed.read(path), {})
            with self.assertRaises(ValueError):
                feed.read(path, strict=True)

    def test_feed_rejects_untrusted_inputs(self):
        for bad in ({"../bad": CHECK}, {"demo": {"url": "x"}}, {"demo": dict(CHECK, digest="x")},
                    {"demo": dict(CHECK, styles=["https://external.example.org/file.css"])},
                    {"demo": dict(CHECK, styles=["../secret.css"])},
                    {"demo": dict(CHECK, styles=["/mcp"])}, {"demo": dict(CHECK, styles=["/test.css?x"])}):
            with self.assertRaises(ValueError):
                feed.validate(bad)

    def test_dns_rechecks_new_and_removed_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            responses = []
            def lookup(hosts, expected):
                responses.append(set(hosts))
                return {h: {"status": "match"} for h in hosts}
            state = dns_status.Snapshot(dict(SCOPE, expected=["1.1.1.1"], reference_time=self.now),
                                       Path(tmp) / "cache", lookup, lambda: self.now,
                                       lambda: self.source.read().pages)
            self.assertIn(HOST, state.read()["hosts"])
            state.read()
            self.assertEqual(len(responses), 1)
            self.routes.pop()
            self.now += discovery.WINDOW
            self.assertNotIn(HOST, state.read()["hosts"])
            self.assertEqual(len(responses), 2)
            self.routes.append(self.route)
            self.now += discovery.WINDOW
            self.assertIn(HOST, state.read()["hosts"])

    def test_removed_image_hidden_before_next_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            def render(labels, extra):
                yield "demo", WEBP
            cache = server.Cache(Path(tmp), render, clock=lambda:self.now,
                                 additions=lambda:self.source.read().pages)
            self.assertEqual(cache.refresh(), ["demo"])
            self.assertIn("demo", json.loads(cache.manifest())["pages"])
            self.routes.pop()
            self.now += discovery.WINDOW
            self.assertNotIn("demo", json.loads(cache.manifest())["pages"])
            self.assertFalse(cache.allowed("demo", cache.approved()))
            cache.refresh()
            self.assertFalse((Path(tmp) / "demo.webp").exists())

    def test_capture_binds_to_screened_doc_and_stylesheet(self):
        with patch.object(feed, "fetch_root", return_value=PAGE) as get:
            self.assertEqual(capture.asset("demo", "/", CHECK)[1], PAGE)
            get.return_value = b"changed"
            for path in ("/", "/favicon.svg", "/mcp", "/admin", "/app.js"):
                with self.assertRaises(ValueError):
                    capture.asset("demo", path, CHECK)
            self.assertEqual(get.call_count, 2)

    def test_temporary_outage_does_not_purge_or_serve(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Mock(return_value={"demo": CHECK})
            cache = server.Cache(Path(tmp), lambda *_: [("demo", WEBP)],
                                 clock=lambda:self.now, additions=report)
            self.assertEqual(cache.refresh(), ["demo"])
            report.side_effect = ValueError()
            cache.refresh()
            self.assertTrue((Path(tmp) / "demo.webp").is_file())
            self.assertNotIn("demo", json.loads(cache.manifest())["pages"])
            self.assertFalse(cache.allowed("demo", cache.approved()))
            report.side_effect = None
            self.assertEqual(cache.refresh(), [])
            self.assertIn("demo", json.loads(cache.manifest())["pages"])


class AutomaticInventory(unittest.TestCase):
    def setUp(self):
        self.now = 1800000000
        self.config = fixture()
        self.routes = self.config["apps"]["http"]["servers"]["srv"]["routes"]
        self.private = "unix//run/sample/private.sock"
        self.routes[0]["handle"][0]["routes"].append(
            {"match": [{"path": ["/manage/*"]}], "handle": [proxy(self.private)]})
        self.routes.append({"terminal": True, "match": [{"host": ["identity" + feed.DOMAIN]}],
                            "handle": [proxy("unix//run/sample/login.sock")]})
        self.saved = Mock(return_value=discovery.caddy_source.fingerprint(self.config))
        self.fetch = Mock(return_value=PAGE)
        self.source = discovery.Catalog(
            {**SCOPE, "upstreams": []}, None, lambda: self.config, self.fetch, lambda: self.now,
            saved=self.saved)

    def reload(self):
        self.now += discovery.WINDOW
        self.saved.return_value = discovery.caddy_source.fingerprint(self.config)
        return self.source.read()

    def test_explain_checks_exactly_one_approved_host_and_leaves_cache_alone(self):
        self.assertEqual(self.source.explain("demo"), "listed")
        self.fetch.assert_called_once_with("demo")
        self.assertIsNone(self.source.current)
        card = self.source.read()
        self.assertEqual(self.fetch.call_count, 2)
        for page, reason in (
            (PAGE.replace(b"<head>", b'<head><meta name="robots" content="noindex">'), "private_meta"),
            (PAGE.replace(b"Demo MCP", "管理用MCP".encode()), "mcp_title"),
            (PAGE.replace(b"Demo MCP", "管理用 MCP".encode()), "listed"),
            (PAGE.replace(b"<code>", b"HTTP 403 Forbidden<code>"), "content"),
            (PAGE.replace(b"<h1>", b"<div>"), "heading"),
            (PAGE.replace(b"/mcp", b"/internal"), "endpoint"),
            (b"\xff", "markup"),
        ):
            self.fetch.return_value = page
            self.assertEqual(self.source.explain("demo"), reason)
            self.assertIs(card, self.source.read())
        self.fetch.side_effect = TimeoutError("sensitive details")
        self.assertEqual(self.source.explain("demo"), "fetch_failed")
        self.assertEqual(self.source.explain("identity"), "route_shape")
        self.assertNotIn(b"fetch_failed", card.html())
        self.assertNotIn("route_shape", json.dumps(card.counts()))

    def test_explain_barriers_never_probe(self):
        for label in ("", "xn--test", "*.example.test", "demo.example.test", "../demo", "demo/mcp"):
            with self.assertRaises(ValueError):
                self.source.explain(label)
        self.assertEqual(self.source.explain("directory"), "manual")
        self.assertEqual(self.source.explain("absent"), "not_found")
        self.routes.insert(0, {"match": [{"host": ["*" + feed.DOMAIN]}], "handle": []})
        self.assertEqual(self.source.explain("demo"), "config_mismatch")
        self.saved.return_value = discovery.caddy_source.fingerprint(self.config)
        self.assertEqual(self.source.explain("demo"), "ambiguous_route")
        self.routes.pop(0)
        self.routes.append(candidate())
        self.saved.return_value = discovery.caddy_source.fingerprint(self.config)
        self.assertEqual(self.source.explain("demo"), "duplicate")
        self.config["apps"]["http"]["servers"]["other"] = {"listen": [":443"]}
        self.saved.return_value = discovery.caddy_source.fingerprint(self.config)
        self.assertEqual(self.source.explain("demo"), "listener")
        self.saved.side_effect = OSError(self.private)
        self.assertEqual(self.source.explain("demo"), "inventory_unavailable")
        self.fetch.assert_not_called()

    def test_explain_restricted_guide_and_shared_backend(self):
        self.routes[-1]["handle"] = [proxy(TARGET)]
        self.saved.return_value = discovery.caddy_source.fingerprint(self.config)
        self.assertEqual(self.source.explain("demo"), "shared_target")
        self.protected_site()
        self.saved.return_value = discovery.caddy_source.fingerprint(self.config)
        self.assertEqual(self.source.explain("demo"), "listed_restricted")
        self.fetch.return_value = PAGE
        self.assertEqual(self.source.explain("demo"), "consent")
        self.assertFalse(self.source.read().additions)

    def test_unlisted_additions_are_counted_without_publication(self):
        card = self.source.read()
        self.assertTrue(card.verified and card.available and card.configuration_matches)
        self.assertEqual(set(card.targets), set(PINS.values()) | {
            TARGET, self.private, "unix//run/sample/login.sock"})
        self.assertEqual(card.counts()["hosts"], len(build.SITES) + 1)
        self.assertEqual(card.counts()["expected"], len(card.targets))
        self.assertEqual(card.additions.keys(), {"demo"})
        self.assertEqual(card.pages.keys(), {"demo"})
        self.assertNotIn("identity" + feed.DOMAIN, card.hosts)
        self.fetch.assert_called_once_with("demo")
        public = card.html() + json.dumps([card.counts(), card.pages]).encode()
        for item in ("identity.example.test", "/manage/", "unix//", self.saved.return_value):
            self.assertNotIn(item.encode(), public)
        # Same address on another host must count exactly once.
        self.routes[-1]["handle"][0] = proxy(self.private)
        other = self.reload()
        self.assertTrue(other.verified)
        self.assertEqual(len(other.targets), len(card.targets) - 1)
        self.routes.pop()
        self.routes[0]["handle"][0]["routes"].pop()
        self.assertNotIn(self.private, self.reload().targets)

    def test_same_count_different_dial_and_different_path(self):
        initial = self.source.read()
        changed = self.routes[0]["handle"][0]["routes"][-1]
        changed["handle"][0] = proxy("unix//run/sample/replacement.sock")
        self.assertIs(self.source.read(), initial)
        self.saved.assert_called_once()
        self.now += discovery.WINDOW
        d = self.source.read()
        self.assertFalse(d.verified or d.available or d.pages)
        self.assertIs(d.counts()["configuration_matches"], False)
        self.assertNotIn(HOST.encode(), d.html())
        self.assertTrue(self.reload().verified)
        changed["match"][0]["path"] = ["/new-private/*"]
        self.now += discovery.WINDOW
        self.assertIs(self.source.read().configuration_matches, False)
        self.assertTrue(self.reload().verified)
        self.routes[0]["handle"][0]["routes"].pop(0)
        # A stale public path is reported even after both configs agree.
        d = self.reload()
        self.assertTrue(d.configuration_matches)
        self.assertFalse(d.verified)

    def test_source_down_cannot_approve_or_reuse_automatic_hosts(self):
        self.assertTrue(self.source.read().additions)
        self.saved.side_effect = TimeoutError("private")
        self.now += discovery.WINDOW
        d = self.source.read()
        self.assertIsNone(d.counts()["configuration_matches"])
        self.assertFalse(d.available or d.verified or d.targets or d.pages)
        self.assertNotIn(b"private.sock", d.html())
        self.saved.side_effect = None
        self.assertTrue(self.reload().verified)
        self.assertEqual(self.fetch.call_count, 2)

    def test_explicit_certificate_sni_is_not_an_http_request_match(self):
        server = self.config["apps"]["http"]["servers"]["srv"]
        policy = {"match": {"sni": [HOST]}, "certificate_selection": {"any_tag": ["cert0"]}}
        server["tls_connection_policies"] = [policy, {}]
        self.assertIn("demo", self.reload().additions)
        policy["client_authentication"] = {"mode": "require"}
        self.assertEqual(self.reload().additions, {})
        policy["match"]["sni"] = []
        self.assertFalse(self.reload().available)
        del server["tls_connection_policies"]
        self.routes[-1]["match"] = {"sni": [HOST]}
        self.assertFalse(self.reload().available)

    def test_unresolved_upstreams_are_unknown(self):
        for bad in ({"handler":"reverse_proxy", "dynamic_upstreams":{"source":"srv"}},
                    proxy("{request.host}:8000"), proxy(""), proxy(None)):
            with self.subTest(bad=bad):
                self.routes[-1]["handle"] = [bad]
                d = self.reload()
                self.assertFalse(d.available or d.verified or d.additions)
                self.assertIsNone(d.configuration_matches)

    def test_static_pools_and_unnamed_routes(self):
        self.routes.append({"handle": [{"handler":"reverse_proxy",
            "upstreams":[{"dial":self.private},{"dial":"localhost:9000"}]}]})
        self.routes.append({"match":[{"host":["a.example.test","b.example.test"]}],
                            "handle":[proxy("localhost:9010")]})
        self.config["apps"]["http"]["servers"]["srv"]["named_routes"] = {
            "private": {"handle": [proxy("localhost:9020")]}}
        auto = self.reload()
        self.assertTrue(auto.verified)
        self.assertTrue({"localhost:9000","localhost:9010","localhost:9020"} <= set(auto.targets))
        self.assertNotIn(b"localhost", auto.html())

    def test_dynamic_candidate_reusing_existing_upstream_stays_private(self):
        self.routes[0]["handle"][0]["routes"][-1]["handle"] = [proxy(TARGET)]
        snapshot = self.reload()
        self.assertTrue(snapshot.verified)
        self.assertFalse(snapshot.additions)
        self.assertNotIn(HOST.encode(),snapshot.html())

    def test_private_host_can_share_an_address_without_publishing_an_alias(self):
        self.routes[-1]["handle"] = [proxy(TARGET)]
        result = self.reload()
        self.assertTrue(result.verified)
        self.assertFalse(result.additions or result.pages)
        self.assertIn(TARGET, result.targets)

    def protected_site(self):
        self.routes[-1]["handle"] = [proxy(TARGET)]
        self.routes[-2] = candidate()
        routes = self.routes[-2]["handle"][0]["routes"]
        guarded = [{"match": [{"not": [{"remote_ip": {"ranges": ["127.0.0.1"]}}]}],
                    "handle": [{"handler": "static_response", "status_code": 403}]},
                   {"handle": [proxy(TARGET)]}]
        routes[1] = {"match": [{"path": ["/mcp"]}],
                     "handle": [{"handler": "subroute", "routes": guarded}]}
        files = routes[2]["handle"][0]["routes"]
        marker = {"X-Caddy-Directory-Mcp": ["restricted"]}
        files.insert(1, {"handle": [{"handler": "headers", "response": {"set": marker}}]})
        routes[-1] = {"handle": [{"handler": "static_response", "status_code": 404}]}
        routes.insert(1, {"match": [{"path": ["/private/*"]}], "handle": [proxy(TARGET)]})
        self.fetch.return_value = PAGE.replace(
            b"<head>", b'<head><meta name="caddy-directory" content="public">')
        return routes, guarded, files, marker

    def test_explicit_page_on_shared_mcp_is_scoped_to_one_host(self):
        _, _, _, marker = self.protected_site()
        result = self.reload()
        self.fetch.assert_called_once_with("demo")
        self.assertTrue(result.verified and result.configuration_matches)
        self.assertEqual(result.additions, {"demo": [("", "MCP", "DEMO（接続制限）", "/mcp")]})
        self.assertEqual(result.pages["demo"]["styles"], ["/style.css"])
        self.assertEqual(result.targets.count(TARGET), 1)
        for secret in (TARGET, "identity" + feed.DOMAIN, "/private/", "127.0.0.1"):
            self.assertNotIn(secret.encode(), result.html())
        marker.clear()
        self.now += discovery.WINDOW
        self.assertFalse(self.source.read().available)
        self.assertFalse(self.reload().pages)
        self.fetch.assert_called_once()

    def test_explicit_log_exclusion_for_published_guide(self):
        self.protected_site()
        policy = self.config["apps"]["http"]["servers"]["srv"]["logs"]
        policy.clear()
        for skip in ([], HOST, ["*.example.test"], ["other.example.test"]):
            policy["skip_hosts"] = skip
            self.assertNotIn("logs_excluded", self.reload().counts())
        policy["skip_hosts"] = [HOST]
        result = self.reload()
        self.assertTrue(result.verified)
        self.assertIn(HOST, result.hosts)
        self.assertIn("demo", result.additions)
        self.assertNotIn("demo-access.log", result.logs)
        self.assertEqual(result.counts()["logs_excluded"], 1)
        self.assertNotIn(HOST, json.dumps(result.counts()))
        # A missing writer for a configured logger must remain unconfirmed.
        policy["logger_names"] = {HOST: ["missing"]}
        self.assertNotIn("logs_excluded", self.reload().counts())
        policy["logger_names"] = {HOST: ["demo"]}
        policy.pop("skip_hosts")
        restored = self.reload()
        self.assertNotIn("logs_excluded", restored.counts())
        self.assertIn("demo-access.log", restored.logs)

    def test_protected_mcp_requires_matching_document_and_saved_source(self):
        self.protected_site()
        page = self.fetch.return_value
        self.assertNotIn("demo", discovery.candidates(self.config))
        for raw in (PAGE, page.replace(b"MCP", b"Guide"), page.replace(b"/mcp", b"/private/mcp"),
                    page.replace(b"public", b"private"), page.replace(b"<h1>", b"<form><h1>")):
            with self.subTest(raw=raw):
                self.fetch.return_value = raw
                self.assertFalse(self.reload().pages)
        self.assertEqual(self.fetch.call_count, 5)

    def test_ambiguous_protected_mcp_is_never_fetched(self):
        for change in (
            lambda: marker.update({"X-Caddy-Directory-Mcp": ["other"]}),
            lambda: routes[3]["match"][0].update(remote_ip={"ranges": ["127.0.0.1"]}),
            lambda: files[-1]["handle"][0].update(pass_thru=True),
            lambda: routes[1]["match"][0].update(path=["/*"]),
            lambda: routes[1]["match"][0].update(path=["/style.css"]),
            lambda: routes[1]["match"][0].update(path=["/MCP"]),
            lambda: routes[2]["match"][0].update(method=["GET"]),
            lambda: routes.pop(2),
            lambda: routes.insert(1, deepcopy(routes[2])),
            lambda: guarded[0].update(handle=[proxy(TARGET)]),
            lambda: guarded[-1].update(handle=[proxy("outside.example.org:9000")]),
            lambda: guarded[-1]["handle"][0].update(upstreams=[{"dial": TARGET}] * 2),
            lambda: routes.insert(0, routes.pop()),
        ):
            with self.subTest(change=change):
                routes, guarded, files, marker = self.protected_site()
                change()
                self.assertFalse(self.reload().pages)
                self.fetch.assert_not_called()
