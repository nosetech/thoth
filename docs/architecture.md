# アーキテクチャ

## 技術スタック
- backend: Python 3.11+ / FastAPI / uvicorn / pydantic、uv 管理、ruff（line-length 100）、pytest
- DB: SQLite（WAL）/ SQLAlchemy 2.x（同期）/ Alembic（`backend/thoth/db/migrations/`、パッケージ内）
- frontend: Next.js（App Router）/ TypeScript strict / npm、ESLint + Prettier、`node --test`
- 設定: YAML（`config/config.yaml.example`）

## 既定ポート
backend 8900 / frontend 3900。既存アプリ（deep-tracker 8700/3700、focara 8800/3800、ほか 3000・4000・8787）と衝突しない値。

## 構成
- backend は `127.0.0.1` 固定。frontend の `app/api/[...path]/route.ts` が実行時に `BACKEND_URL` へ中継する（ビルド時固定の `rewrites` は使わない）。
- 起動時に設定読込 → DB 作成 → 自動マイグレーション → uvicorn 起動。
- アプリ管理モデルは下記「アプリ管理モデル（#2）」を参照。以降の設計は GitHub issue で追加する。

# アプリ管理モデル（#2）

監視対象は構成が異なる（producer-desk: orchestrator / dashboard / litellm-proxy、deep-tracker: backend / frontend + launchd 定期ジョブ、focara: backend / frontend）。起動コマンドを直書きせず、YAML 設定で登録できる汎用モデルとする。

## 基本方針
- **登録定義は YAML を正**とする。DB は状態・履歴（ヘルスチェック結果、検知したエラー、リソース推移）のみ保存し、登録定義は DB に複製しない（DB 側は `app_id` / `service_id` 文字列で参照）。
- 起動/停止コマンドは設定ファイルでの登録のみ。UI・API からの自由入力は不可（UI は登録済みサービスの「起動/停止/再起動」操作のみ）。

## 階層
```
アプリ(App) ─┬─ サービス(Service, 1..N)
             └─ 起動モード(Mode)の選択（アプリ単位）
```

## スキーマ

### App
| キー | 型 | 必須 | 説明 |
|---|---|---|---|
| `id` | str | ○ | 一意。`^[a-z][a-z0-9-]{0,31}$` |
| `name` | str | ○ | 表示名 |
| `description` | str | | 説明 |
| `constants` | map[str, str\|int] | | このアプリの定義内で `${NAME}` として参照する定数。「アプリごとの定数（#104）」参照 |
| `workdir` | path | ○ | アプリのルート。サービスの既定作業ディレクトリ（絶対パス、`~` 展開可） |
| `env` | map[str,str] | | アプリ共通の環境変数 |
| `modes` | map | | 起動モード定義（後述）。省略時は `config.yaml` の `modes`（既定は `local` のみ） |
| `services` | list[Service] | ○ | 1 件以上。`id` はアプリ内で一意 |

### アプリごとの定数（#104）
同じポート番号などを 1 か所に書くための、アプリの任意項目 `constants`（名前は `[A-Za-z_][A-Za-z0-9_]*`、値は文字列か整数）。

```yaml
constants: { BACKEND_PORT: 8000 }
services:
  - id: backend
    kind: process
    start: [./scripts/backend_start.sh]
    env: { PORT: "${BACKEND_PORT}" }
    port: "${BACKEND_PORT}"
    healthcheck: { type: http, url: "http://127.0.0.1:${BACKEND_PORT}/api/health" }
```

- **読み込み・再読み込み時に展開する**（`apps/loader.py`）。展開後の値を通常の検証（ポートの範囲・重複、`healthcheck.url` のホスト制限、`url` の形式）にかける。
- 展開する項目: `port`、`url`、`healthcheck.url`、`healthcheck.command`、`start`、`stop`、`env`（アプリ・サービス・モード。アプリが `modes` を省略したときの `config.yaml` の `modes` を含む）。`log_paths` / `pid_file` / `pid_match` / `workdir` は展開しない。
- `port` は `"${NAME}"` の形だけを受け付け、値が整数（または数字だけの文字列）なら整数にする。定数でない `"8000"` のような文字列はエラー。
- 置き換えるのはそのアプリの `constants` にある名前だけ。それ以外の `${...}`（`${LAN_IP}`、`env` のキーなど）は残り、従来どおり実行時に展開する。
- 読み込みエラーになるもの: 名前が `LAN_IP` / `TAILSCALE_IP` / thoth の秘密情報の名前、同じアプリの `env` のキーとの重複、値に `${` を含む（定数から定数は参照できない）、`port` が未定義の定数を参照、または値が整数でない。
- `config.yaml` の `constants` に同じ名前があれば、アプリの `constants` を優先する（上記の展開する項目の中で）。`config.yaml` の `constants` は `port` などの読み込み時の展開には使わない。
- 定数は子プロセスの環境変数に自動では渡さない（渡すときは `env` に書く）。
- **展開後の値は API 応答に含まれうる。秘密情報を `constants` に書かないこと。**

### Service（共通）
| キー | 型 | 必須 | 説明 |
|---|---|---|---|
| `id` | str | ○ | アプリ内で一意 |
| `name` | str | | 表示名（省略時 `id`） |
| `kind` | enum | ○ | `process`（常駐プロセス）/ `scheduled`（launchd 定期ジョブ）/ `cloud`（将来用、現状は読み込み時にエラー） |
| `workdir` | path | | 省略時 App の `workdir`。相対パスは App の `workdir` 基準 |
| `env` | map[str,str] | | App の `env` にマージ（Service 側が優先） |
| `log_paths` | list[path] | | 監視対象ログ（エラー検知・表示用） |
| `depends_on` | list[str] | | 同一アプリ内の先に起動すべきサービス `id`。循環はエラー。起動は依存順、**停止は起動の逆順**（依存されている側を最後に止める）。再起動は停止→起動の順で行う |

### `kind: process`
| キー | 型 | 必須 | 説明 |
|---|---|---|---|
| `start` | list[str] | ○ | 起動コマンド（argv 配列。シェル経由にしない）。`${VAR}` は許可リスト（`LAN_IP` / `TAILSCALE_IP`）と定義済み `env` のみ展開 |
| `stop` | list[str] | | 停止コマンド。省略時は**プロセスグループ**に SIGTERM → `stop_timeout` 後 SIGKILL（`npm run start` など子プロセスを残さないため、thoth は `start_new_session` で起動し、グループ ID を保持する） |
| `stop_timeout` | int(秒) | | 既定 10 |
| `start_timeout` | int(秒) | | 既定 30。`pid_file` 指定時に起動コマンドの終了を待つ上限（`npm ci` / ビルドを行う起動スクリプトなどは長めにする） |
| `port` | int | | 待ち受けポート（死活判定・競合検知に使用）。定数は `"${NAME}"` の形で指定できる（#104） |
| `pid_file` | path | | あれば PID の正とする。無ければ thoth が起動したプロセスの PID を DB に保持 |
| `pid_match` | str | | `pid_file` 指定時のみ。PID ファイルの PID を thoth が初めて見るとき、コマンドラインにこの文字列を含まなければ別プロセスとみなす（古い PID ファイル対策） |
| `healthcheck` | Healthcheck | | 省略時は `port` があれば `tcp`、無ければ PID 生存のみ |
| `auto_restart` | AutoRestart | | 指定したサービスだけ自動再起動する（省略時は無効）。「自動再起動（#13）」参照 |
| `url` | str | | Web 画面のアクセス先。指定したサービスだけを Web システムとして扱う（`port` からは推定しない）。「アクセスリンク（#97）」参照 |

**PID の扱い**: thoth 再起動後に保持済み PID を使う際は、PID の再利用による誤 kill を防ぐため、プロセスの起動時刻を記録値と照合し、不一致なら「停止済み」とみなして kill しない（コマンドラインは `exec` で変わり得るため、記録・照合に使わない。他プロセスの引数に含まれる秘密を DB に残さないためでもある）。`pid_file` 指定時も同様に照合する。詳細は「プロセス制御（#5）」。

### `kind: scheduled`（launchd）
| キー | 型 | 必須 | 説明 |
|---|---|---|---|
| `launchd_label` | str | ○ | `launchctl` で参照するラベル |
| `plist` | path | | 指定時は `bootstrap` 対象のパス |
| `launchd_domain` | str | | launchd のドメイン。既定 `gui/<thoth を実行するユーザーの uid>`（`launchctl bootstrap/bootout/print` の対象） |
| `schedule` | str | | 表示用の説明（例: `毎日 03:00`）。実際のスケジュールは plist が正 |
| `expected_interval` | int(秒) | | 最終実行がこの間隔 ×1.5 を超えたら「遅延」と判定 |

起動/停止は `launchctl bootstrap/bootout`（`launchd_domain` 対象。`load/unload` は非推奨のため使わない）、状態は `launchctl print` / 終了コードと `log_paths` から判定する。

### Healthcheck
| キー | 型 | 既定 | 説明 |
|---|---|---|---|
| `type` | enum | | `tcp`（サービスの `port` に接続。`port` 必須）/ `http` / `pid`（thoth が把握する PID の生存）/ `command` |
| `url` | str | | `http` 用。ホストはループバック（`127.0.0.1` / `localhost`）、または `${LAN_IP}` / `${TAILSCALE_IP}`（選択中モードで解決されたもの）に限定。LAN/VPN モードでアプリが当該 IP にのみ bind する場合に対応する |
| `expect_status` | list[int] | `[200]` | `http` の期待ステータス |
| `command` | list[str] | | `command` 用。終了コード 0 を正常とする。argv 配列・`shell=False`。作業ディレクトリと環境変数は Service と同じ（`workdir` / マージ済み `env`、選択中モードの変数を含む） |
| `interval` | int(秒) | 30 | 実行間隔（1 以上） |
| `timeout` | int(秒) | 5 | 1 回のタイムアウト（`interval` 以下） |
| `start_grace` | int(秒) | 30 | 起動直後の猶予（この間の失敗は「起動中」扱い） |
| `failure_threshold` | int | 3 | 連続失敗でサービスを「異常」とする回数（1 以上） |

登録時（YAML 読み込み・再読み込み）に検証し、不正なものは拒否する（type に応じた必須/禁止キー、`expect_status` は 100〜599、`timeout <= interval`、`tcp` は `port` 必須、未知キーはエラー）。1 回分の実行は `thoth/health/probe.py`（http はリダイレクト非追従、command は `shell=False`。結果に応答本文・コマンド出力は含めない）。

### 定期実行と履歴（#12）
- backend の `lifespan` で常駐ループ（`thoth/health/monitor.py`）を動かし、process サービスごとに `healthcheck.interval` で `probe` を実行する。想定外の例外はログに残してループを継続する。thoth が稼働中と把握していないサービス（停止中）はチェックしない。
- 結果は `health_result`（`ok` / 定型 `message` / `checked_at`）に保存する。応答本文・コマンド出力は保存しない。保持期間は `config.yaml` の `health.retention_days`（既定 7 日）。起動時と 1 時間ごとに期限切れを削除する。
- 状態は保存済みの結果から求める: `healthy`（最新が成功）/ `starting`（失敗だが thoth の起動記録から `start_grace` 内）/ `unhealthy`（`failure_threshold` 回連続で失敗）/ `unknown`（結果が無い・最新が `interval` の 3 倍（下限 60 秒）より古い・停止中）。失敗が閾値未満の間は直前の成功を引き継ぎ `healthy`。
- `GET /api/service-health`（全 process サービスの状態）、`GET /api/service-health/{app_id}/{service_id}/history?limit=`（新しい順、既定 100・最大 500）。
- UI: アプリ一覧のサービス行に状態バッジ・最新メッセージ・最終チェック・「履歴」ボタン、アプリカードに集計バッジと異常アラート、履歴は右側 Sheet（推移ストリップ＋明細）。状態の取得は一覧の定期更新（5 秒）と同じ周期で、取得に失敗してもサービス操作は継続でき、ヘルス表示のみ「取得できません」にする。デザインは `docs/design-prompt-ui-health.md` の指示で更新したもの。

## 起動モード（local / LAN / VPN）
アプリ単位で選択する。`modes.<name>` は、そのモード選択時に Service の `start` / `env` へ渡す変数・環境変数を定義する。

```yaml
modes:
  local: {}                                  # 127.0.0.1 のみ
  lan:  { env: { LAN_IP: "${LAN_IP}" } }     # LAN 内に公開
  vpn:  { env: { TAILSCALE_IP: "${TAILSCALE_IP}" } }
```
- 排他ルール（既存アプリを踏襲）: **`LAN_IP` と `TAILSCALE_IP` は同時に設定しない**。判定は**選択中のモードが参照する変数**に対して行う。モード選択後に Service へ渡す環境変数（App/Service の `env` とモードの `env` をマージした結果）に `LAN_IP` と `TAILSCALE_IP` の両方が含まれる場合は、起動を拒否しエラーとする。`local` 選択時は両変数を Service に渡さない（thoth の環境に両方設定されていても拒否しない）。
- `${VAR}` の展開元は、thoth プロセスの環境変数のうち**許可リスト `LAN_IP` / `TAILSCALE_IP` のみ**と、`config.yaml` の `constants`（#92）、当該 App/Service の `env` で定義したキーとする（優先順位は「App/Service/モードの `env` ＞ `constants` ＞ thoth の環境変数」）（それ以外の thoth の環境変数は参照不可、未定義はエラー）。`LAN_IP` / `TAILSCALE_IP` の値は thoth 起動時の環境変数から取得し、YAML に IP を直書きしない。未解決のモードは選択不可（UI で無効表示）。
- thoth 自身の backend は常に `127.0.0.1` 固定（#1）。モードは監視対象アプリにのみ作用する。
- 現在のモードは状態として DB に保存する（登録定義ではない）。

### モードの選択と IP の渡し方（#6）
- **全体共通の定数と既定の modes（#92）**: `config.yaml` の `constants`（名前 `[A-Za-z_][A-Za-z0-9_]*` → 文字列。IP 以外の任意の文字列も可、秘密情報 `THOTH_SLACK_WEBHOOK_URL` は不可）を `${NAME}` の展開元に加える。`LAN_IP` / `TAILSCALE_IP` は `constants` に書くか環境変数で渡し、両方あれば `constants` を優先する（IP 検証・排他は従来どおり、`LAN_IP` / `TAILSCALE_IP` にだけ適用）。子プロセスへは選択中モードが参照した変数だけを渡す。`config.yaml` の `modes`（`local` / `lan` / `vpn` の `env`。省略時は `local` のみ）は、アプリが `modes` を省略したときの既定で、アプリ側で書いた `modes` は個別に上書きする。CSRF の許可オリジン（`api/csrf.py`）とモードの `available` 判定は同じ解決処理（`process/env.py` の `public_ips` / `build_env`）を使う。設定の変更は thoth の再起動で反映する（`apps.yaml` の reload では変わらない）。
- **IP の渡し方**: thoth を起動するシェルで `LAN_IP` / `TAILSCALE_IP` を環境変数として渡す。取得方法は例えば `LAN_IP=$(ipconfig getifaddr en0)` / `TAILSCALE_IP=$(tailscale ip -4)`。thoth 自身は IP を探索しない（外部コマンドを実行しない）。値は IP アドレス形式でなければ起動を拒否する（`0.0.0.0` / `::` / ループバック / マルチキャストも拒否）。
- **モードの切替**: `GET /api/apps/{id}/mode`（現在のモードと、各モードの `available` / `reason`）、`PUT /api/apps/{id}/mode`（ボディ `{"mode": "local|lan|vpn"}`、CSRF 対策必須）。未定義のモード・IP 未設定／不正・`LAN_IP` と `TAILSCALE_IP` の同時指定は 422。起動中のサービスがあれば 409（停止してから切り替える）。変更は次回起動から反映され、DB の `app_state` に保存する。既定は `local`。
- 待ち受けアドレスは、モードが `${LAN_IP}` 等として渡す env・argv をアプリ側が使って決める（thoth は値を渡すのみ）。

### アクセスリンク（#97）
- `kind: process` のサービスの任意項目 `url`。アプリ単位ではなくサービス単位（1 アプリに複数の Web 画面があってよい）。
- 読み込み・再読み込み時に検証する: `http://` / `https://` で始まること（`javascript:` などは拒否）、ユーザー情報（`user:pass@`）・空白・制御文字を含まないこと。**ホストは制限しない**（`healthcheck.url` と違い thoth はアクセスせず、ブラウザが開くだけのため。Tailscale のホスト名なども指定できる）。
- `${VAR}` は `healthcheck.url` と同じく、選択中モードでマージされた定義済み `env` から展開する（`config.yaml` の `constants` や `LAN_IP` は直接参照できないので、`env` を経由する）。`${` を含まない固定の URL はそのまま返す。モードでアクセス先が変わるアプリは、モードごとの `env` で `APP_HOST` などを定義して参照する。
- `GET /api/apps/{id}/status`（サービス単位も）の `url`（`string | null`）で展開済みの値を返す。未指定・展開できない・展開結果が上の検証やポート番号の形式に反する場合は `null`（status API 全体は失敗させない）。停止中でも値は返す（開けるかは画面側が状態から決める）。
- **展開結果は API 応答に含まれる。`url` から秘密情報を持つ `env` を参照しないこと。**
- UI（`components/apps/WebLinkParts.tsx`、判定は `lib/apps.ts` の `webLink`）: APPS のサービス行に「開く」、DASHBOARD の「アプリごとの状態」にアプリごとのリンク（複数あるときは「<サービス> を開く」）。新しいタブで開く（`rel="noopener noreferrer"`）。実行中だけ押せ（ヘルス異常でも可）、停止中・操作中・状態の更新に失敗している間は理由つきの無効表示（`href` を持たない）。cosmic-ui に汎用のリンク部品が無いため、判断を仰いだうえで素の `<a>` と Tailwind のユーティリティだけで実装している（独自 CSS は持たない）。

```yaml
modes:
  local: { env: { APP_HOST: "127.0.0.1" } }
  lan:   { env: { LAN_IP: "${LAN_IP}", APP_HOST: "${LAN_IP}" } }
  vpn:   { env: { TAILSCALE_IP: "${TAILSCALE_IP}", APP_HOST: "${TAILSCALE_IP}" } }
services:
  - id: frontend
    kind: process
    start: [npm, run, start]
    port: 3700
    url: "http://${APP_HOST}:3700"
```

## 3 アプリの表現例
```yaml
apps:
  - id: producer-desk
    name: producer-desk
    workdir: ~/repo/producer-desk
    modes: { local: {}, lan: { env: { LAN_IP: "${LAN_IP}" } }, vpn: { env: { TAILSCALE_IP: "${TAILSCALE_IP}" } } }
    services:
      - { id: orchestrator, kind: process, start: [./bin/orchestrator], port: 8787,
          healthcheck: { type: http, url: "http://127.0.0.1:8787/health" } }
      - { id: dashboard, kind: process, start: [npm, run, start], workdir: dashboard, port: 3000,
          depends_on: [orchestrator] }
      - { id: litellm-proxy, kind: process, start: [./bin/litellm-proxy], port: 4000 }
  - id: deep-tracker
    name: deep-tracker
    workdir: ~/repo/deep-tracker
    services:
      - { id: backend, kind: process, start: [uv, run, python, -m, app.main], workdir: backend, port: 8700 }
      - { id: frontend, kind: process, start: [npm, run, start], workdir: frontend, port: 3700, depends_on: [backend] }
      - { id: daily-job, kind: scheduled, launchd_label: com.example.deep-tracker.daily,
          schedule: "毎日 03:00", expected_interval: 86400 }
  - id: focara
    name: focara
    workdir: ~/repo/focara
    services:
      - { id: backend, kind: process, start: [uv, run, python, -m, focara.main], workdir: backend, port: 8800 }
      - { id: frontend, kind: process, start: [npm, run, start], workdir: frontend, port: 3800, depends_on: [backend] }
```
（コマンド・ラベルは例。実際の値は各アプリのリポジトリに合わせて登録する。）

## YAML 設定の扱い

### ファイル配置
- 本体設定 `config/config.yaml` に加え、アプリ定義は `config/apps.yaml`（雛形 `config/apps.yaml.example` をコミット、実ファイルは git 管理しない）。最上位キーは `apps:`。
- アプリ数が増えた場合は `config/apps.d/*.yaml` を辞書順で追加読み込みできる（`apps.yaml` と同形式。`id` 重複はエラー。`apps.d/` も git 管理しない）。

### 読み込みと検証
- backend 起動時に pydantic モデル（`extra="forbid"`）で読み込む。**未知キー・型不一致・必須欠落はエラー**（#1 の設定ローダー方針と同じ）。
- 追加の意味検証: `id` 形式と一意性、`depends_on` の存在・循環、`kind` ごとの必須キー、ポート範囲（1–65535）と**アプリ・サービス間のポート重複**、`workdir` の存在、`healthcheck.url` のホスト限定（ループバック／`${LAN_IP}`・`${TAILSCALE_IP}`）、`start` / `stop` が空配列でないこと。エラーはファイル名・パス（例 `apps[0].services[1].port`）付きで列挙する。
- 起動時に検証失敗の場合は backend を起動しない（既存定義を壊したまま動かさない）。

### 再読み込み
- 変更検知は mtime ポーリングではなく、**明示的な再読み込み**（`POST /api/config/reload`、CLI `python -m thoth.main reload` のいずれも可）。
- 再読み込みは「全体を検証 → 成功時のみ原子的に差し替え」。失敗時は旧定義を維持し、エラー内容を返す。
- 実行中サービスの定義が変わっても自動で再起動しない（差分を「再起動で反映」として UI に表示）。削除されたアプリ/サービスの履歴は DB に残し、「未登録」として扱う。
- `config.yaml` 本体の変更（ポート・DB パス等）は従来どおり再起動が必要。

### DB との分担
| 場所 | 内容 |
|---|---|
| YAML | アプリ・サービス定義、ヘルスチェック設定、モード定義 |
| DB | ヘルスチェック結果、検知エラー、リソース推移、現在のモード選択、操作履歴 |

## セキュリティ方針
- **起動コマンドは設定ファイルでの登録のみ**。API は `app_id` / `service_id` と操作種別（start/stop/restart）しか受け取らず、コマンド文字列・環境変数・作業ディレクトリを入力として受け付けない。
- コマンドは argv 配列で `shell=False` 実行。`${VAR}` 展開は許可リスト（`LAN_IP` / `TAILSCALE_IP` と、定義済み `env` のキー）のみで、展開結果をシェルに渡さない。
- **CSRF 対策**: 変更系 API（POST/PUT/PATCH/DELETE）は、`Origin`（無ければ `Referer`）が thoth の frontend オリジン（`127.0.0.1:<frontend.port>` / `localhost:<frontend.port>`、および `config.yaml` の `constants`・thoth の環境変数・`.env` の `LAN_IP` / `TAILSCALE_IP` が有効な IP のとき `<その IP>:<frontend.port>`）と一致しない場合は 403 とし、あわせてカスタムヘッダ `X-Thoth-Request: 1` を必須とする。悪意ある Web ページからのクロスサイト POST で start/stop/reload を実行させないため。frontend の Route Handler がヘッダを付与して中継する。認証（#25）導入前の最低限の防御であり、認証導入後も維持する。
- 設定ファイル自体が実行権限を持つため、`config/` は所有者のみ書込可（`0600`/`0700` を推奨、起動時に group/other 書込可なら警告）。
- ログ・API 応答では環境変数の値を既定でマスクする（キー名のみ表示）。ヘルスチェック URL のホストはループバックと thoth 自身の許可リスト変数に限定し、SSRF を防ぐ。
- **認証（#25 との関係）**: 現段階の thoth は `127.0.0.1` 固定でローカル利用のみのため認証は設けない。ただし start/stop/reload など変更系 API は、認証導入時に保護対象として一括で扱えるよう、`/api/apps/{id}/services/{id}/(start|stop|restart)`、`/api/apps/{id}/(start|stop|restart)` と `/api/config/reload` に集約する（公開モードの切り替え `PUT /api/self/bind-mode`（#108）も保護対象に含める）。認証方式は #25 で決定する。LAN/VPN からの操作は、frontend を `LAN_IP` / `TAILSCALE_IP` で公開した場合にその Origin を CSRF で許可することで可能にしている（認証は無いため、信頼できるネットワークでのみ公開すること。backend は常に `127.0.0.1`）。

## 将来拡張
- `kind: cloud`: スキーマ上は予約。想定は `provider` / `endpoint` / `healthcheck`（http）/ 認証情報参照（env 名のみ）で、起動/停止は対象外（監視のみ）。実装時に別 issue で設計する。

### 自動再起動（#13）
`auto_restart` を指定した process サービスは、異常時に thoth が自動で再起動する（実装: `thoth/process/supervisor.py`。lifespan の常駐ループ。1 秒ごとに巡回）。

| キー | 既定 | 説明 |
|---|---|---|
| `max_retries` | 5 | 連続して再起動を試みる上限回数 |
| `backoff_initial` | 5 | 1 回目と 2 回目の試行の間隔（秒）。以降は `backoff_factor` 倍で延ばす |
| `backoff_factor` | 2.0 | 間隔の倍率（1 以上） |
| `backoff_max` | 300 | 間隔の上限（秒。`backoff_initial` 以上） |
| `reset_after` | 300 | 最後の試行からこの秒数、正常が続けば試行回数を 0 に戻す |
| `on_unhealthy` | true | プロセスは生きていてもヘルスチェックが `unhealthy` なら再起動する |

- **対象**: 「稼働させたい」サービス = thoth の API（個別・アプリ単位・一括）で起動／再起動に成功し、その後に停止を要求していないもの。`stop` を要求した時点で対象から外れる（停止に失敗しても外れたまま）。この機能の導入前から稼働中のものは、最初の巡回で稼働させたいものとして扱う。thoth の外（スクリプト等）で止めたものは区別できず、再起動される。状態は `service_supervision` に保存し、thoth 再起動後も引き継ぐ。
- **手動操作の優先（#90）**: 監視が状態を読んでから再起動・保存するまでの間に停止の要求、または起動・再起動の成功があった場合は、手動操作を優先する。記録の版は `service_supervision.updated_at`（手動操作の `set_desired` で変わる。失敗した起動・再起動では変わらず、監視はそのまま判定を実行する）。監視は記録 → 稼働状態の順に読み、`ProcessManager.auto_restart` はサービス単位のロックを取ったあとで版を照合して、変わっていれば何もしない（試行回数に数えず、操作履歴にも残さない）。判定結果の保存（試行回数のリセット・再起動後の記録・上限到達）は版が一致する場合だけ更新する 1 文の `UPDATE` で、上限到達の履歴と警告ログは更新できた場合だけ出す。手動の起動は成功するまで版が変わらないため、操作の実行中は上限到達にしない（次の巡回で判定し直す）。停止の要求は、停止中のサービスへのもの（アプリ単位・一括の停止で `skipped` になる場合を含む。操作履歴は残さない）でも停止の意思として記録する。自動再起動の実行中に届いた停止の要求は、拒否せず（409 にしない）停止の意思を先に記録してから完了を待ち、完了後に停止する。
- **異常の判定**: プロセスが無い、または `on_unhealthy` かつヘルス状態が `unhealthy`（起動直後の猶予・`failure_threshold` は #12 のとおり）。生きていて異常なら停止してから起動する。
- **回数・バックオフ・フラッピング**: 異常を見つけたら即 1 回目を試行し、その後は `backoff_initial` から倍々（`backoff_max` まで）の間隔を空けて試行する。`max_retries` 回試行しても次の試行の時点でまだ異常なら**再起動を止める**（`gave_up`）。短時間に異常を繰り返すもの（フラッピング）はこの上限で止まる。`reset_after` の間正常が続けば回数は 0 に戻る。上限到達後は何もしない（手動で起動／停止すると状態がリセットされる）。
- **記録**: 試行は `service_operation` に `action = auto_restart` で残す（上限到達も `failed` で 1 件）。最新の状況メッセージは `service_supervision.last_message`。
- `GET /api/auto-restart`: `auto_restart` を指定したサービスごとの `state`（`watching` / `retrying` / `gave_up` / `idle`）、`attempts` / `max_retries`、`last_attempt_at` / `next_attempt_at`、`message`。上限到達（`gave_up`）の UI 表示に使う。
- UI: サービス行に状態チップ（監視中・手動停止中）と、試行中・上限到達の行（試行回数・次の試行予定・「起動ボタンへ」）、アプリカードに上限到達の警告枠と見出しバッジ、画面上部に「自動再起動停止 n」。状態の取得は一覧の定期更新（5 秒）と同じ周期で、取得に失敗してもサービス操作は継続でき、この表示のみ「取得できません」にする。デザインは `docs/design-prompt-ui-auto-restart.md` の指示で更新したもの（`index.html` は約156KB）。

# プロセス制御（#5）

`kind: process` のサービスを API から起動・停止・再起動する（実装: `backend/thoth/process/`、`backend/thoth/api/process.py`）。`kind: scheduled`（launchd）は対象外で、操作すると 400（アプリ単位の操作では `skipped`）。

## API
| メソッド・パス | 内容 |
|---|---|
| `GET /api/apps/{id}/status` / `GET /api/apps/{id}/services/{id}/status` | `state`（`running` / `stopped` / `unsupported`）、`pid`、PID の出所（`pid_file` / `thoth`）、実行中の操作（`busy`）、Web 画面の URL（`url`。「アクセスリンク（#97）」） |
| `POST /api/apps/{id}/services/{id}/(start\|stop\|restart)` | サービス単体。依存サービスは自動で操作しない |
| `POST /api/apps/{id}/(start\|stop\|restart)` | アプリ単位。起動は依存順、停止は逆順。既に起動中（停止中）のサービスは `skipped`。起動失敗で以降の起動を中断する。結果はサービスごとに `results` で返す |

- ステータス: 起動中に start / 停止中に stop / 全サービスが対象外の操作は **409**、別操作の実行中も 409。未登録の app・service は 404、設定不備（未定義の `${VAR}`、未定義モード、作業ディレクトリ無し）は 422、実行失敗（終了コード異常・タイムアウトなど）は 500。
- アプリ単位の応答は `{"results": [{service_id, action, result, message}]}`（成功は 200、1 つでも `error` なら 500 の `detail.results`、何も操作できなければ 409 の `detail.results`）。`result` は `ok` / `skipped` / `error`。結果はサービスごとに 1 件（`restart` も同様）。起動・再起動で失敗したサービスより後（依存される側が起動できない）は `skipped`、再起動で停止に失敗した場合は全サービスの起動を行わず `skipped`。
- エラーメッセージ・履歴には絶対パス・環境変数の値・例外の詳細を含めない（想定外の例外は定型文を返し、詳細はサーバーログのみ）。
- 変更系は CSRF 対策（Origin/Referer と `X-Thoth-Request: 1`）が必須。ボディは受け取らない。
- 操作は同期（完了までレスポンスを返さない）。`pid_file` 型の起動は `start_timeout` まで待つ。

## 起動の方式
- **常駐型**（`pid_file` 無し）: `start` のプロセス自体が対象。thoth は `start_new_session` で別セッション・別プロセスグループとして起動し、PID を DB（`service_process`）に記録する。起動直後に終了した場合は失敗。
- **起動スクリプト型**（`pid_file` あり。producer-desk の `bin/start.sh` など）: `start` が対象をバックグラウンド起動して終了する。thoth は終了コード 0 と PID ファイルが指す生存プロセスを確認して成功とする。`start_timeout` 内に終了しなければグループごと終了して失敗。
- 出力はパイプではなくログファイル `<log.dir>/apps/<app_id>.<service_id>.log`（ディレクトリ `0700`、ファイル `0600`。既存ファイルも矯正）へ直接書く。thoth が止まっても対象は詰まらない。5 MiB を超えていれば起動・停止のたびに `.log.1` へ 1 世代だけ退避する。
- 子プロセスの環境変数は thoth の環境を**そのまま引き継ぐ**（意図的。`PATH` 等が必要なため）が、`LAN_IP` / `TAILSCALE_IP` は選択中モードが参照した場合のみ渡す。`${VAR}` は環境変数の値（env）では「許可リスト変数 + `${` を含まない定義済み env」、`start` / `stop` の argv では定義済み env のみで展開する。

## 二重起動の防止・状態判定
1. `pid_file` があれば PID ファイルの PID、無ければ DB の記録を見て、生存（ゾンビ除く）かつ起動時刻が一致すれば「起動中」。
2. PID ファイルの PID を thoth が初めて見る場合は、次のいずれかに当てはまれば別物として扱う（以後、確認できたものは記録して起動時刻で照合）: PID ファイルの更新時刻（+2 秒の猶予。ps の起動時刻は秒精度）より後に始まったプロセス / thoth と別ユーザーのプロセス / `pid_match` が指定されていてコマンドラインに含まれない。**残存リスク**: PID ファイルより前から動いている同一ユーザーの無関係プロセスを指す古い PID ファイルは、`pid_match` を指定しない限り区別できない。`pid_file` を使うサービスには `pid_match` の指定を推奨する。
3. 停止中でも、`port`（`127.0.0.1` と選択中モードの IP）が待ち受け中なら起動を拒否する（thoth 管理外のプロセスを kill しない）。
4. 同一サービスの操作は排他。並行した操作は待たずに 409 とする。排他は thoth プロセス内のみ有効（backend は uvicorn 単一プロセス・単一インスタンス前提。複数 worker・複数インスタンスでの同時操作は防げない。ポート検査が補助になるが、`port` 無しのサービスは防げない）。

## 停止
- `stop` 指定あり: そのコマンドを `stop_timeout` 内に実行し、終了後もプロセスが残れば失敗（SIGKILL へはエスカレーションしない）。終了コード非 0 でもプロセスが止まっていれば成功（メッセージを履歴に残す）。
- `stop` 省略: 常駐型はプロセスグループ、`pid_file` 型は PID のみに SIGTERM → `stop_timeout` 後 SIGKILL（`pid_file` 型はグループを共有する別プロセスを巻き込まないため）。
- シグナル送信の直前に、起動時刻が状態判定時と同じか再確認する（入れ替わっていれば送らない）。
- `pkill` / `killall` / ポート検索での kill はしない。

## thoth 再起動
対象は thoth と別セッションで動くため、thoth が停止・再起動しても落ちない。再起動後は DB の記録と PID ファイルから状態を引き継ぐ。

## 記録
- `service_process`: PID と起動時刻（PID 再利用の照合用。コマンドラインは保存しない）。状態の取得（監視スレッド・API）が同時に保存するため、`service_process` / `service_supervision` への追加は `INSERT ... ON CONFLICT` の 1 文で行う（#88。`Session.merge` や「取得して無ければ追加」にしない）。
- `service_operation`: 操作履歴（`action`、`status` = `succeeded` / `failed` / `rejected`、メッセージ、開始・終了時刻（UTC））。メッセージにコマンド引数・環境変数の値は含めない。

# 一括操作（#7）

全登録アプリを一括で起動・停止・再起動する（実装: `backend/thoth/api/bulk.py`）。アプリ単位の操作（#5）をアプリごとに順に呼び、結果を集約する。

- `POST /api/bulk/(start|stop|restart)?on_failure=continue|abort`（Origin/Referer と `X-Thoth-Request: 1` 必須、ボディなし）。
- **順序**: 起動・再起動はアプリ定義の登録順、停止は逆順。各アプリ内のサービスはアプリ単位操作どおり依存順（停止は逆順）。アプリ間の依存は持たない。
- **失敗時の挙動**: `on_failure` で選ぶ。既定 `continue`（アプリは互いに独立なので、失敗しても残りのアプリを処理する）。`abort` は最初に失敗したアプリ以降を実行せず `skipped`（`results` は空）とする。アプリ内で起動に失敗した場合に以降のサービスを起動しない挙動は #5 のまま。
- **応答**: 実行できた場合は常に 200。`status`（`ok` / `partial` / `failed`）で全体、`apps[].status`（`ok` / `error` / `skipped`）と `apps[].results`（サービスごとの `ok` / `skipped` / `error`、#5 と同じ）で個別の成否を返す。アプリ単位 API と違い、失敗しても 500 にしない（部分成功を情報として返すため）。全て起動中・停止中でも 409 にせず `skipped` とする。
- 1 アプリの想定外の例外は、そのアプリを `error`（定型メッセージ）とし、詳細はサーバーログのみ。他のアプリの処理は `on_failure` に従う。
- 操作は同期で、アプリごとの `start_timeout` / `stop_timeout` の合計だけ時間がかかり得る。
- **UI の結果通知（#54）**: 完了時の結果は結果ドロワー（`ResultSheet`）だけで示し、完了トーストは出さない。API 呼び出し自体の失敗（ドロワーに出す結果が無い場合）だけエラートーストを出す。

# フロントエンドのテーマとレイアウト（#3）

- UI は [cosmic-ui](https://github.com/rizznme/cosmic-ui)（サイバーパンク調）。npm パッケージではなく shadcn 方式で、コンポーネントのソースを `frontend/components/ui/` に取り込んでいる（`button` / `frame` / `sheet` / `portal` / `presence` / `alert-dialog` / `radio-group` / `toast`、#15 で `input` / `select` / `switch` / `checkbox` を追加（依存の `@zag-js/select` / `switch` / `checkbox` は既存の zag と同じ 1.48 系）。Next.js 用に `"use client"` を付与）。`radio-group` は項目単位の `disabled` を通すよう最小限の変更を加えている（ファイル先頭のコメント参照）。取り込み元は `rizznme/cosmic-ui` の commit `fd06957`（2026-11-17 時点の HEAD）。追加が必要なら同リポジトリの `src/components/ui/` から同様に取り込み、ここの commit を更新する。npm の `cosmic-ui` は無関係の別パッケージなので使わない。
- **画面実装の方針**: Claude の Artifacts のデザインは UI の操作イメージ（画面構成・状態遷移・文言・操作フロー）を固めるためのもので、見た目の値は再現しない。画面は cosmic-ui のコンポーネントで実装し、独自のコンポーネント・CSS は極力作らない。cosmic-ui で実装できないものは、独自実装せず判断を仰ぐ（CLAUDE.md「画面デザインの実装ルール」）。
- スタイルは Tailwind CSS v4（`@tailwindcss/postcss`）。配色トークンは `app/globals.css` の `@theme`（`--color-primary` / `--color-accent` / `--color-background` など）。
- **ライト/ダーク切替は設けない（ダーク固定）**。サイバーパンク調はダーク前提のデザインで、1 名利用のため切替の必要性が低い。必要になれば `data-theme` + CSS 変数方式で別 issue とする。
- `AppShell`（`components/AppShell.tsx`）が全画面共通。ドロワーは制御コンポーネントで、リンク遷移時と md 以上へのリサイズ時に閉じる。キーボード操作のため `focus-visible` のフォーカス表示と「本文へスキップ」リンクを持つ。`md`（768px）以上は固定サイドバー、未満はヘッダー + ドロワー（`Sheet`）。ナビ項目は `lib/nav.ts`。
- 状態コンポーネント（`components/states.tsx`）: `LoadingState` / `EmptyState` / `ErrorState`。`app/loading.tsx` / `error.tsx` / `not-found.tsx` から使う。通常状態は各画面の本体。

# アプリ一覧・操作 UI（#8）

`/apps`（`frontend/app/apps/`、`frontend/components/AppsManager.tsx`、`frontend/components/apps/`）。デザイン Artifact の操作イメージ（画面構成・状態遷移・文言・操作フロー）をもとに、cosmic-ui のコンポーネントと Tailwind のユーティリティだけで実装している。独自の CSS ファイルは持たない。
- データは `/api/apps`・`/api/apps/{id}/status`・`/api/apps/{id}/mode` を 5 秒ごとにポーリング（タブ非表示中は停止、一時停止可）。操作はアプリ/サービス単位・一括（`on_failure` 選択）。停止・再起動・一括操作は確認ダイアログ（キャンセルが既定フォーカス）。
- 使用している cosmic-ui: `Button`（操作ボタン。操作ごとに `success` / `destructive` / `secondary`）、`RadioGroup`（起動モード・失敗時の挙動）、`AlertDialog`（確認ダイアログ。キャンセルが先頭で既定フォーカス。Esc・外側クリックでキャンセル。確認ボタンは停止・再起動が赤、起動が緑。`variant` を通すよう最小限の変更あり）、`Sheet`（一括操作の結果、モバイルのドロワー）、`Toast`（通知）。状態表示は `components/states.tsx`（`LoadingState` / `EmptyState` / `ErrorState`）。
- cosmic-ui に該当部品が無いもの（状態バッジ・スピナー、`components/apps/parts.tsx`）は、Tailwind のユーティリティによる最小限の小部品とした。
- 共通シェル（`AppShell`）: ロゴ・ナビ・エラー件数バッジ・更新コントロール（最終更新・更新・一時停止）・バックエンド接続表示・サイドバー折りたたみ（`localStorage` の `thoth.sidebar`）・モバイルヘッダー・ドロワー（`Sheet`）。ページは `ShellStatusProvider`（`components/shell/ShellStatus.tsx`）経由で更新状態と操作をシェルへ公開する。
- デザインとの差分（操作イメージ上の未実装）: 更新の進行バーは未実装（cosmic-ui に該当部品が無いため）。アプリ URL（API に無い）と一括操作のアプリごとの進捗バー（同期 API のため）は未実装。ログ/リソース画面の中身はデザイン対象外（別 issue）。ダッシュボードは #58。

# 定期ジョブ（#14）

`kind: scheduled`（launchd 定期ジョブ。deep-tracker の fetch / summary / backup など）は常駐しないため、ポート・PID では判定せず、最終実行と成否・実行間隔で判定する（実装: `backend/thoth/scheduled/status.py`、`backend/thoth/api/scheduled.py`）。thoth からの起動・停止は行わず、参照のみ（`launchctl print`。副作用なし）。

- 成否・実行中: `launchctl print <launchd_domain>/<launchd_label>` の `state` / `last exit code`（既定ドメイン `gui/<uid>`）。
- 最終実行時刻: `log_paths`（相対パスはサービスの `workdir` 基準）のうち最新の更新時刻。launchd は最終実行時刻を直接返さないための近似で、`log_paths` 未設定なら「不明」。
- 状態（`state`）: `running`（実行中）/ `failed`（終了コード非 0。異常）/ `overdue`（`expected_interval` 指定時、最終実行がその 1.5 倍を超えて古い。異常）/ `never`（実行された形跡なし）/ `unloaded`（launchd に未登録）/ `unknown`（`launchctl` を実行できない）/ `ok`。優先順は running > failed > overdue > never > ok（実行中のまま止まったジョブのハング検知はしない）。`unloaded` は `launchctl print` が終了コード 113（未登録）を返したときのみで、それ以外の失敗は `unknown`。
- `GET /api/scheduled`: 全 scheduled サービスの `app_id` / `service_id` / `state` / `message`（定型文）/ `schedule` / `expected_interval` / `last_run_at` / `exit_code`。ログの内容・`launchctl` の出力全文は返さない。
- UI: 定期ジョブの行（種別・状態バッジ・スケジュール・最終実行・メッセージ）、失敗・遅延のときアプリカードに警告。一覧の定期更新（5 秒）と同じ周期で取得し、取得に失敗しても操作は継続でき、この表示のみ「取得できません」にする。デザインは `docs/design-prompt-ui-scheduled.md` の指示で更新したもの。

# ダッシュボード（#58）

`/`（`frontend/app/page.tsx`、`frontend/components/DashboardView.tsx`、`frontend/components/dashboard/useDashboardData.ts`、ロジックは `frontend/lib/dashboard.ts`）。**参照専用**で、起動・停止などの操作は置かず、各項目から `/apps` へ誘導する（例外は thoth 自身の公開モードの切り替えだけ。「公開モードの切り替え（#108）」）。デザインは `docs/design-prompt-ui-dashboard.md` の指示で追加したもの。新規の backend API は作らず、既存 API だけで構成する。

- データ: `/api/apps`、`/api/apps/{id}/status`、`/api/service-health`（＋サービスごとの `/history?limit=10`、直近の推移表示用）、`/api/scheduled`、`/api/auto-restart` を 5 秒ごとに取得（`usePolling`。タブ非表示中は停止し、表示に戻ると即時 1 回更新。`/apps` と共通）。最終更新・更新・一時停止は `ShellStatusProvider` 経由でシェルへ公開する。
- 構成: 全体サマリ（登録アプリ・実行中・停止中・一部起動、サービス稼働数。定期ジョブは稼働/停止の集計に含めない）/ 要対応（自動再起動の上限到達 → ヘルス異常・定期ジョブの失敗/遅延 → 自動再起動の試行中の順）/ アプリごとの状態 / ヘルスチェックの直近状態 / 定期ジョブ。
- 画面状態: 通常 / 読み込み中（スケルトン）/ 空（`config/apps.yaml` への案内）/ エラー（backend 接続不可・再試行）。ヘルス・自動再起動・定期ジョブのいずれかが取得できないときは、該当ブロックだけ「取得できません＋再試行」とし、要対応には「◯◯を取得できないため含まれていません」と注記する。
- 「APPS で確認」は `/apps#svc-<app>--<service>`（アプリのみは `#app-<app>`）へ遷移し、`AppsManager` が該当の行へスクロール・フォーカスして一時的に強調する。
- デザインとの差分: デザインの「エラー」タイル・「アプリ エラー」の要対応は、`/apps` の操作失敗（画面内のみの状態で backend に無い）を元にしているため、ダッシュボードには含めない。backend に永続化されたアプリのエラー状態を持たせるかは別 issue で判断する。ヘルスの推移は棒の高さ（失敗は短い赤）とテキスト（`成功/件数`）で示す。
- cosmic-ui は `Button` のみ使用し（遷移もボタン＋ルーター）、他は #8 と同じ小部品（`Badge` 等）と Tailwind のユーティリティ。独自 CSS・ダミーデータ・デモ用スイッチは含まない。

# ログ閲覧（#15）

サービスの `log_paths` を UI で閲覧する（実装: `backend/thoth/logreader/reader.py`、`backend/thoth/api/logs.py`）。参照専用（副作用なし）。デザインは `docs/design-prompt-ui-logs.md` の指示で追加したもの。

- **読める範囲**: アプリ定義の `log_paths`（相対パスはサービスの `workdir` 基準）と、その世代ファイル（`<ログ名>.<サフィックス>` / `-` / `_` 区切り。例 `app.log.1`、`app.log.2026-11-23`。`.gz` などの圧縮済みは対象外、通常ファイルのみ・シンボリックリンクは除外、最大 50 件）だけ。API はパスを受け取らず、`app_id` / `service_id` / `source`（`log_paths` の添字）/ `name`（ファイル名のみ。上記に該当しなければ 404）で指定する。
- `GET /api/logs`: 全サービスのログファイル一覧（`app_name` / `service_name` と `source` / `name` / `is_current` / `size` / `modified_at` / `exists` / `inode`。ファイルが無ければ `inode` は `null`）。`log_paths` 未設定のサービスは `files` が空。
- `GET /api/logs/read`: 既定は末尾 `lines` 行（最大 1000）。`before=<offset>` でその直前の行（過去へ遡る）、`after=<offset>&inode=<inode>` で追記分（追従）。`q`（検索語、大文字小文字無視の部分一致）と `levels`（`error,warn,info,debug` のカンマ区切り）で絞り込む。応答は行（`offset` / `text` / `level`）と `start_offset` / `end_offset` / `size` / `inode` / `has_more_before` / `rotated` / `scan_limited`。ファイルなしは 404、読み取り権限なしは 403。
- **大きいファイル**: バイトオフセット基準で末尾から 64KB ずつ遡り、必要な行数が集まれば止める。絞り込み時の走査は 1 回 16MB まで（超えたら `scan_limited`）、追従は 1 回 1MB まで。1 行は 8192 文字で切り詰め、不正な UTF-8 は置換する。
- **ローテーション追従**: `after` 読み取りで、`inode` が変わった（リネーム方式）またはファイルが `offset` より小さくなった（copytruncate 方式）ときにローテーションとみなし、`rotated: true` で新しいファイルの末尾から返す。UI は区切り行を挟んで続ける。世代ファイルは選択肢に出す。日次ローテーションも同じ（新ファイルへの切替を検知）。
- **書き込み中の行**: 末尾が改行で終わらない行は、更新が 5 秒止まるまで返さない（行の途中で切れて表示されるのを防ぐ）。
- **レベル**: 行内の `CRITICAL/FATAL/ERROR/WARN(ING)/INFO/DEBUG/TRACE`（単語境界、大文字小文字無視）から `error/warn/info/debug` を推定し、無ければ `null`。
- UI（`/logs`、`frontend/components/LogsView.tsx`・`components/logviewer/useLogViewer.ts`・`lib/logs.ts`）: cosmic-ui の `Select`（対象選択）/ `Input`（検索）/ `Checkbox`（レベル）/ `Switch`（折り返し）/ `Button` で構成。デザインとの差分: 行頭の日時・レベルは本文の一部として表示（backend は日時を解析しない）、レベルごとの件数・ファイル全体の総行数は出さない、ファイルの切替はタブでなくセレクト。アプリ→サービス→ファイルの選択、等幅・行番号・レベル表示、検索（一致強調・件数）、レベル絞り込み、追従（5 秒ごと。上へスクロールすると停止し「最新へ移動」）、ローテーションの区切り行、末尾のみ表示の注意と「さらに前を読み込む」、各状態（読み込み中・未設定・ファイルなし/読めない・取得エラー・0 件）。画面に保持する行数は 2000 件まで（初回は末尾 500 行、「さらに前を読み込む」は 300 行ずつ。超えた分は反対側の端から捨て、捨てた位置から読み直せる）。行番号は画面に読み込んだ範囲内の連番で、ファイル全体の行番号ではない（全行数は数えない）。検索・レベル絞り込みは backend で行い、一致件数は読み込んだ範囲内の件数。
- **行のチェックと移動（#99）**: 行のチェックボックスで印を付け、「チェックした行」の一覧から移動する（`components/logviewer/MarkList.tsx`。デザインは `docs/design-prompt-ui-log-mark.md`）。
  - 識別は「アプリ・サービス・source・inode・バイトオフセット」＋本文（copytruncate では同じ inode・位置に別の行が入るため）。画面の state にだけ持つ（再読み込み・画面移動で消える）。一覧は選択中のログ（同じ source の世代ファイルを含む）の分を、古い世代・ファイル内の位置順に並べる。
  - 移動は、`GET /api/logs` で inode が一致するファイル（リネーム後の世代を含む）を探し、`after=<offset>&inode=<inode>&lines=1` で先頭行の位置と本文が一致することを確かめる。ファイルが無い・一致しない場合は移動せず「見つかりません」と表示する。現在の絞り込みに一致しない場合も移動せず、「絞り込みを解除して移動」を出す。
  - 移動後は追従をオフにし、`before=<offset>`（250 行）と `after=<offset>`（250 行。`after` の `lines` は絞り込み前の行数なので、絞り込み中は 1000）を読み込む。末尾から離れている間は「さらに後を読み込む」で読み進め、「最新へ移動」は末尾を読み直す（途中の行を飛ばしてつなげない）。読み進め中にローテーションを検知した場合も、新しいファイルの末尾はつなげない。
  - デザインとの差分: ファイル全体の行番号・総行数・「何行目へ移動」は出さない（backend は行数を数えない）。一覧の日時は本文の一部として表示する。

# エラー検知（#16）

サービスの `log_paths` を常時監視し、アプリごとのルールに一致した行を「検知結果」として保存・表示する（実装: `backend/thoth/errors/detector.py`、`backend/thoth/api/errors.py`）。ルールとログ形式は YAML（`config/apps.yaml`）が正で、画面は参照のみ。デザインは `docs/design-prompt-ui-errors.md` の指示で追加したもの。

## 設定
App に `error_rules` と `log_format`、Service に `log_format` を書く（未知キーはエラー）。

```yaml
apps:
  - id: deep-tracker
    error_rules:            # 省略時は既定ルール（ERROR レベルの行を検知）。[] で検知しない
      - id: exception       # アプリ内で一意。^[a-z][a-z0-9-]{0,31}$
        name: 例外           # 表示名（省略時 id）
        severity: error     # error（既定）/ warn
        levels: [error]     # レベル条件（error / warn / info / debug。空なら条件なし）
        pattern: "Traceback|Exception"   # 行に対する正規表現（部分一致。(?i) で大文字小文字無視）
        exclude: "HealthCheck"           # 一致しても除外する正規表現
        services: [backend] # 対象サービス（省略時は log_paths を持つ全サービス）
    log_format:             # パーサ設定（省略時は自動推定）。Service 側の log_format が優先
      level_pattern: '^\S+ (?P<level>[EWID])/'   # 名前付きグループ level 必須
      level_map: { E: error, W: warn, I: info, D: debug }  # 大文字小文字無視。無いものは既定の対応
```

- ルールは `levels` と `pattern` の少なくとも一方が必須（両方なら両方を満たす行）。1 行が複数のルールに一致しても、**定義順で最初に一致したルール**で 1 件だけ記録する。
- `services` に存在しないサービス・ルール id の重複は読み込み時にエラー。正規表現は読み込み時にコンパイルして検証する。
- `log_format` のレベルはログ閲覧（#15）のレベル表示・絞り込みにも使う。`level_pattern` に一致しない行のレベルは `null`（自動推定にはフォールバックしない）。
- `config.yaml` の `errors.interval`（既定 10 秒）・`errors.retention_days`（既定 30 日）。

## 検知の動作
- backend の `lifespan` で常駐ループ（`ErrorDetector`）を動かし、`errors.interval` ごとに対象ファイルの追記分を読む。ファイルの読み取り・保存はスレッドで行い、1 ファイルの失敗で他を止めない。
- 読み取り位置は `log_cursor`（app_id / service_id / source ごとの path・inode・offset）に保存し、thoth 再起動後も続きから読む。**初めて見るファイル（`log_paths` の変更を含む）は末尾から読み始める**（過去のログを一度に検知しない）。ファイルが無い・読めない間は位置を保ったまま次回に再試行。
- ローテーション: inode が変わったら（リネーム方式）同じディレクトリの世代ファイルから旧 inode のファイルを探して残りを読み（1MB まで。超えた分は読まずにサーバーログへ残す）、新しいファイルは先頭から読む。ファイルが縮んだら（copytruncate 方式）先頭から読み直す。
- 1 回に読むのは 1 ファイル 1MB まで（残りは次回）。記録は 1 ファイル 1 回 100 件まで（超えた分はサーバーログに件数だけ残す）。行は 2000 文字で切り詰めて保存。末尾が改行で終わらない行はログ閲覧と同じく更新が 5 秒止まるまで待つ。
- 検知結果は `error_event`（ルール名・ファイル名は検知時点の値を保存）。保持期間を過ぎたものは起動時と 1 時間ごとに削除。
- 複数行にわたるスタックトレースは行単位で判定する（継続行の結合は未対応）。

## API
| メソッド・パス | 内容 |
|---|---|
| `GET /api/errors` | 検知結果（新しい順）。`app_id` / `service_id` / `rule_id` / `severity` / `include_acknowledged`（既定 false）/ `limit`（既定 200・最大 1000）。応答は `events`・`total`（条件に一致する件数）・`summary`（条件に依らない未確認の集計: 重要度別件数・最終検知日時・サービスごとの件数と最新行） |
| `GET /api/errors/rules` | アプリごとのルール（`mode`: `default` / `custom` / `disabled`）と、サービスごとの監視有無・適用中のパーサ（`auto` / `regex` と、`service` / `app` のどちらの設定か）。`monitored_services` は監視対象のサービス数 |
| `POST /api/errors/ack` | 確認済みにする（CSRF 必須）。`{"ids": [...]}` か、`{"all": true, app_id?, service_id?, rule_id?, severity?}`（条件に一致する未確認をすべて）。応答は `{"acknowledged": n}` |

## UI
- `/errors`（`frontend/components/ErrorsView.tsx`・`lib/errors.ts`）: 概要（未確認 error / warn 件数・最終検知・アプリ別の未確認。押すとそのアプリで絞り込み・監視中サービス数）、「検知結果」「ルール」のタブ。検知結果はフィルタ（アプリ・サービス・ルール・重要度・確認済みも表示）、行ごとの「確認済みにする」「ログで確認」（`/logs?app=&service=&source=&file=` で LOGS を対象選択済みで開く）、表示中の未確認をまとめて確認（確認ダイアログ）。5 秒ごとに更新し、一覧が表示済みのときは新着を差し込まず「新しい検知 n 件を表示」に溜める（一覧が空なら直接表示）。各状態（読み込み中・検知なし・フィルタ結果 0 件・取得エラー・監視対象なし）。ルールタブは参照のみ。
- ナビの ERRORS に未確認件数のバッジ（`components/shell/useUnackErrors.ts`、5 秒ごと。確認済みにしたら即時更新）。
- ダッシュボードの「要対応」に、未確認の検知があるサービスを「ログ検知」として追加（件数・最新行の抜粋。「ERRORS で確認」で `/errors?app=&service=` へ）。取得できないときは「ログ検知を取得できないため含まれていません」。
- デザインとの差分: 行番号ではなくファイル名のみ表示（backend はバイトオフセットで管理し、行番号は数えない）。ルールの設定キーは `error_rules` / `log_format`（デザインの `error_detection` ではない）。パーサはアプリ単位ではなくサービスごとに表示（Service 側の `log_format` で上書きできるため）。タブ・重要度の選択は cosmic-ui の `Button` / `RadioGroup` で構成。一覧の取得は最新 200 件まで。

# Slack 通知（#17）

エラー検知・ヘルスチェック異常・自動再起動の上限到達・PC の温度の超過（#95）を Slack の Incoming Webhook に通知する（実装: `backend/thoth/notify/`）。画面は無い（backend のみ）。

## Webhook の設定
- URL は秘密情報なので `config.yaml` には書かない。thoth の環境変数 `THOTH_SLACK_WEBHOOK_URL`、無ければリポジトリ直下の `.env`（git 管理しない。雛形は `.env.example`）から読む。launchd 起動（`scripts/service.sh`）でも `.env` を置けば読まれる。
- **未設定なら通知だけ無効にして起動する**（サーバーログに info を 1 行）。`https://hooks.slack.com/` で始まらない値・空白などを含む値も警告を出して無効にする（任意の宛先へ送らないため。起動は止めない）。`.env` は `KEY=VALUE`（`export` 前置・引用符・行末の ` # コメント` に対応）。URL はログに出さない（送信失敗のログは HTTP ステータスか例外の型名のみ）。
- 読み込みは起動時のみ（変更の反映には thoth の再起動が必要）。

## 通知の条件（`config.yaml` の `notify`）
| キー | 既定 | 説明 |
|---|---|---|
| `interval` | 10 | 通知対象を調べる間隔（秒） |
| `min_severity` | `error` | 通知するエラー検知（#16）の重要度の下限。`error` なら error のみ、`warn` なら warn も |
| `health` | true | ヘルスチェック（#12）が `unhealthy` になったとき・そこから `healthy` に回復したときに通知する |
| `auto_restart` | true | 自動再起動（#13）が上限に達して止まった（`gave_up`）ときに通知する |
| `cooldown` | 600 | 同じ対象を再通知しない秒数 |
| `include_line` | true | エラー検知の通知に最新のログ行（先頭 200 文字）を含める。ログに秘密情報が出るアプリでは false にする |
| `temperature` | true | PC の温度（#95）の閾値超過と回復を通知する |

- 対象: エラー検知はアプリ・サービス・ルールの組、ヘルスチェック・自動再起動はサービス、温度はセンサーと段階（注意・危険）の組。
- ヘルスチェックの回復は、異常になったサービスだけ通知する（異常の通知を抑制していても回復は通知し、抑えた回数を添える）。停止などで `unknown` になったら回復は通知しない。
- 自動再起動の上限到達も、同じサービスは `cooldown` の間は再通知しない（手動で起動して解除→再び上限到達、の繰り返し）。

## 連投の抑制
- `interval` ごとに集めた通知は **1 通にまとめて送る**（1 通 20 項目まで。超えた分は「ほか n 件」）。同じ対象の複数件は「n 件」と最新行 1 つにまとめる。
- 同じ対象は前回の通知から `cooldown` 秒の間は再通知しない。その間に抑えた件数は数えておき、期間が明けたら「前回の通知後に n 件」として 1 回通知する（期間明けに新しい検知があれば、その通知に合算する）。フラッピング（異常と回復の繰り返し）の異常側も同じく抑える。
- 状態はメモリに持つ。**thoth 起動時点で既にある検知結果・上限到達は通知しない**（再起動のたびに再送しないため）。ヘルスチェックは起動後の判定で `unhealthy` なら通知する。
- エラー検知は `error_event` の id で続きを追う。保持期間切れで表が空になり id が振り直された場合はカーソルを戻す。
- 送信（タイムアウト 5 秒）に失敗した通知は再送しない（サーバーログに警告。連続した失敗は最初の 1 回のみ）。失敗した対象もその時点から `cooldown` が始まる。通知の失敗は監視・検知の動作に影響しない。

# CPU・メモリ収集（#18）

thoth が稼働中と把握している process サービスの CPU・メモリを `psutil` で定期的に取得して保存する（実装: `backend/thoth/resources/collector.py`、`backend/thoth/api/resources.py`）。時系列グラフ・期間選択・間引きは #19（下の「リソースのグラフと間引き（#19）」）。デザインは `docs/design-prompt-ui-resources.md` の指示で追加したもの。

## 設定（`config.yaml` の `resources`）
| キー | 既定 | 説明 |
|---|---|---|
| `interval` | 30 | 収集間隔（秒）。負荷を抑えるため 5 未満はエラー |
| `retention_days` | 7 | 収集結果（`resource_sample`）の保持期間（日）。1 時間ごとに古いものを削除する |

## 収集の動作
- 対象は `ProcessManager.status()` で稼働中と判定したサービスの PID（PID ファイル・thoth 起動のどちらも。PID 再利用の照合は既存の判定に従う）。定期ジョブ（`kind: scheduled`）は対象外。
- **プロセスツリー単位**: 本体と子孫プロセスの合計。子孫は 1 回の収集で 1 度だけ作る親子表（全プロセスの `ppid`）から辿る（サービスごとに全プロセスを走査しない）。thoth は `start_new_session` で起動するが、デーモン化して親子関係が切れたプロセスは数えない。
- **CPU 使用率**: 前回収集時からの CPU 時間（user + system）の増分を経過時間で割る（1 コア = 100%。複数コアを使うと 100% を超える）。`psutil.cpu_percent` のような待ち時間は入れない。前回の値が無い初回（起動直後・thoth 再起動直後）は求められないので `null`。前回以降に生まれた子プロセスは CPU 時間をすべて計上し、途中で終了した子の分は数えない。
- **メモリ**: RSS の合計（共有ページは重複して数えるため、実際の使用量より大きく出ることがある）。USS は取得コストが大きいため使わない。
- 本体が読めない（終了・権限なし）サービスは保存しない（API では `unavailable`）。1 回の失敗でループを止めない。停止時、スレッドで実行中の収集の結果は保存しない。収集は `asyncio.to_thread` で実行し、1 回の所要時間を `last_duration_ms` として API で返す（負荷の確認用。メモリに持つだけで保存しない）。

## API
- `GET /api/resources`: `collector`（`interval` / `retention_days` / `last_run_at` / `last_duration_ms` / `last_error_at`（収集が例外で失敗した最後の時刻。メモリのみ））と、process サービスごとの最新値（`state`: `ok` / `pending`（稼働中だが今の PID の値が無い、または値が `interval` の 3 倍（下限 60 秒）より古い）/ `unavailable`（直近の収集で本体を読めなかった。権限など）/ `stopped`、`pid` / `cpu_percent` / `rss_bytes` / `num_procs` / `sampled_at`）。
- `GET /api/resources/{app_id}/{service_id}/history?limit=`（新しい順。既定 120、最大 2000）。#19 のグラフ用。

## UI
- `/resources`（`frontend/components/ResourcesView.tsx`、`lib/resources.ts`）。概要タイル（監視中のサービス数・合計 CPU・合計メモリ・収集間隔・最終収集・収集の所要時間）と、サービスごとの現在値（状態バッジ・CPU・メモリ・プロセス数・PID・収集日時・「APPS で確認」）。並べ替え（アプリ順 / CPU の高い順 / メモリの多い順）と「停止中も表示」。デスクトップは表（cosmic-ui の `Table`）、モバイルはカード。5 秒ポーリング（タブ非表示中は停止。取得に失敗しても続け、最後の値を残して警告を出す）。状態: 読み込み中・監視対象なし・収集待ち（thoth 起動直後で未収集）・取得エラー（再試行）・収集の失敗（`last_error_at` が最終収集より新しい）・取得できないサービス（`unavailable`）。
- 使用している cosmic-ui: `Table`（#18 で取り込み。`TableHead` に `scope` / `colSpan` を通す最小限の変更あり）、`RadioGroup`、`Switch`、`Button`。
- CPU・メモリの横棒メーター（`components/apps/parts.tsx` の `Meter`）: cosmic-ui に該当部品が無いため、判断を仰いだうえで `Badge` と同じく Tailwind のユーティリティだけの小部品とした（独自 CSS は持たない）。長さは表示中の最大値に対する割合で、CPU は 100%（1 コア）を下限にし、100% の位置に目盛り線を置く。1 コア超えは色と「約 n コア」の文言で示す。値は `role="img"` の `aria-label` で数値として読み上げる。
- デザインとの差分: グループ見出しのアプリ状態バッジ・「操作中」バッジは出さない（API に無い）。CPU の初回（`null`）は「計測中」と表示する。

# リソースのグラフと間引き（#19）

収集した CPU・メモリ（#18）の時系列グラフと期間選択、古いデータの間引き（実装: `backend/thoth/resources/downsample.py`・`series.py`、`backend/thoth/api/resources.py`、`frontend/components/resources/GraphPanel.tsx`）。デザインは `docs/design-prompt-ui-resource-history.md` の指示で追加したもの。

## 間引き（ダウンサンプリング）
- 生データ（`resource_sample`、収集間隔ごと）は `resources.raw_retention_hours`（既定 24 時間）まで保持し、過ぎたものを **5 分ごとの集約**（`resource_rollup`: 平均・最小・最大・最大プロセス数。平均だけだとスパイクが消えるため最大・最小も持つ）に置き換えて削除する。集約は `resources.retention_days`（既定 7 日）を過ぎたら削除する。
- 1 時間ごとに実行（収集ループの中。#18 の削除と同じタイミング）。境界は 5 分に切り下げ、バケットの途中で切らない。再実行・設定変更で同じバケットに重なっても既存の集約へ重み付きで足すので欠けない。1 回に 5000 件ずつ処理する。
- DB の大きさは「24 時間の生データ ＋ 5 分集約 × 保持日数」で頭打ちになる（既定ならサービスあたり約 2880 行 ＋ 2016 行）。
- `resources.raw_retention_hours` は 1 以上（1 時間の表示は生データだけで描くため）。`retention_days` が短いと生データもそれで削除される。

## API
- `GET /api/resources/{app_id}/{service_id}/series?range=1h|6h|24h|7d`（既定 `1h`）。`points`（`at` / `cpu_avg` / `cpu_min` / `cpu_max` / `rss_avg` / `rss_min` / `rss_max` / `num_procs`）と、期間内の `stats`（CPU・メモリの平均・最大・最小）、`resolution_seconds`、`aggregated`（平均に集約した点か）、`since` / `until`、`retention_days`。
- 粒度は期間で変わる: 1 時間=生データ（収集間隔）/ 6・24 時間=5 分平均 / 7 日=1 時間平均。生データと 5 分集約を両方読み、5 分のセルにそろえてから目的の粒度へ重み付きで束ねる（同じ期間に生データと集約が混ざっても正しい）。CPU は求められたサンプルだけで平均する（初回の `null` は入れない）。値が無い時間帯の点は出さない（画面が「データなし」にする）。
- 旧 `GET /api/resources/{app}/{svc}/history?limit=` は新しい順の生データで、変更なし。

## UI
- `/resources` の各サービス行（モバイルはカード）の「グラフ」で、その行の下（カード内）にグラフパネルが開く。同時に開けるのは 1 サービスまで。閉じるとボタンへフォーカスを戻す。停止中のサービスの履歴も見られる。
- パネル: 期間（1 時間 / 6 時間 / 24 時間 / 7 日。cosmic-ui の `RadioGroup`、既定 1 時間）、CPU とメモリの 2 つの面グラフ（期間内の平均・最大・最小つき。CPU は 1 コア = 100% の点線）、集約した期間は最大値を薄い帯で重ねる。値が無い時間帯（thoth・サービスの停止、期間の先頭・末尾を含む）は線を繋がず薄い背景と「データなし」で示す（点の間隔の 2.5 倍を超えると欠落とする）。1 時間は一覧と同じ 5 秒ごとに追従し、それ以外は自動更新せず「更新」ボタンと最終更新時刻を出す。状態: 読み込み中・データなし・取得エラー（再試行）・点が 1〜2 個の収集中。追従中の取得失敗は最後のグラフを残して警告する。
- アクセシビリティ: グラフはフォーカスでき、矢印・Home/End・PageUp/PageDown で時刻を移動してツールチップと読み上げ（`aria-live`）で値を確認できる。`aria-label` に平均・最大・最小とデータなしの箇所数を入れる。
- 使用している cosmic-ui: `Chart`（`components/ui/chart.tsx`。Chart.js のラッパー。取り込み元 `rizznme/cosmic-ui` の `src/components/ui/chart.tsx` を #19 で追加。`chart.js` を依存に追加。**thoth 変更（最小限）**: `config` の変更をデータ・オプションに反映する（プラグインは初回のみ。Chart.js の `Config.plugins` は getter のみで差し替え不可なため、データなし帯の範囲は `options.plugins.thothGaps.ranges` 経由で更新する）、アンマウント時に破棄する、`onChart` でインスタンスを渡す）、`RadioGroup`、`Button`。
- デザインとの差分: 「データなし」は斜線ではなく薄い背景（Chart.js のプラグイン）で描く。ホバーのツールチップは Chart.js 標準（CPU とメモリの縦線の同期はしない。キーボード操作では両方のグラフを同じ時刻にそろえる）。保持期間の注記は仮値ではなく実際の設定名（`raw_retention_hours`・`retention_days`）を示す。デザイン上の保持期間（生データ 2 時間・5 分平均 2 日・1 時間平均 30 日）と異なり、実装は 2 段階（生データ 24 時間 ＋ 5 分集約 7 日。7 日表示の 1 時間平均は読み出し時に 5 分集約から計算）。

# AI ログ分析（#20）

ERRORS 画面で選んだ検知結果（#16）1 件を Claude Code CLI（`claude -p`）に分析させ、要約・原因の推定・対処の提案と、機密情報らしき文字列の検出を保存・表示する（実装: `backend/thoth/ai/`、`backend/thoth/api/ai.py`、`frontend/components/ErrorsAi.tsx`）。デザインは `docs/design-prompt-ui-ai-analysis.md` の指示で追加したもの。

## 方針
- 各アプリのログには機密情報を含めない前提で、AI にはログをそのまま渡す。機密情報らしきものが含まれていたら「異常」として検出し、UI と Slack（#17）に通知する。
- AI は `AIProvider`（`complete(prompt) -> str`）で抽象化し、実装は `ClaudeCodeProvider`（`claude -p --output-format json --tools "" --no-session-persistence`）。**組み込みツールをすべて無効**にし、環境変数は最小限（`PATH` / `HOME` など ＋ `ANTHROPIC_*` / `CLAUDE_*`。Slack の Webhook は渡さない）・作業ディレクトリは一時ディレクトリ・`--strict-mcp-config` とし（ログは信頼できない入力で、プロンプトインジェクションでファイル・コマンドを触らせない）、プロンプトは標準入力で渡す（argv・シェルに載せない）。

## ジョブ
- `ai_analysis`（マイグレーション 0009）: `status` = `pending` / `running` / `succeeded` / `failed`。`app_id` などは検知時点の値を残す。`causes` / `suggestions` / `sensitive` は JSON 文字列。
- `AiAnalyzer`（lifespan の常駐ワーカー）が pending を 1 件ずつ実行する（subprocess は別スレッド）。同じ検知への二重投入は `submit` のロックで原子的に防ぐ（409）。thoth 停止時に実行中の CLI は止めない（最長 `ai.timeout` 秒で終わる）。再起動時に pending / running で残っていたジョブは `failed`（`interrupted`）にする。保持期間（`ai.retention_days`）を過ぎたものは 1 時間ごとに削除。
- 検知行の前後（最大 `ai.context_lines` 行、前 75%・後ろ 25%。ファイルから 256KB まで）をプロンプトに埋め込み、JSON（summary / causes[text, confidence, evidence] / suggestions / sensitive）で返させる。ログが読めなければ検知行だけで分析する。
- 失敗の種別（`failure_kind`）と理由（`failure_message`。機密情報らしき部分は伏せる）が残る: `usage_limit`（利用上限）/ `timeout` / `cli_error`（異常終了）/ `not_found`（claude コマンドなし）/ `bad_output`（出力を解釈できない）/ `interrupted`。

## 機密情報の検出と通知
- AI の検出に加え、**ルールベース**（`ai/sensitive.py`。API キー・トークン・パスワード・秘密鍵・Bearer・JWT・URL 内の認証情報など）でも前後のログを走査し、結果を統合する（AI の見落としを補う）。種別は `api_key` / `token` / `password` / `private_key` / `other`。
- **AI（claude CLI）へはログをそのまま渡す**（issue の決定。機密情報を検出するために必要）。一方、thoth が**保存・表示・通知する値は常に伏せ字**（`●●●●`。先頭 2 文字だけ残す）: `ai_analysis.line`（検知行）も保存時に伏せ、AI の応答の抜粋も伏せ字処理を通す（伏せ字の無い抜粋は「抜粋は表示しません」にする）。なお既存の ERRORS 検知結果（#16）の行は元から生のまま（別 issue の範囲）。
- 検出があれば Slack に 1 通通知（Webhook 未設定なら通知しない。URL・値は出さない）。UI は ERRORS 上部の警告バナー、「AI 分析」タブのバッジ、ダッシュボードの「要対応」（「機密情報の検出」）に出す。これらの対象は**未確認**の検出だけ。
- **確認済み（#83）**: 分析結果の「機密情報の検出」欄の「確認済みにする」（確認ダイアログあり。取り消しは無い）で `ai_analysis.sensitive_acknowledged_at`（マイグレーション 0012）を記録する。結果やログを開いただけでは確認済みにしない。検知結果（`error_event.acknowledged_at`）の確認済みとは別に管理する。同じ検知（`event_id`。保持期間後の id 再利用に備えて app / service / ルール名 / ファイル名 / 検知行の一致と、検知日時以降に作られたことも条件）の、その分析以前の未確認の検出もまとめて確認済みにし、後の再分析で検出されれば改めて警告する。検出の記録は残り、履歴・結果には「確認済み」と表示する（「機密情報ありのみ」の絞り込みには含む）。ログファイル内の文字列は変更しない。Slack 通知は変わらない。デザインは `docs/design-prompt-ui-ai-secret-ack.md` の指示で追加したもの。

## 設定（`config.yaml` の `ai`）
`command`（既定 `claude`）・`timeout`（300 秒）・`context_lines`（200）・`retention_days`（30）・`model`（省略可）。

## API
| メソッド・パス | 内容 |
|---|---|
| `POST /api/ai/analyses` | `{"event_id": n}` で分析ジョブを作る（202。CSRF 必須）。同じ検知に pending / running があれば 409、検知がなければ 404 |
| `GET /api/ai/analyses` | ジョブ一覧（新しい順）。`status` / `sensitive_only`（確認済みを含む）/ `sensitive_unacked_only`（未確認だけ）/ `event_id` / `limit`。応答は `analyses` / `total` / `summary`（件数・実行中・失敗・未確認の機密情報あり）/ `slack_enabled` |
| `GET /api/ai/analyses/{id}` | 1 件 |
| `POST /api/ai/analyses/{id}/ack-sensitive` | 機密情報の検出を確認済みにする（CSRF 必須。#83）。分析がなければ 404、成功していないか検出がなければ 422。再実行しても最初の日時を保つ。応答は更新後の分析 |

## UI
- `/errors`: 検知結果の各行に「AI で分析」（分析済みの行は状態バッジと「結果を見る」）。結果は cosmic-ui の `Sheet`（右側）。「AI 分析」タブに履歴（状態・機密情報ありで絞り込み）。5 秒ポーリングで状態を更新（完了・失敗は 1 回だけ読み上げ）。
- デザインとの差分: 検知行の行番号は持たない（ファイル名のみ）。モバイルでもシートは右側（下から開く形にはしない）。Slack 通知の案内は `config.yaml` の項目ではなく Webhook 環境変数（`THOTH_SLACK_WEBHOOK_URL`）の有無を示す。成功時の読み上げ領域は `Sheet` の中に置く（開いている間、外側は支援技術から隠れるため）。失敗の種別は backend の `failure_kind`（デザインの `rate_limit` / `cli_exit` / `parse` は `usage_limit` / `cli_error` / `bad_output`）。

## 改善 issue の作成（#71）
分析結果（成功し、原因の推定か対処の提案が 1 件以上あるもの）から、対象アプリのリポジトリに「改善点の検討・修正」を依頼する issue を作る（実装: `backend/thoth/ai/issue.py`、`backend/thoth/api/ai.py`、`frontend/components/ErrorsAiIssue.tsx`）。デザインは `docs/design-prompt-ui-ai-issue.md` の指示で追加したもの。

- **宛先**: アプリ定義（`apps.yaml`）の `repository`（GitHub の `owner/name`。形式が不正なら読み込みエラー）。未設定のアプリでは作成できない（UI はボタンを無効にし理由を表示）。
- **作成手段**: GitHub CLI の `gh issue create --repo <owner/name> --title <title> [--label <l>...] --body-file -`。argv・`shell=False`、本文は標準入力で渡す。作業ディレクトリは一時ディレクトリ、環境変数は最小限（`PATH` / `HOME` などと `GH_*`。Slack の Webhook などは渡さない）。認証は gh 自身のログイン状態を使い、thoth はトークンを保存しない。実行部分は `IssueCreator`（`GhIssueCreator`）に切り出し、テストではモックに差し替える。
- **下書き**: AI は呼ばず、保存済みの分析結果からテンプレートで作る。タイトルは `[thoth] <サービス名>: <要約の 1 文目>`（80 文字まで）。本文は 概要 / 検知情報（アプリ・サービス・ルール・ファイル名・検知日時・検知行）/ 原因の推定（確度・根拠）/ 対処の提案（チェックリスト）/ AI の推定である旨の注記。
- **機密情報**: 機密情報の検出がある分析は、検知行・根拠の抜粋を本文に入れず、種別と件数だけを書く。送信直前に、ユーザーが編集したタイトル・本文全体へ `sensitive.redact` をかける。gh のエラーメッセージも `redact` を通してから返す。
- **重複防止**: `ai_analysis` の `issue_url` / `issue_number` / `issue_created_at`（マイグレーション `0010`）に記録する。作成はプロセス内のロックで直列化し、`issue_url` が既にあれば 409。保持期間（`ai.retention_days`）で分析が削除されても GitHub 側の issue には影響しない。
- **失敗の種別**: `not_found`（gh が無い）/ `auth`（未ログイン・権限なし）/ `timeout` / `cli_error`。502 で `{"detail": {"kind", "message"}}` を返す。

### 設定（`config.yaml` の `github`）
`command`（既定 `gh`）、`timeout`（既定 30 秒）、`labels`（issue に付けるラベル。既定 `[]`。リポジトリに存在しないラベルを指定すると gh が失敗する）。未知キーはエラー。

### API
| メソッド・パス | 内容 |
|---|---|
| `GET /api/ai/analyses/{id}/issue-draft` | 下書き（`repository` / `title` / `body` / `labels` / `has_sensitive`）。作成済みは 409、成功していない・改善点が無い・`repository` 未設定は 422（`detail.reason`: `already_created` / `not_succeeded` / `no_improvements` / `no_repository`）。分析が無ければ 404 |
| `POST /api/ai/analyses/{id}/issue` | `{"title", "body"}`（編集後）で作成（CSRF 必須）。成功は `issue_url` / `issue_number` / `issue_created_at`。作成済みは 409、作成できない分析は 422、gh の失敗は種別つきの 502 |

`AnalysisOut` に `repository` / `issue_url` / `issue_number` / `issue_created_at`、`GET /api/apps` の各アプリに `repository` を含める。gh の実行は同期の `def` エンドポイント（スレッドプール）内で行い、イベントループを塞がない。

### UI
- 分析シート（`ErrorsAi.tsx`）の「対処の提案」の下に「issue を作成」（`ErrorsAiIssue.tsx` の `IssueBlock`）。作成可能なら宛先リポジトリを添え、`repository` 未設定ならボタンを無効にして理由を表示、作成済みなら「issue #n」バッジ・作成日時・「GitHub で開く」（新しいタブ）。成功以外・改善点なしの分析では出さない。
- 確認ダイアログ（cosmic-ui の `Dialog`。`Input` / `Textarea` は #71 で `dialog` / `textarea` を取り込み）: 宛先リポジトリ・ラベル・元の分析、編集できるタイトルと本文（Markdown、文字数つき）、公開の注意書き（機密情報ありの分析なら種別と件数だけを記載している旨も）。初期フォーカスは「キャンセル」。作成中はキャンセル・Esc・外側クリックで閉じない。失敗は種別ごとの案内を出し、入力内容を残して「もう一度 GitHub に作成」できる。成功・失敗はライブリージョンで読み上げ、成功時は「GitHub で開く」にフォーカスを移す。
- 「AI 分析」タブの履歴: issue を作成済みの行に「issue #n」バッジと「GitHub」リンク（行のボタンの外に置き、押してもシートは開かない）。
- デザインとの差分: 成功時の「送信前に n か所を伏せ字にしました」は出さない（backend は伏せ字の件数を返さない）。下書きの検知行の行番号・ルール id は持たない（#20 と同じ）。

# バージョン表示（#68）

- バージョンの正は `backend/pyproject.toml` の `version`。`GET /api/version` が `importlib.metadata.version("thoth")` で読み、`{"version": "0.1.0"}` を返す（`uv sync` でパッケージとしてインストールされるため）。取得できない（`PackageNotFoundError`）ときは 500 にせず `{"version": null}`。参照専用で CSRF ヘッダーは不要。`/api/health` は変えない。
- 反映: `version` を変えたら `uv sync` して backend を再起動する（frontend のコード変更・再ビルドは不要）。
- UI（`AppShell.tsx`）: サイドバーとドロワーは「THOTH」の直下に `v0.1.0`（補助テキスト。THOTH に重ねて置き、有無でロゴ・ナビの位置が変わらない）、モバイルヘッダーは「THOTH」の右に小さく表示。サイドバー折りたたみ時は出さない。読み上げは「バージョン 0.1.0」。
- 取得は `components/shell/useVersion.ts` がページを開いている間に 1 回だけ（定期更新の対象外。サイドバー・ヘッダー・ドロワーで共有）。取得中・取得失敗・`null` のときはバージョン表示を出さない。

# スリープ防止（caffeinate）（#78）

Mac がアイドルスリープすると、管理対象のサービスと thoth の常駐ループ（ヘルスチェック・自動再起動・エラー検知・リソース収集）が止まり、LAN / VPN からも使えなくなる。thoth の画面から macOS 標準の `caffeinate` を開始・停止する（実装: `backend/thoth/caffeinate/manager.py`、`backend/thoth/api/caffeinate.py`、`frontend/components/shell/Caffeinate.tsx`）。デザインは `docs/design-prompt-ui-caffeinate.md` の指示で追加したもの。

- **起動方法**: プロセス制御（#5）と同じく argv・`shell=False`・`start_new_session`。argv は `[<command>, <flags...>, "-w", <thoth の PID>]`。コマンド・フラグは設定から組み立て、API は受け取らない。起動直後に終了していたら失敗（500）。
- **thoth が落ちたときの後始末**: `-w <thoth の PID>` により、thoth が異常終了・kill されても caffeinate は一緒に終わる。lifespan の終了処理では止めない（`-w` に任せる）。
- **停止**: DB に記録した PID と起動時刻（`ps` の lstart、`thoth/process/ps.py`）が一致し、コマンド名が設定の `command` と同じプロセスにだけ SIGTERM を送る（3 秒待っても終わらなければ失敗）。照合が合わない（PID 再利用・thoth の外で起動した caffeinate）ものには触れない。`pkill` / `killall` は使わない。
- **状態の保持**: `caffeinate_state`（1 行。マイグレーション `0011`）に「有効にしたい」意思 `enabled` と、実行中の `pid` / `proc_started` / `started_at` を保存する。thoth の起動時（lifespan）に、DB に行が無ければ `enabled_on_start` で作り、`enabled` なら caffeinate を起動し直す（旧 caffeinate は `-w` で thoth と一緒に終わっているため）。
- **異常**: `enabled` なのにプロセスが無い（想定外に終了した）ときは `state: stopped` と `message` で知らせる。自動では起動し直さない。画面から開始し直すか、停止で意思を「停止」に戻す（このときシグナルは送らない）。
- **排他**: 開始・停止はプロセス内のロックで排他にし、操作中の別操作は 409。

## 設定（`config.yaml` の `caffeinate`）
`command`（既定 `/usr/bin/caffeinate`）、`flags`（既定 `["-i"]`。`-i` / `-d` / `-m` / `-s` / `-u` の許可リストに限り、空は不可）、`enabled_on_start`（既定 `false`。初回起動時だけ使う）。未知キー・許可外のフラグは起動時にエラー。

## API
| メソッド・パス | 内容 |
|---|---|
| `GET /api/caffeinate` | `state`（`running` / `stopped` / `unsupported`）、`enabled`、`pid`、`since`（UTC）、`flags`、`message`。macOS 以外・コマンドが無い環境は `unsupported` |
| `POST /api/caffeinate/(start\|stop)` | CSRF 必須（Origin/Referer と `X-Thoth-Request: 1`）。ボディは受け取らない。成功時は操作後の状態を返す。実行中の start・停止中（`enabled` も false）の stop・操作中は 409、非対応環境の start は 400、起動・停止の失敗は 500。エラーメッセージに絶対パスや例外の詳細を含めない |

## UI
- 状態は `CaffeinateProvider`（`AppShell` 内）が 5 秒ごと（`usePolling`、一覧の定期更新と同じ周期）に取得し、サイドバー・ドロワー・モバイルヘッダーで共有する。取得に失敗してもこの表示だけ「取得できません」（操作は無効）になり、他の画面操作は続けられる。初回の取得前は「取得中」（操作は無効）。
- サイドバー（ドロワー）: 更新・一時停止の操作と「バックエンド接続中」の間に「スリープ防止」の行。コーヒーカップのアイコンと状態ドット、状態（実行中 / 停止中 / 異常 / 非対応 / 取得できません）、補助テキスト（実行中は「12:34 から」。title にフラグと PID。異常は `message` を警告色）、cosmic-ui の `Switch` で開始・停止。操作中はスピナーを出してスイッチを無効にする。停止は確認ダイアログを出さない。
- 折りたたみ時はアイコンと状態ドットのボタンだけで、title に「スリープ防止: 実行中（クリックで停止）」。クリックで開始・停止する。
- モバイルヘッダー: 接続状態ドットの左に小さなアイコン（状態ごとに色を変える。操作は置かない）。読み上げは「スリープ防止 実行中」。
- 操作の成功・失敗はトースト（`components/shell/toast.tsx`。共通シェルに 1 つだけ置き、APPS 画面のトーストと共有する）。409 は「スリープ防止の操作が競合しました」とし、状態を取り直す。
- デザインとの差分: 取得失敗の補助テキストは API のパスを出さず「状態を取得できません」とする。開始成功のトーストに起動したコマンドは出さない。

# リリース・配布（#69）

- **配布物**: GitHub Releases の `thoth-<version>.tar.gz`（＋ `.sha256`）。対象は macOS（Apple Silicon）。中身は `SETUP.md` / `VERSION` / `LICENSE` / `.env.example` / `backend/`（ソース＋`uv.lock`。利用者が `uv sync --frozen`）/ `frontend/`（standalone ビルド済み。`server.js` を `node` で起動し、npm・ビルドは不要）/ `config/*.example` / `scripts/`。利用者固有の状態（`.env`・`config/config.yaml`・`config/apps.yaml`・`config/apps.d/`・DB・ログ）は含めない。
- **バージョン**: 正は `backend/pyproject.toml`。`frontend/package.json` は追従し、`release.yml` がタグと 3 者の一致を検証する。
- **ワークフロー**（`.github/workflows/release.yml`、`v*.*.*` タグの push）: validate-version（タグ・`pyproject.toml`・`package.json` のバージョン一致、タグが `master` 上・merge commit でない・件名が `v<version> リリース` で始まる・本文が空でない）→ backend（`uv lock --check`・ruff・pytest）/ frontend（format・lint・typecheck・test・build。standalone に含まれるネイティブモジュールを macOS 向けにするため `macos-latest` でビルド）→ package-and-release（tarball 組み立て、必須ファイルの欠落・利用者固有ファイル（`.env`・設定・DB・PID）の混入の検査、リリースノート＝タグが指すコミットの本文、`gh release create`）。`concurrency` で同じタグの二重実行を防ぐ（キャンセルしない）。リリース PR は squash merge で、件名・本文を編集してマージする（`CONTRIBUTING.md`）。
- **`/api/*` の中継**: Route Handler が実行時に `BACKEND_URL` を読むため、ポートを変えてもビルドし直す必要はない（`rewrites` は使わない）。
- **起動**（`dist/scripts/start.sh`）: 展開先直下の `.env` から `LAN_IP` / `TAILSCALE_IP` だけを読む（`lib.sh` の `load_env_file`。`source` せず `KEY=VALUE` を解釈し、起動時の環境変数を優先）。Webhook URL は export せず backend が `.env` から直接読む（export すると管理対象アプリの環境に渡るため。`build_env` も多層防御として子プロセスの環境から `THOTH_SLACK_WEBHOOK_URL` を除く）。backend は `backend/.venv/bin/python -m thoth.main`（`uv run` を介さない。#82）、frontend は `node --require <ROOT>/scripts/set_process_title.cjs <ROOT>/frontend/server.js`（`NODE_ENV=production`・`HOSTNAME`・`PORT`・`BACKEND_URL`。Webhook URL は渡さない）。`server.js` を絶対パスで渡すのは、Next.js が設定するプロセス名が元の argv より長いと macOS の `ps` に環境変数が表示されるため。起動前検査（launchd 登録済み・起動済み・ポート使用中）は開発用と共通（`lib.sh` の `guard_start` / `check_port_free`）。
- **常時起動**: `dist/scripts/service.sh` は前提検査（`backend/.venv`・`frontend/server.js`・`node`・`uv`）だけを定義し、本体は開発用と共通の `scripts/service_common.sh`。frontend の plist（`dist/scripts/com.nosetech.thoth.frontend.plist.example`）は `node --require … server.js` を起動する。Webhook URL は plist に埋め込まない（backend が `.env` から読む）。backend の plist には `THOTH_CONFIG` と、指定があれば `LAN_IP` / `TAILSCALE_IP` を入れる（管理対象アプリの起動モードの `${LAN_IP}` 展開を `start.sh` 起動時と揃える。開発用も同じ）。
- **引き継ぎ**（`dist/scripts/migrate.sh <旧展開先> [--with-logs] [--force]`）: 書き込む前に、旧 `config.yaml` を新バージョンのローダーで検証し、旧 DB の `alembic_version` が新バージョンの既知のリビジョンか確認し、`db.path` / `log.dir` が新旧で同じファイルを指していないか・新バージョンが起動中でないかを確認する（いずれかに該当すれば何も書かずに停止）。DB の読み取り・コピーは新バージョンの Python の `sqlite3`（オンラインバックアップ。`sqlite3` コマンドは不要）。`config.yaml`（並行稼働時に衝突する `instance` / ポート / `db.path` は警告のみ。新旧の `config.yaml.example` の差分をヒント表示）、アプリ定義（`apps.path` の解決先と同階層の `apps.d/*.yaml`。展開先外の絶対パスならコピーしない。コピー後に新バージョンのローダーで検証し、不正なら警告）、DB（`--force` の退避では `-wal` / `-shm` も同じ名前で退避）、`.env`（権限を維持。値は出力しない）、`logs/`（`--with-logs`。PID ファイルは除く）。既存ファイルはスキップ、`--force` で `.bak-<timestamp>` に退避。旧展開先は変更しない。
- **リリース準備**: `.claude/skills/release-prepare`（`disable-model-invocation: true`）。`release/v<version>` → `master` 宛 PR まで。手順と `dist/` の対応表は `CONTRIBUTING.md`。

# thoth 自身の監視（#72）

- **対象範囲**: thoth 自身の backend / frontend を、組み込みの監視専用アプリ `thoth`（表示名 THOTH）として LOGS（#15）・ERRORS（#16）・RESOURCES（#18 / #19）・AI 分析（#20）の対象にする。`apps.yaml` には書かず、`backend/thoth/selfmon/builtin.py` が設定から組み立てる（services は `backend` / `frontend`、`log_paths` は `log.dir` 配下の `backend.log` / `frontend.log`、`repository` は `nosetech/thoth`）。
- **監視系と制御系の分離**: `RegistryHolder.monitored`（THOTH を先頭に含む）は監視系（ログ・エラー検知・リソース収集・AI 分析と各 API）、`RegistryHolder.registry`（`apps.yaml` のアプリだけ）は制御系（`/api/apps`・プロセス制御・一括操作・ヘルスチェック・自動再起動・モード切替・通知のヘルス/自動再起動）が走査する。**制御系から外す理由**: thoth 自身を START/STOP/RESTART できると自己停止してしまうため。`launchd` で起動したときは PID ファイルが作られず、`ProcessManager` の PID 判定も使えない。`POST /api/config/reload` は `apps.yaml` だけを読み直すので、THOTH が消えたり重複したりしない。
- **予約 id**: `thoth` は `apps.yaml` で使えない（`AppsConfigError`）。
- **PID の特定**（`builtin_pid`）: backend は `os.getpid()`。frontend は ①start.sh の `LOG_DIR/thoth.<instance>.frontend.pid`（生存・同一ユーザーの確認で古い PID を除外）→ ②`launchctl print gui/<uid>/com.nosetech.thoth.<instance>.frontend` の `pid`（argv・`shell=False`・タイムアウト付き）の順。どちらも取れない（`npm run dev` を手で起動したときなど）場合は PID なしとし、収集は止めず、`GET /api/resources` では `state: unavailable`・`pid: null` を返す（画面は「PID 不明」）。集計・間引き・保持は既存の仕組みをそのまま使う。
- **backend の logging**: `thoth.main.run` で `logging.basicConfig`（`%(asctime)s %(levelname)s %(name)s: %(message)s`、INFO）。レベルが付くので既定の `error_rules`（ERROR レベル）で常駐ループの `logger.exception` が検知される。
- **通知ループの防止**: Slack 通知の失敗は `thoth.notify` が ERROR ログに出すため、THOTH の `error_rules` で `thoth.notify` のログ行を `exclude` する（検知 → 通知 → 失敗 → 検知のループを作らない）。通知側の `notify.cooldown` も併用される。
- **設定**: `config.yaml` の `self_monitor.enabled`（既定 true）。false で従来どおり。未知キーはエラー。
- **UI**: THOTH は LOGS / ERRORS / RESOURCES の先頭に「組み込み」バッジ付きで並ぶ。APPS・ダッシュボードには出ず、RESOURCES の「APPS で確認」も出さない。デザインは `docs/design-prompt-ui-self-monitor.md`。

# プロセス名（#82）

`ps` で他の Next.js / Python アプリと区別できるように、thoth 自身のプロセス名を変える。名前は人が見分けるためだけのもので、**停止処理は名前で探さない**（PID ファイル・記録した PID / PGID を使う。`pkill` / `killall` / ポート検索はしない）。管理対象アプリ（`apps.yaml`）のプロセスは対象外で、下記の 2 変数は子プロセスの環境から除く（`build_env`）。

| プロセス | 変数（環境変数 → `.env` → 既定の順） | 既定値 | 空文字 |
|---|---|---|---|
| backend | `BACKEND_PROCESS_NAME` | `thoth-backend` | `python …` のまま |
| frontend | `FRONTEND_PROCESS_NAME` | `thoth-frontend` | `next-server (v…)` などのまま |

- **backend**（`thoth/procname.py`）: `thoth.main.run` のログ設定直後に `setproctitle` で設定する。未インストール・設定失敗は警告ログのみで起動を続ける。`.env` は backend が直接読む。`uv run` で起動した場合、親の `uv` は改名されない（改名されるのは子の Python）。launchd の plist には、`install` / `restart` 時に環境変数 `BACKEND_PROCESS_NAME` が指定されていた場合だけ引き継ぐ。
- **frontend**（`scripts/set_process_title.cjs`）: `node --require <絶対パス>` で事前読み込みし、`PROCESS_TITLE` を `process.title` に設定して setter を無効化する（Next.js の書き戻しを防ぐ）。名前の解決は `scripts/lib.sh` の `frontend_process_name`。`start.sh`・`dev-instance.sh`・launchd の plist（開発用・配布版）で共通。
- **uv run を介さない（backend）**: `uv run` は子プロセスとして Python を起こすため、`$!` で記録する PID が `uv` のものになり、PID ファイルの PID の名前が変わらない（改名されるのは子の Python だけ）。開発用・配布版の `start.sh` と `dev-instance.sh` は `backend/.venv/bin/python -m thoth.main` を直接実行する（launchd の plist と同じ。venv が無ければ `uv sync` を案内して止める。`lib.sh` の `backend_python` / `require_backend_python`）。
- **npm を介さない**: `npm run` はサーバーを子プロセスにするため、PID ファイルが npm の PID になり、名前も変わらない。開発用の起動も `node … next/dist/bin/next <start|dev>` を直接実行する（`start` は `NODE_ENV=production`、`dev` は `NODE_ENV` なし）。`next dev` はサーバーを子プロセスにするが、`--require` を引き継ぐので親子とも同じ名前になる。
- **環境変数の漏えい防止**: macOS では `process.title` が元の argv より長いと `ps` に環境変数が表示される。そのため `--require` は `NODE_OPTIONS` ではなく引数で絶対パスを渡し、事前読み込みスクリプトは argv0・node の引数・スクリプトのファイル名のバイト長の合計（区切りは数えない）を超える名前を切り詰める。
- **動作確認用インスタンス**（`scripts/dev-instance.sh`）: 名前に `-dev` を付ける。改名すると `ps eww` に環境変数が出なくなるため、停止前の本人確認は PID・PGID・**起動時刻**の一致で行う（起動時刻の記録が無い、以前の版で起動したインスタンスは従来の環境変数の目印で確認する）。
- Linux での `ps` 表示は未検証（運用は macOS 前提）。

# PC 温度の収集と通知（#95）

ホスト（PC 本体）の CPU 温度・GPU 温度を定期的に収集して保存し、`/resources` 画面で現在値と時系列を表示して、閾値を超えたら Slack に通知する（実装: `backend/thoth/resources/temperature.py`・`temperature_store.py`、`backend/thoth/api/temperature.py`、`frontend/components/resources/TemperatureSection.tsx`）。デザインは `docs/design-prompt-ui-temperature.md` の指示で追加したもの。

## 取得手段と制約
- 対象は **Apple Silicon の macOS**。`psutil.sensors_temperatures()` は macOS では使えず、`powermetrics` は root が必要なため、外部コマンド [`macmon`](https://github.com/vladkens/macmon) を使う（sudo 不要）。Intel Mac 用の取得手段は持たない。
- **thoth は自動インストールしない。** 使う場合は利用者が `brew install macmon` を実行する。未導入でも thoth は起動・動作し、画面と API が「取得できません」と導入のヒントを返すだけ。導入後の再起動は不要（収集のたびにコマンドを探す）。
- `macmon pipe -s 1` を argv・`shell=False`・タイムアウト 10 秒で実行し、JSON の `temp.cpu_temp_avg` / `temp.gpu_temp_avg` を読む。`null`・0・範囲外は「読めない」とする。thoth の秘密情報の環境変数は渡さない。
- **GPU が休止中（使用率 0%）は `gpu_temp_avg` が `null` になることが多い**（実機の macmon 0.13.0 で確認）。その回は GPU の値を保存せず、画面は「取得できません」、グラフは、続けて欠けて線が切れた区間に挟まれた値を点で描く。GPU の回復通知は、次に値が読めた回に送る。
- launchd から起動すると `PATH` が限定されるため、`PATH` に無ければ `/opt/homebrew/bin`・`/usr/local/bin` も探す。別の場所にある場合は `temperature.command` に絶対パスを指定する。

## 設定（`config.yaml` の `temperature`）
| キー | 既定 | 説明 |
|---|---|---|
| `enabled` | true | 収集するか |
| `interval` | `resources.interval` | 収集間隔（秒）。5 未満はエラー |
| `command` | `macmon` | コマンド名か絶対パス（引数は指定できない） |
| `warn_celsius` / `critical_celsius` | 85 / 95 | 注意・危険の閾値（℃）。CPU・GPU 共通。`critical_celsius` が `warn_celsius` 未満はエラー |

保持と間引きは CPU・メモリと同じ（`resources.raw_retention_hours` を過ぎた生データは 5 分の平均・最大・最小に置き換え、`resources.retention_days` を過ぎたら削除）。テーブルは `host_temperature_sample` / `host_temperature_rollup`。

## API（読み取りのみ）
- `GET /api/temperature`: `status`（`ok` / `pending` / `unavailable` / `disabled`）、`hint`（取得できない理由と対処）、`sensor`、`interval`、閾値、`sampled_at`、`sensors`（`cpu` / `gpu` の `celsius` と `state`: `ok` / `warn` / `critical` / `unavailable`）、`has_history`（保存済みの値があるか）、`reason`（取得できない理由の区分）。
- `GET /api/temperature/series?range=1h|6h|24h|7d`: センサーごとの `points`（`at` / `avg` / `min` / `max`）と `stats`。粒度は CPU・メモリと同じ。

## 通知の条件
- `notify.temperature`（既定 true）。Webhook が未設定なら通知しないだけで収集は続ける。
- センサーごとに、`ok → warn → critical` と段階が上がったときに通知する。同じセンサー・段階は `notify.cooldown` の間は再通知せず、抑えた回数は期間明けにまとめて通知する。
- 下がる判定は閾値の 2℃ 下（ヒステリシス）。超過を通知したセンサーが `ok` に戻ったら回復を通知する。
- thoth 起動後の最初の値は基準にするだけで通知しない（起動時点の超過は通知しない）。
- 抑制のまとめ通知には、回数に加えて現在の温度・閾値・回復したかどうかを載せる。
- 通知は `notify.interval` ごとの最新値で判定する。`notify.interval` を `temperature.interval` より長くすると、短い超過を見落とすことがある。
- 画面は、今は取得できなくても記録があればグラフを出し続ける。`enabled: false` でも保存済みの値の間引き・削除は続ける。

# 公開モードの切り替え（#108）

ダッシュボードから thoth 自身の frontend の bind 先を「ローカル（`127.0.0.1`）/ LAN（`LAN_IP`）/ Tailscale（`TAILSCALE_IP`）」で切り替える（実装: `backend/thoth/selfbind/`、`backend/thoth/api/self_bind.py`、`scripts/restart_frontend.sh`、`frontend/components/dashboard/BindModeSection.tsx`）。アプリの起動モード（#6）とは別で、管理対象アプリには作用しない。デザインは `docs/design-prompt-ui-bind-mode.md` の指示で追加した `feature-108-bind-mode.html`。

- **再起動するのは frontend だけ**。backend は常に `127.0.0.1` で動き続け、起動確認・切り戻し・通知を担当する。
- **IP**: `config.yaml` の `constants` → 環境変数 → `.env` の順に解決する（自動探索しない。検証は `process/env.py` の `public_ips`）。CSRF の許可オリジンも同じ解決を使う。
- **保存**: 選んだモードは `<log.dir>/thoth.<instance>.bind_mode` に保存し、`start.sh` と `service.sh install|start|restart`（開発用・配布版）も使う。launchd のログイン時の自動起動は plist の bind 先のままなので、IP が変わった場合は `service.sh restart` で反映する。保存されていれば両方指定でも選んだ方を使う。IP が解決できなければ警告して `127.0.0.1` で起動する。未保存なら従来どおり（両方指定はエラー）。保存を取り消すには状態ファイルを削除する。`migrate.sh` は状態ファイルを引き継ぐ。
- **API**: `GET /api/self/bind-mode`（現在のモード、各モードの `available` / `reason` / `url`、`supported`、`switching`、直近の結果 `last`）。`PUT /api/self/bind-mode` は `{"mode": "local|lan|vpn"}` だけを受け付ける（CSRF 必須）。202 と新しい URL を返してから再起動する。IP 未設定・現在と同じモード・非対応の起動方法は 422、切り替え中は 409。
- **対応する起動方法**: launchd（`service.sh`）と `start.sh`。判定は、plist の `WorkingDirectory` または PID ファイルのプロセスの作業ディレクトリが、この展開先の `frontend/` であること。`npm run dev` の手動起動と `dev-instance.sh` は対象外。名前・ポートからプロセスを探して止めない。
  - launchd: frontend の plist の bind 先（`-H` または `HOSTNAME`）だけを書き換えて登録し直す。
  - start.sh: PID ファイルの frontend だけを停止して起動し直す（起動処理は `lib.sh` の `start_frontend`）。
- **確認と切り戻し**: 記録した PID が新しいホストの `frontend.port` で待ち受け、HTTP が応答することを確認する（最大 90 秒）。失敗したら保存値を元に戻して元のホストで起動し直す。切り替え中に thoth を終了する場合は、保存値を戻すだけで frontend は起動し直さない。再起動スクリプトの出力は `<log.dir>/thoth.<instance>.bind_mode.log`、直近の結果は `thoth.<instance>.bind_mode.last.json`。
- **通知**: 結果を Slack に即時送信する（`Notifier` の抑制の対象外。成功はインスタンス名・前後のモード・URL、失敗は理由と切り戻しの結果）。Webhook が未設定でも切り替えは実行する。
- **注意**: 認証（#25）が無いため、公開中は同じネットワークの利用者もモードを切り替えられる。
