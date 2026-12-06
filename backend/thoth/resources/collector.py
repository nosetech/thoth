"""CPU・メモリの定期収集（設計: docs/architecture.md「CPU・メモリ収集（#18）」）。

- ``ResourceCollector`` は lifespan の常駐ループ。``resources.interval`` ごとに、thoth が稼働中と
  把握している process サービスのプロセスツリー（本体＋子孫）の CPU・メモリを ``psutil`` で取得し、
  ``resource_sample`` に保存する。1 回の失敗でループを止めない。
- 子孫は 1 回の収集につき 1 度だけ作る親子表（全プロセスの ppid）から辿る
  （サービスごとに全プロセスを走査しない）。
- CPU 使用率は前回収集時からの CPU 時間（user + system）の増分を経過時間で割って求める（1 コア =
  100%）。前回の値が無い初回は求められないので None にする。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import psutil
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from thoth.apps.registry import RegistryHolder
from thoth.apps.schema import App, ProcessService
from thoth.db.models import ResourceSample
from thoth.process.manager import ProcessError, ProcessManager
from thoth.resources.downsample import downsample, purge_rollups
from thoth.selfmon.builtin import is_builtin

logger = logging.getLogger(__name__)

PURGE_INTERVAL = 3600.0

ProcKey = tuple[int, float]  # (pid, create_time)。PID の再利用を区別する


@dataclass(frozen=True)
class TreeUsage:
    pid: int
    cpu_percent: float | None
    rss_bytes: int
    num_procs: int


@dataclass(frozen=True)
class _Baseline:
    monotonic: float
    wall: float
    cpu: dict[ProcKey, float]


def children_map() -> dict[int, list[int]]:
    """全プロセスの親 PID → 子 PID の表（1 回の収集で 1 度だけ作る）。"""
    out: dict[int, list[int]] = defaultdict(list)
    for p in psutil.process_iter(["ppid"]):
        ppid = p.info.get("ppid")
        if ppid is not None and ppid != p.pid:
            out[ppid].append(p.pid)
    return out


def tree_pids(root: int, children: dict[int, list[int]]) -> list[int]:
    """root と、その子孫の PID（root が先頭）。"""
    seen = {root}
    order = [root]
    i = 0
    while i < len(order):
        for c in children.get(order[i], ()):
            if c not in seen:
                seen.add(c)
                order.append(c)
        i += 1
    return order


def _measure(pid: int) -> tuple[ProcKey, float, int] | None:
    """(キー, CPU 時間の合計秒, RSS)。消えた・読めないプロセスは None。"""
    try:
        p = psutil.Process(pid)
        with p.oneshot():
            if p.status() == psutil.STATUS_ZOMBIE:
                return None
            created = p.create_time()
            t = p.cpu_times()
            rss = p.memory_info().rss
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return None
    return (pid, created), t.user + t.system, rss


class TreeSampler:
    """サービスごとの前回の CPU 時間を覚え、プロセスツリーの使用率を求める。"""

    def __init__(self) -> None:
        self._prev: dict[tuple[str, str], _Baseline] = {}

    def forget(self, keep: set[tuple[str, str]]) -> None:
        for key in set(self._prev) - keep:
            del self._prev[key]

    def sample(
        self,
        key: tuple[str, str],
        root: int,
        children: dict[int, list[int]],
        *,
        monotonic: float | None = None,
        wall: float | None = None,
    ) -> TreeUsage | None:
        mono = time.monotonic() if monotonic is None else monotonic
        now = time.time() if wall is None else wall
        cpu: dict[ProcKey, float] = {}
        rss = 0
        for i, pid in enumerate(tree_pids(root, children)):
            m = _measure(pid)
            if m is None:
                if i == 0:  # 本体が読めなければ収集しない
                    self._prev.pop(key, None)
                    return None
                continue
            k, total, r = m
            cpu[k] = total
            rss += r

        prev = self._prev.get(key)
        self._prev[key] = _Baseline(mono, now, cpu)
        root_key = next(iter(cpu))
        if prev is None or root_key not in prev.cpu or mono <= prev.monotonic:
            return TreeUsage(root, None, rss, len(cpu))  # 初回・本体が入れ替わった
        used = 0.0
        for k, total in cpu.items():
            if k in prev.cpu:
                used += max(0.0, total - prev.cpu[k])
            elif k[1] >= prev.wall:  # 前回以降に生まれたプロセスは CPU 時間をすべて計上する
                used += total
            # 前回から存在したが木に居なかったもの（付け替え等）は増分が分からないので数えない
        pct = used / (mono - prev.monotonic) * 100.0
        return TreeUsage(root, round(pct, 1), rss, len(cpu))


def purge_old(engine: Engine, retention_days: int, now: datetime | None = None) -> int:
    cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    with Session(engine) as s:
        n = s.execute(delete(ResourceSample).where(ResourceSample.sampled_at < cutoff)).rowcount
        s.commit()
    return n or 0


@dataclass(frozen=True)
class CollectorRun:
    finished_at: datetime
    duration_ms: float
    services: int  # 値を取れたサービス数


class ResourceCollector:
    def __init__(
        self,
        engine: Engine,
        holder: RegistryHolder,
        mgr: ProcessManager,
        interval: int,
        retention_days: int,
        raw_retention_hours: int = 24,
        builtin_pid: Callable[[str], int | None] | None = None,
    ):
        self.interval = interval
        self.retention_days = retention_days
        self.raw_retention_hours = raw_retention_hours
        self._engine = engine
        self._holder = holder
        self._mgr = mgr
        self._builtin_pid = builtin_pid  # 組み込みアプリ THOTH のサービス id → PID（#72）
        self._sampler = TreeSampler()
        self._next_purge = 0.0
        self._task: asyncio.Task | None = None
        self._stopping = False
        self.last_run: CollectorRun | None = None
        self.last_error_at: datetime | None = None  # collect() が例外で失敗した最後の時刻
        self.unreadable: set[tuple[str, str]] = set()  # 稼働中だが本体を読めなかったサービス

    def status_of(self, app: App, svc: ProcessService) -> tuple[bool, int | None]:
        """(稼働中か, PID)。組み込みアプリ THOTH は常に稼働中で、PID は取得できなければ None。"""
        if is_builtin(app) and self._builtin_pid is not None:
            return True, self._builtin_pid(svc.id)
        st = self._mgr.status(app, svc)  # ProcessError は呼び出し側で扱う
        return st.running, st.pid

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        # スレッドで実行中の collect() は取り消せないので、以降の保存をしないよう印を付ける
        self._stopping = True
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.collect)
            except asyncio.CancelledError:
                raise
            except Exception:  # 1 回の失敗でループを止めない
                self.last_error_at = datetime.now(UTC)
                logger.exception("CPU・メモリ収集のループで想定外のエラー")
            await asyncio.sleep(self.interval)

    def collect(self) -> CollectorRun:
        """1 回分を収集して保存する（同期。スレッドで呼ぶ）。"""
        started = time.perf_counter()
        now_mono = time.monotonic()
        if now_mono >= self._next_purge:
            self._next_purge = now_mono + PURGE_INTERVAL
            try:
                moved = downsample(self._engine, self.raw_retention_hours)
                if moved:
                    logger.info("CPU・メモリの生データ %d 件を 5 分平均に間引きました", moved)
                n = purge_old(self._engine, self.retention_days) + purge_rollups(
                    self._engine, self.retention_days
                )
                if n:
                    logger.info("古い CPU・メモリの収集結果を %d 件削除しました", n)
            except Exception:
                logger.exception("CPU・メモリの間引き・削除に失敗しました")

        targets: list[tuple[tuple[str, str], int]] = []
        no_pid: set[tuple[str, str]] = set()  # 稼働中だが PID を特定できないサービス
        for app in self._holder.monitored.apps:
            for svc in app.services:
                if not isinstance(svc, ProcessService):
                    continue
                try:
                    running, pid = self.status_of(app, svc)
                except ProcessError:
                    continue
                if running and pid is not None:
                    targets.append(((app.id, svc.id), pid))
                elif running:
                    no_pid.add((app.id, svc.id))
        self._sampler.forget({k for k, _ in targets})

        rows: list[ResourceSample] = []
        unreadable: set[tuple[str, str]] = set(no_pid)
        if targets:
            # 時刻は親子表を作る前に取る（その後に生まれた子を「前回以降に生まれた」と数えるため）
            mono = time.monotonic()
            wall = time.time()
            children = children_map()
            at = datetime.now(UTC)
            for key, pid in targets:
                try:
                    u = self._sampler.sample(key, pid, children, monotonic=mono, wall=wall)
                except Exception:
                    logger.exception("CPU・メモリの取得に失敗: %s/%s", *key)
                    unreadable.add(key)
                    continue
                if u is None:
                    unreadable.add(key)
                    continue
                rows.append(
                    ResourceSample(
                        app_id=key[0],
                        service_id=key[1],
                        pid=u.pid,
                        cpu_percent=u.cpu_percent,
                        rss_bytes=u.rss_bytes,
                        num_procs=u.num_procs,
                        sampled_at=at,
                    )
                )
        self.unreadable = unreadable
        if rows and not self._stopping:
            with Session(self._engine) as s:
                s.add_all(rows)
                s.commit()
        run = CollectorRun(
            datetime.now(UTC), round((time.perf_counter() - started) * 1000, 1), len(rows)
        )
        self.last_run = run
        return run
