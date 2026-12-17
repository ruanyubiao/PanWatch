"""大涨数据的定时作业：每晚给一批待评分事件生成条件并回放打分。

为什么是「每晚一批」而不是「一次全量」
------------------------------------
全库扫出 6.1 万条起涨点。一条回放要跑完四个市场、约 15~20 秒（面板载入摊到整批
上），6.1 万条 = 十几天不间断。这台机是 4C4G，mysqld 常驻 1.8G，不可能专门腾出
十几天。所以做成：每晚 ``NIGHTLY_LIMIT`` 条（按涨幅降序，大的先有结论），
没轮到的在页面上显示「未评分」—— 不假装有结论。

时点 22:00：大盘复盘 17:50–18:10、股票推荐→回踩买点链 18:30、条件维护 20:00 之后，
避免两个全市场面板同时在场（4G 的机子两个就 OOM）。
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

#: 每晚跑多少条。实测 12 条 / 653 秒（max_days=400、每批 12 条共用面板），
#: 即约 54 秒/条；150 条约 2.2 小时，留足余量给 mysqld 和搜索 worker。
#: 要更快就调小 ``MAX_DAYS``（评估日抽稀），但那会改分数口径，不在作业里偷偷改。
NIGHTLY_LIMIT = 150
#: 每批共用一个面板的事件数。
BATCH = 25
SCORE_TIME = "22:00"
JOB_ID = "fork_rally_score"


def _repo_root() -> Path:
    """脚本根目录：**app 优先**（发布只铺 app/，见 fork_pick.jobs 的同名注释）。"""
    app = Path(__file__).resolve().parents[4]
    if (app / "scripts").is_dir():
        return app
    return app.parent


def _log_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or "/opt/PanWatch/data") / "logs"


def spawn_score(limit: int = NIGHTLY_LIMIT, batch: int = BATCH) -> int:
    """起一个评分子进程，返回 pid。日志写 ``data/logs/rally-score-<date>.log``。"""
    script = _repo_root() / "scripts" / "rally_score.py"
    if not script.exists():
        raise FileNotFoundError(f"评分脚本不存在：{script}")
    log_dir = _log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"rally-score-{_dt.date.today().isoformat()}.log"
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    with log_path.open("ab") as log:
        proc = subprocess.Popen(  # noqa: S603 - 固定脚本 + 整数参数
            [sys.executable, str(script), "--limit", str(int(limit)), "--batch", str(int(batch))],
            cwd=str(_repo_root()),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    logger.info("fork_rally_score 已启动 pid=%s limit=%s", proc.pid, limit)
    return proc.pid


def spawn_for_ids(ids: list[int], batch: int = 1) -> int:
    """页面上「立即评分」用：只评这几条。子进程与定时作业同一条路径。"""
    script = _repo_root() / "scripts" / "rally_score.py"
    if not script.exists():
        raise FileNotFoundError(f"评分脚本不存在：{script}")
    log_dir = _log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"rally-score-{_dt.date.today().isoformat()}.log"
    args = [sys.executable, str(script), "--batch", str(int(batch))]
    for event_id in ids:
        args += ["--id", str(int(event_id))]
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    with log_path.open("ab") as log:
        proc = subprocess.Popen(  # noqa: S603
            args, cwd=str(_repo_root()), env=env,
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
    logger.info("fork_rally 单条评分已启动 pid=%s ids=%s", proc.pid, ids)
    return proc.pid


def run_daily() -> None:
    """定时作业入口。上一轮还没跑完就跳过（同一个面板不能起两份）。"""
    try:
        from . import store

        stats = store.stats()
    except Exception as exc:  # noqa: BLE001
        logger.warning("fork_rally_score 读事件表失败，跳过：%s", exc)
        return
    if stats["total"] == 0:
        logger.info("fork_rally_score：事件表是空的，先跑 scripts/rally_scan.py")
        return
    if stats["scored"] + stats["failed"] >= stats["total"]:
        logger.info("fork_rally_score：全部已评分，什么都不做")
        return
    try:
        spawn_score()
    except Exception as exc:  # noqa: BLE001
        logger.warning("fork_rally_score 启动失败：%s", exc)


def register_jobs(scheduler: Any) -> None:
    try:
        scheduler.remove_job(JOB_ID)
    except Exception:  # noqa: BLE001
        pass
    hour, minute = (int(part) for part in SCORE_TIME.split(":"))
    scheduler.add_job(
        run_daily,
        "cron",
        day_of_week="mon-fri",
        hour=hour,
        minute=minute,
        id=JOB_ID,
        name="大涨数据评分",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=1800,
    )
    logger.info("fork_rally 定时作业已注册 每工作日 %s（每晚 %s 条）", SCORE_TIME, NIGHTLY_LIMIT)


def list_jobs(scheduler: Any) -> list[dict[str, Any]]:
    job = scheduler.get_job(JOB_ID) if scheduler else None
    if job is None:
        return []
    nxt = getattr(job, "next_run_time", None)
    return [
        {
            "id": JOB_ID,
            "name": "大涨数据评分",
            "time": SCORE_TIME,
            "next_run": nxt.isoformat(timespec="seconds") if nxt else None,
        }
    ]


__all__ = ["JOB_ID", "NIGHTLY_LIMIT", "SCORE_TIME", "list_jobs", "register_jobs", "run_daily", "spawn_score"]
