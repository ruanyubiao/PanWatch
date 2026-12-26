"""分档生成的回归：批量评估与逐条逐位相同 + 三条门槛 + 候选清单口径。

全部不碰 MySQL（面板手工构造）。这里的核心断言是第一条：
``score_batch`` 是为了「一次评估几十条」才加的快路径，它一旦和 ``score_request``
算出不同的数，整批分档条件就都是错的，而且不会有任何报错 —— 所以必须逐位比。
"""

from __future__ import annotations

import datetime as dt

import pytest

from src.modules.market.fork_infer.data import Dataset, StockData
from src.modules.market.fork_screen import scoring, tiers
from src.modules.market.fork_screen import tier_battery as tb
from src.modules.market.fork_screen.models import ScreenRequest

ALL_MARKETS = ["sh", "sz", "cyb", "kcb"]
DAYS = 80


def make_stock(symbol: str, *, step: float = 0.01, start: float = 10.0,
               board: str = "sh", mcap: float = 50e8) -> StockData:
    stock = StockData(symbol=symbol, code=symbol[-6:], name=f"测试{symbol}",
                      board=board, is_st=False)
    price = start
    prev = start
    for _index in range(DAYS):
        price = price * (1.0 + step)
        stock.dates.append(len(stock.dates))
        stock.open.append(price * 0.99)
        stock.close.append(price)
        stock.high.append(price * 1.02)
        stock.pre_close.append(prev)
        prev = price
        stock.c_adj.append(price)
        stock.open_adj.append(price * 0.99)
        stock.high_adj.append(price * 1.02)
        stock.volume.append(1e6)
        stock.amount.append(1e8)
        stock.turnover.append(1.0)
        stock.mcap.append(mcap)
    return stock


def make_dataset(stocks: list[StockData]) -> Dataset:
    calendar = [dt.date(2024, 1, 1) + dt.timedelta(days=index) for index in range(DAYS)]
    return Dataset(calendar=calendar,
                   cal_index={day: index for index, day in enumerate(calendar)},
                   stocks={stock.symbol: stock for stock in stocks})


def make_request(rule: dict) -> ScreenRequest:
    return ScreenRequest.model_validate({
        "trading_days": 5,
        "markets": ALL_MARKETS,
        "include_st": True,
        "rule": rule,
    })


def rule_of(*nodes: dict) -> dict:
    return {"type": "group", "operator": "AND", "children": list(nodes)}


def up_rule() -> dict:
    return rule_of({"type": "condition", "name": "change_pct",
                    "params": {"n": 1, "min": 0.5, "max": 90.0}})


def wide_rule() -> dict:
    return rule_of({"type": "condition", "name": "change_pct",
                    "params": {"n": 1, "min": -90.0, "max": 90.0}})


def rising_rule() -> dict:
    return rule_of({"type": "condition", "name": "consecutive_rising",
                    "params": {"days": 2, "start": 1}})


def sample_dataset() -> Dataset:
    """三只股票、不同斜率 —— 让三条条件给出三个不同的结果，比较才有意义。"""
    return make_dataset([
        make_stock("sh600001", step=0.02),
        make_stock("sz000001", step=0.005),
        make_stock("sh600002", step=-0.01, mcap=120e8),
    ])


# --------------------------------------------------------------------------- #
# 批量 == 逐条
# --------------------------------------------------------------------------- #
def test_批量评估与逐条评估逐位相同():
    dataset = sample_dataset()
    usable = scoring.usable_days(dataset)
    days = usable[::2]
    reqs = [make_request(up_rule()), make_request(wide_rule()), make_request(rising_rule())]

    single = [scoring.score_request(req, dataset, None, days) for req in reqs]
    batch = scoring.score_batch(reqs, dataset, days)

    assert len(batch) == len(single)
    for one, many in zip(single, batch):
        for key in ("score", "win_rate", "avg_win", "avg_loss", "expectancy",
                    "resolved", "wins", "signals", "days_hit", "days"):
            assert one[key] == many[key], f"{key} 不一致：{one[key]} != {many[key]}"


def test_批量评估逐条顺序不能错位():
    """三条结果必须和请求一一对应 —— 错位了整批条件都会挂错分。"""
    dataset = sample_dataset()
    days = scoring.usable_days(dataset)[::2]
    reqs = [make_request(wide_rule()), make_request(up_rule()), make_request(rising_rule())]
    batch = scoring.score_batch(reqs, dataset, days)
    # wide 的样本最多（几乎全中），rising 的最少
    assert batch[0]["resolved"] >= batch[1]["resolved"] >= 0
    assert batch[0]["resolved"] == max(item["resolved"] for item in batch)


def test_批量评估空列表直接返回空():
    assert scoring.score_batch([], sample_dataset(), [0]) == []


def test_批量评估股票池不一致必须报错():
    """静默按第一条的池子算，等于所有条件都少算一部分股票，且看不出来。"""
    dataset = sample_dataset()
    days = scoring.usable_days(dataset)[::2]
    a = make_request(up_rule())
    b = ScreenRequest.model_validate({"trading_days": 5, "markets": ["sh"],
                                      "include_st": True, "rule": wide_rule()})
    with pytest.raises(ValueError):
        scoring.score_batch([a, b], dataset, days)


def test_批量评估允许统计窗口不同():
    """trading_days 不同是合法的：bars 取最大值，EvalContext 逐条件构造。"""
    dataset = sample_dataset()
    days = scoring.usable_days(dataset)[::2]
    a = make_request(up_rule())
    b = ScreenRequest.model_validate({"trading_days": 10, "markets": ALL_MARKETS,
                                      "include_st": True, "rule": wide_rule()})
    batch = scoring.score_batch([a, b], dataset, days)
    assert len(batch) == 2


# --------------------------------------------------------------------------- #
# 三条门槛
# --------------------------------------------------------------------------- #
def test_门槛三条都要过():
    ok, reason = tb.gate({"resolved": 500, "win_rate": 0.65, "expectancy": 0.02})
    assert ok and reason is None


def test_门槛_样本不足():
    ok, reason = tb.gate({"resolved": 299, "win_rate": 0.99, "expectancy": 0.5})
    assert not ok and "样本不足" in (reason or "")


def test_门槛_胜率必须到60():
    ok, reason = tb.gate({"resolved": 500, "win_rate": 0.5999, "expectancy": 0.5})
    assert not ok and "胜率不足" in (reason or "")


def test_门槛_期望必须为正():
    """胜率再高，只要平均亏损盖过平均盈利，E 就是负的 —— 这种不能留。"""
    ok, reason = tb.gate({"resolved": 500, "win_rate": 0.99, "expectancy": -0.001})
    assert not ok and "期望" in (reason or "")


def test_门槛_缺字段按不合格处理():
    ok, _ = tb.gate({})
    assert not ok


# --------------------------------------------------------------------------- #
# 候选清单
# --------------------------------------------------------------------------- #
def test_每档都带市值约束且只有自己那一段():
    for label in tiers.TIER_LABELS:
        rule = tb.tier_rule(label)
        caps = [node["params"] for node in rule["children"] if node["name"] == "market_cap"]
        assert caps, f"{label} 没带市值约束"
        low, high = tiers.tier_bounds(label)
        if low is not None:
            assert {"n": 1, "op": "gte", "value": low} in caps
        if high is not None:
            assert {"n": 1, "op": "lt", "value": high} in caps


def test_不同档的市值约束互不重叠():
    """四档要盖满且不重叠，否则会出现「哪一档都不属于」的股票。"""
    bounds = [(low, high) for _name, low, high in tiers.TIERS]
    assert bounds[0][0] is None
    assert bounds[-1][1] is None
    for (low_a, high_a), (low_b, _high_b) in zip(bounds, bounds[1:]):
        assert high_a == low_b


def test_候选清单含基准与全部因子():
    label = "大盘"
    cands = tb.battery(label)
    keys = [cand["key"] for cand in cands]
    assert keys[0] == "cap_only"
    assert len(keys) == len(set(keys)), "候选键必须唯一"
    factor_keys = [key for key, _text, _nodes in tb.factors_for(label)]
    for key in factor_keys:
        assert key in keys


def test_换手与成交额区间随档位变化():
    """超大盘的换手上限必须低于小盘 —— 同一组区间会把它变成噪声。"""
    def max_turnover(label: str) -> float:
        for key, _text, nodes in tb.TIER_SCALED[label]:
            if key.startswith("turn_"):
                return max(float(node["params"]["max"]) for node in nodes)
        return 0.0

    assert max_turnover("小盘") > max_turnover("超大盘")


def test_组合键与顺序无关():
    assert tb.pair_key("a", "b") == tb.pair_key("b", "a")


def test_组合清单只出组合且不重复():
    label = "中盘"
    cands = tb.pair_battery(label, ["ma_bull_5_10", "up_1_9", "vr_12_10"])
    keys = [cand["key"] for cand in cands]
    assert len(keys) == 3                      # C(3,2)
    assert len(keys) == len(set(keys))
    assert all("+" in key for key in keys)


def test_条件名带档位前缀():
    assert tb.condition_name("大盘", "up_1_9") == "大盘-up_1_9"


def test_未知档位直接报错():
    with pytest.raises(ValueError):
        tb.factors_for("巨盘")


# --------------------------------------------------------------------------- #
# 合并口径：分市场回放后按 sums 相加，必须与 scoring._stats 同值
# --------------------------------------------------------------------------- #
def test_合并累加器与scoring同量纲():
    """``_pool`` 是分市场合并用的公式 —— 它和 ``scoring._stats`` 差一个倍数的话，
    分档条件的分数会整体小十倍（或大十倍），而门槛判断照样跑，看不出来。"""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "scripts" / "tier_seed_search.py"
    spec = importlib.util.spec_from_file_location("tier_seed_search", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)

    acc = {"wins": 0, "resolved": 0, "win_sum": 0.0, "loss_sum": 0.0, "signals": 0}
    # 两个「市场」各一批样本，累加后再出结果
    for wins, win_sum, loss_sum in ((120, 30.0, 18.0), (80, 22.0, 14.0)):
        acc["wins"] += wins
        acc["resolved"] += wins + 60
        acc["win_sum"] += win_sum
        acc["loss_sum"] += loss_sum
        acc["signals"] += wins + 60

    pooled = module._pool(acc)
    direct = scoring._stats(acc["wins"], acc["resolved"] - acc["wins"],
                            acc["win_sum"], acc["loss_sum"])
    assert pooled["score"] == direct["score"]
    assert pooled["win_rate"] == direct["win_rate"]
    assert pooled["expectancy"] == pytest.approx(direct["expectancy"])


def test_所有档位的所有候选都能编译():
    """候选必须逐条过 ``compile_rule``。

    一批候选里只要有一条参数越界（例如 ``new_high`` 的回看 60 天 > 上限 30），
    ``score_batch`` 会在 compile 阶段整批抛错，几十分钟的面板载入全部白跑。
    这条测试让它在本地一秒内暴露。
    """
    from src.modules.market.fork_screen.evaluator import compile_rule

    def production_request(rule: dict) -> ScreenRequest:
        """生产口径：``trading_days=30``。用 5 会误报（阴阳线窗口 m 不能超过窗口）。"""
        return ScreenRequest.model_validate({
            "trading_days": tb.TRADING_DAYS,
            "markets": ALL_MARKETS,
            "include_st": tb.INCLUDE_ST,
            "rule": rule,
        })

    for label in tiers.TIER_LABELS:
        for cand in tb.battery(label):
            compile_rule(production_request(cand["rule"]))
        keys = [key for key, _text, _nodes in tb.factors_for(label)][:3]
        for cand in tb.pair_battery(label, keys):
            compile_rule(production_request(cand["rule"]))
