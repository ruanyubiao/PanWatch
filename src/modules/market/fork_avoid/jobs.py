"""回避股票的触发（不单独设定时作业）。

与回踩买点同一个安排（用户 2026-12-31）：回避股票和股票推荐、回踩买点**放在
同一个定时任务里**，按「股票推荐 → 回踩买点 → 失败条件打分 → 回避股票」顺序串行
执行，避免几个重活同时抢内存。所以这里只有 ``spawn_avoid``，由
``scripts/pick_daily_chain.py`` 在失败条件打分跑完之后调用（打分在前，当天清单用
当天打出来的目录）；对外的手动入口是 ``POST /api/stocks/avoid/run``。
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

JOB_ID = "fork_avoid_daily"


def _repo_root() -> Path:
    """脚本根目录：**app 优先**（发布只铺 app/，见 fork_pick.jobs 的同名注释）。"""
    app = Path(__file__).resolve().parents[4]
    if (app / "scripts").is_dir():
        return app
    return app.parent


def _log_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or "/opt/PanWatch/data") / "logs"


def spawn_avoid(avoid_date: _dt.date, *, window: int = 30) -> int:
    """起一个回避股票子进程，返回 pid。日志写 ``data/logs/avoid-<date>.log``。

    与股票推荐同一条独立 cgroup（见 ``fork_jobs``）：重启 panwatch 不会把它掐掉。
    """
    script = _repo_root() / "scripts" / "avoid_worker.py"
    if not script.exists():
        raise FileNotFoundError(f"回避股票脚本不存在：{script}")
    log_path = _log_dir() / f"avoid-{avoid_date.isoformat()}.log"
    from .. import fork_jobs

    res = fork_jobs.spawn(
        "avoid_worker",
        [sys.executable, str(script), "--date", avoid_date.isoformat(), "--window", str(int(window))],
        log_path=log_path,
        app_root=_repo_root(),
        token=avoid_date.strftime("%Y%m%d"),
    )
    pid = int(res.get("pid") or 0)
    logger.info("fork_avoid 已启动 pid=%s date=%s（mode=%s）", pid or "?", avoid_date, res.get("mode"))
    return pid


def list_jobs(scheduler: Any) -> list[dict[str, Any]]:
    """回避股票不单独挂作业 —— 它跟着股票推荐那条链跑，这里返回空列表保持一致。"""
    return []


__all__ = ["JOB_ID", "list_jobs", "spawn_avoid"]
