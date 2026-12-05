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
