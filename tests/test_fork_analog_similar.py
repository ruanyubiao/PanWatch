"""相似 K 线（用户 2026-12-16 第 2 条）的形状判定测试（不碰数据库）。"""

from __future__ import annotations

import datetime as _dt
from array import array

import pytest

from src.modules.market.fork_analog import similar
from src.modules.market.fork_infer.data import Dataset, StockData


def _stock(symbol: str, prices: list[float], *, volume: list[float] | None = None,
           turnover: list[float] | None = None, start: int = 0) -> StockData:
    stock = StockData(symbol=symbol, code=symbol[2:], name=f"名{symbol}")
    for i, price in enumerate(prices):
        stock.dates.append(start + i)
        stock.c_adj.append(price)
        stock.volume.append((volume or [1e6] * len(prices))[i])
        stock.turnover.append((turnover or [3.0] * len(prices))[i])
    return stock


def _dataset(stocks: list[StockData], days: int) -> Dataset:
    calendar = [_dt.date(2026, 1, 1) + _dt.timedelta(days=i) for i in range(days)]
    return Dataset(calendar=calendar, cal_index={d: i for i, d in enumerate(calendar)},
                    stocks={s.symbol: s for s in stocks})


def test_identical_shape_scores_one():
    """同形（缩放后一致）→ 相关 1。平移不变性也在这里：乘以常数等于 log 上加常数。"""
    base = [10.0, 10.5, 11.0, 10.8, 11.5, 12.0, 12.4, 12.1, 12.8, 13.0]
    scaled = [x * 3.7 for x in base]
    ds = _dataset(
        [
            _stock("sh600000", base),
            _stock("sh600001", scaled),
        ],
        days=10,
    )
    items = similar.find_similar(ds, "sh600000", 9, bars=10, min_sim=0.9)
    assert [it["symbol"] for it in items] == ["sh600001"]
    assert items[0]["sim"] == pytest.approx(1.0, abs=1e-6)
    assert items[0]["date"] == "2026-01-10"
    # 自己那只票的「截至日」窗口不出现
    assert all(it["symbol"] != "sh600000" for it in items)


def test_opposite_shape_is_not_a_match():
    up = [10.0, 10.4, 10.9, 11.5, 11.9, 12.4, 12.8, 13.1, 13.6, 14.0]
    down = list(reversed(up))
    ds = _dataset([_stock("sh600000", up), _stock("sh600002", down)], days=10)
    items = similar.find_similar(ds, "sh600000", 9, bars=10, min_sim=0.85)
    assert items == []


def test_gap_window_is_dropped():
    """10 天里缺一天 = 连不成一条曲线，这个候选窗口要作废（不是补 0 硬算）。"""
    shape = [10.0, 10.4, 10.9, 11.5, 11.9, 12.4, 12.8, 13.1, 13.6, 14.0]
    target = _stock("sh600000", shape)
    gappy = _stock("sh600003", shape[:5] + shape[6:])  # 缺第 6 根
    gappy.dates = array("i", [0, 1, 2, 3, 4, 6, 7, 8, 9])
    ds = _dataset([target, gappy], days=10)
    assert similar.find_similar(ds, "sh600000", 9, bars=10, min_sim=0.5) == []


def test_volume_and_turnover_take_part():
    """价格一样、量能完全反向的形状，综合相似度必须明显低于纯价格相关。"""
    price = [10.0, 10.4, 10.9, 11.5, 11.9, 12.4, 12.8, 13.1, 13.6, 14.0]
    vol_up = [1.0e6 * (1 + i * 0.1) for i in range(10)]
    vol_down = list(reversed(vol_up))
    ds = _dataset(
        [
            _stock("sh600000", price, volume=vol_up, turnover=[1.0 + i for i in range(10)]),
            _stock("sh600004", price, volume=vol_down, turnover=[10.0 - i for i in range(10)]),
        ],
        days=10,
    )
    hit = similar.find_similar(ds, "sh600000", 9, bars=10, min_sim=0.0)[0]
    assert hit["corr_p"] == pytest.approx(1.0, abs=1e-6)
    # 量取 log 之后不再是线性的，所以是「接近 -1」而不是正好 -1
    assert hit["corr_v"] < -0.95
    assert hit["sim"] < 0.7  # 价格全同、量能与换手反向 → 综合相似度被拉低


def test_target_curve_shape():
    ds = _dataset([_stock("sh600000", [10.0, 10.2, 10.4, 10.6, 10.8, 11.0, 11.2, 11.4, 11.6, 11.8])], days=10)
    curve = similar.target_curve(ds, "sh600000", 9, bars=10)
    assert curve["start"] == "2026-01-01"
    assert curve["date"] == "2026-01-10"
    assert len(curve["price"]) == 10
    assert curve["price"][0] == 0.0
    assert curve["price"][-1] == pytest.approx(18.0, abs=0.01)
