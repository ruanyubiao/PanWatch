#!/usr/bin/env python3
"""18:10 大盘复盘 tick：交易日 18 点后生成一份，失败靠 cron 每 10 分钟重试。

为什么用 cron 重试而不是脚本里 sleep
------------------------------------
用户口径：18:10 起最多重试到 18:30。cron 写 ``10,20,30 18 * * 1-5`` 就是
3 次机会、零驻留进程；脚本自己只需要**幂等**：今天已经有 done 就退出，正在跑也退出，
不是交易日直接退出（长假不算失败）。这样重试不会重复烧 token，也不会在节假日刷失败记录。

为什么放在 18 点后
------------------
调模型这一步按 token 计价，18:00 之后单价更低，所以不跟着 17:00 的同步立刻跑。
复盘只读 ``index_daily`` 与 ``stock_daily``，而 17:00 那次统一同步在前 25 秒内就把当日
两张表落库（实测 2026-12-03：17:00:02 起、17:00:04 指数 54 行、17:00:25 个股 5584 行），
后面十几分钟跑的是均线/技术指标/预测，不影响复盘。等到 18:10 既不缺数据，又落在便宜时段。
万一当日数据没落库，``data.build()`` 会抛 ``ReviewDataUnavailable``，本轮记 failed，
下一次 tick 自动重试 —— 不会拿昨天的数字生成今天的复盘。

为什么先查日历再生成
--------------------
``trade_calendar`` 里出现过的日期才是真实开过市的日子。长假用「工作日近似」会在任何时点
凭空生成一份「今天没开市」的复盘，这种记录比没有更糟。

用法：
    market_review_tick.py            # 18:10/18:20/18:30 cron 用（幂等）
    market_review_tick.py --force    # 忽略「今天已有」，强制新增一份
    market_review_tick.py --date 2026-11-27
    market_review_tick.py --backfill 60   # 回补数字骨架（不调模型）
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

ROOT = "/opt/PanWatch"


def _setup_path() -> None:
    # 线上是 /opt/PanWatch/app/src（10-publish 会清 app/ 再铺），本地是 /opt/PanWatch/src。
    for base in (ROOT, os.path.join(ROOT, "app")):
        if os.path.isdir(os.path.join(base, "src")) and base not in sys.path:
            sys.path.insert(0, base)


def _load_env() -> None:
    """手工运行 / cron 运行都不会继承 systemd 的环境，这里补上（不覆盖已有值）。"""
    # DATA_DIR：不设就会落到 <app>/data（paths.py 按包位置推算），而真实数据在 ROOT/data
    if not os.environ.get("DATA_DIR") and os.path.isdir(os.path.join(ROOT, "data")):
        os.environ["DATA_DIR"] = os.path.join(ROOT, "data")
    path = "/opt/stock/.env"
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="大盘复盘 tick")
    parser.add_argument("--date", help="YYYY-MM-DD，默认今天")
    parser.add_argument("--force", action="store_true", help="今天已有也再生成一份")
    parser.add_argument("--backfill", type=int, default=0, help="回补最近 N 个交易日的数字骨架")
    parser.add_argument("--model-id", type=int, default=None, help="指定 AI 模型 id（默认库里的默认模型）")
    args = parser.parse_args(argv)

    _setup_path()
    _load_env()

    from src.modules.market.fork_review import data as review_data
    from src.modules.market.fork_review import service, store

    if args.backfill:
        result = service.backfill(args.backfill)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not result["failed"] else 1

    day = dt.date.fromisoformat(args.date) if args.date else dt.date.today()

    if not review_data.is_trading_day(day):
        print(f"[skip] {day} 不是交易日（trade_calendar 无记录）")
        return 0

    store.init()
    if not args.force:
        if store.running():
            print(f"[skip] {day} 有一份正在生成")
            return 0
        if store.has_done(day.isoformat()):
            print(f"[skip] {day} 已有复盘")
            return 0

    result = service.run_sync(day, model_id=args.model_id)
    row = store.get(int(result["id"])) or {}
    payload = row.get("payload") or {}
    sentiment = (payload.get("structured") or {}).get("sentiment") or {}
    print(
        json.dumps(
            {
                "id": result["id"],
                "trade_date": result["trade_date"],
                "status": result["status"],
                "sentiment": sentiment.get("score"),
                "model": row.get("model_used"),
                "ai_error": payload.get("ai_error"),
                "numbers_dropped": payload.get("numbers_dropped") or {},
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
