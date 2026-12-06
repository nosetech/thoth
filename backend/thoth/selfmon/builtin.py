"""thoth 自身の監視（#72）。組み込みの監視専用アプリ「THOTH」と PID の特定。

組み込みアプリは ``apps.yaml`` に書かず設定から組み立てる。監視系（ログ・エラー検知・
リソース・AI 分析）だけが走査し、制御系（起動・停止・一括操作・ヘルスチェック・自動再起動）は
走査しない（thoth 自身を止めないため）。
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable

from thoth.apps.schema import App, ErrorRule, ProcessService
from thoth.config import Config
from thoth.process.ps import process_info

BUILTIN_APP_ID = "thoth"
BUILTIN_REPOSITORY = "nosetech/thoth"
_TIMEOUT = 5.0
_PID_RE = re.compile(r"^\s*pid = (\d+)", re.M)

LaunchctlRunner = Callable[[str], tuple[int, str]]


def build_builtin_app(cfg: Config) -> App | None:
    """``self_monitor.enabled`` が false なら None。"""
    if not cfg.self_monitor.enabled:
        return None
    log_dir = cfg.resolve_path(cfg.log.dir)
    return App(
        id=BUILTIN_APP_ID,
        name="THOTH",
        description="thoth 自身（監視専用）",
        workdir=str(log_dir),
        repository=BUILTIN_REPOSITORY,
        # Slack 通知の失敗（thoth.notify の ERROR）を検知すると、それをまた通知して
        # ループするため、通知処理自身のログは検知対象から除く
        error_rules=[
            ErrorRule(
                id="error-level",
                name="ERROR レベル",
                levels=["error"],
                exclude=r"\sthoth\.notify(\.\w+)*:",
            )
        ],
        services=[
            ProcessService(
                kind="process", id=sid, name=sid, start=["true"], log_paths=[f"{sid}.log"]
            )
            for sid in ("backend", "frontend")
        ],
    )


def is_builtin(app: App) -> bool:
    return app.id == BUILTIN_APP_ID


def _launchctl_print(target: str) -> tuple[int, str]:
    try:
        r = subprocess.run(
            ["launchctl", "print", target],
            shell=False,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return r.returncode, r.stdout


def _frontend_from_pid_file(cfg: Config) -> int | None:
    path = cfg.resolve_path(cfg.log.dir) / f"thoth.{cfg.instance}.frontend.pid"
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    info = process_info(pid)
    if info is None or info.uid != os.getuid():  # 古い PID（別プロセスに再利用）を除く
        return None
    return pid


def _frontend_from_launchd(cfg: Config, run: LaunchctlRunner) -> int | None:
    label = f"com.nosetech.thoth.{cfg.instance}.frontend"
    rc, out = run(f"gui/{os.getuid()}/{label}")
    if rc != 0:
        return None
    m = _PID_RE.search(out)
    return int(m.group(1)) if m else None


def frontend_pid(cfg: Config, run: LaunchctlRunner = _launchctl_print) -> int | None:
    """frontend の PID（start.sh の PID ファイル → launchd の順）。取得できなければ None。"""
    return _frontend_from_pid_file(cfg) or _frontend_from_launchd(cfg, run)


def builtin_pid(cfg: Config, service_id: str) -> int | None:
    if service_id == "backend":
        return os.getpid()
    if service_id == "frontend":
        return frontend_pid(cfg)
    return None
