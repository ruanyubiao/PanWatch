"""大涨起涨点扫描：纯函数口径测试（不碰数据库）。"""

from __future__ import annotations

import datetime as _dt

import pytest

from scripts.rally_scan import (
    DEFAULT_START,
    before_start,
    find_rallies,
    is_beijing,
    tier_of,
)


def _rows(prices: list[float], *, mcap: float = 60e8) -> list[tuple]:
    start = _dt.date(2024, 1, 1)
    return [
        (start + _dt.timedelta(days=index), float(price), mcap)
        for index, price in enumerate(prices)
    ]


def _ramp(up: int, flat_tail: int = 0, base: float = 10.0, step: float = 0.5) -> list[float]:
    prices = [base] * 12
    for _ in range(up):
        prices.append(prices[-1] + step)
    prices += [prices[-1]] * (12 + flat_tail)
    return prices


def test_finds_a_plain_rally_and_marks_peak():
    """先跌出一个明确的谷底、再涨 95%：起涨点必须是那个谷底，不是窗口起点。"""
    prices = [20.0 - 0.5 * i for i in range(12)]   # 20.0 → 14.5 逐日下跌
    valley = prices[-1]
    for _ in range(20):
        prices.append(prices[-1] + 0.5)            # 14.5 → 24.5，+69%
    events = find_rallies(_rows(prices), gain=50.0, max_days=120, k=10)
    assert len(events) == 1
    event = events[0]
    assert event["start_index"] == 11              # 谷底那一根
    assert event["base_close"] == pytest.approx(valley)
    assert event["gain_pct"] == pytest.approx(68.97, abs=0.1)
    assert event["days"] == event["peak_index"] - event["start_index"]


def test_ignores_moves_below_threshold():
    prices = _ramp(5, base=10.0, step=0.5)  # +25%
    assert find_rallies(_rows(prices), gain=50.0) == []


def test_does_not_count_the_same_rally_twice():
    prices = _ramp(30)
    events = find_rallies(_rows(prices), gain=50.0, max_days=120, k=10)
    assert len(events) == 1


def test_valley_must_be_confirmed_on_the_right():
    """谷底在序列末尾（右侧不足 k 根）不能算 —— 那种谷底会随新数据后移，
    今天扫出来的事件明天就变了，条件也就不可复现。"""
    prices = [10.0] * 12
    for _ in range(20):
        prices.append(prices[-1] + 0.5)
    events = find_rallies(_rows(prices[: 12 + 5]), gain=50.0, max_days=120, k=10)
    assert events == []


def test_respects_max_days():
    """涨得太慢（超过 max_days 才达成 50%）不算一波。"""
    prices = [10.0] * 12
    for _ in range(60):
        prices.append(prices[-1] * 1.007)  # 60 天累计 +52%
    prices += [prices[-1]] * 12
    assert find_rallies(_rows(prices), gain=50.0, max_days=30, k=10) == []
    assert find_rallies(_rows(prices), gain=50.0, max_days=120, k=10)


@pytest.mark.parametrize(
    "symbol,code,expected",
    [
        ("bj430047", "430047", True),
        ("sh600519", "600519", False),
        ("sz300854", "300854", False),
        ("sh830799", "830799", True),   # 8 开头（新三板/北交所）
        ("sh920992", "920992", True),   # 920 段
    ],
)
def test_beijing_exclusion(symbol, code, expected):
    assert is_beijing(symbol, code) is expected


@pytest.mark.parametrize(
    "cap_yi,tier",
    [(30.0, "小盘"), (49.99, "小盘"), (50.0, "中盘"), (99.9, "中盘"),
     (100.0, "大盘"), (299.9, "大盘"), (300.0, "超大盘"), (None, None)],
)
def test_tier_boundaries(cap_yi, tier):
    assert tier_of(cap_yi) == tier


# ---------------------------------------------------------------- 2026-12-08 新增字段


def _rows5(prices: list[float], *, mcap: float = 60e8, one_word: set[int] | None = None) -> list[tuple]:
    """带 high/low 的 5 列行；``one_word`` 里的下标是「一字板」（high == low）。"""
    one_word = one_word or set()
    start = _dt.date(2024, 1, 1)
    rows = []
    for index, price in enumerate(prices):
        day = start + _dt.timedelta(days=index)
        if index in one_word:
            rows.append((day, float(price), mcap, float(price), float(price)))
        else:
            rows.append((day, float(price), mcap, float(price) * 1.01, float(price) * 0.99))
    return rows


def _dip_then_ramp() -> list[float]:
    prices = [20.0 - 0.5 * index for index in range(12)]  # 20.0 → 14.5
    for _ in range(20):
        prices.append(prices[-1] + 0.5)                   # 14.5 → 24.5
    return prices


def test_days_to_50_counts_from_valley_not_peak():
    """days 是「到峰值」，days_to_50 是「首次涨够 50%」，两者必须分开。"""
    event = find_rallies(_rows(_dip_then_ramp()), gain=50.0, max_days=120, k=10)[0]
    assert event["days"] == 20          # 到峰值
    assert event["days_to_50"] == 15    # 14.5 → 21.75 要用 15 根
    assert event["days_to_50"] < event["days"]


def test_pre_drawdown_measures_the_drop_before_the_rally():
    """谷底相对前 60 根最高收盘的跌幅：20.0 → 14.5 是 −27.5%。"""
    event = find_rallies(_rows(_dip_then_ramp()), gain=50.0, k=10, pre_window=60)[0]
    assert event["pre_dd_pct"] == pytest.approx(-27.5, abs=0.05)


def test_max_drawdown_is_zero_on_a_monotone_ramp_and_positive_with_a_dip():
    event = find_rallies(_rows(_dip_then_ramp()), gain=50.0, k=10)[0]
    assert event["max_dd_pct"] == pytest.approx(0.0, abs=0.01)

    prices = [20.0 - 0.5 * index for index in range(12)]
    for step in (0.5, 0.5, 0.5, 0.5, 0.5, -1.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5,
                 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5):
        prices.append(prices[-1] + step)
    event = find_rallies(_rows(prices), gain=50.0, k=10)[0]
    assert event["max_dd_pct"] > 0


def test_buyable_flags_one_word_limit_up_day_after_valley():
    """谷底次日一字板（high == low）买不进，必须标 0，不能当成正常起涨。"""
    rows = _rows5(_dip_then_ramp(), one_word={12})
    assert find_rallies(rows, gain=50.0, k=10)[0]["buyable"] == 0
    rows = _rows5(_dip_then_ramp())
    assert find_rallies(rows, gain=50.0, k=10)[0]["buyable"] == 1


def test_buyable_is_none_when_rows_have_no_high_low():
    """老的三列行不知道 high/low，返回 None（未知），绝不猜成 1。"""
    event = find_rallies(_rows(_dip_then_ramp()), gain=50.0, k=10)[0]
    assert event["buyable"] is None



def _seq_map(rows, *, extra: int = 0, after: int = 0) -> dict:
    """造一份日历序号：在 ``after`` 之后插入 ``extra`` 个「本该交易但该票没记录」的日子。"""
    return {
        row[0]: index + (extra if index > after else 0)
        for index, row in enumerate(rows)
    }


def test_halt_days_is_none_without_calendar():
    """没给交易日历就算不出停牌，返回 None —— 不能静默当成 0（0 会被读成「没停牌」）。"""
    event = find_rallies(_rows(_dip_then_ramp()), gain=50.0, k=10)[0]
    assert event["halt_days"] is None


def test_halt_days_counts_missing_trading_days_up_to_the_target():
    """日历里多出 3 个交易日、而该票没有记录 → 这段里停牌 3 天。"""
    rows = _rows(_dip_then_ramp())
    assert find_rallies(rows, gain=50.0, k=10, seq_map=_seq_map(rows))[0]["halt_days"] == 0
    start = find_rallies(rows, gain=50.0, k=10)[0]["start_index"]
    event = find_rallies(rows, gain=50.0, k=10, seq_map=_seq_map(rows, extra=3, after=start))[0]
    assert event["halt_days"] == 3


def test_halt_days_ignores_suspensions_before_the_valley():
    """谷底之前的停牌不属于这一波，不能算进来。"""
    rows = _rows(_dip_then_ramp())
    shifted = {row[0]: index + (5 if index < 5 else 0) for index, row in enumerate(rows)}
    assert find_rallies(rows, gain=50.0, k=10, seq_map=shifted)[0]["halt_days"] == 0


def test_load_calendar_accepts_dict_rows():
    """行情库连接是 DictCursor，日历必须能吃 dict 行 —— 否则会静默返回空日历。"""
    from scripts.rally_scan import _load_calendar

    class _Cur:
        def execute(self, sql):
            pass

        def fetchall(self):
            return [
                {"trade_date": _dt.date(2024, 1, 2), "seq": 1},
                {"trade_date": _dt.date(2024, 1, 3), "seq": 2},
            ]

        def close(self):
            pass

    class _Conn:
        def cursor(self):
            return _Cur()

    seq_map = _load_calendar(_Conn())
    assert seq_map[_dt.date(2024, 1, 2)] == 1
    assert seq_map["2024-01-03"] == 2


def test_default_gain_is_100_and_listed_filter_is_250():
    """默认门槛 2026-12-15 改成 100%（用户要求），新股阶段 250 个交易日。"""
    from scripts import rally_scan

    assert rally_scan.DEFAULT_GAIN == 100.0
    assert rally_scan.DEFAULT_MIN_LISTED_DAYS == 250


def test_since_listing_counts_trading_days():
    from scripts.rally_scan import _since_listing

    seq = {_dt.date(2024, 1, 2): 1, _dt.date(2024, 1, 3): 2, _dt.date(2024, 1, 4): 3,
           "2024-01-02": 1, "2024-01-03": 2, "2024-01-04": 3}
    assert _since_listing(seq, _dt.date(2024, 1, 2), _dt.date(2024, 1, 4)) == 2
    assert _since_listing(seq, "2024-01-02", "2024-01-03") == 1
    assert _since_listing(None, _dt.date(2024, 1, 2), _dt.date(2024, 1, 4)) is None
    assert _since_listing(seq, _dt.date(2020, 1, 1), _dt.date(2024, 1, 4)) is None


def test_new_listing_events_are_skipped():
    """上市不足 250 个交易日的事件不进集合：同一段行情，把首个日期挪到窗口中间就没了。"""
    from scripts.rally_scan import _since_listing

    prices = [20.0 - 0.5 * i for i in range(12)]
    for _ in range(20):
        prices.append(prices[-1] + 0.5)
    rows = _rows(prices)
    events = find_rallies(rows, gain=50.0, max_days=120, k=10)
    assert len(events) == 1
    # 日历：每天连续（seq = 下标），谷底在第 11 根 → 距首日 11 天 < 250
    seq = {row[0]: index + 1 for index, row in enumerate(rows)}
    gap = _since_listing(seq, rows[0][0], events[0]["start_date"])
    assert gap == events[0]["start_index"]
    assert gap < 250


def test_before_start_filters_events_before_floor():
    """扫描起点：早于 floor 的起涨日不记录；floor 为空表示不限。"""
    assert before_start(_dt.date(2015, 12, 31), "2016-01-04") is True
    assert before_start(_dt.date(2016, 1, 4), "2016-01-04") is False
    assert before_start("2016-01-05 00:00:00", "2016-01-04") is False
    assert before_start(_dt.date(1992, 5, 20), None) is False
    assert before_start(_dt.date(1992, 5, 20), "") is False


def test_default_start_is_analysis_floor():
    """默认起点必须与条件评分同源（analysis_floor），不能各写一个日期。"""
    from src.modules.market.fork_screen.floor import ANALYSIS_FLOOR_ISO

    assert DEFAULT_START == ANALYSIS_FLOOR_ISO == "2016-01-04"
