"""読み込み済みアプリ定義の保持と原子的な差し替え。"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from pathlib import Path

from thoth.apps.loader import AppRegistry, load_apps
from thoth.apps.schema import App, Mode


class RegistryHolder:
    """``registry`` は制御系（apps.yaml のアプリだけ）、``monitored`` は監視系（組み込みアプリ
    THOTH を先頭に含む。#72）。thoth 自身を START/STOP できないよう両者を分ける。"""

    def __init__(
        self,
        path: Path,
        *,
        required: bool = False,
        builtin: App | None = None,
        default_modes: Mapping[str, Mode] | None = None,
    ):
        self._path = path
        self._default_modes = default_modes
        self._required = required
        self._builtin = builtin
        self._lock = threading.Lock()
        self._registry = load_apps(
            path, required=required, default_modes=default_modes
        )  # 不正なら AppsConfigError

    @property
    def registry(self) -> AppRegistry:
        return self._registry

    @property
    def monitored(self) -> AppRegistry:
        reg = self._registry
        if self._builtin is None:
            return reg
        return AppRegistry((self._builtin, *reg.apps))

    def reload(self) -> AppRegistry:
        """全体を検証し、成功時のみ差し替える。失敗時は AppsConfigError で旧定義を維持。"""
        with self._lock:  # 読み込みもロック内で行い、並行 reload の順序を保証する
            new = load_apps(self._path, required=self._required, default_modes=self._default_modes)
            self._registry = new
        return new
