"""大涨事件评分 worker：取待评分的 ``rally_event``，生成条件并回放打分，回写。

为什么要有 worker 而不是在接口里同步做：一次面板载入 3~5 分钟、一批回放数分钟，
HTTP 请求扛不住；而且 4C4G 上同时只能有一个全市场面板（两个就 OOM）。

用法::

    python scripts/rally_score.py --limit 50          # 跑 50 条就退出（定时作业用）
    python scripts/rally_score.py --limit 3 --dry    # 只看不写，用于冒烟

``--batch`` 控制每批共用一个面板的事件数：批越大越省时间，也越吃内存。
默认 25（实测峰值可控）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))
import time
import traceback


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--batch", type=int, default=25)
    parser.add_argument("--window", type=int, default=30)
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--max-days", type=int, default=400)
    parser.add_argument("--dry", action="store_true", help="只打印，不回写")
    parser.add_argument("--id", type=int, action="append", default=None,
                        help="只评这几条 id（可重复）；给了就忽略 --limit")
    args = parser.parse_args(argv)

    from src.modules.market.fork_rally import service, store

    if args.id:
        rows = store.by_ids(args.id)
    else:
        rows = store.pending(args.limit, order="gain")
    if not rows:
        print("没有待评分的事件")
        return 0

    print(f"取到 {len(rows)} 条待评分事件，每条最多 {args.batch} 条一批")
    started = time.time()
    done = failed = 0
    for offset in range(0, len(rows), max(1, args.batch)):
        chunk = rows[offset: offset + args.batch]
        began = time.time()
        try:
            results = service.score_batch(
                chunk,
                window=args.window,
                years=args.years,
                max_days=args.max_days,
            )
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            for event in chunk:
                if not args.dry:
                    store.mark(int(event["id"]), status="failed", message=f"批量失败：{exc}"[:250])
                failed += 1
            continue
        for event in chunk:
            key = int(event["id"])
            result = results.get(key) or {"error": "没有结果"}
            if "error" in result or result.get("score") is None:
                message = str(result.get("error") or "样本为空")
                if not args.dry:
                    store.mark(key, status="failed", message=message[:250])
                failed += 1
                print(f"  ✗ {event['symbol']} {event['start_date']} {message}"[:160])
                continue
            if not args.dry:
                store.mark(
                    key,
                    status="done",
                    result={
                        "request": result["request"],
                        "window": result["window"],
                        "score": result.get("score"),
                        "prob": result.get("prob"),
                        "avg_win": result.get("avg_win"),
                        "avg_loss": result.get("avg_loss"),
                        "expectancy": result.get("expectancy"),
                        "samples": result.get("samples"),
                    },
                )
            done += 1
            print(
                f"  ✓ {event['symbol']} {event['start_date']} "
                f"+{event['gain_pct']}% → S={result.get('score')} "
                f"P={result.get('prob')}% N={result.get('samples')}"
            )
        print(f"[{time.time() - began:.0f}s] 本批 {len(chunk)} 条", flush=True)

    print(
        f"完成：{done} 条成功 / {failed} 条失败，总耗时 {time.time() - started:.0f}s"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
