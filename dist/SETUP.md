# thoth セットアップ（配布版）

GitHub Releases（https://github.com/nosetech/thoth/releases ）の `thoth-<version>.tar.gz` を展開した状態からのセットアップ手順です。対象 OS は macOS です。

thoth は認証を持たず、登録したアプリの起動・停止やログの閲覧ができます。**信頼できるネットワーク / tailnet 内でのみ**使ってください（インターネットには公開しない）。

## 前提

- Apple Silicon の Mac（frontend は macOS arm64 でビルドしている）
- Python 3.11 以上と [uv](https://docs.astral.sh/uv/)
- Node.js 22 以上（frontend はビルド済みのため `npm` やビルドは不要）
- 任意: PC の CPU・GPU 温度を見る場合は [`macmon`](https://github.com/vladkens/macmon)（`brew install macmon`。sudo 不要）。thoth は自動インストールしません。無くても起動し、温度の欄が「取得できません」になるだけです

## 1. 展開と依存の導入

```sh
shasum -a 256 -c thoth-<version>.tar.gz.sha256   # 任意: 破損・改ざんの確認
tar xzf thoth-<version>.tar.gz
cd thoth-<version>
(cd backend && uv sync --frozen)
```

## 2. 設定

```sh
cp config/config.yaml.example config/config.yaml   # ポート・DB・ログの場所などを必要に応じて編集
cp config/apps.yaml.example config/apps.yaml       # 管理するアプリの定義（同階層の apps.d/*.yaml も読む）。例を書き換えて使う
cp .env.example .env && chmod 600 .env             # frontend の公開先IP・Slack 通知（任意）
```

- `config.yaml` が無くても既定値（backend `127.0.0.1:8900` / frontend `3900`、DB `data/thoth.db`、ログ `logs/`）で動きます。相対パスは `backend/` 基準です。
- アプリ定義（`config/apps.yaml`）が無ければ、アプリ 0 件で起動します。書き方は `config/apps.yaml.example` のコメントを参照してください（例のアプリは書き換えるか削除してください）。変更は画面の再読み込み（`POST /api/config/reload`）か再起動で反映されます。

`.env` で指定できる値:

| 変数 | 用途 |
| --- | --- |
| `LAN_IP` | 同一LAN内の別端末からアクセスする。自機のLAN IPを指定 |
| `TAILSCALE_IP` | 外出先から Tailscale 経由でアクセスする。`tailscale ip -4` のIPを指定 |
| `THOTH_SLACK_WEBHOOK_URL` | Slack の Incoming Webhook URL。未設定なら通知しないだけで起動する |
| `BACKEND_PROCESS_NAME` / `FRONTEND_PROCESS_NAME` | `ps` 上のプロセス名。未設定なら `thoth-backend` / `thoth-frontend`、空文字なら変更しない |

- `LAN_IP` と `TAILSCALE_IP` を両方指定すると起動時エラーになります（どちらか一方だけ指定）。どちらも未指定なら `127.0.0.1`（ローカルのみ）で待ち受けます。`0.0.0.0` は使いません。
- ダッシュボードの「公開モード」で、ローカル / LAN / Tailscale を切り替えて frontend だけを再起動できます。この場合は `.env` に `LAN_IP` と `TAILSCALE_IP` を両方指定しておけます。選んだモードは次回の起動にも使われ（`logs/thoth.<instance>.bind_mode` を削除すると取り消し）、IP が解決できなければ `127.0.0.1` で起動します。認証が無いため、公開中は同じネットワークの利用者も切り替えられます。
- backend は常に `127.0.0.1` で待ち受けます。ブラウザは frontend のポートだけにアクセスし、`/api/*` は frontend が backend へ中継します（ポートを変えてもビルドし直す必要はありません）。
- Webhook URL はログ・画面に出力せず、thoth が起動する管理対象アプリにも渡しません。`.env` の権限は `600` を推奨します。
- `.env` はシェルとして実行せず、`KEY=VALUE` の行だけを読みます（値は `"..."` / `'...'` で囲んでもよい）。

## 3. 起動・停止

```sh
scripts/start.sh   # backend と frontend をバックグラウンドで起動
scripts/stop.sh    # 停止
```

- 起動時に DB のスキーマが最新へ自動で更新されます。
- ログと PID ファイルは `config.yaml` の `log.dir`（既定 `logs/`）に出力します。
- 使用中のポートがあるとエラー終了します（自動で別ポートへ退避しません）。

## 4. 常時起動（任意）

ログイン時の自動起動とクラッシュ時の自動再起動を、launchd の LaunchAgent で設定できます。

```sh
scripts/service.sh install     # plist を生成して登録・起動（再実行で更新）
scripts/service.sh status      # 稼働状態
scripts/service.sh restart     # config.yaml / .env を読み直して plist を再生成し、再起動
scripts/service.sh stop        # 停止（次回ログイン時に再び起動）
scripts/service.sh uninstall   # 停止して登録を解除
```

- `install` は **ログイン項目（`~/Library/LaunchAgents/com.nosetech.thoth.<instance>.*.plist`）を変更**します。
- `scripts/start.sh` とは併用できません。起動中は先に `scripts/stop.sh` を実行してください（登録中は `start.sh` が拒否します）。
- frontend の bind 先は `install` / `restart` 時の `.env`（`LAN_IP` / `TAILSCALE_IP`）で決まり、plist に埋め込まれます（backend の plist にも、管理対象アプリの起動モード用に埋め込みます）。Webhook URL は plist に埋め込まず、backend が `.env` から読みます。
- `node` / `uv` のパス（nvm・volta 等のバージョン付きパス）は plist に埋め込まれます。更新・移動したら `restart` で作り直してください。

## 5. 新バージョンへの更新（マイグレーション）

新バージョンを別ディレクトリに展開し（手順 1）、旧バージョンから設定・アプリ定義・DB・`.env` を引き継ぎます。

```sh
cd thoth-<新version>
(cd backend && uv sync --frozen)
./scripts/migrate.sh <旧展開先> [--with-logs] [--force]
```

| 対象 | 扱い |
| --- | --- |
| `config/config.yaml` | 新バージョンの設定として検証してコピー（不正なら何も書き込まずに停止）。追加・削除された設定項目をヒント表示 |
| `config/apps.yaml` と `config/apps.d/*.yaml` | コピー。`config.yaml` の `apps.path` が展開先の外（絶対パス）を指す場合は、新旧で同じファイルを使うためコピーしない |
| DB（`db.path`） | SQLite のオンラインバックアップでコピー（旧バージョン稼働中でも可）。旧 DB のスキーマが新バージョンより新しい・読み取れない場合は何も書き込まずに停止 |
| `.env` | 権限を保ってコピー。値は出力しない |
| `logs/` | `--with-logs` のときのみ（PID ファイルは除く） |

- 新展開先に同名ファイルがあればスキップします。`--force` で `<file>.bak-<timestamp>` に退避して上書きします（DB は `-wal` / `-shm` も一緒に退避）。何度実行しても安全です。
- 新バージョンを起動する前に実行してください（新バージョンが `start.sh` で起動中なら停止します）。旧展開先は変更・削除しません。
- `db.path` / `log.dir` を絶対パスにしていて新旧が同じ場所を指す場合は、何も書き込まずに停止します。先に新側の `config/config.yaml` を用意して値を変えてから実行してください。
- 旧バージョンと並行稼働する場合は、新側の `config/config.yaml` で `instance` / `backend.port` / `frontend.port` / `db.path` / `log.dir` を変更してください（自動では書き換えません）。
- 引き継ぐのは展開先の `config/config.yaml` です。`THOTH_CONFIG` で別の場所の設定ファイルを使っている場合、そのファイルは引き継ぎの対象外です（新バージョンでも同じ `THOTH_CONFIG` を指定してください）。
- 既存の展開先の `backend/` にファイルを上書きして更新する場合は、`uv sync --frozen` を必ず再実行してください。未実行だと、常時起動の backend は追加された依存（プロセス名の `setproctitle`）が無いため従来のプロセス名のまま起動し、ログに警告を出します。常時起動の frontend の名前は、`scripts/service.sh restart` で plist を作り直すと変わります。
- 移行後、旧バージョンで `scripts/stop.sh`、新バージョンで `scripts/start.sh` を実行します。常時起動している場合は、旧展開先で `scripts/service.sh uninstall`、新展開先で `scripts/service.sh install` を実行します（`instance` が同じだと登録名が同じなので、旧サービスを上書きします）。
