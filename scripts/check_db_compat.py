#!/usr/bin/env python3
"""校验两个仓库里的 sqlite_compat.py 字节一致。

为什么必须有这个脚本
--------------------
兼容层同时被两套系统使用：
  * A 股数据管道   /opt/stock/lib/sqlite_compat.py
  * PanWatch      /opt/PanWatch/app/src/platform/persistence/sqlite_compat.py

它们是两个独立 git 仓库、独立 venv、独立部署流程，没法互相 import。
一旦一份改了另一份没跟，症状是「管道那边对、PanWatch 这边错」或者反过来，
而且两边代码看起来都正常——这种分叉最难查。所以用 md5 钉住。

用法：
    python scripts/check_db_compat.py                 # 校验
    python scripts/check_db_compat.py --sync          # 以 PanWatch 侧为基准同步到管道
环境变量：
    STOCK_PIPE_DIR  管道仓库根（默认 /opt/stock）
"""
from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import shutil
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
PANWATCH_COPY = REPO / "src" / "platform" / "persistence" / "sqlite_compat.py"
PIPE_ROOT = pathlib.Path(os.environ.get("STOCK_PIPE_DIR") or "/opt/stock")
PIPE_COPY = PIPE_ROOT / "lib" / "sqlite_compat.py"


def md5(path: pathlib.Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sync", action="store_true", help="以 PanWatch 侧为基准覆盖管道侧")
    args = ap.parse_args(argv)

    if not PANWATCH_COPY.exists():
        print(f"!! 找不到 {PANWATCH_COPY}", file=sys.stderr)
        return 2
    if not PIPE_COPY.exists():
        print(f".. 管道侧尚未布置（{PIPE_COPY}），跳过", file=sys.stderr)
        return 0

    a, b = md5(PANWATCH_COPY), md5(PIPE_COPY)
    if a == b:
        print(f"OK  两份一致  {a}  ({PANWATCH_COPY.stat().st_size} bytes)")
        return 0

    if args.sync:
        shutil.copyfile(PANWATCH_COPY, PIPE_COPY)
        print(f"SYNCED  {b} -> {md5(PIPE_COPY)}  ({PIPE_COPY})")
        return 0

    print("!! 两份 sqlite_compat.py 不一致", file=sys.stderr)
    print(f"   PanWatch {a}  {PANWATCH_COPY}", file=sys.stderr)
    print(f"   管道     {b}  {PIPE_COPY}", file=sys.stderr)
    print("   修法：diff 两份后手工合并，或 python scripts/check_db_compat.py --sync", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
