#!/usr/bin/env python3
"""每日盘后链：按「股票推荐 → 回踩买点 → 失败条件打分 → 回避股票」顺序串行执行。

为什么串行
----------
推荐、回踩买点、失败条件打分都要把全市场行情面板载进内存（几百 MB）。4C4G 上并跑会
把 mysqld 挤到 swap 甚至 OOM（2026-12-03 发生过）。用户 2026-12-17 要求放在同一个
定时作业里，先推荐、后回踩买点，避免同时执行。2026-12-31 又加了「回避股票」，同样
放在这条链里、排在最后（它只要跑条件选股，不载面板，但顺序固定下来更省心）。

2026-12-31 用户要求：失败条件的打分（``score_avoid_conditions.py``）也并进这条链，
每天重打一次。位置卡在「回避股票」**前面** —— 当天回避清单用的是当天打出来的目录，
不用隔夜的。打分失败不写库（脚本自己对「过门槛 0 条」也拒绝写），回避股票继续用上
一次的目录跑，不会出现目录被清空、当天清单直接报错的情况。

行为
----
* 任一步子进程非 0 退出也**继续**跑后面的步骤 —— 四者互不依赖，一个失败不该让
  另外几个今天没结果（失败原因各自写在自己的 run 表 / 日志里）。
* 退出码：四个都成功才 0，否则 1（cron / 日志里一眼能看出来）。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _say(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def _run(script: str, day: str, window: int, extra: tuple[str, ...] = ()) -> int:
    path = HERE / script
    if not path.exists():
        _say(f"{script} 不存在：{path}")
        return 127
    _say(f"开始 {script} date={day} {' '.join(extra)}".rstrip())
    began = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, str(path), "--date", day, "--window", str(window), *extra],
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
    # 失败条件重打分：每天重算一遍并整表替换 stock_avoid_condition（--write）
    rc_score = _run("score_avoid_conditions.py", args.date, args.window, ("--write",))
    rc_avoid = _run("avoid_worker.py", args.date, args.window)
    return 0 if (rc_pick == 0 and rc_pb == 0 and rc_score == 0 and rc_avoid == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
