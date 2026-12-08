"""AI ログ分析 API（設計: docs/architecture.md「AI ログ分析（#20）」）。

- ``POST /api/ai/analyses``: 検知結果 1 件の分析ジョブを作る（CSRF 必須）。
- ``GET /api/ai/analyses``: ジョブ一覧（新しい順）と集計。
- ``GET /api/ai/analyses/{id}``: 1 件。
- ``POST /api/ai/analyses/{id}/ack-sensitive``: 機密情報の検出を確認済みにする（CSRF 必須。#83）。
- ``GET /api/ai/analyses/{id}/issue-draft``: 改善 issue の下書き（#71）。
- ``POST /api/ai/analyses/{id}/issue``: 改善 issue を作成する（CSRF 必須。#71）。
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, StringConstraints
from sqlalchemy import func, select, update

from thoth.ai import issue as issue_mod
from thoth.ai.analyzer import AiAnalyzer
from thoth.ai.issue import IssueCreator, IssueCreatorError
from thoth.api.csrf import require_same_origin
from thoth.api.deps import (
    SessionDep,
    get_ai_analyzer,
    get_config,
    get_issue_creator,
    get_registry_holder,
)
from thoth.apps.registry import RegistryHolder
from thoth.apps.schema import App
from thoth.config import Config
from thoth.db.models import AiAnalysis, ErrorEvent

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ai", tags=["ai"])

AnalyzerDep = Annotated[AiAnalyzer, Depends(get_ai_analyzer)]
HolderDep = Annotated[RegistryHolder, Depends(get_registry_holder)]
CreatorDep = Annotated[IssueCreator, Depends(get_issue_creator)]
ConfigDep = Annotated[Config, Depends(get_config)]
Status = Literal["pending", "running", "succeeded", "failed"]
ACTIVE = ("pending", "running")
# 機密情報が検出された成功ジョブ
HAS_SENSITIVE = (AiAnalysis.status == "succeeded", AiAnalysis.sensitive.not_in(("", "[]")))
UNACKED_SENSITIVE = (*HAS_SENSITIVE, AiAnalysis.sensitive_acknowledged_at.is_(None))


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
    sensitive_acknowledged_at: datetime | None
    failure_kind: str | None
    failure_message: str | None
    repository: str | None  # アプリ定義の repository（改善 issue の宛先 #71）
    issue_url: str | None
    issue_number: int | None
    issue_created_at: datetime | None


class AnalysisSummaryOut(BaseModel):
    total: int
    active: int
    failed: int
    sensitive: int  # 機密情報が検出され、未確認の成功ジョブの数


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
    app = holder.monitored.get(a.app_id)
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
        sensitive_acknowledged_at=a.sensitive_acknowledged_at,
        failure_kind=a.failure_kind,
        failure_message=a.failure_message,
        repository=app.repository if app else None,
        issue_url=a.issue_url,
        issue_number=a.issue_number,
        issue_created_at=a.issue_created_at,
    )


@router.get("/analyses")
def list_analyses(
    session: SessionDep,
    holder: HolderDep,
    analyzer: AnalyzerDep,
    status: Status | None = None,
    sensitive_only: bool = False,
    sensitive_unacked_only: bool = False,
    event_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> AnalysisListOut:
    conds = []
    if status is not None:
        conds.append(AiAnalysis.status == status)
    if event_id is not None:
        conds.append(AiAnalysis.event_id == event_id)
    if sensitive_only:
        conds += HAS_SENSITIVE
    if sensitive_unacked_only:
        conds += UNACKED_SENSITIVE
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
        session.scalar(select(func.count()).select_from(AiAnalysis).where(*UNACKED_SENSITIVE)) or 0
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
    return _out(_get(session, analysis_id), holder)


@router.post("/analyses", status_code=202, dependencies=[Depends(require_same_origin)])
def create_analysis(
    body: CreateIn, session: SessionDep, holder: HolderDep, analyzer: AnalyzerDep
) -> AnalysisOut:
    event = session.get(ErrorEvent, body.event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="event not found")
    job_id = analyzer.submit(event)
    if job_id is None:
        raise HTTPException(status_code=409, detail="analysis already in progress")
    session.expire_all()
    a = session.get(AiAnalysis, job_id)
    assert a is not None
    return _out(a, holder)


# ---- 機密情報の検出の確認（#83） ----


@router.post("/analyses/{analysis_id}/ack-sensitive", dependencies=[Depends(require_same_origin)])
def ack_sensitive(analysis_id: int, session: SessionDep, holder: HolderDep) -> AnalysisOut:
    """機密情報の検出を確認済みにする。

    同じ検知の、この分析以前の未確認の検出もまとめて確認済みにする（再分析前の警告を残さない）。
    確認済みのものは最初の日時を保つ。
    """
    a = _get(session, analysis_id)
    if a.status != "succeeded" or not _load(a.sensitive):
        raise HTTPException(status_code=422, detail="analysis has no sensitive findings")
    # 検知結果が保持期間で消えると id が再利用されうるので、分析に残る検知の内容も一致させる
    same_event = [
        AiAnalysis.event_id == a.event_id,
        AiAnalysis.app_id == a.app_id,
        AiAnalysis.service_id == a.service_id,
        AiAnalysis.rule_name == a.rule_name,
        AiAnalysis.file_name == a.file_name,
        AiAnalysis.line == a.line,
    ]
    event = session.get(ErrorEvent, a.event_id)
    if event is not None and event.detected_at <= a.created_at:
        # この検知より前に作られた分析は、同じ id を使っていた別の検知のもの
        same_event.append(AiAnalysis.created_at >= event.detected_at)
    session.execute(
        update(AiAnalysis)
        .where(*same_event, AiAnalysis.id <= a.id, *UNACKED_SENSITIVE)
        .values(sensitive_acknowledged_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    session.commit()
    session.refresh(a)
    return _out(a, holder)


# ---- 改善 issue の作成（#71） ----

_issue_lock = threading.Lock()  # 同じ分析からの二重作成を防ぐ（gh の実行中も保持する）

_REASON_MESSAGE = {
    issue_mod.NOT_SUCCEEDED: "分析が成功していないため issue を作成できません",
    issue_mod.NO_IMPROVEMENTS: "原因の推定・対処の提案が無いため issue を作成できません",
    issue_mod.NO_REPOSITORY: "このアプリには repository が設定されていません（config/apps.yaml）",
    issue_mod.ALREADY_CREATED: "この分析から issue を作成済みです",
}


class IssueDraftOut(BaseModel):
    repository: str
    title: str
    body: str
    labels: list[str]
    has_sensitive: bool  # 機密情報の検出がある（抜粋を含めず種別と件数だけを記載している）


Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=issue_mod.TITLE_LIMIT)
]
Body = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=issue_mod.BODY_LIMIT)
]


class IssueIn(BaseModel):
    title: Title
    body: Body


class IssueOut(BaseModel):
    issue_url: str
    issue_number: int
    issue_created_at: datetime


def _reject(reason: str, a: AiAnalysis | None = None) -> HTTPException:
    status = 409 if reason == issue_mod.ALREADY_CREATED else 422
    detail: dict[str, object] = {"reason": reason, "message": _REASON_MESSAGE[reason]}
    if a is not None and a.issue_url:
        detail.update(issue_url=a.issue_url, issue_number=a.issue_number)
    return HTTPException(status_code=status, detail=detail)


def _eligible_app(a: AiAnalysis, holder: RegistryHolder) -> App:
    """issue を作成できる分析ならアプリ定義を返す。できなければ理由つきの 409 / 422。"""
    if a.issue_url:
        raise _reject(issue_mod.ALREADY_CREATED, a)
    if a.status != "succeeded":
        raise _reject(issue_mod.NOT_SUCCEEDED)
    if not _load(a.causes) and not _load(a.suggestions):
        raise _reject(issue_mod.NO_IMPROVEMENTS)
    app = holder.monitored.get(a.app_id)
    if app is None or not app.repository:
        raise _reject(issue_mod.NO_REPOSITORY)
    return app


def _get(session, analysis_id: int) -> AiAnalysis:  # noqa: ANN001
    a = session.get(AiAnalysis, analysis_id)
    if a is None:
        raise HTTPException(status_code=404, detail="analysis not found")
    return a


@router.get("/analyses/{analysis_id}/issue-draft")
def get_issue_draft(
    analysis_id: int, session: SessionDep, holder: HolderDep, cfg: ConfigDep
) -> IssueDraftOut:
    a = _get(session, analysis_id)
    app = _eligible_app(a, holder)
    out = _out(a, holder)
    event = session.get(ErrorEvent, a.event_id)
    src = issue_mod.DraftSource(
        app_name=out.app_name,
        service_name=out.service_name,
        rule_name=a.rule_name,
        file_name=a.file_name,
        line=a.line,
        detected_at=event.detected_at if event is not None else None,
        summary=a.summary or "",
        causes=_load(a.causes),
        suggestions=_load(a.suggestions),
        sensitive=_load(a.sensitive),
    )
    title, body = issue_mod.sanitize(issue_mod.build_title(src), issue_mod.build_body(src))
    assert app.repository is not None
    return IssueDraftOut(
        repository=app.repository,
        title=title,
        body=body,
        labels=list(cfg.github.labels),
        has_sensitive=bool(src.sensitive),
    )


@router.post("/analyses/{analysis_id}/issue", dependencies=[Depends(require_same_origin)])
def create_issue(
    analysis_id: int,
    body: IssueIn,
    session: SessionDep,
    holder: HolderDep,
    creator: CreatorDep,
    cfg: ConfigDep,
) -> IssueOut:
    # 同期の def エンドポイント（スレッドプールで実行）なので、gh の実行でイベントループは塞がない
    with _issue_lock:
        session.expire_all()
        a = _get(session, analysis_id)
        app = _eligible_app(a, holder)
        assert app.repository is not None
        title, text = issue_mod.sanitize(body.title, body.body)
        try:
            created = creator.create(app.repository, title, text, cfg.github.labels)
        except IssueCreatorError as e:
            logger.warning("issue の作成に失敗しました（分析 %s）: %s", analysis_id, e.kind)
            raise HTTPException(
                status_code=502, detail={"kind": e.kind, "message": e.message}
            ) from None
        now = datetime.now(UTC)
        res = session.execute(
            update(AiAnalysis)
            .where(AiAnalysis.id == analysis_id, AiAnalysis.issue_url.is_(None))
            .values(issue_url=created.url, issue_number=created.number, issue_created_at=now)
        )
        session.commit()
        if res.rowcount == 0:  # type: ignore[attr-defined]  分析が保持期間で消えた等
            logger.warning("issue は作成したが分析 %s に記録できませんでした", analysis_id)
        return IssueOut(issue_url=created.url, issue_number=created.number, issue_created_at=now)
