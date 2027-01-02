"""thoth 自身の公開モードの API（#108）。

設計: docs/architecture.md「公開モードの切り替え（#108）」。
受け取るのは切り替え先のモード名だけ（IP・コマンドは受け取らない）。
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict

from thoth import selfbind
from thoth.api.csrf import require_same_origin
from thoth.api.deps import get_bind_switcher
from thoth.selfbind.switcher import UNSUPPORTED_REASON, BindModeSwitcher, SwitchError

router = APIRouter(prefix="/api/self", tags=["self"])

SwitcherDep = Annotated[BindModeSwitcher, Depends(get_bind_switcher)]
Mode = Literal["local", "lan", "vpn"]
_STATUS = {"invalid": 422, "conflict": 409}


class ModeOption(BaseModel):
    mode: Mode
    available: bool
    reason: str | None
    url: str | None


class LastOut(BaseModel):
    source: Mode | None
    target: Mode
    ok: bool
    rolled_back: bool
    message: str | None
    url: str
    finished_at: str


class BindModeOut(BaseModel):
    mode: Mode | None
    url: str | None
    supported: bool
    reason: str | None
    switching: bool
    modes: list[ModeOption]
    last: LastOut | None


class BindModeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Mode


class SwitchOut(BaseModel):
    mode: Mode
    url: str


def _status(sw: BindModeSwitcher) -> BindModeOut:
    # 切り替え中は frontend が停止・起動の途中なので、起動方法は判定し直さない
    switching = sw.switching
    frontend = None if switching else sw.launcher.detect()
    supported = switching or frontend is not None
    mode = sw.current_mode(frontend)
    options = []
    for m in selfbind.MODES:
        reason = selfbind.ip_problem(sw.cfg, m)
        options.append(
            ModeOption(mode=m, available=reason is None, reason=reason, url=sw.url_of(m))
        )
    last = sw.last_result()
    return BindModeOut(
        mode=mode,
        url=None if mode is None else sw.url_of(mode),
        supported=supported,
        reason=None if supported else UNSUPPORTED_REASON,
        switching=switching,
        modes=options,
        last=None if last is None else LastOut.model_validate(last, from_attributes=True),
    )


@router.get("/bind-mode")
async def get_bind_mode(sw: SwitcherDep) -> BindModeOut:
    return await run_in_threadpool(_status, sw)


@router.put("/bind-mode", status_code=202, dependencies=[Depends(require_same_origin)])
async def put_bind_mode(body: BindModeIn, sw: SwitcherDep) -> SwitchOut:
    try:
        url = await run_in_threadpool(sw.request, body.mode)
    except SwitchError as e:
        raise HTTPException(status_code=_STATUS[e.kind], detail=str(e)) from None
    return SwitchOut(mode=body.mode, url=url)
