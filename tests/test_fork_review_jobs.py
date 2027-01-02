"""fork 定时作业：从 crontab 搬进 PanWatch 调度器后的注册契约。

这些用例钉的是「搬完之后行为不能变」：时点、只在工作日、幂等（同一 id 覆盖而不是叠加）、
以及重活必须走子进程（不能在事件循环里跑）。
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def _fake_scheduler():
    """AgentScheduler 的形状：真 APScheduler 在 .scheduler 上（上游 register_mcp_log_cleanup 同款）。"""
    aps = Mock(name="apscheduler")
    return SimpleNamespace(scheduler=aps)


def test_registers_three_review_ticks_preset_pick_and_rally_jobs():
    from src.modules.market.fork_review import jobs

    sched = _fake_scheduler()
    # 4 条（复盘 3 + 条件维护 1）+ 股票推荐 + 大涨评分 + 条件搜索补位 = 7
    assert jobs.register_fork_jobs(sched) == 7

    calls = sched.scheduler.add_job.call_args_list
    review = [c for c in calls if str(c.kwargs["id"]).startswith("fork_market_review")]
    preset = [c for c in calls if c.kwargs["id"] == "fork_preset_daily"]
    pick = [c for c in calls if c.kwargs["id"] == "fork_pick_daily"]
    explore = [c for c in calls if c.kwargs["id"] == "fork_explore_autostart"]

    # 原 crontab: 10,20,30 18 * * 1-5
    assert [(c.kwargs["hour"], c.kwargs["minute"]) for c in review] == [(18, 0), (18, 5), (18, 10)]
    # 原 crontab: 0 20 * * 1-5
    assert [(c.kwargs["hour"], c.kwargs["minute"]) for c in preset] == [(20, 0)]
    # 股票推荐：17:00 日终同步 + 17:30 指数补同步之后，复盘重试窗口之外
    assert [(c.kwargs["hour"], c.kwargs["minute"]) for c in pick] == [(18, 30)]
    # 条件搜索补位（2026-12-31）：interval 每 30 分钟，不是 cron
    assert len(explore) == 1
    assert explore[0].args[1] == "interval" and explore[0].kwargs["minutes"] == 30

    for call in calls:
        if call.kwargs["id"] == "fork_explore_autostart":
            continue
        assert call.args[1] == "cron"
        assert call.kwargs["day_of_week"] == "mon-fri", "只在工作日跑，和原 cron 的 1-5 一致"
        assert call.kwargs["replace_existing"] is True, "重载时覆盖而不是叠加"
        assert call.kwargs["max_instances"] == 1


def test_job_ids_are_stable_so_reload_does_not_duplicate():
    from src.modules.market.fork_review import jobs

    first, second = _fake_scheduler(), _fake_scheduler()
    jobs.register_fork_jobs(first)
    jobs.register_fork_jobs(second)

    ids1 = {c.kwargs["id"] for c in first.scheduler.add_job.call_args_list}
    ids2 = {c.kwargs["id"] for c in second.scheduler.add_job.call_args_list}
    assert ids1 == ids2
    assert ids1 == {
        "fork_market_review_1800",
        "fork_market_review_1805",
        "fork_market_review_1810",
        "fork_preset_daily",
        "fork_pick_daily",
        "fork_rally_score",
        "fork_explore_autostart",
    }


def test_review_job_runs_the_script_as_a_subprocess(monkeypatch, tmp_path):
    """重活必须起子进程：uvicorn 单事件循环里 await 会卡住所有 API。"""
    from src.modules.market import fork_jobs
    from src.modules.market.fork_review import jobs

    captured = {}

    def fake_spawn(job_id, cmd, **kwargs):
        captured["job_id"] = job_id
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return {"mode": "systemd", "unit": "fork-market-review-x", "pid": 4242}

    monkeypatch.setattr(fork_jobs, "spawn", fake_spawn)
    monkeypatch.setattr(jobs, "_data_dir", lambda: tmp_path)
    monkeypatch.delenv("FORK_JOBS_DISABLED", raising=False)
    monkeypatch.delenv("DATA_DIR", raising=False)

    jobs.run_review_tick()

    cmd = captured["cmd"]
    assert captured["job_id"] == "fork_market_review"
    assert cmd[1].endswith("scripts/market_review_tick.py")
    # app/scripts 优先（10-publish 只铺 app/，旧 scripts 里的同名文件是上一版）
    assert "/app/scripts/" in cmd[1] or "/scripts/" in cmd[1]
    assert captured["kwargs"]["env_extra"]["DATA_DIR"] == str(tmp_path)
    assert captured["kwargs"]["log_path"].name == "market_review_cron.log"
    assert jobs._PIDS["fork_market_review"] == 4242


def test_second_trigger_is_skipped_while_previous_still_runs(monkeypatch):
    """18:00 跑到 18:05 还没结束时，18:05 那次不该再起一个进程。"""
    from src.modules.market import fork_jobs
    from src.modules.market.fork_review import jobs

    spawn = Mock(name="spawn")
    monkeypatch.setattr(fork_jobs, "spawn", spawn)
    monkeypatch.setattr(jobs, "_data_dir", lambda: Path("/tmp"))
    monkeypatch.delenv("FORK_JOBS_DISABLED", raising=False)
    monkeypatch.setitem(jobs._PIDS, "fork_market_review", os.getpid())

    jobs.run_review_tick()

    spawn.assert_not_called()


def test_disabled_switch_registers_nothing(monkeypatch):
    from src.modules.market.fork_review import jobs

    monkeypatch.setenv("FORK_JOBS_DISABLED", "1")
    sched = _fake_scheduler()
    assert jobs.register_fork_jobs(sched) == 0
    sched.scheduler.add_job.assert_not_called()


def test_alive_detects_self_and_missing_pid():
    from src.modules.market.fork_review import jobs

    assert jobs._alive(os.getpid()) is True
    assert jobs._alive(0) is False
    assert jobs._alive(999_999_999) is False


def test_list_jobs_only_returns_fork_jobs():
    from src.modules.market.fork_review import jobs

    sched = _fake_scheduler()
    sched.scheduler.get_jobs.return_value = [
        SimpleNamespace(id="fork_market_review_1810", name="大盘复盘", next_run_time=None),
        SimpleNamespace(id="daily_report", name="收盘复盘", next_run_time=None),
    ]
    jobs.register_fork_jobs(sched)

    rows = jobs.list_jobs()
    assert [r["id"] for r in rows] == ["fork_market_review_1810"]


def test_jobs_route_is_declared_before_id_route():
    """/review/jobs 必须排在 /review/{review_id} 前面，否则会被当成 int 而 422。"""
    from src.modules.market.api import fork_review

    paths = [route.path for route in fork_review.router.routes]
    assert "/review/jobs" in paths
    assert paths.index("/review/jobs") < paths.index("/review/{review_id}")
