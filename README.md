# httpd_work

Apache httpd (mod_proxy_balancer) によるロードバランサ構成の検証環境。バックエンド停止・復旧時のクライアントへの影響を観察するための構成と、リクエスト監視スクリプトを含みます。

## 構成

```mermaid
flowchart TD
    client[client]
    balancer["balancer<br/>(localhost:8080)"]
    member1["member1<br/>(localhost:8081)"]
    member2["member2<br/>(localhost:8082)"]

    client --> balancer
    balancer -->|mod_proxy_balancer| member1
    balancer -->|mod_proxy_balancer| member2
```

| サービス | ポート | 役割 |
|---------|-------|------|
| balancer | 8080 | mod_proxy_balancer でリバースプロキシ |
| member1  | 8081 | バックエンド #1 |
| member2  | 8082 | バックエンド #2 |

いずれも `httpd:latest` イメージを使用し、`docroot/<service>/conf/httpd.conf` と `docroot/<service>/htdocs/` をボリュームマウント。

## 起動・停止

```bash
docker compose up -d              # 起動
docker compose ps                 # 状態確認
docker compose stop member1       # member1 のみ停止 (検証用)
docker compose start member1      # 復旧
docker compose down               # 全停止 + 削除
```

## エンドポイント

- `http://localhost:8080/` — バランサ経由。`DirectoryIndex info.cgi index.html` で [`info.cgi`](docroot/member1/htdocs/info.cgi) が実行され、どのメンバーから応答が返ったかを `X-Served-By` ヘッダと本文で示す
- `http://localhost:8081/` — member1 直叩き
- `http://localhost:8082/` — member2 直叩き

## バランサ設定のポイント

[`docroot/balancer/conf/httpd.conf`](docroot/balancer/conf/httpd.conf) の主な設定:

- `ProxyHCExpr ok2xx {%{REQUEST_STATUS} =~ /^[23]/}` — 2xx/3xx のみ healthy 扱い
- `BalancerMember ... hcmethod=GET hcuri=/ hcinterval=2 hcpasses=1 hcfails=1` — 2秒間隔のヘルスチェック、1回失敗で unhealthy、1回成功で復帰
- `ProxySet lbmethod=byrequests failonstatus=500,502,503,504 failontimeout=On` — 5xx やタイムアウトで当該メンバーを error 状態に

### `mod_proxy_hcheck` を有効にするパターン / 無効にするパターン

本リポジトリの balancer 設定では [`mod_proxy_hcheck`](https://httpd.apache.org/docs/2.4/mod/mod_proxy_hcheck.html) (および前提となる `mod_watchdog`) を `LoadModule` で有効化しており、`BalancerMember` の `hcmethod` / `hcuri` / `hcinterval` / `hcpasses` / `hcfails` / `hcexpr` が機能します。これを外したときに挙動がどう変わるかをまとめます。

| 観点 | hcheck **あり** (現状) | hcheck **なし** |
| ---- | ---------------------- | --------------- |
| ヘルスチェックの駆動 | `mod_watchdog` が **バックグラウンドで定期的に** (`hcinterval=2` なら 2 秒ごと) ヘルスチェックリクエストを投げる | バックグラウンド監視は一切無し |
| 異常検知のタイミング | 次のクライアントリクエスト到来前に既に unhealthy を検知できる | **クライアントリクエストが来て初めて** 失敗し、`failonstatus` / `failontimeout` によって error 状態になる |
| ユーザーから見た初回失敗 | 理想的には 0 回 (バックエンド停止が既に反映済) | 必ず最低 1 回の 5xx / タイムアウトをユーザーが踏む |
| 復旧検知 | バックグラウンドで `hcpasses` 回連続成功するまで待ち、その後自動で healthy に戻す | error 状態のメンバーは `retry=<秒>` 経過後の次リクエストで再試行され、成功すれば復帰。`retry=0` なら毎回再試行 |
| ヘルスチェックで叩く URL | `hcuri=/` を明示指定可能。`hcexpr` で成功条件 (2xx/3xx 等) をカスタマイズ可 | 実リクエストがそのままヘルスチェック兼用になる |
| バックエンドへの余計なトラフィック | 定期ヘルスチェック分の GET が増える | ゼロ (実リクエストのみ) |
| 必要モジュール | `mod_watchdog` + `mod_proxy_hcheck` | どちらも不要 |
| 設定で無視される項目 | — | `BalancerMember` の `hc*` パラメータは全て無視される (書いてもエラーにはならない) |

#### 切り替え方法

[`docroot/balancer/conf/httpd.conf`](docroot/balancer/conf/httpd.conf) の該当 `LoadModule` 行をコメントアウトすれば無効化できます:

```apache
# LoadModule watchdog_module modules/mod_watchdog.so
# LoadModule proxy_hcheck_module modules/mod_proxy_hcheck.so
```

#### 観察の勘所

`check_status.py` を回しつつ `docker compose stop member1` した瞬間の挙動を比較すると違いが分かりやすいです:

- **hcheck あり**: 停止直後の 1〜2 秒で member1 が unhealthy になり、以降はユーザーリクエストが 1 本も失敗せず member2 へ流れる (理想ケース)
- **hcheck なし**: 停止直後から `hcinterval` とは無関係に、クライアントから投げた最初の 1 本が `connectiontimeout=1` 分待たされた後にフェイルオーバー。`failonstatus` で error マークが付いてからは member2 に流れるが、**最初の 1 発は必ず遅延するか 5xx を踏む**

## 監視スクリプト: `check_status.py`

バックエンドの停止・再起動中にクライアントがどのような応答を受けるかを連続観測するためのスクリプト。標準ライブラリのみ使用 (Python 3.9+)。

### 使い方

```bash
python3 check_status.py http://localhost:8080/ -i 1
```

### オプション

| オプション | デフォルト | 説明 |
|-----------|-----------|------|
| `url`                 | `http://localhost:8080/` | 対象 URL |
| `-i, --interval`      | `1.0`  | リクエスト発射間隔 (秒) |
| `-t, --timeout`       | `5.0`  | 1 リクエストのタイムアウト (秒) |
| `-w, --workers`       | `32`   | 最大同時 in-flight リクエスト数 |
| `--header-every N`    | `30`   | N 行ごとにヘッダを再表示 (`0` で無効) |
| `--color {auto,always,never}` | `auto` | 2xx/3xx=緑、それ以外=赤。異常時は `*` マーカも付与 |

### 出力例

```
    #  SENT                        +s  RECV                        +s  STATUS  DURATION(s)  NOTE
    1  2026-04-15 22:04:12.631   0.0s  2026-04-15 22:04:12.642   0.0s  200           0.011
    2  2026-04-15 22:04:13.131   0.5s  2026-04-15 22:04:13.139   0.5s  200           0.008
    3  2026-04-15 22:04:13.631   1.0s  2026-04-15 22:04:18.642   6.0s  500*          5.011  timeout
```

- `SENT / RECV` — リクエスト送信・応答受信のタイムスタンプ (ミリ秒)
- `+s` — スクリプト起動からの経過秒
- `STATUS` — HTTP ステータス。異常 (非 2xx/3xx または FAIL) の場合は `*` が付く
- `DURATION(s)` — そのリクエスト 1 本の所要秒数

`ThreadPoolExecutor` で並列発射しているため、1 本のリクエストが待たされても他のリクエストは定間隔で送られ、「いま何本 in-flight か」を時系列で追える。Ctrl+C で終了時に総数・成功数・p50/p95/max レイテンシ・ステータス別内訳を表示。

### 典型的な使い方

別ターミナルで監視を回しながら、バックエンドを落としてフェイルオーバー挙動を確認:

```bash
# ターミナル A
python3 check_status.py http://localhost:8080/ -i 1

# ターミナル B
docker compose stop member1
# しばらく観察
docker compose start member1
```

## 既知の注意点: mod_cgid ソケット権限

`info.cgi` は event MPM + mod_cgid で実行される。`cgid` デーモンは `User www-data` にドロップしてから UNIX ソケットを作成するため、デフォルトの `ScriptSock logs/cgisock` (root 所有ディレクトリ) では **stop/start 後にソケットを再作成できず 503 が返り続ける** 問題がある。

本リポジトリでは各メンバーの `httpd.conf` で以下の設定を明示し回避:

```apache
<IfModule cgid_module>
    ScriptSock /tmp/cgisock
</IfModule>
```

## ディレクトリ構成

```
.
├── docker-compose.yml
├── check_status.py
└── docroot/
    ├── balancer/
    │   ├── conf/httpd.conf   # mod_proxy_balancer 設定
    │   └── htdocs/
    ├── member1/
    │   ├── conf/httpd.conf
    │   └── htdocs/
    │       ├── index.html
    │       └── info.cgi      # 応答元識別用 CGI
    └── member2/
        ├── conf/httpd.conf
        └── htdocs/
            ├── index.html
            └── info.cgi
```
