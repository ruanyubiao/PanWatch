#!/usr/bin/env python3
"""每日盘后链：先跑「股票推荐」，跑完再跑「回踩买点」（串行，不并发）。

为什么串行
----------
两者都要把全市场行情面板载进内存（几百 MB）。4C4G 上并跑会把 mysqld 挤到 swap
甚至 OOM（2026-12-03 发生过）。用户 2026-12-17 要求放在同一个定时作业里，
先推荐、后回踩买点，避免同时执行。

行为
----
* 推荐子进程非 0 退出也**继续**跑回踩买点 —— 两者互不依赖，一个失败不该让另一个
  今天没结果（失败原因各自写在自己的 run 表里）。
* 退出码：两个都成功才 0，否则 1（cron / 日志里一眼能看出来）。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _say(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def _run(script: str, day: str, window: int) -> int:
    path = HERE / script
    if not path.exists():
        _say(f"{script} 不存在：{path}")
        return 127
    _say(f"开始 {script} date={day}")
    began = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, str(path), "--date", day, "--window", str(window)],
        cwd=str(HERE.parent),
    )
    _say(f"结束 {script} rc={proc.returncode} 耗时 {round(time.perf_counter() - began, 1)}s")
    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True)
    parser.add_argument("--window", type=int, default=30)
    args = parser.parse_args()

    rc_pick = _run("pick_worker.py", args.date, args.window)
    rc_pb = _run("pullback_worker.py", args.date, args.window)
    return 0 if (rc_pick == 0 and rc_pb == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
