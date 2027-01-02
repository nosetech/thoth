# start.sh / stop.sh 共通。source して使う。
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# config.yaml の値を読み込む(検証は backend の設定ローダーに任せる。不正なら失敗する)。
load_config() {
  eval "$(cd "$ROOT/backend" && uv run python -c '
import shlex
from thoth.config import load_config
c = load_config()
for k, v in {
    "INSTANCE": c.instance,
    "BACKEND_PORT": c.backend.port,
    "FRONTEND_PORT": c.frontend.port,
    "LOG_DIR": c.log.dir,
}.items():
    print(f"{k}={shlex.quote(str(v))}")
')" || exit 1
  # 相対パスは backend/ 基準(backend の db.path などと同じ)
  case "$LOG_DIR" in /*) ;; *) LOG_DIR="$ROOT/backend/$LOG_DIR" ;; esac
  PID_DIR="$LOG_DIR"
}

# ダッシュボードで選んだ公開モードの状態ファイル(#108)。load_config の後に使う。
bind_mode_file() { echo "$PID_DIR/thoth.$INSTANCE.bind_mode"; }

# 保存されたモード(local / lan / vpn)を出力する。未保存・不正な内容は失敗する。
saved_bind_mode() {
  local f mode; f="$(bind_mode_file)"
  [ -f "$f" ] || return 1
  mode="$(tr -d '[:space:]' <"$f")"
  case "$mode" in local | lan | vpn) echo "$mode" ;; *) return 1 ;; esac
}

# frontend の bind 先を決める(0.0.0.0 は使わない)。
# 公開モードが保存されていれば、そのモードの IP(config.yaml の constants → 環境変数 → .env)を使う。
# 解決できなければ警告して 127.0.0.1。
# 未保存なら TAILSCALE_IP / LAN_IP から決める(両方指定はエラー、どちらも未指定なら 127.0.0.1)。
resolve_frontend_host() {
  local mode host
  if mode="$(saved_bind_mode)"; then
    FRONTEND_HOST=127.0.0.1 FRONTEND_PUBLIC=0
    [ "$mode" != local ] || return 0
    if host="$(cd "$ROOT/backend" && uv run python -m thoth.selfbind "$mode")"; then
      FRONTEND_HOST=$host FRONTEND_PUBLIC=1
    else
      echo "警告: 公開モード $mode の IP が解決できないため、127.0.0.1 で起動します" >&2
    fi
    return 0
  fi
  local lan="${LAN_IP:-}" ts="${TAILSCALE_IP:-}"
  if [ -n "$lan" ] && [ -n "$ts" ]; then
    echo "LAN_IP と TAILSCALE_IP は同時に指定できません。どちらか一方だけを指定してください" >&2
    exit 1
  fi
  FRONTEND_HOST="${lan:-${ts:-127.0.0.1}}"
  if [ -n "$lan" ] || [ -n "$ts" ]; then FRONTEND_PUBLIC=1; else FRONTEND_PUBLIC=0; fi
}

# backend の起動に使う python。PID ファイルにはサーバー自身の PID を記録するため、`uv run` は使わない
# (uv が子プロセスとして python を起こし、記録される PID が uv のものになって ps の名前が変わらない。#82)。
backend_python() { echo "$ROOT/backend/.venv/bin/python"; }

# backend の仮想環境が無ければメッセージを出してエラー終了する。
require_backend_python() {
  [ -x "$(backend_python)" ] || { echo "backend の依存が未導入です。backend/ で uv sync を実行してください" >&2; exit 1; }
}

pid_file() { echo "$PID_DIR/thoth.$INSTANCE.$1.pid"; }

is_running() {
  local f; f="$(pid_file "$1")"
  [ -f "$f" ] && kill -0 "$(cat "$f")" 2>/dev/null
}

# npm / uv は子プロセスを起こすので、子孫を先に止めてから親を止める
kill_tree() {
  local pid=$1 child
  for child in $(pgrep -P "$pid" 2>/dev/null || true); do kill_tree "$child"; done
  kill "$pid" 2>/dev/null || true
}

# PID とその子孫の PID を出力する
tree_pids() {
  local pid=$1 child
  for child in $(pgrep -P "$pid" 2>/dev/null || true); do tree_pids "$child"; done
  echo "$pid"
}

# すべての終了を待つ(最大約10秒)。引数: PID...
wait_exit() {
  local _ p alive
  for _ in $(seq 1 50); do
    alive=0
    for p in "$@"; do
      if kill -0 "$p" 2>/dev/null; then alive=1; fi
    done
    [ "$alive" = 1 ] || return 0
    sleep 0.2
  done
  return 1
}

# PID ファイルに記録したプロセス(と子孫)だけを止め、終了を待つ。終了しなければ SIGKILL。
# frontend は子孫の終了も待つ(待ち受けを残さない)。backend の子孫には管理対象アプリが含まれるため、
# 本体だけを待って強制終了する。止められなければ PID ファイルを残して失敗する。引数: サービス名
stop_service() {
  local f pid pids
  f="$(pid_file "$1")"
  if is_running "$1"; then
    pid="$(cat "$f")"
    pids="$pid"
    if [ "$1" = frontend ]; then pids="$(tree_pids "$pid")"; fi
    kill_tree "$pid"
    # shellcheck disable=SC2086
    if ! wait_exit $pids; then
      # shellcheck disable=SC2086
      kill -9 $pids 2>/dev/null || true
      # shellcheck disable=SC2086
      wait_exit $pids || { echo "$1 を停止できません(pid $pid)" >&2; return 1; }
    fi
    echo "$1 を停止しました"
  else
    echo "$1 は起動していません"
  fi
  rm -f "$f"
}

# frontend を FRONTEND_HOST:FRONTEND_PORT でバックグラウンド起動する(start.sh と公開モードの切り替えで共通)。
# 配布版は frontend/server.js(standalone)、開発用は next(THOTH_FRONTEND_MODE=start|dev)を node で起動する。
# BACKEND_URL は /api/* の中継先。backend は常に 127.0.0.1。
# PID ファイルにサーバー自身の PID を記録し、ps 上の名前を変えられるよう、npm を介さず node で直接起動する(#82)。
# --require は NODE_OPTIONS ではなく引数で渡し、パスは絶対パスにする(argv が短いと、プロセス名の
# 書き換えで ps に環境変数が漏れる)。Slack の Webhook URL は frontend に渡さない。
start_frontend() {
  local title; title="$(frontend_process_name)"
  if [ -f "$ROOT/frontend/server.js" ]; then
    # standalone の server.js は HOSTNAME / PORT で bind 先を決める
    (cd "$ROOT/frontend" && { env -u THOTH_SLACK_WEBHOOK_URL NODE_ENV=production \
      HOSTNAME="$FRONTEND_HOST" PORT="$FRONTEND_PORT" BACKEND_URL="http://127.0.0.1:$BACKEND_PORT" \
      PROCESS_TITLE="$title" \
      nohup node --require "$ROOT/scripts/set_process_title.cjs" "$ROOT/frontend/server.js" >>"$LOG_DIR/frontend.log" 2>&1 & echo $! >"$(pid_file frontend)"; })
    return
  fi
  local mode="${THOTH_FRONTEND_MODE:-start}" dev_origins="${ALLOWED_DEV_ORIGINS:-}" node_env=()
  # 開発サーバは bind 先を許可オリジンの既定にする(未指定だと /_next/* が403になる)
  if [ -z "$dev_origins" ] && [ "$FRONTEND_PUBLIC" = 1 ]; then dev_origins="$FRONTEND_HOST"; fi
  # npm run start が付けていた NODE_ENV は start モードだけ指定する(next dev は NODE_ENV があると壊れる)
  if [ "$mode" = start ]; then node_env=(NODE_ENV=production); fi
  (cd "$ROOT/frontend" && { env -u NODE_ENV -u THOTH_SLACK_WEBHOOK_URL ${node_env[@]+"${node_env[@]}"} \
    ALLOWED_DEV_ORIGINS="$dev_origins" BACKEND_URL="http://127.0.0.1:$BACKEND_PORT" PROCESS_TITLE="$title" \
    nohup node --require "$ROOT/scripts/set_process_title.cjs" "$ROOT/frontend/node_modules/next/dist/bin/next" \
    "$mode" -H "$FRONTEND_HOST" -p "$FRONTEND_PORT" >>"$LOG_DIR/frontend.log" 2>&1 & echo $! >"$(pid_file frontend)"; })
}

# launchd(常時起動)のラベルと登録状態。service.sh / start.sh 共通。
service_label() { echo "com.nosetech.thoth.$INSTANCE.$1"; }
service_loaded() { launchctl print "gui/$(id -u)/$(service_label "$1")" >/dev/null 2>&1; }

# 待ち受けるポートが使用中なら、メッセージを出してエラー終了する。引数: 名前 ホスト ポート
check_port_free() {
  if python3 -I -c 'import socket,sys; s=socket.socket(); s.settimeout(1); sys.exit(0 if s.connect_ex((sys.argv[1], int(sys.argv[2]))) == 0 else 1)' "$2" "$3"; then
    echo "$1 のポート $3 は使用中です。config/config.yaml の $1.port を変更するか、使用中のプロセスを停止してください" >&2
    exit 1
  fi
}

# 起動前の検査(start.sh 共通)。launchd 登録済み・起動済みならエラー終了する。引数: サービス名
guard_start() {
  if [ "$(uname)" = Darwin ] && service_loaded "$1"; then
    echo "$1 は launchd(常時起動)に登録されています。scripts/service.sh stop か uninstall を実行してください" >&2
    exit 1
  fi
  if is_running "$1"; then
    echo "$1 は既に起動しています(pid $(cat "$(pid_file "$1")"))。先に scripts/stop.sh を実行してください" >&2
    exit 1
  fi
}

# 展開先直下の .env から指定キーの値を出力する。キーが無ければ失敗する(同じキーは後の行が優先)。
# .env は source せず(シェルとして実行しない)、KEY=VALUE の行だけを解釈する。
dotenv_value() {
  local f="$ROOT/.env" line value result="" found=1
  [ -f "$f" ] || return 1
  local re="^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=[[:space:]]*(.*)\$"
  while IFS= read -r line || [ -n "$line" ]; do
    [[ $line =~ $re ]] || continue
    value=${BASH_REMATCH[2]}
    case "$value" in
      \"*) value=${value:1} value=${value%%\"*} ;; # 引用符で囲んだ値(後ろのコメントは無視)
      \'*) value=${value:1} value=${value%%\'*} ;;
      \#*) value="" ;;
      *) value="${value%%[[:space:]]#*}" ;; # 行末コメント
    esac
    value="${value%"${value##*[![:space:]]}"}" # 末尾の空白
    result=$value found=0
  done <"$f"
  [ "$found" = 0 ] || return 1
  printf '%s\n' "$result"
}

# 展開先直下の .env から frontend の公開先(LAN_IP / TAILSCALE_IP)だけを読み込んで export する
# (配布版の start.sh / service.sh が使う)。起動時に設定済みの環境変数は .env より優先する。
# THOTH_SLACK_WEBHOOK_URL などの秘密情報は export しない(backend が .env から直接読む。
# export すると thoth が起動する管理対象アプリやヘルスチェックの環境にまで渡ってしまう)。
load_env_file() {
  local key value
  for key in LAN_IP TAILSCALE_IP; do
    [ -z "${!key+x}" ] || continue
    value="$(dotenv_value "$key")" || continue
    [ -z "$value" ] || export "$key=$value"
  done
}

# ps 上のプロセス名(#82)を出力する。引数: 環境変数名 既定名
# 環境変数 → .env → 既定名の順。空文字が指定されていれば空(上書きしない)。
resolve_process_name() {
  local name=$1 value
  if [ -n "${!name+x}" ]; then
    value=${!name}
  else
    value="$(dotenv_value "$name")" || value=$2
  fi
  value="${value#"${value%%[![:space:]]*}"}"
  value="${value%"${value##*[![:space:]]}"}"
  printf '%s\n' "$value"
}

frontend_process_name() { resolve_process_name FRONTEND_PROCESS_NAME thoth-frontend; }
