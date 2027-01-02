"""条件变异算子（动阈值 / 补因子 / 换因子）。

唯一出处：``scripts/mutate_presets.py`` 原先是自己一份实现，现在搬到这里，
脚本改成 import 本模块 —— 两个地方各写一份的话，「变异范围」会在某次改动后
悄悄分叉，而脚本是无人值守跑的，分叉了没人会发现。

用户 2026-11-30 定的规则
------------------------
1. **两种都要**：动阈值（数值参数上下走一步）、换因子（补一个 / 整条换掉）；
2. 新条件必须过三条门槛（``p ≥ 60%``、``n ≥ 300``、``E > 0``）才存；
3. 还必须**比父条件分数高**才有价值 —— 否则天天生成一堆同分垃圾；
4. 名字与分数解耦：名字只带版本号（``父名-v3``），分数只进 ``score`` 列。

OR 组**不加条件**：AND 里加一条是收紧，OR 里加一条是放松，语义是反的。
"""

from __future__ import annotations

import random
import re
from typing import Any, Optional

Rule = dict[str, Any]

#: 可以「补进来」的因子白名单：只放参数简单、语义清楚、历史可用的条件。
FACTOR_TEMPLATES: list[tuple[str, dict]] = [
    ("change_pct", {"n": 1, "min": 1.0, "max": 9.9}),
    ("vol_ratio_single", {"n": 1, "min": 1.2, "max": 10.0, "window": 5}),
    ("turnover_single", {"n": 1, "min": 1.0, "max": 5.0}),
    ("amount_single", {"n": 1, "min": 0.0, "max": 3.0}),
    ("market_cap", {"n": 2, "op": "lte", "value": 50.0}),
    ("more_bullish_candles", {"m": 5, "n": 2}),
    ("consecutive_rising", {"days": 2, "start": 1}),
]

#: 参数步长：百分数 0.5、天/周期 1、市值 5 亿（0.5 亿的差别几乎等价，白烧预算）
_STEP = {
    "min": 0.5, "max": 0.5, "value": 5.0, "days": 1.0, "start": 1.0,
    "n": 1.0, "m": 1.0, "window": 1.0,
}
_INT_KEYS = {"days", "start", "n", "m", "window"}
_SKIP_KEYS = {"op", "mode"}


def leaves(node: Rule) -> list[Rule]:
    if node.get("type") == "condition":
        return [node]
    out: list[Rule] = []
    for child in node.get("children") or []:
        out.extend(leaves(child))
    return out


def _root_children(rule: Rule) -> Optional[list[Rule]]:
    """根节点的 children（只有 AND 组才能安全追加条件）。"""
    if rule.get("type") == "group" and rule.get("operator", "AND") == "AND":
        return rule.setdefault("children", [])
    return None


def mutate_jitter(rule: Rule, rng: random.Random) -> tuple[Optional[Rule], str]:
    """动阈值：随机挑一个数值参数，往上或往下走一步。"""
    targets: list[tuple[Rule, str]] = []
    for leaf in leaves(rule):
        for key, value in (leaf.get("params") or {}).items():
            if key in _SKIP_KEYS:
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                targets.append((leaf, key))
    if not targets:
        return None, ""
    leaf, key = rng.choice(targets)
    params = leaf.setdefault("params", {})
    current = float(params[key])
    step = _STEP.get(key, 1.0)
    sign = 1.0 if rng.random() < 0.5 else -1.0
    value = current + sign * step
    if key in _INT_KEYS:
        value = max(1.0, round(value))
        if float(value) == current:
            value = current + step
        params[key] = int(value)
    else:
        value = round(max(0.0, value), 2)
        if value == current:
            value = round(current + step, 2)
        params[key] = value
    return rule, f"阈值 {leaf.get('name')}.{key}: {current:g} → {params[key]:g}"


def mutate_add(rule: Rule, rng: random.Random) -> tuple[Optional[Rule], str]:
    """换因子之一：补一个当前没有的条件。"""
    children = _root_children(rule)
    if children is None:
        return None, ""
    used = {leaf.get("name") for leaf in leaves(rule)}
    choices = [(name, params) for name, params in FACTOR_TEMPLATES if name not in used]
    if not choices:
        return None, ""
    name, params = rng.choice(choices)
    children.append({"id": None, "type": "condition", "name": name,
                     "params": dict(params)})
    return rule, f"加条件 {name}"


def mutate_swap(rule: Rule, rng: random.Random) -> tuple[Optional[Rule], str]:
    """换因子之二：把某个条件整条换掉。

    「换因子」和「动阈值」的区别就在这：一个是换判据本身，一个是改判据的门槛。
    根节点第一个条件不换 —— 那是这条条件的立身之本。
    """
    children = _root_children(rule)
    if children is None or len(children) < 2:
        return None, ""
    index = rng.randrange(1, len(children))
    removed = children[index]
    if removed.get("type") != "condition":
        return None, ""
    used = {leaf.get("name") for leaf in leaves(rule)}
    choices = [(name, params) for name, params in FACTOR_TEMPLATES
               if name not in used and name != removed.get("name")]
    if not choices:
        return None, ""
    name, params = rng.choice(choices)
    children[index] = {"id": None, "type": "condition", "name": name,
                       "params": dict(params)}
    return rule, f"换因子 {removed.get('name')} → {name}"


OPERATORS = (mutate_jitter, mutate_add, mutate_swap)


def name_for(parent: str, taken: set[str], tag: int) -> str:
    """新条件名：父名 + 版本号，不带分数。

    父名末尾已有的 ``-v3`` 先剥掉，否则第二轮会变成 ``xxx-v3-v4``，几轮之后名字
    长得没法看，也没法从名字回溯它是谁的后代。
    """
    base = re.sub(r"-v\d+$", "", (parent or "explore"))[:24]
    candidate = f"{base}-v{tag}"
    while candidate in taken:
        tag += 1
        candidate = f"{base}-v{tag}"
    return candidate
