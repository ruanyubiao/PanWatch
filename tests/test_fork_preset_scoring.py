"""条件评分（新口径）的回归：20 日最高价、次日开盘入场、同日基准、超额分。

全部不碰 MySQL —— ``Dataset`` 手工构造，规则用真的 ``fork_screen`` 求值器跑。
"""

from __future__ import annotations

import datetime as dt

from src.modules.market.fork_infer.data import Dataset, StockData
from src.modules.market.fork_screen import scoring
from src.modules.market.fork_screen.models import ScreenRequest

ALL_MARKETS = ["sh", "sz", "cyb", "kcb"]
DAYS = 60


def make_dataset(stocks: list[StockData], days: int = DAYS) -> Dataset:
    calendar = [dt.date(2024, 1, 1) + dt.timedelta(days=index) for index in range(days)]
    return Dataset(calendar=calendar,
                   cal_index={day: index for index, day in enumerate(calendar)},
                   stocks={stock.symbol: stock for stock in stocks})


def make_stock(symbol: str, *, step: float = 0.01, start: float = 10.0,
               board: str = "sh", is_st: bool = False, days: int = DAYS,
               high_factor: float = 1.02, spike: tuple[int, float] | None = None,
               suspend: range | None = None) -> StockData:
    """每天按 ``step`` 复利走；``spike`` = (全局日, 最高价倍数) 造一根异常上影。"""
    stock = StockData(symbol=symbol, code=symbol[-6:], name=("ST" if is_st else "") + f"测试{symbol}",
                      board=board, is_st=is_st)
    price = start
    prev = start
    for index in range(days):
        if suspend is not None and index in suspend:
            continue
        price = price * (1.0 + step)
        high = price * high_factor
        if spike is not None and index == spike[0]:
            high = price * spike[1]
        stock.dates.append(index)
        stock.open.append(price * 0.99)
        stock.close.append(price)
        stock.high.append(high)
        stock.pre_close.append(prev)
        prev = price
        stock.c_adj.append(price)
        stock.open_adj.append(price * 0.99)
        stock.high_adj.append(high)
        stock.volume.append(1e6)
        stock.amount.append(1e8)
        stock.turnover.append(1.0)
        stock.mcap.append(50e8)
    return stock


def make_request(rule: dict, *, include_st: bool = True, markets: list[str] | None = None) -> ScreenRequest:
    return ScreenRequest.model_validate({
        "trading_days": 5,
        "markets": markets or ALL_MARKETS,
        "include_st": include_st,
        "rule": rule,
    })


def wide_rule() -> dict:
    """几乎全中的条件，用来验证「命中 = 全池」时分数应当为 0。"""
    return {"type": "group", "operator": "AND", "children": [
        {"type": "condition", "name": "change_pct", "params": {"n": 1, "min": -90.0, "max": 90.0}},
    ]}


def rising_only_rule() -> dict:
    return {"type": "group", "operator": "AND", "children": [
        {"type": "condition", "name": "consecutive_rising", "params": {"days": 2, "start": 1}},
    ]}


# --------------------------------------------------------------------------- #
# 单笔收益口径
# --------------------------------------------------------------------------- #
def test_入场用次日开盘而不是当日收盘():
    stock = make_stock("sh600001", step=0.01)
    dataset = make_dataset([stock])
    day = 10
    pos = stock.position(day)
    gain = scoring.forward_gain(stock, pos, day, DAYS, cost=0.0)
    entry = stock.open_adj[pos + 1]
    best = max(stock.high_adj[pos + 1: day + scoring.H + 1])
    assert gain is not None
    assert abs(gain - (best / entry - 1.0)) < 1e-9
    # 用当日收盘入场会得到另一个数（证明没有偷偷用 D0 收盘）
    wrong = best / stock.c_adj[pos] - 1.0
    assert abs(gain - wrong) > 1e-4


def test_涨幅取窗口内盘中最高价而不是收盘():
    # 收盘每天只涨 0.5%，但第 20 天有一根 +30% 的上影
    stock = make_stock("sh600002", step=0.005, spike=(30, 1.30))
    dataset = make_dataset([stock])
    day = 10
    pos = stock.position(day)
    gain = scoring.forward_gain(stock, pos, day, DAYS, cost=0.0)
    entry = stock.open_adj[pos + 1]
    assert gain is not None
    assert abs(gain - (stock.high_adj[30] / entry - 1.0)) < 1e-9
    # 只看收盘的话会明显更小
    assert gain > (max(stock.c_adj[pos + 1: 31]) / entry - 1.0) + 0.05


def test_不扣往返成本():
    # 2026-11-30 用户要求不扣成本：COST 恒为 0，涨幅就是纯涨幅
    assert scoring.COST == 0.0
    stock = make_stock("sh600003", step=0.01)
    day = 10
    pos = stock.position(day)
    assert pos is not None
    gain = scoring.forward_gain(stock, pos, day, DAYS)
    entry = stock.open_adj[pos + 1]
    assert gain is not None
    assert abs(gain - (stock.high_adj[30] / entry - 1.0)) < 1e-9


def test_窗口留不下完整20日时返回None():
    stock = make_stock("sh600004", step=0.01)
    dataset = make_dataset([stock])
    last = DAYS - 5
    pos = stock.position(last)
    assert scoring.forward_gain(stock, pos, last, DAYS) is None


def test_长期停牌返回None():
    # 第 11 天起停牌 44 天：次日拿不到可成交价
    stock = make_stock("sh600005", step=0.01, suspend=range(11, 55))
    dataset = make_dataset([stock])
    pos = stock.position(10)
    assert pos is not None
    assert scoring.forward_gain(stock, pos, 10, DAYS) is None


# --------------------------------------------------------------------------- #
# 统计量
# --------------------------------------------------------------------------- #
def test_截尾均值去掉两端极值():
    values = [0.0] * 20 + [10.0]
    assert abs(scoring.trimmed_mean(values) - 0.0) < 1e-12
    assert scoring.trimmed_mean([]) is None


def test_t值样本不足返回None():
    assert scoring.t_stat([1.0, 2.0]) is None
    assert scoring.t_stat([1.0] * 10) is None  # 方差为 0，判不了


# --------------------------------------------------------------------------- #
# 基准与分数
# --------------------------------------------------------------------------- #
def test_分数是期望值而不是最高价涨幅():
    # 无条件（全池）时命中就等于全池：分数只看「每笔平均拿到多少」，不看摸到过多高
    stocks = [make_stock(f"sh6001{index:02d}", step=0.01) for index in range(6)]
    dataset = make_dataset(stocks)
    days = scoring.usable_days(dataset)
    base = scoring.build_baseline(dataset, days, markets=ALL_MARKETS, include_st=True)
    result = scoring.score_request(make_request(wide_rule()), dataset, base, days)
    assert result["signals"] > 0
    # 超额被抹平
    assert abs(result["excess"]) < 1e-3
    assert result["score"] == result["score_abs"]
    # 分数 = E × 1000，不是「20 日最高价均值 × 1000」
    assert abs(result["score"] - result["expectancy"] * scoring.SCALE) <= 0.06
    if result["avg_loss"] is not None:
        assert -result["avg_loss"] <= result["expectancy"] <= result["avg_win"]


def test_没有基准也能出分():
    stocks = [make_stock(f"sh6007{index:02d}", step=0.01) for index in range(4)]
    dataset = make_dataset(stocks)
    days = scoring.usable_days(dataset)
    result = scoring.score_request(make_request(wide_rule()), dataset, None, days)
    assert result["signals"] > 0
    assert result["score"] is not None and result["score"] > 0
    # E×10 口径不依赖基准：p/W/L/E 四个数照样齐
    assert result["expectancy"] is not None
    assert result["win_rate"] is not None
    # 参考字段在没基准时留空，不编造
    assert result["excess"] is None
    assert result["t"] is None


def test_强于全池的条件超额为正且有显著性():
    strong = [make_stock(f"sh6002{index:02d}", step=0.03) for index in range(3)]
    weak = [make_stock(f"sz0002{index:02d}", step=-0.01, board="sz") for index in range(3)]
    dataset = make_dataset(strong + weak)
    days = scoring.usable_days(dataset)
    base = scoring.build_baseline(dataset, days, markets=ALL_MARKETS, include_st=True)
    result = scoring.score_request(make_request(rising_only_rule()), dataset, base, days)
    assert result["signals"] > 0
    assert result["score"] is not None and result["score"] > 0
    assert result["mean_hit"] > result["mean_pool"]
    assert result["excess"] > 0
    assert result["t"] is not None and result["t"] > 2


def test_没有命中时不给分数():
    stocks = [make_stock(f"sh6003{index:02d}", step=-0.01) for index in range(4)]
    dataset = make_dataset(stocks)
    days = scoring.usable_days(dataset)
    base = scoring.build_baseline(dataset, days, markets=ALL_MARKETS, include_st=True)
    result = scoring.score_request(make_request(rising_only_rule()), dataset, base, days)
    assert result["signals"] == 0
    assert result["score"] is None


def test_基准逐日只算一次且含命中股():
    stocks = [make_stock(f"sh6004{index:02d}", step=0.01 * index) for index in range(5)]
    dataset = make_dataset(stocks)
    days = scoring.usable_days(dataset)
    base = scoring.build_baseline(dataset, days, markets=ALL_MARKETS, include_st=True)
    assert set(base.trimmed) == set(days)
    # 每个样本日的池子都等于全部股票（不是剔掉命中股后剩下的）
    assert all(count == len(stocks) for count in base.counts.values())


def test_排除ST的口径不会把ST算进池子():
    normal = [make_stock(f"sh6005{index:02d}", step=0.01) for index in range(3)]
    st = [make_stock("sh600599", step=0.05, is_st=True)]
    dataset = make_dataset(normal + st)
    days = scoring.usable_days(dataset)
    base = scoring.build_baseline(dataset, days, markets=ALL_MARKETS, include_st=False)
    assert all(count == len(normal) for count in base.counts.values())


def test_不在市场组合内的标的被排除():
    dataset = make_dataset([make_stock("sh600601"), make_stock("bj430047", board="other")])
    keep = scoring.universe_filter(["sh", "sz"], include_st=True)
    assert keep(dataset.stocks["sh600601"]) is True
    assert keep(dataset.stocks["bj430047"]) is False


# --------------------------------------------------------------------------- #
# 胜率（2026-11-30 加）：持有到期为正的占比，不是「最高价摸到过」
# --------------------------------------------------------------------------- #
def test_胜率按持有到期收盘算_冲高回落算负():
    """最高价口径为正、到期收盘为负的票：分数仍是正，胜率必须是 0。"""
    stock = make_stock("sh600001", step=-0.02, spike=(5, 1.30))
    dataset = make_dataset([stock])
    request = make_request(wide_rule())
    days = scoring.usable_days(dataset)

    result = scoring.score_request(request, dataset, None, days)

    # 旧口径（20 日最高价）这里给的是正分；新口径只认到期收益，所以必须是负分
    assert result["score"] < 0, "持有到期是亏的，E 必须是负分"
    assert result["win_rate"] == 0.0, "持有到期是亏的，不能算命中"
    assert result["wins"] == 0
    assert result["avg_win"] is None and result["avg_loss"] > 0
    assert result["resolved"] == result["signals"]


def test_一路上涨时胜率是满的且分母等于命中数():
    stock = make_stock("sh600001", step=0.01)
    dataset = make_dataset([stock])
    request = make_request(wide_rule())
    days = scoring.usable_days(dataset)

    result = scoring.score_request(request, dataset, None, days)

    assert result["win_rate"] == 1.0
    assert result["resolved"] == result["signals"] == len(days)
    # 全胜：没有亏损样本，E 退化成平均盈利，不给 L 编一个 0
    assert result["avg_loss"] is None
    assert result["avg_win"] is not None and result["avg_win"] > 0
    assert abs(result["expectancy"] - result["avg_win"]) < 1e-9
    assert result["score"] > 0


def test_全池胜率逐日给出且被用作对照基准():
    up = make_stock("sh600001", step=0.01)
    down = make_stock("sh600002", step=-0.01)
    dataset = make_dataset([up, down])
    days = scoring.usable_days(dataset)

    pool = scoring.pool_win_rate(dataset, days, markets=ALL_MARKETS, include_st=True)
    result = scoring.score_request(make_request(wide_rule()), dataset, None, days, pool)

    assert set(pool) == set(days), "每个可算的日子都要有一个池子胜率"
    assert all(0.0 <= value <= 1.0 for value in pool.values())
    expected = sum(pool[day] for day in days) / len(days)
    assert abs(result["win_base"] - expected) < 1e-9


def test_没有全池胜率时该字段为空而不是0():
    stock = make_stock("sh600001", step=0.01)
    dataset = make_dataset([stock])
    days = scoring.usable_days(dataset)
    result = scoring.score_request(make_request(wide_rule()), dataset, None, days)
    assert result["win_base"] is None
    assert result["win_rate"] is not None


def test_期望值等于四个数拼出来且是唯一分数来源():
    """E = p×W − (1−p)×L：四个数互相咬死，不能各说各话。"""
    up = make_stock("sh600001", step=0.02)
    down = make_stock("sh600002", step=-0.01)
    dataset = make_dataset([up, down])
    days = scoring.usable_days(dataset)
    result = scoring.score_request(make_request(wide_rule()), dataset, None, days)

    p = result["win_rate"]
    win = result["avg_win"]
    loss = result["avg_loss"]
    assert p is not None and win is not None and loss is not None
    rebuilt = p * win - (1 - p) * loss
    assert abs(result["expectancy"] - rebuilt) < 1e-9, "E 必须能由 p/W/L 复算出来"
    assert abs(result["score"] - rebuilt * scoring.SCALE) <= 0.06


def test_胜率区间随样本变窄且包住点估计():
    low_n, high_n = scoring.wilson_interval(60, 100)
    low_big, high_big = scoring.wilson_interval(600, 1000)
    assert (high_big - low_big) < (high_n - low_n)
    assert 0.5 < low_n < 0.6 < high_n < 0.7
    assert scoring.wilson_interval(0, 0) == (0.0, 1.0)
