"""大涨起涨点扫描：纯函数口径测试（不碰数据库）。"""

from __future__ import annotations

import datetime as _dt

import pytest

from scripts.rally_scan import find_rallies, is_beijing, tier_of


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
    [(30.0, "小盘"), (49.99, "小盘"), (50.0, "中盘"), (149.9, "中盘"),
     (150.0, "大盘"), (299.9, "大盘"), (300.0, "超大盘"), (None, None)],
)
def test_tier_boundaries(cap_yi, tier):
    assert tier_of(cap_yi) == tier
