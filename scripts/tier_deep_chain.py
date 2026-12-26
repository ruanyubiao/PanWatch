#!/usr/bin/env python
"""中盘档深层链搜索（用户 2026-12-06：先中盘一轮）。

为什么是「深层链」
------------------
``tier_seed_search.py`` 那轮实测：中盘档 20 个单因子 + 组合，最好只到 p=47.5%，
而该档「只带市值约束」的基准是 46.1%。信号动辄几万到百万笔，胜率必然收敛到
这一档的平均水平，因子只能在均值上下浮动一两个点。

要 p ≥ 60%，靠的不是「加一个维度」，而是**选择性**：把信号压到每天几只、几十只。
所以这里改成 4~6 个因子 AND 的链，用 beam search 逐层加深：
每层把上一层的 top-B 条链各接一个还没用过的因子，评估后取 top-B 继续。

为什么搜索只在一个市场做
------------------------
四市场各自载入一次面板（每次 250~300 秒、500MB+），六层 × 四市场 = 24 次载入，
光载入就要两小时。所以搜索阶段只在 sh（最大市场）上跑，四层到六层选出的终选链
再到四个市场各回放一次，出最终合并数。搜索是探索、终选数才是结论。

两个窗口一次算完
----------------
终选阶段在每个市场里对同一份面板调两次 ``score_batch``：全史日列表、2025-01-01 起的
日列表。直接算而不是「全史减前缀」，避免两次相减把舍入误差放大。

用法::

    python scripts/tier_deep_chain.py --tier 中盘 --depth 6 --beam 3        # 全跑
    python scripts/tier_deep_chain.py --tier 中盘 --depth 2 --beam 2 --calib # 标定耗时
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time
from datetime import date, datetime
from pathlib import Path

APP = "/opt/PanWatch/app"
ROOT = Path(APP) if os.path.isdir(APP) else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATA = Path("/opt/PanWatch/data") if os.path.isdir("/opt/PanWatch/data") else ROOT / "data"

_ENV_FILE = "/opt/stock/.env"
if os.path.exists(_ENV_FILE):
    for _line in open(_ENV_FILE, encoding="utf-8"):
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from src.modules.market.api import fork_market  # noqa: E402
from src.modules.market.fork_infer.data import (  # noqa: E402
    load_calendar,
    load_dataset,
    load_universe,
)
from src.modules.market.fork_infer.engine import Engine  # noqa: E402
from src.modules.market.fork_screen.floor import ANALYSIS_FLOOR_ISO  # noqa: E402
from src.modules.market.fork_screen import scoring, tier_battery as tb  # noqa: E402
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402


def _acc() -> dict:
    return {"wins": 0, "resolved": 0, "win_sum": 0.0, "loss_sum": 0.0, "signals": 0}


def _merge(acc: dict, result: dict) -> None:
    wins = int(result.get("wins") or 0)
    resolved = int(result.get("resolved") or 0)
    losses = resolved - wins
    acc["wins"] += wins
    acc["resolved"] += resolved
    acc["signals"] += int(result.get("signals") or 0)
    if result.get("avg_win") is not None:
        acc["win_sum"] += float(result["avg_win"]) * wins
    if result.get("avg_loss") is not None:
        acc["loss_sum"] += float(result["avg_loss"]) * losses


def _pool(acc: dict) -> dict:
    resolved = acc["resolved"]
    if not resolved:
        return {"win_rate": None, "avg_win": None, "avg_loss": None,
                "expectancy": None, "score": None, "resolved": 0, "signals": 0}
    wins = acc["wins"]
    losses = resolved - wins
    win_rate = wins / resolved
    avg_win = acc["win_sum"] / wins if wins else None
    avg_loss = acc["loss_sum"] / losses if losses else None
    expct = (acc["win_sum"] - acc["loss_sum"]) / resolved
    return {"win_rate": win_rate, "avg_win": avg_win, "avg_loss": avg_loss,
            "expectancy": expct, "score": round(expct * scoring.SCALE, 1),
            "resolved": resolved, "wins": wins, "signals": acc["signals"]}


def _pct(value) -> str:
    return "—" if value is None else f"{float(value) * 100:.2f}%"


def _fmt(value) -> str:
    return "—" if value is None else f"{float(value):.1f}"


def _build_reqs(rules: list[dict]) -> list[ScreenRequest]:
    return [ScreenRequest(trading_days=tb.TRADING_DAYS, markets=list(tb.MARKETS),
                          include_st=tb.INCLUDE_ST, rule=rule) for rule in rules]


def _load_market(market: str, start: date, *, need_2025: bool):
    conn = fork_market._connect()  # noqa: SLF001
    try:
        calendar = load_calendar(conn, start, date.today())
        universe = load_universe(conn, [market], tb.INCLUDE_ST)
        dataset = load_dataset(conn, universe, calendar)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return dataset


def _window_days(dataset, every: int, since: date | None) -> list[int]:
    usable = scoring.usable_days(dataset)
    step = scoring.sampling_every(len(usable), every)
    days = usable[::step]
    if since is not None:
        cal = dataset.calendar
        days = [d for d in days if cal[d] >= since]
    return days


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", default="中盘")
    ap.add_argument("--start", default=ANALYSIS_FLOOR_ISO)
    ap.add_argument("--every", type=int, default=2)
    ap.add_argument("--depth", type=int, default=6)
    ap.add_argument("--beam", type=int, default=3)
    ap.add_argument("--search-market", default="sh")
    ap.add_argument("--markets", default=",".join(tb.MARKETS))
    ap.add_argument("--final-top", type=int, default=12)
    ap.add_argument("--out", default="")
    ap.add_argument("--calib", action="store_true")
    args = ap.parse_args()

    out_path = Path(args.out) if args.out else DATA / "deep_chain" / f"run-{args.tier}.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()

    label = args.tier
    factors = tb.factors_for(label)          # [(key, text, nodes)]
    table = {key: nodes for key, _t, nodes in factors}
    keys_all = [key for key, _t, _n in factors]
    print(f"[cfg] 档位={label} 因子 {len(keys_all)} 个：{' '.join(keys_all)}", flush=True)

    # ---------------- 第一层：单因子 + 基准 ----------------
    cands: list[dict] = [{"keys": (), "rule": tb.tier_rule(label), "name": f"{label}-cap_only"}]
    for key in keys_all:
        cands.append({"keys": (key,), "rule": tb.tier_rule(label, table[key]),
                      "name": f"{label}-{key}"})

    market = args.search_market
    print(f"[load] {market} …", flush=True)
    dataset = _load_market(market, date.fromisoformat(args.start), need_2025=False)
    days = _window_days(dataset, args.every, None)
    print(f"[load] {market} 面板就绪 {len(dataset.stocks)} 只 × {len(days)} 个评估日，"
          f"累计 {time.time() - started:.0f}s", flush=True)

    history: list[dict] = []
    level_best: list[dict] = []

    def run_level(level_cands: list[dict], level: int) -> list[dict]:
        accs = {c["name"]: _acc() for c in level_cands}
        t0 = time.time()
        results = scoring.score_batch(_build_reqs([c["rule"] for c in level_cands]), dataset, days)
        print(f"  [L{level}] {len(level_cands)} 条评估 {time.time() - t0:.0f}s", flush=True)
        rows = []
        for cand, result in zip(level_cands, results):
            _merge(accs[cand["name"]], result)
            pooled = _pool(accs[cand["name"]])
            ok, reason = tb.gate(pooled)
            row = {"level": level, "name": cand["name"], "keys": list(cand["keys"]),
                   "rule": cand["rule"], "result": pooled, "kept": ok, "reason": reason}
            rows.append(row)
            history.append(row)
            print(f"    {cand['name']:<26} p={_pct(pooled.get('win_rate'))} "
                  f"n={pooled.get('resolved')} E={_pct(pooled.get('expectancy'))} "
                  f"S={_fmt(pooled.get('score'))} {'合格' if ok else '×'}", flush=True)
        return rows

    rows = run_level(cands, 1)
    # 选择：优先「样本够但胜率高」的，score 只做次级排序
    def rank(row):
        res = row["result"]
        n = res.get("resolved") or 0
        p = res.get("win_rate")
        return (1 if n >= 300 else 0, p if p is not None else -1, res.get("score") or -1e9)

    beam = [r for r in sorted(rows, key=rank, reverse=True) if r["keys"]][: args.beam]
    print(f"[beam] L1 选出 {[r['name'] for r in beam]}", flush=True)

    for level in range(2, args.depth + 1):
        next_cands: list[dict] = []
        seen: set[str] = set()
        for parent in beam:
            used = set(parent["keys"])
            for key in keys_all:
                if key in used:
                    continue
                chain = tuple(sorted((*parent["keys"], key)))
                sig = "+".join(chain)
                if sig in seen:
                    continue
                seen.add(sig)
                nodes = tuple(n for k in chain for n in table[k])
                next_cands.append({"keys": chain,
                                   "rule": tb.tier_rule(label, nodes),
                                   "name": f"{label}-d{level}-" + "+".join(
                                       k.replace("_", "")[:8] for k in chain)})
        if not next_cands:
            break
        rows = run_level(next_cands, level)
        beam = [r for r in sorted(rows, key=rank, reverse=True) if (r["result"].get("resolved") or 0) >= 300][: args.beam]
        if not beam:
            print(f"[stop] L{level} 没有一条链的样本数过 300，停止加深", flush=True)
            break
        print(f"[beam] L{level} 选出 {[r['name'] for r in beam]}", flush=True)
        if args.calib and level >= 2:
            break

    del dataset
    gc.collect()

    # ---------------- 终选：四市场 + 两个窗口 ----------------
    finals: list[dict] = []
    for row in history:
        if row["kept"] and row["keys"]:
            finals.append(row)
    top = sorted([r for r in history if r["keys"]],
                 key=rank, reverse=True)[: args.final_top]
    for row in top:
        if row not in finals:
            finals.append(row)
    print(f"\n[final] 终选 {len(finals)} 条，四市场 × 两个窗口回放", flush=True)

    markets = [m.strip() for m in args.markets.split(",") if m.strip()]
    since_2025 = date(2025, 1, 1)
    for market in markets:
        if market == "sh" and args.search_market == "sh":
            pass  # 仍然重跑：终选要用同一天列表口径，且要算 2025 窗口
        print(f"[load] 终选阶段 {market} …", flush=True)
        dataset = _load_market(market, date.fromisoformat(args.start), need_2025=True)
        days_all = _window_days(dataset, args.every, None)
        days_25 = _window_days(dataset, args.every, since_2025)
        reqs = _build_reqs([row["rule"] for row in finals])
        t0 = time.time()
        res_all = scoring.score_batch(reqs, dataset, days_all)
        print(f"  [{market}] 全史 {len(days_all)} 天 {time.time() - t0:.0f}s", flush=True)
        t0 = time.time()
        res_25 = scoring.score_batch(reqs, dataset, days_25)
        print(f"  [{market}] 2025+ {len(days_25)} 天 {time.time() - t0:.0f}s", flush=True)
        for row, ra, r25 in zip(finals, res_all, res_25):
            row.setdefault("acc_all", _acc())
            row.setdefault("acc_25", _acc())
            _merge(row["acc_all"], ra)
            _merge(row["acc_25"], r25)
        del dataset
        gc.collect()

    for row in finals:
        row["full"] = _pool(row.pop("acc_all"))
        row["w2025"] = _pool(row.pop("acc_25"))
        row["full_kept"], row["full_reason"] = tb.gate(row["full"])
        row["w2025_kept"], row["w2025_reason"] = tb.gate(row["w2025"])

    finals.sort(key=lambda r: (r["full"].get("win_rate") or -1), reverse=True)
    print("\n[result] 深层链终选（四市场合并）", flush=True)
    for row in finals:
        f, w = row["full"], row["w2025"]
        print(f"  {row['name']:<30} 全史 p={_pct(f.get('win_rate'))} n={f.get('resolved')} "
              f"E={_pct(f.get('expectancy'))} S={_fmt(f.get('score'))} "
              f"{'合格' if row['full_kept'] else '×'}"
              f" | 2025+ p={_pct(w.get('win_rate'))} n={w.get('resolved')} "
              f"E={_pct(w.get('expectancy'))} S={_fmt(w.get('score'))} "
              f"{'合格' if row['w2025_kept'] else '×'}", flush=True)

    with out_path.open("a", encoding="utf-8") as fh:
        for row in finals:
            fh.write(json.dumps({"tier": label, "name": row["name"], "keys": row["keys"],
                                 "level": row["level"], "full": row["full"],
                                 "w2025": row["w2025"]}, ensure_ascii=False) + "\n")
    print(f"\n[done] 候选 {len(history)} 条、终选 {len(finals)} 条、"
          f"合格(全史) {sum(1 for r in finals if r['full_kept'])} 条、"
          f"总耗时 {time.time() - started:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
