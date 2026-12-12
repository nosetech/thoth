"""起動コマンドと環境変数の組み立て（``${VAR}`` 展開は許可された変数のみ）。"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping

from thoth.apps.schema import App, ProcessService

ALLOWED_THOTH_VARS = ("LAN_IP", "TAILSCALE_IP")
# thoth 自身の秘密情報。管理対象アプリ・ヘルスチェックの子プロセスには渡さない
SECRET_THOTH_VARS = ("THOTH_SLACK_WEBHOOK_URL",)
# thoth 自身のプロセス名の設定（#82）。同名の変数を使うアプリに引き継がない
PROCESS_NAME_THOTH_VARS = ("BACKEND_PROCESS_NAME", "FRONTEND_PROCESS_NAME")
_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ProcessConfigError(Exception):
    """起動に必要な設定（モード・変数展開など）が解決できない場合のエラー。"""


def _expand(value: str, lookup: Mapping[str, str], what: str) -> str:
    def repl(m: re.Match[str]) -> str:
        name = m.group(1)
        if name not in lookup:
            raise ProcessConfigError(f"{what}: 未定義の変数 ${{{name}}} を参照しています")
        return lookup[name]

    return _VAR_RE.sub(repl, value)


def public_ips(
    constants: Mapping[str, str] | None = None, thoth_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """LAN_IP / TAILSCALE_IP のうち有効な IP を返す（constants を環境変数より優先）。

    0.0.0.0 / ループバック / マルチキャストは起動時検証と同様に除外する。
    """
    src = os.environ if thoth_env is None else thoth_env
    out: dict[str, str] = {}
    for name in ALLOWED_THOTH_VARS:
        raw = ((constants or {}).get(name) or src.get(name, "")).strip()
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if ip.is_unspecified or ip.is_multicast or ip.is_loopback:
            continue
        out[name] = raw
    return out


def build_env(
    app: App,
    svc: ProcessService,
    mode: str,
    thoth_env: Mapping[str, str] | None = None,
    constants: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """(子プロセスの環境変数, 定義済み env) を返す。

    thoth の LAN_IP / TAILSCALE_IP は選択中モードが参照した場合のみ子に渡す。
    ``${NAME}`` の展開元の優先順位は「App/Service/モードの env ＞ constants ＞ thoth の環境変数」。
    thoth の秘密情報（Slack の Webhook URL）とプロセス名の設定は子に渡さない。
    定義済み env は argv の ``${VAR}`` 展開元になる。
    """
    src = os.environ if thoth_env is None else thoth_env
    if mode not in app.modes:
        raise ProcessConfigError(f"モード '{mode}' はアプリ '{app.id}' に定義されていません")
    raw = {**app.env, **svc.env, **app.modes[mode].env}
    # 展開元: thoth の許可リスト変数 < 設定の constants < ``${`` を含まない定義済み env
    lookup = {k: src[k] for k in ALLOWED_THOTH_VARS if k in src}
    lookup.update(constants or {})
    lookup.update({k: v for k, v in raw.items() if "${" not in v})
    merged = {k: _expand(v, lookup, f"env.{k}") for k, v in raw.items()}
    if "LAN_IP" in merged and "TAILSCALE_IP" in merged:
        raise ProcessConfigError("LAN_IP と TAILSCALE_IP は同時に指定できません")
    for name in ALLOWED_THOTH_VARS:
        if name in merged:
            try:
                ip = ipaddress.ip_address(merged[name])
            except ValueError:
                raise ProcessConfigError(f"{name} が IP アドレスではありません") from None
            if ip.is_unspecified or ip.is_multicast or ip.is_loopback:
                # 0.0.0.0 等は全インターフェースへ公開してしまうため不可
                raise ProcessConfigError(f"{name} に使えない IP アドレスです")
    excluded = {*ALLOWED_THOTH_VARS, *SECRET_THOTH_VARS, *PROCESS_NAME_THOTH_VARS}
    child = {k: v for k, v in src.items() if k not in excluded}
    child.update(merged)
    return child, merged


def resolve_argv(argv: list[str], defined: Mapping[str, str], what: str) -> list[str]:
    """argv の ``${VAR}`` を定義済み env のみで展開する（シェルは経由しない）。"""
    return [_expand(a, defined, what) for a in argv]
