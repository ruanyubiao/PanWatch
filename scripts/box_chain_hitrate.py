"""箱体突破回踩（``box``）的逐日命中数 —— **与线上同一个引擎**。

为什么不用 numpy 另写一遍：2026-12-03 那次「摆动低点按高点算」的脚本错误，把
命中率低估了一个数量级（脚本 12 只/日，引擎 129 只/日），两周后才靠逐只对照发现。
脚本与引擎各写一遍，就等于给自己埋一个「两边都像对的」分歧点。所以这里直接
``compile_rule`` + ``evaluate_node``，和选股接口走同一条求值路径。

用法（云端，需要 STOCK_DB_* 环境变量）::

    set -a; . /opt/stock/.env; set +a
    /opt/PanWatch/venv/bin/python scripts/box_chain_hitrate.py
    /opt/PanWatch/venv/bin/python scripts/box_chain_hitrate.py --from 2024-06-03 --every 3

口径与线上一致：只沪深（sh6/sz0/sz3），不剔除 ST（命中数略偏高，条件本身不判 ST），
统计窗口 30 个交易日，取数根数由 ``required_bars`` 自己顶到「前置 + 箱体 + 回踩」。

**性能**：一根一根建 ``Bar`` 太慢（610k 次 × 387 根）。先用两根最便宜的判据在
原始数组上预筛（今天收阳 + 最近 15 日内有一天涨幅 ≥ 2.5%），只给存活下来的
（约 5%）建序列 —— 这两条是引擎里真实存在的门槛，预筛不会改变结果，只是不做白工。
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from collections import defaultdict

import pymysql

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.modules.market.fork_screen.conditions import (  # noqa: E402
    CONDITIONS,
    BoxParams,
    EvalContext,
)
from src.modules.market.fork_screen.evaluator import (  # noqa: E402
    build_series,
    compile_rule,
    evaluate_node,
    required_bars_of_group,
)
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402
from src.modules.market.fork_screen.repository import extras_select  # noqa: E402

SQL = """
SELECT trade_date, open, close, pre_close, adj_factor,
       traded, amount, total_market_cap, high, low, symbol
FROM stock_daily
WHERE trade_date BETWEEN %s AND %s
  AND ({scope})
ORDER BY symbol, trade_date
"""
#: 市场范围（2026-12-03 加：全市场一次 500MB+，4G 云的 mysqld 会被挤 OOM，
#: 所以默认只跑沪市主板，分市场跑完再相加）
SCOPE_SH_MAIN = (
    "symbol LIKE 'sh600%%' OR symbol LIKE 'sh601%%' "
    "OR symbol LIKE 'sh603%%' OR symbol LIKE 'sh605%%'"
)
SCOPE_ALL = "symbol LIKE 'sh6%%' OR symbol LIKE 'sz0%%' OR symbol LIKE 'sz3%%'"
#: 列顺序刻意与 ``build_series`` 的期望一致（日期/OHLC/复权 + 量价列），
#: 这样 ``rows[i-k+1:i+1]`` 可以原样喂给引擎；``symbol`` 放最后只为分组。
SYMBOL_COL = 10


def payload(params: dict | None = None) -> ScreenRequest:
    return ScreenRequest.model_validate(
        {
            "trading_days": 30,
            "markets": ["sh", "sz", "cyb", "kcb"],
            "include_st": True,
            "rule": {
                "type": "group",
                "id": "root",
                "operator": "AND",
                "children": [
                    {
                        "type": "condition",
                        "id": "c1",
                        "name": "box",
                        "params": params or {},
                    }
                ],
            },
        }
    )


def _has_big_up_day(chg: list[float | None], lo: int, hi: int, threshold: float) -> bool:
    """最近 ``hi-lo`` 个交易日里有没有一天的涨幅 ≥ threshold（突破日的必要条件）。"""
    for j in range(lo, hi):
        value = chg[j]
        if value is not None and value >= threshold:
            return True
    return False


def judge_symbol(
    compiled: object,
    k: int,
    extras: tuple[str, ...],
    data: list[tuple],
    start_day: dt.date,
    retest_days: int,
    brk_chg_min: float,
    counts: dict[dt.date, int],
    evaluated: set[dt.date],
) -> int:
    """判一只股票的全部可评估交易日，返回「建了多少次序列」（预筛后）。

    抽成函数是为了能在本地用合成行跑通（不起数据库也能验证列序与预筛），
    否则列序这种错误只有真跑一次云端才发现 —— 一次 5 分钟。
    """
    n = len(data)
    if n < k:
        return 0

    def num(value: object) -> float:
        return float(value) if value is not None else float("nan")  # type: ignore[arg-type]

    # 预筛用的原始数组（未复权，只用于「涨幅 / 收阳」两个门槛）。
    # 停牌行 open/close 为 NULL —— 用 NaN 占位，并在下面显式跳过。
    closes = [num(row[2]) for row in data]
    opens = [num(row[1]) for row in data]
    chg: list[float | None] = [None] * n
    for i, row in enumerate(data):
        pre = row[3]
        if pre:
            chg[i] = (closes[i] / float(pre) - 1.0) * 100.0

    built = 0
    for i in range(k - 1, n):
        day = data[i][0]
        if isinstance(day, dt.datetime):
            day = day.date()
        if day < start_day:
            continue
        evaluated.add(day)
        if closes[i] != closes[i]:  # 停牌
            continue
        if not (closes[i] > opens[i]):
            continue
        if not _has_big_up_day(chg, max(0, i - retest_days), i, brk_chg_min):
            continue
        built += 1
        window = data[i - k + 1 : i + 1]
        series = build_series(str(data[i][-1]), window, extras)
        if series is None:
            continue
        calendar = [bar.trade_date for bar in reversed(series.bars)]
        ctx = EvalContext(calendar=calendar, trading_days=30)
        if evaluate_node(compiled, series, ctx):  # type: ignore[arg-type]
            counts[day] += 1
    return built


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default="2024-06-03")
    ap.add_argument("--to", dest="end", default="")
    ap.add_argument("--every", type=int, default=3, help="每 N 个交易日评估一天")
    ap.add_argument(
        "--market",
        choices=("sh-main", "all"),
        default="sh-main",
        help="sh-main = 沪市主板（600/601/603/605），all = 沪深全市场（内存/DB 压力大）",
    )
    args = ap.parse_args()

    rule = payload()
    compiled = compile_rule(rule)
    k = required_bars_of_group(compiled, 30)
    box_params = BoxParams()
    extras = extras_select(CONDITIONS["box"].extras_columns)
    print(f"K={k} 根（前置+箱体+回踩），量价列={','.join(extras)}", flush=True)
    brk_chg_min = float(box_params.brk_chg_pct)
    retest_days = int(box_params.retest_days)

    conn = pymysql.connect(
        host=os.environ["STOCK_DB_HOST"],
        port=int(os.environ.get("STOCK_DB_PORT") or 3306),
        user=os.environ["STOCK_DB_USER"],
        password=os.environ["STOCK_DB_PASSWORD"],
        database=os.environ["STOCK_DB_NAME"],
        charset="utf8mb4",
    )
    end = args.end or dt.date.today().isoformat()
    # 多取一段：最后一天也要有 K 根历史
    warmup_start = (dt.date.fromisoformat(args.start) - dt.timedelta(days=k * 2 + 30)).isoformat()

    # 流式读：ORDER BY symbol，凑齐一只股票就判一只，只留当前这只的行。
    # （一次性把 3 年 × 5500 只装进 dict 要 600MB+，云上只有 1GB 可用）
    cur = conn.cursor(pymysql.cursors.SSCursor)
    cur.execute(SQL.format(scope=SCOPE_SH_MAIN if args.market == "sh-main" else SCOPE_ALL), (warmup_start, end))
    start_day = dt.date.fromisoformat(args.start)
    counts: dict[dt.date, int] = defaultdict(int)
    evaluated: set[dt.date] = set()
    candidates = 0
    stocks = 0
    current = ""
    rows: list[tuple] = []

    def flush(stock: str, data: list[tuple]) -> None:
        nonlocal candidates, stocks
        if len(data) < k:
            return
        stocks += 1
        if stocks % 500 == 0:
            print(f"  …已判 {stocks} 只，命中样本 {sum(counts.values())} 个", flush=True)
        candidates += judge_symbol(
            compiled,
            k,
            extras,
            data,
            start_day,
            retest_days,
            brk_chg_min,
            counts,
            evaluated,
        )

    for row in cur:
        symbol = row[SYMBOL_COL]
        if symbol != current:
            if current:
                flush(current, rows)
            current, rows = symbol, []
        rows.append(row)
    if current:
        flush(current, rows)
    conn.close()
    print(f"载入 {stocks} 只股票（含够 {k} 根的）", flush=True)

    # 抽样：把 evaluated 排序后每 every 天取一天
    days = sorted(evaluated)
    sampled = days[:: args.every]
    hit_days = [d for d in sampled if counts.get(d, 0) > 0]
    values = [counts.get(d, 0) for d in sampled]
    if not sampled:
        print("没有可评估的交易日", file=sys.stderr)
        return 2
    values_sorted = sorted(values)
    total = len(values)
    print(
        f"评估 {total} 天（{sampled[0]} ~ {sampled[-1]}），预筛后建序列 {candidates} 次",
        flush=True,
    )
    print(
        f"命中：合计 {sum(values)} 只，平均 {sum(values) / total:.1f} 只/日，"
        f"中位 {values_sorted[total // 2]}，p90 {values_sorted[int(total * 0.9)]}，"
        f"有信号的交易日 {len(hit_days)}/{total}",
        flush=True,
    )
    for day, value in zip(sampled, values, strict=False):
        print(f"{day}\t{value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
