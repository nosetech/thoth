#!/usr/bin/env bash
# start.sh で起動した frontend / backend を停止する。
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_config

for svc in frontend backend; do
  stop_service "$svc"
done
