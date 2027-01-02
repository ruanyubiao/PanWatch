#!/usr/bin/env python3
"""股票推荐的执行进程（由 ``fork_pick.jobs.spawn_pick`` 起，不手工调用）。

它只负责跑 ``fork_pick.service.run`` 并把结果写进 MySQL。**不实现任何公式**：
分数、胜率、期望值全部来自 ``fork_screen.scoring``（口径的唯一出处）。

带内存看门狗：4C4G 的机器上全市场面板占几百 MB，一旦失控内核会去杀 mysqld
（最大的进程），整站一起挂 —— 2026-12-03 已经发生过一次。所以 RSS 超线就自己
写「内存超限」并退出。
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

# 手工跑时自己读一遍凭据（线上由 systemd 注入；不覆盖已有值）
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

    from src.modules.market.fork_pick import service, store

    day = _dt.date.fromisoformat(args.date)
    st = store.PickStore()
    st.ensure_schema()

    def _progress(stage: str, payload) -> None:
        _say(f"{stage}: {payload}")
        if _rss_bytes() > MAX_RSS_BYTES:
            raise MemoryError(f"RSS 超限 {_rss_bytes() / 1e6:.0f}MB")

    # 推荐与条件搜索都要几百 MB 的全市场面板，同机并跑会 OOM（2026-12-03 已发生过）。
    # 所以推荐开跑前先把搜索让出来，跑完（成功、失败、被杀）都放它自己按断点续跑。
    from src.modules.market.fork_screen import explore

    try:
        paused = explore.hold_pause("股票推荐运行中")
    except Exception as exc:  # noqa: BLE001 - 暂停失败不该挡着推荐开工
        paused = None
        _say(f"暂停条件搜索失败，继续跑推荐：{exc}")
    if paused:
        _say(f"已暂停条件搜索（会话 {paused['id']}），推荐跑完自动继续")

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
            _say(f"推荐失败：{exc}")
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
        except Exception as exc:  # noqa: BLE001 - 还有 60 秒巡检兜底
            _say(f"恢复条件搜索失败（巡检会在一分钟内兜底）：{exc}")


if __name__ == "__main__":
    sys.exit(main())
