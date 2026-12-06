"""CPU・メモリ（#18）の現在値・履歴 API（設計: docs/architecture.md「CPU・メモリ収集（#18）」）。"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from thoth.api.deps import (
    get_engine,
    get_registry_holder,
    get_resource_collector,
)
from thoth.apps.registry import RegistryHolder
from thoth.apps.schema import ProcessService
from thoth.db.models import ResourceSample
from thoth.process.manager import ProcessError
from thoth.resources.collector import ResourceCollector
from thoth.resources.series import RANGES, build_series

router = APIRouter(prefix="/api/resources", tags=["resources"])

HolderDep = Annotated[RegistryHolder, Depends(get_registry_holder)]
EngineDep = Annotated[Engine, Depends(get_engine)]
CollectorDep = Annotated[ResourceCollector, Depends(get_resource_collector)]


class CollectorOut(BaseModel):
    interval: int
    retention_days: int
    raw_retention_hours: int
    last_run_at: datetime | None
    last_duration_ms: float | None
    last_error_at: datetime | None


class ServiceResourceOut(BaseModel):
    app_id: str
    app_name: str
    service_id: str
    service_name: str
    # ok: 値あり / pending: 稼働中だが今回の起動後の値がまだ無い /
    # unavailable: 稼働中だが直近の収集でプロセスを読めなかった（権限など）/ stopped: 停止中
    state: Literal["ok", "pending", "unavailable", "stopped"]
    pid: int | None = None
    cpu_percent: float | None = None
    rss_bytes: int | None = None
    num_procs: int | None = None
    sampled_at: datetime | None = None


class ResourcesOut(BaseModel):
    collector: CollectorOut
    services: list[ServiceResourceOut]


class ResourceSampleOut(BaseModel):
    pid: int
    cpu_percent: float | None
    rss_bytes: int
    num_procs: int
    sampled_at: datetime


class SeriesPointOut(BaseModel):
    at: datetime  # 点の時刻（集約の点は区間の開始）
    cpu_avg: float | None
    cpu_min: float | None
    cpu_max: float | None
    rss_avg: int
    rss_min: int
    rss_max: int
    num_procs: int  # 区間内の最大


class StatOut(BaseModel):
    avg: float | None
    min: float | None
    max: float | None


class SeriesStatsOut(BaseModel):
    samples: int
    cpu: StatOut
    rss: StatOut


class SeriesOut(BaseModel):
    app_id: str
    service_id: str
    range: Literal["1h", "6h", "24h", "7d"]
    since: datetime
    until: datetime
    # 点の間隔（秒）。生データ（1 時間）は収集間隔、それ以外は平均の区間
    resolution_seconds: int
    aggregated: bool  # 平均に集約した点か（最小・最大が平均と別に意味を持つ）
    retention_days: int
    points: list[SeriesPointOut]
    stats: SeriesStatsOut


def _latest(engine: Engine, app_id: str, service_id: str) -> ResourceSample | None:
    with Session(engine) as s:
        return s.scalars(
            select(ResourceSample)
            .where(ResourceSample.app_id == app_id, ResourceSample.service_id == service_id)
            .order_by(ResourceSample.sampled_at.desc(), ResourceSample.id.desc())
            .limit(1)
        ).first()


@router.get("")
def current(holder: HolderDep, engine: EngineDep, collector: CollectorDep) -> ResourcesOut:
    """process サービスごとの最新の収集値。今の PID と違う・古すぎる値は出さない（pending）。"""
    now = datetime.now(UTC)
    stale = timedelta(seconds=max(collector.interval * 3, 60))
    out: list[ServiceResourceOut] = []
    for app in holder.monitored.apps:
        for svc in app.services:
            if not isinstance(svc, ProcessService):
                continue
            try:
                running, pid = collector.status_of(app, svc)
            except ProcessError:
                continue
            names = {
                "app_id": app.id,
                "app_name": app.name,
                "service_id": svc.id,
                "service_name": svc.name or svc.id,
            }
            if not running:
                out.append(ServiceResourceOut(**names, state="stopped"))
                continue
            if pid is None:  # 稼働中だが PID を特定できない（THOTH の frontend など）
                out.append(ServiceResourceOut(**names, state="unavailable"))
                continue
            row = _latest(engine, app.id, svc.id)
            if row is None or row.pid != pid or now - row.sampled_at > stale:
                state = "unavailable" if (app.id, svc.id) in collector.unreadable else "pending"
                out.append(ServiceResourceOut(**names, state=state, pid=pid))
                continue
            out.append(
                ServiceResourceOut(
                    **names,
                    state="ok",
                    pid=row.pid,
                    cpu_percent=row.cpu_percent,
                    rss_bytes=row.rss_bytes,
                    num_procs=row.num_procs,
                    sampled_at=row.sampled_at,
                )
            )
    run = collector.last_run
    return ResourcesOut(
        collector=CollectorOut(
            interval=collector.interval,
            retention_days=collector.retention_days,
            raw_retention_hours=collector.raw_retention_hours,
            last_run_at=run.finished_at if run else None,
            last_duration_ms=run.duration_ms if run else None,
            last_error_at=collector.last_error_at,
        ),
        services=out,
    )


@router.get("/{app_id}/{service_id}/history")
def history(
    app_id: str,
    service_id: str,
    holder: HolderDep,
    engine: EngineDep,
    limit: Annotated[int, Query(ge=1, le=2000)] = 120,
) -> list[ResourceSampleOut]:
    """新しい順の収集結果。"""
    app = holder.monitored.get(app_id)
    svc = next((s for s in app.services if s.id == service_id), None) if app else None
    if svc is None or not isinstance(svc, ProcessService):
        raise HTTPException(status_code=404, detail="service not found")
    with Session(engine) as s:
        rows = s.scalars(
            select(ResourceSample)
            .where(ResourceSample.app_id == app_id, ResourceSample.service_id == service_id)
            .order_by(ResourceSample.sampled_at.desc(), ResourceSample.id.desc())
            .limit(limit)
        ).all()
    return [
        ResourceSampleOut(
            pid=r.pid,
            cpu_percent=r.cpu_percent,
            rss_bytes=r.rss_bytes,
            num_procs=r.num_procs,
            sampled_at=r.sampled_at,
        )
        for r in rows
    ]


@router.get("/{app_id}/{service_id}/series")
def series(
    app_id: str,
    service_id: str,
    holder: HolderDep,
    engine: EngineDep,
    collector: CollectorDep,
    period: Annotated[Literal["1h", "6h", "24h", "7d"], Query(alias="range")] = "1h",
) -> SeriesOut:
    """グラフ用の時系列。期間で粒度が変わる（1h: 生データ / 6h・24h: 5 分 / 7d: 1 時間平均）。"""
    app = holder.monitored.get(app_id)
    svc = next((s for s in app.services if s.id == service_id), None) if app else None
    if svc is None or not isinstance(svc, ProcessService):
        raise HTTPException(status_code=404, detail="service not found")
    data = build_series(engine, app_id, service_id, period)
    grain = RANGES[period][1]
    return SeriesOut(
        **{**data, "resolution_seconds": grain or collector.interval},
        aggregated=grain is not None,
        retention_days=collector.retention_days,
    )
