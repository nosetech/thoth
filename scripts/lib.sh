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

# frontend の bind 先を TAILSCALE_IP / LAN_IP から決める(0.0.0.0 は使わない)。
# 両方指定はエラー、どちらも未指定なら 127.0.0.1(ローカルのみ)。
resolve_frontend_host() {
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
