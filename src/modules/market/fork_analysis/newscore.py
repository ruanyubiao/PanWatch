"""新版条件评分：单分数 = 期望值 E × 10（用户 2026-12-01 定稿）。

口径（唯一出处，与 ``fork_screen/scoring.py`` 的现口径一致）
-----------------------------------------------------------
- 入场 = 信号日之后的第一个交易日开盘（唯一可成交价，与 ``build_event`` 一致）；
- 收益 = 第 20 个交易日收盘 / 入场 − 1（持有到期，不扣成本）；
- ``p`` 胜率 = 收益 > 0 的占比；``W`` = 盈利样本均值；``L`` = 亏损样本均值的绝对值；
- ``E = p×W − (1−p)×L``，恒等于全部命中收益的算术平均；
- ``score = E × 1000``（0.1% 记 1 分）：**0 分 = 不赚不赔，负分照实显示**。

``E``、``W``、``L`` 在数据库里是**小数**（0.0214 = 2.14%），对外返回时乘 100
换成百分点，和条件库里 ``prob / avg_win / avg_loss / score`` 的单位对齐 ——
``stats.py`` 的 ``_metrics_of`` 也是这个约定，不要一处小数一处百分数。

为什么不用 ``stats.summary()``
------------------------------
``summary()`` 一次算 5 个周期 ×（条件组 + 对照组）两组聚合，历史列表每行都要
调就会拖慢弹窗。这里只做「horizon 20、条件组」一条 SQL，列表能直接显示。
对照组（随机买入）按用户 2026-11-30 第 1 条**不再展示**，所以也不算了。

只有已跑完、且方法已知的任务才有数；其他一律返回 ``None``，页面显示「—」，
不要用 0 顶替（0 分是「不赚不赔」，不是「没算」）。
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: 统一持有期（用户 2026-12-01：只有 20 个交易日一个口径）
HORIZON = 20

#: 分数 = 期望值 × 这个倍数（0.1% 记 1 分）
SCALE = 10.0

#: 方法 → (表名, 列前缀, 值的含义)
#: - ``stat_v1`` 的 ``r20`` 是**涨幅小数**（0.0214 = +2.14%）；
#: - ``stat_v3`` 的 ``c20`` 是**后复权收盘价本身**（不是涨幅！），要除以 ``buy_price``
#:   才是收益。踩过一次：直接拿 c20 当收益，W 会算出 2981%，分数两万多分。
_TABLES: dict[str, tuple[str, str, str]] = {
    "stat_v1": ("signals", "r", "return"),
    "stat_v3": ("m3_events", "c", "price"),
}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _pick(method: str, conn: sqlite3.Connection) -> Optional[tuple[str, str, str]]:
    """挑出「表名 + 收益列 + 值的含义」。老任务可能缺列（20 日超出当时的验证天数）。"""
    candidates = []
    if method in _TABLES:
        candidates.append(_TABLES[method])
    candidates.extend(item for item in _TABLES.values() if item not in candidates)
    for table, prefix, kind in candidates:
        column = f"{prefix}{HORIZON}"
        if column in _columns(conn, table):
            return table, column, kind
    return None


def perf20(conn: sqlite3.Connection, method: str = "stat_v1") -> Optional[dict[str, Any]]:
    """返回 ``{p, avg_win, avg_loss, expectancy, score, n}``；算不出返回 ``None``。

    单位：``p`` 是百分数（61.8 = 61.8%），``avg_win`` / ``avg_loss`` /
    ``expectancy`` 是百分点（2.85 = +2.85%），``score`` 由 ``expectancy × 10`` 得来。
    """
    picked = _pick(method, conn)
    if picked is None:
        return None
    table, column, kind = picked
    columns = _columns(conn, table)
    # 方法 3 存的是价格，收益 = 价格 / 建仓价 − 1（建仓价就是次日开盘的后复权价）
    ret = f"({column} / buy_price - 1.0)" if kind == "price" else column
    where = [f"{column} IS NOT NULL"]
    if kind == "price":
        where.append("buy_price > 0")
    # 方法 3 用 valid 标记「可验证」；老表没有这一列就当全部可用
    if "valid" in columns:
        where.append("valid = 1")
    if "is_control" in columns:
        where.append("is_control = 0")
    sql = (
        f"SELECT COUNT({column}) AS n, "
        f"SUM(CASE WHEN {ret} > 0 THEN 1 ELSE 0 END) AS wins, "
        f"SUM(CASE WHEN {ret} > 0 THEN {ret} ELSE 0 END) AS gain, "
        f"SUM(CASE WHEN {ret} <= 0 THEN {ret} ELSE 0 END) AS loss, "
        f"AVG({ret}) AS avg "
        f"FROM {table} WHERE {' AND '.join(where)}"
    )
    try:
        row = conn.execute(sql).fetchone()
    except sqlite3.Error:  # noqa: BLE001 - 老任务表结构不同，算不出就不给分
        logger.exception("新版评分读取失败（%s.%s）", table, column)
        return None
    if row is None:
        return None
    n = int(row["n"] or 0)
    if n <= 0:
        return None
    wins = int(row["wins"] or 0)
    gain = float(row["gain"] or 0.0)
    loss = float(row["loss"] or 0.0)
    avg = row["avg"]
    if avg is None:
        return None
    avg_win = (gain / wins) if wins else None
    avg_loss = abs(loss / (n - wins)) if (n - wins) else None
    expectancy = float(avg)
    return {
        "horizon": HORIZON,
        "n": n,
        "wins": wins,
        "p": round(wins / n * 100, 1),
        "avg_win": None if avg_win is None else round(avg_win * 100, 2),
        "avg_loss": None if avg_loss is None else round(avg_loss * 100, 2),
        "expectancy": round(expectancy * 100, 2),
        "score": round(expectancy * 100 * SCALE, 1),
    }
