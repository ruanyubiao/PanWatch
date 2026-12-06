"""市值分档（``fork_screen.tiers``）与「一次回放按档分流」的等价性。

为什么值得单独写一组用例：分流本身不做任何「近似」，它成立的前提是
「加一条 market_cap 约束只改变哪些信号算数」。这个前提一旦被将来的改动
破坏（比如某个条件开始依赖窗口内历史状态），分流就会静默给出错的数——
而它跑在无人值守的批量脚本里，错了没人会发现。
"""

from __future__ import annotations

import pytest

from src.modules.market.fork_screen import tiers
from src.modules.market.fork_screen.scoring import _stats


def test_tier_of_boundaries_are_half_open():
    """档位边界取「下界含、上界不含」，不留缝、不重叠。"""
    assert tiers.tier_of(30 * 1e8) == "小盘"
    assert tiers.tier_of(49.99 * 1e8) == "小盘"
    assert tiers.tier_of(50 * 1e8) == "中盘"
    assert tiers.tier_of(149.99 * 1e8) == "中盘"
    assert tiers.tier_of(150 * 1e8) == "大盘"
    assert tiers.tier_of(299.99 * 1e8) == "大盘"
    assert tiers.tier_of(300 * 1e8) == "超大盘"
    assert tiers.tier_of(5000 * 1e8) == "超大盘"


def test_tier_of_rejects_missing_and_bad_values():
    """市值缺失 / 0 / 负数 / NaN / 非数 → None（不进任何一档，不当成小盘）。"""
    assert tiers.tier_of(None) is None
    assert tiers.tier_of(0) is None
    assert tiers.tier_of(-1) is None
    assert tiers.tier_of(float("nan")) is None
    assert tiers.tier_of("abc") is None


def test_with_tier_adds_bounds_and_leaves_input_untouched():
    rule = {"type": "group", "operator": "AND", "children": [
        {"type": "condition", "name": "change_pct", "params": {"n": 1, "min": 1.0, "max": 9.9}},
    ]}
    out = tiers.with_tier(rule, "中盘")
    caps = [c for c in out["children"] if c.get("name") == "market_cap"]
    assert {c["params"]["op"] for c in caps} == {"gte", "lt"}
    assert {c["params"]["value"] for c in caps} == {50.0, 150.0}
    assert all(c["params"]["n"] == 1 for c in caps), "分档必须看信号日（n=1）"
    # 原对象不能被改：同一棵树要用于四个档位
    assert len(rule["children"]) == 1


def test_with_tier_wraps_or_root_instead_of_relaxing_it():
    """根是 OR 时追加条件等于放松（语义反了），必须包一层 AND。"""
    rule = {"type": "group", "operator": "OR", "children": [
        {"type": "condition", "name": "change_pct", "params": {"n": 1, "min": 1.0, "max": 9.9}},
    ]}
    out = tiers.with_tier(rule, "小盘")
    assert out["operator"] == "AND"
    assert out["children"][0] is not rule and out["children"][0]["operator"] == "OR"


def test_tier_names_strip_existing_suffix():
    assert tiers.tier_names("p11030829-v3") == [
        "p11030829-v3-小盘", "p11030829-v3-中盘", "p11030829-v3-大盘", "p11030829-v3-超大盘",
    ]
    # 已经是分档派生的名字，再分一次不能叠成「-小盘-小盘」
    assert tiers.tier_names("p11030829-v3-小盘")[0] == "p11030829-v3-小盘"


def test_tier_bounds_unknown_label_raises():
    with pytest.raises(ValueError):
        tiers.tier_bounds("大象")


def test_stats_matches_hand_computation():
    """p / W / L / E / 分数：四个累加量 → 一个分数，公式只此一处。"""
    # 3 胜 2 负，盈利合计 0.30、亏损合计 0.20
    out = _stats(3, 2, 0.30, 0.20)
    assert out["win_rate"] == pytest.approx(0.6)
    assert out["avg_win"] == pytest.approx(0.10)
    assert out["avg_loss"] == pytest.approx(0.10)
    # E = 0.6*0.10 - 0.4*0.10 = 0.02 → 20 分
    assert out["expectancy"] == pytest.approx(0.02)
    assert out["score"] == pytest.approx(20.0)


def test_stats_all_win_and_all_loss_degenerate_correctly():
    only_win = _stats(4, 0, 0.40, 0.0)
    assert only_win["avg_loss"] is None
    assert only_win["expectancy"] == pytest.approx(0.10)
    only_loss = _stats(0, 4, 0.0, 0.40)
    assert only_loss["avg_win"] is None
    assert only_loss["expectancy"] == pytest.approx(-0.10)
    assert _stats(0, 0, 0.0, 0.0)["score"] is None
