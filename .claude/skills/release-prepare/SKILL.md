---
name: release-prepare
description: リリース準備(バージョン更新・dist/ の最新化確認・変更点サマリのコミット・master 宛リリース PR 作成)を行う
disable-model-invocation: true
---

thoth のリリース準備を行ってください: 新バージョン `$ARGUMENTS`(例: `0.2.0`。先頭の `v` は付けない)

**`master` へのマージ・タグ付け・`master` → `develop` のマージは行わない**(人間が行う)。`master` / `develop` に直接コミットしない。

1. **バージョンの確認**
   - `$ARGUMENTS` が `MAJOR.MINOR.PATCH` 形式(数字のみ)で、`backend/pyproject.toml` の現在値より新しいことを確認する(初回 `0.1.0` は現在値と同じでもよい。その場合はバージョン更新を省く)。違えば中止して報告する。
   - 同名のタグ `v<version>` が既に無いこと(`git ls-remote --tags origin`)、作業ツリーがクリーンであることを確認する。

2. **ブランチの作成**
   - `git fetch origin` し、`origin/develop` から `release/v<version>` を切る。

3. **バージョンの更新**(バージョンの正は `backend/pyproject.toml`。`frontend/package.json` は追従)
   - `backend/pyproject.toml` の `version`、`frontend/package.json` の `version` を更新する。
   - `frontend/` で `npm install --package-lock-only --ignore-scripts`(`package-lock.json` の追従)、`backend/` で `uv lock`(`uv.lock` の追従)を実行する。

4. **`dist/` の最新化確認**
   - `CONTRIBUTING.md` の「`dist/` と開発用ファイルの対応」表に従い、前バージョンタグ(なければ全体)以降の開発用ファイルの変更が `dist/` に反映されているか差分を確認する(例: `git diff v<前version>..origin/develop -- scripts/ config/ .env.example backend/thoth/config.py`)。
     - `config/config.yaml.example` と `dist/config/config.yaml.example` は先頭コメントと `apps.path`(配布版はコメントアウト)以外が同じであること。
     - `scripts/start.sh` の起動前検査・環境変数の変更が `dist/scripts/start.sh` に、`scripts/service.sh` の前提検査の変更が `dist/scripts/service.sh` に、`scripts/com.nosetech.thoth.frontend.plist.example` の変更が `dist/` の同名ファイルに反映されていること。
     - `.env.example` に追加された環境変数が `dist/.env.example` と `dist/SETUP.md` にあること。
     - 新しいユーザー固有の状態(設定ファイル・DB 以外のデータ)が増えていれば、`dist/scripts/migrate.sh` の引き継ぎ対象と `.github/workflows/release.yml` の混入検査に入っていること。
     - `scripts/` に新しい共通ファイルが増えていれば、`release.yml` の tarball 組み立て(コピー)と必須ファイル検査に含まれていること。
   - 未反映なら同じコミットで修正する。判断に迷う差分は、修正せず人間に確認する。

5. **検証**
   - `backend/` で `uv run ruff format --check . && uv run ruff check . && uv run pytest`、`frontend/` で `npm run format:check && npm run lint && npm run typecheck && npm test && env -u NODE_ENV npm run build` が通ることを確認する。
   - `.github/workflows/` を変更した場合は `actionlint` を実行する。

6. **変更点サマリのコミット**
   - 前バージョンタグ(なければ最初のコミット)から `origin/develop` までの変更を `git log` で確認し、日本語で要約する(機能追加 / 修正 / その他。PR 番号付き)。
   - `v<version> リリース` を 1 行目、変更点サマリを本文にした**コミットを 1 つだけ**作る。PR 本文の先頭にも同じサマリを載せる。
   - `master` へは **squash merge** でマージする(merge commit は `release.yml` が拒否する)。squash 後のコミットの本文がそのまま GitHub Release のリリースノートになり、`release.yml` は件名が `v<version> リリース` で始まること・本文が空でないことを検証する。リポジトリの squash の既定メッセージは「全コミットのメッセージの羅列」なので、マージ時に件名を `v<version> リリース (#<PR番号>)`、本文を変更点サマリに編集してもらう(PR 本文の手順に書く)。

7. **`master` 宛 PR の作成**
   - `git push -u origin release/v<version>` 後、`gh pr create --base master --head release/v<version> --title "v<version> リリース"` で PR を作る(リリース PR だけは `master` 宛。`CONTRIBUTING.md` 参照)。
   - PR 本文: 変更点サマリ、確認してほしい事項(`dist/` の差分で判断を保留したものなど)、マージ後の手順:
     1. 人間がレビューして `master` に **squash merge** する。マージ画面で件名を `v<version> リリース (#<PR番号>)`、本文を変更点サマリ(リリースノートになる)に編集する
     2. `git checkout master && git pull && git tag v<version> && git push origin v<version>`(これで `release.yml` が起動する)
     3. GitHub Release の tarball と sha256 を確認する(必要なら展開して `SETUP.md` の手順で起動を確認する)
     4. `master` を `develop` にマージする(PR 経由)
