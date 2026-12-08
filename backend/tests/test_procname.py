"""backend のプロセス名（#82）。"""

import logging
import sys
import types

import pytest

from thoth.procname import apply_process_name, resolve_process_name


@pytest.fixture
def dotenv(tmp_path):
    return tmp_path / ".env"


@pytest.fixture
def titles(monkeypatch):
    out: list[str] = []
    monkeypatch.setitem(sys.modules, "setproctitle", types.SimpleNamespace(setproctitle=out.append))
    return out


def test_default_name(dotenv):
    assert resolve_process_name({}, dotenv) == "thoth-backend"


def test_env_wins_over_dotenv(dotenv):
    dotenv.write_text('BACKEND_PROCESS_NAME="from-file" # comment\n', encoding="utf-8")
    assert resolve_process_name({}, dotenv) == "from-file"
    assert resolve_process_name({"BACKEND_PROCESS_NAME": "from-env"}, dotenv) == "from-env"


def test_empty_disables(dotenv, titles):
    assert resolve_process_name({"BACKEND_PROCESS_NAME": ""}, dotenv) is None
    dotenv.write_text("BACKEND_PROCESS_NAME=\n", encoding="utf-8")
    assert resolve_process_name({}, dotenv) is None
    for line in ("BACKEND_PROCESS_NAME=   # comment\n", "BACKEND_PROCESS_NAME=#c\n"):
        dotenv.write_text(line, encoding="utf-8")
        assert resolve_process_name({}, dotenv) is None
    apply_process_name({}, dotenv)
    assert titles == []


def test_apply_sets_title(dotenv, titles):
    apply_process_name({}, dotenv)
    assert titles == ["thoth-backend"]


def test_missing_setproctitle_only_warns(dotenv, monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "setproctitle", None)  # import が ImportError になる
    with caplog.at_level(logging.WARNING):
        apply_process_name({}, dotenv)
    assert "uv sync" in caplog.text


def test_failure_does_not_raise(dotenv, monkeypatch, caplog):
    def boom(_name):
        raise RuntimeError("boom")

    monkeypatch.setitem(sys.modules, "setproctitle", types.SimpleNamespace(setproctitle=boom))
    with caplog.at_level(logging.WARNING):
        apply_process_name({}, dotenv)
    assert "プロセス名を設定できませんでした" in caplog.text
