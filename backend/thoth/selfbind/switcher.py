"""frontend の公開モードの切り替え（#108）。

backend は動き続け、frontend だけを再起動する。再起動は ``scripts/restart_frontend.sh`` を
argv・``shell=False``・``start_new_session`` で実行し、起動を確認できなければ元に戻す。
停止・状態判定は記録した PID / launchd のラベルで行い、名前やポートからは探さない。
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import plistlib
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import psutil

from thoth import selfbind
from thoth.config import BACKEND_ROOT, Config
from thoth.notify import slack

logger = logging.getLogger(__name__)

ROOT = BACKEND_ROOT.parent
SCRIPT = ROOT / "scripts" / "restart_frontend.sh"
MODE_LABEL = {"local": "ローカル", "lan": "LAN", "vpn": "Tailscale"}
UNSUPPORTED_REASON = (
    "frontend が start.sh または service.sh（launchd）で起動されていないため切り替えできません"
)
SCRIPT_TIMEOUT = 120.0
READY_TIMEOUT = 90.0
RESPONSE_DELAY = 1.5  # 応答がブラウザに届くまで再起動を待つ秒数
_PID_RE = re.compile(r"^\s*pid = (\d+)", re.M)


class SwitchError(Exception):
    """切り替えを受け付けられない。``kind`` は ``invalid``（422）か ``conflict``（409）。"""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class RestartInterrupted(Exception):
    """再起動スクリプトがシグナルで止められた（thoth の停止など）。起動し直してはいけない。"""


@dataclass(frozen=True)
class LastResult:
    source: str | None
    target: str
    ok: bool
    rolled_back: bool
    message: str | None
    url: str
    finished_at: str


@dataclass(frozen=True)
class Frontend:
    """稼働中の frontend。``method`` は ``launchd`` か ``manual``（start.sh）。"""

    method: str
    pid: int | None


def _norm_ip(host: str) -> str:
    """IPv6 の表記ゆれ（省略形・大文字）を揃える。"""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return host


def _same_dir(a: str | Path, b: Path) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


class Launcher:
    """起動方法の判定・待ち受けの確認・再起動（テストで差し替える）。"""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def _launchd(self) -> Frontend | None:
        if sys.platform != "darwin":
            return None
        label = f"com.nosetech.thoth.{self.cfg.instance}.frontend"
        plist = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
        try:
            with plist.open("rb") as f:
                workdir = plistlib.load(f).get("WorkingDirectory", "")
            # 同じ instance 名の別の展開先（運用と worktree など）は操作しない
            if not _same_dir(workdir, ROOT / "frontend"):
                return None
            r = subprocess.run(
                ["launchctl", "print", f"gui/{os.getuid()}/{label}"],
                shell=False,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, plistlib.InvalidFileException, subprocess.TimeoutExpired):
            return None
        if r.returncode != 0:
            return None
        m = _PID_RE.search(r.stdout)
        return Frontend("launchd", int(m.group(1)) if m else None)

    def _manual(self) -> Frontend | None:
        path = self.cfg.resolve_path(self.cfg.log.dir) / f"thoth.{self.cfg.instance}.frontend.pid"
        try:
            proc = psutil.Process(int(path.read_text(encoding="utf-8").strip()))
            # PID が別のプロセスに再利用されていないことを作業ディレクトリで確かめる
            if not _same_dir(proc.cwd(), ROOT / "frontend"):
                return None
        except (OSError, ValueError, psutil.Error):
            return None
        return Frontend("manual", proc.pid)

    def _forget_stale_pid(self) -> None:
        """PID が別のプロセスに再利用されていたら、スクリプトが止めないように記録を消す。"""
        path = self.cfg.resolve_path(self.cfg.log.dir) / f"thoth.{self.cfg.instance}.frontend.pid"
        if path.exists() and self._manual() is None:
            path.unlink(missing_ok=True)

    def detect(self) -> Frontend | None:
        return self._launchd() or self._manual()

    def listen_hosts(self, frontend: Frontend) -> set[str]:
        """frontend（子を含む）が frontend.port で待ち受けているアドレス。"""
        if frontend.pid is None:
            return set()
        try:
            root = psutil.Process(frontend.pid)
            procs = [root, *root.children(recursive=True)]
        except psutil.Error:
            return set()
        hosts: set[str] = set()
        for p in procs:
            try:
                for c in p.net_connections(kind="tcp"):
                    if c.status == psutil.CONN_LISTEN and c.laddr.port == self.cfg.frontend.port:
                        hosts.add(_norm_ip(c.laddr.ip))
            except psutil.Error:
                continue
        return hosts

    def responds(self, url: str) -> bool:
        # プロキシ環境変数を使わず、直接つなぐ
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"{url}/", timeout=10) as res:
                return res.status < 500
        except urllib.error.HTTPError as e:
            return e.code < 500
        except (OSError, ValueError):
            return False

    def restart(self, method: str, host: str) -> None:
        """frontend を ``host`` で起動し直す。失敗は ``RuntimeError``。"""
        if method == "manual":
            self._forget_stale_pid()
        log = self.cfg.resolve_path(self.cfg.log.dir) / f"thoth.{self.cfg.instance}.bind_mode.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        public = "0" if host == selfbind.LOOPBACK else "1"
        try:
            with log.open("ab") as out:
                r = subprocess.run(
                    ["bash", str(SCRIPT), method, host, public],
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    timeout=SCRIPT_TIMEOUT,
                    check=False,
                )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise RuntimeError(f"再起動スクリプトを実行できません（{type(e).__name__}）") from None
        if r.returncode < 0:
            raise RestartInterrupted("再起動スクリプトが中断されました")
        if r.returncode != 0:
            raise RuntimeError(
                f"再起動スクリプトが失敗しました（終了コード {r.returncode}。ログ: {log.name}）"
            )


class BindModeSwitcher:
    def __init__(
        self,
        cfg: Config,
        launcher: Launcher | None = None,
        *,
        notify: Callable[[str], None] | None = None,
        sleep: Callable[[float], None] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cfg = cfg
        self.launcher = launcher or Launcher(cfg)
        self._notify = notify or _notify_slack
        self._stopping = threading.Event()
        self._sleep = sleep or self._stopping.wait
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._switching = False
        self._thread: threading.Thread | None = None

    # ---- 状態 ----

    @property
    def switching(self) -> bool:
        return self._switching

    def current_mode(self, frontend: Frontend | None) -> str | None:
        """実際の待ち受けアドレスからのモード。確認できなければ保存した値。"""
        if frontend is not None:
            hosts = self.launcher.listen_hosts(frontend)
            for mode in selfbind.MODES:
                host = selfbind.host_for(self.cfg, mode)
                if host is not None and _norm_ip(host) in hosts:
                    return mode
        return selfbind.load_mode(self.cfg)

    def url_of(self, mode: str) -> str | None:
        host = selfbind.host_for(self.cfg, mode)
        return None if host is None else selfbind.url_for(host, self.cfg.frontend.port)

    def _last_path(self) -> Path:
        path = selfbind.state_path(self.cfg)
        return path.with_name(path.name + ".last.json")

    def last_result(self) -> LastResult | None:
        try:
            return LastResult(**json.loads(self._last_path().read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None

    # ---- 切り替え ----

    def request(self, mode: str) -> str:
        """切り替えを受け付けて新しい URL を返す。再起動は別スレッドで行う。"""
        with self._lock:
            if self._switching:
                raise SwitchError("conflict", "切り替え中です。完了してから操作してください")
            frontend = self.launcher.detect()
            if frontend is None:
                raise SwitchError("invalid", UNSUPPORTED_REASON)
            problem = selfbind.ip_problem(self.cfg, mode)
            if problem:
                raise SwitchError("invalid", problem)
            source = self.current_mode(frontend)
            if source == mode:
                raise SwitchError("invalid", f"既に{MODE_LABEL[mode]}モードです")
            host = selfbind.host_for(self.cfg, mode)
            assert host is not None
            # 切り戻し用に、いまの待ち受けアドレスと保存値を覚えておく
            hosts = self.launcher.listen_hosts(frontend)
            old_host = selfbind.host_for(self.cfg, source) if source else None
            if old_host is None:
                old_host = next(iter(sorted(hosts)), selfbind.LOOPBACK)
            self._switching = True
            self._thread = threading.Thread(
                target=self._run,
                args=(frontend.method, source, mode, old_host, host),
                name="bind-mode-switch",
            )
            self._thread.start()
        return selfbind.url_for(host, self.cfg.frontend.port)

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def stop(self) -> None:
        """thoth の終了時に呼ぶ。以降は確認も切り戻しもしない（停止した frontend を起こさない）。"""
        self._stopping.set()
        self.join(SCRIPT_TIMEOUT)

    def _ready(self, host: str) -> bool:
        frontend = self.launcher.detect()
        return (
            frontend is not None
            and _norm_ip(host) in self.launcher.listen_hosts(frontend)
            and self.launcher.responds(selfbind.url_for(host, self.cfg.frontend.port))
        )

    def _wait_ready(self, host: str) -> bool:
        deadline = self._monotonic() + READY_TIMEOUT
        while not self._stopping.is_set():
            if self._ready(host):
                return True
            if self._monotonic() >= deadline:
                break
            self._sleep(1.0)
        return False

    def _start(self, method: str, host: str) -> str | None:
        """再起動して応答を確認する。成功は None、失敗は理由（想定外の例外も失敗にする）。"""
        try:
            self.launcher.restart(method, host)
            return None if self._wait_ready(host) else "新しい URL で応答がありません"
        except RestartInterrupted:
            raise
        except RuntimeError as e:
            return str(e)
        except Exception as e:
            logger.exception("frontend の再起動に失敗しました")
            return f"切り替え中にエラーが発生しました（{type(e).__name__}）"

    def _still_serving(self, host: str) -> bool:
        try:
            return self._ready(host)
        except Exception:
            logger.warning("frontend の状態を確認できません", exc_info=True)
            return False

    def _run(self, method: str, source: str | None, target: str, old_host: str, host: str) -> None:
        ok, rolled_back, message = False, False, None
        previous = selfbind.load_mode(self.cfg)
        try:
            self._sleep(RESPONSE_DELAY)
            if self._stopping.is_set():
                return
            selfbind.save_mode(self.cfg, target)
            message = self._start(method, host)
            ok = message is None
            if not ok:
                selfbind.save_mode(self.cfg, previous)
                if self._stopping.is_set():
                    return
                back = self._start(method, old_host)
                # 停止する前に失敗した場合は、元の frontend が動き続けている
                rolled_back = back is None or self._still_serving(old_host)
                if not rolled_back:
                    message = f"{message}。元に戻すことにも失敗しました: {back}"
        except RestartInterrupted as e:
            # stop.sh は backend より先にこのスクリプトを止める。切り戻すと停止後に起動してしまう
            selfbind.save_mode(self.cfg, previous)
            message = str(e)
            rolled_back = self._still_serving(old_host)
        except Exception as e:
            logger.exception("公開モードの切り替えに失敗しました")
            message = f"切り替え中にエラーが発生しました（{type(e).__name__}）"
        finally:
            if self._stopping.is_set() and not ok:
                self._switching = False
            else:
                url = selfbind.url_for(host if ok else old_host, self.cfg.frontend.port)
                finished_at = datetime.now(UTC).isoformat()
                self._finish(LastResult(source, target, ok, rolled_back, message, url, finished_at))

    def _finish(self, result: LastResult) -> None:
        try:
            path = self._last_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(asdict(result), ensure_ascii=False), encoding="utf-8")
        except OSError:
            logger.warning("切り替え結果を保存できません", exc_info=True)
        finally:
            self._switching = False
        src = MODE_LABEL.get(result.source or "", "不明")
        change = f"{src} → {MODE_LABEL[result.target]}"
        if result.ok:
            logger.info("公開モードを切り替えました: %s", change)
            text = f"公開モードを切り替えました: {change}\nURL: {result.url}"
        else:
            logger.error("公開モードの切り替えに失敗しました: %s: %s", change, result.message)
            back = (
                f"元のモードに戻しました\nURL: {result.url}"
                if result.rolled_back
                else "元のモードに戻せませんでした。Mac で確認してください"
            )
            text = f"公開モードの切り替えに失敗しました: {change}\n{result.message}\n{back}"
        self._notify(f"[thoth:{self.cfg.instance}] {slack.escape(text)}")


def _notify_slack(text: str) -> None:
    """Webhook が未設定なら通知しない（切り替えは実行する）。"""
    url = slack.load_webhook_url()
    if url is not None:
        slack.send(url, text)
