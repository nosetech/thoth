#!/usr/bin/env bash
# 配布版: backend / frontend を launchd の per-user LaunchAgent として常時起動する(macOS)。
#   scripts/service.sh {install|uninstall|start|stop|restart|status}
#   install   : plist を生成して登録・起動する(再実行で更新)
#   uninstall : 停止して登録を解除し、plist を削除する
#   start     : 登録済みサービスを起動する
#   stop      : 停止する(plist は残るため、次回ログイン時に再び起動する。恒久的に止めるなら uninstall)
#   restart   : 設定(config.yaml / .env の LAN_IP / TAILSCALE_IP)を読み直して plist を再生成し、再起動する
# frontend はビルド済みの standalone 出力(frontend/server.js)を node で起動する。
# launchd 制御の本体は開発用と共通(service_common.sh)。
set -euo pipefail
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_env_file

# 前提(未準備だと launchd が再起動を繰り返すため、登録前に検出する)
check_prerequisites() {
  [ -x "$ROOT/backend/.venv/bin/python" ] || { echo "backend の依存が未導入です。backend/ で uv sync --frozen を実行してください" >&2; exit 1; }
  [ -f "$ROOT/frontend/server.js" ] || { echo "frontend/server.js がありません。展開物が壊れていないか確認してください" >&2; exit 1; }
  command -v node >/dev/null || { echo "node が見つかりません。Node.js 22 以上を導入してください" >&2; exit 1; }
  command -v uv >/dev/null || { echo "uv が見つかりません" >&2; exit 1; }
}

# 配布版の frontend はビルド済み
ensure_frontend_build() { :; }

# shellcheck source=/dev/null
source "$ROOT/scripts/service_common.sh"
service_main "$@"
