"""``box`` 条件的评分：新/旧默认参数**并排**跑一遍，逐日命中 + 到期收益。

与 ``box_chain_hitrate.py`` 同一套路（流式按 symbol，``compile_rule`` +
``evaluate_node``，与线上选股同一条求值路径），差别只在两处：

1. 一条候选日**只建一次序列，用两套参数各判一次**（省一半时间），
   两套参数显式写进 rule 的 ``params``，不靠改类默认值 —— 类默认值会变。
2. 命中后顺手算「持有到期（d0+20 收盘）」的收益，用的就是
   ``scoring.forward_return``（不另写一份，2026-12-03 的教训），
   再按 ``p/W/L/E`` 出分：``score = E × 1000``。

用法::

    set -a; . /opt/stock/.env; set +a
    /opt/PanWatch/venv/bin/python scripts/box_score.py --scope sh-main
    /opt/PanWatch/venv/bin/python scripts/box_score.py --scope all --limit 50   # 冒烟

每个 scope 一跑，结果落 ``/tmp/boxscore/<scope>.json``，最后一次
``--merge`` 汇总。ST 用**当前名字**是否含 ST 近似（``stock_status_daily``
只从 2026-09 起有事件，历史无法还原），页面上会注明。
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import json
import os
import sys
from collections import Counter, defaultdict

import pymysql

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
#: ``app/scripts/`` 下时上一级就是仓库根；``scripts/`` 下时根在 ``app/`` 里。
sys.path.insert(0, _ROOT if os.path.isdir(os.path.join(_ROOT, "src")) else os.path.join(_ROOT, "app"))

from src.modules.market.fork_screen.conditions import CONDITIONS, EvalContext  # noqa: E402
from src.modules.market.fork_screen.evaluator import (  # noqa: E402
    build_series,
    compile_rule,
    evaluate_node,
    required_bars_of_group,
)
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402
from src.modules.market.fork_screen.repository import extras_select  # noqa: E402
from src.modules.market.fork_screen.scoring import forward_return  # noqa: E402

SQL = """
SELECT trade_date, open, close, pre_close, adj_factor,
       traded, amount, total_market_cap, high, low, symbol
FROM stock_daily
WHERE trade_date BETWEEN %s AND %s
  AND ({scope})
ORDER BY symbol, trade_date
"""

SCOPES = {
    "sh-main": "symbol LIKE 'sh600%%' OR symbol LIKE 'sh601%%' OR symbol LIKE 'sh603%%' OR symbol LIKE 'sh605%%'",
    "kcb": "symbol LIKE 'sh688%%'",
    "sz-main": "symbol LIKE 'sz000%%' OR symbol LIKE 'sz001%%' OR symbol LIKE 'sz002%%' OR symbol LIKE 'sz003%%'",
    "cyb": "symbol LIKE 'sz300%%' OR symbol LIKE 'sz301%%'",
}
SCOPES["all"] = " OR ".join(f"({q})" for q in SCOPES.values())

#: 2026-12-04 调参后的默认值（现在就是类默认值）
NEW = {
    "pre_drop_pct": 8.0,
    "amp_min": 4.0,
    "max_disp": 25.0,
    "tol_zone": 20.0,
    "retest_tol_pct": 6.0,
    "retest_valid_days": 5,
}
#: 2026-12-02 之前的那一套（这次要对比的旧默认）
OLD = {
    "pre_drop_pct": 15.0,
    "amp_min": 5.0,
    "max_disp": 20.0,
    "tol_zone": 15.0,
    "retest_tol_pct": 5.0,
    "retest_valid_days": 3,
}
VARIANTS = {"new": NEW, "old": OLD}


class Shim:
    """``scoring.forward_return`` 需要的最小股票形状：``dates`` 存**全局**下标。"""

    __slots__ = ("dates", "open_adj", "c_adj")

    def __init__(self, dates: list[int], open_adj: list[float], c_adj: list[float]) -> None:
        self.dates = dates
        self.open_adj = open_adj
        self.c_adj = c_adj

    def last_at_or_before(self, target: int) -> int | None:
        pos = bisect.bisect_right(self.dates, target) - 1
        return pos if pos >= 0 else None


def rule(params: dict) -> ScreenRequest:
    return ScreenRequest.model_validate(
        {
            "trading_days": 30,
            "markets": ["sh", "sz", "cyb", "kcb"],
            "include_st": False,
            "rule": {
                "type": "group",
                "id": "root",
                "operator": "AND",
                "children": [
                    {"type": "condition", "id": "c1", "name": "box", "params": params}
                ],
            },
        }
    )


def load_calendar(conn, end: dt.date, warmup: dt.date) -> list[dt.date]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT trade_date FROM stock_daily WHERE trade_date BETWEEN %s AND %s ORDER BY trade_date",
            (warmup, end),
        )
        return [r[0] if isinstance(r[0], dt.date) else r[0].date() for r in cur.fetchall()]


def load_names(conn) -> dict[str, str]:
    with conn.cursor() as cur:
        cur.execute("SELECT symbol, name FROM stock_info")
        return {r[0]: (r[1] or "") for r in cur.fetchall()}


def _has_big_up(chg: list[float | None], lo: int, hi: int, threshold: float) -> bool:
    for j in range(lo, hi):
        value = chg[j]
        if value is not None and value >= threshold:
            return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default="2025-01-02")
    ap.add_argument("--to", dest="end", default="")
    ap.add_argument("--scope", choices=tuple(SCOPES), default="sh-main")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 只（冒烟用）")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    compiled = {tag: compile_rule(rule(params)) for tag, params in VARIANTS.items()}
    k = required_bars_of_group(compiled["new"], 30)
    extras = extras_select(CONDITIONS["box"].extras_columns)
    retest_days = int(CONDITIONS["box"].params_model().retest_days)
    brk_chg_min = float(CONDITIONS["box"].params_model().brk_chg_pct)

    conn = pymysql.connect(
        host=os.environ["STOCK_DB_HOST"],
        port=int(os.environ.get("STOCK_DB_PORT") or 3306),
        user=os.environ["STOCK_DB_USER"],
        password=os.environ["STOCK_DB_PASSWORD"],
        database=os.environ["STOCK_DB_NAME"],
        charset="utf8mb4",
    )
    end = dt.date.fromisoformat(args.end) if args.end else dt.date.today()
    start = dt.date.fromisoformat(args.start)
    warmup = start - dt.timedelta(days=k * 2 + 30)

    calendar = load_calendar(conn, end, warmup)
    gidx = {d: i for i, d in enumerate(calendar)}
    size = len(calendar)
    names = load_names(conn)
    skip_st = {sym for sym, name in names.items() if "ST" in (name or "").upper()}

    print(
        f"K={k} 根，日历 {len(calendar)} 天（{calendar[0]} ~ {calendar[-1]}），"
        f"评估 {start} ~ {end}，scope={args.scope}，跳过 ST {len(skip_st)} 只",
        flush=True,
    )

    hits: dict[str, list[float]] = defaultdict(list)
    per_day: dict[str, Counter] = {"new": Counter(), "old": Counter()}
    by_stock: dict[str, Counter] = {"new": Counter(), "old": Counter()}
    detail: list[dict] = []
    built = 0
    symbols = 0

    cur = conn.cursor(pymysql.cursors.SSCursor)
    cur.execute(SQL.format(scope=SCOPES[args.scope]), (warmup, end))
    rows: list[tuple] = []
    current = None

    def flush(sym: str, data: list[tuple]) -> bool:
        nonlocal built, symbols
        if not data:
            return False
        if args.limit and symbols >= args.limit:
            return True
        symbols += 1
        n = len(data)
        if n < k:
            return False
        if sym in skip_st:
            return False
        dates = [gidx[r[0] if isinstance(r[0], dt.date) else r[0].date()] for r in data]
        closes, opens = [], []
        for r in data:
            closes.append(float(r[2]) if r[2] is not None else float("nan"))
            opens.append(float(r[1]) if r[1] is not None else float("nan"))
        chg: list[float | None] = [None] * n
        for i, r in enumerate(data):
            pre = r[3]
            if pre:
                chg[i] = (closes[i] / float(pre) - 1.0) * 100.0
        oa, ca = [], []
        for r in data:
            adj = float(r[4]) if r[4] is not None else 1.0
            oa.append((float(r[1]) if r[1] is not None else 0.0) * adj)
            ca.append((float(r[2]) if r[2] is not None else 0.0) * adj)
        shim = Shim(dates, oa, ca)

        for i in range(k - 1, n):
            day = data[i][0]
            day = day if isinstance(day, dt.date) else day.date()
            if day < start:
                continue
            if closes[i] != closes[i] or not (closes[i] > opens[i]):
                continue
            if not _has_big_up(chg, max(0, i - retest_days), i, brk_chg_min):
                continue
            built += 1
            series = build_series(sym, data[i - k + 1 : i + 1], extras)
            if series is None:
                continue
            cal = [bar.trade_date for bar in reversed(series.bars)]
            ctx = EvalContext(calendar=cal, trading_days=30)
            for tag, comp in compiled.items():
                if not evaluate_node(comp, series, ctx):  # type: ignore[arg-type]
                    continue
                value = forward_return(shim, i, dates[i], size)  # type: ignore[arg-type]
                if value is None:
                    continue
                hits[tag].append(value)
                per_day[tag][day] += 1
                by_stock[tag][sym] += 1
                detail.append({"v": tag, "d": day.isoformat(), "s": sym, "r": round(value, 4)})

    for row in cur:
        sym = row[10]
        if sym != current:
            if current is not None and flush(current, rows):
                break
            rows = []
            current = sym
        rows.append(tuple(row))
    else:
        if current is not None:
            flush(current, rows)
    cur.close()

    out: dict[str, object] = {
        "scope": args.scope,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "k": k,
        "symbols": symbols,
        "built": built,
        "variants": {},
        "detail": detail,
    }
    for tag in VARIANTS:
        vals = hits[tag]
        n = len(vals)
        wins = [v for v in vals if v > 0]
        losses = [v for v in vals if v <= 0]
        p = len(wins) / n if n else None
        w = sum(wins) / len(wins) if wins else None
        lo = (-sum(losses) / len(losses)) if losses else None
        e = None
        if n:
            e = p * w - (1 - p) * lo if (w is not None and lo is not None) else (w if not losses else -lo)
        days = per_day[tag]
        out["variants"][tag] = {
            "signals": n,
            "hit_days": len(days),
            "hits_per_day": round(n / max(1, len([d for d in calendar if start <= d <= end])), 3),
            "p_pct": round(p * 100, 2) if p is not None else None,
            "w_pct": round(w * 100, 2) if w is not None else None,
            "l_pct": round(lo * 100, 2) if lo is not None else None,
            "e_pct": round(e * 100, 2) if e is not None else None,
            "score": round(e * 1000, 1) if e is not None else None,
            "top_stocks": [
                {"symbol": sym, "name": names.get(sym, ""), "hits": cnt}
                for sym, cnt in by_stock[tag].most_common(15)
            ],
        }
    path = args.out or f"/tmp/boxscore/{args.scope}.json"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False)
    for tag in VARIANTS:
        v = out["variants"][tag]  # type: ignore[index]
        print(
            f"[{tag}] 命中 {v['signals']} 笔 / {v['hit_days']} 天（{v['hits_per_day']}/日）  "
            f"p={v['p_pct']}% W={v['w_pct']}% L={v['l_pct']}% E={v['e_pct']}% 分={v['score']}",
            flush=True,
        )
    print(f"写出 {path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
