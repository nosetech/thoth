#!/usr/bin/env bash
# backend / frontend を launchd の per-user LaunchAgent として常時起動する(macOS)。
#   scripts/service.sh {install|uninstall|start|stop|restart|status}
#   install   : 未ビルドなら frontend を build し、plist を生成して登録・起動する(再実行で更新)
#   uninstall : 停止して登録を解除し、plist を削除する
#   start     : 登録済みサービスを起動する
#   stop      : 停止する(plist は残るため、次回ログイン時に再び起動する。恒久的に止めるなら uninstall)
#   restart   : 設定(config.yaml / LAN_IP / TAILSCALE_IP)を読み直して plist を再生成し、再起動する
# frontend の bind 先は install / restart 時の LAN_IP / TAILSCALE_IP(どちらか一方)で決まる。
# ダッシュボードで公開モードを選んでいる場合は、そのモードが優先される(#108)。
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

# 前提(未準備だと launchd が再起動を繰り返すため、登録前に検出する)
check_prerequisites() {
  [ -x "$ROOT/backend/.venv/bin/python" ] || { echo "backend の依存が未導入です。backend/ で uv sync を実行してください" >&2; exit 1; }
  [ -f "$ROOT/frontend/node_modules/next/dist/bin/next" ] || { echo "frontend の依存が未導入です。frontend/ で npm install を実行してください" >&2; exit 1; }
  command -v node >/dev/null || { echo "node が見つかりません" >&2; exit 1; }
}

ensure_frontend_build() {
  if [ ! -f "$ROOT/frontend/.next/BUILD_ID" ]; then
    echo "frontend をビルドします"
    (cd "$ROOT/frontend" && npm run build)
  fi
}

# shellcheck source=service_common.sh
source "$ROOT/scripts/service_common.sh"
service_main "$@"
