"""大涨数据接口（``/api/stocks/rally``）。

页面是「一张可排序、可筛选、可分页的大表 + 点一行看条件详情」的新窗口，
没有导航、没有返回按钮。

错误契约
=========  ====  ======================================================
code       HTTP  触发
=========  ====  ======================================================
bad_id     400   ``id`` 不是正整数
bad_date   400   日期不是 ``YYYY-MM-DD``
not_found  404   该 id 没有事件
no_store   503   事件表不可用（未配置 PRESET_DB_*）
=========  ====  ======================================================
"""

from __future__ import annotations

import re
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query

from ..fork_rally import jobs as jobs_mod
from ..fork_rally import store

router = APIRouter()

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _bad(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _guard(fn):
    try:
        return fn()
    except store.RallyStoreError as exc:
        raise _bad(503, "no_store", str(exc)) from exc


@router.get("/rally/stats")
def rally_stats() -> dict[str, Any]:
    return _guard(store.stats)


@router.get("/rally")
def rally_list(
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    sort: str = Query("dd_bucket", description="默认按起涨前回撤分档排，深跌反弹在前"),
    order: str = Query("asc"),
    tier: Optional[str] = Query(None),
    dd: Optional[str] = Query(None, description="起涨前回撤分档：deep / mid / shallow / unknown"),
    min_gain: Optional[float] = Query(None, ge=0),
    max_gain: Optional[float] = Query(None, ge=0),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    max_d50: Optional[int] = Query(None, ge=0, le=250, description="只看 N 个交易日内涨够目标幅度的事件"),
    buyable: bool = Query(False, description="只看起涨次日不是一字板（买得进）的事件"),
) -> dict[str, Any]:
    for value in (date_from, date_to):
        if value and not _DATE_RE.match(value):
            raise _bad(400, "bad_date", "日期要写成 YYYY-MM-DD")
    if sort not in store.SORT_COLUMNS:
        raise _bad(400, "bad_sort", f"不支持的排序字段：{sort}")
    if order.lower() not in {"asc", "desc"}:
        raise _bad(400, "bad_order", "order 只能是 asc 或 desc")
    if tier and tier not in {"小盘", "中盘", "大盘", "超大盘"}:
        raise _bad(400, "bad_tier", f"未知的市值档：{tier}")
    if dd and dd not in store.DD_BUCKETS:
        raise _bad(400, "bad_dd", f"未知的回撤分档：{dd}")

    return _guard(
        lambda: store.list_events(
            page=page,
            size=size,
            sort=sort,
            order=order,
            tier=tier,
            dd=dd,
            min_gain=min_gain,
            max_gain=max_gain,
            date_from=date_from,
            date_to=date_to,
            status=status,
            max_d50=max_d50,
            buyable_only=buyable,
        )
    )


@router.post("/rally/{event_id}/score")
def rally_score_one(event_id: int) -> dict[str, Any]:
    """立即给一条事件生成条件并打分（子进程跑，约 1 分钟）。"""
    if event_id <= 0:
        raise _bad(400, "bad_id", "id 必须是正整数")
    row = _guard(lambda: store.get_event(event_id))
    if row is None:
        raise _bad(404, "not_found", f"没有 id={event_id} 的事件")
    if row["status"] == "pending":
        _guard(lambda: store.mark(event_id, status="pending", message="排队中：已提交计算"))
    try:
        pid = jobs_mod.spawn_for_ids([event_id])
    except Exception as exc:  # noqa: BLE001
        raise _bad(503, "spawn_failed", f"启动评分进程失败：{exc}") from exc
    return {"id": event_id, "pid": pid, "started": True}


@router.get("/rally/{event_id}")
def rally_detail(event_id: int) -> dict[str, Any]:
    if event_id <= 0:
        raise _bad(400, "bad_id", "id 必须是正整数")
    row = _guard(lambda: store.get_event(event_id))
    if row is None:
        raise _bad(404, "not_found", f"没有 id={event_id} 的事件")
    return row
