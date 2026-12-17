"""股票推荐的触发与定时作业。

两件事
------
1. ``spawn_pick`` —— 起一个子进程跑 ``scripts/pick_worker.py``（推荐本体很重，
   不能在事件循环里同步跑）。
2. ``register_jobs`` —— 把「数据更新 + 大盘复盘之后跑一次」挂到 PanWatch 已有的
   APScheduler 上。时点定在 18:30（17:00 日终同步、17:30 指数补同步之后，
   大盘复盘 17:50–18:10 重试窗口之外，条件维护 20:00 之前），
   保证拿到的行情、预测、复盘都是当天最新的。

作业用子进程执行（与复盘、条件维护同一套做法）：子进程隔离内存、可被杀，且
执行形态和手工跑脚本完全一致 —— 出问题时可以照着命令复现。
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional


from . import store

logger = logging.getLogger(__name__)

#: 每天几点跑（工作日）。18:30 的理由见模块头。
PICK_TIME = "18:30"
JOB_ID = "fork_pick_daily"


def _repo_root() -> Path:
    """脚本根目录：**app 优先**。

    发布脚本只铺 ``app/``，``/opt/PanWatch/scripts`` 是手工同步的副本 —— 取后者
    会让线上跑到旧脚本而且完全不报错（2026-12-03 条件探索踩过）。
    """
    app = Path(__file__).resolve().parents[4]
    if (app / "scripts").is_dir():
        return app
    return app.parent


def _log_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or "/opt/PanWatch/data") / "logs"


def spawn_pick(pick_date: _dt.date, *, window: int = 30) -> int:
    """起一个推荐子进程，返回 pid。日志写 ``data/logs/pick-<date>.log``。"""
    script = _repo_root() / "scripts" / "pick_worker.py"
    if not script.exists():
        raise FileNotFoundError(f"推荐脚本不存在：{script}")
    log_dir = _log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"pick-{pick_date.isoformat()}.log"
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    with log_path.open("ab") as log:
        proc = subprocess.Popen(  # noqa: S603 - 固定脚本 + 整数/日期参数
            [
                sys.executable,
                str(script),
                "--date", pick_date.isoformat(),
                "--window", str(int(window)),
            ],
            cwd=str(_repo_root()),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    logger.info("fork_pick 已启动 pid=%s date=%s", proc.pid, pick_date)
    return proc.pid


def spawn_chain(pick_date: _dt.date, *, window: int = 30) -> int:
    """起「推荐 → 回踩买点」串行链（用户 2026-12-17：同一个定时作业，先推荐后回踩）。

    两件事都要载全市场面板，并跑会 OOM，所以用一条 shell/python 链接起来
    （``scripts/pick_daily_chain.py`` 里串行 subprocess），不是两个并行进程。
    """
    script = _repo_root() / "scripts" / "pick_daily_chain.py"
    if not script.exists():
        # 老部署没有链脚本：退回只跑推荐，不让定时作业整个失效
        return spawn_pick(pick_date, window=window)
    log_dir = _log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"pick-chain-{pick_date.isoformat()}.log"
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    with log_path.open("ab") as log:
        proc = subprocess.Popen(  # noqa: S603 - 固定脚本 + 整数/日期参数
            [sys.executable, str(script), "--date", pick_date.isoformat(), "--window", str(int(window))],
            cwd=str(_repo_root()),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    logger.info("fork_pick 链（推荐→回踩买点）已启动 pid=%s date=%s", proc.pid, pick_date)
    return proc.pid


def run_daily() -> None:
    """定时作业入口：跑最近交易日的推荐。"""
    from . import service

    try:
        day = service.resolve_pick_date(None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("fork_pick_daily 取交易日失败，跳过：%s", exc)
        return
    st = store.PickStore()
    try:
        st.ensure_schema()
        current = st.run_of(day)
    except Exception as exc:  # noqa: BLE001
        logger.warning("fork_pick_daily 读运行记录失败，跳过：%s", exc)
        return
    if current and current.get("status") == store.RUN_RUNNING:
        logger.info("fork_pick_daily：%s 已经在跑，跳过", day)
        return
    try:
        spawn_chain(day)
    except Exception as exc:  # noqa: BLE001
        logger.warning("fork_pick_daily 启动失败：%s", exc)


def register_jobs(scheduler: Any) -> None:
    """挂到应用调度器上（幂等：同 id 先清掉再挂）。

    用 ``"cron"`` 位置参数 + kwargs 的写法，与 ``fork_review.jobs`` 完全一致 ——
    两处风格不同的话，测试和运维命令会各写一套。
    """
    try:
        scheduler.remove_job(JOB_ID)
    except Exception:  # noqa: BLE001 - 不存在就是第一次挂
        pass
    hour, minute = (int(part) for part in PICK_TIME.split(":"))
    scheduler.add_job(
        run_daily,
        "cron",
        day_of_week="mon-fri",
        hour=hour,
        minute=minute,
        id=JOB_ID,
        name="股票推荐（盘后）",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=1800,
    )
    logger.info("fork_pick 定时作业已注册 %s 工作日", PICK_TIME)


def list_jobs(scheduler: Any) -> list[dict[str, Any]]:
    """给只读接口看：下一次什么时候跑。"""
    job = scheduler.get_job(JOB_ID) if scheduler else None
    if job is None:
        return []
    nxt = getattr(job, "next_run_time", None)
    return [
        {
            "id": JOB_ID,
            "name": "股票推荐（盘后）",
            "time": PICK_TIME,
            "next_run": nxt.isoformat(timespec="seconds") if nxt else None,
        }
    ]


__all__ = ["JOB_ID", "PICK_TIME", "list_jobs", "register_jobs", "run_daily", "spawn_chain", "spawn_pick"]
