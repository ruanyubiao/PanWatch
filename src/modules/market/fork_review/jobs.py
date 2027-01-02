"""fork：把原来写在 crontab 里的两个作业搬进 PanWatch 自己的调度器。

用户 2026-12-04：crontab 和 PanWatch 是两套调度，改时间要登服务器、还得记住两边都改。
PanWatch 自己就有 APScheduler，搬进来只剩一处真源。

迁过来的两条（原 crontab，ubuntu 用户）
--------------------------------------
``10,20,30 18 * * 1-5``  ``scripts/market_review_tick.py``  大盘复盘，三次机会
``0 20 * * 1-5``         ``scripts/preset_daily.sh``       条件重打分 + 变异

为什么起子进程而不是 import 进来跑
--------------------------------
两个都是重活：复盘一次 30~90 秒、条件维护一次几小时，还要载入几百 MB 的面板。
uvicorn 是单事件循环，直接在循环里 await 会卡住所有 API；``asyncio.to_thread`` 也仍然
占着本进程内存，一旦跑满就被内核当成整站的替罪羊。子进程隔离内存、可被杀、崩了不影响
服务，和原先 cron 的执行形态一致，只是触发器从 cron 换成了 APScheduler。

为什么搬过来仍然安全
------------------
重试语义没变：复盘仍是三个时点各触发一次，脚本内部对「今天已有 / 正在跑 / 不是交易日」
直接退出；条件维护的每一步本来就在脚本里独立起进程。所以这次只换了触发器，两个脚本
一行没改，幂等与兜底都还在。

为什么还要在进程里记 pid
----------------------
18:00 那次如果跑到 18:05 还没结束，第二、三次触发会再起一个同样的脚本。脚本自己会
靠「正在跑」退出，但那要等它连上库、读到状态，不如在进程内先看一眼活没活——省掉一次
无谓的进程启动。这是纯优化，正确性不依赖它。
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: 大盘复盘的三个时点（原 crontab ``10,20,30 18 * * 1-5``）。
#: 2026-12-18 前移到 18:00 / 18:05 / 18:10：17:30 的指数补同步之后数据就齐了，
#: 把 18:30 那个时点腾给「推荐 → 回踩买点」链，两者不再撞车。第一个时点不早于
#: 18:00 —— 调模型按 token 计价、18:00 后才便宜，而正常日跑成的是第一个时点。
REVIEW_TIMES: tuple[tuple[int, int], ...] = ((18, 0), (18, 5), (18, 10))
#: 条件维护（原 crontab ``0 20 * * 1-5``）
PRESET_DAILY_TIME: tuple[int, int] = (20, 0)
#: 只在工作日跑，和原来两条 cron 的 ``1-5`` 一致
WEEKDAYS = "mon-fri"

#: 注册过的调度器，供 ``GET /api/stocks/review/jobs`` 只读查询用
_SCHEDULER: Any = None
#: job id -> pid，只用于「上一轮还没结束就别再起一个」
_PIDS: dict[str, int] = {}


def _app_root() -> Path:
    """``<app>/src/modules/market/fork_review/jobs.py`` → ``<app>``。"""
    return Path(__file__).resolve().parents[4]


def _scripts_dir() -> Path:
    """脚本目录。线上 10-publish 只铺 ``app/``，所以优先 app 下那份（和 worker 同一口径）。"""
    candidate = _app_root() / "scripts"
    if candidate.is_dir():
        return candidate
    return Path("/opt/PanWatch/scripts")


def _data_dir() -> Path:
    """复盘库/日志所在的 data 目录。服务没设 DATA_DIR 时按仓库布局推。"""
    env = os.environ.get("DATA_DIR")
    if env:
        return Path(env)
    return _app_root().parent / "data"


def _alive(pid: int) -> bool:
    """pid 还活着且不是僵尸。

    只用 ``os.kill(pid, 0)`` 会把僵尸误判成活着（进程已退出、父进程还没回收），
    那样这个作业会一直「以为自己还在跑」而永远不再触发。
    """
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
    except OSError:
        return False
    try:
        state = stat.rsplit(b")", 1)[1].split()[0]
    except IndexError:
        return False
    return state != b"Z"


def _spawn(job_id: str, cmd: list[str], log_name: str) -> None:
    """起一个后台作业，输出追加到 data 下的日志。

    作业起在**独立 cgroup**（``fork_jobs.spawn`` 走 systemd-run）：和 uvicorn 同一个
    cgroup 时，``systemctl restart panwatch`` 会把它一起 SIGTERM —— 12-16/12-17 两晚
    的条件维护就是这么被无声杀掉的。systemd 不可用时自动退回 Popen（与改前一致）。
    """
    if os.environ.get("FORK_JOBS_DISABLED"):
        logger.info("fork 定时作业已禁用（FORK_JOBS_DISABLED），跳过 %s", job_id)
        return

    previous = _PIDS.get(job_id)
    if previous and _alive(previous):
        logger.info("fork 定时作业 %s 上一轮仍在运行（pid=%s），本次跳过", job_id, previous)
        return

    log_path = _data_dir() / log_name
    # 不设 DATA_DIR 会落到 <app>/data，而真实数据在 <root>/data
    env = {"DATA_DIR": str(_data_dir())}
    try:
        from .. import fork_jobs

        res = fork_jobs.spawn(job_id, cmd, log_path=log_path, app_root=_app_root(), env_extra=env)
    except Exception as exc:  # noqa: BLE001 - 起作业失败不该让调度器崩
        logger.error("fork 定时作业 %s 启动失败: %s", job_id, exc)
        return
    if res.get("pid"):
        _PIDS[job_id] = int(res["pid"])
        logger.info("fork 定时作业 %s 已启动 pid=%s cmd=%s", job_id, res["pid"], " ".join(cmd))


def run_review_tick() -> None:
    """大盘复盘一次（幂等，脚本自己判断今天要不要生成）。"""
    script = _scripts_dir() / "market_review_tick.py"
    _spawn("fork_market_review", [sys.executable, str(script)], "market_review_cron.log")


def run_preset_daily() -> None:
    """条件维护一次：重打分 + 变异。"""
    script = _scripts_dir() / "preset_daily.sh"
    _spawn("fork_preset_daily", ["/bin/bash", str(script)], "preset_daily.log")


def register_fork_jobs(sched: Any) -> int:
    """把两个作业挂到既有 AgentScheduler 包裹的 APScheduler 上，返回注册条数。

    只做加法：不改 AgentScheduler，也不动 ``server.py`` 里任何既有作业。上游自己也用
    同样的方式挂过 ``mcp_log_retention``，所以这不是新做法。
    """
    global _SCHEDULER
    if os.environ.get("FORK_JOBS_DISABLED"):
        logger.info("fork 定时作业已禁用（FORK_JOBS_DISABLED），不注册")
        return 0

    aps = sched.scheduler
    registered = 0
    for hour, minute in REVIEW_TIMES:
        aps.add_job(
            run_review_tick,
            "cron",
            day_of_week=WEEKDAYS,
            hour=hour,
            minute=minute,
            id=f"fork_market_review_{hour:02d}{minute:02d}",
            name="大盘复盘",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
        )
        registered += 1

    hour, minute = PRESET_DAILY_TIME
    aps.add_job(
        run_preset_daily,
        "cron",
        day_of_week=WEEKDAYS,
        hour=hour,
        minute=minute,
        id="fork_preset_daily",
        name="条件维护",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=1800,
    )
    registered += 1

    _SCHEDULER = sched
    logger.info("fork 定时作业已注册 %s 条（复盘 %s / 条件维护 %02d:%02d）",
                registered, REVIEW_TIMES, hour, minute)
    # 股票推荐（2026-12-05）：统一在这里挂，``server.py`` 那两处调用点一个字都不用动。
    # 它跑在复盘与条件维护之后，拿到的是当天最新的行情 / 预测 / 复盘。
    try:
        from ..fork_pick import jobs as pick_jobs

        pick_jobs.register_jobs(aps)
        registered += 1
    except Exception as exc:  # noqa: BLE001 - 推荐作业挂不上不该拖累复盘
        logger.warning("fork 股票推荐作业注册失败：%s", exc)
    # 大涨数据评分（2026-12-07）：每晚一批，排在推荐之后（22:00），
    # 避免两个全市场面板同时在场。
    try:
        from ..fork_rally import jobs as rally_jobs

        rally_jobs.register_jobs(aps)
        registered += 1
    except Exception as exc:  # noqa: BLE001
        logger.warning("fork 大涨数据评分作业注册失败：%s", exc)
    # 条件搜索自动补位（2026-12-31）：会话停了/判 failed 之后就没人再开新的，
    # 每 30 分钟看一次、没有 running 会话就补一条（让位占位文件仍生效）。
    try:
        from ..fork_screen import explore_jobs

        explore_jobs.register_jobs(aps)
        registered += 1
    except Exception as exc:  # noqa: BLE001
        logger.warning("fork 条件搜索自动补位作业注册失败：%s", exc)
    return registered


def list_jobs() -> list[dict[str, Any]]:
    """只读：当前挂着哪些 fork 作业、下次什么时候跑。给排查用。"""
    if _SCHEDULER is None:
        return []
    try:
        jobs = _SCHEDULER.scheduler.get_jobs()
    except Exception:  # 调度器已关或未启动
        return []
    rows = []
    for job in jobs:
        if not str(job.id).startswith("fork_"):
            continue
        rows.append(
            {
                "id": job.id,
                "name": job.name,
                "next_run": job.next_run_time.isoformat() if job.next_run_time else None,
                "running_pid": _PIDS.get(job.id) if _alive(_PIDS.get(job.id, 0)) else None,
            }
        )
    return sorted(rows, key=lambda row: row["id"])
