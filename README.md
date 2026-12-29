# Caddy Directory

[日本語で読む](docs/ja.md) · [Deployment guide](docs/operations.md) · [MIT license](LICENSE)

Caddy Directory shows which services a Caddy server publishes and flags differences between the live proxy configuration and a reviewed inventory. It combines a searchable directory, an operations dashboard and an optional Fail2ban summary in a Japanese-language web app.

![A synthetic Caddy directory showing search, filters, DNS, preview images and a newly discovered MCP host](docs/directory.png)

## Try the local demo

Use Python 3.12 and the standard library. From the repository root, run

```sh
python3 -IB examples/demo.py --port 8080
```

Open [the local demo](http://127.0.0.1:8080/) on the same machine. Omit `--port` to pick a free port. Stop with Ctrl+C. The demo needs no admin privileges, Caddy instance, DNS service or browser automation package. Keep `CADDY_DIRECTORY_CONFIG` and `CREDENTIALS_DIRECTORY` unset.

Open **リバースプロキシ** and search for `harbor`. Four hosts come from the [sample profile](examples/site.json). A fifth, `harbor.example.test`, was found by running the real discovery code against a simulated Caddy configuration and a sample landing page. All metrics, addresses, thumbnails and jail counts in this demo are synthetic.

| View | What it shows |
| --- | --- |
| [概要](docs/dashboard.png) | Process age, memory, HTTP redirects, HTTPS, TLS expiry, recent traffic and upstream discrepancies |
| [リバースプロキシ](docs/directory.png) | Searchable MCP, Web and API entries, URL copy buttons, DNS comparisons and landing-page previews |
| [Fail2ban](docs/jails.png) | Current counts by approved jail name and a deduplicated total across jails |

The installable app keeps the last public directory searchable offline. Live status, DNS answers and thumbnails require a connection.

## How a new host appears

1. The status service reads Caddy's active JSON configuration on loopback. It considers exact HTTPS hosts under the configured domain with a static landing page and a recognized local proxy route.
2. It requests only the root page through local Caddy with the candidate hostname and TLS verification. An MCP page must document `/mcp` and identify itself in the title. An explicit public marker also supports documented `/api/status` or `/status.json` routes.
3. Accepted names appear with **自動検出**. The directory checks the live proxy inventory independently. A new backend on an existing reviewed host can produce a warning without publishing its address or adding a new entry.

Discovery runs on demand. The catalog is cached for 30 seconds and accepted pages for up to five minutes. The [deployment guide](docs/operations.md) describes opt-out, caching, limitations and the checks to run before giving the page a public audience.

## Use your own configuration

Start with [a minimal profile](examples/minimal.json) and the matching [Caddyfile example](deploy/Caddyfile.example). Keep real inputs outside the checkout. `CADDY_DIRECTORY_CONFIG` selects a JSON file for operator commands. Services load credentials through systemd. A live service refuses the example domain.

```sh
CADDY_DIRECTORY_CONFIG=examples/minimal.json python3 -IB build.py
CADDY_DIRECTORY_CONFIG=examples/minimal.json python3 -IB build.py --check
```

This builds static files under `web/`. The live directory, status, DNS and thumbnail APIs need the [Linux services](docs/operations.md). Serve only the generated `web/` directory. Review hostnames, service names, paths, optional links, jail names and preview contents as public information.

## Development

```sh
python3 -B -m unittest discover -s tests
```

Tests use fixtures and loopback. Installing Caddy enables extra adapter checks and a disposable HTTP listener on loopback. With Python Playwright and Chromium available, run `python3 -B tests/demo_browser.py` to check all three screens at mobile and desktop widths. Pass `--screenshots docs` to regenerate the images from the local demo. The live checks described in the deployment guide require a configured installation.

[MIT License](LICENSE)
