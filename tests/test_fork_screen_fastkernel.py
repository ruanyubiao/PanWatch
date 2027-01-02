"""向量化内核（fastkernel + fastscore）与 ``score_batch`` 的逐位一致。

为什么必须钉住
--------------
``fastkernel`` 把「每个 (股票 × 评估日 × 条件) 都跑一遍 Python 循环」换成了 numpy
矩阵运算。它算得快不是重点，重点是它必须和标量路径给出**完全一样**的数：

* 生产上 ``RALLY_FAST_KERNEL=1`` 默认走内核，四万条条件的分都出自这里；
* 一旦某处差一点（NaN 传播、6 位取整、求和顺序、复权列取错），p / W / L / E /
  分数就会悄悄偏，程序不报错，只是整批条件的分都错了；
* 所以「内核 vs 批量」不是性能测试，是等价性契约。

这组用例不碰数据库：面板全部手工构造，含一只**停牌断档**的股票（本地下标与全局
日历下标不一致，是最容易写错 `_gather` / `_scatter` 的地方）。
"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pytest

from src.modules.market.fork_infer.data import Dataset, StockData
from src.modules.market.fork_screen import fastkernel, fastscore, scoring
from src.modules.market.fork_screen.evaluator import compile_rule
from src.modules.market.fork_screen.models import ScreenRequest

ALL_MARKETS = ["sh", "sz", "cyb", "kcb"]
DAYS = 140

#: 这些字段必须逐位相同（后面用集合断言兜住「漏比字段」）
FIELDS = (
    "score", "score_abs", "win_rate", "avg_win", "avg_loss", "expectancy",
    "wins", "resolved", "win_base", "win_ci_low", "win_ci_high",
    "excess", "mean_hit", "mean_pool", "t", "signals", "days_hit", "days",
    "days_with_baseline", "horizon", "cost", "mode", "by_tier",
)


# --------------------------------------------------------------------------- #
# 面板构造
# --------------------------------------------------------------------------- #
def _lcg(seed: int):
    """确定性伪随机（不用 random，避免有人换全局种子影响别的用例）。"""
    state = seed & 0x7FFFFFFF

    def nxt() -> float:
        nonlocal state
        state = (1103515245 * state + 12345) % (2 ** 31)
        return state / (2 ** 31)

    return nxt


def make_stock(symbol: str, *, board: str = "sh", seed: int = 7,
               drift: float = 0.0006, vol: float = 0.022, mcap: float = 60e8,
               is_st: bool = False, skip: tuple[int, ...] = ()) -> StockData:
    """一只带随机游走的股票；``skip`` 里的日历下标视为停牌（不落 K 线）。"""
    stock = StockData(symbol=symbol, code=symbol[-6:], name=f"测试{symbol}",
                      board=board, is_st=is_st)
    rand = _lcg(seed)
    price = 10.0
    for day in range(DAYS):
        prev = price
        step = drift + (rand() - 0.5) * 2.0 * vol
        price = max(1.0, price * (1.0 + step))
        if day in skip:
            continue
        stock.dates.append(day)
        stock.open.append(prev * (1.0 + (rand() - 0.5) * 0.012))
        stock.close.append(price)
        stock.high.append(max(prev, price) * (1.0 + 0.01 * rand()))
        stock.low.append(min(prev, price) * (1.0 - 0.01 * rand()))
        stock.pre_close.append(prev)
        stock.c_adj.append(price)
        stock.open_adj.append(prev * 1.001)
        stock.high_adj.append(max(prev, price) * 1.008)
        stock.low_adj.append(min(prev, price) * 0.992)
        volume = 1e6 * (0.5 + rand() * 2.0)
        stock.volume.append(volume)
        stock.amount.append(volume * price)
        stock.turnover.append(0.5 + rand() * 4.0)
        stock.mcap.append(mcap * (price / 10.0))
    return stock


def make_dataset(stocks: list[StockData]) -> Dataset:
    calendar = [dt.date(2024, 1, 1) + dt.timedelta(days=index) for index in range(DAYS)]
    return Dataset(calendar=calendar,
                   cal_index={day: index for index, day in enumerate(calendar)},
                   stocks={stock.symbol: stock for stock in stocks})


def sample_dataset() -> Dataset:
    """七只票，方向、波动、市值、板块都不同 —— 让条件有命中也有落空。"""
    return make_dataset([
        make_stock("sh600001", board="sh", seed=11, drift=0.0016, vol=0.020),
        make_stock("sh600002", board="sh", seed=23, drift=-0.0010, vol=0.026),
        make_stock("sz000003", board="sz", seed=37, drift=0.0004, vol=0.030,
                   mcap=35e8, skip=(50, 51, 52, 53, 54)),   # 停牌断档
        make_stock("sz000004", board="sz", seed=41, drift=0.0009, vol=0.018,
                   mcap=180e8),
        make_stock("sz300005", board="cyb", seed=53, drift=0.0020, vol=0.035),
        make_stock("sh688006", board="kcb", seed=67, drift=-0.0004, vol=0.024,
                   mcap=420e8),
        make_stock("sh600007", board="sh", seed=71, drift=0.0002, vol=0.021,
                   is_st=True, mcap=25e8),
    ])


# --------------------------------------------------------------------------- #
# 请求
# --------------------------------------------------------------------------- #
def group(*nodes: dict, operator: str = "AND") -> dict:
    return {"type": "group", "operator": operator, "children": list(nodes)}


def cond(name: str, **params) -> dict:
    return {"type": "condition", "name": name, "params": params}


def make_request(rule: dict, trading_days: int = 30) -> ScreenRequest:
    return ScreenRequest.model_validate({
        "trading_days": trading_days,
        "markets": ALL_MARKETS,
        "include_st": True,
        "rule": rule,
    })


#: 覆盖内核支持的全部条件族；每条都单独占一个请求（错位就会被发现）
CASES: tuple[tuple[str, dict, int], ...] = (
    ("涨跌幅 单日", group(cond("change_pct", n=1, min=-3.0, max=3.0)), 30),
    ("涨跌幅 区间", group(cond("change_pct_span", n=1, m=5, min=-8.0, max=8.0)), 30),
    ("涨跌幅 全满足", group(cond("change_pct_all", n=1, m=3, min=-9.0, max=9.0)), 30),
    ("涨跌幅 任一", group(cond("change_pct_any", n=1, m=5, min=2.0, max=90.0)), 30),
    ("换手 单日", group(cond("turnover_single", n=1, min=0.5, max=4.0)), 30),
    ("换手 区间", group(cond("turnover_span", n=1, m=5, min=1.0, max=20.0)), 30),
    ("成交量 单日", group(cond("volume_single", n=1, min=0.3, max=4.0)), 30),
    ("成交量 全满足", group(cond("volume_all", n=1, m=3, min=0.1, max=9.0)), 30),
    ("成交额 区间", group(cond("amount_span", n=1, m=5, min=0.05, max=5.0)), 30),
    ("成交额 任一", group(cond("amount_any", n=1, m=5, min=0.2, max=99.0)), 30),
    ("量比 单日", group(cond("vol_ratio_single", n=1, window=4, min=0.3, max=3.0)), 30),
    ("量比 区间均值", group(cond("vol_ratio_avg", n=1, m=5, window=5,
                                 min=0.3, max=3.0)), 30),
    ("量比 全满足", group(cond("vol_ratio_all", n=1, m=3, window=6,
                               min=0.2, max=5.0)), 30),
    ("市值 单日区间", group(cond("market_cap_single", n=1, min=20.0, max=200.0)), 30),
    ("市值 全满足", group(cond("market_cap_all", n=1, m=3, min=10.0, max=600.0)), 30),
    ("市值 阈值", group(cond("market_cap", n=1, op="lt", value=150.0)), 30),
    ("均线多头", group(cond("ma_bullish", periods=[5, 10], n=1)), 30),
    ("均线空头", group(cond("ma_bearish", periods=[5, 10, 20], n=2)), 30),
    ("阳线多于", group(cond("more_bullish_candles", n=1, m=5)), 30),
    ("阴线多于", group(cond("more_bearish_candles", n=2, m=6)), 30),
    ("OR 组", group(cond("change_pct", n=1, min=1.0, max=90.0),
                    cond("market_cap", n=1, op="gte", value=100.0), operator="OR"), 30),
    ("OR 里套 AND", group(group(cond("change_pct", n=1, min=-2.0, max=4.0),
                                cond("turnover_single", n=1, min=0.5, max=6.0)),
                          cond("ma_bullish", periods=[5, 10], n=1), operator="OR"), 30),
    ("统计窗口 10", group(cond("change_pct_span", n=1, m=4, min=-6.0, max=6.0)), 10),
    ("统计窗口 60", group(cond("vol_ratio_avg", n=1, m=10, window=5,
                               min=0.2, max=4.0)), 60),
)


def _same(label: str, batch: dict, fast: dict) -> None:
    """逐字段比对；不一致时把名字和两边的值一起打出来（否则四万条里没法定位）。"""
    assert set(batch) == set(fast), f"{label}: 返回字段不一致 {set(batch) ^ set(fast)}"
    for key in FIELDS:
        left, right = batch[key], fast[key]
        assert left == right, f"{label}: 字段 {key} 不一致：批量 {left!r} != 内核 {right!r}"


# --------------------------------------------------------------------------- #
# 等价性
# --------------------------------------------------------------------------- #
def test_内核与批量逐位相同_覆盖全部已支持条件():
    """同一批条件，两条路径的每个字段都必须一样。"""
    dataset = sample_dataset()
    days = scoring.usable_days(dataset)[::2]
    requests = [make_request(rule, trading_days) for _label, rule, trading_days in CASES]

    batch = scoring.score_batch(requests, dataset, days)
    panel = fastkernel.FastPanel.build(dataset, requests[0].markets,
                                       requests[0].include_st)
    fast = fastscore.score_fast(requests, panel, days)

    assert len(fast) == len(batch) == len(CASES)
    for (label, _rule, _td), one, many in zip(CASES, fast, batch):
        _same(label, many, one)


def test_每条条件都要有命中_否则比对没有意义():
    """全部落空或全部命中时，两边「恰好相等」也可能掩盖真实差异。"""
    dataset = sample_dataset()
    days = scoring.usable_days(dataset)[::2]
    requests = [make_request(rule, td) for _label, rule, td in CASES]
    batch = scoring.score_batch(requests, dataset, days)
    resolved = [item["resolved"] for item in batch]
    assert any(0 < value < len(days) * 4 for value in resolved), "没有任何一条是部分命中"
    assert max(resolved) > 0, "全部条件都零命中，等价性断言没有约束力"


def test_带基准与全池胜率时也逐位相同():
    """``excess`` / ``t`` / ``days_with_baseline`` / ``win_base`` 走的是另一条分支。"""
    dataset = sample_dataset()
    days = scoring.usable_days(dataset)[::2]
    requests = [make_request(rule, td) for _label, rule, td in CASES[:8]]

    # 手工构造基准：取每天全池的「上涨占比」当参考值，形状与 build_baseline 一致
    baseline = scoring.Baseline(markets=tuple(ALL_MARKETS), include_st=True)
    pool_win: dict[int, float] = {}
    for day in days:
        gains = []
        for stock in dataset.stocks.values():
            pos = stock.position(day)
            if pos is None:
                continue
            value = scoring.forward_gain(stock, pos, day, len(dataset.calendar))
            if value is not None:
                gains.append(value)
        if gains:
            total = sum(gains)
            baseline.raw[day] = total / len(gains)
            baseline.trimmed[day] = scoring.trimmed_mean(gains) or 0.0
            baseline.counts[day] = len(gains)
            pool_win[day] = sum(1 for value in gains if value > 0) / len(gains)

    batch = scoring.score_batch(requests, dataset, days,
                               baseline=baseline, pool_win=pool_win)
    panel = fastkernel.FastPanel.build(dataset, requests[0].markets,
                                       requests[0].include_st)
    fast = fastscore.score_fast(requests, panel, days,
                               baseline=baseline, pool_win=pool_win)

    for (label, _rule, _td), one, many in zip(CASES[:8], fast, batch):
        _same(label, many, one)
    assert any(item["excess"] is not None for item in batch), "基准没生效，比对没有约束力"
    assert any(item["win_base"] is not None for item in batch), "全池胜率没生效"


def test_停牌断档的股票也要一致():
    """本地下标与全局日历下标不一致时最容易取错列 —— 单独钉一只票。

    区间平均量比（``vol_ratio_avg``）曾经在这里错过两次：一次把停牌日当「跳过」
    （多出命中），一次要求区间内每天都算得出量比（少掉命中）。两条都放进来。
    """
    stock = make_stock("sz000003", board="sz", seed=37, drift=0.0012,
                       skip=(50, 51, 52, 53, 54))
    dataset = make_dataset([stock])
    days = scoring.usable_days(dataset)[::2]
    requests = [make_request(group(cond("change_pct", n=1, min=0.0, max=90.0))),
                make_request(group(cond("turnover_span", n=1, m=5, min=0.0, max=99.0))),
                make_request(group(cond("ma_bullish", periods=[5, 10], n=1))),
                make_request(group(cond("vol_ratio_avg", n=1, m=5, window=5,
                                        min=0.0, max=99.0))),
                make_request(group(cond("vol_ratio_all", n=1, m=5, window=5,
                                        min=0.0, max=99.0)))]

    batch = scoring.score_batch(requests, dataset, days)
    panel = fastkernel.FastPanel.build(dataset, requests[0].markets,
                                       requests[0].include_st)
    fast = fastscore.score_fast(requests, panel, days)
    for index, (one, many) in enumerate(zip(fast, batch)):
        _same(f"断档#{index}", many, one)
    assert batch[0]["resolved"] > 0

    # 断档后的 5 天：区间跨过停牌日，两条路径都必须判否（不是「少算几天照算」）
    day_array = np.asarray(days, dtype=np.int64)
    mask = fastkernel.evaluate(panel, compile_rule(requests[3]), day_array,
                               int(requests[3].trading_days))
    crossing = [(di, day) for di, day in enumerate(days) if 55 <= day <= 59]
    assert crossing, "采样点没覆盖停牌窗口，这条断言没有约束力"
    for di, day in crossing:
        assert not mask[0, di], f"停牌断档后第 {day} 天仍被判命中"


def test_只要有一条条件不覆盖就整条退回():
    """含未覆盖条件时必须抛 ``Unsupported`` —— 生产上整批退回标量，绝不半对半错。"""
    dataset = sample_dataset()
    days = scoring.usable_days(dataset)[::2]
    supported = make_request(group(cond("change_pct", n=1, min=0.0, max=90.0)))
    # consecutive_rising 不在内核覆盖面内（box 同理）
    uncovered = make_request(group(cond("consecutive_rising", days=2, start=1)))
    panel = fastkernel.FastPanel.build(dataset, supported.markets, supported.include_st)

    assert fastscore.score_fast([supported], panel, days)

    with pytest.raises(fastkernel.Unsupported):
        fastscore.score_fast([supported, uncovered], panel, days)


def test_supports_与求值覆盖面一致():
    """``supports`` 说支持却求值抛错，会导致整批莫名退回（慢但不算错）；反之更糟。"""
    dataset = sample_dataset()
    days = scoring.usable_days(dataset)[::2]
    panel = fastkernel.FastPanel.build(dataset, ALL_MARKETS, True)
    day_array = np.asarray(days, dtype=np.int64)
    for label, rule, trading_days in CASES:
        compiled = compile_rule(make_request(rule, trading_days))
        assert fastkernel.supports(compiled), f"{label}: supports 说覆盖不到"
        fastkernel.evaluate(panel, compiled, day_array, trading_days)


def test_空请求返回空():
    dataset = sample_dataset()
    panel = fastkernel.FastPanel.build(dataset, ALL_MARKETS, True)
    assert fastscore.score_fast([], panel, [0]) == []
