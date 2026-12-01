"""条件探索：三条门槛 / 变异算子 / 接口默认值。

真实搜索要跑几小时、还要连 MySQL，这里只钉「会悄悄错掉、错了没人发现」的部分：

- 三条门槛的边界（p=60%、n=300、E=0 到底算不算过）；
- 变异算子必须真的改动规则，且 **OR 组不能追加条件**（AND 加一条是收紧，
  OR 加一条是放松，语义是反的）；
- 新条件名不能无限叠加 ``-v3-v4``；
- 接口的起始时间默认 2020-01-01（用户 2026-12-01 明确定的值）。
"""

from __future__ import annotations

import copy
import random

from src.modules.market.api.fork_explore import StartRequest
from src.modules.market.fork_screen import explore, mutate


# --------------------------------------------------------------- 三条门槛


def test_keepable_requires_all_three():
    assert explore.keepable(0.60, 300, 0.01) is True
    # 胜率差一点
    assert explore.keepable(0.5999, 300, 0.01) is False
    # 样本差一条
    assert explore.keepable(0.60, 299, 0.01) is False
    # 期望刚好 0（不赚不赔）不算过
    assert explore.keepable(0.60, 300, 0.0) is False
    # 没算出来
    assert explore.keepable(None, 300, 0.01) is False
    assert explore.keepable(0.60, None, 0.01) is False
    assert explore.keepable(0.60, 300, None) is False


# --------------------------------------------------------------- 变异算子


def _rule(*conditions: str) -> dict:
    return {
        "type": "group", "operator": "AND", "id": None,
        "children": [
            {"id": None, "type": "condition", "name": name, "params": {"min": 1.0, "max": 9.9}}
            for name in conditions
        ],
    }


def test_jitter_changes_a_numeric_param():
    rule = _rule("change_pct")
    rng = random.Random(7)
    mutated, text = mutate.mutate_jitter(copy.deepcopy(rule), rng)
    assert mutated is not None
    assert text.startswith("阈值")
    params = mutated["children"][0]["params"]
    assert (params["min"], params["max"]) != (1.0, 9.9)


def test_add_appends_only_to_and_group():
    rule = _rule("change_pct", "turnover_single")
    mutated, text = mutate.mutate_add(copy.deepcopy(rule), random.Random(3))
    assert mutated is not None and text.startswith("加条件")
    assert len(mutated["children"]) == 3

    or_rule = _rule("change_pct")
    or_rule["operator"] = "OR"
    mutated_or, _ = mutate.mutate_add(copy.deepcopy(or_rule), random.Random(3))
    assert mutated_or is None, "OR 组追加条件等于放松语义，必须拒绝"


def test_swap_replaces_one_condition_keeps_first():
    rule = _rule("change_pct", "turnover_single", "amount_single")
    mutated, text = mutate.mutate_swap(copy.deepcopy(rule), random.Random(11))
    assert mutated is not None and text.startswith("换因子")
    assert len(mutated["children"]) == 3
    # 第一条是立身之本，不允许被换掉
    assert mutated["children"][0]["name"] == "change_pct"


def test_name_for_does_not_stack_version_suffix():
    assert mutate.name_for("p11030829", set(), 3) == "p11030829-v3"
    assert mutate.name_for("p11030829-v3", set(), 4) == "p11030829-v4"
    assert mutate.name_for("空条件", set(), 1) == "空条件-v1"


# --------------------------------------------------------------- 接口默认


def test_start_request_defaults_to_2021():
    # 用户 2026-12-01：起始时间要与已保存条件的评分基准（2021-01-04）一致，
    # 否则同一条件在「搜索」和「条件列表」里会给出两个不可比的分数。
    payload = StartRequest()
    assert payload.start_date == "2021-01-04"
    assert payload.base_name is None
    assert payload.end_date is None
