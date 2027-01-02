"""起動スクリプトのプロセス名（#82）。

一時ディレクトリに展開先を組み立て、node / uv / npm などを記録用の偽物に差し替えて実行する
（運用のポート・インスタンスには触れない）。
"""

import json
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CJS = "set_process_title.cjs"

# 呼ばれた引数と環境変数を $RECORD_DIR/<名前>.<PID>.json に残す
RECORDER = f"""#!{sys.executable}
import json, os, sys, time
name = os.path.basename(sys.argv[0])
data = {{"argv": sys.argv[1:], "env": dict(os.environ), "pid": os.getpid()}}
path = os.path.join(os.environ["RECORD_DIR"], f"{{name}}.{{os.getpid()}}.json")
with open(path + ".tmp", "w") as f:
    json.dump(data, f)
os.rename(path + ".tmp", path)
time.sleep(float(os.environ.get("RECORD_SLEEP", "0")))
"""

FAKE_UV = """#!/bin/sh
if [ "$3" = -c ]; then
  printf 'INSTANCE=%s\\nBACKEND_PORT=%s\\nFRONTEND_PORT=%s\\nLOG_DIR=%s\\n' \\
    "$FAKE_INSTANCE" "$FAKE_BPORT" "$FAKE_FPORT" "$FAKE_LOG_DIR"
  exit 0
fi
exit 0
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _exe(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def deploy(tmp_path: Path):
    root = tmp_path / "root"
    venv_bin = root / "backend" / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    _exe(venv_bin / "python", RECORDER)
    next_bin = root / "frontend" / "node_modules" / "next" / "dist" / "bin"
    next_bin.mkdir(parents=True)
    (next_bin / "next").touch()
    (root / "frontend" / ".next").mkdir()
    (root / "frontend" / ".next" / "BUILD_ID").touch()
    shutil.copytree(REPO / "scripts", root / "scripts")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("node", "npm"):
        _exe(bin_dir / name, RECORDER)
    _exe(bin_dir / "uv", FAKE_UV)
    _exe(bin_dir / "curl", "#!/bin/sh\nprintf 200\n")
    _exe(bin_dir / "plutil", "#!/bin/sh\nexit 0\n")
    records = tmp_path / "records"
    records.mkdir()

    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "BACKEND_PROCESS_NAME",
            "FRONTEND_PROCESS_NAME",
            "LAN_IP",
            "TAILSCALE_IP",
            "THOTH_CONFIG",
            "THOTH_FRONTEND_MODE",
            "THOTH_SLACK_WEBHOOK_URL",
            "NODE_OPTIONS",
        )
    }
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        RECORD_DIR=str(records),
        FAKE_INSTANCE=f"pytest-{os.getpid()}",
        FAKE_BPORT=str(_free_port()),
        FAKE_FPORT=str(_free_port()),
        FAKE_LOG_DIR=str(tmp_path / "logs"),
        NODE_ENV="development",
    )
    return root, records, env


def _records(records: Path, name: str, count: int = 1) -> list[dict]:
    for _ in range(100):
        found = sorted(records.glob(f"{name}.*.json"))
        if len(found) >= count:
            return [json.loads(p.read_text()) for p in found]
        time.sleep(0.05)
    raise AssertionError(f"{name} が呼ばれていません")


def _bash(root: Path, env: dict, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", *args], cwd=root, env=env, capture_output=True, text=True, timeout=60
    )


@pytest.mark.parametrize("mode", ["start", "dev"])
def test_start_sh_runs_next_directly(deploy, mode):
    root, records, env = deploy
    env["THOTH_FRONTEND_MODE"] = mode
    env["THOTH_SLACK_WEBHOOK_URL"] = "https://hooks.slack.com/services/SECRET"
    r = _bash(root, env, "scripts/start.sh")
    assert r.returncode == 0, r.stderr
    (node,) = _records(records, "node")
    assert node["argv"] == [
        "--require",
        str(root / "scripts" / CJS),
        str(root / "frontend" / "node_modules" / "next" / "dist" / "bin" / "next"),
        mode,
        "-H",
        "127.0.0.1",
        "-p",
        env["FAKE_FPORT"],
    ]
    assert node["env"].get("NODE_ENV") == ("production" if mode == "start" else None)
    assert node["env"]["PROCESS_TITLE"] == "thoth-frontend"
    assert "NODE_OPTIONS" not in node["env"]
    assert "THOTH_SLACK_WEBHOOK_URL" not in node["env"]
    # PID ファイルはサーバー自身(node)の PID。npm は経由しない
    pid_file = Path(env["FAKE_LOG_DIR"]) / f"thoth.{env['FAKE_INSTANCE']}.frontend.pid"
    assert int(pid_file.read_text()) == node["pid"]
    assert not list(records.glob("npm.*"))


def test_dist_start_sh_passes_require_as_argument(deploy):
    root, records, env = deploy
    shutil.copy(REPO / "dist" / "scripts" / "start.sh", root / "scripts" / "start.sh")
    (root / "frontend" / "server.js").touch()  # 配布版だけにある
    (root / ".env").write_text("FRONTEND_PROCESS_NAME='my-front'\n", encoding="utf-8")
    r = _bash(root, env, "scripts/start.sh")
    assert r.returncode == 0, r.stderr
    (node,) = _records(records, "node")
    assert node["argv"] == [
        "--require",
        str(root / "scripts" / CJS),
        str(root / "frontend/server.js"),
    ]
    assert node["env"]["PROCESS_TITLE"] == "my-front"
    assert "NODE_OPTIONS" not in node["env"]
    assert "FRONTEND_PROCESS_NAME" not in node["env"]  # .env の値は export しない


@pytest.mark.parametrize(
    ("env_value", "file_text", "expected"),
    [
        (None, None, "thoth-frontend"),
        (None, "OTHER=1\n", "thoth-frontend"),
        (None, "export FRONTEND_PROCESS_NAME=a # note\nFRONTEND_PROCESS_NAME=b\n", "b"),
        (None, "FRONTEND_PROCESS_NAME=\n", ""),
        ("from-env", "FRONTEND_PROCESS_NAME=from-file\n", "from-env"),
        ("", "FRONTEND_PROCESS_NAME=from-file\n", ""),
    ],
)
def test_frontend_process_name(deploy, env_value, file_text, expected):
    root, _, env = deploy
    if env_value is not None:
        env["FRONTEND_PROCESS_NAME"] = env_value
    if file_text is not None:
        (root / ".env").write_text(file_text, encoding="utf-8")
    r = _bash(root, env, "-c", "set -euo pipefail; source scripts/lib.sh; frontend_process_name")
    assert r.returncode == 0, r.stderr
    assert r.stdout == expected + "\n"


@pytest.mark.parametrize(
    ("overrides", "backend_name", "frontend_name"),
    [
        ({}, "thoth-backend-dev", "thoth-frontend-dev"),
        ({"BACKEND_PROCESS_NAME": "b", "FRONTEND_PROCESS_NAME": "f"}, "b-dev", "f-dev"),
        ({"BACKEND_PROCESS_NAME": "", "FRONTEND_PROCESS_NAME": ""}, "", ""),
    ],
)
def test_dev_instance(deploy, overrides, backend_name, frontend_name):
    root, records, env = deploy
    env.update(overrides, RECORD_SLEEP="60")
    env["DEV_BACKEND_PORT"] = env["FAKE_BPORT"]
    env["DEV_FRONTEND_PORT"] = env["FAKE_FPORT"]
    script = "scripts/dev-instance.sh"
    try:
        r = _bash(root, env, script, "start")
        assert r.returncode == 0, r.stderr
        (node,) = _records(records, "node")
        (backend,) = _records(records, "python")
        assert node["argv"][:4] == [
            "--require",
            str(root / "scripts" / CJS),
            str(root / "frontend" / "node_modules" / "next" / "dist" / "bin" / "next"),
            "dev",
        ]
        assert node["env"]["PROCESS_TITLE"] == frontend_name
        assert "NODE_ENV" not in node["env"] and "NODE_OPTIONS" not in node["env"]
        assert backend["argv"] == ["-m", "thoth.main"]
        assert backend["env"]["BACKEND_PROCESS_NAME"] == backend_name
        assert int((root / ".dev-run" / "backend.pid").read_text()) == backend["pid"]
        assert not list(records.glob("uv.*"))
        # 記録する PID はサーバー自身
        assert int((root / ".dev-run" / "frontend.pid").read_text()) == node["pid"]
        assert not list(records.glob("npm.*"))
        status = _bash(root, env, script, "status").stdout
        assert status.count("起動中") == 2, status

        # 起動時刻の記録が無い(以前の版で起動した)インスタンスは、環境変数の目印で確認する
        starts = list((root / ".dev-run").glob("*.start"))
        saved = [(p, p.read_text()) for p in starts]
        for p in starts:
            p.unlink()
        status = _bash(root, env, script, "status").stdout
        assert status.count("起動中") == 2, status
        for p, text in saved:
            p.write_text(text)

        # 起動時刻が一致しない記録(PID の再利用)は停止しない
        start = root / ".dev-run" / "frontend.start"
        recorded = start.read_text()
        start.write_text("Thu Jan  1 00:00:00 1970\n")
        r = _bash(root, env, script, "stop")
        assert r.returncode == 1 and "停止しません" in r.stderr
        os.kill(node["pid"], 0)
        start.write_text(recorded)
    finally:
        stopped = _bash(root, env, script, "stop")
    assert stopped.returncode == 0, stopped.stderr
    assert not list((root / ".dev-run").glob("*.pid"))


def test_dev_instance_rejects_port_in_use(deploy):
    root, records, env = deploy
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        env["DEV_BACKEND_PORT"] = str(s.getsockname()[1])
        r = _bash(root, env, "scripts/dev-instance.sh", "start")
    assert r.returncode == 1 and "使用中" in r.stderr
    assert not list(records.iterdir())


@pytest.mark.parametrize("dist", [False, True])
def test_frontend_plist(deploy, tmp_path, dist):
    root, _, env = deploy
    name = "com.nosetech.thoth.frontend.plist.example"
    if dist:
        shutil.copy(REPO / "dist" / "scripts" / name, root / "scripts" / name)
    env["FRONTEND_PROCESS_NAME"] = "a&b"
    env["BACKEND_PROCESS_NAME"] = ""
    code = f"""
set -euo pipefail
source scripts/lib.sh
source scripts/service_common.sh
AGENT_DIR="{tmp_path}"
load_config
resolve_frontend_host
render_plist frontend
render_plist backend
"""
    r = _bash(root, env, "-c", code)
    assert r.returncode == 0, r.stderr
    label = f"com.nosetech.thoth.{env['FAKE_INSTANCE']}"
    front = plistlib.loads((tmp_path / f"{label}.frontend.plist").read_bytes())
    args = front["ProgramArguments"]
    assert args[1:3] == ["--require", str(root / "scripts" / CJS)]
    assert front["EnvironmentVariables"]["PROCESS_TITLE"] == "a&b"
    assert "NODE_OPTIONS" not in front["EnvironmentVariables"]
    back = plistlib.loads((tmp_path / f"{label}.backend.plist").read_bytes())
    assert back["EnvironmentVariables"]["BACKEND_PROCESS_NAME"] == ""


@pytest.mark.skipif(shutil.which("node") is None, reason="node が必要")
@pytest.mark.parametrize(
    ("title", "expected"),
    [("", "next-server"), ("thoth-frontend", "thoth-frontend")],
)
def test_set_process_title_cjs(title, expected):
    code = 'process.title = "next-server"; console.log(process.title)'
    r = subprocess.run(
        ["node", "--require", str(REPO / "scripts" / CJS), "-e", code],
        env={**os.environ, "PROCESS_TITLE": title},
        capture_output=True,
        text=True,
        check=True,
    )
    assert r.stdout.strip() == expected


@pytest.mark.skipif(shutil.which("node") is None, reason="node が必要")
def test_set_process_title_cjs_truncates_long_name():
    """argv より長い名前は ps への環境変数漏れになるので切り詰める。"""
    cjs = str(REPO / "scripts" / CJS)
    argv = ["node", "--require", cjs, "-e", "console.log(process.title)"]
    r = subprocess.run(
        argv,
        env={**os.environ, "PROCESS_TITLE": "あ" * 1000},
        capture_output=True,
        text=True,
        check=True,
    )
    title = r.stdout.strip()
    assert title and set(title) == {"あ"}
    assert len(title.encode()) <= sum(len(a.encode()) for a in argv)


@pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("node") is None, reason="macOS の ps と node が必要"
)
@pytest.mark.parametrize("form", ["absolute", "relative", "eval"])
def test_long_name_does_not_leak_env_to_ps(tmp_path, form):
    code = "console.log('ready'); setTimeout(() => {}, 30000)"
    (tmp_path / "s.js").write_text(code, encoding="utf-8")
    target = {
        "absolute": [str(tmp_path / "s.js")],
        "relative": ["s.js"],
        "eval": ["-e", code],
    }[form]
    p = subprocess.Popen(
        ["node", "--require", str(REPO / "scripts" / CJS), *target],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "PROCESS_TITLE": "x" * 1000, "CANARY_SECRET": "leakme"},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert p.stdout is not None and p.stdout.readline() == "ready\n"
        shown = subprocess.run(
            ["ps", "-ww", "-o", "command=", "-p", str(p.pid)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert shown.startswith("x")
        assert "=" not in shown
    finally:
        p.kill()
        p.wait()


def test_release_tarball_includes_preload_script():
    text = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    copy = text.split("cp scripts/lib.sh", 1)[1].split('"$pkg/scripts/"', 1)[0]
    required = text.split("for f in SETUP.md", 1)[1].split("; do", 1)[0]
    assert f"scripts/{CJS}" in copy
    assert f"scripts/{CJS}" in required


@pytest.mark.parametrize("script", ["scripts/start.sh", "scripts/dev-instance.sh"])
def test_backend_started_without_uv_run(deploy, script):
    """PID ファイルの PID が uv ではなくサーバー(venv の python)自身になる(#82)。"""
    root, records, env = deploy
    env.update(
        RECORD_SLEEP="60", DEV_BACKEND_PORT=env["FAKE_BPORT"], DEV_FRONTEND_PORT=env["FAKE_FPORT"]
    )
    try:
        r = _bash(root, env, script, *(["start"] if "dev-instance" in script else []))
        assert r.returncode == 0, r.stderr
        (backend,) = _records(records, "python")
        assert backend["argv"] == ["-m", "thoth.main"]
        pid_file = root / ".dev-run" / "backend.pid"
        if "dev-instance" not in script:
            pid_file = Path(env["FAKE_LOG_DIR"]) / f"thoth.{env['FAKE_INSTANCE']}.backend.pid"
        assert int(pid_file.read_text()) == backend["pid"]
        # 実行ファイルは venv の python(uv run を介さない)
        assert not list(records.glob("uv.*"))
    finally:
        _bash(root, env, "scripts/dev-instance.sh", "stop")
        _bash(root, env, "scripts/stop.sh")


def test_start_sh_requires_backend_venv(deploy):
    root, _records_dir, env = deploy
    (root / "backend" / ".venv" / "bin" / "python").unlink()
    r = _bash(root, env, "scripts/start.sh")
    assert r.returncode != 0
    assert "uv sync" in r.stderr
