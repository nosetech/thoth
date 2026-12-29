"""アプリ定義 YAML の読み込みと検証。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from thoth.apps.schema import (
    CONSTANT_NAME_PATTERN,
    App,
    AppsFile,
    Mode,
    ProcessService,
    constant_problem,
)

# 組み込みアプリ（thoth 自身の監視 #72）の id。apps.yaml では使えない
RESERVED_APP_IDS = frozenset({"thoth"})
_CONSTANT_REF_RE = re.compile(rf"\$\{{({CONSTANT_NAME_PATTERN})\}}")
_PORT_VALUE_RE = re.compile(r"-?[0-9]{1,10}")  # 範囲はスキーマが検証する


class AppsConfigError(Exception):
    """アプリ定義が不正な場合のエラー。errors に全エラーを持つ。"""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("\n".join(errors))


@dataclass(frozen=True)
class AppRegistry:
    apps: tuple[App, ...] = ()

    def get(self, app_id: str) -> App | None:
        return next((a for a in self.apps if a.id == app_id), None)


def _fmt_loc(loc: tuple[Any, ...], prefix: str) -> str:
    out = prefix
    for part in loc:
        out += f"[{part}]" if isinstance(part, int) else f".{part}" if out else str(part)
    return out


def _substitute(value: Any, constants: Mapping[str, str]) -> Any:
    """文字列内の定数の参照だけを置き換える。定数でない ``${...}`` と文字列以外はそのまま。"""
    if not isinstance(value, str):
        return value
    return _CONSTANT_REF_RE.sub(lambda m: constants.get(m[1], m[0]), value)


def _substitute_argv(value: Any, constants: Mapping[str, str]) -> Any:
    if not isinstance(value, list):
        return value
    return [_substitute(v, constants) for v in value]


def _substitute_env(value: Any, constants: Mapping[str, str]) -> Any:
    if not isinstance(value, dict):
        return value
    return {k: _substitute(v, constants) for k, v in value.items()}


def _expand_service(
    svc: Any, constants: Mapping[str, str], declared: Any, where: str
) -> tuple[Any, dict[str, str | None]]:
    """サービス定義を展開する。2 つ目は ``port`` のエラー（位置 → 理由。None は報告済み）。"""
    if not isinstance(svc, dict):
        return svc, {}
    out = dict(svc)  # YAML のエイリアスで他のアプリと共有され得るので、元は書き換えない
    errs: dict[str, str | None] = {}
    if "env" in out:
        out["env"] = _substitute_env(out["env"], constants)
    for key in ("start", "stop"):
        if key in out:
            out[key] = _substitute_argv(out[key], constants)
    if "url" in out:
        out["url"] = _substitute(out["url"], constants)
    if isinstance(hc := out.get("healthcheck"), dict):
        hc = dict(hc)
        if "url" in hc:
            hc["url"] = _substitute(hc["url"], constants)
        if "command" in hc:
            hc["command"] = _substitute_argv(hc["command"], constants)
        out["healthcheck"] = hc
    port = out.get("port")
    if isinstance(port, str) and (m := _CONSTANT_REF_RE.fullmatch(port)):
        name, loc = m[1], f"{where}.port"
        if name not in constants:
            # 定義はあるが値などが不正な場合は、constants 側のエラーだけを出す
            # constants がマッピングでない場合も同じく、派生したエラーは出さない
            broken = not isinstance(declared, dict) or name in declared
            errs[loc] = None if broken else f"定数 {port} が constants にありません"
        elif _PORT_VALUE_RE.fullmatch(constants[name]):
            out["port"] = int(constants[name])
        else:
            errs[loc] = f"定数 {port} の値が整数ではありません"
    return out, errs


def _usable_constants(declared: Mapping[Any, Any]) -> dict[str, str]:
    return {k: str(v) for k, v in declared.items() if constant_problem(k, v) is None}


def _expand_constants(raw: Any) -> tuple[Any, dict[str, str | None]]:
    """アプリごとの ``constants``（#104）を、スキーマ検証の前に展開する。

    型が不正な箇所は展開せず、後段の検証エラーに任せる。
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("apps"), list):
        return raw, {}
    apps: list[Any] = []
    errs: dict[str, str | None] = {}
    for i, app in enumerate(raw["apps"]):
        if not isinstance(app, dict):
            apps.append(app)
            continue
        declared = app.get("constants", {})
        constants = _usable_constants(declared if isinstance(declared, dict) else {})
        out = dict(app)
        if "env" in out:
            out["env"] = _substitute_env(out["env"], constants)
        if isinstance(modes := out.get("modes"), dict):
            out["modes"] = {
                name: {**mode, "env": _substitute_env(mode["env"], constants)}
                if isinstance(mode, dict) and "env" in mode
                else mode
                for name, mode in modes.items()
            }
        if isinstance(services := out.get("services"), list):
            expanded = []
            for j, svc in enumerate(services):
                new, svc_errs = _expand_service(
                    svc, constants, declared, f"apps[{i}].services[{j}]"
                )
                expanded.append(new)
                errs.update(svc_errs)
            out["services"] = expanded
        apps.append(out)
    return {**raw, "apps": apps}, errs


def _with_default_modes(app: App, default_modes: Mapping[str, Mode]) -> App:
    """``modes`` を省略したアプリに既定の modes を適用する（env の定数も展開する）。"""
    constants = _usable_constants(app.constants)
    modes = {
        name: Mode(env=_substitute_env(mode.env, constants)) for name, mode in default_modes.items()
    }
    return app.model_copy(update={"modes": modes})


def _parse_file(path: Path) -> tuple[list[App], list[str]]:
    name = path.name
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        return [], [f"{name}: YAML の解析に失敗しました: {e}"]
    if raw is None:
        raw = {}
    raw, port_errs = _expand_constants(raw)
    errs = [f"{name}: {loc}: {msg}" for loc, msg in port_errs.items() if msg is not None]
    try:
        parsed = AppsFile.model_validate(raw)
    except ValidationError as e:
        for d in e.errors(include_url=False):
            loc = tuple(p for p in d["loc"])
            # discriminated union のタグ名（process/scheduled）は位置から除く
            loc = tuple(p for p in loc if p not in ("process", "scheduled"))
            where = _fmt_loc(loc, "")
            if where not in port_errs:  # 定数の展開で報告済み
                errs.append(f"{name}: {where}: {d['msg']}")
        return [], errs
    if errs:
        return [], errs
    return list(parsed.apps), []


def _resolve_dir(base: Path, value: str, app_workdir: Path | None = None) -> Path:
    p = Path(value).expanduser()
    if p.is_absolute():
        return p
    return (app_workdir or base) / p


def _constant_env_conflicts(app: App, base: str, default_modes: bool) -> list[str]:
    """constants の名前と env のキー（アプリ・サービス・モード）の重複（#104）。"""
    envs = [(f"{base}.env", app.env)]
    envs += [(f"{base}.services[{j}].env", s.env) for j, s in enumerate(app.services)]
    note = "（config.yaml の modes）" if default_modes else ""
    envs += [(f"{base}.modes.{n}.env{note}", m.env) for n, m in app.modes.items()]
    return [
        f"{where}.{key}: constants の名前と重複しています"
        for where, env in envs
        for key in env
        if key in app.constants
    ]


def _validate_semantics(apps: list[App], sources: list[str], defaulted: list[bool]) -> list[str]:
    errs: list[str] = []
    seen_app: dict[str, int] = {}
    ports: dict[int, str] = {}
    for i, app in enumerate(apps):
        src = sources[i]
        base = f"{src}: apps[{i}]"
        if app.id in RESERVED_APP_IDS:
            errs.append(f"{base}.id: id '{app.id}' は組み込みアプリ用に予約されています")
        if app.id in seen_app:
            errs.append(f"{base}.id: id '{app.id}' が重複しています")
        seen_app[app.id] = i
        errs.extend(_constant_env_conflicts(app, base, defaulted[i]))
        wd = Path(app.workdir).expanduser()
        if not wd.is_absolute():
            errs.append(f"{base}.workdir: 絶対パス（~ 可）で指定してください")
        elif not wd.is_dir():
            errs.append(f"{base}.workdir: ディレクトリが存在しません: {wd}")
        ids = [s.id for s in app.services]
        for j, svc in enumerate(app.services):
            sp = f"{base}.services[{j}]"
            if ids.count(svc.id) > 1 and ids.index(svc.id) != j:
                errs.append(f"{sp}.id: id '{svc.id}' がアプリ内で重複しています")
            for dep in svc.depends_on:
                if dep not in ids:
                    errs.append(f"{sp}.depends_on: 存在しないサービス '{dep}' を参照しています")
                elif dep == svc.id:
                    errs.append(f"{sp}.depends_on: 自身を参照しています")
            if svc.workdir is not None and wd.is_absolute():
                swd = _resolve_dir(wd, svc.workdir, wd)
                if not swd.is_dir():
                    errs.append(f"{sp}.workdir: ディレクトリが存在しません: {swd}")
            if isinstance(svc, ProcessService) and svc.port is not None:
                owner = f"{app.id}/{svc.id}"
                if svc.port in ports:
                    errs.append(
                        f"{sp}.port: ポート {svc.port} が {ports[svc.port]} と重複しています"
                    )
                else:
                    ports[svc.port] = owner
        rule_ids: set[str] = set()
        for k, rule in enumerate(app.error_rules or []):
            rp = f"{base}.error_rules[{k}]"
            if rule.id in rule_ids:
                errs.append(f"{rp}.id: id '{rule.id}' がアプリ内で重複しています")
            rule_ids.add(rule.id)
            for sid in rule.services:
                if sid not in ids:
                    errs.append(f"{rp}.services: 存在しないサービス '{sid}' を参照しています")
        cycle = _find_cycle({s.id: list(s.depends_on) for s in app.services})
        if cycle:
            errs.append(f"{base}.services: depends_on が循環しています: {' -> '.join(cycle)}")
    return errs


def _find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    state: dict[str, int] = {}

    def visit(n: str, stack: list[str]) -> list[str] | None:
        state[n] = 1
        stack.append(n)
        for m in graph.get(n, []):
            if m not in graph:
                continue
            if state.get(m) == 1:
                return [*stack[stack.index(m) :], m]
            if state.get(m) is None and (c := visit(m, stack)):
                return c
        stack.pop()
        state[n] = 2
        return None

    for n in graph:
        if state.get(n) is None and (c := visit(n, [])):
            return c
    return None


def load_apps(
    path: str | Path,
    *,
    required: bool = False,
    default_modes: Mapping[str, Mode] | None = None,
) -> AppRegistry:
    """``apps.yaml`` と同階層の ``apps.d/*.yaml``（辞書順）を読み込む。

    ``modes`` を省略したアプリには ``default_modes``（config.yaml の modes）を適用する。
    ファイルが無ければ空の定義。不正な場合は全エラーをまとめた AppsConfigError。
    """
    p = Path(path)
    files: list[Path] = []
    if required and not p.exists():
        raise AppsConfigError([f"{p}: アプリ定義ファイルが見つかりません"])
    if p.exists():
        if not p.is_file():
            raise AppsConfigError([f"{p}: ファイルではありません"])
        files.append(p)
    d = p.parent / "apps.d"
    if d.is_dir():
        files.extend(sorted(d.glob("*.yaml")))

    apps: list[App] = []
    sources: list[str] = []
    defaulted: list[bool] = []  # config.yaml の modes を適用したか
    errors: list[str] = []
    for f in files:
        parsed, errs = _parse_file(f)
        errors.extend(errs)
        for app in parsed:
            use_default = default_modes is not None and "modes" not in app.model_fields_set
            apps.append(_with_default_modes(app, default_modes) if use_default else app)
            defaulted.append(use_default)
        sources.extend([f.name] * len(parsed))
    if not errors:
        errors = _validate_semantics(apps, sources, defaulted)
    if errors:
        raise AppsConfigError(errors)
    return AppRegistry(tuple(apps))
