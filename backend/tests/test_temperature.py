"""PC の CPU・GPU 温度の収集・API・通知（#95）。macmon は実行せず、コマンド実行をモックする。"""

import asyncio
import json
import subprocess
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from thoth.api.deps import get_config, get_engine, get_temperature_monitor
from thoth.apps.registry import AppRegistry
from thoth.config import ConfigError, NotifyConfig, TemperatureConfig, parse_config
from thoth.db.migrate import upgrade_db
from thoth.db.models import HostTemperatureRollup, HostTemperatureSample
from thoth.db.session import create_db_engine
from thoth.main import app as fastapi_app
from thoth.notify.notifier import Notifier
from thoth.resources import temperature as temp
from thoth.resources.temperature import MacmonSensor, Reading, TemperatureMonitor, parse_macmon
from thoth.resources.temperature_store import (
    build_temperature_series,
    downsample_temperature,
    purge_temperature,
)

LINE = json.dumps({"temp": {"cpu_temp_avg": 51.26, "gpu_temp_avg": 44.0}, "cpu_power": 1.0})


@pytest.fixture
def engine(tmp_path):
    eng = create_db_engine(tmp_path / "t.db")
    upgrade_db(eng)
    yield eng
    eng.dispose()


def add(engine, sensor, celsius, at=None):
    with Session(engine) as s:
        s.add(
            HostTemperatureSample(
                sensor=sensor, celsius=celsius, sampled_at=at or datetime.now(UTC)
            )
        )
        s.commit()


# --- 取得 ---


def test_parse_macmon():
    assert parse_macmon(f"{LINE}\n").values == {"cpu": 51.3, "gpu": 44.0}


@pytest.mark.parametrize("gpu", [None, 0, "40", True, 999])
def test_parse_macmon_gpu_unreadable(gpu):
    line = json.dumps({"temp": {"cpu_temp_avg": 50, "gpu_temp_avg": gpu}})
    assert parse_macmon(line).values == {"cpu": 50.0}


@pytest.mark.parametrize(
    "out", ["", "not json", "{}", "[]", '{"temp": 1}', '{"temp": {"cpu_temp_avg": null}}']
)
def test_parse_macmon_invalid(out):
    r = parse_macmon(out)
    assert r.values == {} and r.problem == "invalid"


def fake_run(monkeypatch, *, stdout="", returncode=0, exc=None):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if exc:
            raise exc
        return SimpleNamespace(stdout=stdout, stderr="boom", returncode=returncode)

    monkeypatch.setattr(temp.subprocess, "run", run)
    monkeypatch.setattr(temp, "find_command", lambda c: "/opt/homebrew/bin/macmon")
    return calls


def test_macmon_sensor_runs_without_shell_or_secrets(monkeypatch):
    monkeypatch.setenv("THOTH_SLACK_WEBHOOK_URL", "secret")
    calls = fake_run(monkeypatch, stdout=LINE)
    assert MacmonSensor().read().values["cpu"] == 51.3
    argv, kwargs = calls[0]
    assert argv == ["/opt/homebrew/bin/macmon", "pipe", "-s", "1"]
    assert not kwargs.get("shell") and kwargs["timeout"] > 0
    assert "THOTH_SLACK_WEBHOOK_URL" not in kwargs["env"]


@pytest.mark.parametrize(
    "kwargs",
    [{"exc": subprocess.TimeoutExpired("macmon", 1)}, {"exc": OSError()}, {"returncode": 1}],
)
def test_macmon_sensor_failed(monkeypatch, kwargs):
    fake_run(monkeypatch, **kwargs)
    assert MacmonSensor().read() == Reading(problem="failed")


def test_macmon_sensor_not_installed(monkeypatch):
    monkeypatch.setattr(temp, "find_command", lambda c: None)
    assert MacmonSensor().read() == Reading(problem="not_found")


def test_find_command_searches_homebrew_dirs(tmp_path, monkeypatch):
    # launchd の限定された PATH でも Homebrew の置き場所から見つける
    exe = tmp_path / "macmon"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setattr(temp, "FALLBACK_DIRS", (str(tmp_path),))
    assert temp.find_command("macmon") == str(exe)
    assert temp.find_command(str(exe)) == str(exe)
    assert temp.find_command(str(tmp_path / "nope")) is None


# --- 収集・間引き ---


class FakeSensor:
    name = "macmon"

    def __init__(self, reading):
        self.reading = reading

    def read(self):
        return self.reading


def make_monitor(engine, reading, **kw):
    args = {"enabled": True, "interval": 30, "retention_days": 7, "raw_retention_hours": 24}
    return TemperatureMonitor(engine, FakeSensor(reading), **{**args, **kw})


def rows(engine, model=HostTemperatureSample):
    with Session(engine) as s:
        return s.scalars(select(model)).all()


def test_collect_saves_values(engine):
    make_monitor(engine, Reading({"cpu": 50.0, "gpu": 40.0})).collect()
    assert {(r.sensor, r.celsius) for r in rows(engine)} == {("cpu", 50.0), ("gpu", 40.0)}


def test_collect_unavailable_saves_nothing(engine):
    m = make_monitor(engine, Reading(problem="not_found"))
    assert m.collect().reading.problem == "not_found"
    assert rows(engine) == []


def test_downsample_purge_and_series(engine):
    now = datetime(2027, 1, 2, 12, 2, tzinfo=UTC)
    old = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    for i, v in enumerate((50.0, 60.0)):
        add(engine, "cpu", v, old + timedelta(seconds=30 * i))
    add(engine, "cpu", 70.0, now - timedelta(minutes=1))
    assert downsample_temperature(engine, 24, now) == 2
    (roll,) = rows(engine, HostTemperatureRollup)
    assert (roll.samples, roll.celsius_avg, roll.celsius_min, roll.celsius_max) == (2, 55, 50, 60)

    week = build_temperature_series(engine, ("cpu", "gpu"), "7d", now)
    cpu, gpu = week["sensors"]
    assert [p["max"] for p in cpu["points"]] == [60.0, 70.0]
    assert cpu["stats"] == {"avg": 60.0, "min": 50.0, "max": 70.0}
    assert gpu["points"] == [] and gpu["stats"]["avg"] is None
    hour = build_temperature_series(engine, ("cpu",), "1h", now)
    assert [p["avg"] for p in hour["sensors"][0]["points"]] == [70.0]

    purge_temperature(engine, 1, now)
    assert rows(engine, HostTemperatureRollup) == [] and len(rows(engine)) == 1


def test_rollup_merges_and_overlap_is_not_counted_twice(engine):
    now = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
    old = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    add(engine, "cpu", 50.0, old)
    downsample_temperature(engine, 24, now)
    add(engine, "cpu", 70.0, old + timedelta(seconds=30))
    # 間引きの途中で読んだ場合と同じく、同じ区間が集約と生データの両方にある
    week = build_temperature_series(engine, ("cpu",), "7d", now)
    assert week["sensors"][0]["stats"] == {"avg": 50.0, "min": 50.0, "max": 50.0}
    downsample_temperature(engine, 24, now)
    (roll,) = rows(engine, HostTemperatureRollup)
    assert (roll.samples, roll.celsius_avg, roll.celsius_max) == (2, 60, 70)


def test_disabled_monitor_still_purges_and_stops(engine):
    add(engine, "cpu", 50.0, datetime.now(UTC) - timedelta(days=30))
    m = make_monitor(engine, Reading({"cpu": 60.0}), enabled=False)

    async def run():
        m.start()
        for _ in range(500):
            if not rows(engine):
                break
            await asyncio.sleep(0.01)
        await m.stop()

    asyncio.run(run())
    assert rows(engine) == [] and rows(engine, HostTemperatureRollup) == []
    assert m.latest is None


# --- API ---


def get(engine, monitor, path):
    fastapi_app.dependency_overrides[get_engine] = lambda: engine
    fastapi_app.dependency_overrides[get_temperature_monitor] = lambda: monitor
    fastapi_app.dependency_overrides[get_config] = lambda: parse_config(
        {"temperature": {"warn_celsius": 60, "critical_celsius": 80}}
    )
    try:
        return TestClient(fastapi_app).get(path)
    finally:
        fastapi_app.dependency_overrides.clear()


def test_api_current(engine):
    m = make_monitor(engine, Reading({"cpu": 80.0}))
    assert get(engine, m, "/api/temperature").json()["status"] == "pending"
    m.collect()
    body = get(engine, m, "/api/temperature").json()
    assert body["status"] == "ok" and body["warn_celsius"] == 60
    assert [(s["id"], s["celsius"], s["state"]) for s in body["sensors"]] == [
        ("cpu", 80.0, "critical"),
        ("gpu", None, "unavailable"),
    ]


def test_api_not_installed_and_disabled(engine):
    m = make_monitor(engine, Reading(problem="not_found"))
    m.collect()
    body = get(engine, m, "/api/temperature").json()
    assert body["reason"] == "not_found" and body["has_history"] is False
    add(engine, "cpu", 50.0)
    assert get(engine, m, "/api/temperature").json()["has_history"] is True
    assert body["status"] == "unavailable" and "brew install macmon" in body["hint"]
    off = make_monitor(engine, Reading(), enabled=False)
    assert get(engine, off, "/api/temperature").json()["status"] == "disabled"


def test_api_series(engine):
    add(engine, "cpu", 55.0)
    m = make_monitor(engine, Reading())
    body = get(engine, m, "/api/temperature/series").json()
    assert (body["range"], body["resolution_seconds"], body["aggregated"]) == ("1h", 30, False)
    assert body["sensors"][0]["points"][0]["avg"] == 55.0
    day = get(engine, m, "/api/temperature/series?range=24h").json()
    assert (day["resolution_seconds"], day["aggregated"]) == (300, True)
    assert get(engine, m, "/api/temperature/series?range=2h").status_code == 422


# --- 通知 ---


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def make_notifier(engine, *, clock=None, cfg=None):
    return Notifier(
        engine,
        SimpleNamespace(registry=AppRegistry(())),
        mgr=None,
        cfg=cfg or NotifyConfig(health=False, auto_restart=False, cooldown=600),
        webhook_url="https://example.invalid/hook",
        clock=clock or Clock(),
        temperature=TemperatureConfig(warn_celsius=80, critical_celsius=90),
    )


def step(engine, notifier, celsius):
    with Session(engine) as s:
        s.execute(delete(HostTemperatureSample))
        s.commit()
    add(engine, "cpu", celsius)
    return notifier.collect()


def test_notify_exceed_and_recover_with_hysteresis(engine):
    n = make_notifier(engine)
    assert step(engine, n, 60) == []
    (msg,) = step(engine, n, 81)
    assert "CPU 温度" in msg and "81.0℃" in msg and "80℃" in msg
    assert step(engine, n, 79) == []  # 閾値の 2℃ 下までは回復にしない
    assert step(engine, n, 81) == []
    (ok,) = step(engine, n, 77)
    assert "回復" in ok


def test_notify_escalates_to_critical(engine):
    n = make_notifier(engine)
    step(engine, n, 60)
    assert "注意" in step(engine, n, 85)[0]
    assert "危険" in step(engine, n, 92)[0]
    assert step(engine, n, 85) == []


def test_notify_cooldown_summarizes(engine):
    clock = Clock()
    n = make_notifier(engine, clock=clock)
    step(engine, n, 60)
    assert len(step(engine, n, 81)) == 1
    assert len(step(engine, n, 60)) == 1  # 回復
    assert step(engine, n, 81) == []  # 抑制
    assert step(engine, n, 60) == []  # 通知していない超過の回復は送らない
    clock.t += 601
    (summary,) = step(engine, n, 60)
    assert "1 回" in summary and "現在は回復" in summary and "60.0℃" in summary


def test_notify_recovery_after_suppressed_exceedance_is_summarized(engine):
    clock = Clock()
    n = make_notifier(engine, clock=clock)
    step(engine, n, 60)
    step(engine, n, 81)
    step(engine, n, 60)
    assert step(engine, n, 81) == []
    clock.t += 601
    msg = step(engine, n, 81)[0]
    assert "現在も超過" in msg and "81.0℃" in msg and "閾値 80℃" in msg
    assert "回復" in step(engine, n, 60)[0]


def test_notify_summary_after_level_drop_and_stale(engine):
    clock = Clock()
    n = make_notifier(engine, clock=clock)
    step(engine, n, 60)
    step(engine, n, 92)
    step(engine, n, 85)
    assert step(engine, n, 92) == []
    clock.t += 601
    msg = step(engine, n, 85)[0]
    assert "閾値未満に低下: 85.0℃" in msg and "超過: " not in msg

    step(engine, n, 92)  # 抑制期間明けの通知
    step(engine, n, 85)
    assert step(engine, n, 92) == []
    with Session(engine) as s:
        s.execute(delete(HostTemperatureSample))
        s.commit()
    clock.t += 601
    assert "現在値は不明" in n.collect()[0]


def test_notify_not_at_startup_and_can_be_disabled(engine):
    n = make_notifier(engine)
    assert step(engine, n, 95) == []  # 起動時点の超過
    assert step(engine, n, 95) == []
    off = make_notifier(
        engine, cfg=NotifyConfig(health=False, auto_restart=False, temperature=False)
    )
    step(engine, off, 60)
    assert step(engine, off, 95) == []


def test_notify_ignores_stale_values(engine):
    n = make_notifier(engine)
    add(engine, "cpu", 95, datetime.now(UTC) - timedelta(hours=1))
    assert n.collect() == []
    assert step(engine, n, 60) == []


# --- 設定 ---


def test_config_temperature():
    c = parse_config({})
    assert c.temperature == TemperatureConfig() and c.notify.temperature is True
    c = parse_config({"temperature": {"interval": 5, "command": "/x/macmon", "warn_celsius": 70.5}})
    assert (c.temperature.interval, c.temperature.warn_celsius) == (5, 70.5)


@pytest.mark.parametrize(
    "bad",
    [
        {"unknown": 1},
        {"enabled": "yes"},
        {"interval": 4},
        {"command": ""},
        {"warn_celsius": "80"},
        {"warn_celsius": 0},
        {"critical_celsius": 200},
        {"warn_celsius": 90, "critical_celsius": 80},
    ],
)
def test_config_temperature_invalid(bad):
    with pytest.raises(ConfigError):
        parse_config({"temperature": bad})
