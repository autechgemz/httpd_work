# httpd_work

Amazon Linux 2023 上の Apache httpd によるロードバランサ構成に、OpenTelemetry による分散トレーシングと CloudWatch メトリクス監視を組み込んだ検証環境。

## アーキテクチャ

```mermaid
flowchart TD
    client[client]
    balancer["balancer<br/>(localhost:8080)<br/>Apache + mod_opentelemetry"]
    member1["member1<br/>(localhost:8081)<br/>Apache + mod_opentelemetry"]
    member2["member2<br/>(localhost:8082)<br/>Apache + mod_opentelemetry"]
    otelcol["otelcol<br/>(otel-contrib)<br/>メトリクス収集 + AWS送信"]
    cw["CloudWatch<br/>ECS/Apache namespace"]
    xray["X-Ray<br/>トレースマップ"]

    client --> balancer
    balancer -->|mod_proxy_balancer| member1
    balancer -->|mod_proxy_balancer| member2
    balancer -.->|OTLP gRPC :4317| otelcol
    member1 -.->|OTLP gRPC :4317| otelcol
    member2 -.->|OTLP gRPC :4317| otelcol
    otelcol -.->|server-status?auto| balancer
    otelcol -.->|server-status?auto| member1
    otelcol -.->|server-status?auto| member2
    otelcol -->|EMF| cw
    otelcol -->|PutTraceSegments| xray
```

| サービス | イメージ | ポート | 役割 |
| -------- | ------- | ----- | ---- |
| balancer | Dockerfile (AL2023) | 8080 | mod_proxy_balancer でリバースプロキシ |
| member1 | Dockerfile (AL2023) | 8081 | バックエンド #1 (CGI対応) |
| member2 | Dockerfile (AL2023) | 8082 | バックエンド #2 (CGI対応) |
| otelcol | otel/opentelemetry-collector-contrib | 4317, 4318 | メトリクス収集・トレース中継・AWS送信 |

## 前提条件

- Docker / Docker Compose
- AWS CLI v2 (SSO ログイン済み)
- Python 3.9+ (`check_status.py` 用)

### AWS側に必要な権限

otelcol コンテナが以下のAWSサービスにアクセスする:

- **CloudWatch Logs** — `PutLogEvents`, `CreateLogGroup`, `CreateLogStream` (EMFメトリクス送信)
- **X-Ray** — `PutTraceSegments` (トレース送信)

IAMユーザー/ロールに `AmazonCloudWatchAgentServerPolicy` と `AWSXRayDaemonWriteAccess` を付与するか、同等のカスタムポリシーをアタッチする。

## セットアップ

### 1. AWS SSO ログイン

```bash
aws sso login --profile default
```

### 2. 起動

```bash
./start.sh
```

`start.sh` は SSO から一時クレデンシャルを取得し、環境変数として otelcol コンテナに渡して `docker compose up -d` を実行する。クレデンシャルの有効期限（通常1時間）が切れた場合は再度 `./start.sh` を実行する。

### 3. AWSリージョンの変更

`docker-compose.yml` の `AWS_REGION` と `start.sh` の `--profile` を変更する。

```yaml
# docker-compose.yml
AWS_REGION: "ap-northeast-1"  # ← 変更
```

### 4. 停止

```bash
docker compose down
```

## エンドポイント

| URL | 説明 |
| --- | ---- |
| `http://localhost:8080/` | バランサ経由。`info.cgi` が実行され、どのメンバーが応答したかを表示 |
| `http://localhost:8081/` | member1 直接 |
| `http://localhost:8082/` | member2 直接 |
| `http://localhost:8080/balancer-manager` | バランサ管理画面 (ローカルネットワークのみ) |

## 監視機能の詳細

### トレーシング (X-Ray)

各 Apache コンテナに `mod_opentelemetry` を組み込み、リクエスト単位のトレースを自動生成する。

- **balancer → member の呼び出しチェーン**がサービスマップに可視化される
- `TRACEPARENT` ヘッダーが自動付与され、分散トレーシングが機能する
- `/server-status` へのリクエストはフィルタで除外
- サンプリングレート 5% (コスト削減のため。`otel-config.yaml` の `sampling_percentage` で調整可能)

X-Ray コンソールでの確認:

- **サービスマップ**: X-Ray → サービスマップ → `apache-balancer`, `apache-member1`, `apache-member2` が別ノードで表示
- **トレース一覧**: X-Ray → トレース → 時間範囲を直近に絞ると新しいデータのみ表示

### メトリクス (CloudWatch)

otelcol の Apache レシーバーが各コンテナの `/server-status?auto` を15秒間隔でスクレイプし、CloudWatch に送信する。

CloudWatch コンソールでの確認:

- **カスタム名前空間**: `ECS/Apache`
- **ディメンション**: `server_name` = `balancer` / `member1` / `member2`
- **ログストリーム**: `/ecs/httpd-work` 配下に `balancer`, `member1`, `member2` の3ストリーム

主なメトリクス:

| メトリクス | 説明 |
| --------- | ---- |
| `apache.requests` | 累計リクエスト数 |
| `apache.traffic` | トラフィック量 |
| `apache.workers` | ワーカー数 (busy/idle) |
| `apache.cpu.load` | Apache CPU負荷 |
| `apache.cpu.time` | CPU使用時間 |
| `apache.current_connections` | 現在の接続数 |
| `apache.scoreboard` | スコアボード状態 |
| `apache.uptime` | 稼働時間 |
| `apache.load.1/5/15` | ロードアベレージ |

### コスト目安

| 項目 | 概算 |
| ---- | ---- |
| CloudWatch カスタムメトリクス (13種 × 3台) | ~$12/月 |
| CloudWatch Logs 取り込み (EMF) | $0.01未満/月 |
| X-Ray トレース (5%サンプリング) | トラフィック依存。1万req/日で ~$0.75/月 |

## バランサ設定

[`docroot/balancer/conf.d/balancer.conf`](docroot/balancer/conf.d/balancer.conf) の主な設定:

- `lbmethod=byrequests` — ラウンドロビン方式
- `hcmethod=GET hcuri=/ hcinterval=2 hcpasses=1 hcfails=1` — 2秒間隔のヘルスチェック
- `failonstatus=500,502,503,504 failontimeout=On` — 5xx/タイムアウトでフェイルオーバー
- `ErrorDocument 500/502/503/504 /sorry.html` — 全メンバーダウン時にSorryページ表示

### ヘルスチェック (mod_proxy_hcheck) の有無による差異

| 観点 | hcheck あり (現状) | hcheck なし |
| ---- | ------------------ | ----------- |
| 異常検知 | バックグラウンドで定期チェック、事前に検知 | クライアントリクエストが来て初めて検知 |
| ユーザー影響 | 理想的には影響なし | 最低1回はエラーを踏む |
| 復旧検知 | `hcpasses` 回成功で自動復帰 | `retry` 経過後の次リクエストで再試行 |

## 監視スクリプト: check_status.py

バックエンド停止・復旧時のクライアント影響を連続観測するスクリプト。標準ライブラリのみ使用。

```bash
python3 check_status.py http://localhost:8080/ -i 1
```

| オプション | デフォルト | 説明 |
| --------- | --------- | ---- |
| `url` | `http://localhost:8080/` | 対象 URL |
| `-i, --interval` | `1.0` | リクエスト発射間隔 (秒) |
| `-t, --timeout` | `5.0` | タイムアウト (秒) |
| `-w, --workers` | `32` | 最大同時リクエスト数 |
| `--header-every N` | `30` | N行ごとにヘッダ再表示 |
| `--color` | `auto` | 色付け (auto/always/never) |

### 典型的な検証手順

```bash
# ターミナル A: 監視開始
python3 check_status.py http://localhost:8080/ -i 1

# ターミナル B: メンバー停止
docker compose stop member1
# → hcheck ありなら 2秒後に member2 のみに切り替わる
# → 両方停止すると sorry.html が返る

docker compose start member1
# → hcheck ありなら自動復帰
```

## otelcol のアーキテクチャ選択

本構成では otelcol を1コンテナに集約しているが、ECS Fargate 本番環境ではペア型（サイドカー）も選択肢になる。

| 観点 | 集約型 (現状) | ペア型 (サイドカー) |
| ---- | ------------- | ------------------- |
| 構成 | Apache×3 + otelcol×1 | Apache×3 + otelcol×3 |
| リソース | otelcol 1プロセスで済む | 3倍のメモリ・CPU |
| 障害影響 | otelcol停止で全監視停止 | 1台だけ影響 |
| スケール | 台数増でボトルネック | 台数に比例 |
| ECS Fargate | サービス間通信が必要 | タスク内で完結 |

ローカル開発では集約型がシンプル。ECS Fargate 本番ではタスク定義にサイドカーとして otelcol を追加するペア型が一般的。

## 新しいAWSアカウントで検証する手順

1. AWS SSO (IAM Identity Center) を設定し、`AdministratorAccess` または前述の権限を持つロールを用意

2. `~/.aws/config` にプロファイルを追加:

   ```ini
   [default]
   sso_session = my-sso
   sso_account_id = 123456789012
   sso_role_name = AdministratorAccess
   region = ap-northeast-1

   [sso-session my-sso]
   sso_start_url = https://my-org.awsapps.com/start/#
   sso_region = ap-northeast-1
   sso_registration_scopes = sso:account:access
   ```

3. SSO ログイン:

   ```bash
   aws sso login
   ```

4. リポジトリをクローンして起動:

   ```bash
   git clone <repo-url> && cd httpd_work
   ./start.sh
   ```

5. 動作確認:

   ```bash
   curl http://localhost:8080/           # バランサ経由でリクエスト
   python3 check_status.py -i 1         # 連続監視開始
   ```

6. AWS コンソールで確認:

   - CloudWatch → メトリクス → カスタム名前空間 → `ECS/Apache` → ディメンション `server_name` で絞り込み
   - X-Ray → サービスマップ → `apache-balancer` / `apache-member1` / `apache-member2`
   - CloudWatch Logs → ロググループ `/ecs/httpd-work` → ストリーム `balancer` / `member1` / `member2`

## ディレクトリ構成

```
.
├── Dockerfile              # AL2023 + httpd + mod_opentelemetry (全Apacheコンテナ共通)
├── docker-compose.yml      # balancer, member1, member2, otelcol
├── otel-config.yaml        # otelcol 設定 (レシーバー/プロセッサー/エクスポーター)
├── start.sh                # AWS SSO クレデンシャル取得 + docker compose up
├── check_status.py         # HTTP連続監視スクリプト
└── docroot/
    ├── balancer/
    │   ├── htdocs/
    │   │   └── sorry.html                  # 全メンバーダウン時のSorryページ
    │   └── conf.d/
    │       ├── balancer.conf               # プロキシ・バランシング・ヘルスチェック
    │       ├── server-status.conf          # /server-status (メトリクス収集用)
    │       └── opentelemetry_module.conf   # mod_opentelemetry (ServiceName: apache-balancer)
    ├── member1/
    │   ├── htdocs/
    │   │   ├── index.html
    │   │   └── info.cgi                    # リクエスト情報表示CGI
    │   └── conf.d/
    │       ├── member.conf                 # CGI有効化・DirectoryIndex
    │       ├── server-status.conf
    │       └── opentelemetry_module.conf   # ServiceName: apache-member1
    └── member2/
        ├── htdocs/
        │   ├── index.html
        │   └── info.cgi
        └── conf.d/
            ├── member.conf
            ├── server-status.conf
            └── opentelemetry_module.conf   # ServiceName: apache-member2
```
