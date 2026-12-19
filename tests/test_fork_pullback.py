"""回踩买点：五条规则的边界、落库、路由前缀（不碰真实行情库）。"""

from __future__ import annotations

import datetime as _dt

import pytest

from src.modules.market.fork_pullback import rules, store


def _bars(make_start: bool = True, *, break_open: bool = False, heavy_down: bool = False,
          ma20_high: bool = False, start_days_ago: int = 5):
    """45 根日线：平盘 → 启动阳线（放量 12/10.6）→ 回踩 → 今天止跌下影小阳线。"""
    rows = []
    n = 45
    start = n - 1 - start_days_ago
    for i in range(n):
        day = _dt.date(2026, 1, 1) + _dt.timedelta(days=i)
        row = {
            "trade_date": day.isoformat(), "open": 10.0, "high": 10.05, "low": 9.98,
            "close": 10.0, "volume": 1000, "change_pct": 0.0,
            "ma20": 10.5 if ma20_high else 10.0, "adj_factor": 1.0,
        }
        if i == start and make_start:
            row.update({"open": 10.0, "high": 10.65, "low": 10.0, "close": 10.6,
                        "volume": 3000, "change_pct": 6.0})
        elif i > start:
            row.update({"open": 10.3, "high": 10.35, "low": 10.1, "close": 10.25,
                        "volume": 1200, "change_pct": -0.5})
        rows.append(row)
    # 今天：下影小阳线
    rows[-1].update({"open": 10.15, "close": 10.25, "high": 10.3, "low": 10.03,
                     "volume": 1200, "change_pct": 0.5})
    if break_open:
        rows[-2]["low"] = 9.9  # 回踩期间跌破启动阳线开盘价 10.0
    if heavy_down:
        rows[-1].update({"open": 10.3, "close": 10.1, "low": 10.05, "volume": 1200})
        rows[-2]["volume"] = 200  # 量 > 前一日 × 1.2 → 放量下跌（出货）
    return rows


def test_screen_hit_has_all_fields():
    hit = rules.screen_bars(_bars())
    assert hit is not None
    assert hit["pullback_days"] == 5
    assert hit["signal"] == "带下影小阳线"
    assert hit["start_open"] == 10.0
    assert hit["entry_price"] == 10.25
    assert hit["stop_price"] == 9.78, "止损 = 回踩低点 10.03 × (1 − 2.5%)"
    assert hit["vol_ratio"] == pytest.approx(0.4, abs=1e-6), "缩量比 = 回踩日量 / 启动日量"


def test_null_ohlc_rows_are_skipped_not_crashing():
    """停牌行 open/high/low 是 NULL —— 规则要跳过（返回 None）而不是 float(None) 抛异常。"""
    rows = _bars()
    rows[20]["open"] = None
    assert rules.screen_bars(rows) is None


def test_no_start_bar_means_no_pullback():
    assert rules.screen_bars(_bars(make_start=False)) is None


@pytest.mark.parametrize("kwargs", [
    {"break_open": True},   # 破了启动阳线开盘价（硬标准）
    {"heavy_down": True},   # 放量下跌 = 出货
    {"ma20_high": True},    # 收盘跌回 MA20 下方
    {"start_days_ago": 2},  # 回踩才 2 天（< 3）
    {"start_days_ago": 9},  # 回踩 9 天（> 8，横盘太久）
])
def test_fake_pullbacks_are_rejected(kwargs):
    assert rules.screen_bars(_bars(**kwargs)) is None


def test_universe_excludes_beijing():
    from src.modules.market.fork_pullback import service as pb_service

    assert pb_service.in_universe("sz000975") and pb_service.in_universe("sh600519")
    assert not pb_service.in_universe("bj920298")
    assert not pb_service.in_universe("920298") and not pb_service.in_universe("430047")
    assert not pb_service.in_universe("830799")


def test_routes_do_not_repeat_the_stocks_prefix():
    import inspect

    from src.modules.market.api import fork_pullback

    source = inspect.getsource(fork_pullback)
    for path in ('"/pullback/dates"', '"/pullback/day"', '"/pullback/run"'):
        assert path in source
    assert '"/stocks/pullback/' not in source
    assert 'resolve_pick_date' not in source, "抄股票推荐的接口时漏改函数名会 500（2026-12-17 实测）"


def _sqlite_env(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "fork.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("STOCK_DB_ENGINE", "sqlite")
    monkeypatch.setenv("PRESET_DB_SQLITE", str(path))
    monkeypatch.setattr(
        store, "db_config",
        lambda: {"host": "h", "port": 3306, "user": "u", "password": "p", "database": "panwatch"},
    )
    return path


def test_replace_day_persists_levels_and_is_idempotent(tmp_path, monkeypatch):
    import sqlite3

    path = _sqlite_env(tmp_path, monkeypatch)
    st = store.PullbackStore()
    st.ensure_schema()
    item = {
        "symbol": "600519", "name": "贵州茅台", "start_date": "2026-12-10", "start_open": 10.0,
        "pullback_low": 10.08, "pullback_days": 5, "vol_ratio": 0.4, "signal": "带下影小阳线",
        "entry_price": 10.25, "stop_price": 9.83, "analog_score": 21.5, "analog_prob": 55.2,
        "analog_samples": 300, "analog_rule": {"conditions": []},
    }
    assert st.replace_day(_dt.date(2026, 12, 17), [item]) == 1
    con = sqlite3.connect(path)
    row = con.execute(
        "SELECT entry_price, stop_price, signal, pullback_days FROM stock_pullback_daily"
    ).fetchone()
    assert row == (10.25, 9.83, "带下影小阳线", 5)
    # 同一天重跑是整体替换，不是累加
    st.replace_day(_dt.date(2026, 12, 17), [item])
    assert con.execute("SELECT count(*) FROM stock_pullback_daily").fetchone()[0] == 1
    con.close()


def test_pick_items_carry_entry_and_stop_roundtrip(tmp_path, monkeypatch):
    """股票推荐的表也加了买入点/止损点两列，老库要能自动补列。"""
    import sqlite3

    from src.modules.market.fork_pick import store as pick_store

    path = tmp_path / "fork.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("STOCK_DB_ENGINE", "sqlite")
    monkeypatch.setenv("PRESET_DB_SQLITE", str(path))
    monkeypatch.setattr(
        pick_store, "db_config",
        lambda: {"host": "h", "port": 3306, "user": "u", "password": "p", "database": "panwatch"},
    )
    st = pick_store.PickStore()
    st.ensure_schema()
    st.replace_day(_dt.date(2026, 12, 17), [{
        "symbol": "600519", "name": "贵州茅台", "conditions": ["c1"], "cond_count": 1,
        "analog_score": 12.3, "analog_prob": 55.5, "analog_samples": 100,
        "entry_price": 1542.0, "stop_price": 1420.5,
    }])
    items = st.day_items(_dt.date(2026, 12, 17))
    assert items[0]["entry_price"] == 1542.0
    assert items[0]["stop_price"] == 1420.5
