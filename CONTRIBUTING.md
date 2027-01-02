# Contributing

- `develop` から `feature/<issue番号>-<概要>` を切り、PR で `develop` に取り込む。`master` / `develop` へ直接コミットしない。
  - 例外: リリース PR（`release/v<version>`）だけは `master` 宛に作る（下記「リリース手順」）。
- PR 本文に対応 issue を独立した行で `Closes #<番号>` と書く（直後に日本語を続けない）。
- issue ラベル: `status:todo` / `status:in-progress` / `status:in-review` / `status:closed` / `needs-human-decision` / `phase:N`。
- 開発環境で PC の温度（#95）を確認する場合は `brew install macmon` が必要（任意。テストはコマンド実行をモックするので不要）。
- CI（`.github/workflows/ci.yml`）が通ること。検査コマンドは README を参照。
- 設計方針は `docs/architecture.md` に従う。
- マイグレーション（`backend/thoth/db/migrations/versions/`）は `thoth.db.models` などアプリのコードを import しない。型は `sa.DateTime()` など固定の SQLAlchemy 型で書く（モデル変更で過去のマイグレーションの挙動が変わらないようにするため）。モデルとの一致は `test_migration_matches_models` で担保する。
- 画面は Claude の Artifacts のデザイン（操作イメージ）をもとに、cosmic-ui のコンポーネントを使って実装する。独自のコンポーネント・CSS は極力作らず、cosmic-ui で実装できないものは判断を仰ぐ。詳細は `CLAUDE.md` の「画面デザインの実装ルール」に従う。

## リリース手順

1. Claude Code で `/release-prepare <version>`（`.claude/skills/release-prepare`）を実行する。`release/v<version>` を作り、バージョン更新（`backend/pyproject.toml` が正、`frontend/package.json`・各ロックファイルは追従）・`dist/` の最新化確認・変更点サマリのコミット・`master` 宛 PR の作成までを行う。
2. 人間が PR をレビューして `master` に **squash merge** する。マージ画面で件名を `v<version> リリース (#<PR番号>)`、本文を変更点サマリに編集する（squash の既定の本文は全コミットのメッセージの羅列になるため）。merge commit でマージしたコミットにタグを付けると `release.yml` が失敗する。
3. `git checkout master && git pull && git tag v<version> && git push origin v<version>`。タグの push で `.github/workflows/release.yml` が起動し、タグの検証（バージョン一致・`master` 上・merge commit でない・件名が `v<version> リリース` で始まる・本文が空でない）、backend / frontend の検査・ビルド、tarball（`thoth-<version>.tar.gz`）と sha256 の作成、GitHub Release の公開を行う。リリースノートはタグが指すコミットの本文。
4. `master` を `develop` にマージする（PR 経由）。

## `dist/` と開発用ファイルの対応

配布物（tarball）は `release.yml` が組み立てる。`dist/` には配布専用の実装だけを置き、開発用と共通のものはワークフローがコピーする（二重管理しない）。開発用ファイルを変えたら、対応する `dist/` のファイルにも反映が必要か確認する（リリース準備スキルも確認する）。

| 配布物のパス | 取得元 | 開発用との関係 |
|---|---|---|
| `SETUP.md` | `dist/SETUP.md` | 配布版の利用手順（README の開発手順に相当） |
| `.env.example` | `dist/.env.example` | `.env.example`（Webhook・プロセス名）に `LAN_IP` / `TAILSCALE_IP` の説明を加えたもの |
| `config/config.yaml.example` | `dist/config/config.yaml.example` | `config/config.yaml.example` と先頭コメント・`apps.path`（配布版はコメントアウトし、`apps.yaml` が無くても起動できる）以外は同じ |
| `config/apps.yaml.example` | `config/apps.yaml.example` | 共通（コピー） |
| `scripts/start.sh` | `dist/scripts/start.sh` | `scripts/start.sh` 相当。`.env` を読み、frontend は `node server.js`（standalone）で起動する。起動前検査は `lib.sh` の `guard_start` / `check_port_free` で共通 |
| `scripts/service.sh` | `dist/scripts/service.sh` | `scripts/service.sh` 相当。`.env` を読み、前提検査（`check_prerequisites`）とビルド（`ensure_frontend_build`、配布版は不要）だけが異なる。launchd 制御の本体は `service_common.sh` で共通 |
| `scripts/com.nosetech.thoth.frontend.plist.example` | `dist/scripts/` の同名ファイル | `scripts/` の同名ファイル相当。`node <ROOT>/frontend/server.js` を `HOSTNAME` / `PORT` で起動する |
| `scripts/migrate.sh` | `dist/scripts/migrate.sh` | 配布版のみ（旧展開先からの引き継ぎ。テストは `backend/tests/test_dist_migrate.py`） |
| `scripts/lib.sh` / `stop.sh` / `service_common.sh` / `set_process_title.cjs` / `com.nosetech.thoth.backend.plist.example` | `scripts/` | 共通（コピー） |
| `backend/` | `backend/` | 共通（`tests` / `.venv` / キャッシュ / `data` / `logs` を除く） |
| `frontend/` | CI の standalone ビルド | `.next/standalone` に `.next/static`（と `public/` があればそれも）を加えたもの |
| `LICENSE` / `VERSION` | `LICENSE` / タグ | `VERSION` はワークフローが作る |

`scripts/dev-instance.sh` は開発用のため同梱しない。
