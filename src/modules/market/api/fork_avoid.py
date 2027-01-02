"""回避股票接口（``/api/stocks/avoid/*``）。

四个端点：日期列表（左栏）、某天清单（右栏）、手动触发一次、失败条件列表（弹窗）。

为什么「跑一次」是异步
--------------------
一次完整回避清单 = 跑若干条失败条件选股（每条几秒，条件多时分钟级）+ 取价位与
预测名次。同步接口会卡住 uvicorn 的单事件循环，所以这里只排一个子进程立刻返回，
页面轮询左栏看结果。

单飞：同一天已经在跑就直接返回那一行（``started=False``），不开第二个进程。
"""

from __future__ import annotations

import datetime as _dt
import logging
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ..fork_avoid import service, store

logger = logging.getLogger(__name__)

router = APIRouter()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunBody(_Strict):
    date: Optional[str] = Field(default=None, max_length=10)
    window: int = Field(default=30, ge=20, le=60)


def _bad(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, service.AvoidError):
        return _bad(400, "avoid_invalid", str(exc))
    if isinstance(exc, store.AvoidStoreError):
        return _bad(503, "avoid_store_unavailable", str(exc))
    logger.exception("回避股票失败：%s", exc)
    return _bad(500, "avoid_failed", f"回避股票失败：{exc}")


def _parse_date(raw: Optional[str]) -> Optional[_dt.date]:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return _dt.date.fromisoformat(text)
    except ValueError:
        raise _bad(400, "avoid_bad_date", f"日期格式不对：{text}（要 YYYY-MM-DD）")


@router.get("/avoid/dates")
def avoid_dates(limit: int = Query(120, ge=1, le=500)) -> dict[str, Any]:
    """有回避清单的日期（新→旧），左栏列表用。"""
    try:
        return service.dates_view(limit=limit)
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


@router.get("/avoid/day")
def avoid_day(date: Optional[str] = Query(None)) -> dict[str, Any]:
    """某一天的回避清单（不给 date 就是最新一天）。"""
    try:
        return service.day_view(_parse_date(date))
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


@router.get("/avoid/conditions")
def avoid_conditions(date: Optional[str] = Query(None)) -> dict[str, Any]:
    """失败条件列表（弹窗）：历史胜率 / 期望 / 样本 + 当日命中数。"""
    try:
        return service.conditions_view(_parse_date(date))
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


@router.post("/avoid/run")
def avoid_run(body: RunBody) -> dict[str, Any]:
    """排一次回避股票任务（子进程跑，立刻返回）。"""
    try:
        day = service.resolve_avoid_date(_parse_date(body.date))
        st = store.AvoidStore()
        st.ensure_schema()
        current = st.run_of(day)
        if current and current.get("status") == store.RUN_RUNNING:
            return {
                "date": str(day),
                "started": False,
                "reason": "already_running",
                "run": service._public_run(current),
            }
        from ..fork_avoid.jobs import spawn_avoid

        pid = spawn_avoid(day, window=body.window)
        return {"date": str(day), "started": True, "pid": pid}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc
