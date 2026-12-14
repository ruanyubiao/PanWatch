"""条件打分的后台任务（前端「打分」按钮背后的执行体）。

为什么不是同步接口
------------------
一条条件的全历史打分实测约 6 分钟（面板载入另算几分钟），同步 HTTP 一定超时。
所以接口只负责「排一个任务」并立刻返回，页面轮询状态。

三条硬规则（用户 2026-11-30）
----------------------------
1. **同一条条件不重复计算**：已经有一条在算，再点直接返回 ``running`` 和一句
   「正在计算中」，不会开第二个进程。
2. **全局同时只跑一个**：云端 4C4G，面板载入就要几百 MB，两个并发就是 OOM。
   有别的条件在算时返回 ``busy``，并说明在算哪一条。
3. **状态落盘**：``DATA_DIR/preset_score_jobs.json``。服务重启、页面刷新都还能看到
   「正在算 / 算完了」，不会因为刷新就以为任务丢了。

打分本身仍然是 ``scripts/score_presets.py``（口径的唯一实现在 ``scoring.py``），
这里只是「怎么安全地把它跑起来」，不复制任何公式。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

#: 状态文件的键
STATE_FILE = "preset_score_jobs.json"
#: 单条任务最长存活时间：超过就判超时（防止进程卡死把队列永久占住）
JOB_TIMEOUT_SEC = 60 * 60

_LOCK = threading.Lock()

#: 本进程起的子进程（pid → Popen）。只为两件事：**回收僵尸**、判断是否真的退出。
#: 不回收的话子进程会变成 <defunct>，``os.kill(pid, 0)`` 仍然成功，任务会一直显示
#: 「计算中」直到 1 小时超时（2026-11-30 云端实测踩到）。
_CHILDREN: dict[int, subprocess.Popen] = {}


def _data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or "/opt/PanWatch/data")


def _state_path() -> Path:
    return _data_dir() / STATE_FILE


def _repo_root() -> Path:
    """``app/src/modules/market/fork_screen/score_jobs.py`` → 仓库根（``scripts/`` 在它下面）。"""
    return Path(__file__).resolve().parents[4].parent


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _read_state() -> dict[str, Any]:
    path = _state_path()
    if not path.exists():
        return {"jobs": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"jobs": {}}
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), dict):
        return {"jobs": {}}
    return payload


def _write_state(state: dict[str, Any]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _is_zombie(pid: int) -> bool:
    """/proc/<pid>/stat 的第 3 个字段是状态，``Z`` = 已退出但没被回收。"""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    try:
        return raw.rsplit(")", 1)[1].split()[0] == "Z"
    except (IndexError, ValueError):
        return False


def _reap(pid: int) -> None:
    """回收本进程的子进程（不是自己的子进程会抛 ChildProcessError，忽略即可）。"""
    child = _CHILDREN.get(pid)
    if child is not None:
        try:
            child.poll()
        except Exception:  # pragma: no cover - 回收失败不该影响状态查询
            pass
    try:
        os.waitpid(pid, os.WNOHANG)
    except (ChildProcessError, OSError):
        pass


def _pid_alive(pid: Any) -> bool:
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    try:
        os.kill(value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # 僵尸进程也能通过 kill(0)：必须看 /proc 才能判「其实已经跑完了」
    return not _is_zombie(value)


def _sweep(state: dict[str, Any]) -> dict[str, Any]:
    """把「标着 running 但进程已经没了」的任务收尾（进程被杀、OOM 都走这里）。

    收尾时先看库里 ``score_at`` 有没有变：变了说明分已经写进去了，判 ``done``；
    没变才是真的失败。这样前端不会在算完之后还一直转圈。
    """
    jobs = state.setdefault("jobs", {})
    changed = False
    for name, job in list(jobs.items()):
        if job.get("state") != "running":
            continue
        if job.get("pid"):
            _reap(int(job["pid"]))
        started = job.get("started_ts") or 0
        expired = started and (time.time() - float(started)) > JOB_TIMEOUT_SEC
        if not expired and _pid_alive(job.get("pid")):
            continue
        after = _score_at_of(name)
        if after and after != job.get("score_at_before"):
            job["state"] = "done"
            job["message"] = "算完了"
            job["score_at"] = after
        else:
            job["state"] = "failed"
            job["message"] = (
                "计算超时（超过 1 小时）" if expired else "计算中断（进程已退出，看日志）"
            )
        job["finished_at"] = _now()
        changed = True
    if changed:
        _write_state(state)
    return state


def _score_at_of(name: str) -> str | None:
    """当前库里这条条件的评分时间（给「算完了没」做前后对比）。"""
    try:
        from . import presets as preset_api

        return preset_api.load(name).get("score_at")
    except Exception:
        return None


def _log_path(name: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)[:60]
    folder = _data_dir() / "preset_score_logs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{safe}.log"


def _spawn(name: str) -> int:
    """起一个打分进程（独立进程组，服务重启不会连带杀掉）。返回 pid。

    2026-12-14：算分改走常驻评分服务（``scripts/score_via_service.py`` 把条件
    交给 127.0.0.1:8011 算，自己不再载面板）。服务探测不通时退回原来的
    ``score_presets.py``（本进程载面板）——不能因为评分服务挂了，按钮就点不动。
    """
    script = _repo_root() / "scripts" / "score_via_service.py"
    argv = [sys.executable, str(script), "--names", name, "--write"]
    try:
        from . import score_client

        if not script.exists() or not score_client.health():
            script = _repo_root() / "scripts" / "score_presets.py"
            argv = [sys.executable, str(script), "--names", name, "--write", "--baseline", "skip"]
    except Exception:  # noqa: BLE001 - 探测失败也退回老路径
        script = _repo_root() / "scripts" / "score_presets.py"
        argv = [sys.executable, str(script), "--names", name, "--write", "--baseline", "skip"]
    if not script.exists():
        raise FileNotFoundError(f"打分脚本不存在：{script}")
    log = _log_path(name).open("ab")
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    proc = subprocess.Popen(  # noqa: S603 - 固定脚本＋白名单参数，没有用户输入拼进命令行
        argv,
        cwd=str(_repo_root()),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    log.close()
    _CHILDREN[proc.pid] = proc
    return proc.pid


def start(name: str) -> dict[str, Any]:
    """排一个打分任务。返回 ``{state, message}``，state ∈ started / running / busy。"""
    with _LOCK:
        state = _sweep(_read_state())
        jobs = state.setdefault("jobs", {})
        current = jobs.get(name)
        if current and current.get("state") == "running" and _pid_alive(current.get("pid")):
            return {
                "state": "running",
                "name": name,
                "message": "这条条件正在计算中，请稍候（算完会自动刷新，不用重复点）",
                "started_at": current.get("started_at"),
            }
        busy = next(
            (key for key, job in jobs.items()
             if job.get("state") == "running" and _pid_alive(job.get("pid"))),
            None,
        )
        if busy:
            return {
                "state": "busy",
                "name": busy,
                "message": f"已有一条条件在计算（{busy}），同时只跑一条；等它算完再点",
            }
        try:
            pid = _spawn(name)
        except Exception as exc:  # 起不来就说清楚，不要假装排上了
            jobs[name] = {"state": "failed", "message": f"启动失败：{exc}", "finished_at": _now()}
            _write_state(state)
            return {"state": "failed", "name": name, "message": f"启动失败：{exc}"}
        jobs[name] = {
            "state": "running",
            "pid": pid,
            "started_at": _now(),
            "started_ts": time.time(),
            "score_at_before": _score_at_of(name),
            "message": "正在计算（全历史约 6 分钟）",
            "log": str(_log_path(name)),
        }
        _write_state(state)
        return {
            "state": "started",
            "name": name,
            "message": "已开始计算，大约 6 分钟；算完列表会自动刷新",
            "started_at": jobs[name]["started_at"],
        }


def finish(name: str, *, ok: bool, message: str = "") -> None:
    """把任务标成完成 / 失败（由轮询方在发现进程退出后调用，也可由任务自己调）。"""
    with _LOCK:
        state = _read_state()
        job = state.setdefault("jobs", {}).get(name)
        if not job:
            return
        job["state"] = "done" if ok else "failed"
        job["message"] = message or ("算完了" if ok else "计算失败，看日志")
        job["finished_at"] = _now()
        _write_state(state)


def status(name: str | None = None) -> dict[str, Any]:
    """任务状态。传名字给单条，不传给全部（页面轮询用）。"""
    with _LOCK:
        state = _sweep(_read_state())
        jobs = state.get("jobs") or {}
        if name:
            job = jobs.get(name) or {"state": "idle", "message": ""}
            return dict(job, name=name)
        return {"jobs": {key: dict(value, name=key) for key, value in jobs.items()}}
