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


def _series_pattern(pattern: str) -> StockSeries:
    """按 'B'（阳）/ 'S'（阴）/ 'F'（平）逐根造日线，用来钉住阴阳线计数窗口。"""
    start = _dt.date(2026, 1, 1)
    bars: list[Bar] = []
    extras = BarExtras.empty_for(
        frozenset({"volume", "amount", "turnover_rate", "total_market_cap"})
    )
    assert extras is not None
    close = 10.0
    for index, kind in enumerate(pattern):
        open_ = close
        if kind == "B":
            close = open_ * 1.01
        elif kind == "S":
            close = open_ * 0.99
        else:
            close = open_
        bars.append(
            Bar(
                trade_date=start + _dt.timedelta(days=index),
                open=open_,
                close=close,
                pre_close=open_,
                c_adj=close,
            )
        )
        extras.traded.append(1)
        extras.volume.append(5e6)
        extras.amount.append(8e7)
        extras.turnover.append(3.0)
        extras.mcap.append(60e8)
    return StockSeries.build("sh600000", bars, extras)


def test_candle_span_counts_the_same_bars_as_the_condition():
    """阴阳线计数必须覆盖整个统计窗口（含 asof 那根），否则条件会选不中自己。

    ``more_bullish_candles(n=1, m=0)`` 求值时遍历 D[1..W] 共 W 根；生成侧原来只数
    ``bars[:-1]``（W-1 根）。最后一根是阴线时 15:14 会翻成 15:15，条件为假，
    自检直接抛「选不中自己」——这正是 1678 条大涨事件被判无效的原因。
    """
    tie = features.build_request(_series_pattern("B" * 15 + "S" * 15), 30)
    names = _names(tie.request)
    assert "more_bullish_candles" not in names
    assert "more_bearish_candles" not in names
    assert "candles" in tie.skipped  # 平局不写，两个严格不等式都不成立

    # 最后一根是阳线、与前面 14:15 的方向相反：整窗 15:15 平局 → 同样要跳过
    tie2 = features.build_request(_series_pattern("S" * 15 + "B" * 15), 30)
    assert "more_bullish_candles" not in _names(tie2.request)
    assert "more_bearish_candles" not in _names(tie2.request)

    # 非平局：整窗 16:14 → 照常写阳线多于
    clear = features.build_request(_series_pattern("B" * 16 + "S" * 14), 30)
    assert "more_bullish_candles" in _names(clear.request)
    assert clear.values["candles"] == 2.0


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


# ---- 市值分档（用户 2026-12-07：不再用「实测值 ±50%」，改成四档固定区间）

#: 档位 → (下界, 上界)，与 fork_screen.tiers.TIERS 同源；下界在开区间里要 -1e-6
TIER_CASES = [
    (30e8, "小盘", 0.0, 50.0),
    (50e8, "中盘", 50.0, 100.0),      # 下界含：正好 50 亿进中盘
    (60e8, "中盘", 50.0, 100.0),
    (150e8, "大盘", 100.0, 300.0),
    (200e8, "大盘", 100.0, 300.0),
    (300e8, "超大盘", 300.0, 1e6),    # 上界无：1e6 兜底
    (400e8, "超大盘", 300.0, 1e6),
]


def _cap_node(request: dict) -> dict:
    for child in request["rule"]["children"]:
        if child["name"] == "market_cap_single":
            return child["params"]
    raise AssertionError("没有生成 market_cap_single")


@pytest.mark.parametrize("mcap_yuan,tier,low,high", TIER_CASES)
def test_market_cap_uses_fixed_tier_band(mcap_yuan, tier, low, high):
    """市值条件必须落在档位边界上，而不是跟着这只票的实测值浮动。"""
    generated = features.build_request(_series(mcap=mcap_yuan), 30)
    assert generated.tier == tier
    params = _cap_node(generated.request)
    if low > 0:
        assert params["min"] == pytest.approx(low - 1e-6)
    else:
        assert params["min"] == 0.0
    assert params["max"] == pytest.approx(high)
    # 实测值必须仍然被这条条件选中（否则自检会抛错，这里顺带把边界钉死）
    # 档位是「下界含、上界不含」：正好 50 亿属于中盘，所以这边是 <=
    assert low <= mcap_yuan / 1e8 < high


def test_tier_band_is_identical_within_a_tier():
    """同档里市值差很远的票，生成的市值条件必须逐字相同。

    这正是修掉「离群值把带宽拉宽/拉窄、样本量塌成个位数」的那条：
    原来 646 亿的票取 ±50% 得到 323~969 亿，历史里几乎无同类。
    """
    a = _cap_node(features.build_request(_series(mcap=55e8), 30).request)
    b = _cap_node(features.build_request(_series(mcap=95e8), 30).request)
    assert a == b
    assert a["min"] == pytest.approx(50.0 - 1e-6)
    assert a["max"] == pytest.approx(100.0)


def test_tier_boundary_does_not_fall_into_a_gap():
    """正好等于边界的票不能「哪一档都不属于」—— 开区间必须把下界包进来。"""
    for cap_yi in (50.0, 100.0, 300.0):
        generated = features.build_request(_series(mcap=cap_yi * 1e8), 30)
        assert generated.tier is not None
        params = _cap_node(generated.request)
        assert params["min"] < cap_yi < params["max"]
