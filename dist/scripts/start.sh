#!/usr/bin/env bash
# 配布版: backend と frontend をバックグラウンドで起動する。
# frontend はビルド済みの standalone 出力(frontend/server.js)を node で起動する(npm・ビルドは不要)。
# frontend の bind 先は .env の LAN_IP / TAILSCALE_IP(どちらか一方)で指定する。未指定なら 127.0.0.1。
set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_env_file
load_config
resolve_frontend_host
mkdir -p "$LOG_DIR"

[ -f "$ROOT/frontend/server.js" ] || { echo "frontend/server.js がありません。展開物が壊れていないか確認してください" >&2; exit 1; }
command -v node >/dev/null || { echo "node が見つかりません。Node.js 22 以上を導入してください" >&2; exit 1; }
command -v uv >/dev/null || { echo "uv が見つかりません" >&2; exit 1; }

require_backend_python
for svc in backend frontend; do guard_start "$svc"; done

# 使用中のポートはエラー終了する(バックグラウンド起動後に失敗に気づけないため、先に検査する)
check_port_free backend 127.0.0.1 "$BACKEND_PORT"
check_port_free frontend "$FRONTEND_HOST" "$FRONTEND_PORT"

# PID ファイルには起動したプロセス自身の PID を記録する(停止は stop.sh が子孫ごと行う)。
# uv run は子プロセスとして python を起こし、記録される PID が uv のものになるため、venv の python を直接起動する(#82)。
(cd "$ROOT/backend" && { nohup "$(backend_python)" -m thoth.main \
  >>"$LOG_DIR/backend.log" 2>&1 & echo $! >"$(pid_file backend)"; })

# BACKEND_URL は /api/* の中継先(実行時に読むため、ポートを変えてもビルドし直す必要はない)。
# standalone の server.js は HOSTNAME / PORT で bind 先を決める。
# Slack の Webhook URL は frontend に渡さない(frontend は使わず、ps に環境変数が出る事故を避ける)。
# server.js は絶対パスで渡す(argv が短いと、Next.js が設定するプロセス名の長さで ps に環境変数が漏れるため)。
# プロセス名(#82)の --require も NODE_OPTIONS ではなく引数で渡し、argv を十分な長さにする。
FRONTEND_TITLE="$(frontend_process_name)"
(cd "$ROOT/frontend" && { env -u THOTH_SLACK_WEBHOOK_URL NODE_ENV=production \
  HOSTNAME="$FRONTEND_HOST" PORT="$FRONTEND_PORT" BACKEND_URL="http://127.0.0.1:$BACKEND_PORT" \
  PROCESS_TITLE="$FRONTEND_TITLE" \
  nohup node --require "$ROOT/scripts/set_process_title.cjs" "$ROOT/frontend/server.js" >>"$LOG_DIR/frontend.log" 2>&1 & echo $! >"$(pid_file frontend)"; })

echo "起動しました: backend http://127.0.0.1:$BACKEND_PORT / frontend http://$FRONTEND_HOST:$FRONTEND_PORT"
if [ "$FRONTEND_PUBLIC" = 0 ]; then
  echo "frontend はローカルのみ(127.0.0.1)で待ち受けています。LAN/Tailscale に公開するには .env に LAN_IP か TAILSCALE_IP を設定してください"
fi
echo "ログ: $LOG_DIR/{backend,frontend}.log"
