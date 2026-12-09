"""監視の判定と手動操作が競合しても、手動操作が優先されること（#90）。"""

import logging
import threading
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_process import engine, make_apps, mgr, svc_of  # noqa: F401
from test_supervisor import SVC, kill, row

from thoth.db.models import ServiceOperation, ServiceSupervision
from thoth.process import supervisor
from thoth.process.supervisor import Supervisor

KEY = ("demo", "web")
# 判定の途中（記録の読み込み・稼働状態の確認・判定の直後）
POINTS = ["load", "status", "decide"]


def after_once(monkeypatch, target, name, action):
    """``target.name`` の最初の呼び出しの直後に ``action``（手動操作）を差し込む。"""
    original = getattr(target, name)
    done = []

    def wrapper(*args, **kwargs):
        result = original(*args, **kwargs)
        if not done:
            done.append(True)
            action()
        return result

    monkeypatch.setattr(target, name, wrapper)
    return done


def inject(monkeypatch, mgr, point, action):  # noqa: F811
    target, name = {
        "load": (supervisor, "_load"),
        "status": (mgr, "status"),
        "decide": (supervisor, "decide"),
    }[point]
    return after_once(monkeypatch, target, name, action)


def ops(eng) -> list[tuple[str, str]]:
    with Session(eng) as s:
        return [
            (o.action, o.status)
            for o in s.scalars(select(ServiceOperation).order_by(ServiceOperation.id))
        ]


def crashed(tmp_path, mgr):  # noqa: F811
    """thoth で起動したサービスが異常終了した状態を作る。"""
    app = make_apps(tmp_path, f"- {SVC}\n")
    svc = svc_of(app, "web")
    mgr.start(app, svc)
    kill(mgr.status(app, svc).pid)
    return app, svc


def manual_stop(mgr, app, svc):  # noqa: F811
    """停止中のサービスへの停止要求（409 になるが、停止の意思は記録される）。"""
    with pytest.raises(supervisor.ProcessError):
        mgr.stop(app, svc)


@pytest.mark.parametrize("point", POINTS)
def test_manual_stop_during_judgement_wins(tmp_path, mgr, engine, monkeypatch, point):  # noqa: F811
    app, svc = crashed(tmp_path, mgr)
    done = inject(monkeypatch, mgr, point, lambda: manual_stop(mgr, app, svc))

    Supervisor(engine, None, mgr).step(app, svc)

    assert done
    assert mgr.status(app, svc).running is False
    assert "auto_restart" not in [a for a, _ in ops(engine)]  # 履歴に残さない
    r = row(engine)
    assert (r.desired, r.attempts, r.last_message) == (False, 0, None)


@pytest.mark.parametrize("action", ["start", "restart"])
@pytest.mark.parametrize("point", POINTS)
def test_manual_start_during_judgement_is_not_restarted(
    tmp_path,
    mgr,  # noqa: F811
    engine,  # noqa: F811
    monkeypatch,
    point,
    action,
):
    app, svc = crashed(tmp_path, mgr)
    pids = []

    def operate():
        getattr(mgr, action)(app, svc)
        pids.append(mgr._get_record(KEY).pid)

    inject(monkeypatch, mgr, point, operate)

    Supervisor(engine, None, mgr).step(app, svc)

    st = mgr.status(app, svc)
    assert (st.running, st.pid) == (True, pids[0])  # 手動で起動したプロセスのまま
    assert "auto_restart" not in [a for a, _ in ops(engine)]
    r = row(engine)
    assert (r.desired, r.attempts, r.next_attempt_at, r.last_message) == (True, 0, None, None)


def test_manual_stop_after_auto_restart_is_not_overwritten(
    tmp_path,
    mgr,  # noqa: F811
    engine,  # noqa: F811
    monkeypatch,
):
    app, svc = crashed(tmp_path, mgr)
    done = after_once(monkeypatch, mgr, "auto_restart", lambda: mgr.stop(app, svc))

    assert Supervisor(engine, None, mgr).step(app, svc) == "restart"

    assert done
    assert mgr.status(app, svc).running is False
    r = row(engine)
    assert (r.desired, r.attempts, r.last_attempt_at, r.next_attempt_at, r.last_message) == (
        False,
        0,
        None,
        None,
        None,
    )


@pytest.mark.parametrize("point", ["load", "decide"])
def test_manual_start_prevents_stale_give_up(
    tmp_path,
    mgr,  # noqa: F811
    engine,  # noqa: F811
    monkeypatch,
    caplog,
    point,
):
    app, svc = crashed(tmp_path, mgr)
    sup = Supervisor(engine, None, mgr)
    # 上限まで試行した記録にする
    with Session(engine) as s:
        r = s.get(ServiceSupervision, KEY)
        r.attempts = svc.auto_restart.max_retries
        s.commit()
    done = inject(monkeypatch, mgr, point, lambda: mgr.start(app, svc))

    with caplog.at_level(logging.WARNING, logger=supervisor.logger.name):
        sup.step(app, svc, datetime.now(UTC))

    assert done
    r = row(engine)
    assert (r.gave_up, r.attempts, r.last_message) == (False, 0, None)
    assert ("auto_restart", "failed") not in ops(engine)
    assert "自動再起動を停止" not in caplog.text


def test_no_give_up_while_manual_start_is_running(tmp_path, mgr, engine, monkeypatch):  # noqa: F811
    app, svc = crashed(tmp_path, mgr)
    with Session(engine) as s:
        s.get(ServiceSupervision, KEY).attempts = svc.auto_restart.max_retries
        s.commit()
    entered, release = threading.Event(), threading.Event()
    do_start = mgr._do_start

    def slow_start(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=5)
        return do_start(*args, **kwargs)

    monkeypatch.setattr(mgr, "_do_start", slow_start)
    thread = threading.Thread(target=mgr.start, args=(app, svc))

    def begin_start():
        thread.start()
        assert entered.wait(timeout=5)

    inject(monkeypatch, mgr, "decide", begin_start)
    try:
        assert Supervisor(engine, None, mgr).step(app, svc) == "give_up"
        assert row(engine).gave_up is False
        assert ("auto_restart", "failed") not in ops(engine)
    finally:
        release.set()
        thread.join(timeout=15)
    assert mgr.status(app, svc).running


@pytest.mark.parametrize("manual", [False, True])
def test_reset_only_when_no_manual_operation(tmp_path, mgr, engine, monkeypatch, manual):  # noqa: F811
    app = make_apps(tmp_path, f"- {SVC}\n")
    svc = svc_of(app, "web")
    mgr.start(app, svc)
    old = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(engine) as s:
        r = s.get(ServiceSupervision, KEY)
        r.attempts, r.last_attempt_at, r.last_message = 1, old, "前回の試行"
        s.commit()
    versions = []
    if manual:
        # 手動停止の直後の記録を、監視の古い reset が書き換えないこと
        def stop():
            mgr.stop(app, svc)
            versions.append(row(engine).updated_at)

        inject(monkeypatch, mgr, "decide", stop)

    assert Supervisor(engine, None, mgr).step(app, svc) == "reset"

    r = row(engine)
    assert (r.attempts, r.last_attempt_at) == (0, None)
    if manual:
        assert (r.updated_at, r.last_message) == (versions[0], None)
    else:
        assert r.last_message == "前回の試行"


def test_app_stop_of_crashed_service_is_not_restarted(tmp_path, mgr, engine):  # noqa: F811
    app, svc = crashed(tmp_path, mgr)

    results = mgr.stop_app(app)

    assert [(r.action, r.result) for r in results] == [("stop", "skipped")]
    assert row(engine).desired is False
    assert Supervisor(engine, None, mgr).step(app, svc) == "none"
    assert mgr.status(app, svc).running is False


def test_manual_stop_waits_for_running_auto_restart(tmp_path, mgr, engine, monkeypatch):  # noqa: F811
    app, svc = crashed(tmp_path, mgr)
    entered, release = threading.Event(), threading.Event()
    do_start = mgr._do_start

    def slow_start(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=10)
        return do_start(*args, **kwargs)

    monkeypatch.setattr(mgr, "_do_start", slow_start)
    sup = Supervisor(engine, None, mgr)
    auto = threading.Thread(target=sup.step, args=(app, svc))
    auto.start()
    assert entered.wait(timeout=5)
    errors = []

    def stop():
        try:
            mgr.stop(app, svc)
        except Exception as e:
            errors.append(e)

    manual = threading.Thread(target=stop)
    manual.start()
    try:
        # 停止の意思は、自動再起動の完了を待つ間に記録される
        for _ in range(100):
            if row(engine).desired is False:
                break
            threading.Event().wait(0.05)
        assert row(engine).desired is False
        assert manual.is_alive()  # 拒否されず、待っている
    finally:
        release.set()
        auto.join(timeout=15)
        manual.join(timeout=15)

    assert not errors
    assert mgr.status(app, svc).running is False  # 自動再起動の完了後に停止した
    r = row(engine)
    assert (r.desired, r.attempts, r.last_message) == (False, 0, None)
