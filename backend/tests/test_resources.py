import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_process import engine, make_apps  # noqa: F401  (fixture 再利用)

from thoth.api.deps import (
    get_engine,
    get_process_manager,
    get_registry_holder,
    get_resource_collector,
)
from thoth.config import ConfigError, parse_config
from thoth.db.models import ResourceSample
from thoth.main import app as fastapi_app
from thoth.process.manager import ProcessManager
from thoth.resources.collector import (
    ResourceCollector,
    TreeSampler,
    children_map,
    purge_old,
    tree_pids,
)

# 子を 2 つ持ち、CPU を使い続けるプロセスツリー
BUSY_TREE = (
    "import subprocess, sys, time\n"
    "kids = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])"
    " for _ in range(2)]\n"
    "end = time.time() + 60\n"
    "while time.time() < end:\n"
    "    pass\n"
)


class FakeHolder:
    def __init__(self, apps):
        app_list = apps

        class Reg:
            apps = app_list

            def get(self, i):
                return next((a for a in app_list if a.id == i), None)

        self.registry = self.monitored = Reg()


def test_config_resources():
    c = parse_config({})
    assert (c.resources.interval, c.resources.retention_days) == (30, 7)
    c = parse_config({"resources": {"interval": 5, "retention_days": 1}})
    assert (c.resources.interval, c.resources.retention_days) == (5, 1)
    for bad in ({"interval": 4}, {"interval": True}, {"retention_days": 0}, {"x": 1}):
        with pytest.raises(ConfigError):
            parse_config({"resources": bad})


def test_tree_pids_walks_descendants_once():
    children = {1: [2, 3], 2: [4], 4: [2]}  # 循環があっても止まる
    assert tree_pids(1, children) == [1, 2, 3, 4]
    assert tree_pids(9, children) == [9]


@pytest.fixture
def busy_tree():
    p = subprocess.Popen([sys.executable, "-c", BUSY_TREE], start_new_session=True)
    end = time.monotonic() + 5
    while time.monotonic() < end and len(tree_pids(p.pid, children_map())) < 3:
        time.sleep(0.05)
    yield p
    os.killpg(p.pid, 9)
    p.wait()


def test_sampler_sums_tree_and_computes_cpu(busy_tree):
    s = TreeSampler()
    key = ("demo", "web")
    first = s.sample(key, busy_tree.pid, children_map())
    assert first is not None
    assert first.cpu_percent is None  # 初回は前回値が無い
    assert first.num_procs == 3
    assert first.rss_bytes > 0
    time.sleep(0.5)
    second = s.sample(key, busy_tree.pid, children_map())
    assert second is not None and second.cpu_percent is not None
    assert 30 < second.cpu_percent < 250  # 1 コアを回し続けている（1 コア = 100%）


def test_sampler_returns_none_for_missing_root():
    s = TreeSampler()
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert s.sample(("a", "b"), p.pid, {}) is None


def test_purge_old(engine):  # noqa: F811
    now = datetime.now(UTC)
    with Session(engine) as ses:
        for days in (0, 10):
            ses.add(
                ResourceSample(
                    app_id="demo",
                    service_id="web",
                    pid=1,
                    cpu_percent=1.0,
                    rss_bytes=1,
                    num_procs=1,
                    sampled_at=now - timedelta(days=days),
                )
            )
        ses.commit()
    assert purge_old(engine, 7, now) == 1


def test_collect_and_api(tmp_path, engine):  # noqa: F811
    mgr = ProcessManager(engine, tmp_path / "logs", settle=0.3)
    script = tmp_path / "busy.py"
    script.write_text(BUSY_TREE, encoding="utf-8")
    app = make_apps(
        tmp_path,
        f"- {{id: web, kind: process, start: ['{sys.executable}', '{script}']}}\n"
        "- {id: idle, kind: process, start: [sleep, '60']}\n"
        "- {id: job, kind: scheduled, launchd_label: com.example.job}\n",
    )
    holder = FakeHolder([app])
    collector = ResourceCollector(engine, holder, mgr, interval=5, retention_days=7)

    fastapi_app.dependency_overrides[get_engine] = lambda: engine
    fastapi_app.dependency_overrides[get_process_manager] = lambda: mgr
    fastapi_app.dependency_overrides[get_registry_holder] = lambda: holder
    fastapi_app.dependency_overrides[get_resource_collector] = lambda: collector
    try:
        c = TestClient(fastapi_app)
        body = c.get("/api/resources").json()
        assert body["collector"]["interval"] == 5
        assert body["collector"]["last_run_at"] is None
        states = {s["service_id"]: s["state"] for s in body["services"]}
        assert states == {"web": "stopped", "idle": "stopped"}  # scheduled は出さない

        mgr.start(app, app.services[0])
        pid = mgr.status(app, app.services[0]).pid
        end = time.monotonic() + 5
        while time.monotonic() < end and len(tree_pids(pid, children_map())) < 3:
            time.sleep(0.05)
        by = {s["service_id"]: s for s in c.get("/api/resources").json()["services"]}
        assert by["web"]["state"] == "pending" and by["web"]["pid"] == pid

        collector.collect()
        time.sleep(0.5)
        run = collector.collect()
        assert run.services == 1 and run.duration_ms >= 0

        body = c.get("/api/resources").json()
        assert body["collector"]["last_duration_ms"] == run.duration_ms
        web = next(s for s in body["services"] if s["service_id"] == "web")
        assert web["state"] == "ok"
        assert web["num_procs"] == 3
        assert web["cpu_percent"] > 30
        assert web["rss_bytes"] > 0

        hist = c.get("/api/resources/demo/web/history").json()
        assert len(hist) == 2 and hist[1]["cpu_percent"] is None
        assert c.get("/api/resources/demo/web/history?limit=1").json()[0] == hist[0]
        assert c.get("/api/resources/demo/job/history").status_code == 404
        assert c.get("/api/resources/demo/web/history?limit=0").status_code == 422

        mgr.stop(app, app.services[0])
        collector.collect()
        with Session(engine) as ses:
            assert len(ses.scalars(select(ResourceSample)).all()) == 2  # 停止後は保存しない
        by = {s["service_id"]: s for s in c.get("/api/resources").json()["services"]}
        assert by["web"]["state"] == "stopped" and by["web"]["cpu_percent"] is None
    finally:
        fastapi_app.dependency_overrides.clear()


def test_unreadable_and_failure_are_reported(tmp_path, engine, monkeypatch):  # noqa: F811
    mgr = ProcessManager(engine, tmp_path / "logs", settle=0.3)
    app = make_apps(tmp_path, "- {id: idle, kind: process, start: [sleep, '60']}\n")
    holder = FakeHolder([app])
    collector = ResourceCollector(engine, holder, mgr, interval=5, retention_days=7)
    fastapi_app.dependency_overrides[get_engine] = lambda: engine
    fastapi_app.dependency_overrides[get_process_manager] = lambda: mgr
    fastapi_app.dependency_overrides[get_registry_holder] = lambda: holder
    fastapi_app.dependency_overrides[get_resource_collector] = lambda: collector
    try:
        c = TestClient(fastapi_app)
        mgr.start(app, app.services[0])
        # 本体を読めない（権限など）→ 収集待ちではなく unavailable
        monkeypatch.setattr("thoth.resources.collector._measure", lambda pid: None)
        collector.collect()
        body = c.get("/api/resources").json()
        assert body["services"][0]["state"] == "unavailable"
        assert body["collector"]["last_error_at"] is None
        monkeypatch.undo()
        collector.collect()
        assert c.get("/api/resources").json()["services"][0]["state"] == "ok"

        # 停止要求後に終わった収集は保存しない
        collector._stopping = True
        collector.collect()
        with Session(engine) as ses:
            assert len(ses.scalars(select(ResourceSample)).all()) == 1
        mgr.stop(app, app.services[0])
    finally:
        fastapi_app.dependency_overrides.clear()


def test_loop_records_last_error(tmp_path, engine, monkeypatch):  # noqa: F811
    import asyncio

    mgr = ProcessManager(engine, tmp_path / "logs", settle=0.3)
    collector = ResourceCollector(engine, FakeHolder([]), mgr, interval=5, retention_days=7)

    def boom():
        raise RuntimeError("x")

    monkeypatch.setattr(collector, "collect", boom)

    async def run():
        collector.start()
        await asyncio.sleep(0.2)
        await collector.stop()

    asyncio.run(run())
    assert collector.last_error_at is not None


def _add_samples(eng, start, count, step, cpu=10.0, rss=100):
    with Session(eng) as ses:
        for i in range(count):
            ses.add(
                ResourceSample(
                    app_id="demo",
                    service_id="web",
                    pid=1,
                    cpu_percent=None if i == 0 else cpu + i,
                    rss_bytes=rss + i,
                    num_procs=1 + i % 3,
                    sampled_at=start + timedelta(seconds=step * i),
                )
            )
        ses.commit()


def test_downsample_moves_old_samples_into_rollups(engine):  # noqa: F811
    from thoth.db.models import ResourceRollup
    from thoth.resources.downsample import downsample, floor_bucket, purge_rollups

    now = datetime.now(UTC)
    start = floor_bucket(now - timedelta(hours=30))
    _add_samples(engine, start, 20, 30)  # 10 分ぶん（5 分バケット 2 つ）
    _add_samples(engine, now - timedelta(minutes=10), 5, 30)  # 直近は残す
    assert downsample(engine, 24, now) == 20
    with Session(engine) as ses:
        assert len(ses.scalars(select(ResourceSample)).all()) == 5
        rolls = ses.scalars(select(ResourceRollup).order_by(ResourceRollup.bucket_start)).all()
    assert [r.samples for r in rolls] == [10, 10]
    assert rolls[0].cpu_samples == 9 and rolls[0].cpu_max == 19.0  # 先頭の None は平均に入れない
    assert downsample(engine, 24, now) == 0  # 再実行しても変わらない
    assert purge_rollups(engine, 1, now) == 2  # 30 時間前は保持期間（1 日）を過ぎている


def test_series_periods_and_gaps(tmp_path, engine):  # noqa: F811
    from thoth.resources.downsample import downsample

    mgr = ProcessManager(engine, tmp_path / "logs", settle=0.3)
    app = make_apps(tmp_path, "- {id: web, kind: process, start: [sleep, '60']}\n")
    holder = FakeHolder([app])
    collector = ResourceCollector(engine, holder, mgr, interval=30, retention_days=7)
    now = datetime.now(UTC)
    _add_samples(engine, now - timedelta(days=3), 40, 30)  # 3 日前（間引かれる）
    _add_samples(engine, now - timedelta(minutes=30), 40, 30)
    downsample(engine, 24, now)
    fastapi_app.dependency_overrides[get_engine] = lambda: engine
    fastapi_app.dependency_overrides[get_registry_holder] = lambda: holder
    fastapi_app.dependency_overrides[get_resource_collector] = lambda: collector
    try:
        c = TestClient(fastapi_app)
        h1 = c.get("/api/resources/demo/web/series").json()  # 既定は 1 時間
        assert h1["range"] == "1h" and h1["resolution_seconds"] == 30 and not h1["aggregated"]
        assert len(h1["points"]) == 40 and h1["points"][0]["cpu_avg"] is None
        assert h1["stats"]["cpu"]["max"] == 49.0

        h24 = c.get("/api/resources/demo/web/series?range=24h").json()
        assert h24["resolution_seconds"] == 300 and h24["aggregated"]
        assert 3 <= len(h24["points"]) <= 5 and h24["stats"]["samples"] == 40

        d7 = c.get("/api/resources/demo/web/series?range=7d").json()
        assert d7["resolution_seconds"] == 3600
        assert d7["stats"]["samples"] == 80  # 3 日前の間引き済みデータも含む
        assert d7["stats"]["cpu"]["max"] == 49.0 and d7["stats"]["cpu"]["min"] == 11.0
        assert len(d7["points"]) <= 4

        assert c.get("/api/resources/demo/web/series?range=2h").status_code == 422
        assert c.get("/api/resources/demo/nope/series").status_code == 404
    finally:
        fastapi_app.dependency_overrides.clear()


def test_downsample_merges_into_existing_rollup_and_series_dedupes(engine):  # noqa: F811
    from thoth.db.models import ResourceRollup
    from thoth.resources.downsample import downsample, floor_bucket
    from thoth.resources.series import build_series

    now = datetime.now(UTC)
    start = floor_bucket(now - timedelta(hours=30))
    _add_samples(engine, start, 5, 30, cpu=10.0)  # 同じバケットの前半
    assert downsample(engine, 24, now) == 5
    _add_samples(engine, start + timedelta(seconds=150), 5, 30, cpu=20.0)  # 後半（足し込み）
    assert downsample(engine, 24, now) == 5
    with Session(engine) as ses:
        rolls = ses.scalars(select(ResourceRollup)).all()
    assert len(rolls) == 1 and rolls[0].samples == 10 and rolls[0].cpu_samples == 8

    # 間引きと重なって同じバケットが生データにも残っていても二重に数えない
    _add_samples(engine, start, 3, 30)
    s = build_series(engine, "demo", "web", "7d", now)
    assert s["stats"]["samples"] == 10
