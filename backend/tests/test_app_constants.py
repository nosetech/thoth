"""アプリごとの constants（#104）: 読み込み・再読み込み時の展開と検証。"""

import pytest
import yaml

from thoth.apps.loader import AppsConfigError, load_apps
from thoth.apps.registry import RegistryHolder
from thoth.apps.schema import Mode
from thoth.process.env import build_env, resolve_argv


def app_def(tmp_path, **overrides):
    app = {
        "id": "demo",
        "name": "demo",
        "workdir": str(tmp_path),
        "constants": {"BACKEND_PORT": 8000, "FRONTEND_PORT": "3000", "HOST": "127.0.0.1"},
        "services": [
            {
                "id": "backend",
                "kind": "process",
                "start": ["./start.sh", "--port=${BACKEND_PORT}", "${LAN_IP}"],
                "stop": ["./stop.sh", "${BACKEND_PORT}"],
                "env": {"PORT": "${BACKEND_PORT}"},
                "port": "${BACKEND_PORT}",
                "healthcheck": {"type": "http", "url": "http://${HOST}:${BACKEND_PORT}/api/health"},
            },
            {
                "id": "frontend",
                "kind": "process",
                "start": ["./front.sh"],
                "port": "${FRONTEND_PORT}",
                "url": "http://${APP_HOST}:${FRONTEND_PORT}/",
                "healthcheck": {"type": "command", "command": ["check", "${FRONTEND_PORT}"]},
            },
        ],
    }
    app.update(overrides)
    return app


def write(path, *apps):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"apps": list(apps)}))
    return path


def load(tmp_path, app, **kwargs):
    return load_apps(write(tmp_path / "apps.yaml", app), **kwargs).apps[0]


def errors(tmp_path, *apps, **kwargs):
    with pytest.raises(AppsConfigError) as e:
        load_apps(write(tmp_path / "apps.yaml", *apps), **kwargs)
    return e.value.errors


def service(sid="web", **fields):
    return {"id": sid, "kind": "process", "start": ["run"], **fields}


def test_expands_fields(tmp_path):
    backend, frontend = load(tmp_path, app_def(tmp_path)).services
    assert backend.port == 8000
    assert frontend.port == 3000
    assert backend.env == {"PORT": "8000"}
    assert backend.start == ["./start.sh", "--port=8000", "${LAN_IP}"]
    assert backend.stop == ["./stop.sh", "8000"]
    assert backend.healthcheck.url == "http://127.0.0.1:8000/api/health"
    assert frontend.url == "http://${APP_HOST}:3000/"
    assert frontend.healthcheck.command == ["check", "3000"]


def test_expands_app_and_mode_env_and_keeps_runtime_variables(tmp_path):
    app = load(
        tmp_path,
        app_def(
            tmp_path,
            env={"API": "http://${LAN_IP}:${BACKEND_PORT}"},
            modes={
                "lan": {"env": {"LAN_IP": "${LAN_IP}", "APP_HOST": "${LAN_IP}", "P": "${HOST}"}}
            },
        ),
    )
    assert app.env == {"API": "http://${LAN_IP}:8000"}
    assert app.modes["lan"].env["P"] == "127.0.0.1"
    assert app.modes["lan"].env["APP_HOST"] == "${LAN_IP}"
    child, defined = build_env(app, app.services[0], "lan", thoth_env={"LAN_IP": "192.168.1.10"})
    assert child["API"] == "http://192.168.1.10:8000"
    assert "BACKEND_PORT" not in child  # 定数は子プロセスに自動では渡さない
    assert resolve_argv(app.services[0].start, defined, "start")[2] == "192.168.1.10"


def test_expands_default_modes(tmp_path):
    app = load(
        tmp_path,
        app_def(tmp_path),
        default_modes={"local": Mode(env={"APP_PORT": "${BACKEND_PORT}", "H": "${APP_HOST}"})},
    )
    assert app.modes["local"].env == {"APP_PORT": "8000", "H": "${APP_HOST}"}


@pytest.mark.parametrize(
    ("constants", "message"),
    [
        ({"1BAD": "x"}, "の名前"),
        ({"LAN_IP": "192.168.1.2"}, "constants.LAN_IP は定義できません"),
        ({"TAILSCALE_IP": "100.64.0.1"}, "constants.TAILSCALE_IP は定義できません"),
        ({"THOTH_SLACK_WEBHOOK_URL": "x"}, "秘密情報"),
        ({"A": "${B}"}, "定数から定数は参照できません"),
        ({"A": True}, "文字列か整数"),
        ({"A": 1.5}, "文字列か整数"),
        ({"A": None}, "文字列か整数"),
        (["A"], "マッピング"),
    ],
)
def test_invalid_constants(tmp_path, constants, message):
    errs = errors(tmp_path, app_def(tmp_path, constants=constants, services=[service()]))
    assert len(errs) == 1
    assert "apps[0].constants" in errs[0]
    assert message in errs[0]


def test_invalid_constant_used_as_port_reports_only_constants(tmp_path):
    errs = errors(
        tmp_path,
        app_def(tmp_path, constants={"P": "${Q}"}, services=[service(port="${P}")]),
    )
    assert len(errs) == 1
    assert "constants.P" in errs[0]


@pytest.mark.parametrize(
    ("app_fields", "where"),
    [
        ({"env": {"HOST": "x"}}, "apps[0].env.HOST"),
        ({"services": [service(env={"HOST": "x"})]}, "apps[0].services[0].env.HOST"),
        ({"modes": {"local": {"env": {"HOST": "x"}}}}, "apps[0].modes.local.env.HOST"),
    ],
)
def test_env_key_conflict(tmp_path, app_fields, where):
    app = app_def(tmp_path, constants={"HOST": "a"}, **{"services": [service()], **app_fields})
    errs = errors(tmp_path, app)
    assert errs == [f"apps.yaml: {where}: constants の名前と重複しています"]


def test_env_key_conflict_with_default_modes(tmp_path):
    app = app_def(tmp_path, constants={"HOST": "a"}, services=[service()])
    errs = errors(tmp_path, app, default_modes={"local": Mode(env={"HOST": "x"})})
    assert "apps[0].modes.local.env（config.yaml の modes）.HOST" in errs[0]


@pytest.mark.parametrize(
    ("port", "message"),
    [
        ("${NOPE}", "定数 ${NOPE} が constants にありません"),
        ("${TEXT}", "定数 ${TEXT} の値が整数ではありません"),
        ("8000", "valid integer"),
        ("${NUM}${NUM}", "valid integer"),
        ("${BIG}", "less than or equal to 65535"),
        ("${NEG}", "greater than or equal to 1"),
    ],
)
def test_invalid_port(tmp_path, port, message):
    app = app_def(
        tmp_path,
        constants={"TEXT": "abc", "NUM": 80, "BIG": 70000, "NEG": -1},
        services=[service(port=port)],
    )
    errs = errors(tmp_path, app)
    assert len(errs) == 1
    assert errs[0].startswith("apps.yaml: apps[0].services[0].port: ")
    assert message in errs[0]


def test_expanded_values_are_validated(tmp_path):
    app = app_def(
        tmp_path,
        constants={"HOST": "example.com"},
        services=[service(healthcheck={"type": "http", "url": "http://${HOST}/"})],
    )
    assert "url のホストは" in errors(tmp_path, app)[0]


def test_expanded_port_duplicate(tmp_path):
    app = app_def(
        tmp_path,
        constants={"P": 8000},
        services=[service("a", port="${P}"), service("b", port=8000)],
    )
    assert "ポート 8000 が demo/a と重複しています" in errors(tmp_path, app)[0]


def test_constants_are_per_app(tmp_path):
    other = app_def(tmp_path, id="other", services=[service(port="${BACKEND_PORT}")])
    del other["constants"]
    errs = errors(tmp_path, app_def(tmp_path), other)
    assert errs == [
        "apps.yaml: apps[1].services[0].port: 定数 ${BACKEND_PORT} が constants にありません"
    ]


def test_yaml_alias_shared_between_apps(tmp_path):
    p = tmp_path / "apps.yaml"
    p.write_text(f"""
apps:
  - id: a
    name: a
    workdir: {tmp_path}
    constants: {{ P: 8000 }}
    services:
      - &svc {{ id: web, kind: process, start: [run], port: "${{P}}" }}
  - id: b
    name: b
    workdir: {tmp_path}
    constants: {{ P: 8001 }}
    services: [*svc]
""")
    assert [a.services[0].port for a in load_apps(p).apps] == [8000, 8001]


def test_apps_d_and_reload(tmp_path):
    path = write(tmp_path / "apps.yaml")
    extra = write(tmp_path / "apps.d" / "demo.yaml", app_def(tmp_path))
    holder = RegistryHolder(path)
    assert holder.registry.apps[0].services[0].port == 8000
    write(extra, app_def(tmp_path, constants={"BACKEND_PORT": 8100, "FRONTEND_PORT": 3000,
                                              "HOST": "localhost"}))  # fmt: skip
    backend = holder.reload().apps[0].services[0]
    assert backend.port == 8100
    assert backend.env == {"PORT": "8100"}
    assert backend.healthcheck.url == "http://localhost:8100/api/health"


def test_definitions_without_constants_are_unchanged(tmp_path):
    svc = service(port=8000, env={"A": "${B}", "B": "1"})
    app = app_def(tmp_path, services=[svc])
    del app["constants"]
    loaded = load(tmp_path, app)
    assert loaded.constants == {}
    assert loaded.services[0].env == {"A": "${B}", "B": "1"}
    assert loaded.services[0].port == 8000


def test_non_mapping_constants_reports_only_constants(tmp_path):
    errs = errors(tmp_path, app_def(tmp_path, constants=["P"], services=[service(port="${P}")]))
    assert len(errs) == 1
    assert "apps[0].constants" in errs[0]


def test_healthcheck_url_typo_is_hinted(tmp_path):
    hc = {"type": "http", "url": "http://127.0.0.1:${BACKEND_PROT}/"}
    errs = errors(tmp_path, app_def(tmp_path, services=[service(healthcheck=hc)]))
    assert "展開されていない" in errs[0]


def test_expanded_url_is_validated(tmp_path):
    app = app_def(
        tmp_path,
        constants={"BIG": 70000},
        services=[service(url="http://127.0.0.1:${BIG}/")],
    )
    assert "url のポート番号が不正です" in errors(tmp_path, app)[0]


def test_app_constants_take_precedence_over_config_constants(tmp_path):
    app = load(tmp_path, app_def(tmp_path, env={"API": "${HOST}"}))
    child, _ = build_env(app, app.services[0], "local", thoth_env={}, constants={"HOST": "other"})
    assert child["API"] == "127.0.0.1"


def test_failed_reload_keeps_previous_definition(tmp_path):
    path = write(tmp_path / "apps.yaml", app_def(tmp_path))
    holder = RegistryHolder(path)
    write(path, app_def(tmp_path, constants={}))
    with pytest.raises(AppsConfigError):
        holder.reload()
    assert holder.registry.apps[0].services[0].port == 8000
