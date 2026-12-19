"""按市值档位生成/评估候选条件（用户 2026-12-06）。

要解决的问题
------------
之前的条件搜索只产出小盘条件，原因是**因子白名单本身偏小盘**：
``mutate.FACTOR_TEMPLATES`` 里的模板写着「成交额 ≤ 3 亿」「市值 ≤ 50 亿」
「换手 1–5%」—— 这些门槛在小盘股上才有足够信号，所以搜出来的条件天然是小盘。
把已有条件按档切分也救不回来：原有条件命中的信号有 87%–99% 落在小盘，
中盘只剩几十个、大盘和超大盘只有个位数，样本量够不上门槛（详见
``scripts/tier_search.py`` 那次跑的结果）。

这里的做法不是切，而是**每档从零生成一批候选**：
每条候选 = 「该档的市值约束」+ 1~2 个因子。市值约束是硬边界、不可变异
（用户原话：「小盘票是小于 50 亿，这个是个基础条件，不能动，然后其他条件进行组合」）。
不同档位允许出现同一个因子 —— 但只要市值约束不同，它们就是两条不同的条件，
面向的是两群互不重叠的股票；实测同一因子在不同档的胜率差别很大。

为什么一次能评估几十条
----------------------
``scoring.score_batch`` 让多条条件共用一次序列构建。19 条单因子 + 40 条组合
一起评估，代价接近评估 1 条；逐条跑要十几小时，共用之后十几分钟。
"""

from __future__ import annotations

import copy
from typing import Any, Optional

from . import tiers

Rule = dict[str, Any]

#: 全市场口径（四档候选共用，``score_batch`` 要求所有条件股票池一致）
MARKETS: tuple[str, ...] = ("sh", "sz", "cyb", "kcb")
INCLUDE_ST = False
TRADING_DAYS = 30


def _node(name: str, **params: Any) -> Rule:
    return {"type": "condition", "name": name, "params": dict(params)}


#: 与档位无关的因子。key 只用 ASCII —— 它会进条件名，中文名在文件名/URL 里容易出事。
BASE_FACTORS: tuple[tuple[str, str, tuple[Rule, ...]], ...] = (
    ("ma_bull_5_10", "均线多头 5/10", (_node("ma_bullish", periods=[5, 10], n=1),)),
    ("ma_bull_5_10_20", "均线多头 5/10/20", (_node("ma_bullish", periods=[5, 10, 20], n=1),)),
    ("ma_bear_5_10", "均线空头 5/10", (_node("ma_bearish", periods=[5, 10], n=1),)),
    ("above_ma20", "站上 MA20", (_node("close_above_ma", period=20, n=1),)),
    ("above_ma60", "站上 MA60", (_node("close_above_ma", period=60, n=1),)),
    ("up_1_9", "当日涨 1~9.9%", (_node("change_pct", n=1, min=1.0, max=9.9),)),
    ("up_3_9", "当日涨 3~9.9%", (_node("change_pct", n=1, min=3.0, max=9.9),)),
    ("rise_2", "连续 2 日收涨", (_node("consecutive_rising", start=1, days=2),)),
    ("rise_3", "连续 3 日收涨", (_node("consecutive_rising", start=1, days=3),)),
    ("bull_candles_5", "近 5 日阳多于阴", (_node("more_bullish_candles", n=1, m=5),)),
    ("bull_candles_10", "近 10 日阳多于阴", (_node("more_bullish_candles", n=1, m=10),)),
    # 回看天数上限是 30（evaluator 的 _validate_lookback），写 60/120 会直接
    # 抛 ScreenRuleInvalid —— 一批候选里只要有一条非法，整批评估都起不来。
    ("high_20", "创 20 日新高", (_node("new_high", m=20, n=1),)),
    ("high_30", "创 30 日新高", (_node("new_high", m=30, n=1),)),
    ("low_20", "创 20 日新低", (_node("new_low", m=20, n=1),)),
    ("vr_12_10", "量比 1.2~10", (_node("vol_ratio_single", n=1, min=1.2, max=10.0, window=5),)),
    ("vr_15_6", "量比 1.5~6", (_node("vol_ratio_single", n=1, min=1.5, max=6.0, window=5),)),
)

#: 与档位相关的因子：市值越大，换手和成交额的合理区间整体上移 / 下移。
#: 为什么必须分档：超大盘股换手 8% 是异动，小盘股换手 8% 是常态；
#: 用同一组区间，等于让「换手高」在大盘股里变成筛选方向、在小盘股里变成噪声。
TIER_SCALED: dict[str, tuple[tuple[str, str, tuple[Rule, ...]], ...]] = {
    "小盘": (
        ("turn_1_8", "换手 1~8%", (_node("turnover_single", n=1, min=1.0, max=8.0),)),
        ("turn_5_20", "换手 5~20%", (_node("turnover_single", n=1, min=5.0, max=20.0),)),
        ("amt_03_5", "成交额 0.3~5 亿", (_node("amount_single", n=1, min=0.3, max=5.0),)),
        ("amt_1_10", "成交额 1~10 亿", (_node("amount_single", n=1, min=1.0, max=10.0),)),
    ),
    "中盘": (
        ("turn_1_8", "换手 1~8%", (_node("turnover_single", n=1, min=1.0, max=8.0),)),
        ("turn_3_15", "换手 3~15%", (_node("turnover_single", n=1, min=3.0, max=15.0),)),
        ("amt_1_20", "成交额 1~20 亿", (_node("amount_single", n=1, min=1.0, max=20.0),)),
        ("amt_3_30", "成交额 3~30 亿", (_node("amount_single", n=1, min=3.0, max=30.0),)),
    ),
    "大盘": (
        ("turn_05_6", "换手 0.5~6%", (_node("turnover_single", n=1, min=0.5, max=6.0),)),
        ("turn_2_10", "换手 2~10%", (_node("turnover_single", n=1, min=2.0, max=10.0),)),
        ("amt_2_40", "成交额 2~40 亿", (_node("amount_single", n=1, min=2.0, max=40.0),)),
        ("amt_5_60", "成交额 5~60 亿", (_node("amount_single", n=1, min=5.0, max=60.0),)),
    ),
    "超大盘": (
        ("turn_03_4", "换手 0.3~4%", (_node("turnover_single", n=1, min=0.3, max=4.0),)),
        ("turn_1_6", "换手 1~6%", (_node("turnover_single", n=1, min=1.0, max=6.0),)),
        ("amt_5_100", "成交额 5~100 亿", (_node("amount_single", n=1, min=5.0, max=100.0),)),
        ("amt_10_100", "成交额 10~100 亿", (_node("amount_single", n=1, min=10.0, max=100.0),)),
    ),
}


def factors_for(label: str) -> list[tuple[str, str, tuple[Rule, ...]]]:
    """该档位的因子清单：通用因子 + 该档的市值自适应因子。"""
    tiers.tier_bounds(label)  # 未知档位直接抛错，不静默当「全部」
    return [*BASE_FACTORS, *TIER_SCALED[label]]


def tier_rule(label: str, nodes: tuple[Rule, ...] = ()) -> Rule:
    """「该档市值约束 + 给定因子」的完整条件树（根 AND）。

    市值约束用 ``tiers.with_tier`` 拼，和其它派生条件同一套口径
    （下界含、上界不含，看信号日市值）。
    """
    empty: Rule = {"type": "group", "operator": "AND", "children": []}
    rule = tiers.with_tier(empty, label)
    rule.setdefault("children", []).extend(copy.deepcopy(list(nodes)))
    return rule


def battery(label: str, *, factor_keys: Optional[set[str]] = None) -> list[dict[str, Any]]:
    """该档的候选清单：一条「只带市值约束」的基准 + 每条因子一条。

    ``factor_keys`` 给定时只取这些因子（第二轮做组合用）。
    返回的每项是 ``{key, label, rule, note}``，``key`` 进条件名。
    """
    out: list[dict[str, Any]] = []
    if not factor_keys:
        out.append({"key": "cap_only", "label": "只带市值约束", "note": "基准：该档全市场",
                    "rule": tier_rule(label)})
    for key, text, nodes in factors_for(label):
        if factor_keys is not None and key not in factor_keys:
            continue
        out.append({"key": key, "label": text, "note": f"单因子 {text}",
                    "rule": tier_rule(label, nodes)})
    return out


def pair_key(a: str, b: str) -> str:
    """组合键：字母序拼接，保证 A+B 与 B+A 是同一个键（去重用）。"""
    left, right = sorted((a, b))
    return f"{left}+{right}"


def pair_battery(label: str, keys: list[str]) -> list[dict[str, Any]]:
    """把给定的因子两两组合（只出组合，不含单因子）。"""
    table = {key: nodes for key, _text, nodes in factors_for(label)}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, first in enumerate(keys):
        for second in keys[i + 1:]:
            key = pair_key(first, second)
            if key in seen:
                continue
            seen.add(key)
            nodes = tuple(table[first]) + tuple(table[second])
            out.append({"key": key, "label": key, "note": f"组合 {first} + {second}",
                        "rule": tier_rule(label, nodes)})
    return out


def condition_name(label: str, key: str) -> str:
    """条件名：``档位-因子键``。档位在最前面，条件列表按名字排序时同档聚在一起。"""
    return f"{label}-{key}"


def gate(result: dict[str, Any]) -> tuple[bool, Optional[str]]:
    """三条门槛：p ≥ 60%、n ≥ 300、E > 0。与 ``explore``/``preset_store`` 同一套。"""
    resolved = result.get("resolved") or 0
    win = result.get("win_rate")
    expct = result.get("expectancy")
    if resolved < 300:
        return False, f"样本不足：n={resolved} < 300"
    if win is None or win < 0.60:
        return False, f"胜率不足：p={0 if win is None else win * 100:.1f}% < 60%"
    if expct is None or expct <= 0:
        return False, f"期望不为正：E={0 if expct is None else expct * 100:.2f}%"
    return True, None


__all__ = [
    "MARKETS", "INCLUDE_ST", "TRADING_DAYS", "BASE_FACTORS", "TIER_SCALED",
    "factors_for", "tier_rule", "battery", "pair_battery", "pair_key",
    "condition_name", "gate",
]
