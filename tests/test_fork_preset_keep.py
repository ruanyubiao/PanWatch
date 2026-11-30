"""三条门槛（p≥60 / n≥300 / E>0）、列表新列、以及「打分」后台任务的单飞。

用户 2026-11-30 第 2、3 条。这里只测「判断与调度」，不测打分本身（那在
``test_fork_preset_scoring.py``，口径在 ``fork_screen/scoring.py``）。
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from src.modules.market.api import fork_screen
from src.modules.market.fork_screen import presets, score_jobs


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
    assert data["thresholds"] == {"prob_min": 60.0, "signals_min": 300,
                                 "expectancy_min": 0.0}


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
