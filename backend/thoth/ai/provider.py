"""AI プロバイダの抽象と Claude Code CLI 実装（#20）。

``ClaudeCodeProvider`` は ``claude -p`` をワンショットで実行する。ログは信頼できない入力なので、
組み込みツールをすべて無効にし（``--tools ""``）、
プロンプトは標準入力で渡す（引数・シェルに載せない）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import Protocol

# 失敗の種別（ai_analysis.failure_kind）
USAGE_LIMIT = "usage_limit"
TIMEOUT = "timeout"
CLI_ERROR = "cli_error"
NOT_FOUND = "not_found"
BAD_OUTPUT = "bad_output"
INTERRUPTED = "interrupted"
FAILURE_KINDS = (USAGE_LIMIT, TIMEOUT, CLI_ERROR, NOT_FOUND, BAD_OUTPUT, INTERRUPTED)

_LIMIT_RE = re.compile(
    r"usage limit|rate limit|limit reached|limit will reset|too many requests",
    re.IGNORECASE,
)
MESSAGE_LIMIT = 500


class AIProviderError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message[:MESSAGE_LIMIT]


class AIProvider(Protocol):
    def complete(self, prompt: str) -> str:
        """プロンプトを渡してモデルの応答テキストを返す。失敗は AIProviderError。"""
        ...


class ClaudeCodeProvider:
    def __init__(self, command: str = "claude", timeout: int = 300, model: str | None = None):
        self._command = command
        self._timeout = timeout
        self._model = model

    @staticmethod
    def _env() -> dict[str, str]:
        """CLI に渡す環境変数は最小限（Slack の Webhook などの秘密を継承させない）。"""
        keep = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "SHELL")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        env.update({k: v for k, v in os.environ.items() if k.startswith(("ANTHROPIC_", "CLAUDE_"))})
        return env

    def _argv(self, exe: str) -> list[str]:
        argv = [
            exe,
            "-p",
            "--output-format",
            "json",
            "--tools",
            "",
            "--no-session-persistence",
            "--strict-mcp-config",
        ]
        if self._model:
            argv += ["--model", self._model]
        return argv

    def complete(self, prompt: str) -> str:
        exe = shutil.which(self._command)
        if exe is None:
            raise AIProviderError(NOT_FOUND, f"{self._command} コマンドが見つかりません")
        try:
            proc = subprocess.run(  # noqa: S603  argv 固定・shell=False
                self._argv(exe),
                input=prompt,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
                env=self._env(),
                cwd=tempfile.gettempdir(),  # 中立な作業ディレクトリ（プロジェクトの設定を拾わない）
            )
        except subprocess.TimeoutExpired:
            raise AIProviderError(TIMEOUT, f"{self._timeout} 秒以内に完了しませんでした") from None
        except OSError as e:
            raise AIProviderError(CLI_ERROR, f"実行できませんでした: {type(e).__name__}") from e
        out = proc.stdout.strip()
        result: str | None = None
        is_error = proc.returncode != 0
        try:
            data = json.loads(out)
            if isinstance(data, dict):
                if isinstance(data.get("result"), str):
                    result = data["result"]
                is_error = is_error or bool(data.get("is_error"))
        except json.JSONDecodeError:
            pass
        text = result if result is not None else out
        if is_error:
            detail = (text or proc.stderr or "").strip()
            if _LIMIT_RE.search(detail) or _LIMIT_RE.search(proc.stderr or ""):
                raise AIProviderError(USAGE_LIMIT, detail or "利用上限に到達しました")
            raise AIProviderError(
                CLI_ERROR, f"終了コード {proc.returncode}: {detail or '出力なし'}"
            )
        if not text.strip():
            raise AIProviderError(BAD_OUTPUT, "応答が空でした")
        return text
