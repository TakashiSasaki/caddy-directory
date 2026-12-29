"""One-way local exporter. Read no request, emit only aggregate integer counts."""

import ast
import ipaddress
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from settings import PUBLIC_JAILS as PUBLIC

# Newly configured names need review before they can become public strings.
CLIENT = ("/usr/bin/python3", "-IB", "/usr/bin/fail2ban-client")


def counts(raw):
    if not raw or len(raw) > 4 * 1024 * 1024:
        raise ValueError
    rows = ast.literal_eval(raw.decode("ascii"))
    if type(rows) is not list or len(rows) > 256:
        raise ValueError
    seen = set()
    addresses = set()
    names = dict.fromkeys(PUBLIC)
    other_jails = other_bans = 0
    for row in rows:
        if type(row) is not dict or len(row) != 1:
            raise ValueError
        name, values = next(iter(row.items()))
        if not isinstance(name, str) or not name or name in seen or type(values) is not list:
            raise ValueError
        seen.add(name)
        current = set()
        for text in values:
            if not isinstance(text, str) or "%" in text:
                raise ValueError
            ip = ipaddress.ip_address(text)
            if ip.version == 6 and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            current.add(ip)
        addresses.update(current)
        if name in names:
            names[name] = len(current)
        else:
            other_jails += 1
            other_bans += len(current)
    return dict(unique=len(addresses), jails=names,
                other_jails=other_jails, other_bans=other_bans)


def main():
    # Closed command list with no jail or address arguments. Keep raw output
    # inside this short-lived process, including on exceptions and timeouts.
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                   stderr=subprocess.DEVNULL, timeout=1.8, check=True,
                   env={"LC_ALL": "C.UTF-8", "PATH": "/usr/bin:/bin"})
    try:
        if subprocess.run((*CLIENT, "ping"), **options).stdout.strip() != b"Server replied: pong":
            return 1
        data = counts(subprocess.run((*CLIENT, "banned"), **options).stdout)
        os.write(1, json.dumps(data, separators=(",", ":")).encode("ascii"))
    except Exception:
        return 1
    return 0


if __name__ == "__main__":
    import settings
    settings.require_live()
    raise SystemExit(main())
