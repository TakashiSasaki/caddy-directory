"""Build a bounded directory from local Caddy, without making a request to MCP.

The upstream inventory is independent of the display rules. Nothing found
in the config is a public label, path, or image until it passes these checks.
"""

import hashlib
import http.client
import json
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from fnmatch import fnmatchcase

import build
import caddy_source
import feed
import settings

WINDOW = 30
PAGE_AGE = 300
MAX_HOSTS = 64
CLASSES = {"/mcp": "MCP", "/api/status": "API", "/status.json": "API"}
SAFE_HANDLERS = {"headers", "encode", "vars", "request_body"}
MCP_EXPR = re.compile(
    r'\s*\{http\.request\.uri\}\s*==\s*"/mcp"\s*'
    r'(?:\|\|\s*\(\{http\.request\.uri\}\s*==\s*"/status\.json"\s*&&\s*'
    r'\{http\.request\.method\}\s+in\s*\[\s*"GET",\s*"HEAD"\s*\]\s*\)\s*)?'
)
# A local target is evidence of a configured route, never a URL to connect to.
DIAL = re.compile(r"(?:(?:127\.0\.0\.1|\[::1\]|localhost):[1-9][0-9]{0,4}|unix//(?:run|var/run)/[a-zA-Z0-9_./-]+)")
IGNORED = (ValueError, OSError, TypeError, KeyError, IndexError, AttributeError,
           OverflowError, RecursionError, http.client.HTTPException)


def exact_host(route):
    matches = route.get("match", [])
    if len(matches) != 1 or set(matches[0]) != {"host"}:
        return None
    names = matches[0]["host"]
    if len(names) == 1 and isinstance(names[0], str) and names[0].endswith(feed.DOMAIN):
        label = names[0][:-len(feed.DOMAIN)]
        if feed.LABEL.fullmatch(label) and not label.startswith("xn--"):
            return label
    return None


def branches(route, depth=0, *, allow_denials=False):
    """Walk only request handlers. Response interceptors and error routes are not sites."""
    if depth > 12:
        raise ValueError("Deep route nesting")
    for h in route.get("handle", ()):
        if h.get("handler") != "subroute":
            yield h
        else:
            for branch in h.get("routes", ()):
                if branch.get("match"):
                    # Only on an explicitly declared MCP path. A conditional
                    # rejection cannot switch the request to a different target.
                    if (allow_denials and len(branch["handle"]) == 1
                            and branch["handle"][0].get("handler") == "static_response"
                            and branch["handle"][0].get("status_code") in (401, 403)):
                        continue
                    raise ValueError("Unresolved nested matcher")
                yield from branches(branch, depth + 1, allow_denials=allow_denials)


@dataclass(frozen=True)
class PublicRoutes:
    static: set
    destinations: dict
    non_files: set
    restricted: bool = False


def local_target(proxy):
    if "dynamic_upstreams" in proxy or len(proxy.get("upstreams", [])) != 1:
        return None
    dial = proxy["upstreams"][0]["dial"]
    return dial if DIAL.fullmatch(dial) and ".." not in dial else None


def declared_landing(routes):
    """An operator can opt in a public file branch next to a protected /mcp."""
    for branch in routes:
        matches = branch.get("match", [])
        if len(matches) != 1 or "/" not in matches[0].get("path", []):
            continue
        handlers = list(branches(branch))
        markers = [v for h in handlers if h["handler"] == "headers"
                   for k, v in h.get("response", {}).get("set", {}).items()
                   if k.lower() == "x-caddy-directory-mcp"]
        if not markers:
            continue
        match = matches[0]
        paths = match["path"]
        if (markers != [["restricted"]] or set(match) != {"method", "path"}
                or set(match["method"]) != {"GET", "HEAD"} or not isinstance(paths, list)
                or not all(settings.path(p) and p.lower() == p and p != "/mcp" for p in paths)
                or any(h["handler"] not in SAFE_HANDLERS for h in handlers[:-1])
                or handlers[-1]["handler"] != "file_server" or handlers[-1].get("pass_thru")):
            raise ValueError("Ambiguous public file declaration")
        return branch, set(paths)
    return None


def restricted_mcp(routes, landing, files):
    """Project only the explicitly documented path, never other paths on its socket."""
    dial = None
    for branch in routes:
        if branch is landing:
            continue
        matches = branch.get("match") or [{}]
        if len(matches) != 1 or set(matches[0]) - {"path"}:
            return None
        paths = matches[0].get("path", [])
        if matches[0]:
            if not isinstance(paths, list) or not paths:
                return None
            # Ignore separate exact paths and literal subtrees only when
            # they cannot affect the static files or the declared endpoint.
            if not all(settings.path(p.removesuffix("*") if p.endswith("/*") else p)
                       and p.lower() == p for p in paths):
                return None
            if not any(fnmatchcase(p, pat) for pat in paths for p in files | {"/mcp"}):
                continue
        handlers = list(branches(branch, allow_denials=paths == ["/mcp"]))
        if all(h["handler"] in SAFE_HANDLERS for h in handlers):
            continue
        if (not paths and dial and branch is routes[-1]
                and len(handlers) == 1 and handlers[0]["handler"] == "static_response"
                and handlers[0].get("status_code") == 404):
            continue
        if (paths != ["/mcp"] or dial or handlers[-1]["handler"] != "reverse_proxy"
                or any(h["handler"] not in SAFE_HANDLERS for h in handlers[:-1])):
            return None
        dial = local_target(handlers[-1])
        if not dial:
            return None
    if dial:
        return PublicRoutes(files, {"/mcp": dial}, set(), restricted=True)


def public_routes(route, *, allow_restricted=False):
    # Accepted shape: exact HTTPS host, one subroute, path/method branches.
    # In particular, never infer public access from HTTP 200 on loopback.
    if route.get("terminal") is not True or len(route["handle"]) != 1:
        return None
    outer = route["handle"][0]
    if outer.get("handler") != "subroute":
        return None
    declaration = declared_landing(outer["routes"])
    if declaration:
        return restricted_mcp(outer["routes"], *declaration) if allow_restricted else None
    static, public, destinations = set(), False, {}
    shadowed, non_files = set(), set()
    for branch in outer["routes"]:
        matches = branch.get("match") or [{}]
        if len(matches) != 1:
            return None
        match = matches[0]
        if set(match) == {"expression"}:
            expression = match["expression"]
            if isinstance(expression, dict):
                if set(expression) - {"name", "expr"}:
                    return None
                expression = expression["expr"]
            if not MCP_EXPR.fullmatch(expression):
                return None
            paths = ["/mcp"]
        else:
            if set(match) - {"path", "method"}:
                return None
            paths = match.get("path", ["/*"])
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
            return None
        methods = match.get("method", ["GET", "POST"])
        if not isinstance(methods, list) or not methods:
            return None
        handlers = list(branches(branch))
        types = [h["handler"] for h in handlers]
        if not types or set(types) <= SAFE_HANDLERS:
            continue
        if "file_server" in types:
            if set(types) - (SAFE_HANDLERS | {"file_server"}) or types[-1] != "file_server":
                return None
            if types.count("file_server") != 1 or handlers[-1].get("pass_thru"):
                return None
            if "GET" not in methods:
                continue
            if "/" in paths or "/*" in paths:
                if public:
                    return None
                public = True
            static.update(p for p in paths if feed.STYLE.fullmatch(p) or p in {"/*", "/favicon.svg"})
            for p in CLASSES:
                if (p in paths or "/*" in paths) and ("POST" if p == "/mcp" else "GET") in methods:
                    shadowed.add(p)
            continue
        if "reverse_proxy" in types:
            if (set(types) - (SAFE_HANDLERS | {"reverse_proxy"}) or types.count("reverse_proxy") != 1
                    or "/" in paths or any("*" in p for p in paths)):
                return None
            dial = local_target(handlers[types.index("reverse_proxy")])
            if not dial:
                return None
            if "GET" in methods:
                non_files.update(paths)
            for path in paths:
                if path in CLASSES:
                    if (path in destinations or path in shadowed or
                            ("POST" if path == "/mcp" else "GET") not in methods):
                        return None
                    destinations[path] = dial
            continue
        # A catch-all deny after a successful static branch is common.
        if (set(types) - {"error", "static_response"} or
                (not public and ("/" in paths or any("*" in p for p in paths)))):
            return None
        for p in CLASSES:
            if p in paths or any("*" in x for x in paths):
                shadowed.add(p)
        non_files.update(paths)
    if not public or not destinations:
        return None
    return PublicRoutes(static - (non_files - {"/*"}), destinations, non_files - {"/*"})


def candidates(config, *, allow_restricted=False, skipped=None):
    # Keep operator diagnostics separate from the public directory and feed.
    # None records a barrier affecting every as-yet unexamined label.
    if skipped is None:
        skipped = {}
    servers = config["apps"]["http"]["servers"]
    result = {}
    https = [s for s in servers.values() if any(
        name.endswith(":443") for name in s.get("listen", ()))]
    if len(https) != 1:
        skipped[None] = "listener"
        return result
    for server in https:
        if (":443" not in server.get("listen", ()) or
                any("client_authentication" in p for p in server.get("tls_connection_policies", ()))):
            skipped[None] = "listener"
            return result
        seen = set()
        for route in server.get("routes", []):
            label = exact_host(route)
            if not label:
                # Exact, distinct domains cannot overlap a directory entry.
                matches = route.get("match", [])
                if (matches and all(isinstance(m.get("host"), list) and m["host"] and
                    all(re.fullmatch(r"[a-z0-9.-]+", h) and not h.endswith(feed.DOMAIN)
                        for h in m["host"]) for m in matches)):
                    continue
                # A catchall, wildcard or a second host matcher can change which
                # of the later routes actually handles a request.
                skipped[None] = "ambiguous_route"
                break
            if label in seen:
                skipped[label] = "duplicate"
                result.pop(label, None)
                continue
            seen.add(label)
            if label in build.SITES:
                continue
            try:
                spec = public_routes(route, allow_restricted=allow_restricted)
            except IGNORED:
                spec = None
            if spec:
                result[label] = (server, spec)
            else:
                skipped[label] = "route_shape"
    return result


def recognize(label, spec, raw):
    static, destinations, non_files = spec.static, spec.destinations, spec.non_files
    page = feed.Landing(raw)
    mcp = re.search(r"(?i)\bMCP\b", page.title)
    if spec.restricted and not page.explicit:
        raise feed.Rejected("consent")
    if (spec.restricted or not page.explicit) and not mcp:
        raise feed.Rejected("mcp_title")
    if not page.explicit and not ("/mcp" in destinations and page.documents("/mcp", label)):
        raise feed.Rejected("endpoint")
    # Derive a display name from the approved subdomain, never from untrusted HTML.
    name = label.upper() if len(label) <= 4 else label.replace("-", " ").title()
    if spec.restricted:
        name += "（接続制限）"
    paths = [p for p in CLASSES if p in destinations and
             (p == "/mcp" and mcp or page.explicit) and page.documents(p, label)]
    rows, addresses = [], []
    for path in paths:
        target = destinations[path]
        if target not in addresses:
            addresses.append(target)
            rows.append(("", CLASSES[path], name, path))
    if not rows:
        raise feed.Rejected("endpoint")
    styles = [p for p in page.styles if p not in non_files and (p in static or "/*" in static)]
    return rows, addresses, {"styles": styles, "digest": page.digest}


def extra_log(config, server, label):
    # Never turn an arbitrary configured path into a file read.
    name = label + "-access.log"
    try:
        (logger,) = server["logs"]["logger_names"][label + feed.DOMAIN]
        writer = config["logging"]["logs"][logger]["writer"]
        if writer["output"] == "file" and writer["filename"] == settings.SYSTEM["log_dir"] + "/" + name:
            return name
    except IGNORED:
        pass
    return None


@dataclass(frozen=True)
class Directory:
    checked: int
    additions: dict
    pages: dict
    logs: tuple
    targets: tuple
    verified: bool
    available: bool
    configuration_matches: bool | None = None
    automatic_inventory: bool = False
    logs_excluded: int = 0

    @property
    def hosts(self):
        return tuple(sorted(n + feed.DOMAIN for n in build.SITES.keys() | self.additions.keys()))

    def counts(self):
        counts = Counter({"MCP": 0, "Web": 0, "API": 0})
        counts.update(row[1] for rows in (build.SITES | self.additions).values() for row in rows)
        result = {"hosts": len(self.hosts), "targets": sum(counts.values()), "kinds": dict(counts),
                  "automatic": len(self.additions), "available": self.available,
                  "checked_at": self.checked, "expected": len(self.targets),
                  "logs": len(self.logs)}
        if self.logs_excluded:
            result["logs_excluded"] = self.logs_excluded
        if self.automatic_inventory:
            result["configuration_matches"] = self.configuration_matches
        return result

    def html(self):
        return build.render(datetime.fromtimestamp(self.checked, UTC), self.additions, self.available).encode()


class Catalog:
    """Single-flight, request-driven snapshots. No timer or writable site directory."""

    def __init__(self, scope, pins, config=build.read_config, fetch=feed.fetch_root, clock=time.time,
                 saved=None):
        expected = build.TARGET_IDS
        if set(scope["hosts"]) != {n + feed.DOMAIN for n in build.SITES}:
            raise ValueError("Mismatch in the public host profile")
        if pins is None:
            if scope["upstreams"] or (saved is None and not settings.CADDYFILE):
                raise ValueError("A saved Caddyfile is required for automatic inventory")
            self.saved = saved if saved is not None else caddy_source.read
        elif (saved is not None or set(pins) != expected or set(pins.values()) != set(scope["upstreams"])
              or len(pins) != len(scope["upstreams"])):
            raise ValueError("Mismatch in the private reviewed baseline")
        else:
            self.saved = None
        self.scope, self.pins = scope, pins
        self.config, self.fetch, self.clock = config, fetch, clock
        self.lock = threading.Lock()
        self.current = None
        self.cache = {}

    def read(self):
        with self.lock:
            now = int(self.clock())
            if self.current and 0 <= now - self.current.checked < WINDOW:
                return self.current
            try:
                config = self.config()
                self.current = self.discover(config, now)
            except IGNORED:
                self.cache.clear()
                self.current = Directory(now, {}, {}, tuple(self.scope["logs"]),
                                         tuple(self.scope["upstreams"]), False, False,
                                         automatic_inventory=self.saved is not None)
            return self.current

    def _plan(self, config, skipped=None):
        configured = None
        reserved = set(self.scope["upstreams"])
        if self.saved is not None:
            # Neither this comparison nor the runtime address check depends
            # on whether an endpoint is eligible for public display.
            if self.saved() != caddy_source.fingerprint(config):
                return None
            configured = build.inventory(config, complete=True)
            # Another host's use of the same backend may be access-controlled.
            # Keep shared dials in the totals without inferring a public alias.
            uses = Counter(dial for _, dial in configured)
            reserved = {dial for host, dial in configured
                        if host in self.scope["hosts"] or uses[dial] > 1}
        found = candidates(config, allow_restricted=configured is not None, skipped=skipped)
        if len(found) + len(build.SITES) > MAX_HOSTS:
            raise ValueError("Too many sites")
        return configured, reserved, found

    @staticmethod
    def _shared(spec, addresses, reserved):
        return bool(set(addresses) & reserved) and not spec.restricted

    def explain(self, label):
        """Fresh operator check of one label. Do not touch the cache or emit raw data."""
        if not feed.LABEL.fullmatch(label) or label.startswith("xn--"):
            raise ValueError("Expected one lowercase site label")
        skipped = {}
        try:
            plan = self._plan(self.config(), skipped)
        except IGNORED:
            return "inventory_unavailable"
        if plan is None:
            return "config_mismatch"
        if label in build.SITES:
            return "manual"
        _, reserved, found = plan
        if label not in found:
            return skipped.get(label, skipped.get(None, "not_found"))
        _, spec = found[label]
        try:
            raw = self.fetch(label)
        except feed.Rejected as error:
            return str(error)
        except IGNORED:
            return "fetch_failed"
        try:
            _, addresses, _ = recognize(label, spec, raw)
        except feed.Rejected as error:
            return str(error)
        except IGNORED:
            return "markup"
        if self._shared(spec, addresses, reserved):
            return "shared_target"
        return "listed_restricted" if spec.restricted else "listed"

    def discover(self, config, now):
        plan = self._plan(config)
        if plan is None:
            self.cache.clear()
            return Directory(now, {}, {}, tuple(self.scope["logs"]), (),
                             False, False, configuration_matches=False, automatic_inventory=True)
        configured, reserved, found = plan
        labels = sorted(found)
        def check(label):
            try:
                server, spec = found[label]
                # Invalidate immediately on a route change, including changes to
                # matchers or root. Neither the route nor the document is retained.
                route = next(r for r in server["routes"] if exact_host(r) == label)
                key = hashlib.sha256(json.dumps(route, sort_keys=True).encode()).digest()
                previous = self.cache.get(label)
                if previous and previous[0] == key and 0 <= now - previous[1] < PAGE_AGE:
                    return previous
                approved = recognize(label, spec, self.fetch(label))
                return key, now, approved
            except IGNORED:
                pass
            return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = dict(zip(labels, pool.map(check, labels)))
        self.cache = {k: v for k, v in results.items() if v}
        additions, pages, extra = {}, {}, []
        logs = list(self.scope["logs"])
        excluded = 0
        for label, (_, _, (rows, addresses, public)) in self.cache.items():
            # Sharing never implies consent. Only the declaring host can
            # publish its own /mcp after the saved config and page agree.
            if self._shared(found[label][1], addresses, reserved):
                continue
            additions[label] = rows
            pages[label] = public
            extra.extend((label + feed.DOMAIN, a) for a in addresses)
            server, spec = found[label]
            name = extra_log(config, server, label)
            if name and name not in logs:
                logs.append(name)
            elif spec.restricted:
                # A public guide can share a host with private management
                # routes. Count only explicit host exclusions in live Caddy.
                policy = server.get("logs")
                if not isinstance(policy, dict):
                    continue
                skip = policy.get("skip_hosts")
                loggers = policy.get("logger_names", {})
                host = label + feed.DOMAIN
                if isinstance(skip, list) and host in skip and isinstance(loggers, dict) and host not in loggers:
                    excluded += 1
        if configured is not None:
            targets = {dial for _, dial in configured}
            # A stale display entry must still be reported, even when the
            # operator saved and reloaded the same change successfully.
            paths = {}
            for (host, _), patterns in configured.items():
                paths.setdefault(host, set()).update(patterns)
            verified = all(any(fnmatchcase(path, pat) for pat in paths.get(label + feed.DOMAIN, ()))
                           for label, rows in build.SITES.items() for _, _, _, path in rows)
        else:
            verified = True
            try:
                build.verify(config, self.pins, extra)
            except IGNORED:
                verified = False
            targets = reserved | {a for _, a in extra}
        return Directory(now, additions, feed.validate(pages), tuple(sorted(logs)),
                         tuple(sorted(targets)), verified, True,
                         configuration_matches=True if configured is not None else None,
                         automatic_inventory=configured is not None, logs_excluded=excluded)
