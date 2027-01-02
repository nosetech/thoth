# shellcheck shell=bash
# service.sh(開発用 scripts/service.sh・配布版 dist/scripts/service.sh)共通の launchd 制御。
# 呼び出し側で lib.sh を source し、check_prerequisites / ensure_frontend_build を定義してから
# source して service_main "$@" を呼ぶ。plist テンプレートは scripts/com.nosetech.thoth.<svc>.plist.example
# (配布版の frontend は dist/scripts/ の node server.js 起動用が同じ名前で同梱される)。

SERVICES=(backend frontend)
AGENT_DIR="$HOME/Library/LaunchAgents"
DOMAIN="gui/$(id -u)"

usage() { echo "使い方: $0 {install|uninstall|start|stop|restart|status}" >&2; exit 1; }

plist_path() { echo "$AGENT_DIR/$(service_label "$1").plist"; }

# start.sh で起動中のプロセスがあると二重起動になるので止める
refuse_if_manual_running() {
  local svc
  for svc in "${SERVICES[@]}"; do
    if is_running "$svc"; then
      echo "$svc は scripts/start.sh で起動中です(pid $(cat "$(pid_file "$svc")"))。先に scripts/stop.sh を実行してください" >&2
      exit 1
    fi
  done
}

# テンプレートの __KEY__ を値(XMLエスケープ済み)で置換して plist を生成する
render_plist() {
  local svc=$1 node_dir path extra="" name val
  node_dir="$(dirname "$(command -v node)")"
  path="$node_dir:$(dirname "$(command -v uv)"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
  # backend の追加の環境変数(__EXTRA_ENV__ は backend のテンプレートにのみある)。
  # LAN_IP / TAILSCALE_IP は管理対象アプリの起動モード(lan / vpn)の ${LAN_IP} などの展開に使う
  # (start.sh で起動した場合と揃える)。秘密情報(Webhook URL)は plist に入れない。
  for name in THOTH_CONFIG LAN_IP TAILSCALE_IP; do
    [ -n "${!name:-}" ] || continue
    val=${!name//&/&amp;}; val=${val//</&lt;}; val=${val//>/&gt;}
    extra="$extra
    <key>$name</key>
    <string>$val</string>"
  done
  # backend のプロセス名(#82)は backend が .env を直接読む。install / restart 時の環境変数で
  # 指定されている場合だけ引き継ぐ(空文字は「上書きしない」指定なのでそのまま入れる)
  if [ -n "${BACKEND_PROCESS_NAME+x}" ]; then
    val=${BACKEND_PROCESS_NAME//&/&amp;}; val=${val//</&lt;}; val=${val//>/&gt;}
    extra="$extra
    <key>BACKEND_PROCESS_NAME</key>
    <string>$val</string>"
  fi
  python3 -I - "$ROOT/scripts/com.nosetech.thoth.$svc.plist.example" "$(plist_path "$svc")" \
    "LABEL=$(service_label "$svc")" "ROOT=$ROOT" "PATH=$path" "NODE=$(command -v node)" \
    "LOG_FILE=$LOG_DIR/$svc.log" "FRONTEND_HOST=$FRONTEND_HOST" "FRONTEND_PORT=$FRONTEND_PORT" \
    "BACKEND_URL=http://127.0.0.1:$BACKEND_PORT" "PROCESS_TITLE=$(frontend_process_name)" "EXTRA_ENV=$extra" <<'PY'
import sys
from xml.sax.saxutils import escape

src, dst, *pairs = sys.argv[1:]
text = open(src, encoding="utf-8").read()
for pair in pairs:
    key, _, value = pair.partition("=")
    if key != "EXTRA_ENV":
        value = escape(value)
    text = text.replace(f"__{key}__", value)
open(dst, "w", encoding="utf-8").write(text)
PY
  plutil -lint "$(plist_path "$svc")" >/dev/null
}

# frontend の plist の bind 先だけを書き換える(他の値は保つ)。引数: ホスト
# 開発用は next の -H、配布版は環境変数 HOSTNAME で bind 先を決める
set_plist_host() {
  python3 -I - "$(plist_path frontend)" "$1" <<'PY'
import plistlib
import sys

path, host = sys.argv[1:]
with open(path, "rb") as f:
    data = plistlib.load(f)
args = data["ProgramArguments"]
if "-H" in args:
    args[args.index("-H") + 1] = host
else:
    data["EnvironmentVariables"]["HOSTNAME"] = host
with open(path, "wb") as f:
    plistlib.dump(data, f)
PY
}

# bootout は非同期に終わるため、登録が消えるまで待つ(最大約10秒)。失敗しても続行する
bootout_svc() {
  local _
  service_loaded "$1" || return 0
  launchctl bootout "$DOMAIN/$(service_label "$1")" 2>/dev/null || true
  for _ in $(seq 1 50); do
    service_loaded "$1" || return 0
    sleep 0.2
  done
  echo "$1 の登録解除が完了しません: $(service_label "$1")" >&2
  return 1
}

# 直前の bootout 直後は失敗することがあるため、1回だけ待ってリトライする
bootstrap_svc() {
  launchctl bootstrap "$DOMAIN" "$(plist_path "$1")" 2>/dev/null && return 0
  sleep 2
  launchctl bootstrap "$DOMAIN" "$(plist_path "$1")"
}

# 登録(再実行で更新)。backend を先に、frontend を後に起動する
register_all() {
  local svc
  for svc in "${SERVICES[@]}"; do bootout_svc "$svc"; done
  for svc in "${SERVICES[@]}"; do
    render_plist "$svc"
    bootstrap_svc "$svc"
    echo "$svc を登録・起動しました: $(service_label "$svc")"
  done
  echo "backend http://127.0.0.1:$BACKEND_PORT / frontend http://$FRONTEND_HOST:$FRONTEND_PORT"
  echo "ログ: $LOG_DIR/{backend,frontend}.log"
}

service_main() {
  [ $# -eq 1 ] || usage
  local CMD=$1 svc label info pid

  [ "$(uname)" = Darwin ] || { echo "service.sh は macOS(launchd)専用です" >&2; exit 1; }

  load_config
  resolve_frontend_host
  mkdir -p "$LOG_DIR" "$AGENT_DIR"

  case "$CMD" in
    install | restart)
      refuse_if_manual_running
      check_prerequisites
      ensure_frontend_build
      register_all
      ;;
    uninstall)
      for svc in frontend backend; do
        bootout_svc "$svc" || true
        rm -f "$(plist_path "$svc")"
        echo "$svc の登録を解除しました"
      done
      ;;
    start)
      refuse_if_manual_running
      for svc in "${SERVICES[@]}"; do
        [ -f "$(plist_path "$svc")" ] || { echo "$svc は未登録です。先に scripts/service.sh install を実行してください" >&2; exit 1; }
        if service_loaded "$svc"; then
          echo "$svc は既に起動しています"
        else
          # 公開モードが保存されていれば plist の bind 先に反映する(#108)
          if [ "$svc" = frontend ] && saved_bind_mode >/dev/null; then set_plist_host "$FRONTEND_HOST"; fi
          bootstrap_svc "$svc"
          echo "$svc を起動しました"
        fi
      done
      ;;
    stop)
      for svc in frontend backend; do
        if service_loaded "$svc"; then bootout_svc "$svc" && echo "$svc を停止しました(次回ログイン時に再び起動します。恒久的に止めるには uninstall)"; else echo "$svc は起動していません"; fi
      done
      ;;
    status)
      for svc in "${SERVICES[@]}"; do
        label="$(service_label "$svc")"
        if service_loaded "$svc"; then
          info="$(launchctl print "$DOMAIN/$label")"
          pid="$(printf '%s\n' "$info" | awk '$1 == "pid" {print $3; exit}')"
          if [ -n "$pid" ]; then echo "$svc: 稼働中 pid $pid($label)"; else echo "$svc: 登録済みだが起動していません($label)"; fi
        elif [ -f "$(plist_path "$svc")" ]; then
          echo "$svc: plist あり・停止中($label)"
        else
          echo "$svc: 未登録($label)"
        fi
      done
      echo "ログ: $LOG_DIR/{backend,frontend}.log"
      ;;
    *) usage ;;
  esac
}
