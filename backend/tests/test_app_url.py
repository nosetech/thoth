"""Web 画面の URL（#97）: 読み込み時の検証と、status API の展開。"""

import textwrap

import pytest
from fastapi.testclient import TestClient

from thoth.api.deps import get_process_manager, get_registry_holder
from thoth.apps.loader import AppsConfigError, load_apps
from thoth.apps.registry import RegistryHolder
from thoth.db.migrate import upgrade_db
from thoth.db.models import AppState
from thoth.db.session import create_db_engine
from thoth.main import app as fastapi_app
from thoth.process.manager import ProcessManager


def write_apps(tmp_path, url: str | None):
    line = "" if url is None else f"url: '{url}'"
    p = tmp_path / "apps.yaml"
    p.write_text(
        textwrap.dedent(f"""
            apps:
              - id: demo
                name: demo
                workdir: {tmp_path}
                modes:
                  local: {{ env: {{ APP_HOST: "127.0.0.1" }} }}
                  lan: {{ env: {{ APP_HOST: "192.168.1.10" }} }}
                services:
                  - id: web
                    kind: process
                    start: [sleep, "1"]
                    {line}
                  - id: job
                    kind: scheduled
                    launchd_label: com.example.demo
        """)
    )
    return p


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:3700",
        "https://mac.tailnet.ts.net/app?x=1",
        "http://${APP_HOST}:${APP_PORT}/",
    ],
)
def test_valid_url(tmp_path, url):
    svc = load_apps(write_apps(tmp_path, url)).apps[0].services[0]
    assert svc.url == url


def test_url_is_optional(tmp_path):
    assert load_apps(write_apps(tmp_path, None)).apps[0].services[0].url is None


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "ftp://example.com",
        "//example.com",
        "example.com:3000",
        "http://",
        "http://:3000",
        "http://user:pass@example.com",
        "http://user@example.com",
        "http://exa mple.com",
        "http://[::1",
        "http://example.com:abc",
        "http://example.com:99999",
    ],
)
def test_invalid_url(tmp_path, url):
    with pytest.raises(AppsConfigError):
        load_apps(write_apps(tmp_path, url))


def test_url_is_not_allowed_on_scheduled(tmp_path):
    p = write_apps(tmp_path, None)
    p.write_text(p.read_text() + "        url: http://127.0.0.1\n")
    with pytest.raises(AppsConfigError):
        load_apps(p)


@pytest.fixture
def engine(tmp_path):
    e = create_db_engine(tmp_path / "t.db")
    upgrade_db(e)
    yield e
    e.dispose()


def statuses(tmp_path, engine, url, mode=None):
    if mode:
        from sqlalchemy.orm import Session

        with Session(engine) as s:
            s.merge(AppState(app_id="demo", mode=mode))
            s.commit()
    mgr = ProcessManager(engine, tmp_path / "logs")
    holder = RegistryHolder(write_apps(tmp_path, url), required=True)
    fastapi_app.dependency_overrides[get_registry_holder] = lambda: holder
    fastapi_app.dependency_overrides[get_process_manager] = lambda: mgr
    try:
        r = TestClient(fastapi_app).get("/api/apps/demo/status")
    finally:
        fastapi_app.dependency_overrides.clear()
    assert r.status_code == 200
    return {s["service_id"]: s for s in r.json()}


@pytest.mark.parametrize(
    ("mode", "host"), [(None, "127.0.0.1"), ("local", "127.0.0.1"), ("lan", "192.168.1.10")]
)
def test_status_url_follows_mode(tmp_path, engine, mode, host):
    st = statuses(tmp_path, engine, "http://${APP_HOST}:3700", mode)
    assert st["web"]["url"] == f"http://{host}:3700"
    assert st["job"]["url"] is None


@pytest.mark.parametrize(
    "url",
    [None, "http://${UNDEFINED}:3700", "http://${APP_HOST}:${APP_HOST}"],
)
def test_status_url_is_null_when_unresolvable(tmp_path, engine, url):
    st = statuses(tmp_path, engine, url)
    assert st["web"]["url"] is None
    assert st["web"]["state"] == "stopped"


def test_status_url_rejects_userinfo_after_expansion(tmp_path, engine):
    p = write_apps(tmp_path, "http://${APP_HOST}/")
    p.write_text(p.read_text().replace('APP_HOST: "127.0.0.1"', 'APP_HOST: "u:p@example.com"'))
    mgr = ProcessManager(engine, tmp_path / "logs")
    app = load_apps(p).apps[0]
    assert mgr.web_url(app, app.services[0]) is None


def test_status_url_expands_constants_via_env(tmp_path, engine):
    p = write_apps(tmp_path, "http://${APP_HOST}/")
    p.write_text(p.read_text().replace('APP_HOST: "127.0.0.1"', 'APP_HOST: "${MY_HOST}"'))
    mgr = ProcessManager(engine, tmp_path / "logs", constants={"MY_HOST": "mac.example"})
    app = load_apps(p).apps[0]
    assert mgr.web_url(app, app.services[0]) == "http://mac.example/"


def test_fixed_url_is_not_affected_by_broken_env(tmp_path, engine):
    p = write_apps(tmp_path, "http://127.0.0.1:3700")
    p.write_text(p.read_text().replace('APP_HOST: "127.0.0.1"', 'APP_HOST: "${UNDEFINED}"'))
    mgr = ProcessManager(engine, tmp_path / "logs")
    app = load_apps(p).apps[0]
    assert mgr.web_url(app, app.services[0]) == "http://127.0.0.1:3700"
