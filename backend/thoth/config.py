"""設定ローダー（dataclass + 検証）。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

DEFAULT_APPS_PATH = "../config/apps.yaml"
DEFAULT_CONFIG_PATH = "../config/config.yaml"  # backend/ 基準
CONFIG_ENV = "THOTH_CONFIG"
BACKEND_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    """設定が不正な場合のエラー。"""


@dataclass(frozen=True)
class BackendConfig:
    port: int = 8900


@dataclass(frozen=True)
class FrontendConfig:
    port: int = 3900


@dataclass(frozen=True)
class DbConfig:
    path: str = "../data/thoth.db"


@dataclass(frozen=True)
class LogConfig:
    dir: str = "../logs"


@dataclass(frozen=True)
class HealthConfig:
    retention_days: int = 7  # ヘルスチェック履歴の保持期間（日）


@dataclass(frozen=True)
class ErrorsConfig:
    interval: int = 10  # エラー検知でログを読む間隔（秒）
    retention_days: int = 30  # 検知結果の保持期間（日）


@dataclass(frozen=True)
class NotifyConfig:
    """Slack 通知（#17）。Webhook URL は設定ファイルに書かず .env / 環境変数で渡す。"""

    interval: int = 10  # 通知対象を調べる間隔（秒）
    min_severity: str = "error"  # 通知するエラー検知の重要度の下限（error / warn）
    health: bool = True  # ヘルスチェックの異常（unhealthy）と回復を通知する
    auto_restart: bool = True  # 自動再起動の上限到達を通知する
    cooldown: int = 600  # 同じ対象を再通知しない秒数（その間の件数はまとめて後で通知）
    include_line: bool = True  # エラー検知の通知にログ行（先頭 200 文字）を含める
    temperature: bool = True  # PC の温度の閾値超過と回復を通知する（#95）


@dataclass(frozen=True)
class AiConfig:
    """AI ログ分析（#20）。Claude Code CLI（``claude -p``）をワンショットで実行する。"""

    command: str = "claude"  # 実行するコマンド（PATH 上の名前か絶対パス）
    timeout: int = 300  # 1 回の分析のタイムアウト（秒）
    context_lines: int = 200  # 検知行を含めて渡すログの最大行数
    retention_days: int = 30  # 分析結果の保持期間（日）
    model: str | None = None  # --model に渡す値（省略時は CLI の既定）


@dataclass(frozen=True)
class GithubConfig:
    """AI 分析から改善 issue を作る（#71）。GitHub CLI（``gh``）のログイン状態を使う。"""

    command: str = "gh"  # 実行するコマンド（PATH 上の名前か絶対パス）
    timeout: int = 30  # issue 作成のタイムアウト（秒）
    labels: tuple[str, ...] = ()  # 作成する issue に付けるラベル


NOTIFY_SEVERITIES = ("error", "warn")
RESOURCES_MIN_INTERVAL = 5  # 収集の負荷を抑えるため、これより短い間隔は指定できない


@dataclass(frozen=True)
class ResourcesConfig:
    """CPU・メモリ収集（#18）。"""

    interval: int = 30  # 収集間隔（秒）。下限 RESOURCES_MIN_INTERVAL
    retention_days: int = 7  # 収集結果（間引き後を含む）の保持期間（日）
    raw_retention_hours: int = (
        24  # 生データ（収集間隔ごと）の保持期間（時間）。以降は 5 分平均に間引く
    )


@dataclass(frozen=True)
class TemperatureConfig:
    """PC の CPU・GPU 温度の収集（#95）。Apple Silicon の macmon を使う。"""

    enabled: bool = True  # 取得できない環境では何も保存しない
    interval: int | None = None  # 収集間隔（秒）。省略時は resources.interval
    command: str = "macmon"  # 実行するコマンド（名前か絶対パス）
    warn_celsius: float = 85.0
    critical_celsius: float = 95.0


CAFFEINATE_FLAGS = ("-i", "-d", "-m", "-s", "-u")


@dataclass(frozen=True)
class CaffeinateConfig:
    """スリープ防止（#78）。macOS の caffeinate を thoth が起動・停止する。"""

    command: str = "/usr/bin/caffeinate"  # 実行するコマンド（PATH 上の名前か絶対パス）
    flags: tuple[str, ...] = ("-i",)  # 渡すフラグ。CAFFEINATE_FLAGS の許可リストに限る
    enabled_on_start: bool = False  # 初回起動時（DB に状態が無いとき）に有効にするか


@dataclass(frozen=True)
class SelfMonitorConfig:
    """thoth 自身の監視（#72）。組み込みアプリ THOTH をログ・エラー検知・リソースの対象にする。"""

    enabled: bool = True


@dataclass(frozen=True)
class AppsConfig:
    path: str | None = None  # 未指定時は DEFAULT_APPS_PATH（無くても可）。明示時は必須


MODE_NAMES = ("local", "lan", "vpn")
_CONSTANT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class Config:
    instance: str = "default"
    backend: BackendConfig = field(default_factory=BackendConfig)
    frontend: FrontendConfig = field(default_factory=FrontendConfig)
    db: DbConfig = field(default_factory=DbConfig)
    log: LogConfig = field(default_factory=LogConfig)
    apps: AppsConfig = field(default_factory=AppsConfig)
    health: HealthConfig = field(default_factory=HealthConfig)
    errors: ErrorsConfig = field(default_factory=ErrorsConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    resources: ResourcesConfig = field(default_factory=ResourcesConfig)
    ai: AiConfig = field(default_factory=AiConfig)
    github: GithubConfig = field(default_factory=GithubConfig)
    caffeinate: CaffeinateConfig = field(default_factory=CaffeinateConfig)
    self_monitor: SelfMonitorConfig = field(default_factory=SelfMonitorConfig)
    temperature: TemperatureConfig = field(default_factory=TemperatureConfig)
    # 全体共通の定数（#92）。アプリの env の ``${NAME}`` の展開元（thoth の環境変数より優先）
    constants: dict[str, str] = field(default_factory=dict)
    # アプリが modes を省略したときに使う既定（モード名 → env）
    modes: dict[str, dict[str, str]] = field(default_factory=lambda: {"local": {}})

    def resolve_path(self, value: str) -> Path:
        """相対パスは backend/ 基準で解決する。"""
        p = Path(value)
        return p if p.is_absolute() else (BACKEND_ROOT / p).resolve()


def _section(data: Any, name: str, cls: type) -> dict[str, Any]:
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{name} はマッピングで指定してください")
    allowed = {f.name for f in fields(cls)}
    unknown = set(data) - allowed
    if unknown:
        raise ConfigError(f"{name} に未知のキーがあります: {sorted(unknown)}")
    return data


def _port(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise ConfigError(f"{name} は 1〜65535 の整数で指定してください")
    return value


def _nonempty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} は空でない文字列で指定してください")
    return value.strip()


def _positive(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"{name} は 1 以上の整数で指定してください")
    return value


def _bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{name} は true / false で指定してください")
    return value


def _notify(data: dict[str, Any]) -> NotifyConfig:
    d = NotifyConfig()
    sev = data.get("min_severity", d.min_severity)
    if sev not in NOTIFY_SEVERITIES:
        raise ConfigError(
            f"notify.min_severity は {' / '.join(NOTIFY_SEVERITIES)} で指定してください"
        )
    return NotifyConfig(
        interval=_positive(data.get("interval", d.interval), "notify.interval"),
        min_severity=sev,
        health=_bool(data.get("health", d.health), "notify.health"),
        auto_restart=_bool(data.get("auto_restart", d.auto_restart), "notify.auto_restart"),
        cooldown=_positive(data.get("cooldown", d.cooldown), "notify.cooldown"),
        include_line=_bool(data.get("include_line", d.include_line), "notify.include_line"),
        temperature=_bool(data.get("temperature", d.temperature), "notify.temperature"),
    )


def _resources(data: dict[str, Any]) -> ResourcesConfig:
    d = ResourcesConfig()
    interval = _positive(data.get("interval", d.interval), "resources.interval")
    if interval < RESOURCES_MIN_INTERVAL:
        raise ConfigError(
            f"resources.interval は {RESOURCES_MIN_INTERVAL} 以上の整数で指定してください"
        )
    return ResourcesConfig(
        interval=interval,
        retention_days=_positive(
            data.get("retention_days", d.retention_days), "resources.retention_days"
        ),
        raw_retention_hours=_positive(
            data.get("raw_retention_hours", d.raw_retention_hours),
            "resources.raw_retention_hours",
        ),
    )


def _celsius(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < 150:
        raise ConfigError(f"{name} は 0 より大きく 150 未満の数値で指定してください")
    return float(value)


def _temperature(data: dict[str, Any]) -> TemperatureConfig:
    d = TemperatureConfig()
    interval = data.get("interval", d.interval)
    if interval is not None:
        interval = _positive(interval, "temperature.interval")
        if interval < RESOURCES_MIN_INTERVAL:
            raise ConfigError(
                f"temperature.interval は {RESOURCES_MIN_INTERVAL} 以上の整数で指定してください"
            )
    warn = _celsius(data.get("warn_celsius", d.warn_celsius), "temperature.warn_celsius")
    critical = _celsius(
        data.get("critical_celsius", d.critical_celsius), "temperature.critical_celsius"
    )
    if critical < warn:
        raise ConfigError(
            "temperature.critical_celsius は temperature.warn_celsius 以上にしてください"
        )
    return TemperatureConfig(
        enabled=_bool(data.get("enabled", d.enabled), "temperature.enabled"),
        interval=interval,
        command=_nonempty_str(data.get("command", d.command), "temperature.command"),
        warn_celsius=warn,
        critical_celsius=critical,
    )


def _ai(data: dict[str, Any]) -> AiConfig:
    d = AiConfig()
    model = data.get("model", d.model)
    return AiConfig(
        command=_nonempty_str(data.get("command", d.command), "ai.command"),
        timeout=_positive(data.get("timeout", d.timeout), "ai.timeout"),
        context_lines=_positive(data.get("context_lines", d.context_lines), "ai.context_lines"),
        retention_days=_positive(data.get("retention_days", d.retention_days), "ai.retention_days"),
        model=None if model is None else _nonempty_str(model, "ai.model"),
    )


def _github(data: dict[str, Any]) -> GithubConfig:
    d = GithubConfig()
    labels = data.get("labels", list(d.labels))
    if not isinstance(labels, list):
        raise ConfigError("github.labels は文字列のリストで指定してください")
    return GithubConfig(
        command=_nonempty_str(data.get("command", d.command), "github.command"),
        timeout=_positive(data.get("timeout", d.timeout), "github.timeout"),
        labels=tuple(_nonempty_str(v, "github.labels の要素") for v in labels),
    )


def _caffeinate(data: dict[str, Any]) -> CaffeinateConfig:
    d = CaffeinateConfig()
    flags = data.get("flags", list(d.flags))
    if not isinstance(flags, list) or not flags:
        raise ConfigError("caffeinate.flags は 1 つ以上のフラグのリストで指定してください")
    for v in flags:
        if v not in CAFFEINATE_FLAGS:
            raise ConfigError(
                f"caffeinate.flags は {' / '.join(CAFFEINATE_FLAGS)} から指定してください"
            )
    return CaffeinateConfig(
        command=_nonempty_str(data.get("command", d.command), "caffeinate.command"),
        flags=tuple(dict.fromkeys(flags)),
        enabled_on_start=_bool(
            data.get("enabled_on_start", d.enabled_on_start), "caffeinate.enabled_on_start"
        ),
    )


def _constants(value: Any) -> dict[str, str]:
    from thoth.process.env import SECRET_THOTH_VARS

    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError("constants は 名前: 文字列 のマッピングで指定してください")
    for k, v in value.items():
        if not isinstance(k, str) or not _CONSTANT_NAME_RE.match(k):
            raise ConfigError(
                f"constants のキー {k!r} は [A-Za-z_][A-Za-z0-9_]* で指定してください"
            )
        if k in SECRET_THOTH_VARS:
            raise ConfigError(f"constants.{k} は秘密情報のため定義できません")
        if not isinstance(v, str):
            raise ConfigError(f"constants.{k} は文字列で指定してください")
    return dict(value)


def _modes(value: Any) -> dict[str, dict[str, str]]:
    if value is None:
        return {"local": {}}
    if not isinstance(value, dict) or not value:
        raise ConfigError("modes は 1 つ以上のモードを持つマッピングで指定してください")
    out: dict[str, dict[str, str]] = {}
    for name, m in value.items():
        if name not in MODE_NAMES:
            raise ConfigError(f"modes のキーは {' / '.join(MODE_NAMES)} で指定してください")
        if m is None:
            m = {}
        if not isinstance(m, dict) or set(m) - {"env"}:
            raise ConfigError(f"modes.{name} は env のみを持つマッピングで指定してください")
        env = m.get("env") or {}
        if not isinstance(env, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in env.items()
        ):
            raise ConfigError(f"modes.{name}.env は 文字列: 文字列 のマッピングで指定してください")
        out[name] = dict(env)
    return out


def parse_config(raw: Any) -> Config:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError("設定ファイルのトップレベルはマッピングで指定してください")
    unknown = set(raw) - {
        "instance",
        "backend",
        "frontend",
        "db",
        "log",
        "apps",
        "health",
        "errors",
        "notify",
        "resources",
        "ai",
        "github",
        "caffeinate",
        "self_monitor",
        "temperature",
        "constants",
        "modes",
    }
    if unknown:
        raise ConfigError(f"未知のキーがあります: {sorted(unknown)}")

    d = Config()
    b = _section(raw.get("backend"), "backend", BackendConfig)
    f = _section(raw.get("frontend"), "frontend", FrontendConfig)
    db = _section(raw.get("db"), "db", DbConfig)
    lg = _section(raw.get("log"), "log", LogConfig)
    ap = _section(raw.get("apps"), "apps", AppsConfig)
    hl = _section(raw.get("health"), "health", HealthConfig)
    er = _section(raw.get("errors"), "errors", ErrorsConfig)
    nt = _section(raw.get("notify"), "notify", NotifyConfig)
    rs = _section(raw.get("resources"), "resources", ResourcesConfig)
    ai = _section(raw.get("ai"), "ai", AiConfig)
    gh = _section(raw.get("github"), "github", GithubConfig)
    cf = _section(raw.get("caffeinate"), "caffeinate", CaffeinateConfig)
    sm = _section(raw.get("self_monitor"), "self_monitor", SelfMonitorConfig)
    tm = _section(raw.get("temperature"), "temperature", TemperatureConfig)
    days = _positive(hl.get("retention_days", d.health.retention_days), "health.retention_days")
    return Config(
        instance=_nonempty_str(raw.get("instance", d.instance), "instance"),
        backend=BackendConfig(port=_port(b.get("port", d.backend.port), "backend.port")),
        frontend=FrontendConfig(port=_port(f.get("port", d.frontend.port), "frontend.port")),
        db=DbConfig(path=_nonempty_str(db.get("path", d.db.path), "db.path")),
        log=LogConfig(dir=_nonempty_str(lg.get("dir", d.log.dir), "log.dir")),
        apps=AppsConfig(path=_nonempty_str(ap["path"], "apps.path") if "path" in ap else None),
        health=HealthConfig(retention_days=days),
        errors=ErrorsConfig(
            interval=_positive(er.get("interval", d.errors.interval), "errors.interval"),
            retention_days=_positive(
                er.get("retention_days", d.errors.retention_days), "errors.retention_days"
            ),
        ),
        notify=_notify(nt),
        resources=_resources(rs),
        ai=_ai(ai),
        github=_github(gh),
        caffeinate=_caffeinate(cf),
        self_monitor=SelfMonitorConfig(
            enabled=_bool(sm.get("enabled", d.self_monitor.enabled), "self_monitor.enabled")
        ),
        temperature=_temperature(tm),
        constants=_constants(raw.get("constants")),
        modes=_modes(raw.get("modes")),
    )


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    """設定を読み込む。

    暗黙のデフォルトパスが無い場合のみ既定値で動く。引数や THOTH_CONFIG で
    明示したパスが存在しない場合・不正な設定は ConfigError。
    """
    explicit = path if path is not None else os.environ.get(CONFIG_ENV)
    if explicit is not None and not str(explicit).strip():
        raise ConfigError("設定ファイルのパスが空です")
    p = Path(explicit if explicit is not None else DEFAULT_CONFIG_PATH)
    if not p.is_absolute():
        p = (BACKEND_ROOT / p).resolve()
    if not p.exists():
        if explicit is not None:
            raise ConfigError(f"設定ファイルが見つかりません: {p}")
        return Config()
    if not p.is_file():
        raise ConfigError(f"設定ファイルがファイルではありません: {p}")
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"YAML の解析に失敗しました: {e}") from e
    return parse_config(raw)
