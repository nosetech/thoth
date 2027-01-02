"""dist/scripts/migrate.sh のテスト（一時ディレクトリに旧・新の展開先を組み立てて実行する）。"""

import os
import shutil
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
MIGRATE = REPO / "dist" / "scripts" / "migrate.sh"

pytestmark = pytest.mark.skipif(shutil.which("uv") is None, reason="uv が必要")

APPS_YAML = """\
apps:
  - id: sample
    name: Sample
    workdir: /tmp
    services:
      - id: web
        kind: process
        start: [/bin/sleep, "1000"]
"""


def _head_revision() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from thoth.db.migrate import MIGRATIONS_DIR

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    assert head is not None
    return head


def _make_deploy(root: Path, with_scripts: bool) -> Path:
    root.mkdir()
    (root / "config").mkdir()
    backend = root / "backend"
    backend.mkdir()
    for name in ("pyproject.toml", "uv.lock", "thoth"):
        (backend / name).symlink_to(BACKEND / name)
    if with_scripts:
        (root / "scripts").mkdir()
        shutil.copy(MIGRATE, root / "scripts" / "migrate.sh")
        shutil.copy(REPO / "dist" / "config" / "config.yaml.example", root / "config")
    return root


def _make_db(path: Path, revision: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
    con.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
    con.execute("CREATE TABLE t (v TEXT)")
    con.execute("INSERT INTO t VALUES ('hello')")
    con.commit()
    con.close()


@pytest.fixture
def deploys(tmp_path: Path) -> tuple[Path, Path]:
    old = _make_deploy(tmp_path / "old", with_scripts=False)
    new = _make_deploy(tmp_path / "new", with_scripts=True)
    (old / "config" / "config.yaml").write_text("instance: old\n", encoding="utf-8")
    (old / "config" / "apps.yaml").write_text(APPS_YAML, encoding="utf-8")
    _make_db(old / "data" / "thoth.db", _head_revision())
    env = old / ".env"
    env.write_text(
        "LAN_IP=192.168.1.10\nTHOTH_SLACK_WEBHOOK_URL=https://hooks.slack.com/services/SECRET\n",
        encoding="utf-8",
    )
    env.chmod(0o600)
    (old / "logs" / "apps").mkdir(parents=True)
    (old / "logs" / "backend.log").write_text("log", encoding="utf-8")
    (old / "logs" / "apps" / "sample.web.log").write_text("app log", encoding="utf-8")
    (old / "logs" / "thoth.old.backend.pid").write_text("12345", encoding="utf-8")
    return old, new


def _run(new: Path, *args: str | Path) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "UV_PROJECT_ENVIRONMENT": str(BACKEND / ".venv"),
        "UV_NO_SYNC": "1",
        "HOME": str(new.parent),  # launchd の登録有無の案内を実環境に依存させない
    }
    env.pop("VIRTUAL_ENV", None)
    env.pop("THOTH_CONFIG", None)
    return subprocess.run(
        [str(new / "scripts" / "migrate.sh"), *map(str, args)],
        capture_output=True,
        text=True,
        env=env,
    )


def _value(db: Path) -> str:
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT v FROM t").fetchone()[0]
    finally:
        con.close()


def test_migrates_config_apps_db_env(deploys):
    old, new = deploys
    r = _run(new, old)
    assert r.returncode == 0, r.stderr
    assert (new / "config" / "config.yaml").read_text(encoding="utf-8") == "instance: old\n"
    assert (new / "config" / "apps.yaml").read_text(encoding="utf-8") == APPS_YAML
    assert _value(new / "data" / "thoth.db") == "hello"
    assert (new / ".env").read_text(encoding="utf-8").startswith("LAN_IP=192.168.1.10\n")
    assert not (new / "logs").exists()  # --with-logs なしでは引き継がない
    assert (old / "config" / "config.yaml").exists()  # 旧は変更しない
    assert "並行稼働" in r.stderr  # ポート等の衝突警告
    assert "SECRET" not in r.stdout + r.stderr  # Webhook URL を出力しない


def test_env_keeps_permission(deploys):
    old, new = deploys
    assert _run(new, old).returncode == 0
    assert stat.S_IMODE((new / ".env").stat().st_mode) == 0o600


def test_apps_d(deploys):
    old, new = deploys
    (old / "config" / "apps.yaml").unlink()
    (old / "config" / "apps.d").mkdir()
    (old / "config" / "apps.d" / "10-sample.yaml").write_text(APPS_YAML, encoding="utf-8")
    (old / "config" / "apps.d" / "README.txt").write_text("x", encoding="utf-8")
    r = _run(new, old)
    assert r.returncode == 0, r.stderr
    assert (new / "config" / "apps.d" / "10-sample.yaml").read_text(encoding="utf-8") == APPS_YAML
    assert not (new / "config" / "apps.d" / "README.txt").exists()
    assert not (new / "config" / "apps.yaml").exists()


def test_apps_path_relative(deploys):
    old, new = deploys
    (old / "config" / "config.yaml").write_text(
        "instance: old\napps:\n  path: ../myapps/apps.yaml\n", encoding="utf-8"
    )
    (old / "myapps").mkdir()
    shutil.move(old / "config" / "apps.yaml", old / "myapps" / "apps.yaml")
    r = _run(new, old)
    assert r.returncode == 0, r.stderr
    assert "既定以外" in r.stdout
    assert (new / "myapps" / "apps.yaml").read_text(encoding="utf-8") == APPS_YAML


def test_apps_path_absolute_shared(deploys, tmp_path):
    old, new = deploys
    shared = tmp_path / "shared" / "apps.yaml"
    shared.parent.mkdir()
    shared.write_text(APPS_YAML, encoding="utf-8")
    (old / "config" / "config.yaml").write_text(
        f"instance: old\napps:\n  path: {shared}\n", encoding="utf-8"
    )
    r = _run(new, old)
    assert r.returncode == 0, r.stderr
    assert "同じアプリ定義を参照" in r.stdout
    assert not (new / "config" / "apps.yaml").exists()


def test_with_logs(deploys):
    old, new = deploys
    r = _run(new, old, "--with-logs")
    assert r.returncode == 0, r.stderr
    assert (new / "logs" / "backend.log").read_text(encoding="utf-8") == "log"
    assert (new / "logs" / "apps" / "sample.web.log").read_text(encoding="utf-8") == "app log"
    assert not (new / "logs" / "thoth.old.backend.pid").exists()


def test_skips_existing_and_is_idempotent(deploys):
    old, new = deploys
    (new / "config" / "config.yaml").write_text("instance: keep\n", encoding="utf-8")
    r = _run(new, old)
    assert r.returncode == 0, r.stderr
    assert (new / "config" / "config.yaml").read_text(encoding="utf-8") == "instance: keep\n"
    assert "スキップ" in r.stdout
    r = _run(new, old)
    assert r.returncode == 0, r.stderr
    assert not list(new.rglob("*.bak-*"))


def test_force_backs_up(deploys):
    old, new = deploys
    (new / "config" / "config.yaml").write_text("instance: keep\n", encoding="utf-8")
    r = _run(new, old, "--force")
    assert r.returncode == 0, r.stderr
    assert (new / "config" / "config.yaml").read_text(encoding="utf-8") == "instance: old\n"
    backups = list((new / "config").glob("config.yaml.bak-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "instance: keep\n"


def test_invalid_yaml_stops(deploys):
    old, new = deploys
    (old / "config" / "config.yaml").write_text("unknown_key: 1\n", encoding="utf-8")
    r = _run(new, old)
    assert r.returncode != 0
    assert not (new / "config" / "config.yaml").exists()
    assert not (new / "data").exists()


def test_too_new_schema_stops(deploys):
    old, new = deploys
    _make_db(old / "data" / "thoth.db", "ffffffffffff")
    r = _run(new, old)
    assert r.returncode != 0
    assert "対応していません" in r.stderr
    assert not (new / "data" / "thoth.db").exists()
    assert not (new / "config" / "config.yaml").exists()  # 失敗時は何も書き込まない
    assert not (new / ".env").exists()


def test_older_schema_is_copied(deploys):
    old, new = deploys
    _make_db(old / "data" / "thoth.db", "0001")
    r = _run(new, old)
    assert r.returncode == 0, r.stderr
    assert "自動で最新へ更新" in r.stdout
    assert _value(new / "data" / "thoth.db") == "hello"


def test_same_dir_stops(deploys):
    _, new = deploys
    r = _run(new, new)
    assert r.returncode != 0
    assert "同じ" in r.stderr


def test_config_hint_from_examples(deploys):
    old, new = deploys
    (old / "config" / "config.yaml.example").write_text(
        "instance: default\nbackend:\n  port: 8900\nremoved_section:\n  x: 1\n", encoding="utf-8"
    )
    r = _run(new, old)
    assert r.returncode == 0, r.stderr
    assert "追加された項目(未設定なら既定値): ai.timeout" in r.stdout
    assert "無くなった項目: removed_section" in r.stdout
    assert "backend.port" not in r.stdout


def test_force_backs_up_db_with_wal(deploys):
    old, new = deploys
    _make_db(new / "data" / "thoth.db", _head_revision())
    (new / "data" / "thoth.db-wal").write_text("wal", encoding="utf-8")
    (new / "data" / "thoth.db-shm").write_text("shm", encoding="utf-8")
    r = _run(new, old, "--force")
    assert r.returncode == 0, r.stderr
    backups = sorted(p.name for p in (new / "data").glob("thoth.db.bak-*"))
    assert len(backups) == 3  # DB 本体と -wal / -shm を同じ名前で退避する
    assert any(b.endswith("-wal") for b in backups) and any(b.endswith("-shm") for b in backups)
    assert not (new / "data" / "thoth.db-wal").exists()


def test_absolute_db_path_same_file_stops_before_writing(deploys, tmp_path):
    old, new = deploys
    shared = tmp_path / "shared.db"
    _make_db(shared, _head_revision())
    (old / "config" / "config.yaml").write_text(f"db:\n  path: {shared}\n", encoding="utf-8")
    r = _run(new, old)
    assert r.returncode != 0
    assert "同じファイル" in r.stderr
    assert not (new / "config" / "config.yaml").exists()
    assert not (new / ".env").exists()


def test_unreadable_old_db_stops(deploys):
    old, new = deploys
    (old / "data" / "thoth.db").write_bytes(b"not a sqlite database" * 100)
    r = _run(new, old)
    assert r.returncode != 0
    assert "読み取れません" in r.stderr
    assert not (new / "config" / "config.yaml").exists()


def test_new_running_stops(deploys):
    old, new = deploys
    (new / "logs").mkdir()
    (new / "logs" / "thoth.old.backend.pid").write_text(str(os.getpid()), encoding="utf-8")
    r = _run(new, old)
    assert r.returncode != 0
    assert "起動中" in r.stderr
    assert not (new / "config" / "config.yaml").exists()


def test_skipped_config_has_no_same_value_warning(deploys):
    old, new = deploys
    (new / "config" / "config.yaml").write_text("instance: keep\n", encoding="utf-8")
    r = _run(new, old)
    assert r.returncode == 0, r.stderr
    assert "並行稼働" not in r.stderr


@pytest.mark.parametrize("extra", [(), ("--with-logs", "--force")])
def test_carries_over_bind_mode(deploys, extra):
    old, new = deploys
    (old / "logs").mkdir(exist_ok=True)
    (old / "logs" / "thoth.default.bind_mode").write_text("lan\n", encoding="utf-8")
    r = _run(new, old, *extra)
    assert r.returncode == 0, r.stderr
    assert (new / "logs" / "thoth.default.bind_mode").read_text(encoding="utf-8") == "lan\n"
    assert not list((new / "logs").glob("*.bak-*"))
