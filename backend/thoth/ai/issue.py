"""AI 分析の結果から対象アプリのリポジトリに改善 issue を作る（#71）。

- 下書きは保存済みの分析結果からテンプレートで作る（AI は呼ばない）。
- 作成は GitHub CLI（``gh issue create``）。argv・``shell=False`` で実行し、本文は標準入力で渡す。
  認証は gh 自身のログイン状態を使い、thoth はトークンを保存しない。
- 送信直前にタイトル・本文全体を ``sensitive.redact`` で伏せ字にする（ユーザーが編集した内容も）。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from thoth.ai import sensitive

# 失敗の種別
NOT_FOUND = "not_found"  # gh コマンドが無い
AUTH = "auth"  # 未ログイン・権限が無い
TIMEOUT = "timeout"
CLI_ERROR = "cli_error"
FAILURE_KINDS = (NOT_FOUND, AUTH, TIMEOUT, CLI_ERROR)

# 作成できない理由
NOT_SUCCEEDED = "not_succeeded"
NO_IMPROVEMENTS = "no_improvements"
NO_REPOSITORY = "no_repository"
ALREADY_CREATED = "already_created"

TITLE_LIMIT = 256
BODY_LIMIT = 60000
SUMMARY_IN_TITLE = 80
MESSAGE_LIMIT = 500

_ISSUE_URL_RE = re.compile(r"https://\S+/issues/(\d+)")
_AUTH_RE = re.compile(
    r"gh auth login|not logged in|authentication|HTTP 401|HTTP 403|bad credentials|"
    r"must have (?:push|write|admin)|permission|not accessible|could not resolve to a repository",
    re.IGNORECASE,
)

CONFIDENCE_LABEL = {"high": "高", "medium": "中", "low": "低"}
KIND_LABEL = {
    "api_key": "API キー",
    "token": "トークン",
    "password": "パスワード",
    "private_key": "秘密鍵",
    "other": "その他",
}


class IssueCreatorError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = sensitive.redact(message)[:MESSAGE_LIMIT]


@dataclass(frozen=True)
class CreatedIssue:
    url: str
    number: int


class IssueCreator(Protocol):
    def create(self, repository: str, title: str, body: str, labels: Sequence[str]) -> CreatedIssue:
        """issue を作成して URL と番号を返す。失敗は IssueCreatorError。"""
        ...


class GhIssueCreator:
    def __init__(self, command: str = "gh", timeout: int = 30):
        self._command = command
        self._timeout = timeout

    @staticmethod
    def _env() -> dict[str, str]:
        """gh に渡す環境変数は最小限（Slack の Webhook などの秘密を継承させない）。"""
        keep = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "XDG_CONFIG_HOME")
        env = {k: os.environ[k] for k in keep if k in os.environ}
        # gh 自身の設定（GH_TOKEN / GH_HOST / GH_CONFIG_DIR など）はそのまま使う
        env.update({k: v for k, v in os.environ.items() if k.startswith("GH_")})
        env.update({"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"})
        return env

    def argv(self, exe: str, repository: str, title: str, labels: Sequence[str]) -> list[str]:
        # 値は --flag=value の形で渡す（「-」で始まるタイトルをオプションと解釈させない）
        argv = [exe, "issue", "create", f"--repo={repository}", f"--title={title}"]
        argv += [f"--label={label}" for label in labels]
        return [*argv, "--body-file=-"]

    def create(self, repository: str, title: str, body: str, labels: Sequence[str]) -> CreatedIssue:
        exe = shutil.which(self._command)
        if exe is None:
            raise IssueCreatorError(NOT_FOUND, f"{self._command} コマンドが見つかりません")
        try:
            proc = subprocess.run(  # noqa: S603  argv・shell=False。本文は標準入力
                self.argv(exe, repository, title, labels),
                input=body,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
                env=self._env(),
                cwd=tempfile.gettempdir(),  # 中立な作業ディレクトリ（リポジトリを拾わない）
            )
        except subprocess.TimeoutExpired:
            raise IssueCreatorError(
                TIMEOUT, f"{self._timeout} 秒以内に完了しませんでした"
            ) from None
        except OSError as e:
            raise IssueCreatorError(CLI_ERROR, f"実行できませんでした: {type(e).__name__}") from e
        detail = (proc.stderr or proc.stdout or "").strip()
        if proc.returncode != 0:
            kind = AUTH if _AUTH_RE.search(detail) else CLI_ERROR
            raise IssueCreatorError(kind, f"終了コード {proc.returncode}: {detail or '出力なし'}")
        found = list(_ISSUE_URL_RE.finditer(proc.stdout))
        if not found:
            raise IssueCreatorError(CLI_ERROR, f"作成した issue の URL を取得できません: {detail}")
        m = found[-1]
        return CreatedIssue(url=m.group(0), number=int(m.group(1)))


@dataclass(frozen=True)
class DraftSource:
    """下書きに使う分析結果（保存値。伏せ字済み）。"""

    app_name: str
    service_name: str
    rule_name: str
    file_name: str
    line: str
    detected_at: datetime | None
    summary: str
    causes: list[dict]
    suggestions: list[str]
    sensitive: list[dict]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _head(text: str, limit: int) -> str:
    t = _one_line(text)
    first = re.split(r"(?<=[。．.!?！？])\s*", t, maxsplit=1)[0] or t
    first = first.rstrip("。．")
    return first if len(first) <= limit else first[: limit - 1] + "…"


def build_title(src: DraftSource) -> str:
    return f"[thoth] {src.service_name}: {_head(src.summary or src.rule_name, SUMMARY_IN_TITLE)}"


def _fence(text: str) -> str:
    """コードブロックの中身に ``` が含まれても崩れないよう、長いフェンスを使う。"""
    n = max([3, *(len(m) + 1 for m in re.findall(r"`{3,}", text))])
    return "`" * n


def build_body(src: DraftSource) -> str:
    out: list[str] = ["## 概要", "", src.summary.strip() or "（要約なし）", ""]
    detected = (
        src.detected_at.strftime("%Y-%m-%d %H:%M:%S UTC") if src.detected_at else "（記録なし）"
    )
    out += [
        "## 検知情報",
        "",
        f"- アプリ: {src.app_name}",
        f"- サービス: {src.service_name}",
        f"- ルール: {src.rule_name}",
        f"- ファイル名: `{src.file_name}`",
        f"- 検知日時: {detected}",
        "",
    ]
    if src.sensitive:
        counts: dict[str, int] = {}
        for f in src.sensitive:
            k = str(f.get("kind", "other"))
            counts[k] = counts.get(k, 0) + int(f.get("count", 1) or 1)
        kinds = "、".join(f"{KIND_LABEL.get(k, k)} {n} 件" for k, n in counts.items())
        out += [
            "検知行・根拠の抜粋は、機密情報らしき文字列が検出されたため記載していません"
            f"（{kinds}）。",
            "",
        ]
    else:
        fence = _fence(src.line)
        out += ["検知行:", "", fence, src.line, fence, ""]
    out += ["## 原因の推定", ""]
    if src.causes:
        for i, c in enumerate(src.causes, 1):
            conf = CONFIDENCE_LABEL.get(str(c.get("confidence")), "不明")
            out.append(f"{i}. {_one_line(str(c.get('text', '')))}（確度: {conf}）")
            ev = str(c.get("evidence") or "").strip()
            if ev and not src.sensitive:
                quoted = _one_line(ev).replace("`", "'")
                out.append(f"   - 根拠: `{quoted}`")
    else:
        out.append("（推定なし）")
    out += ["", "## 対処の提案", ""]
    if src.suggestions:
        out += [f"- [ ] {_one_line(s)}" for s in src.suggestions]
    else:
        out.append("（提案なし）")
    out += [
        "",
        "---",
        "",
        "> [!NOTE]",
        "> この issue は thoth の AI ログ分析による推定をもとに作成しました。"
        "内容を検証したうえで、改善点を検討・修正してください。",
        "",
    ]
    return "\n".join(out)


def sanitize(title: str, body: str) -> tuple[str, str]:
    """送信直前の伏せ字処理（タイトルは 1 行にする）。"""
    return sensitive.redact(_one_line(title))[:TITLE_LIMIT], sensitive.redact(body)
