import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from test_process import CSRF, engine, make_apps, mgr  # noqa: F401

from thoth.api.deps import get_process_manager, get_registry_holder, get_session
from thoth.apps.registry import RegistryHolder
from thoth.db.models import AppState
from thoth.main import app as fastapi_app
from thoth.process.env import ProcessConfigError, build_env

MODES = (
    "modes: {local: {}, lan: {env: {LAN_IP: '${LAN_IP}'}},"
    " vpn: {env: {TAILSCALE_IP: '${TAILSCALE_IP}'}}}"
)


@pytest.fixture
def api(tmp_path, mgr, engine, monkeypatch):  # noqa: F811
    monkeypatch.setenv("LAN_IP", "192.168.0.5")
    monkeypatch.delenv("TAILSCALE_IP", raising=False)
    make_apps(
        tmp_path,
        "- {id: web, kind: process, start: [sleep, '60'], stop_timeout: 3}\n",
        extra=MODES,
    )
    holder = RegistryHolder(tmp_path / "apps.yaml")
    fastapi_app.dependency_overrides[get_registry_holder] = lambda: holder
    fastapi_app.dependency_overrides[get_process_manager] = lambda: mgr

    def _session():
        with Session(engine) as s:
            yield s

    fastapi_app.dependency_overrides[get_session] = _session
    yield TestClient(fastapi_app)
    fastapi_app.dependency_overrides.clear()


def test_get_mode_defaults_to_local_with_availability(api):
    body = api.get("/api/apps/demo/mode").json()
    assert body["mode"] == "local"
    opts = {o["name"]: o for o in body["modes"]}
    assert opts["local"]["available"] and opts["lan"]["available"]
    assert not opts["vpn"]["available"] and "TAILSCALE_IP" in opts["vpn"]["reason"]
    assert api.get("/api/apps/none/mode").status_code == 404


def test_set_mode_persists_and_rejects_invalid(api, engine):  # noqa: F811
    r = api.put("/api/apps/demo/mode", json={"mode": "lan"}, headers=CSRF)
    assert r.status_code == 200 and r.json()["mode"] == "lan"
    with Session(engine) as s:
        assert s.get(AppState, "demo").mode == "lan"
    assert api.get("/api/apps/demo/mode").json()["mode"] == "lan"
    # IP 未設定のモードは選択不可
    assert api.put("/api/apps/demo/mode", json={"mode": "vpn"}, headers=CSRF).status_code == 422
    # 不明なモード
    assert api.put("/api/apps/demo/mode", json={"mode": "x"}, headers=CSRF).status_code == 422
    assert api.get("/api/apps/demo/mode").json()["mode"] == "lan"


def test_set_mode_requires_csrf(api):
    assert api.put("/api/apps/demo/mode", json={"mode": "lan"}).status_code == 403


def test_set_mode_rejected_while_running(api):
    assert api.post("/api/apps/demo/services/web/start", headers=CSRF).status_code == 200
    r = api.put("/api/apps/demo/mode", json={"mode": "lan"}, headers=CSRF)
    assert r.status_code == 409
    assert api.put("/api/apps/demo/mode", json={"mode": "local"}, headers=CSRF).status_code == 200
    api.post("/api/apps/demo/services/web/stop", headers=CSRF)


def test_invalid_ip_value_rejected(tmp_path):
    a = make_apps(tmp_path, "- {id: web, kind: process, start: [x]}\n", extra=MODES)
    svc = a.services[0]
    with pytest.raises(ProcessConfigError, match="IP アドレス"):
        build_env(a, svc, "lan", {"LAN_IP": "not-an-ip"})
    env, _ = build_env(a, svc, "vpn", {"TAILSCALE_IP": "100.64.0.1"})
    assert env["TAILSCALE_IP"] == "100.64.0.1"


@pytest.mark.parametrize("ip", ["0.0.0.0", "::", "127.0.0.1", "224.0.0.1"])
def test_unsafe_ip_rejected(tmp_path, ip):
    a = make_apps(tmp_path, "- {id: web, kind: process, start: [x]}\n", extra=MODES)
    with pytest.raises(ProcessConfigError, match="使えない"):
        build_env(a, a.services[0], "lan", {"LAN_IP": ip})
    env, _ = build_env(a, a.services[0], "lan", {"LAN_IP": "fd00::1"})
    assert env["LAN_IP"] == "fd00::1"


@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        ("http://192.168.0.5:3900", 200),  # LAN_IP
        ("http://100.64.0.1:3900", 200),  # TAILSCALE_IP
        ("http://192.168.0.6:3900", 403),  # 未設定の IP
        ("http://192.168.0.5:9999", 403),  # ポート違い
    ],
)
def test_set_mode_allows_lan_vpn_origin(api, monkeypatch, origin, expected):
    monkeypatch.setenv("TAILSCALE_IP", "100.64.0.1")
    headers = {"Origin": origin, "X-Thoth-Request": "1"}
    r = api.put("/api/apps/demo/mode", json={"mode": "local"}, headers=headers)
    assert r.status_code == expected


def test_process_name_settings_not_passed_to_apps(tmp_path):
    a = make_apps(tmp_path, "- {id: web, kind: process, start: [x]}\n", extra=MODES)
    src = {"BACKEND_PROCESS_NAME": "thoth-backend", "FRONTEND_PROCESS_NAME": "x", "PATH": "/bin"}
    env, _ = build_env(a, a.services[0], "local", src)
    assert env == {"PATH": "/bin"}


# ---- 全体共通の定数と既定 modes（#92） ----


def test_constants_expand_and_priority(tmp_path):
    a = make_apps(tmp_path, "- {id: web, kind: process, start: [x]}\n", extra=MODES)
    svc = a.services[0]
    consts = {"LAN_IP": "192.168.1.10"}
    env, _ = build_env(a, svc, "lan", {"LAN_IP": "10.0.0.1"}, consts)
    assert env["LAN_IP"] == "192.168.1.10"  # constants ＞ 環境変数
    env, _ = build_env(a, svc, "lan", {}, consts)  # 環境変数が無くても解決できる
    assert env["LAN_IP"] == "192.168.1.10"
    env, _ = build_env(a, svc, "lan", {"LAN_IP": "10.0.0.1"}, {})  # 後方互換
    assert env["LAN_IP"] == "10.0.0.1"


def test_constants_not_passed_unless_referenced(tmp_path):
    a = make_apps(tmp_path, "- {id: web, kind: process, start: [x]}\n", extra=MODES)
    consts = {"LAN_IP": "192.168.1.10", "TAILSCALE_IP": "100.64.0.1", "FOO": "bar"}
    env, _ = build_env(a, a.services[0], "local", {}, consts)
    assert env == {}
    env, _ = build_env(a, a.services[0], "vpn", {}, consts)
    assert env == {"TAILSCALE_IP": "100.64.0.1"}


def test_app_env_overrides_constants(tmp_path):
    a = make_apps(
        tmp_path,
        "- {id: web, kind: process, start: [x]}\n",
        extra="env: {FOO: mine, BAR: '${FOO}'}",
    )
    env, _ = build_env(a, a.services[0], "local", {}, {"FOO": "const"})
    assert env == {"FOO": "mine", "BAR": "mine"}
    a2 = make_apps(
        tmp_path, "- {id: web, kind: process, start: [x]}\n", extra="env: {BAR: '${FOO}'}"
    )
    env, _ = build_env(a2, a2.services[0], "local", {}, {"FOO": "const"})
    assert env == {"BAR": "const"}


@pytest.mark.parametrize("ip", ["bad", "0.0.0.0", "127.0.0.1"])
def test_constants_ip_validated(tmp_path, ip):
    a = make_apps(tmp_path, "- {id: web, kind: process, start: [x]}\n", extra=MODES)
    with pytest.raises(ProcessConfigError):
        build_env(a, a.services[0], "lan", {}, {"LAN_IP": ip})
    # IP 以外の定数は検証しない
    a2 = make_apps(
        tmp_path, "- {id: web, kind: process, start: [x]}\n", extra="env: {X: '${NAME}'}"
    )
    env, _ = build_env(a2, a2.services[0], "local", {}, {"NAME": "not an ip"})
    assert env == {"X": "not an ip"}


def test_constants_exclusive_lan_tailscale(tmp_path):
    a = make_apps(
        tmp_path,
        "- {id: web, kind: process, start: [x]}\n",
        extra="modes: {lan: {env: {LAN_IP: '${LAN_IP}', TAILSCALE_IP: '${TAILSCALE_IP}'}}}",
    )
    with pytest.raises(ProcessConfigError, match="同時"):
        build_env(
            a, a.services[0], "lan", {}, {"LAN_IP": "192.168.1.1", "TAILSCALE_IP": "100.1.1.1"}
        )


def test_constants_keep_secrets_out(tmp_path):
    a = make_apps(tmp_path, "- {id: web, kind: process, start: [x]}\n", extra=MODES)
    src = {"THOTH_SLACK_WEBHOOK_URL": "https://secret", "PATH": "/bin"}
    env, _ = build_env(a, a.services[0], "lan", src, {"LAN_IP": "192.168.1.10"})
    assert "THOTH_SLACK_WEBHOOK_URL" not in env


def test_parse_config_constants_and_modes():
    from thoth.config import ConfigError, parse_config

    cfg = parse_config(
        {
            "constants": {"LAN_IP": "192.168.1.10", "X_1": "v"},
            "modes": {"local": {}, "lan": {"env": {"LAN_IP": "${LAN_IP}"}}},
        }
    )
    assert cfg.constants["X_1"] == "v"
    assert cfg.modes["lan"] == {"LAN_IP": "${LAN_IP}"}
    assert parse_config({}).constants == {} and parse_config({}).modes == {"local": {}}
    for bad in (
        {"constants": {"1bad": "x"}},
        {"constants": {"A": 1}},
        {"constants": {"THOTH_SLACK_WEBHOOK_URL": "x"}},
        {"constants": ["x"]},
        {"modes": {"office": {}}},
        {"modes": {"lan": {"foo": {}}}},
        {"modes": {"lan": {"env": {"A": 1}}}},
        {"modes": {}},
    ):
        with pytest.raises(ConfigError):
            parse_config(bad)


def test_default_modes_applied_when_omitted(tmp_path):
    from thoth.apps.loader import load_apps
    from thoth.apps.schema import Mode

    default = {"local": Mode(), "lan": Mode(env={"LAN_IP": "${LAN_IP}"})}
    a = make_apps(tmp_path, "- {id: web, kind: process, start: [x]}\n")
    reg = load_apps(tmp_path / "apps.yaml", default_modes=default)
    assert list(reg.get("demo").modes) == ["local", "lan"]
    assert list(a.modes) == ["local"]  # 既定なし（後方互換）
    make_apps(tmp_path, "- {id: web, kind: process, start: [x]}\n", extra="modes: {vpn: {}}")
    reg = load_apps(tmp_path / "apps.yaml", default_modes=default)
    assert list(reg.get("demo").modes) == ["vpn"]  # アプリ側の指定が優先


def test_set_mode_origin_and_availability_use_constants(api):
    from thoth.api.deps import get_config
    from thoth.config import parse_config

    api.app.dependency_overrides[get_config] = lambda: parse_config(
        {"constants": {"TAILSCALE_IP": "100.64.0.9"}}
    )
    headers = {"Origin": "http://100.64.0.9:3900", "X-Thoth-Request": "1"}
    assert api.put("/api/apps/demo/mode", json={"mode": "vpn"}, headers=headers).status_code == 200
    r = api.get("/api/apps/demo/mode").json()
    assert {m["name"]: m["available"] for m in r["modes"]}["vpn"] is True
