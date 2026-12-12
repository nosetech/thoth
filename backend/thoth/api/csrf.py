"""変更系 API の CSRF 対策（docs/architecture.md「セキュリティ方針」）。"""

import ipaddress
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request

from thoth.api.deps import get_config
from thoth.config import Config
from thoth.process.env import public_ips

CSRF_HEADER = "x-thoth-request"


def _public_hosts(cfg: Config) -> list[str]:
    """config.yaml の constants / thoth の環境変数の LAN_IP / TAILSCALE_IP のうち有効な IP。

    frontend を LAN / VPN に公開している場合、ブラウザの Origin はそのホストになる。
    解決は起動時の検証（process.env.public_ips）と共通。
    """
    hosts: list[str] = []
    for raw in public_ips(cfg.constants).values():
        ip = ipaddress.ip_address(raw)
        hosts.append(f"[{ip}]" if ip.version == 6 else str(ip))
    return hosts


def require_same_origin(request: Request, cfg: Annotated[Config, Depends(get_config)]) -> None:
    """Origin（無ければ Referer）が frontend オリジンと一致し、カスタムヘッダがあること。

    frontend オリジン: ループバック、および constants / 環境変数の LAN_IP / TAILSCALE_IP。
    """
    port = cfg.frontend.port
    allowed = {f"http://{h}:{port}" for h in ("127.0.0.1", "localhost", *_public_hosts(cfg))}
    origin = request.headers.get("origin")
    if origin is None:
        ref = request.headers.get("referer")
        if ref:
            u = urlsplit(ref)
            origin = f"{u.scheme}://{u.netloc}"
    if origin not in allowed or request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status_code=403, detail="forbidden")
