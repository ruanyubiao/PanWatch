"""大盘复盘接口（``/api/stocks/review``）。

页面是「左列每日列表 + 右侧当日详情」的新窗口，没有导航、没有返回。

错误契约
=========  ====  ==========================================================
code       HTTP  触发
=========  ====  ==========================================================
bad_date   400   ``date`` 不是 ``YYYY-MM-DD``
not_found  404   该 id / 该日期没有复盘
no_data    503   行情库不可用，或那天还没有日线数据
busy       409   同一天已有一份在生成
=========  ====  ==========================================================
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..fork_review import data as data_mod
from ..fork_review import service, store

router = APIRouter()

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _bad(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    payload = row.get("payload") or {}
    structured = payload.get("structured") or {}
    spirit = structured.get("sentiment") or {}
    narrative = payload.get("narrative") or {}
    return {
        "id": row.get("id"),
        "trade_date": row.get("trade_date"),
        "status": row.get("status"),
        "kind": row.get("kind"),
        "created_at": row.get("created_at"),
        "finished_at": row.get("finished_at"),
        "model_used": row.get("model_used"),
        "error": row.get("error"),
        "sentiment": spirit.get("score"),
        "sentiment_label": spirit.get("label"),
        "headline": narrative.get("headline"),
        "has_narrative": bool(narrative and any(narrative.get(k) for k in ("summary", "rotation", "risk"))),
        "breadth": structured.get("breadth"),
        "index_main": (structured.get("indices") or [{}])[0].get("change_pct"),
        "ai_error": payload.get("ai_error"),
    }


@router.get("/review/list")
def review_list(limit: int = Query(90, ge=1, le=400)):
    store.init()
    rows = store.recent(limit)
    return {"items": [_summary(row) for row in rows], "count": len(rows)}


@router.get("/review/latest")
def review_latest(date: Optional[str] = Query(None)):
    if date and not _DATE_RE.match(date):
        raise _bad(400, "bad_date", f"日期格式应为 YYYY-MM-DD：{date}")
    row = store.latest(date)
    if row is None:
        raise _bad(404, "not_found", f"{date or '最近交易日'}还没有复盘")
    return row


@router.get("/review/status")
def review_status():
    row = store.running()
    return {"running": row is not None, "item": _summary(row) if row else None}


class RunRequest(BaseModel):
    date: Optional[str] = Field(None, description="YYYY-MM-DD；空表示最近交易日")
    model_id: Optional[int] = None


@router.post("/review/run")
def review_run(req: RunRequest):
    if req.date and not _DATE_RE.match(req.date):
        raise _bad(400, "bad_date", f"日期格式应为 YYYY-MM-DD：{req.date}")
    try:
        return service.start(req.date, model_id=req.model_id)
    except data_mod.ReviewDataUnavailable as exc:
        raise _bad(503, "no_data", str(exc)) from exc
    except ValueError as exc:
        raise _bad(400, "bad_date", str(exc)) from exc


class BackfillRequest(BaseModel):
    days: int = Field(60, ge=1, le=250)


@router.post("/review/backfill")
def review_backfill(req: BackfillRequest):
    try:
        return service.backfill(req.days)
    except data_mod.ReviewDataUnavailable as exc:
        raise _bad(503, "no_data", str(exc)) from exc


@router.get("/review/jobs")
def review_jobs():
    """只读：fork 侧挂在 PanWatch 调度器上的定时作业（原来在 crontab 里）。

    必须声明在 ``/review/{review_id}`` 之前，否则 ``jobs`` 会先被当成 int 解析而 422。
    """
    from ..fork_review import jobs as jobs_mod

    return {"jobs": jobs_mod.list_jobs()}


@router.get("/review/{review_id}")
def review_detail(review_id: int):
    row = store.get(review_id)
    if row is None:
        raise _bad(404, "not_found", f"复盘 id={review_id} 不存在")
    row["summary"] = _summary(row)
    return row


@router.get("/review/day/{date}")
def review_by_day(date: str):
    if not _DATE_RE.match(date):
        raise _bad(400, "bad_date", f"日期格式应为 YYYY-MM-DD：{date}")
    row = store.latest(date)
    if row is None:
        raise _bad(404, "not_found", f"{date} 没有复盘")
    row["summary"] = _summary(row)
    return row


def today_hint() -> str:  # pragma: no cover - 便于手工排查
    return _dt.date.today().isoformat()
