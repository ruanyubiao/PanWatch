#!/usr/bin/env python
"""按市值四档生成 box（箱体 → 突破 → 回踩确认）条件并评分。

为什么要按档生成
----------------
``box`` 内部带市值分档（中小盘箱体 60 日、大盘 120 日），但它自己「超大盘不做」
（``cap_large_yi=300`` 就早退）。用户要四档各一条独立条件，所以：

* 小盘 / 中盘 / 大盘：默认分档参数 + 一条 ``market_cap`` 节点把档位钉死；
* 超大盘：``cap_large_yi`` 放到 20000（关掉早退），``cap_mid_yi`` 仍是 100，
  于是走「大盘档」的箱体长度（120 日）与前置窗口（250 日）。

为什么一次回放就能出四档
------------------------
评分时用**一条** box（``cap_mid_yi=100, cap_large_yi=20000``，覆盖全部市值）
+ ``tier_key`` 按信号日市值把命中分流。这与「四条各带市值约束分别回放」在数学上
等价（见 ``fork_screen.tiers`` 模块 docstring）：加一条市值约束只改变「哪些信号
算数」，不改变求值本身。代价从 4 倍降到 1 倍。

对 小盘/中盘/大盘 三档，共享规则里 ``cap_large_yi=20000`` 与保存时写的 300 没有
差别 —— 这三档的股票全部 < 300 亿，那个早退分支根本不会触发。

面板起点为什么要早于评分起点
----------------------------
``box.required_bars`` = 前置 250 + 箱体 120 + 回踩 15 + 2 = 387 根。若面板从
2021-01-04 起，前 387 个交易日全是「数据不足」，白丢一年半。所以面板从
2019-01-04 载入（预热），**只对 2021-01-04 及之后的交易日评分**，与其它条件可比。

用法
----
    python box_tier_gen.py --markets sh --every 20 --days-limit 10   # 标定
    python box_tier_gen.py --every 3 --save                          # 四市场全跑并落库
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
    presets,
    preset_store,
    scoring,
    tiers,
)
from src.modules.market.fork_screen.evaluator import compile_rule  # noqa: E402
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402

WARMUP = date(2019, 1, 4)
SCORE_START = date(2021, 1, 4)
ALL_MARKETS = ("sh", "sz", "cyb", "kcb")
TRADING_DAYS = 30
INCLUDE_ST = False
NAME_PREFIX = "box"
CAP_LARGE_NO_LIMIT = 20000.0


def _group(node: dict) -> dict:
    return {"type": "group", "operator": "AND", "children": [node]}


def shared_rule() -> dict:
    """评分用：一条覆盖全部市值的 box（超大盘不被早退）。"""
    params = conditions.BoxParams()
    params.cap_large_yi = CAP_LARGE_NO_LIMIT
    return _group({"type": "condition", "name": "box", "params": params.model_dump()})


def tier_rule(label: str) -> dict:
    """保存用：与共享规则等价、但把档位钉死的那一条。"""
    params = conditions.BoxParams()
    if label == "超大盘":
        params.cap_large_yi = CAP_LARGE_NO_LIMIT
    node = {"type": "condition", "name": "box", "params": params.model_dump()}
    return tiers.with_tier(node, label)


def _req(rule: dict, markets) -> ScreenRequest:
    return ScreenRequest(trading_days=TRADING_DAYS, markets=list(markets),
                         include_st=INCLUDE_ST, rule=rule)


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


def _days(ds, every: int, limit: int | None) -> list[int]:
    usable = [d for d in scoring.usable_days(ds) if ds.calendar[d] >= SCORE_START]
    days = usable[::max(1, int(every))]
    if limit:
        days = days[-int(limit):]
    return days


def _tier_key(stock, pos):
    try:
        return tiers.tier_of(stock.mcap[pos])
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--every", type=int, default=3)
    ap.add_argument("--markets", default=",".join(ALL_MARKETS))
    ap.add_argument("--days-limit", type=int, default=0)
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--out", default="/opt/PanWatch/data/box_tier/result.json")
    args = ap.parse_args()

    markets = tuple(m.strip() for m in args.markets.split(",") if m.strip())
    t_all = time.time()

    rule = shared_rule()
    compile_rule(_req(rule, markets))  # 校验不过就早死，别跑一小时才发现

    # 档位 → [wins, losses, win_sum, loss_sum]
    acc: dict[str, list[float]] = {}
    per_market: dict[str, dict] = {}

    for mkt in markets:
        t0 = time.time()
        ds = _load(mkt)
        days = _days(ds, args.every, args.days_limit)
        print(f"[{mkt}] {len(ds.stocks)} 只 × {len(days)} 天（载入 {time.time() - t0:.0f}s）", flush=True)
        t1 = time.time()
        res = scoring.score_request(_req(rule, markets), ds, None, days, tier_key=_tier_key)
        print(f"[{mkt}] 评估 {time.time() - t1:.0f}s 命中 {res.get('signals')} 笔", flush=True)
        by = res.get("by_tier") or {}
        per_market[mkt] = {}
        for label, st in by.items():
            wins = int(st.get("wins") or 0)
            resolved = int(st.get("resolved") or 0)
            losses = resolved - wins
            a = acc.setdefault(label, [0, 0, 0.0, 0.0])
            a[0] += wins
            a[1] += losses
            if st.get("avg_win") is not None:
                a[2] += float(st["avg_win"]) * wins
            if st.get("avg_loss") is not None:
                a[3] += float(st["avg_loss"]) * losses
            per_market[mkt][label] = resolved
        del ds, res
        gc.collect()

    rows = []
    for label in tiers.TIER_LABELS:
        a = acc.get(label) or [0, 0, 0.0, 0.0]
        st = scoring._stats(int(a[0]), int(a[1]), a[2], a[3])  # noqa: SLF001
        base = tiers.TIER_BASE_PROB.get(label)
        rel = None if (st["win_rate"] is None or base is None) else st["win_rate"] * 100 - base
        rows.append({"tier": label, "name": f"{NAME_PREFIX}-{label}", "full": st,
                     "base_p": base, "rel_pp": rel,
                     "per_market": {m: per_market[m].get(label, 0) for m in markets}})

    print("\n档位     样本n   胜率p     相对基准    E         分数S   " + "  ".join(markets))
    for c in rows:
        f = c["full"]
        p_txt = f"{f['win_rate'] * 100:.2f}%" if f["win_rate"] is not None else "—"
        rel_txt = f"{c['rel_pp']:+.2f}pp" if c["rel_pp"] is not None else "—"
        e_txt = f"{f['expectancy'] * 100:+.2f}%" if f["expectancy"] is not None else "—"
        s_txt = f"{f['score']:+.1f}" if f["score"] is not None else "—"
        per = "  ".join(f"{c['per_market'].get(m, 0):>6}" for m in markets)
        print(f"{c['tier']:<7} {f['resolved']:>7} {p_txt:>9} {rel_txt:>10} "
              f"{e_txt:>9} {s_txt:>7}   {per}", flush=True)

    if args.save:
        for c in rows:
            f = c["full"]
            if f["score"] is None:
                print(f"[keep] {c['name']} 无样本，不保存", flush=True)
                continue
            try:
                presets.save(c["name"], _req(tier_rule(c["tier"]), markets), overwrite=True,
                             note=f"箱体→突破→回踩 · {c['tier']}档默认参数",
                             score=f["score"], source=preset_store.SOURCE_SEARCH)
                presets.set_score(
                    c["name"], f["score"],
                    prob=None if f["win_rate"] is None else round(f["win_rate"] * 100, 1),
                    avg_win=None if f["avg_win"] is None else round(f["avg_win"] * 100, 2),
                    avg_loss=None if f["avg_loss"] is None else round(f["avg_loss"] * 100, 2),
                    expectancy=None if f["expectancy"] is None else round(f["expectancy"] * 100, 2),
                    signals=f["signals"])
                print(f"[save] {c['name']} = {f['score']} 分 / 胜率 "
                      f"{None if f['win_rate'] is None else round(f['win_rate'] * 100, 1)}% "
                      f"/ n={f['resolved']}", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[fail] {c['name']}: {exc}", flush=True)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"every": args.every, "markets": list(markets),
                               "days_limit": args.days_limit,
                               "elapsed": round(time.time() - t_all, 1), "rows": rows},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[out] {out}（总耗时 {time.time() - t_all:.0f}s）", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
