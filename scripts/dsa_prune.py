#!/usr/bin/env python3
"""清理 ``dsa_reports.db``：每只票只保留最近 N 份**已结束**的报告。

为什么需要它
------------
深度分析2 的报告是一整份 payload（几 KB 到几十 KB），一天跑几次，一年就是几百 MB。
但这份库的用途只是「最近几次分析长什么样」——历史详情页最多也就翻几份。所以给每只票
设一个上限就够了，不需要归档。

正常路径不需要人管：``store.finish()`` / ``store.fail()`` 落库时顺手就把该票的旧报告
清掉（同一只票跑完立刻清，不需要额外定时任务）。这个脚本是给「库已经涨大了」或
「想临时调小上限」时用的。

在跑的、排队的一律不删 —— 那两行是待办，删了任务就丢。

用法
----
    python3 scripts/dsa_prune.py --dry-run          # 看会删多少，不实际删
    python3 scripts/dsa_prune.py                    # 按默认 20 份/票清理
    python3 scripts/dsa_prune.py --keep 5            # 收紧到 5 份
    python3 scripts/dsa_prune.py --symbol 600519     # 只清一只
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.modules.market.fork_dsa import store  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清理 dsa_reports.db（每票保留最近 N 份已结束报告）")
    parser.add_argument("--keep", type=int, default=store.KEEP_PER_SYMBOL, help="每只票保留几份，默认 20")
    parser.add_argument("--symbol", default=None, help="只清这一只（不带则全库）")
    parser.add_argument("--dry-run", action="store_true", help="只统计会删多少，不实际删")
    args = parser.parse_args(argv)

    if args.keep < 1:
        print("--keep 必须 ≥ 1（填 0 等于把报告全删光）", file=sys.stderr)
        return 2

    store.init()
    with store._connect() as conn:  # noqa: SLF001 - 只读统计，用同一个连接口径
        if args.symbol:
            params = (args.symbol,)
            active_sql = "SELECT COUNT(*) FROM dsa_reports WHERE symbol = ? AND status IN ('queued','running')"
            ended_sql = "SELECT COUNT(*) FROM dsa_reports WHERE symbol = ? AND status NOT IN ('queued','running')"
            per_sql = (
                "SELECT symbol, COUNT(*) AS n FROM dsa_reports"
                " WHERE symbol = ? AND status NOT IN ('queued','running')"
                " GROUP BY symbol HAVING n > ? ORDER BY n DESC"
            )
            per_params = (args.symbol, args.keep)
        else:
            params = ()
            active_sql = "SELECT COUNT(*) FROM dsa_reports WHERE status IN ('queued','running')"
            ended_sql = "SELECT COUNT(*) FROM dsa_reports WHERE status NOT IN ('queued','running')"
            per_sql = (
                "SELECT symbol, COUNT(*) AS n FROM dsa_reports"
                " WHERE status NOT IN ('queued','running')"
                " GROUP BY symbol HAVING n > ? ORDER BY n DESC"
            )
            per_params = (args.keep,)
        total_active = conn.execute(active_sql, params).fetchone()[0]
        endable = conn.execute(ended_sql, params).fetchone()[0]
        per_symbol = conn.execute(per_sql, per_params).fetchall()
        db_mb = store._db_path().stat().st_size / 1_048_576  # noqa: SLF001

    over = sum(row["n"] - args.keep for row in per_symbol)
    print(f"库文件 {db_mb:.1f} MB｜已结束 {endable} 份｜在跑/排队 {total_active} 份（不删）")
    if per_symbol:
        top = ", ".join(f"{row['symbol']}={row['n']}" for row in per_symbol[:8])
        print(f"超出上限的 {len(per_symbol)} 只：{top}" + (" …" if len(per_symbol) > 8 else ""))
    print(f"按 keep={args.keep} 会删 {over} 份")

    if args.dry_run:
        print("（--dry-run，未实际删除）")
        return 0
    if over == 0:
        print("不需要清理")
        return 0

    deleted = store.prune(keep=args.keep, symbol=args.symbol)
    after = store._db_path().stat().st_size / 1_048_576  # noqa: SLF001
    print(f"已删 {deleted} 份，库文件 {db_mb:.1f} MB → {after:.1f} MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
