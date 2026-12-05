"""把 ``box_ab.py`` 各 scope 的结果并排汇总成一张表。

用法::

    python scripts/box_ab_merge.py /tmp/boxab/sh-main.json /tmp/boxab/sz-main.json ...

口径：**按原始信号池汇总**（不是把各 scope 的胜率再平均）—— 直接把 detail 里的
逐笔收益拼起来重算 p / W / L / E，避免「大 scope 权重被小 scope 拉平」。
"""

from __future__ import annotations

import json
import sys
from collections import Counter

ARMS = ("base", "close", "noretest", "smallcap")
LABEL = {
    "base": "基准（含回踩，次日开盘）",
    "close": "对照1 信号日收盘入场",
    "noretest": "对照2 去掉回踩（突破即命中）",
    "smallcap": "对照3 只看 150 亿以下",
}


def stats(vals: list[float]) -> dict:
    n = len(vals)
    if not n:
        return {"n": 0, "p": None, "w": None, "l": None, "e": None, "med": None}
    wins = [v for v in vals if v > 0]
    losses = [v for v in vals if v <= 0]
    p = len(wins) / n
    w = sum(wins) / len(wins) if wins else 0.0
    lo = (-sum(losses) / len(losses)) if losses else 0.0
    e = p * w - (1 - p) * lo
    return {
        "n": n,
        "p": p * 100,
        "w": w * 100,
        "l": lo * 100,
        "e": e * 100,
        "med": sorted(vals)[n // 2] * 100,
    }


def main() -> int:
    paths = sys.argv[1:]
    if not paths:
        print("用法: box_ab_merge.py <scope.json> ...")
        return 2

    pooled: dict[str, list[float]] = {arm: [] for arm in ARMS}
    days: dict[str, Counter] = {arm: Counter() for arm in ARMS}
    by_stock: dict[str, Counter] = {arm: Counter() for arm in ARMS}
    eval_days = 0
    symbols = 0
    scopes = []

    for path in paths:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        scopes.append(data["scope"])
        eval_days = max(eval_days, int(data.get("eval_days") or 0))
        symbols += int(data.get("symbols") or 0)
        for row in data.get("detail") or []:
            arm = row["v"]
            if arm not in pooled:
                continue
            pooled[arm].append(float(row["r"]))
            days[arm][row["d"]] += 1
            by_stock[arm][row["s"]] += 1

    print(f"scope: {' + '.join(scopes)}  股票 {symbols} 只  评估 {eval_days} 个交易日")
    print()
    header = f"{'对照':26s} {'信号':>7s} {'只/日':>7s} {'有信号天':>9s} {'胜率p':>8s} {'均盈W':>8s} {'均亏L':>8s} {'期望E':>8s} {'分数S':>8s} {'中位':>8s}"
    print(header)
    print("-" * len(header))
    for arm in ARMS:
        s = stats(pooled[arm])
        if not s["n"]:
            print(f"{LABEL[arm]:26s} {'0':>7s}")
            continue
        per_day = s["n"] / max(1, eval_days)
        print(
            f"{LABEL[arm]:26s} {s['n']:7d} {per_day:7.3f} {len(days[arm]):9d} "
            f"{s['p']:7.1f}% {s['w']:7.2f}% {s['l']:7.2f}% {s['e']:7.2f}% "
            f"{s['e'] * 10:8.1f} {s['med']:7.2f}%"
        )

    print()
    print("信号最集中的个股（各臂前 8）")
    for arm in ARMS:
        if not by_stock[arm]:
            continue
        top = "、".join(f"{sym}×{cnt}" for sym, cnt in by_stock[arm].most_common(8))
        print(f"  {LABEL[arm]:26s} {top}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
