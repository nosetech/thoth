"""caffeinate の起動・停止と状態。

設計: docs/architecture.md「スリープ防止（caffeinate）（#78）」。

- 起動は argv・``shell=False``・``start_new_session``。
  引数は設定（許可リストのフラグ）から組み立て、``-w <thoth の PID>`` を付ける。
  thoth が異常終了しても caffeinate は一緒に終わる。
- 停止するのは thoth が起動して PID と起動時刻（ps の lstart）を DB に記録した caffeinate だけ。
  照合が合わなければ（PID 再利用・外部で起動したもの）シグナルを送らない。``pkill`` は使わない。
- 「有効にしたい」意思（enabled）を DB に保存し、thoth の起動時に有効なら起動し直す。
  lifespan の終了処理では止めない（``-w`` に任せる）。
"""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from thoth.config import CaffeinateConfig
from thoth.db.models import CaffeinateState
from thoth.process.ps import ProcInfo, process_info

logger = logging.getLogger(__name__)

STATE_ID = 1
STOP_TIMEOUT = 3.0
SETTLE = 0.3  # 起動直後に終了していないか確かめるまでの待ち（秒）

State = Literal["running", "stopped", "unsupported"]


class CaffeinateError(Exception):
    """kind: conflict（二重操作・操作中）/ unsupported（非対応環境）/ failed（失敗）。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class CaffeinateStatus:
    state: State
    enabled: bool
    pid: int | None
    since: datetime | None
    flags: list[str]
    message: str | None


class CaffeinateManager:
    def __init__(
        self,
        engine: Engine,
        cfg: CaffeinateConfig,
        *,
        platform: str = sys.platform,
        popen: Callable[..., subprocess.Popen] | None = None,
        proc_info: Callable[[int], ProcInfo | None] = process_info,
        kill: Callable[[int, int], None] = os.kill,
        which: Callable[[str], str | None] = shutil.which,
        settle: float = SETTLE,
        stop_timeout: float = STOP_TIMEOUT,
    ):
        self._engine = engine
        self._cfg = cfg
        self._platform = platform
        self._popen = popen  # None なら呼び出し時の subprocess.Popen を使う
        self._proc_info = proc_info
        self._kill = kill
        self._which = which
        self._settle = settle
        self._stop_timeout = stop_timeout
        self._op = threading.Lock()  # 開始・停止を排他にする
        self._child: subprocess.Popen | None = None  # 自分で起動した子（終了時に回収する）

    # --- 参照 ---

    def supported(self) -> bool:
        return self._platform == "darwin" and self._which(self._cfg.command) is not None

    def status(self) -> CaffeinateStatus:
        row = self._row()
        enabled = bool(row and row.enabled)
        flags = list(self._cfg.flags)
        if not self.supported():
            return CaffeinateStatus(
                "unsupported", enabled, None, None, flags, "この環境では caffeinate を使えません"
            )
        info = self._running(row)
        if info is not None and row is not None:
            return CaffeinateStatus("running", enabled, info.pid, row.started_at, flags, None)
        message = "スリープ防止が想定外に停止しています" if enabled else None
        return CaffeinateStatus("stopped", enabled, None, None, flags, message)

    # --- 操作 ---

    def start(self) -> None:
        with self._exclusive():
            if not self.supported():
                raise CaffeinateError("unsupported", "この環境では caffeinate を使えません")
            if self._running(self._row()) is not None:
                raise CaffeinateError("conflict", "スリープ防止は既に実行中です")
            self._spawn()

    def stop(self) -> None:
        with self._exclusive():
            row = self._row()
            info = self._running(row)
            if info is None:
                if not (row and row.enabled):
                    raise CaffeinateError("conflict", "スリープ防止は既に停止しています")
                # 想定外に終了していた（異常）: 意思だけ「停止」に戻す
                self._save(enabled=False, info=None)
                return
            self._terminate(info)
            self._save(enabled=False, info=None)

    def restore(self) -> None:
        """thoth の起動時に呼ぶ。

        DB に状態が無ければ enabled_on_start で作り、有効なら起動し直す。
        """
        row = self._row()
        if row is None:
            self._save(enabled=self._cfg.enabled_on_start, info=None)
            row = self._row()
        if row is None or not row.enabled:
            return
        if not self.supported():
            logger.warning("スリープ防止が有効ですが、この環境では caffeinate を使えません")
            return
        try:
            with self._exclusive():
                if self._running(self._row()) is None:
                    self._spawn()
        except CaffeinateError as e:
            logger.warning("スリープ防止を再開できませんでした: %s", e)

    # --- 内部 ---

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        if not self._op.acquire(blocking=False):
            raise CaffeinateError("conflict", "スリープ防止を操作中です")
        try:
            yield
        finally:
            self._op.release()

    def _argv(self) -> list[str]:
        return [self._cfg.command, *self._cfg.flags, "-w", str(os.getpid())]

    def _spawn(self) -> None:
        try:
            popen = self._popen or subprocess.Popen
            proc = popen(
                self._argv(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
            )
        except OSError:
            logger.exception("caffeinate を起動できませんでした")
            raise CaffeinateError("failed", "スリープ防止を開始できませんでした") from None
        time.sleep(self._settle)
        info = self._proc_info(proc.pid) if proc.poll() is None else None
        if info is None:
            self._reap(proc)
            raise CaffeinateError("failed", "スリープ防止を開始できませんでした")
        self._child = proc
        self._save(enabled=True, info=info)

    def _terminate(self, info: ProcInfo) -> None:
        try:
            self._kill(info.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except OSError:
            logger.exception("caffeinate に SIGTERM を送れませんでした")
            raise CaffeinateError("failed", "スリープ防止を停止できませんでした") from None
        deadline = time.monotonic() + self._stop_timeout
        while time.monotonic() < deadline:
            if self._child is not None and self._child.pid == info.pid:
                self._child.poll()  # 自分の子ならゾンビを回収する
            current = self._proc_info(info.pid)
            if current is None or current.started != info.started:
                break
            time.sleep(0.05)
        else:
            raise CaffeinateError("failed", "スリープ防止を停止できませんでした")
        if self._child is not None and self._child.pid == info.pid:
            self._reap(self._child)
            self._child = None

    @staticmethod
    def _reap(proc: subprocess.Popen) -> None:
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass

    def _running(self, row: CaffeinateState | None) -> ProcInfo | None:
        """記録した caffeinate が生きていれば、その情報。PID 再利用・別コマンドは None。"""
        if self._child is not None and self._child.poll() is not None:
            self._child = None  # 想定外に終了した子を回収する（ゾンビを残さない）
        if row is None or row.pid is None or row.proc_started is None:
            return None
        info = self._proc_info(row.pid)
        if info is None or info.started != row.proc_started:
            return None
        argv0 = info.command.split(None, 1)[0] if info.command else ""
        if Path(argv0).name != Path(self._cfg.command).name:
            return None
        return info

    def _row(self) -> CaffeinateState | None:
        with Session(self._engine, expire_on_commit=False) as s:
            return s.get(CaffeinateState, STATE_ID)

    def _save(self, *, enabled: bool, info: ProcInfo | None) -> None:
        now = datetime.now(UTC)
        with Session(self._engine) as s:
            row = s.get(CaffeinateState, STATE_ID)
            if row is None:
                row = CaffeinateState(id=STATE_ID)
                s.add(row)
            row.enabled = enabled
            row.pid = info.pid if info else None
            row.proc_started = info.started if info else None
            row.started_at = now if info else None
            row.updated_at = now
            s.commit()
