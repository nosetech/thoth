"""backend の ps 上のプロセス名を固有名にする（#82）。

環境変数 ``BACKEND_PROCESS_NAME``、無ければリポジトリ直下の ``.env``、どちらも無ければ
``thoth-backend``。空文字なら変更しない。``setproctitle`` は C 拡張なので必須にせず、
未インストールや設定失敗は警告ログだけで起動を続ける。

プロセス名は人間が ``ps`` で見分けるためだけのもの。停止処理は名前で探さない。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from pathlib import Path

from thoth.notify.slack import DOTENV_PATH, read_dotenv

logger = logging.getLogger(__name__)

PROCESS_NAME_ENV = "BACKEND_PROCESS_NAME"
DEFAULT_PROCESS_NAME = "thoth-backend"


def resolve_process_name(
    environ: Mapping[str, str] | None = None, dotenv: Path = DOTENV_PATH
) -> str | None:
    """設定するプロセス名を返す。空文字が指定されていれば None（変更しない）。"""
    env = os.environ if environ is None else environ
    value = env.get(PROCESS_NAME_ENV)
    if value is None:
        value = read_dotenv(dotenv).get(PROCESS_NAME_ENV, DEFAULT_PROCESS_NAME)
    return value.strip() or None


def apply_process_name(
    environ: Mapping[str, str] | None = None, dotenv: Path = DOTENV_PATH
) -> None:
    """プロセス名を設定する。失敗しても例外は出さない（起動を妨げない）。"""
    try:
        name = resolve_process_name(environ, dotenv)
        if name is None:
            return
        import setproctitle

        setproctitle.setproctitle(name)
    except ImportError:
        logger.warning(
            "setproctitle が未インストールのため、プロセス名は変更しません"
            "（backend/ で uv sync --frozen を実行してください）"
        )
    except Exception:
        logger.warning("プロセス名を設定できませんでした", exc_info=True)
