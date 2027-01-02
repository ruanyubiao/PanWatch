"""``box`` 条件的三组对照实验（A/B）：入场价、去掉回踩、只看中小盘。

与 ``box_score.py`` 完全同一条求值路径（``compile_rule`` + ``evaluate_node``，
``build_series`` 建序列），差别只在：

* 四个臂（arm）**共用一次序列构建**，避免重复 I/O：

  ==========  ===========================================  ==============
  臂           规则                                         入场价
  ==========  ===========================================  ==============
  base        当前默认（含回踩确认）                        次日开盘
  close       同 base（同一份规则，只换收益口径）            信号日收盘
  noretest    ``require_retest=False``（突破当天即命中）     次日开盘
  smallcap    ``cap_large_yi=150``（只看 150 亿以下）        次日开盘
  ==========  ===========================================  ==============

* ``close`` 臂只改**入场价**这一行，出场时点（信号日 +20 个交易日收盘）
  与 base 完全一致 —— 这样「次日开盘 vs 当日收盘」是唯一变量。
* 参数**显式写全**，不依赖 ``BoxParams`` 的类默认值（类默认值 2026-12-04
  改过，靠它会让历史对照失效）。
* 收益用 ``scoring.forward_return``（开盘口径），收盘口径新写 ``fwd_close``，
  其余（停牌容忍、越界返回 None）逐条对齐。

用法::

    set -a; . /opt/stock/.env; set +a
    /opt/PanWatch/venv/bin/python scripts/box_ab.py --scope sh-main
    /opt/PanWatch/venv/bin/python scripts/box_ab.py --merge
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
from src.modules.market.fork_screen.scoring import (  # noqa: E402
    H,
    SUSPEND_CAP,
    forward_return,
)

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

#: 2026-12-04 定稿并设为类默认值的那一套，**逐项写全**
BASE = {
    "cap_mid_yi": 150.0,
    "cap_large_yi": 300.0,
    "box_days_small": 60,
    "box_days_large": 120,
    "pre_days_small": 120,
    "pre_days_large": 250,
    "pre_drop_pct": 8.0,
    "amp_min": 4.0,
    "amp_max": 35.0,
    "max_disp": 25.0,
    "amt_min_wan": 3000.0,
    "amt_vs_pre_pct": 50.0,
    "pre_amt_days": 60,
    "brk_pct": 2.0,
    "brk_chg_pct": 2.5,
    "brk_amt_x": 1.8,
    "brk_amt_cap_x": 6.0,
    "retest_days": 15,
    "retest_tol_pct": 6.0,
    "retest_hold_pct": 2.0,
    "retest_valid_days": 5,
    "require_retest": True,
    "tol_zone": 20.0,
    "swing": 3,
    "min_touch": 2,
    "mid_ratio": 50.0,
    "max_slope": 10.0,
    "spike_pct": 2.0,
}

#: 臂 → (参数, 入场口径, 当日总市值上限/亿元 或 None)
#:
#: ``smallcap`` 用「事后按当日总市值过滤」而不是 ``cap_large_yi=150``：
#: 校验器要求「中盘上限 < 大盘上限」，而且 150~300 亿那段会落进大盘档
#: （箱体 120 日 / 前置 250 日），语义上就不是「只看中小盘」了。
ARMS: dict[str, tuple[dict, str, float | None]] = {
    "base": (BASE, "open", None),
    "close": (BASE, "close", None),
    "noretest": ({**BASE, "require_retest": False}, "open", None),
    "smallcap": (BASE, "open", 150.0),
}


def _rule_key(params: dict) -> str:
    """参数完全相同的臂共用一份编译结果（base / close / smallcap 就是这种情况）。"""
    return json.dumps(params, sort_keys=True)


class Shim:
    """``forward_return`` / ``fwd_close`` 需要的最小股票形状（dates 存全局下标）。"""

    __slots__ = ("dates", "open_adj", "c_adj")

    def __init__(self, dates: list[int], open_adj: list[float], c_adj: list[float]) -> None:
        self.dates = dates
        self.open_adj = open_adj
        self.c_adj = c_adj

    def last_at_or_before(self, target: int) -> int | None:
        pos = bisect.bisect_right(self.dates, target) - 1
        return pos if pos >= 0 else None


def fwd_close(shim: Shim, pos: int, day_index: int, size: int,
              *, horizon: int = H, cost: float = 0.0) -> float | None:
    """信号日**收盘**入场、``day_index + horizon`` 收盘出场。

    与 ``scoring.forward_return`` 逐条对齐，只把 ``entry`` 从「次日开盘」换成
    「信号日收盘」—— 这是 ``close`` 臂唯一要变的变量。
    """
    if pos >= len(shim.dates):
        return None
    entry = shim.c_adj[pos]
    if entry is None or entry <= 0:
        return None
    target = day_index + horizon
    if target >= size:
        return None
    tail = shim.last_at_or_before(target)
    if tail is None or tail <= pos:
        return None
    if target - shim.dates[tail] > SUSPEND_CAP:
        return None
    exit_price = shim.c_adj[tail]
    if exit_price is None or exit_price <= 0:
        return None
    return exit_price / entry - 1.0 - cost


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
                "children": [{"type": "condition", "id": "c1", "name": "box", "params": params}],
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
    for j in range(max(0, lo), min(hi, len(chg))):
        value = chg[j]
        if value is not None and value >= threshold:
            return True
    return False


def _stats(vals: list[float], days: Counter, total_days: int) -> dict:
    n = len(vals)
    wins = [v for v in vals if v > 0]
    losses = [v for v in vals if v <= 0]
    p = len(wins) / n if n else None
    w = sum(wins) / len(wins) if wins else None
    lo = (-sum(losses) / len(losses)) if losses else None
    e = None
    if n:
        if w is not None and lo is not None:
            e = p * w - (1 - p) * lo
        elif w is not None:
            e = w
        elif lo is not None:
            e = -lo
    return {
        "signals": n,
        "hit_days": len(days),
        "hits_per_day": round(n / max(1, total_days), 3),
        "p_pct": round(p * 100, 2) if p is not None else None,
        "w_pct": round(w * 100, 2) if w is not None else None,
        "l_pct": round(lo * 100, 2) if lo is not None else None,
        "e_pct": round(e * 100, 2) if e is not None else None,
        "score": round(e * 1000, 1) if e is not None else None,
        "median_pct": round(sorted(vals)[n // 2] * 100, 2) if n else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default="2025-01-02")
    ap.add_argument("--to", dest="end", default="")
    ap.add_argument("--scope", choices=tuple(SCOPES), default="sh-main")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 只（冒烟用）")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    compiled = {}
    for params, _entry, _cap in ARMS.values():
        key = _rule_key(params)
        if key not in compiled:
            compiled[key] = compile_rule(rule(params))
    k = required_bars_of_group(compiled[_rule_key(BASE)], 30)
    extras = extras_select(CONDITIONS["box"].extras_columns)
    retest_days = int(BASE["retest_days"])
    brk_chg_min = float(BASE["brk_chg_pct"])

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
    eval_days = len([d for d in calendar if start <= d <= end])

    print(
        f"K={k} 根，日历 {len(calendar)} 天（{calendar[0]} ~ {calendar[-1]}），"
        f"评估 {start} ~ {end}（{eval_days} 天），scope={args.scope}，跳过 ST {len(skip_st)} 只",
        flush=True,
    )

    hits: dict[str, list[float]] = defaultdict(list)
    per_day: dict[str, Counter] = {tag: Counter() for tag in ARMS}
    by_stock: dict[str, Counter] = {tag: Counter() for tag in ARMS}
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
            # 预过滤（安全超集）：base 需要「今天收阳 + 近 15 日出现过大涨」，
            # noretest 需要「今天本身就是大涨日」，两者取并集，绝不多漏。
            yang = closes[i] == closes[i] and closes[i] > opens[i]
            past_up = _has_big_up(chg, i - retest_days, i, brk_chg_min)
            today_up = chg[i] is not None and chg[i] >= brk_chg_min
            if not ((yang and past_up) or today_up):
                continue
            built += 1
            series = build_series(sym, data[i - k + 1 : i + 1], extras)
            if series is None:
                continue
            cal = [bar.trade_date for bar in reversed(series.bars)]
            ctx = EvalContext(calendar=cal, trading_days=30)
            mcap_now = float(data[i][7]) if data[i][7] is not None else None
            for tag, (params, entry_kind, cap_max) in ARMS.items():
                if cap_max is not None and (mcap_now is None or mcap_now > cap_max * 1e8):
                    continue
                if not evaluate_node(compiled[_rule_key(params)], series, ctx):  # type: ignore[arg-type]
                    continue
                if entry_kind == "close":
                    value = fwd_close(shim, i, dates[i], size)
                else:
                    value = forward_return(shim, i, dates[i], size)  # type: ignore[arg-type]
                if value is None:
                    continue
                hits[tag].append(value)
                per_day[tag][day] += 1
                by_stock[tag][sym] += 1
                detail.append({"v": tag, "d": day.isoformat(), "s": sym, "r": round(value, 4)})
        return False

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
        "eval_days": eval_days,
        "variants": {},
        "detail": detail,
    }
    for tag in ARMS:
        v = _stats(hits[tag], per_day[tag], eval_days)
        v["top_stocks"] = [
            {"symbol": sym, "name": names.get(sym, ""), "hits": cnt}
            for sym, cnt in by_stock[tag].most_common(10)
        ]
        out["variants"][tag] = v  # type: ignore[index]
        print(
            f"[{tag:9s}] 命中 {v['signals']} 笔 / {v['hit_days']} 天（{v['hits_per_day']}/日）  "
            f"p={v['p_pct']}% W={v['w_pct']}% L={v['l_pct']}% E={v['e_pct']}% 分={v['score']}",
            flush=True,
        )
    path = args.out or f"/tmp/boxab/{args.scope}.json"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False)
    print(f"写出 {path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
