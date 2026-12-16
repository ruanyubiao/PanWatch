#!/usr/bin/env python3
"""历史曲线对照的回放进程（由 ``fork_analog.service`` 起，不手工调用）。

它只做三件事：把行情面板载进来 → 用 ``fork_screen.scoring`` 回放一次 → 把结果
写回 ``analog_runs.db``。**不实现任何公式**：分数、胜率、期望值全部来自
``scoring.score_request``（口径的唯一出处），这里改口径就等于制造第二份真相。

带内存看门狗：4C4G 的机器上，全市场面板占几百 MB，一旦失控内核会去杀 mysqld
（最大的进程），整站一起挂 —— 2026-12-03 已经发生过一次。所以 RSS 超线就自己
写「内存超限」并退出，绝不把决定权交给 OOM killer。

停止语义：用户按「停止」只是把 ``stop_requested`` 置 1。回放本身是一次整段
调用、不能中途打断，所以这个进程会在**当前这一轮跑完后**退出，并把状态写成
stopped（结果不落分）。页面上的文案要说清这一点，不要让人以为点了就立刻停。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import math
import os
import sys
import time
import traceback
from pathlib import Path

APP = "/opt/PanWatch/app"
if os.path.isdir(APP) and APP not in sys.path:
    sys.path.insert(0, APP)

# 手工跑时自己读一遍只读行情库凭据（线上由 systemd 注入；不覆盖已有值）
_ENV_FILE = "/opt/stock/.env"
if os.path.exists(_ENV_FILE):
    for _line in open(_ENV_FILE, encoding="utf-8"):
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _key, _value = _line.split("=", 1)
            os.environ.setdefault(_key.strip(), _value.strip().strip('"').strip("'"))

#: 内存上限（RSS）。超过就自己退出：宁可这次失败，也不要 OOM 去杀 mysqld。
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
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--max-days", type=int, default=600)
    args = parser.parse_args()

    from src.modules.market.api import fork_market  # noqa: E402
    from src.modules.market.fork_analog import store  # noqa: E402
    from src.modules.market.fork_infer.data import (  # noqa: E402
        load_calendar,
        load_dataset,
        load_universe,
    )
    from src.modules.market.fork_screen import scoring  # noqa: E402
    from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402

    run_id = int(args.run_id)
    row = store.get(run_id)
    if row is None:
        _say(f"没有 id={run_id} 的对照记录")
        return 2
    if row["status"] == store.STATUS_STOPPED:
        _say("已经停止，不跑了")
        return 0

    try:
        request = ScreenRequest.model_validate(row["request"])
    except Exception as exc:  # noqa: BLE001
        store.finish(run_id, status=store.STATUS_FAILED, message=f"条件结构不合法：{exc}")
        _say(f"条件结构不合法：{exc}")
        return 2

    asof = _dt.date.fromisoformat(row["asof"]) if row.get("asof") else None
    conn = fork_market._connect()
    try:
        if asof is None:
            from src.modules.market.fork_screen.repository import latest_trade_date

            asof = latest_trade_date()
        if asof is None:
            raise RuntimeError("行情库里没有数据")
        start = asof - _dt.timedelta(days=365 * max(1, args.years))
        markets = sorted(set(request.markets))
        universe = load_universe(conn, markets, bool(request.include_st))
        calendar = load_calendar(conn, start, asof)
        _say(f"面板 {len(universe)} 只 × {len(calendar)} 交易日，开始载入…")
        began = time.time()
        dataset = load_dataset(conn, universe, calendar)
        _say(f"面板载入完成 {time.time() - began:.1f}s，RSS {_rss_bytes() / 1e6:.0f}MB")
    except Exception as exc:  # noqa: BLE001
        store.finish(run_id, status=store.STATUS_FAILED, message=f"载入行情面板失败：{exc}")
        _say(f"载入失败：{exc}")
        traceback.print_exc()
        return 1
    finally:
        conn.close()

    if _rss_bytes() > MAX_RSS_BYTES:
        store.finish(run_id, status=store.STATUS_FAILED, message="内存超限，已中止（不影响服务）")
        _say("RSS 超限，主动退出")
        return 1

    if store.stopping(run_id):
        store.finish(run_id, status=store.STATUS_STOPPED, message="已停止（还没开始回放）")
        _say("用户已停止，退出")
        return 0

    usable = scoring.usable_days(dataset)
    # 评估日上限：抽稀而不是截断区间 —— 截断会让结论只反映最近几个月
    skip = max(1, math.ceil(len(usable) / max(1, args.max_days)))
    days = usable[::skip]
    store.mark_running(run_id, pid=os.getpid(), trade_days=len(calendar), skip=skip,
                       start_date=(start.isoformat()), end_date=asof.isoformat())
    _say(f"评估 {len(days)} 天（可用 {len(usable)}，每 {skip} 天取 1 天）")

    began = time.time()
    try:
        result = scoring.score_request(request, dataset, None, days)
    except Exception as exc:  # noqa: BLE001
        store.finish(run_id, status=store.STATUS_FAILED, message=f"回放失败：{exc}")
        _say(f"回放失败：{exc}")
        traceback.print_exc()
        return 1
    _say(f"回放完成 {time.time() - began:.1f}s，RSS {_rss_bytes() / 1e6:.0f}MB")
    _say(
        "结果：分数 {score} 胜率 {p} 均盈 {w} 均亏 {l} 期望 {e} 信号 {n}".format(
            score=result.get("score"),
            p=result.get("win_rate"),
            w=result.get("avg_win"),
            l=result.get("avg_loss"),
            e=result.get("expectancy"),
            n=result.get("signals"),
        )
    )

    # 相似 K 线（用户 2026-12-16 第 2 条）：近 10 个交易日价格/量/换手的形状相似
    # 的窗口。用已经在内存里的面板，不重新查库；失败只是这一段空着，不影响分数。
    try:
        from src.modules.market.fork_analog import similar  # noqa: E402

        asof_index = dataset.cal_index.get(asof)
        if asof_index is not None:
            began = time.time()
            items = similar.find_similar(
                dataset, row["symbol"], asof_index, include_st=bool(request.include_st)
            )
            result["similar"] = items
            result["similar_curve"] = similar.target_curve(dataset, row["symbol"], asof_index)
            _say(f"相似K线 {len(items)} 条，用时 {time.time() - began:.1f}s")
        else:
            result["similar"] = []
    except Exception as exc:  # noqa: BLE001
        result["similar"] = []
        _say(f"相似K线失败（不影响分数）：{exc}")

    if store.stopping(run_id):
        store.finish(run_id, status=store.STATUS_STOPPED,
                     message="已停止（回放已跑完，结果未保存）")
        _say("用户已停止，结果丢弃")
        return 0

    store.finish(run_id, status=store.STATUS_DONE, message="算完了", result=result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
