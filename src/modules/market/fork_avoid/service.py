"""回避股票：把「失败条件」各跑一遍，取并集，得到每天的回避清单。

流程（与股票推荐 / 回踩买点同构）
--------------------------------
1. 读 ``stock_avoid_condition`` 里的失败条件（由 ``scripts/score_avoid_conditions.py``
   打分后写入：失败概率 ≥ 60%、样本 ≥ 300、期望 < 0）；
2. 每条失败条件跑一次条件选股（**逐字复用** ``fork_screen.service.run_screen``，
   不另写一套判定）；
3. 并集里的每只票，记下命中了哪几条失败条件、这些条件的平均胜率 / 平均分数 /
   合计样本，再补上模型预测名次与现价三列（买入点 / 止损点 / 压力位，与股票推荐
   同一口径：``fork_pick.service.entry_stop_map``）；
4. 写进 ``stock_avoid_daily``，每天一份、不许删。

口径
----
* ``fail_prob`` = 命中的失败条件的**平均胜率**（越低越该回避）；
* ``fail_score`` = 命中的失败条件的**平均分数**（``E × 1000``，负数；与条件列表同口径）；
* ``fail_samples`` = 命中的失败条件的**合计样本数**。
* 排序：平均胜率最低的排最前，其次平均分数最低，再按代码。
"""

from __future__ import annotations

import datetime as _dt
import logging
import time
from typing import Any, Callable, Optional, Sequence

from ..fork_predict import data as predict_data
from ..fork_screen.models import ScreenRequest
from ..fork_screen.repository import latest_trade_date
from . import store

logger = logging.getLogger(__name__)


class AvoidError(Exception):
    """业务错误（API 层翻译成 400/409/503）。"""


def resolve_avoid_date(requested: Optional[_dt.date]) -> _dt.date:
    if requested is not None:
        return requested
    day = latest_trade_date()
    if day is None:
        raise AvoidError("行情库里没有数据")
    return day


def _bare(symbol: str) -> str:
    text = str(symbol or "")
    return text[2:] if text[:2].lower() in ("sh", "sz", "bj") else text


def collect_hits(
    day: _dt.date,
    conditions: Sequence[dict[str, Any]],
    *,
    progress: Optional[Callable[[int, int], None]] = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """跑每条失败条件，聚合成 ``{symbol: {name, conditions: [...], probs, scores, signals}}``。

    返回 ``(hits, per_condition)``：后者是每条条件当天命中多少只（「失败条件列表」
    弹窗里显示「今日命中」用）。单条条件失败**不中断整轮**（跳过并记日志）。
    """
    from ..fork_screen import service as screen_service

    hits: dict[str, dict[str, Any]] = {}
    per_condition: list[dict[str, Any]] = []
    total = len(conditions)
    for index, cond in enumerate(conditions, start=1):
        label = str(cond.get("label") or cond.get("key") or "")
        hit_count = 0
        try:
            request = ScreenRequest.model_validate(cond["request"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("失败条件 %s 结构不合法，跳过：%s", label, exc)
            per_condition.append({"key": cond.get("key"), "label": label, "hits": 0, "error": str(exc)[:200]})
            if progress:
                progress(index, total)
            continue
        try:
            body = screen_service.run_screen(request, asof=day)
        except Exception as exc:  # noqa: BLE001
            logger.warning("失败条件 %s 选股失败，跳过：%s", label, exc)
            per_condition.append({"key": cond.get("key"), "label": label, "hits": 0, "error": str(exc)[:200]})
            if progress:
                progress(index, total)
            continue
        for item in body.get("items") or []:
            symbol = str(item.get("c") or "").strip()
            if not symbol:
                continue
            hit_count += 1
            slot = hits.setdefault(
                symbol,
                {
                    "symbol": symbol,
                    "name": item.get("n") or None,
                    "conditions": [],
                    "probs": [],
                    "scores": [],
                    "signals": [],
                },
            )
            if label and label not in slot["conditions"]:
                slot["conditions"].append(label)
                if cond.get("prob") is not None:
                    slot["probs"].append(float(cond["prob"]))
                if cond.get("score") is not None:
                    slot["scores"].append(float(cond["score"]))
                if cond.get("signals") is not None:
                    slot["signals"].append(int(cond["signals"]))
        per_condition.append({"key": cond.get("key"), "label": label, "hits": hit_count})
        if progress:
            progress(index, total)
    return hits, per_condition


def predict_ranks(day: _dt.date) -> dict[str, dict[str, Any]]:
    """模型预测（≤ day 的最近一个预测日）的 ``{代码: {pred_rank, pred_percentile, predict_date}}``。

    取不到预测不该让整轮失败（回避清单本身不依赖模型）。
    """
    try:
        dates = predict_data.available_dates(limit=240)
        usable = [
            str(row.get("trade_date"))
            for row in (dates.get("dates") or [])
            if row.get("trade_date") and _as_date(row.get("trade_date")) <= day
        ]
        if not usable:
            return {}
        used = max(usable)
        payload = predict_data.load_scores(used)
    except Exception as exc:  # noqa: BLE001
        logger.warning("回避股票：读模型预测失败（名次留空）：%s", exc)
        return {}
    out: dict[str, dict[str, Any]] = {}
    for code, info in (payload.get("scores") or {}).items():
        rank, pct = info.get("rank_no"), info.get("pct")
        out[str(code)] = {
            "pred_rank": None if rank is None else int(rank),
            "pred_percentile": None if pct is None else float(pct),
            "predict_date": used,
        }
    return out


def _as_date(raw: Any) -> _dt.date:
    if isinstance(raw, _dt.date):
        return raw
    return _dt.date.fromisoformat(str(raw)[:10])


def _avg(values: Sequence[float]) -> Optional[float]:
    if not values:
        return None
    return round(sum(values) / len(values), 1)


def run(
    avoid_date: Optional[_dt.date] = None,
    *,
    progress: Optional[Callable[[str, Any], None]] = None,
) -> dict[str, Any]:
    """完整跑一次回避清单（同步）。返回统计摘要。"""
    day = resolve_avoid_date(avoid_date)
    st = store.AvoidStore()
    st.ensure_schema()

    conditions = st.list_conditions()
    if not conditions:
        raise AvoidError("失败条件目录为空：先跑 scripts/score_avoid_conditions.py 打分并写库")

    run_id = st.start_run(day)
    began = time.perf_counter()
    try:
        if progress:
            progress("screen", f"跑 {len(conditions)} 条失败条件")

        def _screen_progress(done: int, total: int) -> None:
            if progress:
                progress("screen", f"失败条件 {done}/{total}")

        hits, per_condition = collect_hits(day, conditions, progress=_screen_progress)

        if progress:
            progress("levels", "取现价三列与模型名次")
        try:
            from ..fork_pick import service as pick_service

            levels = pick_service.entry_stop_map(day)
        except Exception as exc:  # noqa: BLE001 - 取不到价位不该让整轮没清单
            logger.warning("回避股票：取买入点/止损点失败，本次留空：%s", exc)
            levels = {}
        ranks = predict_ranks(day)

        items: list[dict[str, Any]] = []
        for symbol, slot in hits.items():
            row: dict[str, Any] = {
                "symbol": symbol,
                "name": slot.get("name"),
                "conditions": slot.get("conditions") or [],
                "cond_count": len(slot.get("conditions") or []),
                "fail_prob": _avg(slot.get("probs") or []),
                "fail_score": _avg(slot.get("scores") or []),
                "fail_samples": sum(slot.get("signals") or []) or None,
            }
            info = ranks.get(_bare(symbol))
            if info:
                row["pred_rank"] = info["pred_rank"]
                row["pred_percentile"] = info["pred_percentile"]
            pair = levels.get(_bare(symbol))
            if pair:
                row["entry_price"], row["stop_price"], row["resist_price"] = pair
            items.append(row)

        # 最该躲的排前面：平均胜率最低 → 平均分数最低 → 代码
        items.sort(
            key=lambda item: (
                item.get("fail_prob") if item.get("fail_prob") is not None else 999.0,
                item.get("fail_score") if item.get("fail_score") is not None else 999.0,
                item["symbol"],
            )
        )
        st.replace_day(day, items)
        elapsed = round(time.perf_counter() - began, 1)
        st.finish_run(
            run_id,
            store.RUN_DONE,
            candidates=len(hits),
            picked=len(items),
            message=f"耗时 {elapsed}s · 条件 {len(conditions)} 条",
        )
        return {
            "avoid_date": str(day),
            "conditions": len(conditions),
            "picked": len(items),
            "per_condition": per_condition,
            "elapsed": elapsed,
        }
    except Exception as exc:  # noqa: BLE001
        st.finish_run(run_id, store.RUN_FAILED, message=str(exc)[:480])
        raise


def day_view(day: Optional[_dt.date] = None) -> dict[str, Any]:
    """某一天的回避清单（默认最新一天）。页面右栏用。"""
    st = store.AvoidStore()
    st.ensure_schema()
    target = day or st.latest_date()
    if target is None:
        return {"avoid_date": None, "items": [], "run": None}
    items = st.day_items(target)
    return {
        "avoid_date": str(target),
        "items": items,
        "run": _public_run(st.run_of(target)),
        "hit_counts": _hit_counts(items),
    }


def dates_view(limit: int = 120) -> dict[str, Any]:
    st = store.AvoidStore()
    st.ensure_schema()
    rows = st.available_dates(limit=limit)
    return {
        "items": [
            {
                "avoid_date": str(row["avoid_date"]),
                "total": int(row.get("total") or 0),
                "avg_prob": None if row.get("avg_prob") is None else float(row["avg_prob"]),
                "avg_score": None if row.get("avg_score") is None else float(row["avg_score"]),
            }
            for row in rows
        ]
    }


def conditions_view(day: Optional[_dt.date] = None) -> dict[str, Any]:
    """失败条件列表（弹窗用）：每条条件的历史统计 + 当日命中数。

    没给 ``day`` 时取最新一天有清单的日期来算「今日命中」。
    """
    st = store.AvoidStore()
    st.ensure_schema()
    rows = st.list_conditions()
    target = day or st.latest_date()
    counts: dict[str, int] = {}
    if target is not None:
        try:
            counts = _hit_counts(st.day_items(target))
        except Exception as exc:  # noqa: BLE001 - 命中数算不出不该让列表打不开
            logger.warning("回避股票：统计当日命中数失败：%s", exc)
            counts = {}
    items = []
    for row in rows:
        prob = row.get("prob")
        items.append(
            {
                "key": row.get("key"),
                "label": row.get("label"),
                "description": row.get("description"),
                "prob": prob,
                "fail_rate": None if prob is None else round(100.0 - float(prob), 1),
                "expectancy": row.get("expectancy"),
                "score": row.get("score"),
                "signals": row.get("signals"),
                "hits": counts.get(str(row.get("label") or ""), 0),
                "computed_at": row.get("computed_at"),
            }
        )
    return {
        "avoid_date": None if target is None else str(target),
        "items": items,
    }


def _hit_counts(items: Sequence[dict[str, Any]]) -> dict[str, int]:
    """从某一日的清单里数每条失败条件命中了多少只（并集会重复计，符合直觉）。"""
    out: dict[str, int] = {}
    for item in items:
        for label in item.get("conditions") or []:
            out[label] = out.get(label, 0) + 1
    return out


def _public_run(row: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not row:
        return None
    out = dict(row)
    for key in ("avoid_date", "started_at", "finished_at"):
        value = out.get(key)
        if isinstance(value, _dt.datetime):
            out[key] = value.isoformat(timespec="seconds")
        elif isinstance(value, _dt.date):
            out[key] = str(value)
    return out


__all__ = [
    "AvoidError",
    "collect_hits",
    "conditions_view",
    "dates_view",
    "day_view",
    "predict_ranks",
    "resolve_avoid_date",
    "run",
]
