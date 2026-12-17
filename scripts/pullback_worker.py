#!/usr/bin/env python3
"""回踩买点的执行进程（由 ``fork_pullback.jobs.spawn_pullback`` 起，不手工调用）。

与 ``pick_worker.py`` 同一套骨架：自己读凭据、内存看门狗、让位条件搜索。
它只负责跑 ``fork_pullback.service.run`` 并把清单写进库。**不实现任何公式**：
评分、胜率、期望值全部来自 ``fork_screen.scoring``（口径的唯一出处）。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys
import time
import traceback
from pathlib import Path

APP = "/opt/PanWatch/app"
if os.path.isdir(APP) and APP not in sys.path:
    sys.path.insert(0, APP)

for _env_file in ("/opt/stock/.env", "/opt/PanWatch/.env"):
    if os.path.exists(_env_file):
        for _line in open(_env_file, encoding="utf-8"):
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _key, _value = _line.split("=", 1)
                os.environ.setdefault(_key.strip(), _value.strip().strip('"').strip("'"))

MAX_RSS_BYTES = 1500 * 1024 * 1024


def _rss_bytes() -> int:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _say(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True, help="哪一天的盘后（YYYY-MM-DD）")
    parser.add_argument("--window", type=int, default=30)
    args = parser.parse_args()

    from src.modules.market.fork_pullback import service, store

    day = _dt.date.fromisoformat(args.date)
    st = store.PullbackStore()
    st.ensure_schema()

    def _progress(stage: str, payload) -> None:
        _say(f"{stage}: {payload}")
        if _rss_bytes() > MAX_RSS_BYTES:
            raise MemoryError(f"RSS 超限 {_rss_bytes() / 1e6:.0f}MB")

    from src.modules.market.fork_screen import explore

    try:
        paused = explore.hold_pause("回踩买点运行中")
    except Exception as exc:  # noqa: BLE001
        paused = None
        _say(f"暂停条件搜索失败，继续跑回踩买点：{exc}")
    if paused:
        _say(f"已暂停条件搜索（会话 {paused['id']}），跑完自动继续")

    try:
        try:
            summary = service.run(day, window=int(args.window), progress=_progress)
        except MemoryError as exc:
            _say(f"内存超限，主动退出：{exc}")
            row = st.run_of(day)
            if row:
                st.finish_run(int(row["id"]), store.RUN_FAILED, message="内存超限，已中止（不影响服务）")
            return 1
        except Exception as exc:  # noqa: BLE001
            _say(f"回踩买点失败：{exc}")
            traceback.print_exc()
            row = st.run_of(day)
            if row and row.get("status") == store.RUN_RUNNING:
                st.finish_run(int(row["id"]), store.RUN_FAILED, message=str(exc)[:480])
            return 1
        _say(f"完成：{summary}")
        return 0
    finally:
        try:
            explore.release_hold()
            _say("条件搜索已恢复")
        except Exception as exc:  # noqa: BLE001
            _say(f"恢复条件搜索失败（巡检会在一分钟内兜底）：{exc}")


if __name__ == "__main__":
    sys.exit(main())
