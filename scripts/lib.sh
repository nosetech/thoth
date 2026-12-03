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

# リポジトリ(展開先)直下の .env を読み込んで export する(配布版の start.sh / service.sh が使う)。
# 起動時に設定済みの環境変数は .env より優先する。値はログ・出力に出さない。
load_env_file() {
  local f="$ROOT/.env" name preset=()
  [ -f "$f" ] || return 0
  for name in LAN_IP TAILSCALE_IP THOTH_SLACK_WEBHOOK_URL; do
    if [ -n "${!name+x}" ]; then preset+=("$name=${!name}"); fi
  done
  set -a
  # shellcheck disable=SC1090
  source "$f"
  set +a
  if [ ${#preset[@]} -gt 0 ]; then
    for name in "${preset[@]}"; do export "${name%%=*}=${name#*=}"; done
  fi
}
