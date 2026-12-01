"""变异算子：动阈值 + 换因子（用户 2026-11-30 第 4 条「两种都要」）。

这里只测「生成的候选长什么样、有没有越界」，不跑打分（打分要面板，属于集成）。
"""

from __future__ import annotations

import copy
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import mutate_presets as mp  # noqa: E402


def rule() -> dict:
    return {
        "type": "group",
        "id": None,
        "operator": "AND",
        "children": [
            {
                "type": "condition",
                "id": "a",
                "name": "change_pct",
                "params": {"n": 1, "min": 1.0, "max": 9.9},
            },
            {
                "type": "condition",
                "id": "b",
                "name": "market_cap",
                "params": {"n": 2, "op": "lte", "value": 45.0},
            },
        ],
    }


def test_jitter_moves_one_numeric_param():
    rng = random.Random(7)
    mutated, note = mp.mutate_jitter(copy.deepcopy(rule()), rng)
    assert mutated is not None
    assert note.startswith("阈值 ")
    before = {leaf["name"]: dict(leaf["params"]) for leaf in mp._leaves(rule())}
    after = {leaf["name"]: dict(leaf["params"]) for leaf in mp._leaves(mutated)}
    changed = [name for name in before if before[name] != after[name]]
    assert len(changed) == 1, "一次只该动一个参数，动两处就不是「微调」了"


def test_jitter_never_touches_operator_field():
    """``op``（lte/gte）是语义不是阈值，动它等于换了个条件。"""
    for seed in range(20):
        mutated, _ = mp.mutate_jitter(copy.deepcopy(rule()), random.Random(seed))
        for leaf in mp._leaves(mutated or rule()):
            if leaf["name"] == "market_cap":
                assert leaf["params"]["op"] == "lte"


def test_jitter_keeps_integers_integral():
    for seed in range(20):
        mutated, _ = mp.mutate_jitter(copy.deepcopy(rule()), random.Random(seed))
        for leaf in mp._leaves(mutated or rule()):
            for key in ("n", "days", "start", "m", "window"):
                value = (leaf.get("params") or {}).get(key)
                if value is not None:
                    assert isinstance(value, int)
                    assert value >= 1


def test_add_appends_a_factor_that_is_not_there():
    mutated, note = mp.mutate_add(copy.deepcopy(rule()), random.Random(3))
    assert mutated is not None
    assert note.startswith("加条件 ")
    names = [leaf["name"] for leaf in mp._leaves(mutated)]
    assert len(names) == 3
    assert len(set(names)) == 3, "不能补一个已经存在的条件"


def test_add_gives_up_when_all_factors_used():
    full = rule()
    full["children"] += [
        {"type": "condition", "id": None, "name": name, "params": dict(params)}
        for name, params in mp.FACTOR_TEMPLATES
    ]
    mutated, note = mp.mutate_add(full, random.Random(1))
    assert mutated is None and note == ""


def test_swap_replaces_one_factor_and_keeps_the_first():
    mutated, note = mp.mutate_swap(copy.deepcopy(rule()), random.Random(11))
    assert mutated is not None
    assert note.startswith("换因子 ")
    assert mutated["children"][0]["name"] == "change_pct", "根节点第一个条件是立身之本，不换"
    assert mutated["children"][1]["name"] != "market_cap"


def test_swap_needs_at_least_two_children():
    single = {"type": "group", "operator": "AND", "children": [rule()["children"][0]]}
    mutated, _ = mp.mutate_swap(single, random.Random(1))
    assert mutated is None


def test_swap_refuses_when_no_replacement_left():
    """候选池里没有可换的因子时必须拒绝。

    注意 patch 的是**算子所在的模块**（``fork_screen.mutate``），不是脚本：
    2026-12-01 起算子只有一份实现（脚本 import 它），脚本里的 ``FACTOR_TEMPLATES``
    只是同一个对象的另一个名字 —— 改它不会影响算子读到的值，这条用例会假绿。
    """
    from src.modules.market.fork_screen import mutate as impl

    tiny = impl.FACTOR_TEMPLATES[:1]
    original = impl.FACTOR_TEMPLATES
    try:
        impl.FACTOR_TEMPLATES = tiny
        mutated, _ = mp.mutate_swap(copy.deepcopy(rule()), random.Random(2))
        assert mutated is None
    finally:
        impl.FACTOR_TEMPLATES = original


def test_name_is_unique_and_without_score_suffix():
    taken = {"p11040240", "p11040240-v1"}
    name = mp._name_for("p11040240", taken, 1)
    assert name not in taken
    assert name.startswith("p11040240-v")
    assert len(name) <= 32


def test_or_rule_is_not_mutated_by_add():
    """OR 组追加条件会改变语义（不是更严，而是更松），所以直接放弃。"""
    or_rule = rule()
    or_rule["operator"] = "OR"
    mutated, _ = mp.mutate_add(or_rule, random.Random(1))
    assert mutated is None
