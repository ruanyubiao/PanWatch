"""「条件探索」接口：``/api/stocks/screen/explore/*``（用户 2026-12-01）。

只有四个端点，对应页面上那条唯一的任务：

====================================  ===================================
POST .../explore/start                开始搜索（已在跑则 409）
POST .../explore/stop                 停止搜索（没在跑则 409）
GET  .../explore/status               会话状态（含「当前正在计算的条件」）
GET  .../explore/history?page&size    搜过的条件（分页，参照分析页分页）
====================================  ===================================

为什么不是「创建任务 / 任务列表」
--------------------------------
用户明确要求去掉任务概念：总共只有一条任务，按钮只有开始 / 停止，不要
「创建任务」按钮。所以这里没有 task id 的创建与选择，``start`` 直接开一条新会话，
而 ``status`` 永远返回**最近一条**——页面不需要记 id。

搜索本身在独立进程里跑（``scripts/explore_worker.py``），不占 web 进程内存：
4C4G 的机器上把整份面板载进服务进程会把 PanWatch 挤爆。
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ..fork_screen import explore
from ..fork_screen.floor import ANALYSIS_FLOOR_ISO, clamp_start

logger = logging.getLogger(__name__)

router = APIRouter()


def _bad(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: 搜索基础条件：已保存条件的名字；不传 = 从空条件开始
    base_name: Optional[str] = Field(default=None, max_length=64)
    #: 起始时间默认 = 统一起点 analysis_floor（用户 2026-12-16 定 2016-01-04）。
    #: 早于这条线的数据有制度断档（涨跌停/市值倒推/退市），不参与统计；
    #: 传进来的更早日期会被 ``clamp_start`` 抬到这条线上，不静默放行。
    start_date: str = ANALYSIS_FLOOR_ISO
    end_date: Optional[str] = None
    #: 市值分档：只在「小盘/中盘/大盘/超大盘」里搜（用户 2026-12-06）。
    #: 不传 = 不分档，和以前完全一样。
    tier: Optional[str] = None


@router.post("/screen/explore/start")
def start(payload: StartRequest) -> dict[str, Any]:
    try:
        start_date = dt.date.fromisoformat(clamp_start(payload.start_date))
    except ValueError as exc:
        raise _bad(400, "explore_bad_date", f"起始时间不合法：{payload.start_date}") from exc
    end_text = payload.end_date or dt.date.today().isoformat()
    try:
        end_date = dt.date.fromisoformat(end_text)
    except ValueError as exc:
        raise _bad(400, "explore_bad_date", f"结束时间不合法：{end_text}") from exc
    if end_date <= start_date:
        raise _bad(400, "explore_bad_date", "结束时间必须晚于起始时间")
    try:
        return explore.start(base_name=payload.base_name,
                             start_date=start_date.isoformat(),
                             end_date=end_date.isoformat(),
                             tier=payload.tier)
    except explore.ExploreError as exc:
        raise _bad(409, "explore_running", str(exc)) from exc


@router.post("/screen/explore/stop")
def stop() -> dict[str, Any]:
    try:
        return explore.stop()
    except explore.ExploreError as exc:
        raise _bad(409, "explore_idle", str(exc)) from exc


@router.post("/screen/explore/resume")
def resume(session_id: Optional[int] = Query(None, ge=1)) -> dict[str, Any]:
    """继续上一次被中断的搜索（服务重启 / 进程被杀之后，从断点接着算）。

    用户 2026-12-03 第 3 条：默认一直在搜索，被中断后能接着来，而不是从 0 重搜。
    """
    try:
        return explore.resume(session_id)
    except explore.ExploreError as exc:
        raise _bad(409, "explore_resume_unavailable", str(exc)) from exc


@router.get("/screen/explore/status")
def status() -> dict[str, Any]:
    try:
        return explore.status()
    except explore.ExploreError as exc:
        raise _bad(503, "explore_unavailable", str(exc)) from exc


@router.get("/screen/explore/history")
def history(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    #: 排序键（白名单见 explore.SORT_COLUMNS）；不传 = 按 id 倒序（新的在上）
    sort: Optional[str] = Query(None, max_length=16),
    order: str = Query("desc", pattern="^(asc|desc)$"),
) -> dict[str, Any]:
    try:
        return explore.history(page=page, size=size, sort=sort, order=order)
    except explore.ExploreError as exc:
        raise _bad(503, "explore_unavailable", str(exc)) from exc


@router.post("/screen/explore/history/{log_id}/save")
def save_history_item(log_id: int) -> dict[str, Any]:
    """把历史条件里的一条保存成正式选股条件（页面「保存」按钮）。

    分数与四个描述量照搬，不重算；同名已存在则 409，不覆盖。
    """
    try:
        return explore.save_as_preset(log_id)
    except explore.ExploreError as exc:
        message = str(exc)
        code = "explore_save_conflict" if "已存在同名条件" in message else "explore_save_failed"
        status = 409 if code == "explore_save_conflict" else 400
        raise _bad(status, code, message) from exc
