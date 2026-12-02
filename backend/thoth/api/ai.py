"""AI ログ分析 API（設計: docs/architecture.md「AI ログ分析（#20）」）。

- ``POST /api/ai/analyses``: 検知結果 1 件の分析ジョブを作る（CSRF 必須）。
- ``GET /api/ai/analyses``: ジョブ一覧（新しい順）と集計。
- ``GET /api/ai/analyses/{id}``: 1 件。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from thoth.ai.analyzer import AiAnalyzer
from thoth.api.csrf import require_same_origin
from thoth.api.deps import SessionDep, get_ai_analyzer, get_registry_holder
from thoth.apps.registry import RegistryHolder
from thoth.db.models import AiAnalysis, ErrorEvent

router = APIRouter(prefix="/api/ai", tags=["ai"])

AnalyzerDep = Annotated[AiAnalyzer, Depends(get_ai_analyzer)]
HolderDep = Annotated[RegistryHolder, Depends(get_registry_holder)]
Status = Literal["pending", "running", "succeeded", "failed"]
ACTIVE = ("pending", "running")


class CauseOut(BaseModel):
    text: str
    confidence: Literal["high", "medium", "low"]
    evidence: str


class FindingOut(BaseModel):
    kind: str
    excerpt: str
    count: int


class AnalysisOut(BaseModel):
    id: int
    event_id: int
    app_id: str
    app_name: str
    service_id: str
    service_name: str
    rule_name: str
    severity: str
    file_name: str
    line: str
    status: Status
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    summary: str | None
    causes: list[CauseOut]
    suggestions: list[str]
    sensitive: list[FindingOut]
    failure_kind: str | None
    failure_message: str | None


class AnalysisSummaryOut(BaseModel):
    total: int
    active: int
    failed: int
    sensitive: int  # 機密情報が検出された成功ジョブの数


class AnalysisListOut(BaseModel):
    analyses: list[AnalysisOut]
    total: int
    summary: AnalysisSummaryOut
    slack_enabled: bool


class CreateIn(BaseModel):
    event_id: int


def _load(raw: str | None) -> list:
    if not raw:
        return []
    try:
        v = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return v if isinstance(v, list) else []


def _out(a: AiAnalysis, holder: RegistryHolder) -> AnalysisOut:
    app = holder.registry.get(a.app_id)
    svc = next((s for s in app.services if s.id == a.service_id), None) if app else None
    return AnalysisOut(
        id=a.id,
        event_id=a.event_id,
        app_id=a.app_id,
        app_name=app.name if app else a.app_id,
        service_id=a.service_id,
        service_name=(svc.name or svc.id) if svc else a.service_id,
        rule_name=a.rule_name,
        severity=a.severity,
        file_name=a.file_name,
        line=a.line,
        status=a.status,  # type: ignore[arg-type]
        created_at=a.created_at,
        started_at=a.started_at,
        finished_at=a.finished_at,
        summary=a.summary,
        causes=_load(a.causes),
        suggestions=_load(a.suggestions),
        sensitive=_load(a.sensitive),
        failure_kind=a.failure_kind,
        failure_message=a.failure_message,
    )


@router.get("/analyses")
def list_analyses(
    session: SessionDep,
    holder: HolderDep,
    analyzer: AnalyzerDep,
    status: Status | None = None,
    sensitive_only: bool = False,
    event_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> AnalysisListOut:
    conds = []
    if status is not None:
        conds.append(AiAnalysis.status == status)
    if event_id is not None:
        conds.append(AiAnalysis.event_id == event_id)
    if sensitive_only:
        conds += [AiAnalysis.status == "succeeded", AiAnalysis.sensitive.not_in(("", "[]"))]
    rows = session.scalars(
        select(AiAnalysis)
        .where(*conds)
        .order_by(AiAnalysis.created_at.desc(), AiAnalysis.id.desc())
        .limit(limit)
    ).all()
    total = session.scalar(select(func.count()).select_from(AiAnalysis).where(*conds)) or 0
    counts = dict(
        session.execute(select(AiAnalysis.status, func.count()).group_by(AiAnalysis.status)).all()
    )
    sens = (
        session.scalar(
            select(func.count())
            .select_from(AiAnalysis)
            .where(AiAnalysis.status == "succeeded", AiAnalysis.sensitive.not_in(("", "[]")))
        )
        or 0
    )
    return AnalysisListOut(
        analyses=[_out(r, holder) for r in rows],
        total=total,
        summary=AnalysisSummaryOut(
            total=sum(counts.values()),
            active=sum(counts.get(s, 0) for s in ACTIVE),
            failed=counts.get("failed", 0),
            sensitive=sens,
        ),
        slack_enabled=analyzer.slack_enabled,
    )


@router.get("/analyses/{analysis_id}")
def get_analysis(analysis_id: int, session: SessionDep, holder: HolderDep) -> AnalysisOut:
    a = session.get(AiAnalysis, analysis_id)
    if a is None:
        raise HTTPException(status_code=404, detail="analysis not found")
    return _out(a, holder)


@router.post("/analyses", status_code=202, dependencies=[Depends(require_same_origin)])
def create_analysis(
    body: CreateIn, session: SessionDep, holder: HolderDep, analyzer: AnalyzerDep
) -> AnalysisOut:
    event = session.get(ErrorEvent, body.event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    active = session.scalar(
        select(AiAnalysis.id).where(AiAnalysis.event_id == event.id, AiAnalysis.status.in_(ACTIVE))
    )
    if active is not None:
        raise HTTPException(status_code=409, detail="analysis already in progress")
    job_id = analyzer.submit(event)
    session.expire_all()
    a = session.get(AiAnalysis, job_id)
    assert a is not None
    return _out(a, holder)
