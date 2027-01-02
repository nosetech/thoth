"""thoth 自身の公開モードの切り替え（#108）。"""

import http.client
import os
import plistlib
import shutil
import subprocess
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from thoth import selfbind
from thoth.api import deps
from thoth.config import Config, LogConfig
from thoth.main import app
from thoth.selfbind import switcher as sw_mod
from thoth.selfbind.__main__ import main as resolve_main
from thoth.selfbind.switcher import BindModeSwitcher, Frontend, SwitchError

REPO = Path(__file__).resolve().parents[2]
LAN, TS = "192.0.2.10", "100.64.0.1"
HEADERS = {"origin": "http://127.0.0.1:3900", "x-thoth-request": "1"}


class FakeLauncher:
    """再起動を記録し、``broken`` のホストでは待ち受けに失敗する。"""

    def __init__(self, host="127.0.0.1", method="manual"):
        self.host: str | None = host
        self.method = method
        self.broken: set[str] = set()
        self.restarts: list[tuple[str, str]] = []

    def detect(self):
        return None if self.method is None else Frontend(self.method, 1)

    def listen_hosts(self, frontend):
        return set() if self.host is None else {self.host}

    def responds(self, url):
        return True

    def restart(self, method, host):
        self.restarts.append((method, host))
        self.host = None if host in self.broken else host


@pytest.fixture
def cfg(tmp_path):
    return Config(
        instance="t",
        log=LogConfig(dir=str(tmp_path)),
        constants={"LAN_IP": LAN, "TAILSCALE_IP": TS},
    )


def make(cfg, launcher):
    sent: list[str] = []
    clock = iter(range(0, 100_000, 10))
    sw = BindModeSwitcher(
        cfg,
        launcher,
        notify=sent.append,
        sleep=lambda _: None,
        monotonic=lambda: next(clock),
    )
    return sw, sent


def test_ips_are_resolved_from_constants_env_then_dotenv(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("LAN_IP=192.0.2.3\nTAILSCALE_IP=100.64.0.3\n", encoding="utf-8")
    cfg = Config(constants={"LAN_IP": "192.0.2.1"})
    env = {"LAN_IP": "192.0.2.2", "TAILSCALE_IP": ""}
    assert selfbind.self_ips(cfg, env, dotenv) == {
        "LAN_IP": "192.0.2.1",
        "TAILSCALE_IP": "100.64.0.3",
    }


@pytest.mark.parametrize("raw", ["0.0.0.0", "127.0.0.1", "not-an-ip"])
def test_unusable_ip_is_not_available(tmp_path, raw):
    cfg = Config(constants={"LAN_IP": raw})
    assert selfbind.host_for(cfg, "lan", {}, tmp_path / ".env") is None
    assert "使えない値" in selfbind.ip_problem(cfg, "lan", {}, tmp_path / ".env")
    assert "設定されていません" in selfbind.ip_problem(cfg, "vpn", {}, tmp_path / ".env")


def test_mode_file_round_trip(cfg):
    assert selfbind.load_mode(cfg) is None
    selfbind.save_mode(cfg, "lan")
    assert selfbind.state_path(cfg).read_text(encoding="utf-8") == "lan\n"
    assert selfbind.load_mode(cfg) == "lan"
    selfbind.state_path(cfg).write_text("garbage", encoding="utf-8")
    assert selfbind.load_mode(cfg) is None
    selfbind.save_mode(cfg, None)
    assert not selfbind.state_path(cfg).exists()


def test_switch_success_saves_mode_and_notifies(cfg):
    launcher = FakeLauncher()
    sw, sent = make(cfg, launcher)
    assert sw.request("lan") == f"http://{LAN}:3900"
    sw.join(5)
    assert launcher.restarts == [("manual", LAN)]
    assert selfbind.load_mode(cfg) == "lan"
    last = sw.last_result()
    assert last.ok and last.source == "local" and last.target == "lan"
    assert sw.switching is False
    assert len(sent) == 1 and "ローカル → LAN" in sent[0] and f"http://{LAN}:3900" in sent[0]
    assert sent[0].startswith("[thoth:t]")


def test_switch_failure_rolls_back(cfg):
    launcher = FakeLauncher()
    launcher.broken.add(TS)
    sw, sent = make(cfg, launcher)
    sw.request("vpn")
    sw.join(5)
    assert launcher.restarts == [("manual", TS), ("manual", "127.0.0.1")]
    assert selfbind.load_mode(cfg) is None  # 未保存の状態に戻す
    last = sw.last_result()
    assert not last.ok and last.rolled_back and last.url == "http://127.0.0.1:3900"
    assert "失敗しました" in sent[0] and "元のモードに戻しました" in sent[0]


def test_switch_failure_and_rollback_failure(cfg):
    launcher = FakeLauncher()
    launcher.broken.update({TS, "127.0.0.1"})
    sw, sent = make(cfg, launcher)
    sw.request("vpn")
    sw.join(5)
    last = sw.last_result()
    assert not last.ok and not last.rolled_back
    assert "元に戻すことにも失敗" in last.message
    assert "戻せませんでした" in sent[0]


def test_switch_restart_error_restores_saved_mode(cfg):
    selfbind.save_mode(cfg, "lan")
    launcher = FakeLauncher(host=LAN)
    original = launcher.restart

    def restart(method, host):
        if host == TS:
            raise RuntimeError("スクリプトが失敗")
        original(method, host)

    launcher.restart = restart
    sw, _ = make(cfg, launcher)
    sw.request("vpn")
    sw.join(5)
    assert selfbind.load_mode(cfg) == "lan"
    assert sw.last_result().rolled_back and sw.last_result().message == "スクリプトが失敗"


def test_request_rejections(cfg):
    sw, _ = make(cfg, FakeLauncher(method=None))
    with pytest.raises(SwitchError) as e:
        sw.request("lan")
    assert e.value.kind == "invalid"

    sw, _ = make(cfg, FakeLauncher())
    with pytest.raises(SwitchError, match="既に"):
        sw.request("local")

    sw, _ = make(replace(cfg, constants={}), FakeLauncher())
    with pytest.raises(SwitchError, match="LAN_IP"):
        sw.request("lan")

    sw, _ = make(cfg, FakeLauncher())
    sw._switching = True
    with pytest.raises(SwitchError) as e:
        sw.request("lan")
    assert e.value.kind == "conflict"


@pytest.fixture
def api(cfg):
    launcher = FakeLauncher()
    sw, _ = make(cfg, launcher)
    app.dependency_overrides[deps.get_bind_switcher] = lambda: sw
    yield TestClient(app), sw, launcher
    app.dependency_overrides.clear()


def test_api_get(api):
    client, _, _ = api
    body = client.get("/api/self/bind-mode").json()
    assert body["mode"] == "local" and body["url"] == "http://127.0.0.1:3900"
    assert body["supported"] and not body["switching"] and body["last"] is None
    assert [m["mode"] for m in body["modes"]] == ["local", "lan", "vpn"]
    assert body["modes"][1] == {
        "mode": "lan",
        "available": True,
        "reason": None,
        "url": f"http://{LAN}:3900",
    }


def test_api_get_unsupported(api):
    client, _, launcher = api
    launcher.method = None
    body = client.get("/api/self/bind-mode").json()
    assert body["supported"] is False and body["reason"] and body["mode"] is None


def test_api_put(api):
    client, sw, _ = api
    assert client.put("/api/self/bind-mode", json={"mode": "lan"}).status_code == 403
    r = client.put("/api/self/bind-mode", json={"mode": "lan"}, headers=HEADERS)
    assert r.status_code == 202 and r.json() == {"mode": "lan", "url": f"http://{LAN}:3900"}
    sw.join(5)
    assert client.get("/api/self/bind-mode").json()["last"]["ok"] is True


@pytest.mark.parametrize("body", [{"mode": "wan"}, {"mode": "lan", "host": "0.0.0.0"}, {}])
def test_api_put_invalid_body(api, body):
    client, _, launcher = api
    assert client.put("/api/self/bind-mode", json=body, headers=HEADERS).status_code == 422
    assert launcher.restarts == []


def test_api_put_conflict_and_unsupported(api):
    client, sw, launcher = api
    sw._switching = True
    r = client.put("/api/self/bind-mode", json={"mode": "lan"}, headers=HEADERS)
    assert r.status_code == 409
    sw._switching = False
    launcher.method = None
    r = client.put("/api/self/bind-mode", json={"mode": "lan"}, headers=HEADERS)
    assert r.status_code == 422


def test_webhook_unset_only_skips_notification(monkeypatch):
    called = []
    monkeypatch.setattr(sw_mod.slack, "send", lambda *a: called.append(a))
    sw_mod._notify_slack("x")
    assert called == []


def test_manual_detection_requires_own_frontend_directory(cfg, monkeypatch, tmp_path):
    """PID ファイルの PID が別のプロセスに再利用されていたら操作しない。"""
    launcher = sw_mod.Launcher(cfg)
    monkeypatch.setattr(launcher, "_launchd", lambda: None)
    (tmp_path / "thoth.t.frontend.pid").write_text(str(os.getpid()), encoding="utf-8")
    assert launcher.detect() is None


def test_resolve_cli(monkeypatch, capsys):
    monkeypatch.setenv("LAN_IP", LAN)
    assert resolve_main(["lan"]) == 0
    assert capsys.readouterr().out == f"{LAN}\n"
    assert resolve_main(["vpn"]) == 1
    assert "TAILSCALE_IP" in capsys.readouterr().err
    assert resolve_main(["wan"]) == 2


def _resolve_host(tmp_path: Path, mode: str | None, env: dict[str, str]):
    """lib.sh の resolve_frontend_host を、IP の解決を偽装した uv で実行する。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    uv = bin_dir / "uv"
    uv.write_text('#!/bin/sh\n[ -n "$FAKE_HOST" ] && echo "$FAKE_HOST"\n', encoding="utf-8")
    uv.chmod(0o755)
    root = tmp_path / "root"
    (root / "backend").mkdir(parents=True, exist_ok=True)
    (root / "scripts").mkdir(exist_ok=True)
    shutil.copy(REPO / "scripts" / "lib.sh", root / "scripts" / "lib.sh")
    state = tmp_path / "thoth.t.bind_mode"
    state.unlink(missing_ok=True)
    if mode:
        state.write_text(f"{mode}\n", encoding="utf-8")
    base = {k: v for k, v in os.environ.items() if k not in ("LAN_IP", "TAILSCALE_IP")}
    base.update(env, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    code = (
        f"set -euo pipefail; source scripts/lib.sh; PID_DIR='{tmp_path}' INSTANCE=t; "
        'resolve_frontend_host; echo "$FRONTEND_HOST $FRONTEND_PUBLIC"'
    )
    return subprocess.run(
        ["bash", "-c", code], cwd=root, env=base, capture_output=True, text=True, timeout=30
    )


BOTH = {"LAN_IP": LAN, "TAILSCALE_IP": TS}


def test_shell_unsaved_mode_keeps_previous_behaviour(tmp_path):
    assert _resolve_host(tmp_path, None, {}).stdout == "127.0.0.1 0\n"
    assert _resolve_host(tmp_path, None, {"LAN_IP": LAN}).stdout == f"{LAN} 1\n"
    r = _resolve_host(tmp_path, None, BOTH)
    assert r.returncode != 0 and "同時に指定できません" in r.stderr


def test_shell_saved_mode(tmp_path):
    assert _resolve_host(tmp_path, "local", BOTH).stdout == "127.0.0.1 0\n"
    r = _resolve_host(tmp_path, "vpn", {**BOTH, "FAKE_HOST": TS})
    assert r.stdout == f"{TS} 1\n"
    r = _resolve_host(tmp_path, "lan", {"FAKE_HOST": ""})
    assert r.stdout == "127.0.0.1 0\n" and "警告" in r.stderr


@pytest.mark.parametrize("dist", [False, True])
def test_restart_script_updates_only_the_bind_host_of_the_plist(tmp_path, dist):
    root = tmp_path / "root"
    shutil.copytree(REPO / "scripts", root / "scripts")
    (root / "backend").mkdir()
    home = tmp_path / "home"
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    plist = agents / "com.nosetech.thoth.t.frontend.plist"
    env_vars = {"PROCESS_TITLE": "keep", "PATH": "/x"}
    args = ["/node", "server.js"] if dist else ["/node", "next", "start", "-H", "127.0.0.1"]
    if dist:
        env_vars["HOSTNAME"] = "127.0.0.1"
    plist.write_bytes(
        plistlib.dumps({"ProgramArguments": args, "EnvironmentVariables": env_vars, "Label": "l"})
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    records = tmp_path / "launchctl.log"
    for name, body in (
        (
            "uv",
            "printf 'INSTANCE=t\\nBACKEND_PORT=1\\nFRONTEND_PORT=2\\nLOG_DIR=%s\\n' \"$LOGS\"",
        ),
        # print は「未登録」を返して bootout を省き、bootstrap は記録する
        ("launchctl", f'echo "$@" >>"{records}"; [ "$1" != print ]'),
    ):
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    env = {
        **os.environ,
        "HOME": str(home),
        "LOGS": str(tmp_path / "logs"),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    r = subprocess.run(
        ["bash", "scripts/restart_frontend.sh", "launchd", LAN, "1"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    data = plistlib.loads(plist.read_bytes())
    host = (
        data["EnvironmentVariables"]["HOSTNAME"]
        if dist
        else data["ProgramArguments"][data["ProgramArguments"].index("-H") + 1]
    )
    assert host == LAN
    assert data["EnvironmentVariables"]["PROCESS_TITLE"] == "keep"
    assert "bootstrap" in records.read_text()
    assert "backend" not in records.read_text()


def test_release_tarball_includes_restart_script():
    text = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert (
        "scripts/restart_frontend.sh"
        in text.split("cp scripts/lib.sh", 1)[1].split('"$pkg/scripts/"', 1)[0]
    )


def test_unexpected_error_also_rolls_back(cfg):
    launcher = FakeLauncher()
    calls = []

    def responds(url):
        calls.append(url)
        if TS in url:
            raise http.client.BadStatusLine("x")
        return True

    launcher.responds = responds
    sw, _ = make(cfg, launcher)
    sw.request("vpn")
    sw.join(5)
    assert launcher.restarts == [("manual", TS), ("manual", "127.0.0.1")]
    assert selfbind.load_mode(cfg) is None and sw.last_result().rolled_back


def test_failure_before_stopping_keeps_the_old_frontend(cfg):
    launcher = FakeLauncher()

    def restart(method, host):
        raise RuntimeError("スクリプトが失敗")

    launcher.restart = restart
    sw, _ = make(cfg, launcher)
    sw.request("lan")
    sw.join(5)
    assert sw.last_result().rolled_back


def test_stop_during_switch_does_not_restart_frontend(cfg):
    launcher = FakeLauncher()
    launcher.broken.add(TS)
    sent: list[str] = []
    sw = BindModeSwitcher(cfg, launcher, notify=sent.append)
    original = launcher.restart

    def restart(method, host):
        original(method, host)
        sw._stopping.set()  # 再起動の直後に thoth の終了が始まった

    launcher.restart = restart
    sw.request("vpn")
    sw.join(10)
    assert launcher.restarts == [("manual", TS)]
    assert selfbind.load_mode(cfg) is None and sw.switching is False and sent == []


def test_ipv6_notation_is_normalized(cfg):
    long_form = "FD7A:115C:A1E0:0:0:0:0:1"
    cfg = replace(cfg, constants={"TAILSCALE_IP": long_form})
    launcher = FakeLauncher()
    launcher.listen_hosts = lambda f: {sw_mod._norm_ip(launcher.host)}
    sw, _ = make(cfg, launcher)
    sw.request("vpn")
    sw.join(5)
    assert sw.last_result().ok
    assert sw.current_mode(launcher.detect()) == "vpn"


def test_stale_pid_file_is_removed_before_restart(cfg, tmp_path):
    pid_file = tmp_path / "thoth.t.frontend.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    sw_mod.Launcher(cfg)._forget_stale_pid()
    assert not pid_file.exists()


def test_stop_service_kills_a_process_that_ignores_sigterm(tmp_path):
    proc = subprocess.Popen(
        ["bash", "-c", "trap '' TERM; echo ready; while :; do sleep 0.2; done"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout.readline() == "ready\n"
        pid_file = tmp_path / "thoth.t.frontend.pid"
        pid_file.write_text(str(proc.pid), encoding="utf-8")
        # kill -0 はゾンビにも成功するので、終了した子は回収しておく
        reaper = threading.Thread(target=proc.wait)
        reaper.start()
        code = f"source scripts/lib.sh; PID_DIR='{tmp_path}' INSTANCE=t; stop_service frontend"
        r = subprocess.run(
            ["bash", "-c", code], cwd=REPO, capture_output=True, text=True, timeout=40
        )
        reaper.join(5)
        assert r.returncode == 0, r.stderr
        assert proc.returncode == -9 and not pid_file.exists()
    finally:
        if proc.poll() is None:
            proc.kill()


def test_interrupted_restart_script_does_not_restart_again(cfg):
    launcher = FakeLauncher()
    calls = []

    def restart(method, host):
        calls.append(host)
        launcher.host = None  # stop.sh が止めた
        raise sw_mod.RestartInterrupted("中断")

    launcher.restart = restart
    sw, _ = make(cfg, launcher)
    sw.request("lan")
    sw.join(5)
    assert calls == [LAN]
    assert selfbind.load_mode(cfg) is None and not sw.last_result().rolled_back
