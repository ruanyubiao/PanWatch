"""市值分档搜索（用户 2026-12-06）：小盘 / 中盘 / 大盘 / 超大盘。

分档口径（用户 2026-12-07 修订：中盘收到 50–100，大盘放宽到 100–300）
------------------------------------------------------------
=========  ==============  ==============
档位        下界（亿元）      上界（亿元）
=========  ==============  ==============
小盘        —（0）           50（不含）
中盘        50（含）          100（不含）
大盘        100（含）         300（不含）
超大盘      300（含）         —（无上界）
=========  ==============  ==============

2026-12-03 的初版把中/大盘分界画在 150 亿；12-07 用户按「中盘最多 100 亿」重划，
中盘池因此收窄、大盘池因此放宽，同一母条件的分数会变 —— 已保存条件里的
``market_cap`` 节点是**写死的旧边界**，改这里不会回头改它们，必须用
``scripts/tier_rebuild.py`` 重写节点后再重算。

为什么是「一次回放、按档分流」而不是「每条条件乘 4 次回放」
----------------------------------------------------------
给条件树加一条 ``market_cap`` 约束，只改变「哪些信号算数」，不改任何别的步骤：
求值是逐日、逐股的纯函数，没有路径依赖，也不看历史状态。所以

    「同一条条件的全部信号，按**信号日**市值分流成四档」

与

    「分别回放四条各带一条市值约束的条件」

在数学上是**同一件事**，不是近似。这一点必须强调，因为它决定了脚本能跑完：

* 一条条件一次回放约 6 分钟，71 条 × 4 档 = 284 次 ≈ 28 小时；
* 分流只要 71 次 ≈ 7 小时，且结果逐位相同。

``scripts/tier_search.py --verify`` 会抽一条真实条件做逐位对照（分流 vs 真回放），
不靠这段注释自证。

实现约束：分档只看**信号日**（``n=1``，即「第 1 日 = 数据截至那天」）的市值。
用「倒数第 2 日」会让停牌股在信号日与前一天市值不一致时落进相邻档，边界上
出现无法解释的错位。
"""

from __future__ import annotations

import copy
import math
from typing import Any, Optional

Rule = dict[str, Any]

#: (档位名, 下界亿元（含）, 上界亿元（不含）；None = 无边)
TIERS: tuple[tuple[str, Optional[float], Optional[float]], ...] = (
    ("小盘", None, 50.0),
    ("中盘", 50.0, 100.0),
    ("大盘", 100.0, 300.0),
    ("超大盘", 300.0, None),
)

TIER_LABELS: tuple[str, ...] = tuple(t[0] for t in TIERS)

#: 市值条件里 ``value`` 的单位是亿元（见 conditions._metric_value：元 ÷ 1e8）
_YI = 100_000_000.0


def tier_bounds(label: str) -> tuple[Optional[float], Optional[float]]:
    """档位 → (下界, 上界)，单位亿元。未知档位抛错（不静默当「全部」）。"""
    for name, low, high in TIERS:
        if name == label:
            return low, high
    raise ValueError(f"未知的市值档位：{label}")


def tier_of(cap_yuan: Optional[float]) -> Optional[str]:
    """信号日市值（**元**）→ 档位名；市值缺失/非法返回 ``None``（不分档，不算进任何一档）。"""
    if cap_yuan is None:
        return None
    try:
        cap = float(cap_yuan)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(cap) or cap <= 0:
        return None
    cap_yi = cap / _YI
    for name, low, high in TIERS:
        if low is not None and cap_yi < low:
            continue
        if high is not None and cap_yi >= high:
            continue
        return name
    return None


def _cap_node(op: str, value: float) -> Rule:
    """一条「总市值 op value」条件节点，``n=1`` = 信号日（见模块 docstring）。"""
    return {
        "type": "condition",
        "name": "market_cap",
        "params": {"n": 1, "op": op, "value": float(value)},
    }


def with_tier(rule: Rule, label: str) -> Rule:
    """把档位约束拼进条件树（根 AND 组追加两条：下界 gte、上界 lt）。

    * 不改原对象（深拷贝）——调用方手里那条还要用于别的档位。
    * 根不是 AND 组时包一层 AND：OR 里追加条件是放松，语义反了。
    * 节点不带 ``id``：``evaluator`` 不需要，前端 ``ensureIds`` 会补。
    """
    low, high = tier_bounds(label)
    nodes: list[Rule] = []
    if low is not None:
        nodes.append(_cap_node("gte", low))
    if high is not None:
        nodes.append(_cap_node("lt", high))

    out = copy.deepcopy(rule)
    if out.get("type") == "group" and out.get("operator", "AND") == "AND":
        out.setdefault("children", []).extend(copy.deepcopy(nodes))
        return out
    return {"type": "group", "operator": "AND", "children": [out, *copy.deepcopy(nodes)]}


def tier_names(base: str) -> list[str]:
    """四条派生条件的名字：``父名-小盘`` …（父名里已有的档位后缀会被剥掉）。"""
    root = base
    for label in TIER_LABELS:
        suffix = f"-{label}"
        if root.endswith(suffix):
            root = root[: -len(suffix)]
    return [f"{root}-{label}" for label in TIER_LABELS]
