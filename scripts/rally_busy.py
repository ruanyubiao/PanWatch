"""股票推荐（pick_worker）是否正在跑 —— 供 rally_pipeline.sh 判断要不要让出内存。

为什么不用 ``pgrep -f pick_worker.py``：
  1. 检查者自己的命令行（shell 脚本、编辑器、grep）里常含这个字符串，会匹配到自己，
     实测过：``bash -c "pgrep -f 'scripts/pick_worker.py'"`` 命中 3 个 pid，其中 2 个是它自己，
     让位函数于是永久阻塞。
  2. 只用 ``[p]ython`` 的括号技巧也不够：把整段脚本作为一条命令传给远端 shell 时，
     那条 ``bash -c`` 的命令行里就含 "python ... pick_worker.py"，照样误判。

所以这里直接读 /proc/<pid>/cmdline，只看 argv[1]（脚本路径）是否以
``scripts/pick_worker.py`` 结尾 —— 这是 pick 作业真正的启动形态
（``subprocess.Popen([sys.executable, str(script), ...])``），
而 ``python -c "..."`` 的 argv[1] 是 ``-c``，不会被误认。

退出码：0 = 正在跑（让位），1 = 没在跑（可以继续），2 = 无法判断（按"没在跑"处理，但不阻塞）。
"""

from __future__ import annotations

import glob
import os
import sys

WORKER_SUFFIX = os.path.join("scripts", "pick_worker.py")


def _cmdline(pid_path: str) -> list[str] | None:
    try:
        with open(pid_path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    parts = [p.decode("utf-8", "replace") for p in raw.split(b"\0") if p]
    return parts or None


def pick_worker_pids() -> list[int]:
    """返回正在跑 pick_worker.py 的 pid 列表。"""
    out: list[int] = []
    for path in glob.glob("/proc/[0-9]*/cmdline"):
        parts = _cmdline(path)
        if not parts or len(parts) < 2:
            continue
        exe = parts[0].rsplit("/", 1)[-1]
        if not exe.startswith("python"):
            continue
        if not parts[1].endswith(WORKER_SUFFIX):
            continue
        try:
            out.append(int(path.split("/")[2]))
        except (IndexError, ValueError):
            continue
    return out


def main() -> int:
    try:
        pids = pick_worker_pids()
    except Exception as exc:  # noqa: BLE001 - 判不出来不能把流水线永久钉死
        print(f"busy check failed: {exc}", file=sys.stderr)
        return 2
    if pids:
        print(" ".join(str(p) for p in pids))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
