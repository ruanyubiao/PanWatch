"""把 ``box_score.py`` 各 scope 的 JSON 合并成一份：并排给新/旧两套参数。

用 ``detail`` 里的逐笔收益直接汇总（不是在汇总层面再算一遍均值），
所以分市场加总与「一次跑全市场」是同一件事。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter


def stats(values: list[float]) -> dict:
    n = len(values)
    wins = [v for v in values if v > 0]
    losses = [v for v in values if v <= 0]
    p = len(wins) / n if n else None
    w = sum(wins) / len(wins) if wins else None
    lo = -sum(losses) / len(losses) if losses else None
    if not n:
        e: float | None = None
    elif not losses:
        e = w
    elif not wins:
        e = None if lo is None else -lo
    else:
        assert w is not None and lo is not None and p is not None
        e = p * w - (1 - p) * lo
    return {
        "signals": n,
        "p_pct": round(p * 100, 2) if p is not None else None,
        "w_pct": round(w * 100, 2) if w is not None else None,
        "l_pct": round(lo * 100, 2) if lo is not None else None,
        "e_pct": round(e * 100, 2) if e is not None else None,
        "score": round(e * 1000, 1) if e is not None else None,
        "median_pct": round(sorted(values)[n // 2] * 100, 2) if n else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--names", default="")
    ap.add_argument("--days", type=int, default=0, help="评估日数（不给则用「有信号的天数」，会高估密度）")
    args = ap.parse_args()
    names: dict[str, str] = {}
    if args.names:
        names = json.load(open(args.names, encoding="utf-8"))

    pooled: dict[str, list[float]] = {"new": [], "old": []}
    per_day: dict[str, Counter] = {"new": Counter(), "old": Counter()}
    by_stock: dict[str, Counter] = {"new": Counter(), "old": Counter()}
    days: set[str] = set()
    symbols = 0
    built = 0
    spans = []
    for path in args.files:
        data = json.load(open(path, encoding="utf-8"))
        symbols += data.get("symbols", 0)
        built += data.get("built", 0)
        spans.append(f"{data['scope']} {data['start']}~{data['end']}")
        for row in data["detail"]:
            pooled[row["v"]].append(row["r"])
            per_day[row["v"]][row["d"]] += 1
            by_stock[row["v"]][row["s"]] += 1
            days.add(row["d"])

    n_days = len(days)
    out = {"days": n_days, "symbols": symbols, "built": built, "spans": spans, "variants": {}}
    for tag in ("new", "old"):
        s = stats(pooled[tag])
        s["hit_days"] = len(per_day[tag])
        denom = args.days or n_days
        s["hits_per_day"] = round(s["signals"] / denom, 3) if denom else None
        s["top_stocks"] = [
            {"symbol": sym, "name": names.get(sym, ""), "hits": cnt}
            for sym, cnt in by_stock[tag].most_common(20)
        ]
        out["variants"][tag] = s

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
