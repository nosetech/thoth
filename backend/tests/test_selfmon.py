"""thoth 自身の監視（#72）。"""

import os
from pathlib import Path

import pytest
import yaml

from thoth.apps.loader import AppsConfigError
from thoth.apps.registry import RegistryHolder
from thoth.config import Config, ConfigError, SelfMonitorConfig, parse_config
from thoth.errors.detector import compile_rules, first_match
from thoth.selfmon.builtin import (
    BUILTIN_APP_ID,
    build_builtin_app,
    builtin_pid,
    frontend_pid,
)


def _cfg(tmp_path: Path, **kw) -> Config:
    return parse_config({"log": {"dir": str(tmp_path)}, **kw})


def test_builtin_app_is_built_from_config(tmp_path):
    app = build_builtin_app(_cfg(tmp_path))
    assert app is not None
    assert app.id == BUILTIN_APP_ID
    assert [s.id for s in app.services] == ["backend", "frontend"]
    assert [s.log_paths for s in app.services] == [["backend.log"], ["frontend.log"]]
    assert app.workdir == str(tmp_path)
    assert app.repository == "nosetech/thoth"


def test_disabled_builds_nothing(tmp_path):
    assert build_builtin_app(_cfg(tmp_path, self_monitor={"enabled": False})) is None


def test_self_monitor_config_validation():
    assert parse_config({}).self_monitor == SelfMonitorConfig(enabled=True)
    with pytest.raises(ConfigError):
        parse_config({"self_monitor": {"nope": 1}})
    with pytest.raises(ConfigError):
        parse_config({"self_monitor": {"enabled": "yes"}})


def test_holder_separates_monitored_and_control(tmp_path):
    apps = tmp_path / "apps.yaml"
    apps.write_text("apps: []\n")
    builtin = build_builtin_app(_cfg(tmp_path))
    holder = RegistryHolder(apps, builtin=builtin)
    assert [a.id for a in holder.monitored.apps] == ["thoth"]
    assert holder.registry.apps == ()
    holder.reload()  # 再読み込みしても 1 件だけ
    assert [a.id for a in holder.monitored.apps] == ["thoth"]
    assert holder.registry.get("thoth") is None


def test_reserved_id_is_rejected(tmp_path):
    apps = tmp_path / "apps.yaml"
    apps.write_text(
        yaml.safe_dump(
            {
                "apps": [
                    {
                        "id": "thoth",
                        "name": "x",
                        "workdir": str(tmp_path),
                        "services": [{"id": "web", "kind": "process", "start": ["true"]}],
                    }
                ]
            }
        )
    )
    with pytest.raises(AppsConfigError, match="予約"):
        RegistryHolder(apps)


def test_backend_pid_is_own_pid(tmp_path):
    assert builtin_pid(_cfg(tmp_path), "backend") == os.getpid()
    assert builtin_pid(_cfg(tmp_path), "other") is None


def test_frontend_pid_from_pid_file(tmp_path):
    cfg = _cfg(tmp_path, instance="t")
    (tmp_path / "thoth.t.frontend.pid").write_text(f"{os.getpid()}\n")
    assert frontend_pid(cfg, run=lambda _t: (1, "")) == os.getpid()


def test_frontend_pid_ignores_stale_pid_file_and_uses_launchd(tmp_path):
    cfg = _cfg(tmp_path, instance="t")
    (tmp_path / "thoth.t.frontend.pid").write_text("999999\n")
    seen = []

    def run(target):
        seen.append(target)
        return 0, "x = {\n\tpid = 4321\n}\n"

    assert frontend_pid(cfg, run=run) == 4321
    assert seen[0].endswith("/com.nosetech.thoth.t.frontend")


def test_frontend_pid_unavailable(tmp_path):
    assert frontend_pid(_cfg(tmp_path), run=lambda _t: (113, "")) is None
    assert frontend_pid(_cfg(tmp_path), run=lambda _t: (0, "state = not running")) is None


def test_notify_errors_are_not_detected_but_others_are(tmp_path):
    app = build_builtin_app(_cfg(tmp_path))
    rules = compile_rules(app)
    loop = "2026-12-07 10:00:00 ERROR thoth.notify.notifier: Slack 通知のループで想定外のエラー"
    other = "2026-12-07 10:00:00 ERROR thoth.health.monitor: ヘルスチェックのループで想定外のエラー"
    assert first_match(rules, loop, "error") is None
    assert first_match(rules, other, "error") is not None


def test_collector_and_api_for_builtin_app(tmp_path):
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from test_process import engine as _engine  # noqa: F401

    from thoth.api.deps import get_engine, get_registry_holder, get_resource_collector
    from thoth.apps.loader import AppRegistry
    from thoth.db.migrate import upgrade_db
    from thoth.db.models import ResourceSample
    from thoth.db.session import create_db_engine
    from thoth.main import app as fastapi_app
    from thoth.process.manager import ProcessManager
    from thoth.resources.collector import ResourceCollector

    engine = create_db_engine(tmp_path / "t.db")
    upgrade_db(engine)
    builtin = build_builtin_app(_cfg(tmp_path))

    class Holder:
        registry = AppRegistry(())
        monitored = AppRegistry((builtin,))

    mgr = ProcessManager(engine, tmp_path / "logs")
    collector = ResourceCollector(
        engine,
        Holder,
        mgr,
        interval=5,
        retention_days=7,
        builtin_pid=lambda sid: os.getpid() if sid == "backend" else None,
    )
    run = collector.collect()
    assert run.services == 1  # frontend の PID が無くても収集は止まらない
    assert collector.unreadable == {("thoth", "frontend")}
    with Session(engine) as s:
        rows = s.scalars(select(ResourceSample)).all()
    assert [(r.app_id, r.service_id, r.pid) for r in rows] == [("thoth", "backend", os.getpid())]

    fastapi_app.dependency_overrides[get_engine] = lambda: engine
    fastapi_app.dependency_overrides[get_registry_holder] = lambda: Holder
    fastapi_app.dependency_overrides[get_resource_collector] = lambda: collector
    try:
        c = TestClient(fastapi_app)
        by = {s["service_id"]: s for s in c.get("/api/resources").json()["services"]}
        assert by["backend"]["state"] == "ok" and by["backend"]["app_name"] == "THOTH"
        assert by["frontend"]["state"] == "unavailable"
        h = {"Origin": "http://127.0.0.1:3900", "X-Thoth-Request": "1"}
        assert c.get("/api/apps").json() == []  # 制御系には出ない
        assert c.post("/api/apps/thoth/stop", headers=h).status_code == 404
    finally:
        fastapi_app.dependency_overrides.clear()
