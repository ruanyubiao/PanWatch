"""历史曲线对照接口（``/api/stocks/analog/*``）。

四个端点，对应页面的四个动作：开始搜索 / 停止搜索 / 轮询状态 / 保存成条件。

为什么「开始」不是一次同步请求
------------------------------
开始＝生成条件（毫秒级）+ 全市场回放（2–4 分钟）。前者同步做完（页面立刻就能
显示条件），后者交给 ``scripts/analog_worker.py``，接口只返回任务行。页面轮询
``status``。所以「点开始 → 看到条件 → 等分数 → 点保存」这条链路上，唯一慢的是
中间那一步，而它是有进度可看的。

``/analog/start`` 同时是单飞闸：已经有一次在跑时返回 429 并说明在跑哪一只 ——
4C4G 上两个全市场面板就是 OOM（2026-12-03 踩过一次）。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ..api import fork_market
from ..fork_analog import service
from ..fork_analog.features import WINDOW_DEFAULT, WINDOW_MAX, WINDOW_MIN

logger = logging.getLogger(__name__)

router = APIRouter()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartBody(_Strict):
    symbol: str = Field(min_length=1, max_length=16)
    window: int = Field(default=WINDOW_DEFAULT, ge=WINDOW_MIN, le=WINDOW_MAX)
    #: 「数据截至」：默认最新交易日；选历史某天就用那天当窗口末端（用户 2026-12-16 第 3 条）。
    #: 周末/节假日自动落到不晚于它的最近交易日；晚于库里最新一天按最新一天。
    asof: str | None = Field(default=None, max_length=10)


class RunBody(_Strict):
    run_id: int = Field(ge=1)


def _bad(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, service.AnalogBusy):
        return _bad(429, "analog_busy", str(exc))
    if isinstance(exc, service.AnalogError):
        return _bad(400, "analog_invalid", str(exc))
    if isinstance(exc, fork_market.ForkDbUnavailable):
        return _bad(503, "analog_db_unavailable", str(exc))
    logger.exception("历史曲线对照失败：%s", exc)
    return _bad(500, "analog_failed", f"对照失败：{exc}")


@router.post("/analog/start")
def start_analog(payload: StartBody) -> dict[str, Any]:
    """生成条件并排一次回放。"""
    try:
        return {"item": service.start(payload.symbol, payload.window, payload.asof)}
    except Exception as exc:  # noqa: BLE001 - 统一翻译成契约里的错误码
        raise _translate(exc) from exc


@router.get("/analog/runs")
def analog_runs(
    symbol: str = Query(min_length=1, max_length=16),
    limit: int = Query(default=60, ge=1, le=200),
) -> dict[str, Any]:
    """这只票跑过的所有对照（新→旧）。页面左栏「已分析日期」列表用。"""
    try:
        return service.list_runs(symbol, limit=limit)
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


@router.get("/analog/status")
def analog_status(
    run_id: int | None = Query(default=None, ge=1),
    symbol: str | None = Query(default=None, max_length=16),
) -> dict[str, Any]:
    """轮询用。``run_id`` 优先；只给 ``symbol`` 时取这只票最近一次。"""
    try:
        return service.status(run_id, symbol=symbol)
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


@router.post("/analog/stop")
def stop_analog(payload: RunBody) -> dict[str, Any]:
    """停止。已经跑完的不报错，原样返回（重复点不该给用户一个错误）。"""
    try:
        return service.stop(payload.run_id)
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


@router.post("/analog/save")
def save_analog(payload: RunBody) -> dict[str, Any]:
    """把这次生成的条件存成正式条件（名字 = 代码_交易日）。"""
    try:
        return service.save(payload.run_id)
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc
