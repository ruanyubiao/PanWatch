"""回踩买点接口（``/api/stocks/pullback/*``）。

三个端点：日期列表（左栏）、某天清单（右栏）、手动触发一次。

为什么「跑一次」是异步
--------------------
一次完整推荐 = 跑几十条合格条件选股（分钟级）+ 载入全市场面板（3 分钟）+ 对交集
逐只回放（每只几秒）。同步接口必然超过 nginx 的 60s，而且在 uvicorn 的单事件循环
里跑会把所有接口卡死。所以这里只排一个子进程，立刻返回，页面轮询日期列表看结果。

单飞：同一天已经在跑就直接返回那一行（``started=False``），不开第二个进程 ——
4C4G 上两个全市场面板就是 OOM。
"""

from __future__ import annotations

import datetime as _dt
import logging
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ..fork_pullback import service, store

logger = logging.getLogger(__name__)

router = APIRouter()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunBody(_Strict):
    date: Optional[str] = Field(default=None, max_length=10)
    window: int = Field(default=service.ANALOG_WINDOW, ge=20, le=60)


def _bad(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, service.PullbackError):
        return _bad(400, "pullback_invalid", str(exc))
    if isinstance(exc, store.PullbackStoreError):
        return _bad(503, "pullback_store_unavailable", str(exc))
    logger.exception("回踩买点失败：%s", exc)
    return _bad(500, "pullback_failed", f"推荐失败：{exc}")


def _parse_date(raw: Optional[str]) -> Optional[_dt.date]:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return _dt.date.fromisoformat(text)
    except ValueError:
        raise _bad(400, "pullback_bad_date", f"日期格式不对：{text}（要 YYYY-MM-DD）")


@router.get("/pullback/dates")
def pullback_dates(limit: int = Query(120, ge=1, le=500)) -> dict[str, Any]:
    """有推荐清单的日期（新→旧），左栏列表用。"""
    try:
        return service.dates_view(limit=limit)
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


@router.get("/pullback/day")
def pullback_day(date: Optional[str] = Query(None)) -> dict[str, Any]:
    """某一天的推荐清单（不给 date 就是最新一天）。"""
    try:
        return service.day_view(_parse_date(date))
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


@router.post("/pullback/run")
def pullback_run(body: RunBody) -> dict[str, Any]:
    """排一次推荐任务（子进程跑，立刻返回）。"""
    try:
        day = service.resolve_pick_date(_parse_date(body.date))
        st = store.PullbackStore()
        st.ensure_schema()
        current = st.run_of(day)
        if current and current.get("status") == store.RUN_RUNNING:
            return {
                "date": str(day),
                "started": False,
                "reason": "already_running",
                "run": service._public_run(current),
            }
        from ..fork_pullback.jobs import spawn_pullback

        pid = spawn_pullback(day, window=body.window)
        return {"date": str(day), "started": True, "pid": pid}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc
