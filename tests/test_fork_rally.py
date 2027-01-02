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


# ---------------------------------------------------------------- 起涨前回撤分组
# 用户 2026-12-08：页面默认深跌反弹优先。阈值 -30% / -15% 是那轮对照实测定的，
# 这里钉住三件事：边界归属、默认排序把深跌排在最前、过滤只能走白名单常量。

def test_dd_bucket_boundaries():
    from src.modules.market.fork_rally.store import dd_bucket

    assert dd_bucket(None) is None
    assert dd_bucket(-30.0) == "deep"      # 边界含在深跌里
    assert dd_bucket(-45.2) == "deep"
    assert dd_bucket(-29.99) == "mid"
    assert dd_bucket(-15.0) == "mid"       # 边界含在中跌里
    assert dd_bucket(-14.99) == "shallow"
    assert dd_bucket(0.0) == "shallow"


def test_default_sort_is_dd_bucket_deep_first(monkeypatch):
    """不传 sort 时必须按分档序号升序（深跌 0 在前），档内按涨幅降序。"""
    from src.modules.market.fork_rally import store

    log: list = []
    monkeypatch.setattr(store, "_connect", lambda: _FakeConn(log))
    store.list_events()
    sql = log[-1][0]
    assert "CASE WHEN pre_dd_pct IS NULL THEN 3" in sql
    assert "THEN 0" in sql
    assert "ORDER BY CASE" in sql
    assert "ASC" in sql
    assert "gain_pct DESC" in sql


def test_dd_filter_is_constant_fragment(monkeypatch):
    from src.modules.market.fork_rally import store

    log: list = []
    monkeypatch.setattr(store, "_connect", lambda: _FakeConn(log))
    store.list_events(dd="deep")
    sql = log[0][0]
    assert "pre_dd_pct <= -30.0" in sql
    # 参数列表里不该多出任何东西 —— 分档是常量，不是入参拼接
    assert log[0][1] == ()


def test_dd_filter_rejects_unknown_value(monkeypatch):
    from src.modules.market.fork_rally import store

    monkeypatch.setattr(store, "_connect", lambda: _FakeConn([]))
    with pytest.raises(ValueError):
        store.list_events(dd="deep' OR 1=1 --")


def test_row_exposes_dd_bucket():
    from src.modules.market.fork_rally.store import _row

    base = {"id": 1, "symbol": "sz000001", "code": "000001",
            "start_date": "2024-01-01", "peak_date": "2024-02-01", "days": 20}
    assert _row({**base, "pre_dd_pct": -41.5})["dd_bucket"] == "deep"
    assert _row({**base, "pre_dd_pct": -20.0})["dd_bucket"] == "mid"
    assert _row({**base, "pre_dd_pct": -3.0})["dd_bucket"] == "shallow"
    assert _row({**base, "pre_dd_pct": None})["dd_bucket"] is None


def test_dd_compare_script_uses_shared_thresholds():
    """分析脚本不许自己再写一份 -30/-15 —— 分叉了页面筛选和报告结论就对不上。

    不能直接 import（脚本启动要读 /opt/stock/.env），所以读源码断言：
    阈值来自 store 的常量，而不是字面量。
    """
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "scripts" / "rally_dd_compare.py"
    text = src.read_text(encoding="utf-8")
    assert "from src.modules.market.fork_rally.store import" in text
    assert "DD_DEEP_MAX" in text and "DD_MID_MAX" in text
    assert "pre_dd_pct <= -30" not in text
    assert "pre_dd_pct <= -15" not in text


# ---------------------------------------------------------------- 最高涨幅 + 队列顺序
# 用户 2026-12-08：页面要「最高涨幅」列；评分队列不能按涨幅降序（那样排在最前面
# 的全是 2005–2014 年停牌千日复牌的 900%~1600% 怪物，买不进、形态也不可学）。


def test_row_exposes_max_gain_pct():
    from src.modules.market.fork_rally.store import _row

    base = {
        "id": 1,
        "symbol": "sz000001",
        "code": "000001",
        "start_date": "2024-01-01",
        "peak_date": "2024-02-01",
        "days": 20,
        "gain_pct": 80.0,
        "max_gain_pct": 215.5,
    }
    assert _row(base)["max_gain_pct"] == 215.5
    assert _row({**base, "max_gain_pct": None})["max_gain_pct"] is None


def test_max_gain_pct_is_sortable():
    from src.modules.market.fork_rally.store import SORT_COLUMNS

    assert SORT_COLUMNS["max_gain_pct"] == "max_gain_pct"


def test_pending_puts_tradeable_fast_events_first(monkeypatch):
    """队列顺序：买得进 → 60 日内涨够 → 天数少的先 → 涨幅大的先。

    钉住 SQL 里的三个优先键。只有涨幅排序时，前 11 条实测全是停牌复牌怪物。
    """
    from src.modules.market.fork_rally import store

    log: list = []
    monkeypatch.setattr(store, "_connect", lambda: _FakeConn(log))
    store.pending(10, order="gain")
    sql = log[0][0]
    assert "buyable IS NULL OR buyable = 0" in sql, "没把「买不进」的排到最后"
    assert "days_to_50 IS NULL OR days_to_50 > 60" in sql, "没把慢牛排到最后"
    assert "days_to_50," in sql, "同档内没有按「涨50%用了几天」升序"
    assert "gain_pct DESC" in sql, "同快慢的没有按涨幅降序兜底"
