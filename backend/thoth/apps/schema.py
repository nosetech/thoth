"""アプリ登録定義のスキーマ（設計: docs/architecture.md「アプリ管理モデル」）。"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ID_PATTERN = r"^[a-z][a-z0-9-]{0,31}$"
_ID_RE = re.compile(ID_PATTERN)
_URL_HOST_RE = re.compile(
    r"^https?://(127\.0\.0\.1|localhost|\$\{LAN_IP\}|\$\{TAILSCALE_IP\})(:\d+)?([/?#]|$)"
)

# GitHub の owner/name（#71）。owner は英数字とハイフン、name は英数字と . _ -
REPOSITORY_PATTERN = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$"
_REPOSITORY_RE = re.compile(REPOSITORY_PATTERN)
CONSTANT_NAME_PATTERN = r"[A-Za-z_][A-Za-z0-9_]*"
_CONSTANT_NAME_RE = re.compile(CONSTANT_NAME_PATTERN)

Port = Annotated[int, Field(ge=1, le=65535, strict=True)]
Argv = Annotated[list[str], Field(min_length=1)]


def constant_problem(name: Any, value: Any) -> str | None:
    """アプリの constants（#104）の 1 件として使えない理由。使えるなら None。"""
    from thoth.process.env import ALLOWED_THOTH_VARS, SECRET_THOTH_VARS

    if not isinstance(name, str) or not _CONSTANT_NAME_RE.fullmatch(name):
        return f"constants の名前 {name!r} は {CONSTANT_NAME_PATTERN} で指定してください"
    if name in ALLOWED_THOTH_VARS:
        return f"constants.{name} は定義できません（IP は config.yaml か環境変数で指定します）"
    if name in SECRET_THOTH_VARS:
        return f"constants.{name} は秘密情報のため定義できません"
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return f"constants.{name} は文字列か整数で指定してください"
    if isinstance(value, str) and "${" in value:
        return f"constants.{name} の値に ${{ は使えません（定数から定数は参照できません）"
    return None


def web_url_problem(url: str) -> str | None:
    """Web 画面の URL（#97）として使えない理由。使えるなら None。

    ホストは制限しない（thoth はアクセスせず、ブラウザが開くだけ）。
    ``${VAR}`` の展開前後の両方に使う。
    """
    if not url.startswith(("http://", "https://")):
        return "url は http:// または https:// で始めてください"
    if any(c.isspace() or not c.isprintable() for c in url):
        return "url に空白や制御文字は使えません"
    try:
        parts = urlsplit(url)
    except ValueError:
        return "url の形式が不正です"
    if "@" in parts.netloc:
        return "url にユーザー情報（user:pass@）は含められません"
    if not parts.hostname:
        return "url にホストを指定してください"
    if "${" not in parts.netloc:  # 変数を含む場合は展開後に確かめる
        try:
            _ = parts.port  # 数値でない・範囲外は ValueError
        except ValueError:
            return "url のポート番号が不正です"
    return None


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Healthcheck(_Strict):
    type: Literal["tcp", "http", "pid", "command"]
    url: str | None = None
    expect_status: list[int] = Field([200], min_length=1)
    command: Argv | None = None
    interval: int = Field(30, gt=0)
    timeout: int = Field(5, gt=0)
    start_grace: int = Field(30, ge=0)
    failure_threshold: int = Field(3, ge=1)

    @model_validator(mode="after")
    def _check(self) -> Healthcheck:
        if any(not 100 <= c <= 599 for c in self.expect_status):
            raise ValueError("expect_status は 100〜599 の HTTP ステータスで指定してください")
        if self.timeout > self.interval:
            raise ValueError("timeout は interval 以下にしてください")
        if self.type == "http":
            if not self.url:
                raise ValueError("type が http の場合は url が必須です")
            if not _URL_HOST_RE.match(self.url):
                message = "url のホストは 127.0.0.1 / localhost / ${LAN_IP} / ${TAILSCALE_IP} のみ"
                rest = self.url.replace("${LAN_IP}", "").replace("${TAILSCALE_IP}", "")
                if "${" in rest:  # 定数名の打ち間違いはホストの制限では分からないので添える
                    message += "（展開されていない ${...} があります。constants の名前を確認）"
                raise ValueError(message)
        elif self.url is not None:
            raise ValueError("url は type が http の場合のみ指定できます")
        if self.type == "command":
            if not self.command:
                raise ValueError("type が command の場合は command が必須です")
        elif self.command is not None:
            raise ValueError("command は type が command の場合のみ指定できます")
        return self


class AutoRestart(_Strict):
    """異常時の自動再起動（指定したサービスのみ。設計: architecture.md「自動再起動（#13）」）。"""

    max_retries: int = Field(5, ge=1)  # 連続して再起動を試みる上限回数
    backoff_initial: int = Field(5, gt=0)  # 1 回目と 2 回目の試行の間隔（秒）
    backoff_factor: float = Field(2.0, ge=1)  # 以降は間隔をこの倍率で延ばす
    backoff_max: int = Field(300, gt=0)  # 間隔の上限（秒）
    reset_after: int = Field(300, gt=0)  # 最後の試行からこの秒数、正常なら回数を 0 に戻す
    on_unhealthy: bool = True  # プロセスは生きていてもヘルスチェックが「異常」なら再起動する

    @model_validator(mode="after")
    def _check(self) -> AutoRestart:
        if self.backoff_initial > self.backoff_max:
            raise ValueError("backoff_initial は backoff_max 以下にしてください")
        return self


LogLevel = Literal["error", "warn", "info", "debug"]


def _compile(value: str, name: str) -> re.Pattern[str]:
    try:
        return re.compile(value)
    except re.error as e:
        raise ValueError(f"{name} の正規表現が不正です: {e}") from None


class LogFormat(_Strict):
    """ログ形式（パーサ設定）。行からレベルを取り出す正規表現と、レベル文字列の対応表。

    設計: architecture.md「エラー検知（#16）」。省略時は行内のレベル語から自動推定する。
    """

    level_pattern: str = Field(min_length=1)  # 名前付きグループ level を含む正規表現
    level_map: dict[str, LogLevel] = {}  # 取り出した文字列（大文字小文字無視）→ レベル

    @model_validator(mode="after")
    def _check(self) -> LogFormat:
        if "level" not in _compile(self.level_pattern, "level_pattern").groupindex:
            raise ValueError("level_pattern には名前付きグループ (?P<level>...) を含めてください")
        if any(not k for k in self.level_map):
            raise ValueError("level_map のキーは空にできません")
        return self


class ErrorRule(_Strict):
    """エラー検知ルール。levels と pattern の両方を指定した場合は両方を満たす行に一致する。"""

    id: str
    name: str | None = None
    severity: Literal["error", "warn"] = "error"
    levels: list[LogLevel] = []  # 空ならレベル条件なし
    pattern: str | None = Field(None, min_length=1)  # 行に対する正規表現（部分一致）
    exclude: str | None = Field(None, min_length=1)  # 一致した行を除外する正規表現
    services: list[str] = []  # 対象サービス id（空なら log_paths を持つ全サービス）

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"id は {ID_PATTERN} に一致させてください")
        return v

    @model_validator(mode="after")
    def _check(self) -> ErrorRule:
        if not self.levels and self.pattern is None:
            raise ValueError("levels と pattern の少なくとも一方を指定してください")
        if self.pattern is not None:
            _compile(self.pattern, "pattern")
        if self.exclude is not None:
            _compile(self.exclude, "exclude")
        return self


# error_rules 省略時に使う既定ルール
DEFAULT_ERROR_RULES: tuple[ErrorRule, ...] = (
    ErrorRule(id="error-level", name="ERROR レベル", levels=["error"]),
)


class _ServiceBase(_Strict):
    id: str
    name: str | None = None
    workdir: str | None = None
    env: dict[str, str] = {}
    log_paths: list[str] = []
    log_format: LogFormat | None = None  # 省略時はアプリの log_format（それも無ければ自動推定）
    depends_on: list[str] = []

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"id は {ID_PATTERN} に一致させてください")
        return v


class ProcessService(_ServiceBase):
    kind: Literal["process"]
    start: Argv
    stop: Argv | None = None
    stop_timeout: int = Field(10, gt=0)
    start_timeout: int = Field(30, gt=0)
    port: Port | None = None
    pid_file: str | None = None
    pid_match: str | None = Field(
        None, min_length=1
    )  # pid_file の PID のコマンドラインに含まれる文字列
    healthcheck: Healthcheck | None = None
    auto_restart: AutoRestart | None = None  # 省略時は自動再起動しない
    url: str | None = None  # Web 画面のアクセス先（#97）。指定したサービスだけリンクを出す

    @field_validator("url")
    @classmethod
    def _web_url(cls, v: str | None) -> str | None:
        if v is not None and (problem := web_url_problem(v)):
            raise ValueError(problem)
        return v

    @model_validator(mode="after")
    def _check_pid_match(self) -> ProcessService:
        if self.pid_match is not None and self.pid_file is None:
            raise ValueError("pid_match は pid_file と一緒に指定してください")
        if self.healthcheck is not None and self.healthcheck.type == "tcp" and self.port is None:
            raise ValueError("healthcheck.type が tcp の場合は port が必須です")
        return self


class ScheduledService(_ServiceBase):
    kind: Literal["scheduled"]
    launchd_label: str = Field(min_length=1)
    plist: str | None = None
    launchd_domain: str | None = None
    schedule: str | None = None
    expected_interval: int | None = Field(None, gt=0)


# kind: cloud は将来用。現状は discriminator の不一致として読み込み時にエラーになる
Service = Annotated[ProcessService | ScheduledService, Field(discriminator="kind")]


class Mode(_Strict):
    env: dict[str, str] = {}


class App(_Strict):
    id: str
    name: str = Field(min_length=1)
    description: str | None = None
    workdir: str = Field(min_length=1)
    # このアプリの定義内の ``${NAME}`` に、読み込み時に展開する定数（#104。loader.py）
    constants: dict[str, str | int] = {}
    env: dict[str, str] = {}
    modes: dict[Literal["local", "lan", "vpn"], Mode] = {"local": Mode()}
    services: list[Service] = Field(min_length=1)
    log_format: LogFormat | None = None
    error_rules: list[ErrorRule] | None = None  # 省略時は既定ルール、[] で検知しない
    repository: str | None = None  # GitHub の owner/name（AI 分析から改善 issue を作る宛先 #71）

    @field_validator("constants", mode="before")
    @classmethod
    def _constants(cls, v: Any) -> Any:
        if not isinstance(v, dict):
            raise ValueError("constants は 名前: 値 のマッピングで指定してください")
        problems = [p for k, x in v.items() if (p := constant_problem(k, x))]
        if problems:
            raise ValueError(" / ".join(problems))
        return v

    @field_validator("repository")
    @classmethod
    def _repository(cls, v: str | None) -> str | None:
        if v is not None and (not _REPOSITORY_RE.match(v) or v.split("/")[1] in (".", "..")):
            raise ValueError("repository は GitHub の owner/name 形式で指定してください")
        return v

    @property
    def effective_error_rules(self) -> tuple[ErrorRule, ...]:
        return DEFAULT_ERROR_RULES if self.error_rules is None else tuple(self.error_rules)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"id は {ID_PATTERN} に一致させてください")
        return v


class AppsFile(_Strict):
    apps: list[App] = []
