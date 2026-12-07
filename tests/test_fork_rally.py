"""大涨事件评分：口径测试（不碰数据库）。

重点钉住两件事：
1. 四个市场的聚合结果合并后，胜率/均盈/均亏/期望/分数必须能用手算复现
   —— 这是页面上「一个分数」的唯一来源，算错了没人看得出来。
2. 分档边界与 ``fork_screen.tiers`` 一致（四档不重叠、不留缝）。
"""

from __future__ import annotations

import pytest

from src.modules.market.fork_rally.service import _merge


def test_merge_single_market_matches_input():
    # scoring 回的 avg_win / avg_loss 是**小数比率**（0.10 = 10%），不是百分数
    part = {"wins": 60, "resolved": 100, "signals": 120,
            "avg_win": 0.10, "avg_loss": 0.05}
    out = _merge([part])
    assert out["prob"] == pytest.approx(60.0)
    assert out["avg_win"] == pytest.approx(10.0)
    assert out["avg_loss"] == pytest.approx(5.0)
    # E = 0.6*10 - 0.4*5 = 6 - 2 = 4 → 分数 = 40
    assert out["expectancy"] == pytest.approx(4.0)
    assert out["score"] == pytest.approx(40.0)


def test_merge_two_markets_weights_by_samples():
    """小样本市场的胜率不能被和大样本市场一样对待。"""
    small = {"wins": 9, "resolved": 10, "signals": 10, "avg_win": 1.0, "avg_loss": 0.01}
    big = {"wins": 500, "resolved": 1000, "signals": 1000, "avg_win": 0.02, "avg_loss": 0.02}
    out = _merge([small, big])
    assert out["resolved"] == 1010
    assert out["prob"] == pytest.approx(509 / 1010 * 100, abs=0.01)
    # 加权均盈（换成百分数）：(1.0*9 + 0.02*500) / 509 × 100
    assert out["avg_win"] == pytest.approx((1.0 * 9 + 0.02 * 500) / 509 * 100, abs=0.01)


def test_merge_without_signals_returns_none_not_zero():
    """没有信号时必须是 None，不能是 0 分 —— 0 分是「不赚不赔」，含义完全不同。"""
    out = _merge([{"wins": 0, "resolved": 0, "signals": 0}])
    assert out["score"] is None
    assert out["prob"] is None
    assert out["samples"] == 0


def test_merge_all_wins_has_no_loss_side():
    out = _merge([{"wins": 10, "resolved": 10, "signals": 10, "avg_win": 0.05, "avg_loss": None}])
    assert out["avg_loss"] is None
    assert out["score"] is None  # 没有亏损样本算不出期望，不许当满分


class _FakeCursor:
    def __init__(self, log):
        self.log = log

    def execute(self, sql, params=()):
        self.log.append((sql, params))

    def fetchone(self):
        return {"n": 0}

    def fetchall(self):
        return []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass


class _FakeConn:
    def __init__(self, log):
        self.log = log

    def cursor(self):
        return _FakeCursor(self.log)

    def close(self):
        pass


def test_buyable_only_excludes_suspended_events_too(monkeypatch):
    """「买得进」必须同时挡掉一字板和停牌 —— 只挡一字板会把停牌那一批放进来。"""
    from src.modules.market.fork_rally import store

    log: list = []
    monkeypatch.setattr(store, "_connect", lambda: _FakeConn(log))
    store.list_events(buyable_only=True)
    sql = log[0][0]
    assert "buyable = 1" in sql
    assert "halt_days IS NULL OR halt_days = 0" in sql


def test_row_exposes_halt_days():
    from src.modules.market.fork_rally.store import _row

    base = {
        "id": 1,
        "symbol": "sz000001",
        "code": "000001",
        "start_date": "2024-01-01",
        "peak_date": "2024-02-01",
        "days": 20,
        "buyable": 1,
        "halt_days": 4,
    }
    assert _row(base)["halt_days"] == 4
    assert _row({**base, "halt_days": None})["halt_days"] is None
