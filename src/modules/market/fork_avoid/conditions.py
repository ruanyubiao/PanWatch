"""「回避股票」的失败条件目录（用户 2026-12-31 新增）。

这一页回答的是「今天哪些票该躲开」：**失败条件**是一组历史回放里胜率很低、
期望为负的条件。每天盘后把每条失败条件各跑一遍条件选股，取并集，就是当天的
回避清单。

实测结论（2026-12-31 在云端 3 年面板上打分，全池基准胜率 48.6%）
----------------------------------------------------------------
* 失败概率高的是**高换手 + 追高**这一类：换手 > 25% 胜率 30.4%、大涨 7% 且换手
  > 25% 胜率 29.4%、大涨 5% 且换手 > 15% 胜率 33.8%……
* 传统说的「破位」（均线空头排列、创 20 日新低、连跌 3~5 日）**并不差**：胜率
  49%~53%、期望还是正的（这个样本里均值回归占上风）。所以它们没有进目录 ——
  失败概率高不高是数据说的，不是命名说了算。
* 门槛：失败概率 ≥ 60%（胜率 ≤ 40%）、样本 ≥ 300、期望 < 0；只有三条同时成立的
  才留在 ``stock_avoid_condition`` 表里（页面那颗「失败条件列表」按钮读它）。

改条件的口径/门槛要同步三处：本文件（候选目录）、``scripts/score_avoid_conditions.py``
（打分并写库）、``stock_avoid_condition`` 表。
"""

from __future__ import annotations

from typing import Any

#: 所有失败条件共用的选股口径：30 个交易日窗口、四个市场（不含北交所）、含 ST。
MARKETS: tuple[str, ...] = ("sh", "sz", "cyb", "kcb")
TRADING_DAYS = 30
INCLUDE_ST = True

#: 入库门槛（都在同一套口径下）：失败概率 = 100 − 胜率。
MIN_FAIL_RATE = 60.0
MIN_SIGNALS = 300
MAX_EXPECTANCY = 0.0


def _cond(name: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"type": "condition", "id": None, "name": name, "params": params}


def _and(*children: dict[str, Any]) -> dict[str, Any]:
    return {"type": "group", "id": None, "operator": "AND", "children": list(children)}


def _request(rule: dict[str, Any]) -> dict[str, Any]:
    return {
        "trading_days": TRADING_DAYS,
        "markets": list(MARKETS),
        "include_st": INCLUDE_ST,
        "market_cap": None,
        "rule": rule,
        "asof": None,
    }


#: 候选失败条件：``key`` 是稳定标识（表主键），``label`` 是页面上显示的名字。
CANDIDATES: tuple[dict[str, Any], ...] = (
    {
        "key": "jump_high_turnover_25",
        "label": "大涨 7% 且换手超 25%",
        "description": "当日涨幅超 7% 同时换手率高于 25%：追高 + 筹码剧烈换手，历史胜率最低的一档",
        "rule": _and(
            _cond("change_pct", {"n": 1, "min": 7, "max": 20}),
            _cond("turnover_single", {"n": 1, "min": 25, "max": 500}),
        ),
    },
    {
        "key": "high_turnover_25",
        "label": "换手率超 25%",
        "description": "当日换手率高于 25%，一天里四分之一的流通筹码换手",
        "rule": _and(_cond("turnover_single", {"n": 1, "min": 25, "max": 500})),
    },
    {
        "key": "rise_high_turnover_15",
        "label": "大涨 5% 且换手超 15%",
        "description": "当日涨幅超 5% 同时换手率高于 15%：追高 + 高换手",
        "rule": _and(
            _cond("change_pct", {"n": 1, "min": 5, "max": 20}),
            _cond("turnover_single", {"n": 1, "min": 15, "max": 500}),
        ),
    },
    {
        "key": "high_turnover_15",
        "label": "换手率超 15%",
        "description": "当日换手率高于 15%，筹码剧烈换手",
        "rule": _and(_cond("turnover_single", {"n": 1, "min": 15, "max": 500})),
    },
    {
        "key": "new_high30_high_turnover",
        "label": "创 30 日新高且换手超 10%",
        "description": "收盘创近 30 个交易日新高，同时换手率高于 10%：追高位置 + 放量换手",
        "rule": _and(
            _cond("new_high", {"m": 30, "n": 1}),
            _cond("turnover_single", {"n": 1, "min": 10, "max": 500}),
        ),
    },
    {
        "key": "rise3_high_turnover",
        "label": "连涨 3 日且换手超 10%",
        "description": "连续 3 日上涨同时换手率高于 10%：短线涨幅透支",
        "rule": _and(
            _cond("consecutive_rising", {"start": 1, "days": 3}),
            _cond("turnover_single", {"n": 1, "min": 10, "max": 500}),
        ),
    },
    {
        "key": "jump_7pct",
        "label": "单日暴涨超 7%",
        "description": "当日涨幅超过 7%，一根大阳线拉起来",
        "rule": _and(_cond("change_pct", {"n": 1, "min": 7, "max": 20})),
    },
    {
        "key": "dead_cross_high_turnover",
        "label": "均线死叉且换手超 10%",
        "description": "MA5 下穿 MA10 同时换手率高于 10%：转弱还在放量换手",
        "rule": _and(
            _cond("ma_dead_cross", {"fast": 5, "slow": 10, "n": 1, "m": 1}),
            _cond("turnover_single", {"n": 1, "min": 10, "max": 500}),
        ),
    },
)


def candidate_requests() -> list[dict[str, Any]]:
    """候选条件的完整 ``ScreenRequest`` 形状（打分脚本与单测共用）。"""
    return [
        {
            "key": item["key"],
            "label": item["label"],
            "description": item["description"],
            "request": _request(item["rule"]),
        }
        for item in CANDIDATES
    ]


def candidate_of(key: str) -> dict[str, Any] | None:
    for item in candidate_requests():
        if item["key"] == key:
            return item
    return None


__all__ = [
    "CANDIDATES",
    "INCLUDE_ST",
    "MARKETS",
    "MAX_EXPECTANCY",
    "MIN_FAIL_RATE",
    "MIN_SIGNALS",
    "TRADING_DAYS",
    "candidate_of",
    "candidate_requests",
]
