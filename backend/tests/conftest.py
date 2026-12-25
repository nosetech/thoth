"""全テスト共通の設定。開発者の環境（設定ファイル・環境変数）からテストを分離する（#103）。"""

import json

import pytest

from thoth import procname
from thoth.api import deps
from thoth.notify import slack

# deps の lru_cache は追加されても漏れないように属性から集める
_CACHED = tuple(f for f in vars(deps).values() if hasattr(f, "cache_clear"))


def _clear_caches() -> None:
    for f in _CACHED:
        f.cache_clear()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path_factory, monkeypatch):
    """開発者の config.yaml / apps.yaml / DB / ログ / .env / launchd を参照しない。

    frontend.port は指定せず既定（3900）。テストが送る Origin と一致させるため。
    instance は launchd のラベルと PID ファイル名が開発者の thoth と重ならない値にする。
    """
    root = tmp_path_factory.mktemp("thoth-env")
    apps = root / "apps.yaml"
    apps.write_text("apps: []\n", encoding="utf-8")
    config = root / "config.yaml"
    config.write_text(
        # JSON は YAML として読めるので、パスのエスケープを json に任せる
        json.dumps(
            {
                "instance": "pytest",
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
    # DOTENV_PATH は関数の既定引数に束縛済みなので、読み込み関数の側で無いものとして扱う
    read_dotenv = slack.read_dotenv

    def read_dotenv_except_repo(path):
        return {} if path == slack.DOTENV_PATH else read_dotenv(path)

    monkeypatch.setattr(slack, "read_dotenv", read_dotenv_except_repo)
    monkeypatch.setattr(procname, "read_dotenv", read_dotenv_except_repo)
    _clear_caches()
    yield
    _clear_caches()
