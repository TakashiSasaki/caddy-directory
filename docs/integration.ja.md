# 1台の Linux で Netstate・Threadpaste・Caddy Directory をつなぐ

ネットワーク診断と掲示板管理の MCP に、それぞれ公開用の案内ページを付けます。Caddy Directory の一覧に両方を自動掲載し、Threadpaste には「接続制限」と表示します。案内を閲覧できる人にも、MCP の操作には別途認証を求めます。

まず [ローカル試験](#ローカル試験) だけで動作を確認できます。自分のドメインに設置する場合は [常設する場合](#常設する場合) に進んでください。

| 名前 | ブラウザから見えるもの | MCP クライアントの接続先 |
| --- | --- | --- |
| `directory.example.test` | `/` に概要、`/proxies/` に一覧 | なし |
| `netstate.example.test` | ネットワーク診断の案内と任意の OAuth 認可情報 | `/mcp` に固定の Bearer トークン、任意で Pocket ID OAuth も併用 |
| `threadpaste.example.test` | 管理 MCP の案内と OAuth の認可情報 | `/mcp` に全板用 OAuth、任意で `/bbs/alpha/mcp` に板専用の Bearer トークン |
| `alpha.example.test` | 掲示板の Web 画面 | 管理経路は 404 |

```mermaid
flowchart LR
    Browser["ブラウザ"] -->|HTTPS| Caddy
    Agent["MCP クライアント"] -->|HTTPS と認証| Caddy
    Caddy -->|案内ページ| Files["公開用の静的ファイル"]
    Caddy -->|netstate /mcp| N["Netstate HTTP"]
    Caddy -->|threadpaste 管理経路| A["Threadpaste 管理"]
    Caddy -->|alpha| W["Threadpaste Web"]
    A --> DB[("alpha の DB")]
    W --> DB
    Caddy -->|directory /proxies/| D["Caddy Directory"]
    Saved["保存した Caddyfile"] -->|照合用ハッシュ| D
    D -->|稼働設定を読む| Admin["ローカル管理 API"]
    D -->|候補の案内を GET| Caddy
```

Caddy はホスト名とパスで転送先を選びます。Directory は管理 API と静的な案内ページを読み、MCP には接続しません。MCP の操作権限は各サービスで検証します。図の内部の HTTP 転送には Unix ソケットを使います。

## ローカル試験

### 準備

通常権限の Linux ユーザーで実行します。信頼できるソースと実行ファイルを使ってください。検証したのは Ubuntu 24.04 arm64、Python 3.12.3、Go 1.27.5、OpenSSL 3、標準版 Caddy 2.8.4・2.10.2・2.11.2 です。Git と実行可能な `/tmp` も必要です。基本試験は Python の標準ライブラリだけを使います。Threadpaste の Caddy 用断片が使う `log_skip` と `{args[0]}` のため、この手順では Caddy 2.8 系以降を選びます。

```sh
git --version
python3 --version
go version
openssl version
caddy version
```

次のコマンドは新しい作業ディレクトリに3件を並べ、連携相手を検証した版に固定します。既にチェックアウトが揃っている場合は [実行](#実行) へ進めます。GitHub からの取得、Go のモジュールとツールチェーンの初回取得には通信が必要です。

```sh
set -eu
work=$(mktemp -d)
cd "$work"
for repo in caddy-directory netstate-mcp threadpaste; do
  git clone --single-branch --branch main --no-tags "https://github.com/TakashiSasaki/$repo.git" "$repo"
done
git -C netstate-mcp checkout --detach a172f4ae68131ec3dc5f5e9b31a176fa3b3ad785
git -C threadpaste checkout --detach f403f43717fd01988f7a988e9750b55cb1481e45
git -C caddy-directory rev-parse HEAD
(cd netstate-mcp && go mod download && go mod verify)
(cd threadpaste && go mod download && go mod verify)
cd caddy-directory
```

この文書と同じ版の Caddy Directory を使用します。後日同じ組み合わせに戻せるよう、表示したコミット ID を記録しておきます。

### 実行

```sh
python3 -IB examples/integration.py
```

配置が異なる場合は、次のように各リポジトリと Caddy の場所を明示します。`--caddy` には 標準版の実行ファイルを指定できます。

```sh
python3 -IB examples/integration.py \
  --netstate ../netstate-mcp --threadpaste ../threadpaste \
  --caddy "$(command -v caddy)"
```

[試験プログラム](../examples/integration.py) が両方の Go アプリをビルドし、Caddy と3プロセスを起動します。クライアントは `127.0.0.1` の空きポートへ直接接続し、指定のホスト名で証明書を検証します。試験用の鍵と証明書、トークン、掲示板 DB、ログ、Unix ソケットは所有者専用の一時ディレクトリに作成します。証明書はこの試験のクライアントだけが信頼します。管理 API は試験専用の Unix ソケットを使用します。終了時にプロセスと一時ファイルを片付けます。

### 成功の目安

```text
PASS saved/active HTTP configuration and 5 runtime upstreams
PASS guides 200, anonymous MCP 401, browser Origin 403, board management paths 404
PASS netstate /mcp 8 authenticated tools
PASS threadpaste /bbs/alpha/mcp 8 authenticated tools
PASS /proxies/ shows Netstate and restricted Threadpaste only as additions
...
PASS integration complete
```

- 転送先5件は Directory の状態・DNS、Netstate、Threadpaste 管理・Web です。同じ管理ソケットを複数のパスで使っても1件です。自動掲載は2件で、Web 側の `alpha` や板別管理パスは一覧に出ません。
- Netstate は `-topology` 付きの8ツールです。固定トークンで初期化し、ツール一覧、`net_overview` の伏せ字、同じ `snapshot_id` による `net_inspect` の経路参照とセッション終了を確認します。既定では Netstate の OAuth 認可情報は 404 です。Threadpaste は板別の8ツールと `board_status` で `alpha` を確認します。投稿の作成や変更は行いません。
- 全板管理では `allow_loopback: false`、認可情報の `resource`、未認証の拒否とブラウザの `Origin` 付き要求の拒否を確認します。実際の OAuth 発行元との接続は常設時に別途確認します。全板用の10ツールは [Threadpaste の単体試験](https://github.com/TakashiSasaki/threadpaste/tree/f403f43717fd01988f7a988e9750b55cb1481e45/tests) でも検査できます。
- 一覧は実際の `/proxies/` ハンドラーから取得します。保存した Caddyfile と稼働中の HTTP 設定を先に比較します。掲載判定では試験ポートと5つのソケットを `:443` と `/run` 配下の例に対応付け、別途変換した参照設定との一致も検査します。参照設定は起動しません。
- DNS 問い合わせ、状態とログの集計、プレビュー、公開証明書の発行、systemd への設置、実ネットワークへの試験送信はこのコマンドの対象外です。画面を操作してみたい場合は [架空データのデモ](ja.md#まずローカルで試す) も利用できます。

### 任意の OAuth テスト

Netstate の読み取りと Threadpaste の全板管理を同じ発行元で認可し、Caddy 経由で試します。リポジトリ外の試験用環境から `--check-oauth` を指定します。アプリの運用には下記パッケージは不要です。

```sh
lab=$(mktemp -d)
python3 -m venv "$lab/venv"
"$lab/venv/bin/python" -m pip install 'PyJWT[crypto]==2.15.1' cryptography==51.0.1
"$lab/venv/bin/python" -IB examples/integration.py --check-oauth
```

[試験用の発行元](../examples/oauth_check.py) はメモリ上で毎回新しい鍵を作り、対応する公開鍵を専用の Unix ソケットから渡します。両方の `/.well-known/oauth-protected-resource/mcp` とホスト直下の認可情報、匿名の `/mcp` が返す `WWW-Authenticate` を検査します。

| API | 必要な権限 | 有効なトークンでの確認 |
| --- | --- | --- |
| Netstate | `netstate:read` | 固定トークンと同じ8ツールと伏せ字の経路参照。OAuth 接続では各ツールの `_meta.securitySchemes` に権限が入る |
| Threadpaste | `threadpaste:admin` | 管理用の10ツールを取得し、`list_boards` が `alpha` だけを返す |

両方で、本人と異なる `sub` と権限不足の `scope` は 403、もう一方を指定した `aud` と期限切れは 401 です。Netstate は許可リスト外の `client_id` も 403 にします。成功時は `PASS Netstate OAuth client allowlist, fixed-token parity and masked route inspection` と表示されます。外部発行元でのログイン、認可画面や更新トークンの検査は含みません。

### stdio とトンネルの試験

[Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) の `tunnel-client` があれば、ローカルで stdio の起動とツール呼び出しまで試せます。確認した CLI は 0.0.18 です。`dev proxy` の Go バックエンドと `--mcp-command` を使います。クラウド側のトンネル ID、API キー、既存のプロファイルは使いません。

```sh
tunnel-client --version
tunnel-client dev proxy --help
python3 -IB examples/integration.py --check-tunnel
```

上の [OAuth テスト](#任意の-oauth-テスト) の検証用環境で両方のオプションを指定すると、すべてのツール定義を比較できます。

```sh
"$lab/venv/bin/python" -IB examples/integration.py --check-oauth --check-tunnel
```

```text
PASS local tunnel stdio netstate-mcp 8 tools matching HTTPS
PASS local tunnel stdio threadpaste-alpha 8 tools matching HTTPS
PASS local tunnel stdio threadpaste-admin 10 tools matching HTTPS
```

[試験プログラム](../examples/tunnel_check.py) はサービスごとにローカルプロキシを起動します。ループバックの一時 URL で `initialize` から開始し、プロキシが標準入出力で子プロセスに中継します。親のホームディレクトリと環境変数は試験用に切り替えます。プロキシは各試験の終了時に停止します。中継 URL や実際のネットワーク観測は表示しません。

| 子プロセス | 起動引数 | 確認内容 |
| --- | --- | --- |
| Netstate | `-stdio-profile restricted -topology` | `net_overview` はマスク済み。同じ `snapshot_id` で `net_inspect` により経路を参照できる |
| Threadpaste 板別 | `-mcp-stdio -boards <板別の設定>` | 指定外の板 ID は拒否され、引数なしの `board_status` は `alpha` を返す |
| Threadpaste 全板 | `-mcp-stdio -boards <全板の設定>` | `list_boards` は `alpha` のみ。対象外の ID は拒否され、`board_status` に `alpha` を指定できる |

HTTPS と stdio の `tools/list` を同じ権限同士で照合します。HTTP 認証用の `_meta.securitySchemes` を除き、ツール名、説明、入出力スキーマ、注釈が一致する必要があります。`--check-oauth` を省略したときは、全板用だけ HTTPS との比較を省略し、stdio で 10 件の一覧と実際の操作を確認します。

**実際の接続先を設定する場合**は [Netstate の権限](https://github.com/TakashiSasaki/netstate-mcp/blob/a172f4ae68131ec3dc5f5e9b31a176fa3b3ad785/docs/install.md#トンネルから-stdio-を使う) と [Threadpaste の専用設定](https://github.com/TakashiSasaki/threadpaste/blob/f403f43717fd01988f7a988e9750b55cb1481e45/deploy/README.md#stdio-と-secure-mcp-tunnel) を確認してください。stdio ではトンネルを使える全員が子プロセスの権限を共有します。掲示板では設定変更や管理人投稿も可能です。`require_existing: true` で既存の板だけを開き、管理人の接続に限定してください。

本試験には、クラウド側の接続、利用者の認可、実クライアントのツール一覧の更新は含まれません。実際の利用時は、対象トンネルごとに中継元を一つにして、新しいセッションから上表の照会を繰り返します。stdio だけで運用するときは Caddy の公開経路は不要で、Directory の自動掲載には別途 HTTPS の案内ページと掲載条件が必要です。

### 掲載判定の8ケース

[判定試験](../examples/integration_checks.py) は取得したページまたは設定を1か所ずつ変え、掲載結果と `--explain` の判定コードを照合します。保存設定に差がある場合も、手動登録した Directory は残ります。

| 変更 | 一覧に自動追加されるサイト | 確認するコード |
| --- | --- | --- |
| 変更なし | 両方 | `listed_restricted` |
| 保存設定と稼働設定が相違 | なし | `config_mismatch` |
| Threadpaste の meta に `private` | Netstate | `private_meta` |
| 題名を「管理用MCP」に変更 | Netstate | `mcp_title` |
| 題名を「管理用 MCP」に変更 | 両方 | `listed_restricted` |
| 本文に `HTTP 403 Forbidden` | Netstate | `content` |
| Netstate の条件式に `/oauth/mcp` を追加 | Threadpaste | `route_shape` |
| 先頭に同じドメインのワイルドカード | なし | `ambiguous_route` |

新しいサイトを追加するときは、公開してよい案内と経路を先に決めます。認証を外したり非公開指定を消したりして判定に合わせると、公開範囲が変わります。個別の理由は [判定コード表](operations.md#inspect-one-label) で確認できます。

## 常設する場合

ここからは専用ホストへの新規設置例です。先の試験はここにある DNS、OS ユーザー、証明書、サービスを変更しません。既存のサイトに追加する場合は現在のユニット、設定、データ、復旧手順を先に確認します。

### 実行ユーザーと配置

この例では専用の一般ユーザー `bbs` と同名のグループを用意し、ホームを `/home/bbs` とします。Caddy と2つの管理用バックエンドは同じ UID を使います。このユーザーのプロセスは所有者専用の管理ソケットへ接続できるので、信頼できる同一運営者のサービスだけを置いてください。管理用 SSH 鍵や他の利用者のアプリは分けます。

| 担当 | 実行者と主な配置 | 更新時の操作 |
| --- | --- | --- |
| Caddy | システムサービスの `User=bbs`、`Group=bbs`。`/etc/caddy/Caddyfile` と import 先を読む | OS 管理者が設定を検証し `sudo systemctl reload caddy.service` |
| Netstate HTTP | `bbs` のユーザーサービス。`~/.config/netstate-mcp/{http.env,http.token}` と任意の `oauth.json`、`/opt/netstate-mcp/current` | `systemctl --user restart netstate-http.service` |
| Threadpaste 管理 | `bbs` のユーザーサービス。`~/.config/threadpaste/boards.json` と必要な板別トークン | `systemctl --user restart threadpaste-admin.service` |
| Threadpaste Web | システムサービスの `bbs`。`~/.config/threadpaste-web/boards.json`。両プロセスは `~/.local/state/threadpaste/boards` の同じ DB を使う | `sudo systemctl restart threadpaste-web@bbs.service` |
| Directory | 運用者が Git から作成、OS 管理者が `/opt/caddy-directory/current` と root 専用の `/etc/caddy-directory/` に配置。状態取得・照合は `bbs`、DNS と任意の画像生成は動的ユーザー | 設定を変えたサービスを再起動し、照合と公開範囲を再検査 |

管理用ソケットはそれぞれ `/run/user/<UID>/netstate-http/mcp.sock` と `/run/user/<UID>/threadpaste-admin/mcp.sock` で、親は 0700、本体は 0600 です。Web 用の `/run/threadpaste-web-bbs/web.sock` は親 0750、本体 0660 です。別のユーザーに Web 用グループを付けても、管理用ソケットには接続できません。Caddy のサービス設定で `/run/user/<UID>` が隠れていないか確認します。

### 先に起動するもの

1. **OS 管理者**が4ホストの DNS と 80・443 番の到達性、証明書の保存先、Caddy の起動ユーザー、ローカル管理 API `127.0.0.1:2019`、`/var/log/caddy` の所有者を確認します。管理 API は外部へ公開しません。ログイン前から起動するには `sudo loginctl enable-linger bbs` を使い、`loginctl show-user bbs -p Linger` を確認します。
2. **ビルド担当者と OS 管理者**が [Netstate の HTTP 専用配布手順](https://github.com/TakashiSasaki/netstate-mcp/blob/a172f4ae68131ec3dc5f5e9b31a176fa3b3ad785/docs/https.md#収集サービスを使わず-http-だけ配布する) で `--stage-http` を使って配置します。**bbs** で同じ文書の「導入例」に進み、実際のホスト名、トークンとユーザーユニットを用意して起動します。必要なら [Netstate の Pocket ID 設定](https://github.com/TakashiSasaki/netstate-mcp/blob/a172f4ae68131ec3dc5f5e9b31a176fa3b3ad785/docs/oauth.md) に従い、`netstate:read`、本人の `sub` と利用する `client_id` を設定します。HTTP 専用の最小構成で別ホストの発行元を使う場合は、署名鍵の取得に必要な通信も許可します。Caddy の設定と再読み込みは後でまとめて行います。
3. **bbs と OS 管理者**が [Threadpaste の分離設置手順](https://github.com/TakashiSasaki/threadpaste/blob/f403f43717fd01988f7a988e9750b55cb1481e45/deploy/README.md#web-と管理-mcp-を分離して設置する) に従い、Web 用と管理用の2ファイルを用意します。Web 側の `web_hosts` は掲示板の名前1件とし、文字だけで始める場合は `svg_icon` と `pwa_hosts` を省きます。管理側の `admin_host`、OAuth の `issuer`、`subject`、検証鍵の取得方法を設定し、`allow_loopback` は `false` にします。板別接続も使う場合は起動前に `alpha` の `admin` を `true` にして `alpha.token` を作成します。Web と管理を起動後、[案内用の4ファイル](https://github.com/TakashiSasaki/threadpaste/blob/f403f43717fd01988f7a988e9750b55cb1481e45/deploy/README.md#管理-mcp-の案内ページ) と Caddy 断片を配置します。
4. **運用者**が [Directory の初期設定](operations.md#2-keep-the-deployment-inputs-separate) に従い、[画像なしの設定例](../examples/automatic-basic.json) をリポジトリの外へコピーします。`domain`、`caddyfile.binary`、`caddyfile.path` と DNS 照合アドレスを実環境に合わせ、トップレベルに `"system": {"account": "bbs", "group": "bbs", "log_dir": "/var/log/caddy"}` を追加します。`sites` には `directory` だけを残します。`--prepare` と [配布物の検証](operations.md#3-build-and-inspect-a-release) を行い、**OS 管理者**がユニットを設置してソケットを有効にします。

### 3件の設定を1つの Caddy に取り込む

以下は `caddy-directory` ディレクトリで、前項の Directory 用 `inputs` と `CADDY_DIRECTORY_CONFIG` を保持した運用者が実行します。`site.json` は英小文字の実ドメインに置き換えてください。`.test` はローカルの説明用です。`bbs` の UID は機械ごとに異なります。

```sh
set -eu
umask 077
: "${inputs:?Set inputs to your private staging directory}"
export CADDY_DIRECTORY_CONFIG="$inputs/site.json"
domain=$(python3 -IB -c 'import json,sys; print(json.load(open(sys.argv[1]))["domain"])' "$CADDY_DIRECTORY_CONFIG")
uid=$(id -u bbs)
python3 -IB deploy/render_site.py --site-only > "$inputs/directory.caddy"
python3 -IB ../netstate-mcp/scripts/render_caddy.py \
  --host "netstate.$domain" \
  --socket "/run/user/$uid/netstate-http/mcp.sock" \
  --log /var/log/caddy/netstate-access.log > "$inputs/netstate.caddy"
sed -e "s/example\.test/$domain/g" -e "s|/run/user/1000/|/run/user/$uid/|g" \
  examples/Caddyfile.threadpaste.example > "$inputs/threadpaste.caddy"
```

[Threadpaste 断片](../examples/Caddyfile.threadpaste.example) の管理経路は `/etc/threadpaste/allowed.caddy` を参照します。Caddy が読める場所に、実際に許可する接続元だけを `remote_ip` 行で設定してください。全板用だけの場合は `admin.caddy` の import を省きます。公開案内の `landing.caddy` は掲載を希望する場合だけ残します。最後の `handle` で未定義のパスを 404 にします。

生成した3ファイルを確認し、管理者が root 所有、グループ `bbs`、モード 0640 で `/etc/caddy/sites/` に設置します。既存の Caddyfile に統合する場合、グローバルブロックは1つにまとめます。新規の例は次の通りです。

```caddyfile
{
    metrics
}

import /etc/caddy/sites/directory.caddy
import /etc/caddy/sites/netstate.caddy
import /etc/caddy/sites/threadpaste.caddy
```

上は Caddy 2.10.2、2.11.2 用です。2.8.4 では先頭のブロックを次の形にします。

```caddyfile
{
    servers {
        metrics
    }
}
```

管理者は、実際にサービスが使う Caddy バイナリと設定ファイルで検証した後に反映します。次は `/usr/bin/caddy` を使うシステムサービスの例です。

```sh
sudo -u bbs /usr/bin/caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile
sudo systemctl reload caddy.service
sudo systemctl is-active caddy.service caddy-directory-source.socket caddy-status.socket caddy-dns.socket
```

保存設定との照合には、同じ絶対パスと import 先が必要です。Caddy は設定ファイルのパスを `file_server` の非公開対象に含めることがあり、別名のコピーから変換すると内容が同じでも照合結果が変わります。上流の動的解決やサービス固有の環境変数を使う場合は [自動照合の前提](operations.md#automatic-inventory) も確認してください。

### 公開後の確認と切り分け

運用者は自分の設定に置き換えた `domain` を使い、Threadpaste の許可元から実行します。認証情報は不要です。

```sh
: "${domain:?Set domain to the deployed domain}"
for label in netstate threadpaste; do
  curl -sS -o /dev/null -w "$label guide %{http_code}\n" "https://$label.$domain/"
  curl -sS -o /dev/null -w "$label MCP %{http_code}\n" -X POST "https://$label.$domain/mcp"
done
curl -sS -o /dev/null -w 'board %{http_code}\n' -X POST "https://alpha.$domain/mcp"
curl -fsS -o /dev/null "https://directory.$domain/proxies/"
```

| 見えた結果 | 次に確認すること |
| --- | --- |
| 案内が 200、未認証の MCP が 401、掲示板の管理経路が 404 | 意図した分離です。認証付きの確認へ進みます。 |
| 管理用 MCP が 403 | 許可した接続元か、ブラウザの `Origin` が付いていないかを確認します。許可外からの拒否は想定どおりです。 |
| 502 | ユニットの起動状態、実際の UID、ソケットのパスと親ディレクトリの通過権限を確認します。 |
| 管理 API が 503 | Threadpaste では発行元の検証鍵取得経路、ソケット権限、HTTPS を使う場合の `RestrictAddressFamilies` を確認します。 |
| 一覧に案内が出ない | 管理者が [`check_directory` 関数](operations.md#inspect-one-label) のユーザーとグループを `bbs` に変更して実行し、続いて `check_directory --explain netstate` と `check_directory --explain threadpaste` を実行します。 |
| 一覧は更新済みで集計が不足 | [ログ設定と集計期間](operations.md#accounts-and-logs) を確認します。案内ページの掲載、転送先の照合、ログの網羅性は別々に判定します。 |

`bbs` で Netstate のソースから `python3 -IB scripts/verify_web.py --installed --without-collector --without-public-lookups` を実行します。MCP クライアントでは Streamable HTTP を選びます。固定トークンは秘密情報の管理機能から渡します。OAuth を使う場合はサービスごとに `resource` と要求された権限を確認して本人として同意し、別の接続として検査します。

- **Netstate** には「`net_overview` で取得できた項目と権限不足の項目を分けて。通信試験はしないで」と頼みます。`observed.display` が `masked` で、取得できなかった項目が `coverage` に示されます。SSH、VPN ルーター上の調査、能動試験は [ローカルの stdio 設定](https://github.com/TakashiSasaki/netstate-mcp/blob/a172f4ae68131ec3dc5f5e9b31a176fa3b3ad785/docs/install.md) で別途有効にします。
- **Threadpaste** の [全板用接続](https://github.com/TakashiSasaki/threadpaste/blob/f403f43717fd01988f7a988e9750b55cb1481e45/MCP.md) では「`list_boards` で板 ID だけを確認して。投稿も設定変更もしないで」と頼みます。板専用の接続では `board_status` で `alpha` を確認します。異なる認証方式のトークンを使い回さないでください。

### 更新と復旧

1. テンプレートや案内ページを変更したら、まずローカル試験を再実行します。現在のコミット、配布先、ユニット、設定とデータの復元方法を記録しておきます。秘密情報と投稿 DB は Git に入れません。
2. 新しいコミットから検証済みの配布物を作ります。変更したユニットの管理者で `daemon-reload` を実行し、対応するサービスを再起動します。Caddy は設定検証後に再読み込みします。上記の確認を繰り返し、再起動後にも各ソケットと `Linger=yes` を確認します。
3. 問題があれば変更した配布物・設定・ユニットを組で戻します。投稿データは互換性と復旧時点を確認し、古い DB を稼働中の DB に上書きしないでください。
4. 掲載を取りやめる場合は公開ページの meta を `private` にするか専用の案内経路を外します。次の検出までのキャッシュは設定が30秒、承認済みページが最長5分です。既に配布したコピーは残ることがあります。接続を直ちに止める必要があれば、管理経路や認証情報もサービス側で無効化します。
