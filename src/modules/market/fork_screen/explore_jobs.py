"""条件搜索的定时补位作业（用户 2026-12-31）。

为什么要它
----------
条件搜索（「条件搜索」tab 那条会话）只有两种活法：有人在页面上点「开始搜索」，
或者会话还是 ``running``、巡检线程（``explore.supervise``）把死掉的 worker 拉起。
会话被停止、或者续跑次数用尽被判 ``failed`` 之后就永久停着 —— 2026-12-06 那次
一直停到今天。这个作业每 30 分钟看一次：

- 已经有 running 会话 → 什么都不做（巡检线程负责续跑）；
- 有别的重作业占着机器（``.explore_hold`` 占位文件）→ 让位，下次再来；
- 否则补开一条新会话（起点 ``analysis_floor``、四市场、与 worker 同一套 EVAL_* 口径）。

怎么起
------
只调用 ``explore.ensure_running``（``spawn=False``）：它只写会话行，worker 由
服务内的巡检线程 60 秒内拉起，与页面点「开始搜索」完全同一条路径（同一 cgroup，
发版重启后按断点续跑）。这里不 fork 子进程 —— 多起一个只会和巡检抢。

挂到 PanWatch 自己的 APScheduler（与复盘 / 条件维护 / 推荐同一套），
由 ``fork_review.jobs.register_fork_jobs`` 调用 :func:`register_jobs`。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

JOB_ID = "fork_explore_autostart"
#: 每 30 分钟看一次。补位的粒度不用太细：一次会话一跑就是几天，少了也只是多
#: 空等半小时。用 interval 而不是 cron —— 重启后不该等下一个整点。
INTERVAL_MINUTES = 30


def run_ensure() -> None:
    """定时作业入口：没有在跑的搜索就补一条。"""
    try:
        from . import explore
        from .floor import ANALYSIS_FLOOR_ISO
        from .repository import latest_trade_date

        end = latest_trade_date()
        if end is None:
            logger.warning("fork_explore_autostart：行情库里没有交易日，跳过")
            return
        result = explore.ensure_running(
            base_name=None,
            start_date=ANALYSIS_FLOOR_ISO,
            end_date=end.isoformat(),
            tier=None,
        )
        if result.get("created"):
            logger.info("fork_explore_autostart：已开新会话 %s（%s ~ %s）",
                        result.get("id"), ANALYSIS_FLOOR_ISO, end.isoformat())
        elif result.get("status") == "hold":
            logger.info("fork_explore_autostart：重作业占着机器（%s），本次让位",
                        (result.get("hold") or {}).get("reason"))
        else:
            logger.debug("fork_explore_autostart：会话 %s 仍在跑，跳过", result.get("id"))
    except Exception as exc:  # noqa: BLE001 - 定时作业失败不该让调度器崩
        logger.warning("fork_explore_autostart 失败：%s", exc)


def register_jobs(scheduler: Any) -> None:
    """把补位作业挂到 APScheduler 上（interval，每 30 分钟一次）。"""
    try:
        scheduler.remove_job(JOB_ID)
    except Exception:  # noqa: BLE001
        pass
    scheduler.add_job(
        run_ensure,
        "interval",
        minutes=INTERVAL_MINUTES,
        id=JOB_ID,
        name="条件搜索自动补位",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=600,
    )
    logger.info("fork_explore 定时作业已注册（每 %s 分钟检查一次）", INTERVAL_MINUTES)


def list_jobs(scheduler: Any) -> list[dict[str, Any]]:
    """只读：给排查用（与 fork_pick / fork_rally 同形）。"""
    job = scheduler.get_job(JOB_ID) if scheduler else None
    if job is None:
        return []
    nxt = getattr(job, "next_run_time", None)
    return [
        {
            "id": JOB_ID,
            "name": job.name,
            "next_run": nxt.isoformat() if nxt else None,
        }
    ]


__all__ = ["INTERVAL_MINUTES", "JOB_ID", "list_jobs", "register_jobs", "run_ensure"]
