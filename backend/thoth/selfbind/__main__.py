"""``python -m thoth.selfbind <mode>``: モードで bind するホストを出力する（起動スクリプト用）。

IP が解決できない場合は理由を標準エラーに出して終了コード 1。
"""

from __future__ import annotations

import sys

from thoth.config import load_config
from thoth.selfbind import MODES, host_for, ip_problem


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in MODES:
        print(f"使い方: python -m thoth.selfbind {'|'.join(MODES)}", file=sys.stderr)
        return 2
    cfg = load_config()
    host = host_for(cfg, argv[0])
    if host is None:
        print(ip_problem(cfg, argv[0]), file=sys.stderr)
        return 1
    print(host)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
