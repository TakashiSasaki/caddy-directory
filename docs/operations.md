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
| `caddy-directory-source@` | Optional socket-activated helper, Caddy account, read-only Caddyfile and imports, private network namespace | One digest of the saved HTTP server configuration on a local socket |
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

Run these commands from the checkout, as an operator. Use a new private directory. The [automatic profile](../examples/automatic.json) works with the [sample Caddyfile](../deploy/Caddyfile.example).

```sh
umask 077
inputs=$(mktemp -d)
cp examples/automatic.json "$inputs/site.json"
printf '[]\n' > "$inputs/addresses.json"
export CADDY_DIRECTORY_CONFIG="$inputs/site.json"
```

Edit both files before proceeding. Replace `example.test` with your public DNS domain. Supply a nonempty JSON array of your actual public IPv4 or IPv6 address strings in `addresses.json`. All listed hosts use this set for comparison. Keep private addresses out of public display names.

### Automatic inventory

Point `caddyfile.path` at the **same absolute Caddyfile path** used for reloads. Set `caddyfile.binary` to the trusted Caddy executable with the same modules. The dedicated account must be able to read the configuration and imports and execute that binary. Protect both paths and the profile from untrusted writers. The adapter runs without network access. Set `working_directory` inside `caddyfile` if the service uses a different working directory from the Caddyfile's parent. Set `runtime_directory` if the file uses an XDG runtime directory placeholder. Both fields take absolute paths. The helper supplies a minimal environment and does not inherit arbitrary service secrets. Other required environment substitutions or modules that generate different settings on every adaptation can prevent a match.

On demand, at most once per 30-second catalog window per process, the helper runs `caddy adapt`. Only a digest of the resulting `apps.http.servers` crosses the private socket. Mapping order is ignored, while route order and matchers matter. The status process computes the same digest for the active admin configuration. If the two agree, it extracts all distinct static upstream dial strings, including private handlers, named routes, pools and shared backends, and checks them against `/reverse_proxy/upstreams`. It also checks that each manually displayed service still has a corresponding host and representative path.

The public list has its own admission checks. An added private proxy can increase the upstream count without increasing the number of displayed services. An edit pending reload produces a discrepancy. A missing source, an unresolvable dial placeholder or a dynamic upstream source makes the inventory unavailable. Both conditions suspend automatic additions. The comparison covers HTTP servers only. Simultaneous identical changes to disk and runtime are accepted, so this mode cannot detect an unauthorized change applied to both.

The [full example](../examples/site.json) and [validator](../settings.py) cover the following fields.

| Field | Meaning |
| --- | --- |
| `domain`, `directory` | Lowercase domain without a trailing dot and the directory's one-label key in `sites` |
| `caddyfile` | Optional object with `binary`, `path`, optional `working_directory` and `runtime_directory`. Its presence selects automatic inventory. |
| `sites.<label>.services` | One entry per distinct backend with unique `id`, `kind` (`MCP`, `Web` or `API`), public `name` and representative `path`. A final `*` marks a prefix. |
| `access_log`, `first_entry` | Optional per-site log basename in the configured log directory and Unix timestamp of the first record. Applies to sites other than the directory. |
| `preview` | Per-site public thumbnail configuration. Set `title` and explicit paths in `assets`. Optional `aliases` map request paths to approved assets. Enable `javascript` only for reviewed pages. Increment `revision` to refresh cached output after changes. |
| `restricted` | Forbid previews and label the entry as restricted while still displaying the service rows |
| `probe` | Fixed mode only. Optional shared monitoring target with `id` and `paths` by site label. Excluded from displayed service rows. |
| `named_routes` | Fixed mode only. Map from reviewed Caddy named routes to existing service IDs |
| `jails` | Jail names approved for the aggregate screen. Other jails contribute only combined counts. |
| `header_link`, `history_path` | Optional public HTTPS link and local error history path |
| `system` | Service account and group, log and browser directories, optional extra `hide_dirs` for systemd |

Prepare the private credentials. The output directory must be new. The live services use `CREDENTIALS_DIRECTORY/site.json` in preference to the operator environment variable. Invalid inputs fail closed. With neither source set, building and testing use fixtures and the live services refuse startup.

```sh
python3 -IB status/configure.py --prepare "$inputs/reviewed" --addresses "$inputs/addresses.json"
```

### Fixed inventory and upgrades

For a separate allowlist, omit `caddyfile` as in the [fixed example](../examples/minimal.json). Copy [targets.example.json](../examples/targets.example.json) into your private directory as `targets.json`. Map each service and probe ID to its unique dial string. Add `--targets "$inputs/targets.json"` to the preparation command. This mode consumes `scope.json`, `pins.json` and `reference.json`. It reports unlisted upstreams as discrepancies.

To migrate to automatic inventory, add `caddyfile` to your private site profile. Move nonstandard log basenames and first-entry timestamps into the relevant site entries. An existing `reference.json` still supplies the DNS addresses. The DNS host list is now derived from the profile and approved discoveries. Keep the old credentials for rollback. The new units do not load `scope.json` or `pins.json`. Check `python3 -IB status/configure.py --direct` as the unprivileged Caddy account, rebuild the release and install the new units.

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
if [ -f "$stage/units/caddy-directory-source.socket" ]; then
  sudo systemctl enable --now caddy-directory-source.socket
fi
sudo systemctl enable --now caddy-catalog.socket caddy-status.socket caddy-dns.socket caddy-previews.socket
```

If using Fail2ban, also run `sudo systemctl enable --now caddy-jail-counts.socket`. Review the Caddyfile example, merge the site and metrics setting into your own configuration, then validate and reload Caddy using your normal service procedure. Do not replace an unrelated Caddyfile. Ensure the Caddy account can traverse the public root. Keep the edited operator inputs in private storage.

## 4. Verify and maintain the installation

Run `python3 -IB status/configure.py` with the profile still selected as the Caddy account. Automatic mode uses the output-only socket. `--direct` runs the configured trusted binary locally for troubleshooting. Fixed mode reads the three protected credentials directly or through `sudo -n cat`. A nonzero result calls for review. Use `--routes` only at a private terminal. It prints host and path groups, including private routes. The labels indicate a representative path match for the group, not an access-control decision.

Check the overview, proxy list, TLS, DNS and, when enabled, jail summaries. `python3 -B tests/public.py` also checks deployed bytes, headers, current upstreams and WebP files on a live installation matching the sample routes. It needs `ffprobe` for images and makes real requests to the published names.

For updates, package a new clean revision, preserve the previous release and profile, verify the new files, install any changed units and switch `current` atomically. Reload systemd if the units changed and restart the affected services so credentials are reread. Roll back the link, credentials and units together if checks fail. Never serve the checkout, unit templates or input directory.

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

### Protected MCP with a public guide

In automatic inventory mode, a public guide can appear as **自動検出** with **接続制限** even when its MCP proxy denies some requests or shares a backend with another name. Only enable this for a hostname, guide, preview and exact `/mcp` URL you intend to publish.

1. Keep the existing access checks and exact `handle /mcp` branch. It must end with one local static upstream. Conditional 401 and 403 responses are permitted inside this branch. Keep any private subtrees disjoint from the guide, its files and `/mcp`.
2. Add the following branch inside the same HTTPS site before the final 404. Limit the directory to public files. Set the response header within this branch.

```caddyfile
@guide {
    method GET HEAD
    path / /style.css
}
handle @guide {
    root * /srv/public-guide
    header X-Caddy-Directory-MCP restricted
    file_server
}
```

3. Include `<meta name="caddy-directory" content="public">`, a title containing MCP, a visible heading and visible text documenting `/mcp` on the root page. The guide must be readable without authentication.

For an automatically discovered restricted guide, the dashboard counts a host as excluded from traffic totals when Caddy lists the exact hostname in `logs.skip_hosts` and has no named logger for it. It still checks the host's DNS, TLS and upstream. Missing log files and unrecognized log writers remain unconfirmed.

When another site on the same HTTP server enables access logging, omitting the site-level `log` directive from the guide puts its hostname in `skip_hosts`. A `log` block with `output discard` still creates a logger. With logging enabled on the guide, `log_skip /mcp` skips only that path. Check the server's `logs` object in the output of `caddy adapt --adapter caddyfile --config /path/to/Caddyfile` before reloading. Keep the full output private.

The saved and active HTTP configurations must match. The header declares the intended listing policy. It does not enforce access control. The directory requests the public page and its approved preview stylesheets without making an MCP call. An unmarked alias stays subject to the default shared-backend exclusion, and the backend still counts once in the inventory. To withdraw the guide, set its HTML marker to `private`. Previously cached copies may remain.
