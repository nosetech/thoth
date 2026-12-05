"""スリープ防止（caffeinate）API。

設計: docs/architecture.md「スリープ防止（caffeinate）（#78）」。

受け取るのは開始・停止の操作だけ。コマンド・引数は受け取らない（設定ファイルが正）。
"""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from thoth.api.csrf import require_same_origin
from thoth.api.deps import get_caffeinate_manager
from thoth.caffeinate.manager import CaffeinateError, CaffeinateManager

router = APIRouter(prefix="/api/caffeinate", tags=["caffeinate"])

ManagerDep = Annotated[CaffeinateManager, Depends(get_caffeinate_manager)]

_STATUS = {"conflict": 409, "unsupported": 400, "failed": 500}


class CaffeinateOut(BaseModel):
    state: Literal["running", "stopped", "unsupported"]
    enabled: bool
    pid: int | None
    since: datetime | None
    flags: list[str]
    message: str | None


def _out(mgr: CaffeinateManager) -> CaffeinateOut:
    st = mgr.status()
    return CaffeinateOut(
        state=st.state,
        enabled=st.enabled,
        pid=st.pid,
        since=st.since,
        flags=st.flags,
        message=st.message,
    )


@router.get("")
async def get_status(mgr: ManagerDep) -> CaffeinateOut:
    return await run_in_threadpool(_out, mgr)


@router.post("/{action}", dependencies=[Depends(require_same_origin)])
async def operate(action: Literal["start", "stop"], mgr: ManagerDep) -> CaffeinateOut:
    try:
        await run_in_threadpool(mgr.start if action == "start" else mgr.stop)
    except CaffeinateError as e:
        raise HTTPException(status_code=_STATUS.get(e.kind, 500), detail=str(e)) from None
    return await run_in_threadpool(_out, mgr)
