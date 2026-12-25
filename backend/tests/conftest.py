"""全テスト共通の設定。開発者の環境（設定ファイル・環境変数）からテストを分離する（#103）。"""

import json

import pytest

from thoth.api import deps

_CACHED = (
    deps.get_config,
    deps.get_engine,
    deps.get_registry_holder,
    deps.get_process_manager,
    deps.get_resource_collector,
    deps.get_ai_analyzer,
    deps.get_issue_creator,
    deps.get_caffeinate_manager,
)


def _clear_caches() -> None:
    for f in _CACHED:
        f.cache_clear()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path_factory, monkeypatch):
    """テスト用の一時 config.yaml を使い、開発者の config.yaml / apps.yaml / DB / ログを参照しない。

    frontend.port は指定せず既定（3900）。テストが送る Origin と一致させるため。
    """
    root = tmp_path_factory.mktemp("thoth-env")
    apps = root / "apps.yaml"
    apps.write_text("apps: []\n", encoding="utf-8")
    config = root / "config.yaml"
    config.write_text(
        # JSON は YAML として読めるので、パスのエスケープを json に任せる
        json.dumps(
            {
                "apps": {"path": str(apps)},
                "db": {"path": str(root / "thoth.db")},
                "log": {"dir": str(root / "logs")},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("THOTH_CONFIG", str(config))
    for name in ("LAN_IP", "TAILSCALE_IP", "THOTH_SLACK_WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)
    _clear_caches()
    yield
    _clear_caches()
