#!/usr/bin/env python
"""箱体（box）与小盘高胜率条件的交集：按市值档出分数。

为什么要自己做这个循环
----------------------
``score_request`` 一次只回放一条规则，每条都要为每个「股-日」重建一次 ``StockSeries``。
而要回答的是「box ∩ 高胜率因子」的若干个组合（6 个因子 → 8 种组合），
朴素做法是跑 8 遍 box，box 是这套里最贵的节点（要扫 387 根 K 线），8 倍代价不可接受。

AND 组的求值就是「各子节点布尔值相与」（``evaluate_node`` 逐个子节点短路），
条件之间没有交叉依赖，所以可以：

* 每个「股-日」只建一次 ``StockSeries``；
* box 只算一次；不命中就直接跳过（所有组合都要求 box）；
* 命中后再算各因子的布尔值（廉价），用布尔组合出 8 个变体。

这与「分别回放 8 条 AND 规则」在数学上等价，代价约等于跑 1 条。

口径与 ``score_request`` 一致
-----------------------------
用它的 ``usable_days`` / ``calendar_window`` / ``_series`` / ``forward_return`` /
``forward_gain`` / ``_stats``，四市场各自回放后按档精确合并（wins、losses、
win_sum、loss_sum 直接相加；不能把各市场的胜率再平均）。

用法
----
    python box_intersect.py --every 3                    # 四市场全跑
    python box_intersect.py --markets sh --days-limit 12 # 标定
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

APP = "/opt/PanWatch/app"
ROOT = Path(APP) if os.path.isdir(APP) else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATA = Path("/opt/PanWatch/data")

_ENV = "/opt/stock/.env"
if os.path.exists(_ENV):
    for _l in open(_ENV, encoding="utf-8"):
        _l = _l.strip()
        if _l and not _l.startswith("#") and "=" in _l:
            _k, _v = _l.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from src.modules.market.api import fork_market  # noqa: E402
from src.modules.market.fork_infer.data import (  # noqa: E402
    load_calendar,
    load_dataset,
    load_universe,
)
from src.modules.market.fork_screen import (  # noqa: E402
    conditions,
    scoring,
    tiers,
)
from src.modules.market.fork_screen.conditions import EvalContext  # noqa: E402
from src.modules.market.fork_screen.evaluator import (  # noqa: E402
    compile_rule,
    evaluate_node_or_condition,
    required_bars_of_group,
)
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402

WARMUP = date(2019, 1, 4)
SCORE_START = date(2021, 1, 4)
ALL_MARKETS = ("sh", "sz", "cyb", "kcb")
TRADING_DAYS = 30
INCLUDE_ST = False
CAP_LARGE_NO_LIMIT = 20000.0

#: 小盘高胜率条件里的因子节点（取自库里 ``小盘-mabear5+low20+vr1210`` 等三条的实测参数）
FACTORS: dict[str, dict] = {
    "mabear5": {"name": "ma_bearish", "params": {"n": 1, "periods": [5, 10]}},
    "low20": {"name": "new_low", "params": {"m": 20, "n": 1}},
    "vr1210": {"name": "vol_ratio_single", "params": {"n": 1, "min": 1.2, "max": 10.0, "window": 5}},
    "up39": {"name": "change_pct", "params": {"n": 1, "min": 3.0, "max": 9.9}},
    "turn18": {"name": "turnover_single", "params": {"n": 1, "min": 1.0, "max": 8.0}},
}

#: 变体：键 → 要 AND 上的因子（空 = 只 box）
VARIANTS: dict[str, tuple[str, ...]] = {
    "box": (),
    "box+mabear5": ("mabear5",),
    "box+low20": ("low20",),
    "box+vr1210": ("vr1210",),
    "box+up39": ("up39",),
    "box+turn18": ("turn18",),
    "box+mabear5+low20+vr1210": ("mabear5", "low20", "vr1210"),
    "box+up39+turn18": ("up39", "turn18"),
    "box+mabear5+up39+turn18": ("mabear5", "up39", "turn18"),
}


def _box_node() -> dict:
    params = conditions.BoxParams()
    params.cap_large_yi = CAP_LARGE_NO_LIMIT
    return {"type": "condition", "name": "box", "params": params.model_dump()}


def _wrap(node: dict) -> dict:
    return {"type": "group", "operator": "AND", "children": [node]}


def _req(markets) -> ScreenRequest:
    return ScreenRequest(trading_days=TRADING_DAYS, markets=list(markets),
                         include_st=INCLUDE_ST, rule=_wrap(_box_node()))


def _compile_one(node: dict):
    """把单个节点编译成 CompiledCondition（借根组包一层再取出来）。"""
    node = {"type": "condition", **node}
    req = ScreenRequest(trading_days=TRADING_DAYS, markets=list(ALL_MARKETS),
                        include_st=INCLUDE_ST, rule=_wrap(node))
    group = compile_rule(req)
    return group.children[0]


def _load(market: str):
    conn = fork_market._connect()  # noqa: SLF001
    try:
        cal = load_calendar(conn, WARMUP, date.today())
        uni = load_universe(conn, [market], INCLUDE_ST)
        ds = load_dataset(conn, uni, cal)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return ds


def _acc_new() -> list[float]:
    """[wins, losses, win_sum, loss_sum, gain_sum, gain_n]"""
    return [0, 0, 0.0, 0.0, 0.0, 0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--every", type=int, default=3)
    ap.add_argument("--markets", default=",".join(ALL_MARKETS))
    ap.add_argument("--days-limit", type=int, default=0)
    ap.add_argument("--out", default="/opt/PanWatch/data/box_intersect/result.json")
    args = ap.parse_args()

    markets = tuple(m.strip() for m in args.markets.split(",") if m.strip())

    box_c = _compile_one(_box_node())
    fac_c = {k: _compile_one(v) for k, v in FACTORS.items()}

    # 列依赖取并集：一次建序列，所有节点共用
    cols: set[str] = set(box_c.spec.extras_columns)
    for c in fac_c.values():
        cols |= set(c.spec.extras_columns)
    columns = frozenset(cols)

    root = compile_rule(_req(markets))
    bars = max(1, required_bars_of_group(root, TRADING_DAYS))
    print(f"[cfg] 需要 {bars} 根 K 线；列={sorted(columns)}；变体 {len(VARIANTS)} 个", flush=True)

    from src.modules.market.fork_infer.engine import Engine
    keep = scoring.universe_filter(_req(markets).markets, INCLUDE_ST)

    t_all = time.time()
    #: 变体 → 档位 → 累加器
    acc: dict[str, dict[str, list[float]]] = {v: {} for v in VARIANTS}
    per_market: dict[str, dict] = {}

    for mkt in markets:
        t0 = time.time()
        ds = _load(mkt)
        size = len(ds.calendar)
        usable = [d for d in scoring.usable_days(ds) if ds.calendar[d] >= SCORE_START]
        days = usable[::max(1, int(args.every))]
        if args.days_limit:
            days = days[-int(args.days_limit):]
        engine = Engine(ds, _req(markets))
        print(f"[{mkt}] {len(ds.stocks)} 只 × {len(days)} 天（载入 {time.time() - t0:.0f}s）", flush=True)

        t1 = time.time()
        box_hits = 0
        per_market[mkt] = {v: 0 for v in VARIANTS}
        for day in days:
            window = ds.calendar_window(day, bars)
            for stock in ds.stocks.values():
                if not keep(stock):
                    continue
                pos = stock.position(day)
                if pos is None:
                    continue
                series = engine._series(stock, pos, bars, columns)  # noqa: SLF001
                ctx = EvalContext(calendar=window, trading_days=TRADING_DAYS,
                                  code=stock.code, name=stock.name)
                if not evaluate_node_or_condition(box_c, series, ctx):
                    continue
                ret = scoring.forward_return(stock, pos, day, size)
                if ret is None:
                    continue
                gain = scoring.forward_gain(stock, pos, day, size)
                box_hits += 1
                try:
                    label = tiers.tier_of(stock.mcap[pos])
                except Exception:  # noqa: BLE001
                    label = None
                if label is None:
                    continue
                flags = {k: bool(evaluate_node_or_condition(c, series, ctx)) for k, c in fac_c.items()}
                for vname, need in VARIANTS.items():
                    if need and not all(flags[k] for k in need):
                        continue
                    a = acc[vname].setdefault(label, _acc_new())
                    if ret > 0:
                        a[0] += 1
                        a[2] += ret
                    else:
                        a[1] += 1
                        a[3] -= ret
                    if gain is not None:
                        a[4] += gain
                        a[5] += 1
                    per_market[mkt][vname] += 1
        print(f"[{mkt}] 评估 {time.time() - t1:.0f}s　box 命中 {box_hits} 笔", flush=True)
        del ds, engine
        gc.collect()

    rows = []
    for vname in VARIANTS:
        for label in tiers.TIER_LABELS:
            a = acc[vname].get(label)
            if not a:
                rows.append({"variant": vname, "tier": label, "n": 0})
                continue
            st = scoring._stats(int(a[0]), int(a[1]), a[2], a[3])  # noqa: SLF001
            base = tiers.TIER_BASE_PROB.get(label)
            rel = None if (st["win_rate"] is None or base is None) else st["win_rate"] * 100 - base
            rows.append({
                "variant": vname, "tier": label, "n": st["resolved"],
                "p": None if st["win_rate"] is None else round(st["win_rate"] * 100, 2),
                "base_p": base, "rel_pp": None if rel is None else round(rel, 2),
                "W": None if st["avg_win"] is None else round(st["avg_win"] * 100, 2),
                "L": None if st["avg_loss"] is None else round(st["avg_loss"] * 100, 2),
                "E": None if st["expectancy"] is None else round(st["expectancy"] * 100, 2),
                "S": st["score"],
                "gain": None if not a[5] else round(a[4] / a[5] * 100, 2),
                "per_market": {m: per_market.get(m, {}).get(vname, 0) for m in markets},
            })

    # 终端表
    for vname in VARIANTS:
        sub = [r for r in rows if r["variant"] == vname and r["n"]]
        if not sub:
            print(f"\n{vname}: 无信号", flush=True)
            continue
        print(f"\n{vname}", flush=True)
        print("  档位      n      胜率p    相对基准    W       L       E       分数S   20日最高幅度", flush=True)
        for r in sub:
            rel_txt = "—" if r["rel_pp"] is None else f"{r['rel_pp']:+.2f}pp"
            gain_txt = "—" if r["gain"] is None else f"{r['gain']:+.2f}%"
            w_txt = "—" if r["W"] is None else f"{r['W']:.2f}"
            l_txt = "—" if r["L"] is None else f"{r['L']:.2f}"
            e_txt = "—" if r["E"] is None else f"{r['E']:+.2f}%"
            print(f"  {r['tier']:<6} {r['n']:>6} {r['p']:>8.2f}% {rel_txt:>9} "
                  f"{w_txt:>7} {l_txt:>7} {e_txt:>8} {str(r['S']):>7} "
                  f"{gain_txt:>10}", flush=True)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"every": args.every, "markets": list(markets),
                               "days_limit": args.days_limit,
                               "elapsed": round(time.time() - t_all, 1),
                               "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[out] {out}（总耗时 {time.time() - t_all:.0f}s）", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
