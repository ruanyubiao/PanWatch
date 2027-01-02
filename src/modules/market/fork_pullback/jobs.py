"""回踩买点的触发（不单独设定时作业）。

为什么没有自己的定时作业
------------------------
用户 2026-12-17 明确：回踩买点和股票推荐**放在同一个定时任务里**，先跑股票推荐、
再跑回踩买点，避免两个重活同时抢内存。所以这里的 ``spawn_pullback`` 只被
``scripts/pick_daily_chain.py`` 在推荐跑完之后调用；对外的手动入口是
``POST /api/stocks/pullback/run``。
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

JOB_ID = "fork_pullback_daily"


def _repo_root() -> Path:
    """脚本根目录：**app 优先**（发布只铺 app/，另一份是手工副本）。"""
    app = Path(__file__).resolve().parents[4]
    if (app / "scripts").is_dir():
        return app
    return app.parent


def _log_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or "/opt/PanWatch/data") / "logs"


def spawn_pullback(pb_date: _dt.date, *, window: int = 30) -> int:
    """起一个回踩买点子进程，返回 pid。日志写 ``data/logs/pullback-<date>.log``。"""
    script = _repo_root() / "scripts" / "pullback_worker.py"
    if not script.exists():
        raise FileNotFoundError(f"回踩买点脚本不存在：{script}")
    log_dir = _log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"pullback-{pb_date.isoformat()}.log"
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    with log_path.open("ab") as log:
        proc = subprocess.Popen(  # noqa: S603 - 固定脚本 + 整数/日期参数
            [
                sys.executable,
                str(script),
                "--date",
                pb_date.isoformat(),
                "--window",
                str(int(window)),
            ],
            cwd=str(_repo_root()),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    logger.info("fork_pullback 已启动 pid=%s date=%s", proc.pid, pb_date)
    return proc.pid


def list_jobs(scheduler: Any) -> list[dict[str, Any]]:
    """回踩买点不再单独挂作业 —— 它跟着股票推荐那条链跑。

    保留这个函数是为了 ``/api/stocks/review/jobs`` 那份只读清单能一致地合并各模块，
    返回空列表而不是让调用方判断模块有没有这个函数。
    """
    return []


__all__ = ["JOB_ID", "list_jobs", "spawn_pullback"]
