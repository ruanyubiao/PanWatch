"""回踩买点：每天盘后的「回踩到位、出现止跌 K 线」清单 + 逐只回放打分。

流程（与股票推荐同构，方便以后并排看）
--------------------------------------
1. 扫行情库：按 :mod:`fork_pullback.rules` 的五条规则，从全市场里挑出今天符合
   「启动阳线 → 缩量回踩不破 → 止跌形态」的票；
2. 对每只票，用它的近期形态生成一条选股条件，回放历史打分（**直接复用**
   ``fork_pick.service`` 的 ``_load_panel`` / ``_score_many``，口径与条件列表一致，
   不新造第二套）；
3. 连同买入点 / 止损点一起写进 ``stock_pullback_daily``，每天一份、不许删。
"""

from __future__ import annotations

import datetime as _dt
import logging
import time
from typing import Any, Callable, Optional

from ..fork_screen.repository import latest_trade_date
from . import rules, store

logger = logging.getLogger(__name__)

#: 形态窗口：与股票推荐 / 历史曲线对照一致（30 个交易日）。
ANALOG_WINDOW = 30
#: 取多少根日线做判定：启动阳线要看前 20 日新高 + 前 5 日均量，再留出回踩 8 日
BAR_WINDOW = 45


class PullbackError(Exception):
    """业务错误（API 层翻译成 400/409/503）。"""


def resolve_pb_date(requested: Optional[_dt.date]) -> _dt.date:
    if requested is not None:
        return requested
    day = latest_trade_date()
    if day is None:
        raise PullbackError("行情库里没有数据")
    return day


def _connect():
    from ..api import fork_market

    return fork_market._connect()


def load_history(day: _dt.date) -> dict[str, list[dict[str, Any]]]:
    """取截止到 ``day`` 的最近 ``BAR_WINDOW`` 根日线，按股票分组。"""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date FROM stock_daily WHERE trade_date <= %s "
                "GROUP BY trade_date ORDER BY trade_date DESC LIMIT %s",
                (day, BAR_WINDOW),
            )
            dates = [str(row["trade_date"]) for row in (cur.fetchall() or [])]
            if not dates:
                return {}
            first = min(dates)
            cur.execute(
                "SELECT symbol, trade_date, open, high, low, close, volume, change_pct, ma20, adj_factor "
                "FROM stock_daily WHERE trade_date >= %s AND trade_date <= %s "
                "ORDER BY symbol, trade_date",
                (first, day),
            )
            rows = cur.fetchall() or []
    finally:
        conn.close()
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        item = dict(row)
        item["trade_date"] = str(item["trade_date"])
        out.setdefault(str(item["symbol"]), []).append(item)
    return out


def load_names(symbols: list[str]) -> dict[str, str]:
    if not symbols:
        return {}
    conn = _connect()
    try:
        with conn.cursor() as cur:
            placeholders = ",".join(["%s"] * len(symbols))
            cur.execute(
                f"SELECT symbol, name FROM stock_info WHERE symbol IN ({placeholders})",
                tuple(symbols),
            )
            return {str(r["symbol"]): (r.get("name") or "") for r in (cur.fetchall() or [])}
    finally:
        conn.close()


def in_universe(symbol: str) -> bool:
    """是否在模型股票池里：**排除北交所**（bj / 4xx / 8xx / 920xxx，用户口径）。"""
    text = (symbol or "").strip().lower()
    code = text[2:] if text[:2] in ("sh", "sz", "bj") else text
    if text.startswith("bj"):
        return False
    return not (code.startswith("4") or code.startswith("8") or code.startswith("920"))


def screen(day: _dt.date, params: Optional[rules.PullbackParams] = None) -> list[dict[str, Any]]:
    """今天的候选（未打分）。规则不成立的不出现。"""
    history = load_history(day)
    hits: list[dict[str, Any]] = []
    for symbol, rows in history.items():
        if not in_universe(symbol):
            continue
        # 停牌日 open/high/low 是 NULL：那是没交易的一天，不该算进回踩天数
        rows = [
            r for r in rows
            if r.get("open") is not None and r.get("high") is not None
            and r.get("low") is not None and r.get("close") is not None
        ]
        if not rows or rows[-1]["trade_date"] != str(day):
            continue  # 当天没交易（停牌）就不算
        hit = rules.screen_bars(rows, params)
        if hit is None:
            continue
        hits.append({"symbol": symbol, **hit})
    if hits:
        names = load_names([h["symbol"] for h in hits])
        for hit in hits:
            hit["name"] = names.get(hit["symbol"]) or None
    hits.sort(key=lambda item: (-float(item.get("vol_ratio") or 0.0), item["symbol"]))
    return hits


def run(
    day: Optional[_dt.date] = None,
    *,
    window: int = ANALOG_WINDOW,
    progress: Optional[Callable[[str, Any], None]] = None,
) -> dict[str, Any]:
    """跑一次回踩买点清单（同步）。"""
    target = resolve_pb_date(day)
    st = store.PullbackStore()
    st.ensure_schema()
    run_id = st.start_run(target)
    began = time.perf_counter()
    try:
        if progress:
            progress("screen", f"扫描 {target} 的回踩形态")
        hits = screen(target)
        if not hits:
            st.finish_run(run_id, store.RUN_DONE, candidates=0, picked=0,
                          message="今天没有符合条件的回踩买点")
            return {"pb_date": str(target), "candidates": 0, "picked": 0, "elapsed": 0.0}

        # 打分：复用股票推荐那套（同一个面板载入 + 批量回放，口径一致）
        from ..fork_pick import service as pick_service

        if progress:
            progress("panel", f"{len(hits)} 只候选，载入行情面板")
        dataset, days = pick_service._load_panel(target, ("sh", "sz", "cyb", "kcb"), False)
        symbols = [h["symbol"] for h in hits]
        scored = pick_service._score_many(
            symbols, dataset, days, window,
            on_step=(lambda msg: progress("score", msg)) if progress else None,
            asof=target,
        )
        items: list[dict[str, Any]] = []
        for hit in hits:
            merged = dict(hit)
            if scored.get(hit["symbol"]):
                merged.update(scored[hit["symbol"]])
            items.append(merged)
        items.sort(
            key=lambda item: (
                item.get("analog_score") is None,
                -(item.get("analog_score") or 0.0),
                item["symbol"],
            )
        )
        st.replace_day(target, items)
        elapsed = round(time.perf_counter() - began, 1)
        st.finish_run(run_id, store.RUN_DONE, candidates=len(hits), picked=len(items),
                      message=f"耗时 {elapsed}s")
        return {"pb_date": str(target), "candidates": len(hits), "picked": len(items), "elapsed": elapsed}
    except Exception as exc:  # noqa: BLE001
        st.finish_run(run_id, store.RUN_FAILED, message=str(exc)[:480])
        raise


def day_view(day: Optional[_dt.date] = None) -> dict[str, Any]:
    st = store.PullbackStore()
    st.ensure_schema()
    target = day or st.latest_date()
    if target is None:
        return {"pb_date": None, "items": [], "run": None}
    return {"pb_date": str(target), "items": st.day_items(target), "run": _public_run(st.run_of(target))}


def dates_view(limit: int = 120) -> dict[str, Any]:
    st = store.PullbackStore()
    st.ensure_schema()
    rows = st.available_dates(limit=limit)
    return {
        "items": [
            {
                "pb_date": str(row["pb_date"]),
                "total": int(row.get("total") or 0),
                "avg_score": None if row.get("avg_score") is None else float(row["avg_score"]),
            }
            for row in rows
        ]
    }


def _public_run(row: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not row:
        return None
    out = dict(row)
    for key in ("pb_date", "started_at", "finished_at"):
        value = out.get(key)
        if isinstance(value, _dt.datetime):
            out[key] = value.isoformat(timespec="seconds")
        elif isinstance(value, _dt.date):
            out[key] = str(value)
    return out


__all__ = ["PullbackError", "dates_view", "day_view", "resolve_pb_date", "run", "screen"]
