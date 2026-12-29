# Deploying Caddy Directory

[Project overview](../README.md) · [日本語](ja.md) · [Three-project tutorial in Japanese](integration.ja.md)

## Decide what can be public

The dashboard is intended for a single administrator-controlled Caddy instance with a single public domain. Anyone able to read it can see the listed hostnames, service names, representative paths, links, public previews, process and traffic summaries, DNS comparisons and approved jail names. The directory may be cached on visitors' devices. The `restricted` flag replaces a thumbnail with a badge. The host and service rows remain visible.

Only include entries approved for that audience. A hidden probe path is still part of a private operator file. Keep the site profile, Caddy configuration, dial addresses, address lists, logs, credentials, live screenshots and release directories out of source control. Serve **only** the generated `web/` subtree. A `noindex` directive does not control access.

Automatic discovery requires a domain whose Caddy routes **and** landing pages you control. If tenants can publish arbitrary pages, isolate the directory from their sites. The checks below cannot detect an external firewall or an access policy applied by a separate edge proxy.

## Components

| Component | Inputs and privileges | Output |
| --- | --- | --- |
| Caddy | Static files under `/opt/caddy-directory/current/web` and two local HTTP sockets plus the optional preview socket | HTTPS website |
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

### Accounts and logs

| Who | Required access | Check |
| --- | --- | --- |
| Operator | A clean Git tree and a new private directory for site inputs and release staging | `--prepare`, release build, verification and synthetic tests |
| System administrator | Own the installation, service definitions and `0600` credentials under `/etc/caddy-directory` | Install verified files, enable sockets, validate and reload the intended Caddy instance |
| Caddy and status account | Traverse the public root, read the log directory and connect to the source socket (`0600`). The source helper also reads the trusted Caddyfile and every import | Run the [credential-based checks](#inspect-one-label) |
| DNS and optional preview workers | systemd dynamic users with a private feed and the credentials or read-only files in their own units | Inspect the respective socket and service after making a request |

The examples use `caddy:caddy`. Replace both values when selecting another dedicated account. On a fresh host, provision the log directory **before** starting the status worker. Its read-only bind mount is required even if there are no access logs yet. If the directory exists, review ownership and rotation instead of changing shared permissions.

```sh
sudo install -d -o caddy -g caddy -m 0750 /var/log/caddy
sudo -u caddy test -x /var/log/caddy
```

For example, inside the `harbor.example.test` site, use a separate JSON file. This example drops the request and response header objects. Review other recorded fields and local retention separately. Never serve the log directory.

```caddyfile
log {
    output file /var/log/caddy/harbor-access.log
    format filter {
        wrap json
        fields {
            request delete
            resp_headers delete
        }
    }
}
```

For an automatically added host the logger must point to exactly `<log_dir>/<label>-access.log`. The dashboard excludes its own host. The status reader expects numeric `ts`, `status`, `duration` and `size`. Check the file as the configured account without printing its records.

```sh
sudo -u caddy test -r /var/log/caddy/harbor-access.log
sudo -u caddy /usr/bin/python3 -IB - /var/log/caddy/harbor-access.log <<'PY'
import json, sys
with open(sys.argv[1], "rb") as log:
    row = json.loads(log.readline(131073))
if not all(type(row.get(k)) in (float, int) for k in ("ts", "status", "duration", "size")):
    raise SystemExit("Missing numeric access fields")
print("Access fields OK")
PY
```

Run the last check after an ordinary request has produced a record. `記録対象外` means a restricted guide is explicitly excluded by Caddy. An unknown logging setup or `一部欠測` needs review. A newly created log can cover one hour before it covers 24 hours. Rotation, malformed entries and bounded reads also affect coverage. In the manual profile, use `first_entry` only if you know the exact first timestamp and the record is available.

### Optional preview runtime

Skip this section for [the basic automatic profile](../examples/automatic-basic.json). With `"previews": false` omit manual `preview` blocks and the directory's `/previews.json` service row. The packager omits the two preview units. The [site renderer](#render-the-site) omits their proxy. Catalog links, the private feed and DNS still work.

For the [profile with previews](../examples/automatic.json), use a fresh staging area outside the checkout. As the operator, run these commands from the repository root. They require Python 3.12 with venv and pip, network access for the **build** and the host's Chromium shared libraries. On Ubuntu 24.04 check `python3-venv`, `fontconfig`, `fonts-noto-cjk` or another Japanese font, and `libseccomp2`. Review the output of `ldd` for missing libraries. The matching Playwright CLI can list OS dependencies with `install-deps --dry-run chromium`. Have the administrator install missing libraries for the deployment host before running the last check. Chromium and Playwright must match the pins in [requirements.txt](../deploy/requirements.txt).

```sh
(
set -eu
umask 077
inputs=$(mktemp -d)
printf 'Preview staging area %s\n' "$inputs"
runtime="$inputs/browser-runtime"
builder="$inputs/browser-builder"
test ! -e "$runtime" && test ! -e "$builder" || exit 1
python3 -m venv "$builder"
"$builder/bin/python" -m pip install -r deploy/requirements.txt
export PLAYWRIGHT_BROWSERS_PATH="$inputs/browser-download"
"$builder/bin/python" -m playwright install --only-shell chromium
mkdir -p "$runtime/venv/lib/python3.12/site-packages"
"$builder/bin/python" -m pip install --no-compile --target "$runtime/venv/lib/python3.12/site-packages" -r deploy/requirements.txt
set -- "$PLAYWRIGHT_BROWSERS_PATH"/chromium_headless_shell-*/chrome-headless-shell-linux-*/chrome-headless-shell
test "$#" = 1 && test -x "$1" || exit 1
cp -a "$(dirname "$1")" "$runtime/chromium"
ldd "$runtime/chromium/chrome-headless-shell"
fc-list :lang=ja family | head -n 3
python3 -IB deploy/check_preview.py "$runtime"
)
```

The [runtime check](../deploy/check_preview.py) uses the actual [socket-restricting launcher](../server/browser) to render a synthetic Japanese guide as WebP. No live host is contacted during that check. Install only the verified runtime. Set `runtime` to `browser-runtime` inside the printed staging area. For a fresh default installation, the administrator can use

```sh
(
set -eu
: "${runtime:?Set runtime to the verified staging directory}"
test -x "$runtime/chromium/chrome-headless-shell"
sudo mkdir -m 0755 /opt/directory-browser
sudo cp -a "$runtime/." /opt/directory-browser/
sudo chown -R root:root /opt/directory-browser
sudo chmod -R u=rwX,go=rX /opt/directory-browser
)
```

The preview unit mounts this tree read-only under `/opt/caddy-previews`. The service imports packages directly from the staged site-packages directory. It does not invoke the builder's virtual environment. Keep the previous runtime for rollback. Browsers and fonts are never included in the Git release.

## 2. Keep the deployment inputs separate

Run these commands from the checkout as the operator. Start outside a running service with `CREDENTIALS_DIRECTORY` unset. Use a new private directory. Use [automatic-basic.json](../examples/automatic-basic.json) for the first installation. If the preview runtime is ready, substitute [automatic.json](../examples/automatic.json) for the full [sample Caddyfile](../deploy/Caddyfile.example).

```sh
umask 077
inputs=$(mktemp -d)
cp examples/automatic-basic.json "$inputs/site.json"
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
| `previews` | Optional top-level boolean, default `true`. Choose `false` to omit the preview service and its UI requests. |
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

To migrate to automatic inventory, add `caddyfile` to your private site profile. Move nonstandard log basenames and first-entry timestamps into the relevant site entries. An existing `reference.json` still supplies the DNS addresses. The DNS host list is now derived from the profile and approved discoveries. Keep the old credentials for rollback. The new units do not load `scope.json` or `pins.json`. Rebuild and install the new units, then use the [credential-based checks](#inspect-one-label) as the Caddy account.

### Render the site

From the selected profile, generate the directory block outside the source tree. A full file contains global options, so choose the version used for validation and reload. With the stock releases tested here, 2.6.2 and 2.8.4 accept `servers { metrics }` while 2.10.2 and 2.11.2 support a global `metrics` option and warn about the older form.

```sh
caddy version
caddy list-modules | grep -E '^http\.handlers\.(reverse_proxy|file_server)$'
python3 -IB deploy/render_site.py --site-only > "$inputs/directory.caddy"
caddy adapt --adapter caddyfile --config "$inputs/directory.caddy" > /dev/null
```

Use `--site-only` when adding this site to an existing Caddyfile. Enable metrics in the existing global block. On a new instance omit `--site-only` for the older syntax or use `--global-metrics` on the two newer versions above. Validate the complete result as the configured Caddy user with the actual imported paths. The stock example requires no third-party Caddy modules. A private configuration with plugins must use the same modules during adaptation, validation and live operation. The [three-project lab](integration.ja.md) exercises both metrics forms with real Caddy.

## 3. Build and inspect a release

Use a clean checkout with Git. Pick a new destination outside it. The packager runs the synthetic tests on the archived commit, checks generated assets, renders [unit templates](../deploy/units) and records file hashes in `RELEASE.json`. The manifest checks local integrity. Keep the trusted commit ID separately.

```sh
rev=$(git rev-parse HEAD)
stage="$inputs/$rev"
python3 -IB deploy/release.py "$rev" --output "$stage"
python3 -IB deploy/release.py "$rev" --verify "$stage"
systemd-analyze verify "$stage"/units/*.service "$stage"/units/*.socket
caddy adapt --config "$inputs/directory.caddy" --adapter caddyfile > /dev/null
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
sudo systemctl enable --now caddy-catalog.socket caddy-status.socket caddy-dns.socket
if [ -f "$stage/units/caddy-previews.socket" ]; then
  sudo systemctl enable --now caddy-previews.socket
fi
```

If using Fail2ban, also run `sudo systemctl enable --now caddy-jail-counts.socket`. Review the Caddyfile example, merge the site and metrics setting into your own configuration, then validate and reload Caddy using your normal service procedure. Do not replace an unrelated Caddyfile. Ensure the Caddy account can traverse the public root. Keep the edited operator inputs in private storage.

## 4. Verify and maintain the installation

### Inspect one label

After activating the sockets and reloading Caddy, use the installed, trusted release. This automatic-mode example runs a short check as the service user with a private copy of `site.json`. Use the account and group from the profile. The original operator directory and root-owned files can stay private.

```sh
check_directory() {
  sudo systemd-run --quiet --wait --pipe --collect \
    --property=User=caddy --property=Group=caddy \
    --property=LoadCredential=site.json:/etc/caddy-directory/site.json \
    /usr/bin/python3 -IB /opt/caddy-directory/current/status/configure.py "$@"
}
check_directory
check_directory --explain threadpaste
```

In fixed mode add these three properties to the same command before `/usr/bin/python3`. Omit them in automatic mode.

```sh
--property=LoadCredential=scope.json:/etc/caddy-directory/scope.json \
--property=LoadCredential=pins.json:/etc/caddy-directory/pins.json \
--property=LoadCredential=reference.json:/etc/caddy-directory/reference.json \
```

If a service account already has a protected profile, it may run `python3 -IB status/configure.py` with `CADDY_DIRECTORY_CONFIG` set. The credential directory takes priority. Without systemd credentials fixed mode reads the protected files directly or via `sudo -n cat`. Avoid granting sudo to a web account just for this test. The default automatic check uses the output-only socket. Add `--direct` to run the trusted adapter as this user instead. Compare results if imports, permissions or the helper's environment are in doubt.

The full check requires a valid inventory, matching runtime addresses and verified representative paths. `--routes` prints host and path groups **including private routes**. Keep its output on a private terminal. A match just means that at least one representative path in a group was covered.

`--explain LABEL` evaluates one lowercase subdomain label from scratch. It reuses the catalog's checks and only fetches `/` if that label passes the route filters. It prints a fixed code and explanation. No diagnostic endpoint is added to the public site. The result can precede the next cache refresh. Exit status is 0 for `listed`, `listed_restricted` and `manual`. An exclusion or unavailable check returns 1. This command does not check access rights, the runtime address set, previews or DNS.

| Code | Next check |
| --- | --- |
| `listed`, `listed_restricted`, `manual` | Eligible now, eligible with a restricted label, or already in the profile. Run the full check for route drift. |
| `config_mismatch`, `inventory_unavailable` | Compare the saved file and imports with the service's reload path, credentials and static dial addresses. |
| `listener`, `ambiguous_route`, `duplicate`, `not_found` | Check the HTTPS listener, route order and exact hostname. A wildcard, catch-all or overlapping multi-host match stops inspection of **later** candidates. |
| `route_shape`, `shared_target` | Check the file branch, endpoint, server-side access controls and backend reuse. An extra CEL alternative can make the route unrecognizable. |
| `fetch_failed`, `response`, `page_size`, `markup` | Check certificate trust, response time, status 200, anonymous HTML, UTF-8 and the 512 KiB limit. |
| `private_header`, `private_meta`, `consent` | Respect the owner's opt-out. For a restricted guide check both explicit declarations. |
| `heading`, `mcp_title`, `content`, `endpoint` | Check the visible h1, title, body text and an exact endpoint. `管理用 MCP` contains a separate word, `管理用MCP` does not. Even explanatory text like `HTTP 403 Forbidden` can trigger the public-page filter. |

### Verify each layer

| Stage | Where to check | Expected result |
| --- | --- | --- |
| DNS | Operator, `getent ahosts <host>` and the site's DNS panel | Check both A and AAAA against your selected public addresses. The DNS unit requires outgoing HTTPS over IPv4 to `8.8.8.8` and `1.1.1.1`. |
| TLS and guide | On the Caddy host, `curl --noproxy '*' --resolve <host>:443:127.0.0.1 -I https://<host>/` | Valid certificate and anonymous HTML 200. Check public reachability separately. |
| Admin API | Caddy account, `curl --noproxy '*' -fsS -o /dev/null http://127.0.0.1:2019/config/` | Local success without printing the private configuration. Also check `/metrics`. |
| Inventory | Administrator, `check_directory` | Directory available, saved configuration matches in automatic mode, both route and address checks true |
| Published services | Operator, `/`, `/proxies/`, `/status.json` and `/dns.json` | 200, the expected links, recent timestamps and appropriate coverage. A listed guide does not confirm its backend is healthy. |
| Optional services | Administrator, `systemctl status caddy-previews.socket` or `caddy-jail-counts.socket` after a request | Enabled features return the expected images or aggregate counts. Disabled preview routes return 404. |

[tests/public.py](../tests/public.py) is a **live** test with real DNS, TLS and admin API requests. Run `python3 -B tests/public.py` in the matching checkout as a trusted operator with the original private profile selected, access to Caddy and its imports, the correct adapter binary and a writable home directory. The test runs its own direct adaptation. For fixed mode it also needs the review credentials. Use `ffprobe` if previews are enabled. First check access, allow catalog and DNS caches to refresh, and ensure any configured optional services are ready. This test is separate from the offline release checks.

### Update and rollback

When disabling previews, remove the Caddy route and stop and disable the old preview socket and service. Preserve the old unit files and runtime for rollback. Do the same for any retired optional component.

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
