#!/usr/bin/env bash
# backend と frontend をバックグラウンドで起動する。
#   THOTH_FRONTEND_MODE=start(既定。未ビルドなら build する) | dev
# frontend の bind 先は LAN_IP / TAILSCALE_IP(どちらか一方)で指定する。未指定なら 127.0.0.1。
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_config
resolve_frontend_host
mkdir -p "$LOG_DIR"

MODE="${THOTH_FRONTEND_MODE:-start}"
case "$MODE" in start | dev) ;; *) echo "THOTH_FRONTEND_MODE は start か dev を指定してください: $MODE" >&2; exit 1 ;; esac

require_backend_python
for svc in backend frontend; do guard_start "$svc"; done

# 使用中のポートはエラー終了する(バックグラウンド起動後に失敗に気づけないため、先に検査する)
check_port_free backend 127.0.0.1 "$BACKEND_PORT"
check_port_free frontend "$FRONTEND_HOST" "$FRONTEND_PORT"

if [ "$MODE" = start ] && [ ! -f "$ROOT/frontend/.next/BUILD_ID" ]; then
  echo "frontend をビルドします"
  (cd "$ROOT/frontend" && npm run build)
fi

# backend のプロセス名は backend が環境変数・.env から決める(thoth/procname.py)。
# PID ファイルにサーバー自身の PID を記録するため、uv run を介さず venv の python を直接起動する(#82)。
(cd "$ROOT/backend" && { nohup "$(backend_python)" -m thoth.main \
  >>"$LOG_DIR/backend.log" 2>&1 & echo $! >"$(pid_file backend)"; })

# BACKEND_URL は /api/* の中継先。backend は常に 127.0.0.1
# 開発サーバは bind 先を許可オリジンの既定にする(未指定だと /_next/* が403になる)
DEV_ORIGINS="${ALLOWED_DEV_ORIGINS:-}"
if [ -z "$DEV_ORIGINS" ] && [ "$FRONTEND_PUBLIC" = 1 ]; then DEV_ORIGINS="$FRONTEND_HOST"; fi

# PID ファイルにサーバー自身の PID を記録し、ps 上の名前を変えられるよう、npm を介さず node で
# next を直接起動する(#82)。--require は NODE_OPTIONS ではなく引数で渡し、パスは絶対パスにする
# (argv が短いと、プロセス名の書き換えで ps に環境変数が漏れる)。
# npm run start が付けていた NODE_ENV は start モードだけ指定する(next dev は NODE_ENV があると壊れる)。
if [ "$MODE" = start ]; then NODE_ENV_ARGS=(NODE_ENV=production); else NODE_ENV_ARGS=(); fi
FRONTEND_TITLE="$(frontend_process_name)"
(cd "$ROOT/frontend" && { env -u NODE_ENV -u THOTH_SLACK_WEBHOOK_URL ${NODE_ENV_ARGS[@]+"${NODE_ENV_ARGS[@]}"} \
  ALLOWED_DEV_ORIGINS="$DEV_ORIGINS" BACKEND_URL="http://127.0.0.1:$BACKEND_PORT" PROCESS_TITLE="$FRONTEND_TITLE" \
  nohup node --require "$ROOT/scripts/set_process_title.cjs" "$ROOT/frontend/node_modules/next/dist/bin/next" \
  "$MODE" -H "$FRONTEND_HOST" -p "$FRONTEND_PORT" >>"$LOG_DIR/frontend.log" 2>&1 & echo $! >"$(pid_file frontend)"; })

echo "起動しました: backend http://127.0.0.1:$BACKEND_PORT / frontend http://$FRONTEND_HOST:$FRONTEND_PORT"
if [ "$FRONTEND_PUBLIC" = 1 ]; then
  echo "frontend の bind 先: $FRONTEND_HOST (http://$FRONTEND_HOST:$FRONTEND_PORT)"
else
  echo "frontend はローカルのみ(127.0.0.1)で待ち受けています。LAN/Tailscale に公開するには LAN_IP か TAILSCALE_IP を指定してください"
fi
echo "ログ: $LOG_DIR/{backend,frontend}.log"
