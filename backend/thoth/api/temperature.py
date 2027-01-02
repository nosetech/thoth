"""PC の CPU・GPU 温度の API（読み取りのみ。設計: docs/architecture.md「PC 温度…（#95）」）。"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import Engine

from thoth.api.deps import get_config, get_engine, get_temperature_monitor
from thoth.config import Config
from thoth.resources.temperature import SENSORS, TemperatureMonitor, level_of
from thoth.resources.temperature_store import build_temperature_series, has_temperature_history

router = APIRouter(prefix="/api/temperature", tags=["temperature"])

ConfigDep = Annotated[Config, Depends(get_config)]
EngineDep = Annotated[Engine, Depends(get_engine)]
MonitorDep = Annotated[TemperatureMonitor, Depends(get_temperature_monitor)]

INSTALL_HINT = (
    "brew install macmon で macmon を導入すると表示されます(thoth は自動インストールしません)"
)
_HINTS = {
    "not_found": INSTALL_HINT,
    "failed": "macmon の実行に失敗しました。ターミナルで macmon pipe -s 1 が動くか確認してください",
    "invalid": "macmon の出力から温度を読めませんでした。macmon の版を確認してください",
}


class SensorOut(BaseModel):
    id: Literal["cpu", "gpu"]
    celsius: float | None
    state: Literal["ok", "warn", "critical", "unavailable"]


class TemperatureOut(BaseModel):
    # pending: 起動直後でまだ取得していない / unavailable: 取得できない / disabled: 設定で無効
    status: Literal["ok", "pending", "unavailable", "disabled"]
    reason: Literal["not_found", "failed", "invalid", "stale"] | None = None  # unavailable の理由
    hint: str | None = None
    sensor: str  # 使用するコマンド
    interval: int
    warn_celsius: float
    critical_celsius: float
    sampled_at: datetime | None = None
    sensors: list[SensorOut]
    has_history: bool  # 保存済みの値があるか（今は取得できなくてもグラフを出すため）


class PointOut(BaseModel):
    at: datetime  # 集約の点は区間の開始
    avg: float
    min: float
    max: float


class StatOut(BaseModel):
    avg: float | None
    min: float | None
    max: float | None


class SensorSeriesOut(BaseModel):
    id: Literal["cpu", "gpu"]
    points: list[PointOut]
    stats: StatOut


class TemperatureSeriesOut(BaseModel):
    range: Literal["1h", "6h", "24h", "7d"]
    since: datetime
    until: datetime
    resolution_seconds: int
    aggregated: bool
    retention_days: int
    warn_celsius: float
    critical_celsius: float
    sensors: list[SensorSeriesOut]


@router.get("")
def current(cfg: ConfigDep, engine: EngineDep, monitor: MonitorDep) -> TemperatureOut:
    t = cfg.temperature
    latest = monitor.latest
    values: dict[str, float] = {}
    reason = None
    hint = None
    sampled_at = None
    if not monitor.enabled:
        status = "disabled"
    elif latest is None:
        status = "pending"
    else:
        sampled_at = latest.at
        stale = timedelta(seconds=max(monitor.interval * 3, 60))
        if latest.reading.problem:
            status = "unavailable"
            reason = latest.reading.problem
            hint = _HINTS[reason]
        elif datetime.now(UTC) - latest.at > stale:
            status = "unavailable"
            reason = "stale"
            hint = "温度の収集が止まっています。thoth のサーバーログを確認してください"
        else:
            status = "ok"
            values = latest.reading.values
    return TemperatureOut(
        status=status,
        reason=reason,
        hint=hint,
        sensor=monitor.sensor_name,
        interval=monitor.interval,
        warn_celsius=t.warn_celsius,
        critical_celsius=t.critical_celsius,
        sampled_at=sampled_at,
        has_history=has_temperature_history(engine),
        sensors=[
            SensorOut(
                id=s,
                celsius=values.get(s),
                state=level_of(values[s], t.warn_celsius, t.critical_celsius)
                if s in values
                else "unavailable",
            )
            for s in SENSORS
        ],
    )


@router.get("/series")
def series(
    cfg: ConfigDep,
    engine: EngineDep,
    monitor: MonitorDep,
    period: Annotated[Literal["1h", "6h", "24h", "7d"], Query(alias="range")] = "1h",
) -> TemperatureSeriesOut:
    """グラフ用の時系列。粒度は CPU・メモリと同じ。"""
    data = build_temperature_series(engine, SENSORS, period)
    grain = data.pop("grain")
    return TemperatureSeriesOut(
        **data,
        resolution_seconds=grain or monitor.interval,
        aggregated=grain is not None,
        retention_days=monitor.retention_days,
        warn_celsius=cfg.temperature.warn_celsius,
        critical_celsius=cfg.temperature.critical_celsius,
    )
