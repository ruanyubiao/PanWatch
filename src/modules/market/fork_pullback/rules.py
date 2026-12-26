"""回踩买点的判断规则（纯函数，不碰数据库，可单测）。

为什么要有这份规则
------------------
「回踩买点」= 从「价格涨出去」到「价格跌回来但不破」之间的那个位置。它成立的前提
是前面已经有一根明确的**启动阳线（放量突破）**；没有启动阳线的下跌只是继续下跌。
所以第一步永远是找启动阳线，找不到就直接排除。

五条（按重要性排序，全部可量化）
--------------------------------
1. 位置守住：回踩期间的最低价**不破启动阳线的开盘价**（硬标准，破了就作废）；
   同时当日收盘仍在 MA20 上方。回踩的低点就是后面止损的基准。
2. 量能收缩：回踩日成交量 ≤ 启动放量日的 60%，**或** ≤ 前 5 日均量的 0.7 倍。
   量能基准用「前 5 日均量」而不是前一日 —— 前一日常常是异常量。
3. 时间合适：启动日到今天的间隔（回踩天数）在 3~8 个交易日之间。
4. 止跌形态：缩量十字星 / 带下影小阳线 / 阳线收复前一日开盘价，三者之一。
5. （第五步「右侧确认」是买点之后的加仓确认，不在本清单的入选条件里；
   清单就是「第四步：缩量回踩到位、出现止跌 K 线」的那一批。）

同时排除三种「假回踩」：放量下跌（出货）、破启动阳线开盘价、回踩拖过 8 天。

价格一律用**后复权**做逐日比较（除权日不后复权会在回踩途中凭空出现跳空缺口），
展示出来的价位（启动开盘、回踩低点、买入点、止损点）用当日真实价格。
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass
from typing import Any, Optional, Sequence

#: 止损放在回踩低点下方 2.5%（原文「2 到 3 个百分点」，取中间）
DEFAULT_STOP_PCT = 0.025


@dataclass(frozen=True)
class PullbackParams:
    start_pct_min: float = 4.0      # 启动阳线当日涨幅下限（%）
    start_vol_mult: float = 1.8     # 启动日成交量 ≥ 前 5 日均量的 1.8 倍（放量）
    breakout_lookback: int = 20     # 启动日收盘 ≥ 前 20 日最高收盘（突破前高平台）
    days_min: int = 3               # 回踩天数下限
    days_max: int = 8               # 回踩天数上限（横盘超过两周就是向下）
    vol_shrink: float = 0.6         # 回踩日量 ≤ 启动日的 60%
    vol_ma5_shrink: float = 0.7     # 或 ≤ 前 5 日均量的 70%
    heavy_down_mult: float = 1.2    # 放量下跌的判定：量 > 前一日 × 1.2
    stop_pct: float = DEFAULT_STOP_PCT
    ma20_hold: bool = True          # 当日收盘必须仍在 MA20 上方
    doji_body: float = 0.005        # 十字星：实体 / 开盘 ≤ 0.5%
    shadow_min: float = 0.01        # 下影线 / 最低价 ≥ 1%


def _adj(rows: Sequence[dict[str, Any]]) -> list[dict[str, float]]:
    """把原始价换成后复权价（没有 adj_factor 就当 1，不影响比例判断）。"""
    out: list[dict[str, float]] = []
    for row in rows:
        factor = row.get("adj_factor") or 1.0
        try:
            factor = float(factor) or 1.0
        except (TypeError, ValueError):
            factor = 1.0
        out.append(
            {
                "o": float(row["open"]) * factor,
                "h": float(row["high"]) * factor,
                "l": float(row["low"]) * factor,
                "c": float(row["close"]) * factor,
                "v": float(row.get("volume") or 0),
            }
        )
    return out


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def screen_bars(
    rows: Sequence[dict[str, Any]], params: Optional[PullbackParams] = None
) -> Optional[dict[str, Any]]:
    """对一只股票截止到「最后一行」的日线做回踩买点判定。

    ``rows`` 按日期升序，最后一行就是评估日。不成立返回 ``None``；
    成立返回字段（价格用当日真实价，缩量比等用后复权/原始量都等价）。
    """
    p = params or PullbackParams()
    n = len(rows)
    need = max(p.breakout_lookback, 10) + p.days_max + 6
    if n < need:
        return None

    if any(
        r.get("open") is None or r.get("high") is None or r.get("low") is None or r.get("close") is None
        for r in rows
    ):
        return None  # 停牌行（OHLC 为 NULL）不参与判定
    adj = _adj(rows)
    i = n - 1  # 今天（评估日）

    # 前提：收盘仍在 MA20 上方（还在下跌通道里的票，下跌只是继续下跌）
    if p.ma20_hold:
        ma20 = rows[i].get("ma20")
        if ma20 is None:
            return None
        if float(rows[i]["close"]) < float(ma20):
            return None

    # 第一步：找启动阳线（最近一根满足「放量 + 大涨 + 突破前高」的阳线）
    start: Optional[int] = None
    upper = i - p.days_min
    lower = i - p.days_max
    for t in range(upper, lower - 1, -1):
        if t - 6 < 0:
            break
        if adj[t]["c"] <= adj[t]["o"]:
            continue
        pct = rows[t].get("change_pct")
        if pct is None or float(pct) < p.start_pct_min:
            continue
        base = _mean([adj[k]["v"] for k in range(t - 5, t)])
        if base <= 0 or adj[t]["v"] < p.start_vol_mult * base:
            continue
        window_high = max(adj[k]["c"] for k in range(max(0, t - p.breakout_lookback + 1), t + 1))
        if adj[t]["c"] < window_high:
            continue
        start = t
        break
    if start is None:
        return None

    # 第一条（硬标准）：回踩期间的最低价不破启动阳线的开盘价
    seg_low_adj = min(adj[k]["l"] for k in range(start + 1, i + 1))
    if seg_low_adj < adj[start]["o"]:
        return None

    # 假回踩之一：放量下跌（出货）
    if adj[i]["c"] < adj[i]["o"] and adj[i]["v"] > p.heavy_down_mult * adj[i - 1]["v"]:
        return None

    # 第二条：量能收缩
    ma5_prev = _mean([adj[k]["v"] for k in range(i - 5, i)])
    vol_ratio = adj[i]["v"] / adj[start]["v"] if adj[start]["v"] > 0 else 0.0
    shrink = vol_ratio <= p.vol_shrink or (ma5_prev > 0 and adj[i]["v"] <= p.vol_ma5_shrink * ma5_prev)
    if not shrink:
        return None

    # 第四条：止跌形态（三选一）
    o, h, l, c = adj[i]["o"], adj[i]["h"], adj[i]["l"], adj[i]["c"]
    signal = None
    body = abs(c - o) / o if o > 0 else 1.0
    if body <= p.doji_body:
        signal = "缩量十字星"
    elif c > o and l > 0 and (min(o, c) - l) / l >= p.shadow_min:
        signal = "带下影小阳线"
    elif c > adj[i - 1]["o"] and c > adv_prev_close(adj, i):
        signal = "阳线收复前日开盘"
    if signal is None:
        return None

    # 展示价位用真实价
    raw_low = min(float(rows[k]["low"]) for k in range(start + 1, i + 1))
    entry = float(rows[i]["close"])
    stop = round(raw_low * (1.0 - p.stop_pct), 2)
    # 压力位 = 回踩前的高点（启动阳线到回踩前一根里的最高价，不含今天）。
    # 这正是第五步「右侧确认」要站上去的那条线（放量收复前高），
    # 与股票推荐用近 20 日最高价的口径不同，因为回踩买点有明确的启动点。
    highs = [float(rows[k]["high"]) for k in range(start, i) if rows[k].get("high") is not None]
    resist = round(max(highs), 2) if highs else None
    start_date = rows[start].get("trade_date")
    if isinstance(start_date, (_dt.date, _dt.datetime)):
        start_date = str(start_date)[:10]

    return {
        "start_date": start_date,
        "start_open": round(float(rows[start]["open"]), 3),
        "pullback_low": round(raw_low, 3),
        "pullback_days": i - start,
        "vol_ratio": round(vol_ratio, 3),
        "signal": signal,
        "entry_price": round(entry, 3),
        "stop_price": stop,
        "resist_price": resist,
    }


def adv_prev_close(adj: Sequence[dict[str, float]], i: int) -> float:
    return adj[i - 1]["c"] if i >= 1 else 0.0


__all__ = ["PullbackParams", "screen_bars", "DEFAULT_STOP_PCT"]
