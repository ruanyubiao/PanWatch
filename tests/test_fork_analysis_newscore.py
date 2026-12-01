"""新版单分数（20 日到期、期望值 E×10）的读取层测试。

只测 ``newscore.perf20``：它从任务自己的 signals.db 里算 p / W / L / E / 分数 / 样本。
口径一旦被改动（比如把 20 日换成别的周期、把 E 的单位搞错），这里先红。
"""

from __future__ import annotations

import sqlite3

import pytest

from src.modules.market.fork_analysis import newscore


def _v1_db(rows: list[float | None]) -> sqlite3.Connection:
    """最小 signals 表：只要 is_control / r20 两列（够 perf20 用）。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE signals (is_control INTEGER, r20 REAL)")
    conn.executemany(
        "INSERT INTO signals (is_control, r20) VALUES (?, ?)",
        [(0, value) for value in rows] + [(1, 0.5), (1, 0.6)],  # 对照组必须被排除
    )
    conn.commit()
    return conn


def test_期望值等于四项复算出来的数():
    conn = _v1_db([0.10, 0.05, -0.02, -0.04])
    perf = newscore.perf20(conn, "stat_v1")
    assert perf is not None
    assert perf["n"] == 4
    assert perf["p"] == pytest.approx(50.0)
    assert perf["avg_win"] == pytest.approx(7.5)
    assert perf["avg_loss"] == pytest.approx(3.0)
    # E = 0.5×0.075 − 0.5×0.03 = 0.0225 → 2.25 个百分点 → 22.5 分
    assert perf["expectancy"] == pytest.approx(2.25)
    assert perf["score"] == pytest.approx(22.5)


def test_对照组不参与计算():
    """随机买入那几行是全市场基准，用户 2026-11-30 起不再展示，也不能混进条件组。"""
    only_signal = _v1_db([0.10, 0.05, -0.02, -0.04])
    perf = newscore.perf20(only_signal, "stat_v1")
    assert perf is not None and perf["n"] == 4


def test_全都亏钱时分数为负且不截断():
    conn = _v1_db([-0.05, -0.10])
    perf = newscore.perf20(conn, "stat_v1")
    assert perf is not None
    assert perf["p"] == pytest.approx(0.0)
    assert perf["avg_win"] is None      # 没有盈利样本 → None，不能补 0
    assert perf["score"] == pytest.approx(-75.0)


def test_没有二十日列就不给分():
    """验证天数不足 20 的老任务：表里没有 r20，返回 None（页面显示「—」）。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE signals (is_control INTEGER, r10 REAL)")
    assert newscore.perf20(conn, "stat_v1") is None


def test_空表不给分():
    conn = _v1_db([])
    assert newscore.perf20(conn, "stat_v1") is None


def test_方法三读_m3_events_按建仓价换算成收益():
    """方法 3 的 c20 是**后复权收盘价**，不是涨幅；直接当收益会算出几万倍。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE m3_events (is_control INTEGER, valid INTEGER, buy_price REAL, c20 REAL)")
    conn.executemany(
        "INSERT INTO m3_events (is_control, valid, buy_price, c20) VALUES (?, ?, ?, ?)",
        [(0, 1, 100.0, 120.0), (0, 1, 100.0, 90.0), (0, 0, 100.0, 999.0), (1, 1, 100.0, 101.0)],
    )
    perf = newscore.perf20(conn, "stat_v3")
    assert perf is not None
    assert perf["n"] == 2                 # valid=0 与对照组都被排除
    assert perf["p"] == pytest.approx(50.0)
    assert perf["avg_win"] == pytest.approx(20.0)
    assert perf["avg_loss"] == pytest.approx(10.0)
    assert perf["score"] == pytest.approx(50.0)  # E=0.05 → 5 个百分点 → 50 分
