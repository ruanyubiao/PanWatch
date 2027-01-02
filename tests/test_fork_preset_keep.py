"""三条门槛（p≥60 / n≥300 / E>0）、列表新列、以及「打分」后台任务的单飞。

用户 2026-11-30 第 2、3 条。这里只测「判断与调度」，不测打分本身（那在
``test_fork_preset_scoring.py``，口径在 ``fork_screen/scoring.py``）。
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from src.modules.market.api import fork_screen
from src.modules.market.fork_screen import presets, score_jobs, tiers


def payload() -> dict:
    return {
        "trading_days": 30,
        "markets": ["sh", "sz"],
        "include_st": False,
        "rule": {
            "type": "group",
            "id": "g-root",
            "operator": "AND",
            "children": [
                {
                    "type": "condition",
                    "id": "c1",
                    "name": "consecutive_bullish",
                    "params": {"start": 1, "days": 4},
                }
            ],
        },
    }


def save(name: str = "门槛测试") -> dict:
    return presets.save(name, payload(), overwrite=True)


# --------------------------------------------------------------------- 门槛
@pytest.mark.parametrize(
    "prob,signals,expect,expected",
    [
        (60.0, 300, 0.1, True),      # 边界都刚好踩线
        (59.9, 500, 2.0, False),     # 胜率差一点
        (70.0, 299, 2.0, False),     # 样本差一笔
        (70.0, 500, 0.0, False),     # 期望正好 0 = 不赚不赔，不算合格
        (70.0, 500, -0.2, False),    # 期望为负
        (None, 500, 2.0, False),     # 没评分
        (70.0, None, 2.0, False),    # 没样本数
        (70.0, 500, None, False),    # 没期望
    ],
)
def test_keepable_requires_all_three(prob, signals, expect, expected):
    record = {"prob": prob, "signals": signals, "expectancy": expect}
    assert presets.keepable(record) is expected


def test_list_marks_keep_and_thresholds():
    record = save()
    presets.set_score(record["name"], 285.3, 88.5,
                      avg_win=33.31, avg_loss=8.38, expectancy=28.53, signals=636)
    data = fork_screen.list_screen_presets()
    item = next(row for row in data["items"] if row["name"] == record["name"])
    assert item["keep"] is True
    assert item["avg_win"] == pytest.approx(33.31, abs=0.01)
    assert item["avg_loss"] == pytest.approx(8.38, abs=0.01)
    assert item["expectancy"] == pytest.approx(28.53, abs=0.01)
    assert item["signals"] == 636
    # 这条 payload 没有市值节点 → 判不出档 → 退回绝对门槛（p=88.5 够线）→ admit
    assert item["verdict"] == "admit"
    assert item["tier"] is None
    assert data["thresholds"] == {
        "prob_min": 60.0, "signals_min": 300, "expectancy_min": 0.0,
        "rel_pp": 2.0, "drop_rel_pp": 0.0, "drop_expectancy": 0.0,
        "tier_base_prob": dict(tiers.TIER_BASE_PROB),
    }


def test_list_marks_unscored_as_not_keep():
    record = save("没评分")
    data = fork_screen.list_screen_presets()
    item = next(row for row in data["items"] if row["name"] == record["name"])
    assert item["keep"] is False


def test_set_score_none_clears_four_numbers():
    """分数被清空（规则改了）时，四个描述量必须一起清 —— 不能留着旧 p/W/L。"""
    record = save("清空测试")
    presets.set_score(record["name"], 100.0, 70.0, avg_win=5.0, avg_loss=2.0,
                      expectancy=1.0, signals=800)
    after = presets.set_score(record["name"], None)
    assert after["score"] is None
    assert after["prob"] is None
    assert after["signals"] is None


# ------------------------------------------------- 打分任务：不重复计算
@pytest.fixture()
def fake_state(tmp_path, monkeypatch):
    """把任务状态文件指到临时目录，避免污染真实 DATA_DIR。"""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(score_jobs, "_score_at_of", lambda name: None)
    return tmp_path


def test_score_job_start_is_single_flight(fake_state, monkeypatch):
    spawned: list[str] = []

    def fake_spawn(name: str) -> int:
        spawned.append(name)
        return 4242

    monkeypatch.setattr(score_jobs, "_spawn", fake_spawn)
    monkeypatch.setattr(score_jobs, "_pid_alive", lambda pid: True)

    first = score_jobs.start("甲")
    assert first["state"] == "started"
    # 同一条再点：不许再起第二个进程
    again = score_jobs.start("甲")
    assert again["state"] == "running"
    assert "正在计算" in again["message"]
    # 另一条：同时只跑一个，返回 busy 并说清在算哪条
    other = score_jobs.start("乙")
    assert other["state"] == "busy"
    assert other["name"] == "甲"
    assert spawned == ["甲"]


def test_score_job_survives_reload(fake_state, monkeypatch):
    """状态落盘：换一个「进程」也能看到任务在跑（页面刷新不该以为丢了）。"""
    monkeypatch.setattr(score_jobs, "_spawn", lambda name: 777)
    monkeypatch.setattr(score_jobs, "_pid_alive", lambda pid: True)
    score_jobs.start("丙")
    state = json.loads((fake_state / score_jobs.STATE_FILE).read_text(encoding="utf-8"))
    assert state["jobs"]["丙"]["state"] == "running"
    assert score_jobs.status("丙")["state"] == "running"


def test_score_job_marks_done_when_score_landed(fake_state, monkeypatch):
    monkeypatch.setattr(score_jobs, "_spawn", lambda name: 888)
    monkeypatch.setattr(score_jobs, "_pid_alive", lambda pid: True)
    score_jobs.start("丁")
    # 进程退出 + 库里分数时间变了 → 判 done（而不是一直转圈）
    monkeypatch.setattr(score_jobs, "_pid_alive", lambda pid: False)
    monkeypatch.setattr(score_jobs, "_score_at_of",
                        lambda name: datetime(2026, 11, 30, 19, 30).isoformat())
    assert score_jobs.status("丁")["state"] == "done"


def test_score_job_marks_failed_when_nothing_written(fake_state, monkeypatch):
    monkeypatch.setattr(score_jobs, "_spawn", lambda name: 999)
    monkeypatch.setattr(score_jobs, "_pid_alive", lambda pid: True)
    score_jobs.start("戊")
    monkeypatch.setattr(score_jobs, "_pid_alive", lambda pid: False)
    assert score_jobs.status("戊")["state"] == "failed"


# --- 2026-12-09：分档口径（入库线 ≠ 删除线） -----------------------------


def _tiered(prob: float, signals: int, expectancy: float, cap: tuple | None):
    """造一条带档位约束的记录（不带档位就给 None）。"""
    children = []
    if cap is not None:
        low, high = cap
        if low is not None:
            children.append({"type": "condition", "name": "market_cap",
                             "params": {"n": 1, "op": "gte", "value": low}})
        if high is not None:
            children.append({"type": "condition", "name": "market_cap",
                             "params": {"n": 1, "op": "lt", "value": high}})
    return {
        "prob": prob, "signals": signals, "expectancy": expectancy,
        "request": {"trading_days": 30, "markets": ["sh", "sz", "cyb", "kcb"],
                    "include_st": False,
                    "rule": {"type": "group", "operator": "AND", "children": children}},
    }


def test_drop_line_is_not_the_absolute_probability():
    """回归 12-09 事故：小盘 p=53.7%（相对 +1.6pp）在绝对线下「不合格」，
    但按分档口径只是落在迟滞带，**不能删**。"""
    row = _tiered(53.7, 209881, 3.04, (None, 50.0))
    verdict, tier, rel = presets.tiered_verdict(row)
    assert (tier, verdict) == ("小盘", "hold")
    assert rel == pytest.approx(1.63, abs=0.01)
    # 绝对口径会判它不合格 —— 这正是当初误删 100 条的原因
    assert presets.keepable(row) is False


def test_drop_requires_both_bad_numbers():
    """期望 ≤0 但胜率高于本档基准 → 迟滞带（不删）；两个都踩线才删。"""
    only_bad_expectancy = _tiered(55.0, 5000, -0.5, (None, 50.0))
    assert presets.tiered_verdict(only_bad_expectancy)[0] == "hold"

    both_bad = _tiered(51.0, 5000, -0.5, (None, 50.0))
    verdict, tier, rel = presets.tiered_verdict(both_bad)
    assert (tier, verdict) == ("小盘", "drop")
    assert rel < 0


def test_unknown_when_tier_or_score_missing():
    """没评分 → unknown（一律不删，没证据不等于证据不利）。

    判不出档位但**已评分**的不是 unknown：它退回绝对门槛判入库，且永不自动删除。
    """
    assert presets.tiered_verdict({"prob": None, "signals": None,
                                   "expectancy": None})[0] == "unknown"
    # 无档位、绝对口径够线 → admit；不够线 → hold（不是 drop，不能删）
    assert presets.tiered_verdict(_tiered(70.0, 9000, 3.0, None))[0] == "admit"
    weak = presets.tiered_verdict(_tiered(50.0, 9000, -0.5, None))
    assert (weak[0], weak[1], weak[2]) == ("hold", None, None)


def test_admit_uses_relative_line_and_sample_floor():
    """入库看「相对本档基准 ≥ +2pp」而不是绝对 60%。"""
    # 超大盘基准 45.11：47.6 = +2.5pp，够线
    assert presets.tiered_verdict(_tiered(47.6, 5000, 1.0, (300.0, None)))[0] == "admit"
    # 小盘基准 52.07：53.5 = +1.4pp，不够线
    assert presets.tiered_verdict(_tiered(53.5, 5000, 1.0, (None, 50.0)))[0] == "hold"
    # 相对够但样本太少
    assert presets.tiered_verdict(_tiered(60.0, 200, 1.0, (None, 50.0)))[0] == "hold"
