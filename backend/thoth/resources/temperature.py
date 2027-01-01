"""PC（ホスト）の CPU・GPU 温度の収集（設計: docs/architecture.md「PC 温度の収集と通知（#95）」）。

- 取得は Apple Silicon の ``macmon pipe -s 1``（sudo 不要）。thoth は自動インストールしない。
- ``TemperatureMonitor`` は lifespan の常駐ループ。取得できない環境（未導入・実行失敗・不正な
  出力）は状態として持つだけで、例外にせず、値も保存しない。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from thoth.db.models import HostTemperatureSample
from thoth.process.env import SECRET_THOTH_VARS
from thoth.resources.temperature_store import downsample_temperature, purge_temperature

logger = logging.getLogger(__name__)

SENSORS = ("cpu", "gpu")
# launchd から起動すると PATH が限定されるので、Homebrew の置き場所も探す
FALLBACK_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")
TIMEOUT_SECONDS = 10
PURGE_INTERVAL = 3600.0
_MAX_CELSIUS = 150.0

Level = Literal["ok", "warn", "critical"]
Problem = Literal["not_found", "failed", "invalid"]


def level_of(celsius: float, warn: float, critical: float) -> Level:
    if celsius >= critical:
        return "critical"
    return "warn" if celsius >= warn else "ok"


@dataclass(frozen=True)
class Reading:
    """1 回分の取得結果。values が空なら problem に理由が入る。"""

    values: dict[str, float] = field(default_factory=dict)
    problem: Problem | None = None
    detail: str = field(default="", compare=False)  # 失敗の原因（ログ用）


class Sensor(Protocol):
    name: str

    def read(self) -> Reading: ...


def find_command(command: str) -> str | None:
    """パス指定はそのまま、名前は PATH → Homebrew の順に探す。"""
    if os.sep in command:
        return command if os.access(command, os.X_OK) and Path(command).is_file() else None
    search = os.pathsep.join([os.environ.get("PATH", os.defpath), *FALLBACK_DIRS])
    return shutil.which(command, path=search)


def _celsius(value: object) -> float | None:
    """有効な温度だけを返す（null や 0 は「読めない」）。"""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or not 0 < value < _MAX_CELSIUS:
        return None
    return round(float(value), 1)


def parse_macmon(output: str) -> Reading:
    """``macmon pipe`` の出力（1 行 1 JSON）の最後の行から温度を取り出す。"""
    lines = [line for line in output.splitlines() if line.strip()]
    if not lines:
        return Reading(problem="invalid")
    try:
        temp = json.loads(lines[-1])["temp"]
        raw = {s: temp.get(f"{s}_temp_avg") for s in SENSORS}
    except (ValueError, KeyError, TypeError, AttributeError):
        return Reading(problem="invalid")
    values = {s: v for s, x in raw.items() if (v := _celsius(x)) is not None}
    return Reading(values) if values else Reading(problem="invalid")


class MacmonSensor:
    name = "macmon"

    def __init__(self, command: str = "macmon"):
        self.command = command

    def read(self) -> Reading:
        # 毎回探すので、thoth の起動後に導入しても再起動せずに読める
        path = find_command(self.command)
        if path is None:
            return Reading(problem="not_found")
        env = {k: v for k, v in os.environ.items() if k not in SECRET_THOTH_VARS}
        try:
            proc = subprocess.run(
                [path, "pipe", "-s", "1"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=TIMEOUT_SECONDS,
                env=env,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return Reading(problem="failed", detail=str(e))
        if proc.returncode != 0:
            detail = f"exit {proc.returncode}: {proc.stderr.strip()[-200:]}"
            return Reading(problem="failed", detail=detail)
        return parse_macmon(proc.stdout)


@dataclass(frozen=True)
class Latest:
    reading: Reading
    at: datetime


class TemperatureMonitor:
    def __init__(
        self,
        engine: Engine,
        sensor: Sensor,
        *,
        enabled: bool,
        interval: int,
        retention_days: int,
        raw_retention_hours: int,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.enabled = enabled
        self.interval = interval
        self.retention_days = retention_days
        self.raw_retention_hours = raw_retention_hours
        self.sensor_name = sensor.name
        self._engine = engine
        self._sensor = sensor
        self._clock = clock
        self._next_purge = 0.0
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._problem_logged: Problem | None = None
        self.latest: Latest | None = None

    def collect(self) -> Latest | None:
        """1 回分を取得して保存する（同期。スレッドで呼ぶ）。無効なら間引き・削除だけ行う。"""
        now_mono = time.monotonic()
        if now_mono >= self._next_purge:
            self._next_purge = now_mono + PURGE_INTERVAL
            try:
                downsample_temperature(self._engine, self.raw_retention_hours)
                purge_temperature(self._engine, self.retention_days)
            except Exception:
                logger.exception("温度の間引き・削除に失敗しました")
        if not self.enabled:
            return None
        reading = self._sensor.read()
        latest = Latest(reading, self._clock())
        if reading.problem != self._problem_logged:  # 同じ理由は 1 回だけ出す
            self._problem_logged = reading.problem
            if reading.problem:
                logger.warning(
                    "温度を取得できません（%s: %s %s）",
                    self.sensor_name,
                    reading.problem,
                    reading.detail,
                )
        if reading.values and not self._stopping:
            with Session(self._engine) as s:
                s.add_all(
                    HostTemperatureSample(sensor=k, celsius=v, sampled_at=latest.at)
                    for k, v in reading.values.items()
                )
                s.commit()
        self.latest = latest
        return latest

    def start(self) -> None:
        # 無効でも、保存済みの値の間引き・削除は続ける
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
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
                logger.exception("温度収集のループで想定外のエラー")
            await asyncio.sleep(self.interval)
