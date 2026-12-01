"""CPU・メモリ（#18）の現在値・履歴 API（設計: docs/architecture.md「CPU・メモリ収集（#18）」）。"""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from thoth.api.deps import (
    get_engine,
    get_process_manager,
    get_registry_holder,
    get_resource_collector,
)
from thoth.apps.registry import RegistryHolder
from thoth.apps.schema import ProcessService
from thoth.db.models import ResourceSample
from thoth.process.manager import ProcessError, ProcessManager
from thoth.resources.collector import ResourceCollector

router = APIRouter(prefix="/api/resources", tags=["resources"])

HolderDep = Annotated[RegistryHolder, Depends(get_registry_holder)]
ManagerDep = Annotated[ProcessManager, Depends(get_process_manager)]
EngineDep = Annotated[Engine, Depends(get_engine)]
CollectorDep = Annotated[ResourceCollector, Depends(get_resource_collector)]


class CollectorOut(BaseModel):
    interval: int
    retention_days: int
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


def _latest(engine: Engine, app_id: str, service_id: str) -> ResourceSample | None:
    with Session(engine) as s:
        return s.scalars(
            select(ResourceSample)
            .where(ResourceSample.app_id == app_id, ResourceSample.service_id == service_id)
            .order_by(ResourceSample.sampled_at.desc(), ResourceSample.id.desc())
            .limit(1)
        ).first()


@router.get("")
def current(
    holder: HolderDep, mgr: ManagerDep, engine: EngineDep, collector: CollectorDep
) -> ResourcesOut:
    """process サービスごとの最新の収集値。今の PID と違う・古すぎる値は出さない（pending）。"""
    now = datetime.now(UTC)
    stale = timedelta(seconds=max(collector.interval * 3, 60))
    out: list[ServiceResourceOut] = []
    for app in holder.registry.apps:
        for svc in app.services:
            if not isinstance(svc, ProcessService):
                continue
            try:
                st = mgr.status(app, svc)
            except ProcessError:
                continue
            names = {
                "app_id": app.id,
                "app_name": app.name,
                "service_id": svc.id,
                "service_name": svc.name or svc.id,
            }
            if not st.running:
                out.append(ServiceResourceOut(**names, state="stopped"))
                continue
            row = _latest(engine, app.id, svc.id)
            if row is None or row.pid != st.pid or now - row.sampled_at > stale:
                state = "unavailable" if (app.id, svc.id) in collector.unreadable else "pending"
                out.append(ServiceResourceOut(**names, state=state, pid=st.pid))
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
    app = holder.registry.get(app_id)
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
