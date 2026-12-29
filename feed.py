"""Local data contract. No API caller supplies a host, asset, path or command."""

import hashlib
import http.client
import json
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urlsplit

from settings import DOMAIN, LABEL

SOCKET = "/run/caddy-directory-feed.sock"
STYLE = re.compile(r"/(?:[a-zA-Z0-9_-]+/){0,2}[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,79}\.css")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_SIZE = 65536
DENIED = re.compile(
    r"\b(?:sign[ -]?in|log[ -]?in|unauthorized|forbidden|access denied|bad gateway|"
    r"password|api[_ -]?key|private key)\b|ログインしてください|"
    r"(?:/home/|/run/user/|\.onion\b|ocid1\.)", re.I
)


def validate(data):
    if not isinstance(data, dict) or len(data) > 64:
        raise ValueError("Invalid additions")
    for label, page in data.items():
        if not LABEL.fullmatch(label) or not isinstance(page, dict) or set(page) != {"styles", "digest"}:
            raise ValueError("Invalid page")
        css = page["styles"]
        if not (isinstance(css, list) and len(css) <= 4 and all(
            isinstance(s, str) and STYLE.fullmatch(s) and ".." not in s for s in css
        ) and DIGEST.fullmatch(page["digest"])):
            raise ValueError("Invalid public resources")
    return data


def read(path=SOCKET, *, strict=False):
    # The socket is a read-only stream. The writer never reads client input.
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            sock.connect(str(path))
            with sock.makefile("rb") as f:
                data = f.read(MAX_SIZE + 1)
            if len(data) <= MAX_SIZE:
                return validate(json.loads(data))
    except (OSError, TypeError, ValueError, RecursionError):
        pass
    if strict:
        raise ValueError("Local catalog unavailable")
    return {}


class LocalHTTPS(http.client.HTTPSConnection):
    """Use the real SNI/Host and certificate from local Caddy. No URL resolver."""

    def connect(self):
        raw = socket.create_connection(("127.0.0.1", 443), timeout=self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class Rejected(ValueError):
    """A fixed local diagnostic. Never put response data in the reason."""


def read_root_response(response):
    """Apply the same bounded response policy to real and loopback test pages."""
    headers = response.headers
    if (any(re.search(r"noindex|none", value, re.I) for value in headers.get_all("X-Robots-Tag", []))
            or any(re.search(r"private", value, re.I) for value in headers.get_all("Cache-Control", []))
            or any(value.strip().lower() != "public" for value in headers.get_all("X-Caddy-Directory", []))):
        raise Rejected("private_header")
    if (response.status != 200 or headers.get_content_type() != "text/html"
            or any(k in headers for k in ("Set-Cookie", "WWW-Authenticate", "Location", "Refresh"))):
        raise Rejected("response")
    raw = response.read(524289)
    if not raw or len(raw) > 524288:
        raise Rejected("page_size")
    return raw


def fetch_root(label):
    if not LABEL.fullmatch(label):
        raise ValueError("Invalid site label")
    conn = LocalHTTPS(label + DOMAIN, timeout=1.25)
    try:
        conn.request("GET", "/", headers={"Accept-Encoding": "identity"})
        return read_root_response(conn.getresponse())
    finally:
        conn.close()


class Landing(HTMLParser):
    """Only use document text as proof. Do not publish arbitrary metadata or URLs."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
            "meta", "param", "source", "track", "wbr"}

    def __init__(self, raw):
        super().__init__()
        self.blocked = self.private = self.explicit = False
        self.title, self.words, self.h1, self.styles = [], [], False, []
        self.hidden = []
        self.in_title = self.in_heading = False
        try:
            self.feed(raw.decode("utf-8"))
            self.close()
        except AssertionError as error:
            raise ValueError("Malformed landing markup") from error
        self.digest = hashlib.sha256(raw).hexdigest()
        self.title = " ".join("".join(self.title).split())
        self.text = " ".join(self.words)
        if self.private:
            raise Rejected("private_meta")
        if self.blocked or DENIED.search(self.title + " " + self.text):
            raise Rejected("content")
        if not self.h1 or not self.title:
            raise Rejected("heading")

    def handle_starttag(self, tag, pairs):
        attr = {k: v or "" for k, v in pairs}
        if tag in ("input", "form", "iframe", "embed", "object", "base"):
            self.blocked = True
        if tag == "meta":
            name = attr.get("name", "").strip().lower()
            value = attr.get("content", "").strip().lower()
            if ((name == "caddy-directory" and value != "public") or
                    (name == "robots" and ("noindex" in value or "none" in value))):
                self.private = True
            if attr.get("http-equiv", "").strip().lower() == "refresh":
                self.blocked = True
        if (self.hidden or tag in ("script", "style", "template", "noscript") or
                "hidden" in attr or attr.get("aria-hidden", "").lower() == "true" or
                re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", attr.get("style", ""), re.I)):
            if tag not in self.VOID:
                self.hidden.append(tag)
            return
        if tag == "h1":
            self.in_heading = True
        elif tag == "title":
            self.in_title = True
        elif tag == "meta" and name == "caddy-directory":
            self.explicit = value == "public"
        elif tag == "link" and "stylesheet" in attr.get("rel", "").lower().split():
            url = urlsplit(attr.get("href", ""))
            path = "/" + url.path.lstrip("/")
            if (not url.scheme and not url.netloc and not url.query and not url.fragment
                    and STYLE.fullmatch(path) and ".." not in path
                    and path not in self.styles and len(self.styles) < 4):
                self.styles.append(path)

    def handle_endtag(self, tag):
        if self.hidden:
            if self.hidden[-1] == tag:
                self.hidden.pop()
            return
        if tag == "h1":
            self.in_heading = False
        if tag == "title":
            self.in_title = False

    def handle_data(self, text):
        if not self.hidden:
            if (self.in_title or self.in_heading) and re.search(
                    r"認証が必要|ログイン|サインイン|authentication required|restricted access", text, re.I):
                self.blocked = True
            if self.in_title:
                self.title.append(text)
            else:
                if self.in_heading and text.strip():
                    self.h1 = True
                self.words.append(text)

    def documents(self, path, label):
        own = re.escape("https://" + label + DOMAIN)
        return bool(re.search(r"(?<![\w./:@-])(?:" + own + r")?" + re.escape(path)
                              + r"(?![\w./?%#-])", self.text))
