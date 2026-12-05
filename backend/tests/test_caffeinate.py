"""スリープ防止（caffeinate、#78）。

subprocess・ps・kill はモックし、実際にスリープ設定を変えない。
"""

import os
import signal
import subprocess
import threading

import pytest
from fastapi.testclient import TestClient

from thoth.api.deps import get_caffeinate_manager
from thoth.caffeinate.manager import CaffeinateError, CaffeinateManager
from thoth.config import CaffeinateConfig, ConfigError, parse_config
from thoth.db.migrate import upgrade_db
from thoth.db.session import create_db_engine
from thoth.main import app as fastapi_app
from thoth.process.ps import ProcInfo

CSRF = {"Origin": "http://127.0.0.1:3900", "X-Thoth-Request": "1"}
CMD = "/usr/bin/caffeinate"


class FakeProc:
    def __init__(self, pid: int, alive: bool = True):
        self.pid = pid
        self.alive = alive

    def poll(self):
        return None if self.alive else 0

    def wait(self, timeout=None):
        return 0


class FakeOS:
    """起動した caffeinate のプロセス表。kill で消える。"""

    def __init__(self):
        self.procs: dict[int, ProcInfo] = {}
        self.spawned: list[tuple[list[str], dict]] = []
        self.killed: list[tuple[int, int]] = []
        self.next_pid = 5000
        self.exit_immediately = False
        self.ignore_term = False

    def popen(self, argv, **kw):
        self.spawned.append((argv, kw))
        self.next_pid += 1
        pid = self.next_pid
        if self.exit_immediately:
            return FakeProc(pid, alive=False)
        self.procs[pid] = ProcInfo(
            pid, f"Sat Dec  5 10:00:{pid % 60:02d} 2026", " ".join(argv), None
        )
        return FakeProc(pid)

    def proc_info(self, pid):
        return self.procs.get(pid)

    def kill(self, pid, sig):
        self.killed.append((pid, sig))
        if pid not in self.procs:
            raise ProcessLookupError
        if not self.ignore_term:
            del self.procs[pid]


@pytest.fixture
def engine(tmp_path):
    e = create_db_engine(tmp_path / "t.db")
    upgrade_db(e)
    yield e
    e.dispose()


@pytest.fixture
def fos():
    return FakeOS()


def make(engine, fos, cfg=None, platform="darwin", which=lambda c: c):
    return CaffeinateManager(
        engine,
        cfg or CaffeinateConfig(),
        platform=platform,
        popen=fos.popen,
        proc_info=fos.proc_info,
        kill=fos.kill,
        which=which,
        settle=0,
        stop_timeout=0.2,
    )


def test_start_uses_argv_with_wait_pid_and_stop_sends_sigterm(engine, fos):
    mgr = make(engine, fos)
    assert mgr.status().state == "stopped"
    mgr.start()
    argv, kw = fos.spawned[0]
    assert argv == [CMD, "-i", "-w", str(os.getpid())]
    assert kw.get("shell", False) is False and kw["start_new_session"] is True
    st = mgr.status()
    assert st.state == "running" and st.enabled and st.pid == 5001 and st.since is not None
    assert st.flags == ["-i"] and st.message is None
    mgr.stop()
    assert fos.killed == [(5001, signal.SIGTERM)]
    st = mgr.status()
    assert st.state == "stopped" and not st.enabled and st.message is None


def test_flags_from_config(engine, fos):
    mgr = make(engine, fos, CaffeinateConfig(command="caffeinate", flags=("-d", "-i")))
    mgr.start()
    assert fos.spawned[0][0][:3] == ["caffeinate", "-d", "-i"]


def test_double_start_and_stop_conflict(engine, fos):
    mgr = make(engine, fos)
    mgr.start()
    with pytest.raises(CaffeinateError) as e:
        mgr.start()
    assert e.value.kind == "conflict"
    mgr.stop()
    with pytest.raises(CaffeinateError) as e:
        mgr.stop()
    assert e.value.kind == "conflict"
    assert len(fos.spawned) == 1


def test_unexpected_exit_is_reported_and_can_be_started_or_cleared(engine, fos):
    mgr = make(engine, fos)
    mgr.start()
    fos.procs.clear()  # 外部要因で終了
    st = mgr.status()
    assert st.state == "stopped" and st.enabled and st.message
    mgr.start()  # もう一度開始できる
    assert mgr.status().state == "running"
    fos.procs.clear()
    mgr.stop()  # 異常状態の stop は意思だけ停止に戻す（シグナルは送らない）
    assert fos.killed == []
    assert not mgr.status().enabled


def test_exited_child_is_reaped_on_status(engine, fos):
    procs = []
    real = fos.popen

    def keep(argv, **kw):
        procs.append(real(argv, **kw))
        return procs[-1]

    mgr = make(engine, fos)
    mgr._popen = keep
    mgr.start()
    assert mgr._child is procs[0]
    procs[0].alive = False  # 想定外に終了（ゾンビ）
    fos.procs.clear()
    assert mgr.status().state == "stopped"
    assert mgr._child is None


def test_pid_reuse_or_other_process_is_not_killed(engine, fos):
    mgr = make(engine, fos)
    mgr.start()
    pid = fos.next_pid
    # 同じ PID が別の起動時刻のプロセスに再利用された
    fos.procs[pid] = ProcInfo(pid, "Sun Dec  6 00:00:00 2026", f"{CMD} -i", None)
    assert mgr.status().state == "stopped"
    mgr.stop()
    assert fos.killed == []
    # 起動時刻が同じでも caffeinate 以外のコマンドなら触れない
    mgr.start()
    pid = fos.next_pid
    info = fos.procs[pid]
    fos.procs[pid] = ProcInfo(pid, info.started, "/bin/sleep 60", None)
    assert mgr.status().state == "stopped"


def test_unsupported_platform_or_missing_command(engine, fos):
    for mgr in (
        make(engine, fos, platform="linux"),
        make(engine, fos, which=lambda c: None),
    ):
        assert mgr.status().state == "unsupported"
        with pytest.raises(CaffeinateError) as e:
            mgr.start()
        assert e.value.kind == "unsupported"
    assert fos.spawned == []


def test_start_failure(engine, fos):
    fos.exit_immediately = True
    mgr = make(engine, fos)
    with pytest.raises(CaffeinateError) as e:
        mgr.start()
    assert e.value.kind == "failed" and "/" not in str(e.value)
    assert mgr.status().state == "stopped" and not mgr.status().enabled

    def boom(argv, **kw):
        raise FileNotFoundError(2, "No such file", argv[0])

    mgr = make(engine, fos)
    mgr._popen = boom
    with pytest.raises(CaffeinateError) as e:
        mgr.start()
    assert e.value.kind == "failed" and CMD not in str(e.value)


def test_stop_timeout_is_failure(engine, fos):
    mgr = make(engine, fos)
    mgr.start()
    fos.ignore_term = True
    with pytest.raises(CaffeinateError) as e:
        mgr.stop()
    assert e.value.kind == "failed"
    assert mgr.status().state == "running"


def test_operations_are_exclusive(engine, fos):
    mgr = make(engine, fos)
    entered = threading.Event()
    release = threading.Event()
    real = fos.popen

    def slow(argv, **kw):
        entered.set()
        release.wait(2)
        return real(argv, **kw)

    mgr._popen = slow
    t = threading.Thread(target=mgr.start)
    t.start()
    assert entered.wait(2)
    with pytest.raises(CaffeinateError) as e:
        mgr.stop()
    assert e.value.kind == "conflict"
    release.set()
    t.join()
    assert len(fos.spawned) == 1


def test_restore(engine, fos):
    # 初回（DB に状態なし）は enabled_on_start に従う
    make(engine, fos, CaffeinateConfig(enabled_on_start=False)).restore()
    assert fos.spawned == []
    # 有効にしたあと thoth が再起動した（-w で旧 caffeinate は終了している）
    mgr = make(engine, fos)
    mgr.start()
    fos.procs.clear()
    make(engine, fos).restore()
    assert len(fos.spawned) == 2
    assert make(engine, fos).status().state == "running"
    # 停止していた場合は停止のまま。enabled_on_start は初回だけ
    make(engine, fos).stop()
    make(engine, fos, CaffeinateConfig(enabled_on_start=True)).restore()
    assert len(fos.spawned) == 2


def test_restore_enabled_on_start(engine, fos):
    make(engine, fos, CaffeinateConfig(enabled_on_start=True)).restore()
    assert len(fos.spawned) == 1
    # 実行中なら二重に起動しない
    make(engine, fos).restore()
    assert len(fos.spawned) == 1


def test_restore_on_unsupported_does_nothing(engine, fos):
    make(engine, fos, CaffeinateConfig(enabled_on_start=True), platform="linux").restore()
    assert fos.spawned == []


def test_real_spawn_kwargs_do_not_use_shell(engine, monkeypatch):
    """Popen へ渡すのは argv の配列（shell を使わない）。実際のプロセスは起動しない。"""
    calls = []

    def fake_popen(argv, **kw):
        calls.append((argv, kw))
        raise OSError("blocked in test")

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    mgr = CaffeinateManager(engine, CaffeinateConfig(), platform="darwin", which=lambda c: c)
    with pytest.raises(CaffeinateError):
        mgr.start()
    assert isinstance(calls[0][0], list) and "shell" not in calls[0][1]


# --- 設定 ---


def test_config_defaults_and_validation():
    cfg = parse_config({})
    assert cfg.caffeinate == CaffeinateConfig()
    cfg = parse_config({"caffeinate": {"flags": ["-d", "-i", "-d"], "enabled_on_start": True}})
    assert cfg.caffeinate.flags == ("-d", "-i") and cfg.caffeinate.enabled_on_start
    for bad in (
        {"caffeinate": {"unknown": 1}},
        {"caffeinate": {"flags": ["-t", "10"]}},
        {"caffeinate": {"flags": "-i"}},
        {"caffeinate": {"flags": []}},
        {"caffeinate": {"command": ""}},
        {"caffeinate": {"enabled_on_start": "yes"}},
    ):
        with pytest.raises(ConfigError):
            parse_config(bad)


# --- API ---


@pytest.fixture
def api(engine, fos):
    mgr = make(engine, fos)
    fastapi_app.dependency_overrides[get_caffeinate_manager] = lambda: mgr
    yield TestClient(fastapi_app)
    fastapi_app.dependency_overrides.clear()


def test_api_lifecycle(api, fos):
    r = api.get("/api/caffeinate")
    assert r.status_code == 200
    assert r.json() == {
        "state": "stopped",
        "enabled": False,
        "pid": None,
        "since": None,
        "flags": ["-i"],
        "message": None,
    }
    r = api.post("/api/caffeinate/start", headers=CSRF)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "running" and body["enabled"] and body["pid"] == 5001
    assert body["since"].endswith("Z") or body["since"].endswith("+00:00")
    assert api.post("/api/caffeinate/start", headers=CSRF).status_code == 409
    r = api.post("/api/caffeinate/stop", headers=CSRF)
    assert r.status_code == 200 and r.json()["state"] == "stopped"
    assert api.post("/api/caffeinate/stop", headers=CSRF).status_code == 409


def test_api_requires_csrf_and_ignores_body(api, fos):
    assert api.post("/api/caffeinate/start").status_code == 403
    assert api.post("/api/caffeinate/start", headers={"X-Thoth-Request": "1"}).status_code == 403
    r = api.post(
        "/api/caffeinate/start", headers={"Origin": "http://evil.example", "X-Thoth-Request": "1"}
    )
    assert r.status_code == 403
    assert api.post("/api/caffeinate/stop").status_code == 403
    assert api.post("/api/caffeinate/explode", headers=CSRF).status_code == 422
    assert fos.spawned == []
    r = api.post("/api/caffeinate/start", headers=CSRF, json={"command": ["touch", "/tmp/x"]})
    assert r.status_code == 200
    assert fos.spawned[0][0][0] == CMD


def test_api_unsupported(engine, fos):
    mgr = make(engine, fos, platform="linux")
    fastapi_app.dependency_overrides[get_caffeinate_manager] = lambda: mgr
    try:
        c = TestClient(fastapi_app)
        assert c.get("/api/caffeinate").json()["state"] == "unsupported"
        assert c.post("/api/caffeinate/start", headers=CSRF).status_code == 400
    finally:
        fastapi_app.dependency_overrides.clear()
