# Deploying Caddy Directory

[Project overview](../README.md) · [日本語](ja.md)

## Decide what can be public

The dashboard is intended for a single administrator-controlled Caddy instance with a single public domain. Anyone able to read it can see the listed hostnames, service names, representative paths, links, public previews, process and traffic summaries, DNS comparisons and approved jail names. The directory may be cached on visitors' devices. The `restricted` flag replaces a thumbnail with a badge. The host and service rows remain visible.

Only include entries approved for that audience. A hidden probe path is still part of a private operator file. Keep the site profile, Caddy configuration, dial addresses, address lists, logs, credentials, live screenshots and release directories out of source control. Serve **only** the generated `web/` subtree. A `noindex` directive does not control access.

Automatic discovery requires a domain whose Caddy routes **and** landing pages you control. If tenants can publish arbitrary pages, isolate the directory from their sites. The checks below cannot detect an external firewall or an access policy applied by a separate edge proxy.

## Components

| Component | Inputs and privileges | Output |
| --- | --- | --- |
| Caddy | Static files under `/opt/caddy-directory/current/web` and three local HTTP sockets | HTTPS website |
| `caddy-status` | Caddy account, loopback admin API, local HTTP/HTTPS, read-only logs | `/status.json`, `/proxies/` and a private feed of approved labels, stylesheet paths and page digests |
| `caddy-dns` | Dynamic user, private feed and expected public addresses | `/dns.json` with counts for A and AAAA queries to Google and Cloudflare over HTTPS |
| `caddy-previews` | Dynamic user, private feed, loopback HTTPS and an isolated browser | `/previews.json` and cached WebP images |
| `caddy-jail-counts@` | Optional short-lived root helper, local Fail2ban client, output-only socket | Aggregates used by `/status.json?view=fail2ban` |

DNS requests disclose the listed hostnames to both resolvers. Raw access records, dial addresses, DNS addresses and banned addresses stay out of the dashboard responses. External sites in links and any public landing-page content need their own review.

## 1. Prepare the host

The example targets Linux with Python 3.12, systemd with socket activation and `LoadCredential`, and Caddy 2 with its admin API on `127.0.0.1:2019` and metrics enabled. Keep this API private. The status process can reach it and should be treated as trusted. Caddy must listen locally on ports 80 and 443 and serve certificates trusted by the host.

- Use a dedicated unprivileged Caddy account. Set `system.account` and `system.group` to match it. The status service reads Caddy JSON access logs named `<label>-access.log` from `system.log_dir`, by default `/var/log/caddy`. Include `ts`, `status`, `duration` and `size`. The directory host itself is excluded from log totals.
- For previews, prepare a read-only directory at `system.preview_dir` (default `/opt/directory-browser`). Provide `venv/lib/python3.12/site-packages/` with the [pinned Python packages](../deploy/requirements.txt) and `chromium/chrome-headless-shell` with its matching browser files, shared libraries and fonts. The unit mounts this tree at `/opt/caddy-previews`. The [launcher](../server/browser) also needs `libseccomp.so.2`. It refuses to start if it can still open IP sockets. The parent supplies reviewed content through Playwright. Discovered pages run with JavaScript disabled.
- For Fail2ban, check that `/usr/bin/python3 -IB /usr/bin/fail2ban-client` supports `ping` and `banned` as root. To omit this feature, leave `jails` empty or absent and do not enable its socket.

## 2. Keep the deployment inputs separate

Run these commands from the checkout, as an operator. Use a new private directory. The minimal example already matches the socket paths in the [sample Caddyfile](../deploy/Caddyfile.example).

```sh
umask 077
inputs=$(mktemp -d)
cp examples/minimal.json "$inputs/site.json"
cp examples/targets.example.json "$inputs/targets.json"
printf '[]\n' > "$inputs/addresses.json"
export CADDY_DIRECTORY_CONFIG="$inputs/site.json"
```

Edit all three files before proceeding. Replace `example.test` with your public DNS domain. Supply a nonempty JSON array of your actual public IPv4 or IPv6 address strings in `addresses.json`. All hosts use this set for comparison. Use `targets.json` to map every unique service and optional probe ID to a distinct, exact Caddy upstream `dial` string. No private addresses belong in public display names.

The [full example](../examples/site.json) and [validator](../settings.py) cover the following fields.

| Field | Meaning |
| --- | --- |
| `domain`, `directory` | Lowercase domain without a trailing dot and the directory's one-label key in `sites` |
| `sites.<label>.services` | One entry per distinct backend with unique `id`, `kind` (`MCP`, `Web` or `API`), public `name` and representative `path`. A final `*` marks a prefix. |
| `preview` | Per-site public thumbnail configuration. Set `title` and explicit paths in `assets`. Optional `aliases` map request paths to approved assets. Enable `javascript` only for reviewed pages. Increment `revision` to refresh cached output after changes. |
| `restricted` | Forbid previews and label the entry as restricted while still displaying the service rows |
| `probe` | Optional shared monitoring target with `id` and a `paths` map by site label. Excluded from displayed service rows. |
| `named_routes` | Map from reviewed Caddy named routes to existing service IDs |
| `jails` | Jail names approved for the aggregate screen. Other jails contribute only combined counts. |
| `header_link`, `history_path` | Optional public HTTPS link and local error history path |
| `system` | Service account and group, log and browser directories, optional extra `hide_dirs` for systemd |

Prepare the private credentials. The output directory must be new. The live services use `CREDENTIALS_DIRECTORY/site.json` in preference to the operator environment variable. Invalid inputs fail closed. With neither source set, building and testing use fixtures and the live services refuse startup.

```sh
python3 -IB status/configure.py --prepare "$inputs/reviewed" \
  --targets "$inputs/targets.json" --addresses "$inputs/addresses.json"
```

## 3. Build and inspect a release

Use a clean checkout with Git. Pick a new destination outside it. The packager runs the synthetic tests on the archived commit, checks generated assets, renders [unit templates](../deploy/units) and records file hashes in `RELEASE.json`. The manifest checks local integrity. Keep the trusted commit ID separately.

```sh
rev=$(git rev-parse HEAD)
stage="$inputs/$rev"
python3 -IB deploy/release.py "$rev" --output "$stage"
python3 -IB deploy/release.py "$rev" --verify "$stage"
systemd-analyze verify "$stage"/units/*.service "$stage"/units/*.socket
caddy adapt --config deploy/Caddyfile.example --adapter caddyfile > /dev/null
```

For a **first installation** on a dedicated host, inspect the rendered units and check that their names and paths are free. Privileged files, the release and its parent directories must be owned by root and unwritable by the web and service accounts. The commands below assume the default paths and no existing installation.

```sh
set -eu
base=/opt/caddy-directory
sudo install -d -m 0700 /etc/caddy-directory
sudo install -m 0600 "$inputs/site.json" "$inputs/reviewed/"*.json /etc/caddy-directory/
sudo install -d -m 0755 "$base/releases"
sudo mkdir "$base/releases/$rev"
sudo cp -R "$stage/." "$base/releases/$rev/"
sudo chown -R root:root "$base/releases/$rev"
sudo chmod -R u=rwX,go=rX "$base/releases/$rev"
sudo ln -s "releases/$rev" "$base/current"
sudo install -m 0644 "$stage"/units/*.socket "$stage"/units/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now caddy-catalog.socket caddy-status.socket caddy-dns.socket caddy-previews.socket
```

If using Fail2ban, also run `sudo systemctl enable --now caddy-jail-counts.socket`. Review the Caddyfile example, merge the site and metrics setting into your own configuration, then validate and reload Caddy using your normal service procedure. Do not replace an unrelated Caddyfile. Ensure the Caddy account can traverse the public root. Keep the edited operator inputs in private storage.

## 4. Verify and maintain the installation

Run `python3 -IB status/configure.py` with the profile still selected. This checks the live catalog against the private baseline, reading the three protected reference files directly or through `sudo -n cat`. A nonzero result calls for review. Check the overview, proxy list, TLS, DNS and, when enabled, jail summaries. `python3 -B tests/public.py` also checks deployed bytes, headers, current upstreams and WebP files on a live installation matching the sample routes. It needs `ffprobe` for images and makes real requests to the published names.

A new dial address on a reviewed hostname raises a mismatch. Compare the live routes locally before revising the inventory. For updates, package a new clean revision, preserve the previous release and profile, verify the new files, install any changed units and switch `current` atomically. Reload systemd if the units changed and restart the affected services so credentials are reread. Roll back the link, credentials and units together if checks fail. Never serve the checkout, unit templates or input directory.

## Discovery

The [classifier](../discovery.py) expects one HTTPS server listening on `:443`. A candidate is an exact, distinct host under the configured domain with a static root page, a recognized exact proxy path, and a single local upstream per path. Ambiguous matching, client authentication, proxied home pages, wildcard proxy paths, unrecognized handlers and shared baseline backends can prevent listing. A loopback HTTP 200 alone is insufficient.

The page must be a small UTF-8 HTML document with a title, a visible heading and a documented endpoint. For example, expose this as the candidate site's static `/` alongside a local reverse proxy for `/api/status`.

```html
<!doctype html>
<html lang="en">
<head>
  <title>Harbor status</title>
  <meta name="caddy-directory" content="public">
</head>
<body><h1>Harbor</h1><p>Read <code>/api/status</code> for service health.</p></body>
</html>
```

An MCP title and a visible `/mcp` endpoint can qualify without the public marker. To opt a candidate out, set `<meta name="caddy-directory" content="private">` or send `X-Caddy-Directory: private` on its root response. Redirects, cookies, login forms, `noindex` and private cache directives also disqualify a page. These checks govern automatic additions. Manually configured entries must be reviewed separately.

Catalog snapshots last 30 seconds. A changed route invalidates the page decision on the next catalog refresh. An unchanged route can reuse a positive page decision for up to five minutes. An unavailable configuration falls back to the reviewed list with a warning. Previews have their own daily cache. Previously distributed pages or images may survive in browser storage.
