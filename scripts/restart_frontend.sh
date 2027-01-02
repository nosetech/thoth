#!/usr/bin/env bash
# frontend だけを指定のホストで起動し直す(公開モードの切り替え。#108)。backend が実行する。
#   scripts/restart_frontend.sh {launchd|manual} <host> <public 0|1>
# launchd: frontend の plist の bind 先だけを書き換えて登録し直す(他の値は保つ)。
# manual : start.sh の PID ファイルの frontend だけを停止して起動し直す。
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[ $# -eq 3 ] || { echo "使い方: $0 {launchd|manual} <host> <public 0|1>" >&2; exit 1; }
METHOD=$1
load_env_file
load_config
FRONTEND_HOST=$2
FRONTEND_PUBLIC=$3
echo "$(date '+%Y-%m-%d %H:%M:%S') frontend を $FRONTEND_HOST:$FRONTEND_PORT で起動し直します($METHOD)"

case "$METHOD" in
  launchd)
    # shellcheck source=service_common.sh
    source "$ROOT/scripts/service_common.sh"
    plist="$(plist_path frontend)"
    [ -f "$plist" ] || { echo "plist がありません: $plist" >&2; exit 1; }
    # 開発用は next の -H、配布版は環境変数 HOSTNAME で bind 先を決める
    python3 -I - "$plist" "$FRONTEND_HOST" <<'PY'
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
    bootout_svc frontend
    bootstrap_svc frontend
    ;;
  manual)
    stop_service frontend
    start_frontend
    ;;
  *) echo "起動方法は launchd か manual を指定してください: $METHOD" >&2; exit 1 ;;
esac
