# CLAUDE.md

thoth: ローカルPCのWebアプリを管理・監視するアプリ。設計の共通方針は Inkdrop「Claude Rule / system design note」に従う。

## コマンド
- backend（`backend/` で実行）: `uv sync` / `uv run python -m thoth.main` / `uv run ruff format . && uv run ruff check .` / `uv run pytest`
- frontend（`frontend/` で実行）: `npm ci` / `npm run dev` / `npm run lint` / `npm run typecheck` / `npm test` / `env -u NODE_ENV npm run build`

## ルール
- backend は常に `127.0.0.1` に bind（`BACKEND_HOST`）。ブラウザは同一オリジンの `/api/*` を呼び、frontend の Route Handler が `BACKEND_URL` へ中継する。
- 設定は YAML（`config/config.yaml`、未知キーはエラー）。アプリ登録定義も YAML を正とし、DB は状態・履歴用（#2）。
- 日時は UTC 保存（`UtcDateTime`）。マイグレーションは `0001_*.py` の連番で、`test_migration_matches_models` で乖離を検出する。
- ブランチ・PR・コミット規約は `CONTRIBUTING.md`。
- アプリ定義は `config/apps.yaml`（＋同階層 `apps.d/*.yaml`、`config.yaml` の `apps.path` で変更可。明示したパスが無ければエラー）。`GET /api/apps`、`POST /api/config/reload`（変更系は Origin/Referer と `X-Thoth-Request: 1` が必須）。
- アプリごとの定数（#104）: `apps.yaml` のアプリの `constants` は読み込み・再読み込み時に `port` / `url` / `healthcheck` / `start` / `stop` / `env` の `${NAME}` へ展開する（それ以外の `${...}` は実行時展開のまま）。秘密情報を書かない。詳細は `docs/architecture.md`「アプリごとの定数（#104）」。
- プロセス制御（#5）: `POST /api/apps/{id}[/services/{id}]/(start|stop|restart)`（Origin/Referer と `X-Thoth-Request: 1` 必須）。実行は argv・`shell=False`・`start_new_session` で、`pkill` / ポート検索での kill はしない。動作確認は検証用ポートの thoth で行い、起動・停止を試すアプリは許可されたものだけにする。詳細は `docs/architecture.md`「プロセス制御（#5）」。
- アクセスリンク（#97）: process サービスの任意項目 `url`（`http` / `https` のみ、ユーザー情報は不可）。`${VAR}` は選択中モードの定義済み `env` から展開し、status API の `url`（展開不可は `null`）で返す。`url` から秘密情報の env を参照しない。詳細は `docs/architecture.md`「アクセスリンク（#97）」。
- 共通定数・既定 modes（#92）: `config.yaml` の `constants`（`${NAME}` の展開元。優先順位は アプリの `env` ＞ `constants` ＞ thoth の環境変数。`LAN_IP` / `TAILSCALE_IP` の検証・排他は従来どおり）と `modes`（アプリが省略したときの既定）。CSRF の許可オリジンも同じ解決を使う。詳細は `docs/architecture.md`「モードの選択と IP の渡し方（#6）」。
- 一括操作（#7）: `POST /api/bulk/(start|stop|restart)?on_failure=continue|abort`（CSRF 必須）。アプリごとの成否を 200 で返す。詳細は `docs/architecture.md`「一括操作（#7）」。
- 定期ジョブ（#14）: `kind: scheduled` は `launchctl print` と `log_paths` の更新時刻・`expected_interval` で判定。`GET /api/scheduled`。詳細は `docs/architecture.md`「定期ジョブ（#14）」。
- ダッシュボード（#58）: `/` は参照専用（既存 API のみ）。「APPS で確認」は `/apps#svc-…` / `#app-…` へ遷移して該当行を強調する。詳細は `docs/architecture.md`「ダッシュボード（#58）」。
- ログ閲覧（#15）: `GET /api/logs`（一覧）・`GET /api/logs/read`（末尾 / `before` / `after` 追従、`q` / `levels`）。読めるのは `log_paths` と世代ファイルだけ（パスは受け取らない）。詳細は `docs/architecture.md`「ログ閲覧（#15）」。
- ログ行のチェックと移動（#99）: 行は inode・バイトオフセット・本文で識別し、画面の state にだけ持つ。移動は `GET /api/logs` の `inode` で世代ファイルを追い、行が一致しなければ移動しない。詳細は `docs/architecture.md`「ログ閲覧（#15）」。
- エラー検知（#16）: アプリの `error_rules`（省略時は ERROR レベルを検知、`[]` で無効）と `log_format`（パーサ。Service で上書き可）。`GET /api/errors`・`GET /api/errors/rules`・`POST /api/errors/ack`（CSRF 必須）。初めて見るファイルは末尾から読む。詳細は `docs/architecture.md`「エラー検知（#16）」。
- Slack 通知（#17）: Webhook は `.env` / 環境変数の `THOTH_SLACK_WEBHOOK_URL`（未設定なら通知しないだけで起動する。URL をログ・設定ファイルに出さない）。条件・抑制は `config.yaml` の `notify`。詳細は `docs/architecture.md`「Slack 通知（#17）」。
- CPU・メモリ収集（#18）: `psutil` で process サービスのプロセスツリー（本体＋子孫）単位に `resources.interval` ごとに収集。`GET /api/resources`（現在値）・`GET /api/resources/{app}/{svc}/history`。詳細は `docs/architecture.md`「CPU・メモリ収集（#18）」。
- リソースのグラフと間引き（#19）: 生データは `resources.raw_retention_hours`（24h）まで、以降は 5 分集約（`resource_rollup`）で `retention_days` まで。`GET /api/resources/{app}/{svc}/series?range=1h|6h|24h|7d`。グラフは cosmic-ui の `Chart`（Chart.js。`components/ui/chart.tsx`）。詳細は `docs/architecture.md`「リソースのグラフと間引き（#19）」。
- AI ログ分析（#20）: ERRORS の検知 1 件を `claude -p`（ツール無効・標準入力渡し）で分析。`POST/GET /api/ai/analyses`（POST は CSRF 必須）。機密情報はルールベース＋AI で検出し、値は常に伏せ字で保存・表示・Slack 通知。設定は `config.yaml` の `ai`。機密情報の検出は `POST /api/ai/analyses/{id}/ack-sensitive`（CSRF 必須。#83）で確認済みにでき、警告は未確認だけを対象にする（検知結果の確認済みとは別）。詳細は `docs/architecture.md`「AI ログ分析（#20）」。
- AI 分析からの改善 issue（#71）: アプリの `repository`（`owner/name`）宛てに `gh issue create`（argv・本文は標準入力。認証は gh のログイン状態）で作る。下書きはテンプレート、送信前に人が確認・編集し、送信直前に `sensitive.redact`。`GET /api/ai/analyses/{id}/issue-draft`・`POST /api/ai/analyses/{id}/issue`（CSRF 必須。1 分析 1 件）。設定は `config.yaml` の `github`。詳細は `docs/architecture.md`「改善 issue の作成（#71）」。
- バージョン表示（#68）: `GET /api/version`（`pyproject.toml` の `version` を `importlib.metadata` で返す。取得できなければ `null`）。サイドバーの THOTH の下・モバイルヘッダーの THOTH の横に表示。詳細は `docs/architecture.md`「バージョン表示（#68）」。
- プロセス名（#82）: `ps` 上の名前は `BACKEND_PROCESS_NAME` / `FRONTEND_PROCESS_NAME`（既定 `thoth-backend` / `thoth-frontend`、空文字なら変更しない、`dev-instance.sh` は `-dev` 付き）。frontend は npm を介さず `node --require scripts/set_process_title.cjs …` で起動する（`NODE_OPTIONS` は使わない）。停止は名前で探さない。詳細は `docs/architecture.md`「プロセス名（#82）」。
- PC の温度（#95）: Apple Silicon の `macmon`（任意。自動インストールしない）で CPU・GPU 温度を収集する。`GET /api/temperature`・`GET /api/temperature/series`。設定は `config.yaml` の `temperature`、通知は `notify.temperature`。詳細は `docs/architecture.md`「PC 温度の収集と通知（#95）」。
- 自動再起動（#13）: サービスの `auto_restart` を指定したものだけ。手動停止したものは再起動しない。`GET /api/auto-restart` で状況を返す。詳細は `docs/architecture.md`「自動再起動（#13）」。
- スリープ防止（#78）: `GET /api/caffeinate`・`POST /api/caffeinate/(start|stop)`（CSRF 必須）。`caffeinate` を argv・`shell=False`・`-w <thoth の PID>` で起動し、停止は記録した PID と起動時刻が一致するものだけ。「有効にしたい」意思を DB に保存し、thoth 起動時に起動し直す。設定は `config.yaml` の `caffeinate`。詳細は `docs/architecture.md`「スリープ防止（caffeinate）（#78）」。
- thoth 自身の監視（#72）: 組み込みの監視専用アプリ `thoth`（THOTH）を LOGS / ERRORS / RESOURCES / AI 分析の対象にする（`RegistryHolder.monitored`）。制御系（`/api/apps`・プロセス制御・一括操作・ヘルスチェック・自動再起動）には含めず、`apps.yaml` での id `thoth` は予約。PID は backend が `os.getpid()`、frontend が PID ファイル → launchd の順（取れなければ「PID 不明」）。設定は `config.yaml` の `self_monitor`。詳細は `docs/architecture.md`「thoth 自身の監視（#72）」。
- 公開モードの切り替え（#108）: ダッシュボードから thoth 自身の frontend だけを local / LAN / Tailscale で起動し直す（`GET/PUT /api/self/bind-mode`。PUT は CSRF 必須）。選んだモードは `<log.dir>/thoth.<instance>.bind_mode` に保存し `start.sh` / `service.sh` も使う。対応は launchd と `start.sh` のみ。詳細は `docs/architecture.md`「公開モードの切り替え（#108）」。
- リリース・配布（#69）: `v*.*.*` タグの push で `.github/workflows/release.yml` が tarball（backend はソース＋`uv.lock`、frontend は macOS でビルドした standalone）を GitHub Releases に公開する。配布専用ファイルは `dist/`（開発用との対応は `CONTRIBUTING.md`）、launchd 制御の本体は `scripts/service_common.sh` で開発用と共通。リリース準備は `/release-prepare <version>`（`master` 宛 PR まで。マージ・タグ付けは人間）。旧バージョンからの引き継ぎは `dist/scripts/migrate.sh`。詳細は `docs/architecture.md`「リリース・配布（#69）」。

## 画面デザインの実装ルール

Claude の Artifacts にあるデザインは、**UI の操作イメージ（レイアウト・状態遷移・文言・操作フロー）を固めるためのもの**であり、見た目（色・余白・border-radius・フォント・アニメーションなどの値）を忠実に再現する対象ではない。画面は、Artifact のデザインをもとに **cosmic-ui のコンポーネントを使って**実装する。

- **cosmic-ui を最優先で使う。** 独自のコンポーネント・独自の CSS は極力作らない。必要な部品は cosmic-ui から取り込む（取り込み手順は `docs/architecture.md`「フロントエンドのテーマとレイアウト（#3）」。取り込み元は `rizznme/cosmic-ui`。npm の `cosmic-ui` は無関係の別パッケージなので使わない）。
- **cosmic-ui で実装できないものは、自分で作らず判断を仰ぐ。** 該当する部品・表現が無い場合は、何が足りないか・代替案（cosmic-ui の組み合わせ、独自実装、デザイン側の変更）を示して人間に確認する。確認が取れるまで独自実装を進めない。
- Artifact の値（色・余白など）を `globals.css` や独自 CSS に移植しない。見た目は cosmic-ui のテーマ・コンポーネントに従う。デザインと cosmic-ui の見た目が違っても、Artifact に合わせるために独自 CSS を足さない（どうしても必要なら判断を仰ぐ）。
- デザイン（アプリ一覧・操作 UI、#8）: https://claude.ai/artifact/3z5oGchGZ3Z6JKKooaVLy5（アーティファクト名「thoth — アプリ管理 UI プロトタイプ」。一覧は https://claude.ai/artifacts）
- 主なファイル: `index.html`（初版は約107KB。スタイル・コンポーネント・状態ロジックを1ファイルに含む単一ページ。React はコンパイル済みの `React.createElement` 形式。cosmic-ui は使っておらず、独自 CSS で cosmic-ui 風にしたモック）。`Artifact` の `list`（`scope: "files"`）で実在を確認し、ファイルが増えた・分割された場合はすべて読む。
- 元になった指示プロンプトは `docs/design-prompt-ui-apps.md`（ヘルスチェックの状態・履歴表示 #12 は `docs/design-prompt-ui-health.md`、自動再起動の状態表示 #13 は `docs/design-prompt-ui-auto-restart.md`、定期ジョブの状態表示 #14 は `docs/design-prompt-ui-scheduled.md`、ダッシュボード #58 は `docs/design-prompt-ui-dashboard.md`、ログ閲覧 #15 は `docs/design-prompt-ui-logs.md`、エラー検知 #16 は `docs/design-prompt-ui-errors.md`、リソースの現在値 #18 は `docs/design-prompt-ui-resources.md`、リソースの時系列グラフ #19 は `docs/design-prompt-ui-resource-history.md`、AI ログ分析 #20 は `docs/design-prompt-ui-ai-analysis.md`、AI 分析からの改善 issue #71 は `docs/design-prompt-ui-ai-issue.md`、バージョン表示 #68 は `docs/design-prompt-ui-version.md`、スリープ防止 #78 は `docs/design-prompt-ui-caffeinate.md`、thoth 自身の監視 #72 は `docs/design-prompt-ui-self-monitor.md`、機密情報の検出の確認済み #83 は `docs/design-prompt-ui-ai-secret-ack.md`、アクセスリンク #97 は `docs/design-prompt-ui-app-link.md`、ログ行のチェックと移動 #99 は `docs/design-prompt-ui-log-mark.md` で追記。PC の温度 #95 は `docs/design-prompt-ui-temperature.md` で別ファイル `feature-95-host-temperature.html` を追加。公開モードの切り替え #108 は `docs/design-prompt-ui-bind-mode.md` で別ファイル `feature-108-bind-mode.html` を追加。`index.html` は約476KBになった）。デザインと `docs/` や issue の仕様に齟齬がある場合は、実装前にどちらを正とするか確認する。デザインが更新されたら、この節の URL・ファイル一覧も更新する。
- デザインのモックは単一 HTML のプロトタイプ。ダミーデータ・デモ用スイッチ（画面状態の切替、失敗の強制）・仮画面（ログ・リソース）は**実装に含めない**。画面構成・状態遷移・文言・操作フローを移植し、データは `/api/*` から取得する。
- 実装は既存の基盤（`docs/architecture.md`「フロントエンドのテーマとレイアウト（#3）」: Tailwind v4・cosmic-ui・`AppShell`）の上で行う。

**重要**: 上記 URL は `claude.ai` の認証が必要なページで、`WebFetch` では取得できない。

**実装・レビュー時は `Artifact` ツールでデザインの実ソースを直接取得し、画面構成・状態遷移・文言・操作フローを確認してから実装すること。**

1. `Artifact` の `action: "list"`、`scope: "files"`、`url` に上記 URL を指定してファイル一覧を取得する
2. `action: "read"`、`url`、`path` でファイルを取得する（複数は `paths` でまとめて取得できる。取得したファイルはスクラッチパッド配下に保存されるので、そこから対象コンポーネントの構成・状態ロジックを検索して読む）
3. **取得結果が途中で欠けていないか必ず確認する。** 欠けて対象の画面・状態の定義を取りこぼした可能性があるときは、取得できた範囲だけで実装を進めず、その旨を明記して作業を停止し、Claude のチャットでのファイル分割を人間に依頼する

`Artifact` ツールの利用には `claude.ai` アカウントでの `/login` が必要。`claude -p`（ヘッドレス）では既定で無効なので、`CLAUDE_CODE_ARTIFACT=1` で有効化する。**`Artifact` ツールが使えない場合（未ログイン・ツール無効等）はフォールバックせず、その旨を明記して作業を停止し、人間の確認を仰ぐこと。**

ブラウザ操作ツール（`mcp__claude-in-chrome__*`）は、デザインの操作イメージの確認や、完成品との比較（セルフレビュー）に使ってよい。ただし値の取得元にはしない（見た目は cosmic-ui に従う）。

### デザインの作成・変更

デザインを新規に作る・変更するときは、Claude のチャットから指示する（Artifact のファイルを直接編集しない）。指示プロンプトは `docs/design-prompt-ui-*.md` に記録する。対象画面のデザインがまだ無い場合、自分でレイアウトや配色を創作せず、人間にデザイン作成を依頼する。

