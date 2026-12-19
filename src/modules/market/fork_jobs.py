"""fork：把重活（复盘 / 条件维护 / 推荐链 / 大涨评分）放进**独立 cgroup**。

为什么
------
原来这些作业是 panwatch 进程的 ``subprocess.Popen`` 子进程，和 uvicorn 在同一个
cgroup 里。systemd 默认 ``KillMode=control-group``：``systemctl restart panwatch``
会把整个 cgroup 一起 SIGTERM。2026-12-16、12-17 两晚 20:00 的条件维护都是在发布
重启时被无声杀掉的 —— 日志里没有任何报错、退出码也没有，只是分数两天没刷新。

做法
----
用 ``systemd-run`` 起一个 transient unit（``fork-<job>-<token>.service``），它有
独立 cgroup，重启 panwatch 不再影响它；``--collect`` 让它在退出后自动消失，不留
垃圾 unit。``--uid/--gid`` 仍是 ubuntu：作业以和原来相同的身份跑，不留下 root
属主的文件。

幂等怎么保证
------------
同一个 job 用同一个 unit 名：起之前先 ``systemctl is-active``，还在跑就跳过。
这比进程内记 pid 可靠 —— 进程内那份重启就没了（12-17 的证据就是：进程被杀了，
下一个时点也不知道上一个人在不在）。调用方仍可保留自己的 pid 记录，那只是优化。

兜底
----
``systemd-run`` 不可用、被拒（非 root 环境、沙箱、单测）时自动退回
``subprocess.Popen``，行为与改动前完全一致。``FORK_JOBS_NO_SYSTEMD=1`` 可强制走
Popen（排障用：想确认问题是不是 systemd 引起的）。
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
import pwd
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: 置 1 强制退回 Popen（测试 / 排障）
NO_SYSTEMD_ENV = "FORK_JOBS_NO_SYSTEMD"
_SYSTEMD_RUN = "/usr/bin/systemd-run"
_SYSTEMCTL = "/usr/bin/systemctl"


def _current_user() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:  # noqa: BLE001 - 取不到 uid 时退回环境变量，不影响主逻辑
        return os.environ.get("USER") or "ubuntu"


def unit_name(job_id: str, token: str) -> str:
    """unit 名：``fork-preset-daily-20261218``。

    作业 id 本身可能已经带 ``fork_`` 前缀（调度器里的 id 就是 ``fork_preset_daily``），
    先剥掉再拼，免得出现 ``fork-fork-preset-daily`` 这种名字。
    """
    core = job_id[5:] if job_id.startswith("fork_") else job_id
    return f"fork-{core.replace('_', '-')}-{token}"


def unit_active(unit: str) -> bool:
    """该 unit 是否还在跑。sudo 不可用 / 查询失败一律当「不在跑」（宁可多起一次）。"""
    try:
        res = subprocess.run(
            ["sudo", "-n", _SYSTEMCTL, "is-active", "--quiet", f"{unit}.service"],
            capture_output=True,
            timeout=10,
        )
    except Exception:  # noqa: BLE001
        return False
    return res.returncode == 0


def _main_pid(unit: str) -> int:
    """transient unit 的主进程 pid（刚起时可能还没就绪，返回 0 由调用方容错）。"""
    try:
        res = subprocess.run(
            ["sudo", "-n", _SYSTEMCTL, "show", "-p", "MainPID", "--value", f"{unit}.service"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0:
            return int((res.stdout or "0").strip() or 0)
    except Exception:  # noqa: BLE001
        pass
    return 0


def _systemd_usable() -> bool:
    return bool(shutil.which("sudo")) and Path(_SYSTEMD_RUN).exists()


def _clean_env(env_extra: Optional[dict[str, str]]) -> dict[str, str]:
    """要传给子进程的环境：当前进程 env + 额外项。

    只留能安全塞进 ``--setenv=`` 的值：含换行或含 ``=`` 的键会让 systemd-run
    解析歪（甚至会把它当成新的 --setenv 参数），这类直接丢掉。
    """
    merged = dict(os.environ)
    if env_extra:
        merged.update({k: str(v) for k, v in env_extra.items() if v is not None})
    merged.setdefault("PYTHONUNBUFFERED", "1")
    clean: dict[str, str] = {}
    for key, value in merged.items():
        if not key or "=" in key or "\n" in key:
            continue
        if "\n" in str(value):
            continue
        clean[key] = str(value)
    return clean


def _popen(
    cmd: list[str],
    *,
    log_path: Path,
    app_root: Path,
    env_extra: Optional[dict[str, str]],
) -> dict[str, Any]:
    """兜底：与改动前完全相同的 Popen 路径。"""
    env = _clean_env(env_extra)
    try:
        with log_path.open("ab") as handle:
            proc = subprocess.Popen(  # noqa: S603 - 固定脚本 + 常量参数
                cmd,
                cwd=str(app_root),
                env=env,
                stdout=handle,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=True,
            )
    except OSError as exc:
        logger.error("fork 作业启动失败 %s: %s", cmd, exc)
        return {"mode": "error", "unit": None, "pid": None}
    logger.info("fork 作业已起（Popen 兜底）pid=%s cmd=%s", proc.pid, " ".join(cmd))
    return {"mode": "popen", "unit": None, "pid": proc.pid}


def spawn(
    job_id: str,
    cmd: list[str],
    *,
    log_path: Path,
    app_root: Path,
    env_extra: Optional[dict[str, str]] = None,
    token: Optional[str] = None,
    dedupe: bool = True,
) -> dict[str, Any]:
    """起一个作业进程。

    ``token`` 决定 unit 名（默认当天日期）；``dedupe=True`` 时同名 unit 还在跑就
    跳过（返回 ``{"mode": "skipped"}``）。返回 ``{"mode", "unit", "pid"}``，
    ``mode`` 取值 ``systemd | popen | skipped | error``。
    """
    token = token or _dt.datetime.now().strftime("%Y%m%d")
    unit = unit_name(job_id, token)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    if os.environ.get(NO_SYSTEMD_ENV) or not _systemd_usable():
        return _popen(cmd, log_path=log_path, app_root=app_root, env_extra=env_extra)

    if dedupe and unit_active(unit):
        logger.info("fork 作业 %s 的 unit %s 仍在运行，本次跳过", job_id, unit)
        return {"mode": "skipped", "unit": unit, "pid": None}

    env = _clean_env(env_extra)
    user = _current_user()
    args = [
        "sudo",
        "-n",
        _SYSTEMD_RUN,
        f"--unit={unit}",
        "--collect",
        "--quiet",
        f"--description=PanWatch fork job {job_id}",
        f"--uid={user}",
        f"--gid={user}",
        f"--working-directory={app_root}",
        f"--property=StandardOutput=append:{log_path}",
        f"--property=StandardError=append:{log_path}",
    ]
    args.extend(f"--setenv={key}={value}" for key, value in env.items())
    args.append("--")
    args.extend(cmd)

    try:
        res = subprocess.run(args, capture_output=True, text=True, timeout=20)
    except Exception as exc:  # noqa: BLE001 - 超时 / sudo 不存在等都退回 Popen
        logger.warning("fork 作业 %s 的 systemd-run 抛异常（%s），退回 Popen", job_id, exc)
        return _popen(cmd, log_path=log_path, app_root=app_root, env_extra=env_extra)

    if res.returncode != 0:
        logger.warning(
            "fork 作业 %s 的 systemd-run 失败 rc=%s: %s，退回 Popen",
            job_id,
            res.returncode,
            (res.stderr or "").strip()[:300],
        )
        return _popen(cmd, log_path=log_path, app_root=app_root, env_extra=env_extra)

    pid = _main_pid(unit)
    logger.info("fork 作业 %s 已起 unit=%s pid=%s cmd=%s", job_id, unit, pid or "?", " ".join(cmd))
    return {"mode": "systemd", "unit": unit, "pid": pid or None}
