"""历史曲线对照：条件生成的口径测试（不碰数据库）。"""

from __future__ import annotations

import datetime as _dt

import pytest

from src.modules.market.fork_analog import features
from src.modules.market.fork_analog.service import AnalogError, normalize_symbol
from src.modules.market.fork_screen.conditions import Bar, BarExtras, StockSeries


def _series(days: int = 40, *, close_step: float = 0.2, tail_rising: int = 0,
            volume: float = 5e6, turnover: float = 3.0, amount: float = 8e7,
            mcap: float = 60e8) -> StockSeries:
    start = _dt.date(2026, 1, 1)
    bars: list[Bar] = []
    extras = BarExtras.empty_for(
        frozenset({"volume", "amount", "turnover_rate", "total_market_cap"})
    )
    assert extras is not None
    close = 10.0
    for index in range(days):
        # 最后 tail_rising 根改成连涨，用来测「连续上涨」这条只在真连涨时才写
        rising = tail_rising and index >= days - tail_rising
        step = close_step if (not tail_rising or rising) else 0.0
        open_ = close
        close = close + step
        bar = Bar(
            trade_date=start + _dt.timedelta(days=index),
            open=open_,
            close=close,
            pre_close=open_,
            c_adj=close,
        )
        bars.append(bar)
        extras.traded.append(1)
        extras.volume.append(volume)
        extras.amount.append(amount)
        extras.turnover.append(turnover)
        extras.mcap.append(mcap)
    return StockSeries.build("sh600000", bars, extras)


def _names(request: dict) -> list[str]:
    return [child["name"] for child in request["rule"]["children"]]


def test_generates_many_conditions():
    generated = features.build_request(_series(), 30)
    names = _names(generated.request)
    # 「尽量多」是用户明确要的：一条只有两三个条件的形态不叫复杂条件
    assert len(names) >= 8
    assert "change_pct_span" in names
    assert "market_cap_single" in names
    assert "vol_ratio_single" in names
    assert {"ma_bullish", "ma_bearish"} & set(names)


def test_bounds_contain_actual_values():
    generated = features.build_request(_series(), 30)
    for child in generated.request["rule"]["children"]:
        params = child["params"]
        if "min" in params and "max" in params:
            assert params["min"] < params["max"]
    # 累计涨幅：40 根里取最近 30 根，12.0 → 18.0 → 约 +50%
    assert 40.0 < generated.values["pct_span"] < 60.0


def test_same_input_same_rule():
    series = _series()
    first = features.build_request(series, 30)
    second = features.build_request(series, 30)
    assert first.request == second.request


def test_window_out_of_range():
    series = _series()
    with pytest.raises(features.AnalogFeatureError):
        features.build_request(series, 10)
    with pytest.raises(features.AnalogFeatureError):
        features.build_request(series, 61)


def test_not_enough_bars():
    with pytest.raises(features.AnalogFeatureError):
        features.build_request(_series(days=15), 30)


def test_consecutive_rising_only_when_really_rising():
    flat = features.build_request(_series(days=40, close_step=0.0), 30)
    assert "consecutive_rising" not in _names(flat.request)

    rising = features.build_request(_series(days=40, tail_rising=4), 30)
    assert "consecutive_rising" in _names(rising.request)
    node = next(c for c in rising.request["rule"]["children"]
                if c["name"] == "consecutive_rising")
    assert node["params"]["days"] == 4


def test_flat_series_has_no_ma_condition():
    """三条均线相等时不能写 ma_bullish / ma_bearish（严格不等式会选不中自己）。"""
    flat = features.build_request(_series(days=40, close_step=0.0), 30)
    names = _names(flat.request)
    assert "ma_bullish" not in names
    assert "ma_bearish" not in names
    assert "ma" in flat.skipped


def test_bearish_candles_when_falling():
    generated = features.build_request(_series(close_step=-0.2), 30)
    names = _names(generated.request)
    assert "more_bearish_candles" in names
    assert "more_bullish_candles" not in names


@pytest.mark.parametrize("raw", ["600519", "sh600519", "600519.SH", "SH600519"])
def test_normalize_accepts_common_forms(raw):
    assert normalize_symbol(raw) == ("sh600519", "600519")


@pytest.mark.parametrize("raw", ["bj430047", "430047", "830799", "920992", "920992.BJ"])
def test_normalize_rejects_beijing(raw):
    with pytest.raises(AnalogError):
        normalize_symbol(raw)


def test_normalize_infers_shenzhen_and_star():
    assert normalize_symbol("000975") == ("sz000975", "000975")
    assert normalize_symbol("300750") == ("sz300750", "300750")
    assert normalize_symbol("688808") == ("sh688808", "688808")


# --------------------------------------------------- 取数入口必须自己归一代码

class _EmptyCursor:
    """只记参数、不返回任何行的游标（模拟「这只票查不到日线」）。"""

    def __init__(self) -> None:
        self.params: dict | None = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.params = params

    def fetchall(self):
        return []


class _EmptyConn:
    def __init__(self) -> None:
        self.cursor_obj = _EmptyCursor()

    def cursor(self):
        return self.cursor_obj

    def close(self):
        return None


def test_load_target_series_normalizes_bare_code(monkeypatch):
    """裸代码也要能查：库里的 ``symbol`` 带 sh/sz 前缀。

    回归 2026-12-06：股票推荐把筛选结果里的裸代码直接喂进来，查不到日线，
    于是每一条推荐的分数都是 NULL（页面上全是「—」），而且只在 logger.info
    里留一行，从外面看不出来。
    """
    from src.modules.market.fork_analog import service as analog_service
    from src.modules.market.fork_screen import repository as repo

    conn = _EmptyConn()
    monkeypatch.setattr(analog_service.fork_market, "_connect", lambda: conn)
    monkeypatch.setattr(analog_service, "latest_trade_date", lambda: _dt.date(2026, 12, 4))
    monkeypatch.setattr(repo, "_tuple_cursor", lambda _conn: conn.cursor_obj)

    with pytest.raises(AnalogError) as excinfo:
        analog_service.load_target_series("300854")

    # 查询参数里是归一后的代码，报错文案也是归一后的
    assert conn.cursor_obj.params["symbols"] == ("sz300854",)
    assert "sz300854" in str(excinfo.value)
