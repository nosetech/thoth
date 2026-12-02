import json
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from thoth.ai import sensitive
from thoth.ai.analyzer import AiAnalyzer, parse_result, read_context
from thoth.ai.provider import (
    BAD_OUTPUT,
    TIMEOUT,
    USAGE_LIMIT,
    AIProviderError,
    ClaudeCodeProvider,
)
from thoth.apps.loader import AppRegistry
from thoth.apps.schema import App
from thoth.config import AiConfig, ConfigError, parse_config
from thoth.db.migrate import upgrade_db
from thoth.db.models import AiAnalysis, ErrorEvent
from thoth.db.session import create_db_engine

GOOD = json.dumps(
    {
        "summary": "DB 接続に失敗しています。",
        "causes": [{"text": "DB が停止", "confidence": "high", "evidence": "refused"}],
        "suggestions": ["DB を起動する"],
        "sensitive": [],
    }
)


@pytest.fixture
def engine(tmp_path):
    eng = create_db_engine(tmp_path / "t.db")
    upgrade_db(eng)
    yield eng
    eng.dispose()


class Holder:
    def __init__(self, app):
        self.registry = AppRegistry((app,))


def make_app(tmp_path):
    svc = {"id": "svc", "kind": "process", "start": ["true"], "log_paths": ["app.log"]}
    return App.model_validate({"id": "x", "name": "X", "workdir": str(tmp_path), "services": [svc]})


class Fake:
    def __init__(self, result=GOOD, error=None):
        self.result, self.error, self.prompts = result, error, []

    def complete(self, prompt):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.result


def add_event(engine, tmp_path, lines, idx):
    log = tmp_path / "app.log"
    log.write_text("".join(ln + "\n" for ln in lines))
    off = sum(len(ln.encode()) + 1 for ln in lines[:idx])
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
            offset=off,
            line=lines[idx],
            detected_at=datetime.now(UTC),
        )
        s.add(ev)
        s.commit()
        s.refresh(ev)
        s.expunge(ev)
        return ev


def test_read_context_marks_event_line(tmp_path):
    lines = [f"line {i}" for i in range(10)]
    (tmp_path / "a.log").write_text("\n".join(lines) + "\n")
    off = sum(len(x) + 1 for x in lines[:5])
    ctx, at = read_context(tmp_path / "a.log", off, 4)
    assert len(ctx) == 4
    assert ctx[at] == "line 5"


def test_succeeded_job_and_prompt(engine, tmp_path):
    ev = add_event(engine, tmp_path, ["a", "b", "ERROR boom", "c"], 2)
    fake = Fake()
    an = AiAnalyzer(engine, Holder(make_app(tmp_path)), fake, AiConfig())
    jid = an.submit(ev)
    an.run_job(jid)
    with Session(engine) as s:
        job = s.get(AiAnalysis, jid)
        assert job.status == "succeeded"
        assert job.summary == "DB 接続に失敗しています。"
        assert json.loads(job.sensitive) == []
    assert ">>> ERROR boom" in fake.prompts[0]


def test_sensitive_detected_and_notified(engine, tmp_path):
    ev = add_event(engine, tmp_path, ["ok", "ERROR api_key=sk-abcdefghijklmnop1234", "x"], 1)
    sent = []
    an = AiAnalyzer(
        engine,
        Holder(make_app(tmp_path)),
        Fake(),
        AiConfig(),
        "https://hooks.slack.com/services/T/B/X",
        lambda u, t: sent.append(t) or True,
    )
    jid = an.submit(ev)
    an.run_job(jid)
    with Session(engine) as s:
        found = json.loads(s.get(AiAnalysis, jid).sensitive)
    assert found and "abcdefghijklmnop1234" not in json.dumps(found)
    assert len(sent) == 1 and "abcdefghijklmnop1234" not in sent[0]


@pytest.mark.parametrize(
    ("err", "kind"),
    [
        (AIProviderError(USAGE_LIMIT, "limit"), USAGE_LIMIT),
        (AIProviderError(TIMEOUT, "t"), TIMEOUT),
    ],
)
def test_failed_job_keeps_reason(engine, tmp_path, err, kind):
    ev = add_event(engine, tmp_path, ["ERROR x"], 0)
    an = AiAnalyzer(engine, Holder(make_app(tmp_path)), Fake(error=err), AiConfig())
    jid = an.submit(ev)
    an.run_job(jid)
    with Session(engine) as s:
        job = s.get(AiAnalysis, jid)
        assert (job.status, job.failure_kind) == ("failed", kind)
        assert job.failure_message


def test_bad_output_is_failed(engine, tmp_path):
    ev = add_event(engine, tmp_path, ["ERROR x"], 0)
    an = AiAnalyzer(engine, Holder(make_app(tmp_path)), Fake(result="not json"), AiConfig())
    jid = an.submit(ev)
    an.run_job(jid)
    with Session(engine) as s:
        assert s.get(AiAnalysis, jid).failure_kind == BAD_OUTPUT


def test_leftover_jobs_interrupted_on_start(engine, tmp_path):
    ev = add_event(engine, tmp_path, ["ERROR x"], 0)
    an = AiAnalyzer(engine, Holder(make_app(tmp_path)), Fake(), AiConfig())
    jid = an.create_job(ev)
    an._interrupt_leftovers()
    with Session(engine) as s:
        assert s.get(AiAnalysis, jid).failure_kind == "interrupted"


def test_parse_result_redacts_and_validates():
    r = parse_result("```json\n" + GOOD + "\n```")
    assert r["causes"][0]["confidence"] == "high"
    with pytest.raises(ValueError):
        parse_result('{"summary": ""}')


def test_sensitive_scan_masks():
    f = sensitive.scan(["password=hunter2hunter2", "plain line", "Bearer abcdefghijklmnopqrstu"])
    kinds = {x.kind for x in f}
    assert {"password", "token"} <= kinds
    assert "hunter2hunter2" not in json.dumps([x.to_dict() for x in f])


def test_provider_not_found(tmp_path):
    with pytest.raises(AIProviderError) as e:
        ClaudeCodeProvider("definitely-not-a-command-xyz").complete("hi")
    assert e.value.kind == "not_found"


def test_provider_runs_command_and_detects_limit(tmp_path):
    ok = tmp_path / "ok.sh"
    ok.write_text('#!/bin/sh\ncat >/dev/null\necho \'{"result": "hello", "is_error": false}\'\n')
    ok.chmod(0o755)
    assert ClaudeCodeProvider(str(ok)).complete("x") == "hello"
    ng = tmp_path / "ng.sh"
    ng.write_text("#!/bin/sh\ncat >/dev/null\necho 'Claude usage limit reached' >&2\nexit 1\n")
    ng.chmod(0o755)
    with pytest.raises(AIProviderError) as e:
        ClaudeCodeProvider(str(ng)).complete("x")
    assert e.value.kind == USAGE_LIMIT


def test_config_ai():
    assert parse_config({"ai": {"timeout": 10}}).ai.timeout == 10
    with pytest.raises(ConfigError):
        parse_config({"ai": {"timeout": 0}})
    with pytest.raises(ConfigError):
        parse_config({"ai": {"bogus": 1}})


def test_api(engine, tmp_path, monkeypatch):
    from thoth.api import ai as ai_api
    from thoth.api.deps import get_ai_analyzer, get_config, get_registry_holder, get_session
    from thoth.main import app

    ev = add_event(engine, tmp_path, ["ERROR x"], 0)
    an = AiAnalyzer(engine, Holder(make_app(tmp_path)), Fake(), AiConfig())

    def sess():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = sess
    app.dependency_overrides[get_ai_analyzer] = lambda: an
    app.dependency_overrides[get_registry_holder] = lambda: Holder(make_app(tmp_path))
    port = get_config().frontend.port
    h = {"Origin": f"http://127.0.0.1:{port}", "X-Thoth-Request": "1"}
    try:
        c = TestClient(app)
        assert c.post("/api/ai/analyses", json={"event_id": ev.id}).status_code == 403
        r = c.post("/api/ai/analyses", json={"event_id": ev.id}, headers=h)
        assert r.status_code == 202 and r.json()["status"] == "pending"
        assert c.post("/api/ai/analyses", json={"event_id": ev.id}, headers=h).status_code == 409
        assert c.post("/api/ai/analyses", json={"event_id": 999}, headers=h).status_code == 404
        an.run_job(r.json()["id"])
        j = c.get("/api/ai/analyses").json()
        assert j["analyses"][0]["status"] == "succeeded" and j["summary"]["total"] == 1
        assert c.get(f"/api/ai/analyses/{r.json()['id']}").json()["summary"]
        assert c.get("/api/ai/analyses/999").status_code == 404
        assert ai_api.router
    finally:
        app.dependency_overrides.clear()
