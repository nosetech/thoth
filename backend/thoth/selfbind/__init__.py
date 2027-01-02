"""thoth 自身の公開モード（local / lan / vpn）の状態ファイルと IP の解決（#108）。

起動スクリプト（``python -m thoth.selfbind``）と API が同じ解決を使う。thoth は IP を探索しない。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from thoth.config import Config
from thoth.notify import slack
from thoth.process.env import public_ips

MODES = ("local", "lan", "vpn")
MODE_IP_VAR = {"lan": "LAN_IP", "vpn": "TAILSCALE_IP"}
LOOPBACK = "127.0.0.1"


def state_path(cfg: Config) -> Path:
    """保存したモードの状態ファイル（シェルからも読む）。"""
    return cfg.resolve_path(cfg.log.dir) / f"thoth.{cfg.instance}.bind_mode"


def load_mode(cfg: Config) -> str | None:
    """保存したモード。未保存・不正な内容は None（従来どおりの動作）。"""
    try:
        mode = state_path(cfg).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return mode if mode in MODES else None


def save_mode(cfg: Config, mode: str | None) -> None:
    """モードを保存する。None は未保存に戻す。"""
    path = state_path(cfg)
    if mode is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(f"{mode}\n", encoding="utf-8")
    os.replace(tmp, path)


def _sources(environ: Mapping[str, str] | None, dotenv: Path | None) -> dict[str, str]:
    """環境変数（空でないもの）を ``.env`` より優先してまとめる。"""
    env = os.environ if environ is None else environ
    merged = slack.read_dotenv(slack.DOTENV_PATH if dotenv is None else dotenv)
    merged.update({k: v for k, v in env.items() if v.strip()})
    return merged


def self_ips(
    cfg: Config, environ: Mapping[str, str] | None = None, dotenv: Path | None = None
) -> dict[str, str]:
    """有効な LAN_IP / TAILSCALE_IP（config.yaml の constants → 環境変数 → .env の順）。"""
    return public_ips(cfg.constants, _sources(environ, dotenv))


def ip_problem(
    cfg: Config, mode: str, environ: Mapping[str, str] | None = None, dotenv: Path | None = None
) -> str | None:
    """モードの IP が解決できない理由。使えるなら None（値は理由に含めない）。"""
    name = MODE_IP_VAR.get(mode)
    if name is None or name in self_ips(cfg, environ, dotenv):
        return None
    raw = cfg.constants.get(name) or _sources(environ, dotenv).get(name, "")
    if raw.strip():
        return f"{name} が使えない値です（IP アドレスではないか、公開に使えないアドレスです）"
    return f"{name} が設定されていません"


def host_for(
    cfg: Config, mode: str, environ: Mapping[str, str] | None = None, dotenv: Path | None = None
) -> str | None:
    """モードで bind するホスト。IP が解決できなければ None。"""
    if mode == "local":
        return LOOPBACK
    return self_ips(cfg, environ, dotenv).get(MODE_IP_VAR[mode])


def url_for(host: str, port: int) -> str:
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
