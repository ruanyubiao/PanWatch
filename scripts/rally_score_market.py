"""大涨事件评分：单市场分片 worker（多进程并行用）。

为什么另写一个：``rally_score.py`` 每批（默认 25 条）都要把四个市场的面板
重新载入一次，载入成本被反复支付 —— 61,816 条按那条路要 38 天。这里把粒度
换成「一个市场一个进程」：

* 面板只载一次，然后跑完分给这个市场的所有事件；
* 结果按块追加写 jsonl（``data/rally_parts/<market>.jsonl``），中断可续跑；
* 落库交给 ``rally_score_merge.py``，它按块 ``executemany`` 批量更新。

口径与 ``service.score_batch`` 完全一致：同 ``build_condition``、同
``scoring.score_request``、同 ``usable_days`` 抽样、同 ``_merge`` 合并。

用法::

    python3 scripts/rally_score_market.py --market sh --limit 1000 --out /tmp/parts
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def yield_to_pick(market: str) -> None:
    """股票推荐在跑时让出内存与 CPU。

    为什么在**每个事件前**查，而不是只在市场之间查：一个市场 200 条约 90 分钟，
    推荐在 20:20 起跑时若正好撞在中间，等到下个市场才检查就等于全程没让位
    （2026-12-10 实测：推荐跑了 2.9 小时，评分同一时间满载，mysqld 被换出 768MB，
    日志里一条让位记录都没有）。

    判活交给 rally_busy.py（读 /proc/<pid>/cmdline），不用 pgrep -f：后者会把命令行里
    含这个字符串的 shell/grep 算进去，导致永久阻塞。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from rally_busy import pick_worker_pids
    except Exception:  # noqa: BLE001 - 判不了就让位功能失效，不能把评分打死
        return

    warned = False
    while True:
        try:
            pids = pick_worker_pids()
        except Exception:  # noqa: BLE001
            return
        if not pids:
            if warned:
                print(f"[{market}] 股票推荐已结束，评分继续", flush=True)
            return
        if not warned:
            print(
                f"[{market}] 股票推荐在跑（pid {','.join(str(p) for p in pids)}），"
                f"评分让出内存，等它跑完自动继续",
                flush=True,
            )
            warned = True
        time.sleep(60)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", required=True, choices=["sh", "sz", "cyb", "kcb"])
    parser.add_argument("--limit", type=int, default=200000)
    parser.add_argument("--out", default=str(ROOT / "data" / "rally_parts"))
    parser.add_argument("--window", type=int, default=30)
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--max-days", type=int, default=400)
    parser.add_argument("--chunk", type=int, default=200)
    args = parser.parse_args(argv)

    from src.modules.market.api import fork_market
    from src.modules.market.fork_infer.data import load_calendar, load_dataset, load_universe
    from src.modules.market.fork_rally import service, store
    from src.modules.market.fork_screen import scoring
    from src.modules.market.fork_screen.models import ScreenRequest

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    partfile = outdir / f"{args.market}.jsonl"
    sentinel = outdir / f"{args.market}.done"

    seen: set[int] = set()
    if partfile.exists():
        with partfile.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    seen.add(int(json.loads(line)["id"]))
                except Exception:  # noqa: BLE001
                    continue
        print(f"[{args.market}] 续跑：已有 {len(seen)} 条结果", flush=True)

    rows = store.pending(args.limit)
    rows = [row for row in rows if int(row["id"]) not in seen]
    if not rows:
        print(f"[{args.market}] 没有待评分事件", flush=True)
        sentinel.write_text(str(int(time.time())), encoding="utf-8")
        return 0
    print(f"[{args.market}] 待评 {len(rows)} 条", flush=True)

    prepared: dict[int, dict] = {}
    build_errors: list[tuple[int, str]] = []
    for row in rows:
        try:
            prepared[int(row["id"])] = service.build_condition(row, args.window)
        except Exception as exc:  # noqa: BLE001
            build_errors.append((int(row["id"]), f"生成条件失败：{exc}"))
    print(f"[{args.market}] 条件生成 {len(prepared)} 条成功 / {len(build_errors)} 条失败", flush=True)

    handle = partfile.open("a", encoding="utf-8")

    def emit(payload: dict) -> None:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    for event_id, message in build_errors:
        emit({"id": event_id, "market": args.market, "error": message[:200]})
    handle.flush()

    if not prepared:
        sentinel.write_text(str(int(time.time())), encoding="utf-8")
        return 0

    asof = max(_dt.date.fromisoformat(value["asof"]) for value in prepared.values())
    start = asof - _dt.timedelta(days=365 * max(1, args.years))

    began = time.time()
    conn = fork_market._connect()
    try:
        universe = load_universe(conn, [args.market], False)
        calendar = load_calendar(conn, start, asof)
        dataset = load_dataset(conn, universe, calendar) if universe and calendar else None
    finally:
        conn.close()

    if dataset is None:
        print(f"[{args.market}] 面板为空，写哨兵退出", flush=True)
        sentinel.write_text(str(int(time.time())), encoding="utf-8")
        return 0

    usable = scoring.usable_days(dataset)
    if not usable:
        print(f"[{args.market}] 没有可用评估日，写哨兵退出", flush=True)
        sentinel.write_text(str(int(time.time())), encoding="utf-8")
        return 0
    skip = max(1, math.ceil(len(usable) / max(1, args.max_days)))
    days = usable[::skip]
    loaded = time.time() - began
    print(
        f"[{args.market}] 面板就绪 {len(universe)} 只 × {len(days)} 个评估日"
        f"（载入 {loaded:.0f}s），开始回放",
        flush=True,
    )

    done = 0
    started = time.time()
    for event_id, value in prepared.items():
        yield_to_pick(args.market)  # 每个事件前都查：推荐在跑就让位，不让它有 90 分钟的盲区
        payload = dict(value["request"])
        payload["markets"] = [args.market]
        began_event = time.time()
        try:
            request = ScreenRequest.model_validate(payload)
            result = scoring.score_request(request, dataset, None, days)
        except Exception as exc:  # noqa: BLE001
            emit({"id": event_id, "market": args.market, "error": str(exc)[:200]})
            done += 1
            continue
        emit(
            {
                "id": event_id,
                "market": args.market,
                "request": value["request"],
                "window": value["window"],
                "part": result,
                "secs": round(time.time() - began_event, 3),
            }
        )
        done += 1
        if done % args.chunk == 0:
            handle.flush()
            elapsed = time.time() - started
            rate = done / elapsed if elapsed else 0
            left = (len(prepared) - done) / rate if rate else 0
            print(
                f"[{args.market}] {done}/{len(prepared)}  {rate:.2f} 条/秒  剩余 {left/60:.0f} 分",
                flush=True,
            )
    handle.flush()
    handle.close()
    sentinel.write_text(str(int(time.time())), encoding="utf-8")
    total = time.time() - began
    print(f"[{args.market}] 完成 {done} 条，总耗时 {total:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
