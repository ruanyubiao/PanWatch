"""把各市场分片的评分结果合并落库（批量 executemany）。

配套 ``rally_score_market.py``：那个脚本按市场把结果写
``data/rally_parts/<market>.jsonl``，这个脚本读全部 jsonl，按事件合并四市场
聚合量（复用 ``service._merge``，口径与 ``score_batch`` 一致），再批量更新
``rally_event`` 的 cond_* 列。

只有「四个市场都有着落」（有结果行，或该市场已写 ``.done`` 哨兵）的事件才会
被写库 —— 避免把只跑了一半的事件标成 done。

用法::

    python3 scripts/rally_score_merge.py --out /tmp/parts --batch 500
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MARKETS = ("sh", "sz", "cyb", "kcb")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "data" / "rally_parts"))
    parser.add_argument("--batch", type=int, default=500)
    parser.add_argument("--dry", action="store_true")
    args = parser.parse_args(argv)

    from src.modules.market.fork_rally import service, store

    outdir = Path(args.out)
    lines: dict[int, dict] = {}
    finished = {market: (outdir / f"{market}.done").exists() for market in MARKETS}
    for market in MARKETS:
        path = outdir / f"{market}.jsonl"
        if not path.exists():
            continue
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                    lines.setdefault(int(row["id"]), {})[row.get("market") or ""] = row
                except Exception:  # noqa: BLE001
                    continue

    ready: list[tuple[int, dict]] = []
    skipped = 0
    for event_id, by_market in lines.items():
        covered = {market for market in MARKETS if market in by_market or finished[market]}
        if len(covered) < len(MARKETS):
            skipped += 1
            continue
        errors = [row["error"] for row in by_market.values() if row.get("error")]
        parts = [row["part"] for row in by_market.values() if row.get("part")]
        if errors and not parts:
            ready.append((event_id, {"status": "failed", "message": errors[0][:250]}))
            continue
        if not parts:
            ready.append((event_id, {"status": "failed", "message": "回放没有产出"}))
            continue
        merged = service._merge(parts)
        request = next(
            (row["request"] for row in by_market.values() if row.get("request")),
            None,
        )
        window = next(
            (row.get("window") for row in by_market.values() if row.get("window")),
            30,
        )
        if request is None:
            ready.append((event_id, {"status": "failed", "message": "条件 JSON 缺失"}))
            continue
        if merged.get("score") is None:
            ready.append(
                (
                    event_id,
                    {
                        "status": "failed",
                        "message": f"样本为空（四市场命中 {merged.get('signals') or 0} 个）",
                    },
                )
            )
            continue
        ready.append(
            (
                event_id,
                {
                    "status": "done",
                    "result": {"request": request, "window": window, **merged},
                },
            )
        )

    print(f"可落库 {len(ready)} 条；未齐（等其它市场）{skipped} 条", flush=True)
    if args.dry or not ready:
        return 0

    updates = []
    for event_id, payload in ready:
        if payload["status"] == "done":
            result = payload["result"]
            updates.append(
                (
                    "done",
                    "",
                    json.dumps(result["request"], ensure_ascii=False),
                    result.get("score"),
                    result.get("prob"),
                    result.get("avg_win"),
                    result.get("avg_loss"),
                    result.get("expectancy"),
                    result.get("samples"),
                    result.get("window"),
                    int(event_id),
                )
            )
        else:
            updates.append(
                (
                    "failed",
                    (payload.get("message") or "")[:255],
                    None, None, None, None, None, None, None, None,
                    int(event_id),
                )
            )

    sql = (
        f"UPDATE `{store.TABLE}` SET cond_status=%s, cond_msg=%s, cond_json=%s, "
        "cond_score=%s, cond_prob=%s, cond_avg_win=%s, cond_avg_loss=%s, "
        "cond_expect=%s, cond_samples=%s, window_days=%s, scored_at=NOW() WHERE id=%s"
    )
    conn = store._connect()
    written = 0
    try:
        with conn.cursor() as cursor:
            for offset in range(0, len(updates), max(1, args.batch)):
                chunk = updates[offset: offset + args.batch]
                cursor.executemany(sql, chunk)
                conn.commit()
                written += len(chunk)
                print(f"写库 {written}/{len(updates)}", flush=True)
    finally:
        conn.close()
    print(f"完成：写库 {written} 条", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
