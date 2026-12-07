"""機密情報の検出の「確認済み」（#83）。"""

import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from thoth.apps.loader import AppRegistry
from thoth.config import parse_config
from thoth.db.migrate import upgrade_db
from thoth.db.models import AiAnalysis, ErrorEvent
from thoth.db.session import create_db_engine

FINDING = [{"kind": "token", "excerpt": "Bearer ab●●●●", "count": 1}]


class Holder:
    registry = monitored = AppRegistry(())


class Analyzer:
    slack_enabled = False


@pytest.fixture
def engine(tmp_path):
    eng = create_db_engine(tmp_path / "t.db")
    upgrade_db(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def api(engine):
    from thoth.api.deps import get_ai_analyzer, get_config, get_registry_holder, get_session
    from thoth.main import app

    cfg = parse_config({})

    def sess():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = sess
    app.dependency_overrides[get_ai_analyzer] = Analyzer
    app.dependency_overrides[get_registry_holder] = Holder
    app.dependency_overrides[get_config] = lambda: cfg
    h = {"Origin": f"http://127.0.0.1:{cfg.frontend.port}", "X-Thoth-Request": "1"}
    try:
        yield TestClient(app), h
    finally:
        app.dependency_overrides.clear()


def add(engine, event_id=1, status="succeeded", sensitive=FINDING, service_id="svc"):
    with Session(engine) as s:
        a = AiAnalysis(
            event_id=event_id,
            app_id="x",
            service_id=service_id,
            rule_name="R",
            severity="error",
            file_name="app.log",
            line="ERROR boom",
            status=status,
            created_at=datetime.now(UTC),
            sensitive=json.dumps(sensitive),
        )
        s.add(a)
        s.commit()
        return a.id


def acked(c) -> dict[int, str | None]:
    rows = c.get("/api/ai/analyses").json()["analyses"]
    return {a["id"]: a["sensitive_acknowledged_at"] for a in rows}


def test_ack_marks_the_analysis_and_updates_summary_and_filters(engine, api):
    c, h = api
    a, other = add(engine, event_id=1), add(engine, event_id=2)
    assert c.get("/api/ai/analyses").json()["summary"]["sensitive"] == 2

    r = c.post(f"/api/ai/analyses/{a}/ack-sensitive", headers=h)
    assert r.status_code == 200
    at = r.json()["sensitive_acknowledged_at"]
    assert at and r.json()["sensitive"] == FINDING  # 検出の記録は残る

    assert c.get("/api/ai/analyses").json()["summary"]["sensitive"] == 1
    unacked = c.get("/api/ai/analyses?sensitive_unacked_only=true").json()
    assert [x["id"] for x in unacked["analyses"]] == [other] and unacked["total"] == 1
    assert c.get("/api/ai/analyses?sensitive_only=true").json()["total"] == 2
    assert c.get(f"/api/ai/analyses/{a}").json()["sensitive_acknowledged_at"] == at

    again = c.post(f"/api/ai/analyses/{a}/ack-sensitive", headers=h)
    assert again.status_code == 200 and again.json()["sensitive_acknowledged_at"] == at


def test_ack_includes_earlier_analyses_of_the_same_event_only(engine, api):
    c, h = api
    old = add(engine)
    clean = add(engine, sensitive=[])
    failed = add(engine, status="failed")
    reused = add(engine, service_id="other")  # 同じ event_id でも別サービスは対象外
    latest = add(engine)
    later = add(engine)
    assert c.post(f"/api/ai/analyses/{latest}/ack-sensitive", headers=h).status_code == 200
    state = acked(c)
    assert state[old] and state[latest]
    assert not any(state[i] for i in (clean, failed, reused, later))
    # 後から実行した再分析の検出は未確認のまま
    assert c.get("/api/ai/analyses").json()["summary"]["sensitive"] == 2


def test_ack_does_not_depend_on_event_acknowledgement(engine, api):
    c, h = api
    now = datetime.now(UTC)
    with Session(engine) as s:
        ev = ErrorEvent(
            app_id="x",
            service_id="svc",
            rule_id="r",
            rule_name="R",
            severity="error",
            level="error",
            source=0,
            file_name="app.log",
            offset=0,
            line="ERROR boom",
            detected_at=now,
        )
        s.add(ev)
        s.commit()
        event_id = ev.id
    a = add(engine, event_id=event_id)
    assert c.post("/api/errors/ack", headers=h, json={"ids": [event_id]}).status_code == 200
    assert acked(c)[a] is None
    assert c.get("/api/ai/analyses").json()["summary"]["sensitive"] == 1


@pytest.mark.parametrize("kw", [{"sensitive": []}, {"status": "failed"}, {"status": "running"}])
def test_ack_rejects_analysis_without_findings(engine, api, kw):
    c, h = api
    a = add(engine, **kw)
    assert c.post(f"/api/ai/analyses/{a}/ack-sensitive", headers=h).status_code == 422
    assert acked(c)[a] is None


def test_ack_requires_analysis_and_same_origin(engine, api):
    c, h = api
    a = add(engine)
    url = f"/api/ai/analyses/{a}/ack-sensitive"
    assert c.post("/api/ai/analyses/999/ack-sensitive", headers=h).status_code == 404
    assert c.post(url).status_code == 403
    assert c.post(url, headers={"Origin": h["Origin"]}).status_code == 403
    assert c.post(url, headers={"X-Thoth-Request": "1"}).status_code == 403
    assert c.post(url, headers={**h, "Origin": "http://evil.example"}).status_code == 403
    assert acked(c)[a] is None
