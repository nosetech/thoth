"""監視スレッドと API が同じ行を同時に保存しても一意制約違反にならないこと（#88）。"""

import threading
from contextlib import contextmanager

from sqlalchemy import event
from sqlalchemy.orm import Session
from test_process import engine, make_apps, mgr, svc_of  # noqa: F401

from thoth.db.models import ServiceSupervision
from thoth.process.supervisor import Supervisor

PID_FILE_SVC = (
    "{id: web, kind: process, pid_file: run.pid, stop_timeout: 3, "
    "start: [sh, -c, 'sleep 60 >/dev/null 2>&1 & echo $! > run.pid'], "
    "auto_restart: {}}"
)


@contextmanager
def insert_together(eng, table: str):
    """2 つのスレッドが ``table`` への INSERT の直前で待ち合わせる（競合を確実に起こす）。"""
    barrier = threading.Barrier(2)
    arrived = []

    def hook(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith(f"INSERT INTO {table} "):
            arrived.append(statement)
            barrier.wait(timeout=5)

    event.listen(eng, "before_cursor_execute", hook)
    try:
        yield
        assert len(arrived) == 2  # 競合を起こせていないテストを成功させない
    finally:
        event.remove(eng, "before_cursor_execute", hook)


def run_pair(fn):
    results, errors = [], []

    def target():
        try:
            results.append(fn())
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=target) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert not errors
    assert len(results) == 2  # 両方が完走した
    return results


def test_concurrent_status_records_process_once(tmp_path, mgr, engine):  # noqa: F811
    app = make_apps(tmp_path, f"- {PID_FILE_SVC}\n")
    svc = svc_of(app, "web")
    mgr.start(app, svc)
    pid = mgr.status(app, svc).pid
    mgr._clear_record(("demo", "web"))  # thoth が初めて見る PID の状態にする

    with insert_together(engine, "service_process"):
        results = run_pair(lambda: mgr.status(app, svc))

    assert [(r.running, r.pid) for r in results] == [(True, pid)] * 2
    assert mgr._get_record(("demo", "web")).pid == pid


def test_concurrent_set_desired(mgr, engine):  # noqa: F811
    with insert_together(engine, "service_supervision"):
        run_pair(lambda: mgr.set_desired(("demo", "web"), True))
    with Session(engine) as s:
        assert s.get(ServiceSupervision, ("demo", "web")).desired is True


def test_adopt_does_not_overwrite_manual_stop(tmp_path, mgr, engine, monkeypatch):  # noqa: F811
    """監視が「記録なし・起動中」と判断した直後に手動停止されても、停止の意思を残す。"""
    app = make_apps(tmp_path, f"- {PID_FILE_SVC}\n")
    svc = svc_of(app, "web")
    mgr.start(app, svc)
    with Session(engine) as s:
        s.delete(s.get(ServiceSupervision, ("demo", "web")))
        s.commit()

    from thoth.process import supervisor

    load = supervisor._load

    def load_then_stop(eng, key):
        state = load(eng, key)
        mgr.set_desired(key, False)
        return state

    monkeypatch.setattr(supervisor, "_load", load_then_stop)
    assert Supervisor(engine, None, mgr).step(app, svc) == "adopt"
    with Session(engine) as s:
        assert s.get(ServiceSupervision, ("demo", "web")).desired is False
