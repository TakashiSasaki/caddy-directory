"""Load one deployment's catalog. No host configuration is embedded in the package."""

import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent
EXAMPLE = ROOT / "examples" / "site.json"
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
ACCOUNT = re.compile(r"[a-z_][a-z0-9_-]{0,30}")
JAIL = re.compile(r"[a-z][a-z0-9_-]{0,63}")
PATH = re.compile(r"/[A-Za-z0-9._/-]{0,190}")
DEFAULT_SYSTEM = {
    "account": "caddy", "group": "caddy",
    "log_dir": "/var/log/caddy", "preview_dir": "/opt/directory-browser",
}


def check(ok, section):
    if not ok:
        raise ValueError(f"Invalid directory configuration ({section})")


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), "duplicate key")
    return result


def fields(obj, required, optional=()):
    check(isinstance(obj, dict) and set(required) <= set(obj) <= set(required) | set(optional),
          "missing or unknown field")


def matches(pattern, item):
    return isinstance(item, str) and pattern.fullmatch(item) is not None


def hostname(host):
    return (isinstance(host, str) and 3 <= len(host) <= 253 and "." in host and
            all(LABEL.fullmatch(x) for x in host.split(".")) and not host.split(".")[-1].isdigit())


def display(value):
    return isinstance(value, str) and 0 < len(value) <= 160 and value.strip() and value.isprintable()


def path(value):
    return (matches(PATH, value) and "//" not in value and
            not {".", ".."}.intersection(value.split("/")))


def validate_preview(item):
    fields(item, ["title"], ["assets", "revision", "javascript", "online_events", "aliases", "wait_for_number"])
    check(display(item["title"]), "preview title")
    files = item.get("assets", [])
    check(isinstance(files, list) and len(files) <= 32 and
          all(path(p) and p not in {"/", "/mcp", "/previews.json"} and
              not p.startswith(("/mcp/", "/previews/")) for p in files) and
          len(set(files)) == len(files), "preview assets")
    for flag in ("javascript", "online_events"):
        check(type(item.get(flag, False)) is bool, "preview flags")
    revision = item.get("revision", 0)
    check(type(revision) is int and 0 <= revision < 2**31, "preview revision")
    aliases = item.get("aliases", {})
    check(isinstance(aliases, dict) and len(aliases) <= 8 and
          all(path(src) and dest in files for src, dest in aliases.items()), "preview aliases")
    if "wait_for_number" in item:
        check(isinstance(item["wait_for_number"], str) and
              re.fullmatch(r"#[a-zA-Z][a-zA-Z0-9_-]{0,63}", item["wait_for_number"]),
              "preview selector")


def validate(data):
    fields(data, ["domain", "directory", "sites"],
           ["header_link", "history_path", "jails", "system", "probe", "named_routes", "caddyfile", "previews"])
    previews = data.get("previews", True)
    check(type(previews) is bool, "previews flag")
    if "caddyfile" in data:
        source = data["caddyfile"]
        fields(source, ["path", "binary"], ["working_directory", "runtime_directory"])
        for item in source.values():
            check(path(item) and not item.endswith("/"), "Caddyfile source path")
    check(hostname(data["domain"]) and len(data["domain"]) <= 189, "domain")
    sites = data["sites"]
    check(isinstance(sites, dict) and 1 <= len(sites) <= 64 and
          matches(LABEL, data["directory"]) and data["directory"] in sites, "directory label")
    if "header_link" in data:
        link = data["header_link"]
        fields(link, ["label", "url"])
        check(display(link["label"]) and isinstance(link["url"], str) and
              link["url"].isascii() and link["url"].isprintable(), "header link")
        parsed = urlsplit(link["url"])
        check(parsed.scheme == "https" and hostname(parsed.netloc) and
              path(parsed.path or "/") and not parsed.query and not parsed.fragment, "header link URL")
    if "history_path" in data:
        check(path(data["history_path"]), "history path")
    jails = data.get("jails", [])
    check(isinstance(jails, list) and len(jails) <= 12 and
          all(matches(JAIL, x) for x in jails) and len(set(jails)) == len(jails), "jails")
    system = data.get("system", {})
    fields(system, [], [*DEFAULT_SYSTEM, "hide_dirs"])
    for field, item in (DEFAULT_SYSTEM | system).items():
        if field == "hide_dirs":
            check(isinstance(item, list) and len(item) <= 8 and
                  all(path(x) and x != "/" for x in item), "inaccessible directories")
        elif field in ("account", "group"):
            check(matches(ACCOUNT, item) and item != "root", "service account")
        else:
            check(path(item) and item.count("/") >= 2 and not item.endswith("/"), "service paths")
    ids, logs = set(), set()
    for label, spec in sites.items():
        check(matches(LABEL, label), "site label")
        fields(spec, ["services"], ["preview", "restricted", "access_log", "first_entry"])
        if label == data["directory"]:
            check(not {"access_log", "first_entry"}.intersection(spec), "directory log")
        else:
            log = spec.get("access_log", label + "-access.log")
            check(isinstance(log, str) and re.fullmatch(r"[a-z0-9-]{1,128}\.log", log)
                  and log not in logs, "access log basename")
            logs.add(log)
            first = spec.get("first_entry")
            if "first_entry" in spec:
                check(type(first) in (int, float) and 0 < first < 2**53, "first log entry")
        check(type(spec.get("restricted", False)) is bool, "restricted flag")
        if "preview" in spec:
            check(previews and not spec.get("restricted"), "disabled or restricted preview")
            validate_preview(spec["preview"])
        check(isinstance(spec["services"], list) and spec["services"], "service list")
        for row in spec["services"]:
            fields(row, ["id", "kind", "name", "path"])
            check(matches(ID, row["id"]) and row["id"] not in ids, "duplicate or malformed service ID")
            if label == data["directory"] and not previews:
                check(row["path"] != "/previews.json", "disabled preview route")
            ids.add(row["id"])
            check(row["kind"] in ("MCP", "Web", "API") and display(row["name"]), "service name or class")
            check(isinstance(row["path"], str) and path(row["path"].removesuffix("*")), "service path")
    named = data.get("named_routes", {})
    check(isinstance(named, dict) and all(matches(ID, key) and isinstance(target, str) and
          target in ids for key, target in named.items()), "named routes")
    if "probe" in data:
        probe = data["probe"]
        fields(probe, ["id", "paths"])
        check(matches(ID, probe["id"]) and probe["id"] not in ids, "probe ID")
        ids.add(probe["id"])
        check(isinstance(probe["paths"], dict) and probe["paths"] and
              all(k in sites and path(p) for k, p in probe["paths"].items()), "probe paths")
    check(len(ids) <= 128, "service count")
    return data


def load(filename):
    with open(filename, "rb") as f:
        raw = f.read(262145)
    check(len(raw) <= 262144, "size")
    return validate(json.loads(raw, object_pairs_hook=unique))


def configuration():
    credentials = os.environ.get("CREDENTIALS_DIRECTORY")
    if credentials:
        return Path(credentials) / "site.json"
    if "CADDY_DIRECTORY_CONFIG" in os.environ:
        return Path(os.environ["CADDY_DIRECTORY_CONFIG"])
    return None


def require_live():
    if SOURCE is None or SITE["domain"].endswith((".example", ".invalid", ".test", ".localhost")):
        raise ValueError("Provide a real site.json using systemd credentials or CADDY_DIRECTORY_CONFIG")


SOURCE = configuration()
SITE = load(SOURCE if SOURCE is not None else EXAMPLE)
CADDYFILE = SITE.get("caddyfile")
DOMAIN = "." + SITE["domain"]
DIRECTORY = SITE["directory"]
HOST = re.compile(LABEL.pattern + re.escape(DOMAIN))
SYSTEM = DEFAULT_SYSTEM | SITE.get("system", {})
PREVIEWS_ENABLED = SITE.get("previews", True)
PREVIEWS = {name: spec["preview"] for name, spec in SITE["sites"].items() if "preview" in spec}
RESTRICTED = frozenset(name for name, spec in SITE["sites"].items() if spec.get("restricted"))
PUBLIC_JAILS = tuple(SITE.get("jails", []))


def public_scope():
    """The display profile controls log reads. Adapted routes never provide file paths."""
    logs, first = [], {}
    for label, spec in SITE["sites"].items():
        if label == DIRECTORY:
            continue
        log = spec.get("access_log", label + "-access.log")
        logs.append(log)
        if "first_entry" in spec:
            first[log] = spec["first_entry"]
    return {"hosts": sorted(label + DOMAIN for label in SITE["sites"]),
            "logs": sorted(logs), "first_entry": first, "upstreams": []}
