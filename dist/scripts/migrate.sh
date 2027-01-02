#!/usr/bin/env bash
# 旧バージョンの展開先から、新バージョン(この展開先)へ利用者固有の状態を引き継ぐ。
#   cd <新展開先> && ./scripts/migrate.sh <旧展開先> [--with-logs] [--force]
# 引き継ぎ対象: config/config.yaml / アプリ定義(apps.yaml と apps.d/*.yaml) / DB(db.path) / .env /
#               logs(--with-logs のみ。PID ファイルは除く)
# 新展開先に同名ファイルがあれば既定でスキップし、--force で <file>.bak-<timestamp> に退避して上書きする。
# 旧展開先は変更・削除しない。何度実行しても安全。.env の値(Webhook URL など)は出力しない。
set -euo pipefail

NEW="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAMP="$(date +%Y%m%d%H%M%S)"

usage() { echo "使い方: $0 <旧展開先> [--with-logs] [--force]" >&2; exit 1; }
die() { echo "エラー: $*" >&2; exit 1; }
warn() { echo "警告: $*" >&2; }

OLD_ARG="" WITH_LOGS=0 FORCE=0
for a in "$@"; do
  case "$a" in
    --with-logs) WITH_LOGS=1 ;;
    --force) FORCE=1 ;;
    -*) usage ;;
    *) [ -z "$OLD_ARG" ] || usage; OLD_ARG="$a" ;;
  esac
done
[ -n "$OLD_ARG" ] || usage
[ -d "$OLD_ARG" ] || die "旧展開先が見つかりません: $OLD_ARG"
OLD="$(cd "$OLD_ARG" && pwd -P)"
NEW="$(cd "$NEW" && pwd -P)"
[ "$OLD" != "$NEW" ] || die "旧展開先と新展開先が同じです: $OLD"
[ -d "$OLD/backend" ] || die "旧展開先に backend/ がありません(thoth の展開先ではありません): $OLD"
command -v uv >/dev/null || die "uv が見つかりません"
[ -d "$NEW/backend/.venv" ] || [ -n "${UV_PROJECT_ENVIRONMENT:-}" ] || die "新展開先の backend の依存が未導入です。先に (cd backend && uv sync --frozen) を実行してください"

# 新展開先に同名ファイルがあるか判定し、あれば(--force なら退避して)書き込み可否を返す。
# 戻り値 0=書き込んでよい / 1=スキップ
prepare_dest() {
  local dest=$1
  [ -e "$dest" ] || return 0
  if [ "$FORCE" = 1 ]; then
    mv "$dest" "$dest.bak-$STAMP"
    echo "  既存を退避: $dest.bak-$STAMP"
    return 0
  fi
  echo "  スキップ(既に存在します。上書きするには --force): $dest"
  return 1
}

# 新バージョンの backend で Python を実行する(設定の検証は新バージョンのローダーに任せる)
py() { (cd "$NEW/backend" && uv run --frozen --quiet python -I "$@"); }

# 設定値を取り出す(1行目 db.path / 2行目 log.dir / 3行目 apps.path(未指定なら空))。
# 引数の設定ファイルが空なら既定値。不正な設定は失敗する。
read_paths() {
  py -c '
import sys
from thoth.config import Config, ConfigError, load_config
try:
    c = load_config(sys.argv[1]) if sys.argv[1] else Config()
except ConfigError as e:
    print(e, file=sys.stderr)
    sys.exit(1)
print(c.db.path)
print(c.log.dir)
print(c.apps.path or "")' "$1"
}
# 相対パスは各展開先の backend/ 基準
# 存在しないパスも含めて正規化する(シンボリックリンク・.. を解決する)
norm() { python3 -I -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$1"; }
abs_under() { case "$2" in /*) norm "$2" ;; *) norm "$1/backend/$2" ;; esac; }
DEFAULT_APPS_PATH="../config/apps.yaml"

# ---- 事前確認(何も書き込む前に、新バージョンで扱えるか・書き込み先が安全かを確認する) ----
OLD_CFG="$OLD/config/config.yaml"
NEW_CFG="$NEW/config/config.yaml"
OLD_PATHS="$(read_paths "$([ -f "$OLD_CFG" ] && echo "$OLD_CFG")")" \
  || die "旧の config.yaml が新バージョンの設定として不正です(修正してから再実行してください): $OLD_CFG"
OLD_DB="$(abs_under "$OLD" "$(sed -n 1p <<<"$OLD_PATHS")")"
OLD_LOG="$(abs_under "$OLD" "$(sed -n 2p <<<"$OLD_PATHS")")"
OLD_APPS_RAW="$(sed -n 3p <<<"$OLD_PATHS")"

# 移行後に新バージョンが使う config.yaml(旧をコピーするなら旧、新の既存を残すなら新の既存)
if [ -f "$OLD_CFG" ] && { [ "$FORCE" = 1 ] || [ ! -f "$NEW_CFG" ]; }; then
  EFFECTIVE_CFG="$OLD_CFG"
elif [ -f "$NEW_CFG" ]; then
  EFFECTIVE_CFG="$NEW_CFG"
else
  EFFECTIVE_CFG=""
fi
NEW_PATHS="$(read_paths "$EFFECTIVE_CFG")" || die "新の config.yaml が不正です: $NEW_CFG"
NEW_DB="$(abs_under "$NEW" "$(sed -n 1p <<<"$NEW_PATHS")")"
NEW_LOG="$(abs_under "$NEW" "$(sed -n 2p <<<"$NEW_PATHS")")"
NEW_APPS_RAW="$(sed -n 3p <<<"$NEW_PATHS")"

# db.path / log.dir が絶対パスのままだと、新旧が同じファイルを指して上書きしてしまう
if [ -f "$OLD_DB" ] && [ "$OLD_DB" = "$NEW_DB" ]; then
  die "移行元と移行先のDBが同じファイルです(db.path が絶対パスです)。新の config/config.yaml を用意して db.path を変えてから再実行してください: $NEW_DB"
fi
if [ "$WITH_LOGS" = 1 ] && [ -d "$OLD_LOG" ] && [ "$OLD_LOG" = "$NEW_LOG" ]; then
  die "移行元と移行先のログディレクトリが同じです(log.dir が絶対パスです): $NEW_LOG"
fi

# 新バージョンが起動中だと DB の上書き・退避で書き込み中のデータを壊すため、停止してから実行させる
for f in "$NEW_LOG"/thoth.*.pid; do
  [ -f "$f" ] || continue
  pid="$(cat "$f" 2>/dev/null || true)"
  case "$pid" in '' | *[!0-9]*) continue ;; esac
  if kill -0 "$pid" 2>/dev/null; then
    die "新バージョンが起動中です(pid $pid)。新展開先で scripts/stop.sh を実行してから再実行してください"
  fi
done

# 旧DBのスキーマ(alembic_version)。読めない場合は停止する(テーブルが無い場合は "-")
STATE=none REV=""
if [ -f "$OLD_DB" ]; then
  REV="$(py -c '
import sqlite3
import sys
from urllib.parse import quote
con = sqlite3.connect("file:" + quote(sys.argv[1]) + "?mode=ro", uri=True)
try:
    sql = "SELECT 1 FROM sqlite_master WHERE type = ? AND name = ?"
    if not con.execute(sql, ("table", "alembic_version")).fetchone():
        print("-")
    else:
        row = con.execute("SELECT version_num FROM alembic_version").fetchone()
        print(row[0] if row else "-")
finally:
    con.close()
' "$OLD_DB")" || die "旧DBを読み取れません(壊れている・権限がない可能性があります): $OLD_DB"
  [ "$REV" != "-" ] || REV=""
  if [ -n "$REV" ]; then
    STATE="$(py -c '
import sys
from alembic.config import Config
from alembic.script import ScriptDirectory
from thoth.db.migrate import MIGRATIONS_DIR
cfg = Config()
cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
sd = ScriptDirectory.from_config(cfg)
known = {r.revision for r in sd.walk_revisions()}
head = sd.get_current_head()
print("unknown" if sys.argv[1] not in known else ("same" if sys.argv[1] == head else "older"))
' "$REV")"
    [ "$STATE" != unknown ] \
      || die "旧DBのスキーマ($REV)が新バージョンに対応していません(新しすぎる可能性があります)。新しいバージョンから古いバージョンへの移行ではありませんか"
  fi
fi

# ---- config/config.yaml ----
echo "[config]"
if [ -f "$OLD_CFG" ]; then
  mkdir -p "$NEW/config"
  if prepare_dest "$NEW_CFG"; then
    cp -p "$OLD_CFG" "$NEW_CFG"
    echo "  コピーしました: $NEW_CFG"
    warn "instance / backend.port / frontend.port / db.path / log.dir は旧バージョンと同じ値です。旧バージョンと並行稼働する場合は、$NEW_CFG でこれらを変更してください(自動では書き換えません)"
  fi
  # 設定項目の差分ヒント。旧と新の config.yaml.example を比べ、追加・削除された項目を表示する
  # (旧の example が無い場合は、新の example にあって config.yaml に無いセクションを表示する)。
  # 未知のキーは上の検証で新バージョンの設定ローダーがエラーにする。
  if [ -f "$NEW/config/config.yaml.example" ]; then
    hint="$(py -c '
import sys
import yaml
def keys(p, depth=99):
    out = set()
    def walk(x, pre, d):
        for k, v in x.items():
            out.add(pre + str(k))
            if isinstance(v, dict) and d > 1:
                walk(v, pre + str(k) + ".", d - 1)
    walk(yaml.safe_load(open(p, encoding="utf-8")) or {}, "", depth)
    return out
cur, new, old = sys.argv[1], sys.argv[2], sys.argv[3]
if old:
    a, b = keys(old), keys(new)
    for k in sorted(b - a):
        print(f"  + 新バージョンで追加された項目(未設定なら既定値): {k}")
    for k in sorted(a - b):
        print(f"  - 新バージョンの example から無くなった項目: {k}")
else:
    for k in sorted(keys(new, 1) - keys(cur, 1)):
        print(f"  + config.yaml に無いセクション(未設定なら既定値): {k}")
' "$OLD_CFG" "$NEW/config/config.yaml.example" "$([ -f "$OLD/config/config.yaml.example" ] && echo "$OLD/config/config.yaml.example")")" || hint=""
    [ -z "$hint" ] || { echo "  config.yaml.example との差分:"; echo "$hint"; }
  fi
else
  echo "  旧の config.yaml がないためスキップ(既定値で動きます): $OLD_CFG"
fi

# ---- アプリ定義(apps.yaml と同階層の apps.d/*.yaml) ----
echo "[apps]"
OLD_APPS="$(abs_under "$OLD" "${OLD_APPS_RAW:-$DEFAULT_APPS_PATH}")"
NEW_APPS="$(abs_under "$NEW" "${NEW_APPS_RAW:-$DEFAULT_APPS_PATH}")"
[ -z "$OLD_APPS_RAW" ] || [ "$OLD_APPS_RAW" = "$DEFAULT_APPS_PATH" ] \
  || echo "  config.yaml の apps.path は既定以外を指しています: $OLD_APPS_RAW"
if [ "$(norm "$OLD_APPS")" = "$(norm "$NEW_APPS")" ]; then
  # 展開先の外(絶対パス)を指している場合は、新旧で同じファイルを使うのでコピーしない
  if [ -f "$OLD_APPS" ]; then
    echo "  新旧で同じアプリ定義を参照するためコピーしません: $OLD_APPS"
  else
    warn "apps.path のアプリ定義が見つかりません。新バージョンの起動前に作成してください: $OLD_APPS"
  fi
else
  copied=0
  if [ -f "$OLD_APPS" ]; then
    mkdir -p "$(dirname "$NEW_APPS")"
    if prepare_dest "$NEW_APPS"; then cp -p "$OLD_APPS" "$NEW_APPS"; echo "  コピーしました: $NEW_APPS"; fi
    copied=1
  elif [ -n "$OLD_APPS_RAW" ]; then
    warn "config.yaml の apps.path が指すアプリ定義が旧展開先にありません: $OLD_APPS"
  fi
  if [ -d "$(dirname "$OLD_APPS")/apps.d" ]; then
    for f in "$(dirname "$OLD_APPS")"/apps.d/*.yaml; do
      [ -f "$f" ] || continue
      mkdir -p "$(dirname "$NEW_APPS")/apps.d"
      dest="$(dirname "$NEW_APPS")/apps.d/$(basename "$f")"
      if prepare_dest "$dest"; then cp -p "$f" "$dest"; echo "  コピーしました: $dest"; fi
      copied=1
    done
  fi
  [ "$copied" = 1 ] || echo "  旧のアプリ定義がないためスキップ: $OLD_APPS"
fi
if [ -e "$NEW_APPS" ] || [ -d "$(dirname "$NEW_APPS")/apps.d" ]; then
  py -c '
import sys
from thoth.apps.loader import AppsConfigError, load_apps
try:
    load_apps(sys.argv[1])
except AppsConfigError as e:
    print(e, file=sys.stderr)
    sys.exit(1)' "$NEW_APPS" \
    || warn "アプリ定義が新バージョンの形式として不正です。起動前に修正してください: $NEW_APPS"
fi

# ---- DB ----
echo "[db]"
if [ -f "$OLD_DB" ]; then
  mkdir -p "$(dirname "$NEW_DB")"
  case "$STATE" in
    older) echo "  旧DBのスキーマ: $REV(新バージョンの起動時に自動で最新へ更新されます)" ;;
    same) echo "  旧DBのスキーマ: $REV(最新です)" ;;
    none) warn "旧DBに alembic_version がありません。スキーマの確認をスキップします" ;;
  esac
  if prepare_dest "$NEW_DB"; then
    # WAL モードの未反映分(-wal / -shm)も DB 本体と同じ名前で退避する(消すと退避した DB が不完全になる)
    for ext in -wal -shm; do
      if [ -e "$NEW_DB$ext" ]; then mv "$NEW_DB$ext" "$NEW_DB.bak-$STAMP$ext"; fi
    done
    # SQLite のオンラインバックアップ(sqlite3 の .backup と同じ仕組み。旧バージョン稼働中でも整合したコピーになる)
    py -c '
import sqlite3
import sys
from urllib.parse import quote
src = sqlite3.connect("file:" + quote(sys.argv[1]) + "?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
try:
    src.backup(dst)
finally:
    dst.close()
    src.close()
' "$OLD_DB" "$NEW_DB" || die "DB のコピーに失敗しました: $OLD_DB"
    echo "  コピーしました: $NEW_DB"
  fi
else
  echo "  旧のDBがないためスキップ: $OLD_DB"
fi

# ---- .env ----
echo "[.env]"
if [ -f "$OLD/.env" ]; then
  # 権限(600 など)を保ってコピーする。値は出力しない
  if prepare_dest "$NEW/.env"; then
    cp -p "$OLD/.env" "$NEW/.env"
    echo "  コピーしました(権限を維持): $NEW/.env"
  fi
  lan="$(grep -cE '^[[:space:]]*(export[[:space:]]+)?LAN_IP=[^[:space:]#]' "$OLD/.env" || true)"
  ts="$(grep -cE '^[[:space:]]*(export[[:space:]]+)?TAILSCALE_IP=[^[:space:]#]' "$OLD/.env" || true)"
  [ "$lan" = 0 ] || [ "$ts" = 0 ] \
    || warn ".env で LAN_IP と TAILSCALE_IP が同時に指定されています。ダッシュボードで公開モードを選んでいない場合は起動時エラーになるため、どちらか一方にしてください"
  echo "  LAN_IP / TAILSCALE_IP は環境(ネットワーク)依存です。移行後に値が現在の環境と合っているか確認してください"
else
  echo "  旧の .env がないためスキップ"
fi

# ---- 公開モード(ダッシュボードで選んだ bind 先。#108) ----
# ログディレクトリの状態ファイルだけは --with-logs が無くても引き継ぐ
for f in "$OLD_LOG"/thoth.*.bind_mode; do
  [ -f "$f" ] && [ "$OLD_LOG" != "$NEW_LOG" ] || continue
  mkdir -p "$NEW_LOG"
  if prepare_dest "$NEW_LOG/$(basename "$f")"; then
    cp -p "$f" "$NEW_LOG/$(basename "$f")"
    echo "[bind_mode] コピーしました: $NEW_LOG/$(basename "$f")"
  fi
done

# ---- logs ----
echo "[logs]"
if [ "$WITH_LOGS" = 1 ]; then
  if [ -d "$OLD_LOG" ]; then
    while IFS= read -r -d '' f; do
      rel="${f#"$OLD_LOG"/}"
      mkdir -p "$NEW_LOG/$(dirname "$rel")"
      if prepare_dest "$NEW_LOG/$rel"; then cp -p "$f" "$NEW_LOG/$rel"; fi
    done < <(find "$OLD_LOG" -type f ! -name '*.pid' ! -name 'thoth.*.bind_mode' -print0) # PID ファイルは引き継がない(公開モードは上で引き継ぎ済み)
    echo "  コピーしました: $NEW_LOG"
  else
    echo "  旧のログディレクトリがないためスキップ: $OLD_LOG"
  fi
else
  echo "  スキップ(--with-logs で引き継ぎます)"
fi

cat <<EOM

移行が完了しました。次の手順で切り替えてください。
  1. 旧バージョンを停止する:  cd "$OLD" && ./scripts/stop.sh
  2. 新バージョンを起動する:  cd "$NEW" && ./scripts/start.sh
     (起動時にDBのスキーマが最新へ更新されます)
  ※ 旧と新で instance・ポート・DB が同じ場合は並行稼働できません。
EOM
if [ "$(uname)" = Darwin ] && ls "$HOME/Library/LaunchAgents"/com.nosetech.thoth.*.plist >/dev/null 2>&1; then
  cat <<EOM
  ※ launchd(常時起動)に thoth が登録されています。手順 1・2 の代わりに次を実行してください。
       cd "$OLD" && ./scripts/service.sh uninstall
       cd "$NEW" && ./scripts/service.sh install
     instance が旧と同じ場合、新の install は旧と同じ登録名(com.nosetech.thoth.<instance>.*)を上書きします。
EOM
fi
