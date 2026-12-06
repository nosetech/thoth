import json
import os
import stat
import subprocess
import threading
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from thoth.ai import issue as issue_mod
from thoth.ai.issue import (
    AUTH,
    CLI_ERROR,
    NOT_FOUND,
    TIMEOUT,
    CreatedIssue,
    DraftSource,
    GhIssueCreator,
    IssueCreatorError,
)
from thoth.apps.loader import AppRegistry
from thoth.apps.schema import App
from thoth.config import ConfigError, parse_config
from thoth.db.migrate import upgrade_db
from thoth.db.models import AiAnalysis, ErrorEvent
from thoth.db.session import create_db_engine


@pytest.fixture
def engine(tmp_path):
    eng = create_db_engine(tmp_path / "t.db")
    upgrade_db(eng)
    yield eng
    eng.dispose()


class Holder:
    def __init__(self, app):
        self.registry = self.monitored = AppRegistry((app,))


def make_app(tmp_path, repository="acme/web"):
    svc = {"id": "svc", "name": "api", "kind": "process", "start": ["true"]}
    d = {"id": "x", "name": "X", "workdir": str(tmp_path), "services": [svc]}
    if repository:
        d["repository"] = repository
    return App.model_validate(d)


def add_analysis(engine, **kw):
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
        s.flush()
        a = AiAnalysis(
            event_id=ev.id,
            app_id="x",
            service_id="svc",
            rule_name="R",
            severity="error",
            file_name="app.log",
            line=kw.pop("line", "ERROR boom"),
            status=kw.pop("status", "succeeded"),
            created_at=now,
            summary=kw.pop("summary", "DB 接続に失敗しています。DB を確認してください。"),
            causes=json.dumps(
                kw.pop(
                    "causes", [{"text": "DB が停止", "confidence": "high", "evidence": "refused"}]
                )
            ),
            suggestions=json.dumps(kw.pop("suggestions", ["DB を起動する"])),
            sensitive=json.dumps(kw.pop("sensitive", [])),
            **kw,
        )
        s.add(a)
        s.commit()
        return a.id


class FakeCreator:
    def __init__(self, error=None, delay=None):
        self.error, self.delay, self.calls = error, delay, []

    def create(self, repository, title, body, labels):
        if self.delay:
            self.delay.wait(2)
        self.calls.append((repository, title, body, tuple(labels)))
        if self.error:
            raise self.error
        return CreatedIssue(f"https://github.com/{repository}/issues/42", 42)


@pytest.fixture
def api(engine, tmp_path):
    from thoth.api.deps import get_config, get_issue_creator, get_registry_holder, get_session
    from thoth.main import app

    state = {"creator": FakeCreator(), "app": make_app(tmp_path)}
    cfg = parse_config({"github": {"labels": ["thoth"]}})

    def sess():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = sess
    app.dependency_overrides[get_issue_creator] = lambda: state["creator"]
    app.dependency_overrides[get_registry_holder] = lambda: Holder(state["app"])
    app.dependency_overrides[get_config] = lambda: cfg
    h = {"Origin": f"http://127.0.0.1:{cfg.frontend.port}", "X-Thoth-Request": "1"}
    try:
        yield TestClient(app), h, state
    finally:
        app.dependency_overrides.clear()


def test_repository_validation(tmp_path):
    assert make_app(tmp_path, "nosetech/thoth.web_1").repository == "nosetech/thoth.web_1"
    for bad in ("nosetech", "a/b/c", "-x/y", "x/", "https://github.com/a/b", "a/..", "a b/c"):
        with pytest.raises(ValidationError):
            make_app(tmp_path, bad)


def test_config_github():
    d = parse_config({})
    assert (d.github.command, d.github.timeout, d.github.labels) == ("gh", 30, ())
    c = parse_config({"github": {"command": "/opt/gh", "timeout": 5, "labels": ["a", "b"]}})
    assert (c.github.command, c.github.timeout, c.github.labels) == ("/opt/gh", 5, ("a", "b"))
    for bad in ({"bogus": 1}, {"timeout": 0}, {"labels": "a"}, {"labels": [""]}):
        with pytest.raises(ConfigError):
            parse_config({"github": bad})


def _src(**kw):
    d = dict(
        app_name="X",
        service_name="api",
        rule_name="R",
        file_name="app.log",
        line="ERROR boom",
        detected_at=datetime(2026, 12, 1, 3, 4, 5, tzinfo=UTC),
        summary="DB 接続に失敗しています。DB を確認してください。",
        causes=[{"text": "DB が停止", "confidence": "high", "evidence": "refused"}],
        suggestions=["DB を起動する"],
        sensitive=[],
    )
    d.update(kw)
    return DraftSource(**d)


def test_draft_title_and_body():
    src = _src()
    assert issue_mod.build_title(src) == "[thoth] api: DB 接続に失敗しています"
    body = issue_mod.build_body(src)
    for s in ("## 概要", "- サービス: api", "2026-12-01 03:04:05 UTC", "ERROR boom"):
        assert s in body
    assert "1. DB が停止（確度: 高）" in body and "根拠: `refused`" in body
    assert "- [ ] DB を起動する" in body and "検証したうえで" in body
    long = issue_mod.build_title(_src(summary="あ" * 300))
    assert len(long) < 100 and long.endswith("…")


def test_draft_with_sensitive_has_only_kinds_and_counts():
    src = _src(
        line="ERROR token=ab●●●●",
        causes=[{"text": "c", "confidence": "low", "evidence": "token=ab●●●●"}],
        sensitive=[
            {"kind": "token", "excerpt": "token=ab●●●●", "count": 2},
            {"kind": "api_key", "excerpt": "k=sk●●●●", "count": 1},
        ],
    )
    body = issue_mod.build_body(src)
    assert "トークン 2 件" in body and "API キー 1 件" in body
    assert "●●●●" not in body and "ERROR token" not in body and "根拠: " not in body


def test_sanitize_redacts_title_and_body():
    title, body = issue_mod.sanitize(
        "fail\napi_key=ABCDEFGHIJKLMNOP", "password=hunter2hunter2 ghp_" + "a" * 30
    )
    assert "\n" not in title and "ABCDEFGHIJKLMNOP" not in title
    assert "hunter2hunter2" not in body and "a" * 30 not in body


def test_api_draft_and_create(api, engine):
    c, h, state = api
    aid = add_analysis(engine)
    d = c.get(f"/api/ai/analyses/{aid}/issue-draft").json()
    assert d["repository"] == "acme/web" and d["labels"] == ["thoth"]
    assert d["title"].startswith("[thoth] api:") and d["has_sensitive"] is False
    body = {"title": d["title"], "body": d["body"] + "\npassword=hunter2hunter2"}
    assert c.post(f"/api/ai/analyses/{aid}/issue", json=body).status_code == 403
    r = c.post(f"/api/ai/analyses/{aid}/issue", json=body, headers=h)
    assert r.status_code == 200
    assert r.json()["issue_url"] == "https://github.com/acme/web/issues/42"
    repo, _title, sent, labels = state["creator"].calls[0]
    assert repo == "acme/web" and labels == ("thoth",) and "hunter2hunter2" not in sent
    j = c.get(f"/api/ai/analyses/{aid}").json()
    assert j["issue_number"] == 42 and j["repository"] == "acme/web" and j["issue_created_at"]
    # 二重作成は 409（下書きも 409）
    r2 = c.post(f"/api/ai/analyses/{aid}/issue", json=body, headers=h)
    assert r2.status_code == 409 and r2.json()["detail"]["issue_number"] == 42
    assert c.get(f"/api/ai/analyses/{aid}/issue-draft").status_code == 409
    assert len(state["creator"].calls) == 1


def test_api_concurrent_create_is_single(api, engine):
    c, h, state = api
    gate = threading.Event()
    state["creator"] = FakeCreator(delay=gate)
    aid = add_analysis(engine)
    body = {"title": "t", "body": "b"}
    codes = []
    ts = [
        threading.Thread(
            target=lambda: codes.append(
                c.post(f"/api/ai/analyses/{aid}/issue", json=body, headers=h).status_code
            )
        )
        for _ in range(4)
    ]
    [t.start() for t in ts]
    gate.set()
    [t.join() for t in ts]
    assert sorted(codes) == [200, 409, 409, 409] and len(state["creator"].calls) == 1


@pytest.mark.parametrize(
    ("kw", "repo", "code", "reason"),
    [
        ({"status": "failed"}, "acme/web", 422, "not_succeeded"),
        ({"causes": [], "suggestions": []}, "acme/web", 422, "no_improvements"),
        ({}, None, 422, "no_repository"),
    ],
)
def test_api_not_eligible(api, engine, tmp_path, kw, repo, code, reason):
    c, h, state = api
    state["app"] = make_app(tmp_path, repo)
    aid = add_analysis(engine, **kw)
    r = c.get(f"/api/ai/analyses/{aid}/issue-draft")
    assert r.status_code == code and r.json()["detail"]["reason"] == reason
    r = c.post(f"/api/ai/analyses/{aid}/issue", json={"title": "t", "body": "b"}, headers=h)
    assert r.status_code == code and not state["creator"].calls


def test_api_not_found_and_validation(api, engine):
    c, h, _ = api
    assert c.get("/api/ai/analyses/999/issue-draft").status_code == 404
    r = c.post("/api/ai/analyses/999/issue", json={"title": "t", "body": "b"}, headers=h)
    assert r.status_code == 404
    aid = add_analysis(engine)
    r = c.post(f"/api/ai/analyses/{aid}/issue", json={"title": " ", "body": "b"}, headers=h)
    assert r.status_code == 422


@pytest.mark.parametrize("kind", [NOT_FOUND, AUTH, TIMEOUT, CLI_ERROR])
def test_api_creator_failure_is_502_with_kind(api, engine, kind):
    c, h, state = api
    state["creator"] = FakeCreator(IssueCreatorError(kind, "boom token=abcdefghijklmnop"))
    aid = add_analysis(engine)
    r = c.post(f"/api/ai/analyses/{aid}/issue", json={"title": "t", "body": "b"}, headers=h)
    assert r.status_code == 502
    assert r.json()["detail"]["kind"] == kind
    assert "abcdefghijklmnop" not in r.text
    assert c.get(f"/api/ai/analyses/{aid}").json()["issue_url"] is None


def _fake_gh(tmp_path, script):
    p = tmp_path / "gh"
    p.write_text("#!/bin/sh\n" + script)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def test_gh_creator_argv_stdin_and_url(tmp_path, monkeypatch):
    monkeypatch.setenv("THOTH_SLACK_WEBHOOK_URL", "https://hooks.example/secret")
    out = tmp_path / "out"
    gh = _fake_gh(
        tmp_path,
        f'printf "%s\\n" "$@" > {out}.argv\ncat > {out}.body\nenv > {out}.env\n'
        'echo "https://github.com/acme/web/issues/7"\n',
    )
    res = GhIssueCreator(gh, 5).create("acme/web", "-T $(x)", "B\n`y`", ["a", "b c"])
    assert res == CreatedIssue("https://github.com/acme/web/issues/7", 7)
    argv = (tmp_path / "out.argv").read_text().splitlines()
    assert argv == [
        "issue",
        "create",
        "--repo=acme/web",
        "--title=-T $(x)",
        "--label=a",
        "--label=b c",
        "--body-file=-",
    ]
    assert (tmp_path / "out.body").read_text() == "B\n`y`"
    env = (tmp_path / "out.env").read_text()
    assert "THOTH_SLACK_WEBHOOK_URL" not in env and "GH_PROMPT_DISABLED=1" in env


@pytest.mark.parametrize(
    ("script", "kind"),
    [
        ('echo "To get started with GitHub CLI, please run:  gh auth login" >&2; exit 4', AUTH),
        ('echo "HTTP 403: Resource not accessible by integration" >&2; exit 1', AUTH),
        ('echo "could not add label: x not found" >&2; exit 1', CLI_ERROR),
        ('echo "ok but no url"', CLI_ERROR),
    ],
)
def test_gh_creator_failures(tmp_path, script, kind):
    with pytest.raises(IssueCreatorError) as e:
        GhIssueCreator(_fake_gh(tmp_path, script), 5).create("a/b", "t", "b", [])
    assert e.value.kind == kind


def test_gh_creator_not_found_and_timeout(tmp_path, monkeypatch):
    with pytest.raises(IssueCreatorError) as e:
        GhIssueCreator(str(tmp_path / "nope"), 5).create("a/b", "t", "b", [])
    assert e.value.kind == NOT_FOUND

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("gh", 1)

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(IssueCreatorError) as e:
        GhIssueCreator(_fake_gh(tmp_path, "exit 0"), 1).create("a/b", "t", "b", [])
    assert e.value.kind == TIMEOUT


def test_gh_creator_message_is_redacted(tmp_path):
    script = 'echo "failed: token=abcdefghijklmnopqrst" >&2; exit 1'
    with pytest.raises(IssueCreatorError) as e:
        GhIssueCreator(_fake_gh(tmp_path, script), 5).create("a/b", "t", "b", [])
    assert "abcdefghijklmnopqrst" not in e.value.message
    assert os.path.basename(_fake_gh(tmp_path, "")) == "gh"


def test_apps_api_includes_repository(api):
    c, _, _ = api
    assert c.get("/api/apps").json()[0]["repository"] == "acme/web"
