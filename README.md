# Caddy Directory

[日本語で読む](docs/ja.md) · [Deployment guide](docs/operations.md) · [3サービスの統合チュートリアル](docs/integration.ja.md) · [MIT license](LICENSE)

Caddy Directory shows which services a Caddy server publishes. It can build the upstream inventory directly from Caddy, check it against the saved Caddyfile and flag reload discrepancies. It combines a searchable directory, an operations dashboard and an optional Fail2ban summary in a Japanese-language web app.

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

## Test three services together

With trusted sibling checkouts of [Netstate MCP](https://github.com/TakashiSasaki/netstate-mcp) and [Threadpaste](https://github.com/TakashiSasaki/threadpaste), run the [loopback tutorial](docs/integration.ja.md) as an ordinary Linux user. It uses Python 3.12, Go, OpenSSL and stock Caddy (tested with 2.8.4, 2.10.2 and 2.11.2). Go may download modules on the first build. No public DNS, production credentials, installed services or browser are required.

```sh
python3 -IB examples/integration.py
```

The lab starts both Go applications and Caddy with a disposable certificate, checks the actual admin configuration and authenticated MCP tool lists, serves the live catalog, then runs eight discovery cases and stops. On success it prints `PASS integration complete`. Run it after changes to a landing page or proxy template. The [optional OAuth check](docs/integration.ja.md#任意の-oauth-テスト) uses a temporary signing key for both services. It verifies Netstate’s masked route inspection, Threadpaste’s all-board access and each service’s rejection of tokens for the other audience.

With `tunnel-client` on `PATH`, add [`--check-tunnel`](docs/integration.ja.md#stdio-とトンネルの試験) to test the two native stdio servers with a loopback dev proxy. Combine it with `--check-oauth` to compare all three tool catalogs against HTTPS. The test does not use a hosted tunnel or any saved profile.

## How a new host appears

1. The status service reads Caddy's active JSON configuration on loopback. It considers exact HTTPS hosts under the configured domain with a static landing page and a recognized local proxy route.
2. It requests only the root page through local Caddy with the candidate hostname and TLS verification. An MCP page must document `/mcp` and identify itself in the title. An explicit public marker also supports documented `/api/status` or `/status.json` routes.
3. Accepted names appear with **自動検出**. Inventory checks also cover private routes and services without a public landing page. Their addresses stay private.

Running a protected MCP server with a public guide? The [restricted MCP opt-in](docs/operations.md#protected-mcp-with-a-public-guide) lets the directory show the guide and its documented `/mcp` without listing other hosts or paths on the same backend.

Use the [operator check](docs/operations.md#inspect-one-label) to find out why a candidate is missing. Discovery runs on demand. The catalog is cached for 30 seconds and accepted pages for up to five minutes. The [deployment guide](docs/operations.md) describes opt-out, caching, limitations and the checks to run before giving the page a public audience.

## Use your own configuration

For automatic inventory choose the [basic profile without previews](examples/automatic-basic.json) or the [profile with previews](examples/automatic.json). [Render the matching Caddy site](docs/operations.md#render-the-site) from the same profile. The status service compares the saved and active HTTP configurations, extracts distinct static proxy addresses and checks the running upstream set. Adding an internal route requires only the usual Caddy configuration change and reload. The public directory still uses separate publication rules.

For an independently pinned list of upstreams, use the [fixed inventory profile](examples/minimal.json). Keep real inputs outside the checkout. `CADDY_DIRECTORY_CONFIG` selects a JSON file for operator commands. Services load credentials through systemd. A live service refuses the example domain.

```sh
CADDY_DIRECTORY_CONFIG=examples/automatic.json python3 -IB build.py
CADDY_DIRECTORY_CONFIG=examples/automatic.json python3 -IB build.py --check
```

This builds static files under `web/`. The live directory, status, DNS and thumbnail APIs need the [Linux services](docs/operations.md). Serve only the generated `web/` directory. Review hostnames, service names, paths, optional links, jail names and preview contents as public information.

## Development

```sh
python3 -B -m unittest discover -s tests
```

Tests use fixtures and loopback. Installing Caddy enables extra adapter checks and a disposable HTTP listener on loopback. The restricted guide test uses [`log_skip`](https://caddyserver.com/docs/caddyfile/directives/log_skip) on Caddy 2.8 and later, and `skip_log` on earlier Caddy 2 packages. With Python Playwright and Chromium available, run `python3 -B tests/demo_browser.py` to check all three screens at mobile and desktop widths. Pass `--screenshots docs` to regenerate the images from the local demo. The live checks described in the deployment guide require a configured installation.

[MIT License](LICENSE)
