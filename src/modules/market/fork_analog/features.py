"""把一只票最近 N 个交易日的形态「写成一条条件」（历史曲线对照）。

口径（用户 2026-12-05 定的三条，逐条对应实现）
-----------------------------------------------
* **只刻画形态，不用未来数据**：所有特征都取自窗口内 D[1]..D[W]（D[1] = 数据
  截至那天），窗口之后一根都不看。评分是拿这条条件回放历史、看同类窗口之后
  20 天怎么走 —— 分数是「历史的答案」，不是「按答案倒推出来的题」。
* **固定模板 + 用这只票自己的实测值填阈值**：所以同一只票、同一天、同一个窗口
  长度，跑两次得到**同一条条件**（可复现、可解释），不做随机搜索。
* **窗口 = 最近 N 个交易日**（含最新一根），N 默认 30、可调 20–60。

两条硬约束
----------
1. 阈值区间必须**包住这只票自己的实测值**：否则这条条件连它自己都选不中，
   那就是一条错的条件。``build_request`` 之后 ``self_check`` 会在真实数据上
   求值一遍，不通过直接抛错，绝不把这种条件交给用户。
2. 指标取值一律复用 ``fork_screen.conditions`` 里的实现（``_metric_at`` /
   ``_vol_ratio`` / ``_ma_at``）。**不在这里重写公式** —— 重写就等于有第二份
   口径，两边一旦分叉，生成的条件和回放的求值会对不上，而且不会有任何报错。
"""

from __future__ import annotations

import datetime as _dt
import math
from dataclasses import dataclass, field
from typing import Any, Sequence

from ..fork_screen.conditions import (
    EvalContext,
    StockSeries,
    _ma_at,
    _metric_at,
    _vol_ratio,
)
from ..fork_screen.evaluator import compile_rule, evaluate_node
from ..fork_screen.models import ScreenRequest
from ..fork_screen.tiers import TIERS

#: 窗口长度（交易日）：默认 30，可调 20–60（用户 Q3=A）
WINDOW_MIN = 20
WINDOW_MAX = 60
WINDOW_DEFAULT = 30

#: 量比回看几日均量（与条件的默认值一致）
VOL_RATIO_WINDOW = 5

#: 档位名 → 序号（页面按序号排序/上色，不解析中文）
TIER_INDEX: dict[str, int] = {name: index for index, (name, _l, _h) in enumerate(TIERS)}

#: 各维度的容差（相对值）与最小绝对跨度。
#: 容差太紧 → 历史里一个同类窗口都找不到，样本为空；太松 → 等于没筛。
#: 这组数是为了让「形状相似」这件事在 5300 只 × 1400 天上还剩千分之几的密度。
_TOL: dict[str, tuple[float, float]] = {
    "pct_span": (0.60, 6.0),          # 区间涨幅：±60% 或至少 ±6 个百分点
    "turnover_span": (0.40, 1.0),     # 累计换手率：±40% 或至少 ±1 个百分点
    "amount_single": (0.45, 0.05),    # 当日成交额（亿元）
    "vol_ratio_single": (0.40, 0.20),  # 当日量比
    "vol_ratio_span": (0.30, 0.10),   # 区间平均量比
    "market_cap_single": (0.50, 1.0),  # 总市值（亿元）：半个档位
}

#: 数值上限（与 ``conditions._METRIC_BOUNDS`` 对齐，超出会被语义校验拒掉）
_CAPS: dict[str, tuple[float, float]] = {
    "pct_span": (-100.0, 1000.0),
    "turnover_span": (0.0, 1000.0),
    "amount_single": (0.0, 1e9),
    "vol_ratio_single": (0.0, 1e6),
    "vol_ratio_span": (0.0, 1e6),
    "market_cap_single": (0.0, 1e6),
}


class AnalogFeatureError(ValueError):
    """窗口内数据不够、或生成的条件选不中它自己。"""


@dataclass
class Generated:
    """生成结果：可直接当 ``ScreenRequest`` 用，也带着「为什么这么写」的值。"""

    request: dict[str, Any]
    window: int
    asof: _dt.date
    #: 各维度的实测值（页面用来解释阈值是怎么来的）
    values: dict[str, float] = field(default_factory=dict)
    #: 因为数据不全而没写进条件的维度
    skipped: list[str] = field(default_factory=list)
    #: 这只票所属的市值档（小盘/中盘/大盘/超大盘）；市值缺失时为 None
    tier: str | None = None


def tier_of_cap_yi(cap_yi: float | None) -> str | None:
    """市值（**亿元**）→ 档位名。区间下界含、上界不含，与 ``fork_screen.tiers`` 一致。

    单独写一个「按亿元取档」的函数而不是复用 ``tiers.tier_of``（那个吃「元」），
    是因为这里的 ``_metric_at`` 返回的就是亿元 —— 单位混用一次就会静默错档。
    """
    if cap_yi is None or cap_yi <= 0:
        return None
    for name, low, high in TIERS:
        if low is not None and cap_yi < low:
            continue
        if high is not None and cap_yi >= high:
            continue
        return name
    return None


def tier_span(label: str) -> tuple[float, float]:
    """档位 → (min, max)，单位亿元，供 ``market_cap_single`` 的开区间用。

    ``market_cap_single`` 是**开区间**（``min < 值 < max``），而档位定义是
    「下界含、上界不含」。所以下界要往下推一丁点，否则正好等于 50 亿的票
    会被判在中盘之外 —— 它既不在小盘（<50）也不在中盘（>50），凭空消失。

    上界不推：``max`` 保持原值，正好 150 亿的票落进大盘，不会同时属于中盘。
    无界的两端用 0 与 1e6 兜底（市值 > 0 恒成立；1e6 亿元不可能被触到）。
    """
    for name, low, high in TIERS:
        if name == label:
            low_eff = 0.0 if low is None else float(low) - 1e-6
            high_eff = 1e6 if high is None else float(high)
            return low_eff, high_eff
    raise AnalogFeatureError(f"未知的市值档位：{label}")


def _round(value: float) -> float:
    return round(float(value), 4)


def _bound(metric: str, value: float) -> tuple[float, float]:
    """给一个实测值算出「包住它」的区间（左开右开，所以必须严格包住）。"""
    relative, absolute = _TOL[metric]
    span = max(abs(value) * relative, absolute)
    low, high = value - span, value + span
    low_cap, high_cap = _CAPS[metric]
    low = max(low, low_cap)
    high = min(high, high_cap)
    low, high = _round(low), _round(high)
    # 舍入之后必须仍然严格包住实测值，否则条件会选中「几乎一样但不等于」的
    # 一切、却唯独漏掉它自己 —— 这种错只会出现在边界上，很难在页面上看出来。
    if not low < value:
        low = _round(value - max(abs(value) * 1e-3, 0.01))
    if not high > value:
        high = _round(value + max(abs(value) * 1e-3, 0.01))
    if not low < high:
        raise AnalogFeatureError(f"{metric} 的实测值 {value} 无法构造合法区间")
    return low, high


def _condition(name: str, **params: Any) -> dict[str, Any]:
    return {"type": "condition", "name": name, "params": params}


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def build_request(
    series: StockSeries,
    window: int = WINDOW_DEFAULT,
    *,
    markets: Sequence[str] = ("sh", "sz", "cyb", "kcb"),
    include_st: bool = False,
) -> Generated:
    """把 ``series`` 最近 ``window`` 个交易日的形态写成一条条件。

    抛 :class:`AnalogFeatureError` 当：窗口不足、或生成的条件选不中它自己。
    """
    window = int(window)
    if not WINDOW_MIN <= window <= WINDOW_MAX:
        raise AnalogFeatureError(f"窗口需在 {WINDOW_MIN}–{WINDOW_MAX} 个交易日之间")
    bars = series.bars[-window:]
    if len(bars) < WINDOW_MIN:
        raise AnalogFeatureError(
            f"最近只有 {len(bars)} 根日线，至少要 {WINDOW_MIN} 根才能刻画形态"
        )

    last = len(series.bars) - 1
    values: dict[str, float] = {}
    skipped: list[str] = []
    children: list[dict[str, Any]] = []

    # ① 区间涨幅：从倒数第 W 日到今天（后复权，否则除权日会算出假涨幅）
    first_close = bars[0].c_adj
    if first_close > 0:
        cumulative = (bars[-1].c_adj / first_close - 1.0) * 100.0
        values["pct_span"] = cumulative
        low, high = _bound("pct_span", cumulative)
        children.append(_condition("change_pct_span", n=1, m=len(bars), min=low, max=high))
    else:
        skipped.append("pct_span")

    # ② 累计换手率：窗口内换手加总（换手充分度是形态的一部分）
    turnovers = [
        value
        for value in (_finite(_metric_at(series, last - i, "turnover", 0))
                      for i in range(len(bars)))
        if value is not None
    ]
    if len(turnovers) >= max(5, int(len(bars) * 0.8)):
        total_turnover = sum(turnovers)
        values["turnover_span"] = total_turnover
        low, high = _bound("turnover_span", total_turnover)
        children.append(_condition("turnover_span", n=1, m=len(turnovers), min=low, max=high))
    else:
        skipped.append("turnover_span")

    # ③ 当日成交额（亿元）：绝对规模，挡掉「形态像但没人交易」的票
    amount = _finite(_metric_at(series, last, "amount", 0))
    if amount is not None and amount > 0:
        values["amount_single"] = amount
        low, high = _bound("amount_single", amount)
        children.append(_condition("amount_single", n=1, min=low, max=high))
    else:
        skipped.append("amount_single")

    # ④ 当日量比（今天这根相对前 5 日均量）
    ratio = _finite(_vol_ratio(series, last, VOL_RATIO_WINDOW))
    if ratio is not None and ratio > 0:
        values["vol_ratio_single"] = ratio
        low, high = _bound("vol_ratio_single", ratio)
        children.append(
            _condition("vol_ratio_single", n=1, min=low, max=high, window=VOL_RATIO_WINDOW)
        )
    else:
        skipped.append("vol_ratio_single")

    # ⑤ 区间平均量比：这一段整体的量能是放大还是萎缩
    ratios = [
        value
        for value in (_finite(_vol_ratio(series, last - i, VOL_RATIO_WINDOW))
                      for i in range(len(bars)))
        if value is not None
    ]
    if len(ratios) >= max(5, int(len(bars) * 0.8)):
        average_ratio = sum(ratios) / len(ratios)
        values["vol_ratio_span"] = average_ratio
        low, high = _bound("vol_ratio_span", average_ratio)
        children.append(
            _condition("vol_ratio_avg", n=1, m=len(ratios), min=low, max=high,
                       window=VOL_RATIO_WINDOW)
        )
    else:
        skipped.append("vol_ratio_span")

    # ⑥ 总市值：改成**按档取整区间**（用户 2026-12-07）。
    # 原来用「实测值 ±50%」，实测出来是个离群值（比如 646 亿），带宽跟着它走，
    # 结果历史里同类样本只剩个位数 —— 同一功能在 600519 上只匹配到 4 条信号，
    # 分数没有意义。改成四档边界后，同档的票一起参与对照，样本量才够。
    tier: str | None = None
    market_cap = _finite(_metric_at(series, last, "market_cap", 0))
    if market_cap is not None and market_cap > 0:
        tier = tier_of_cap_yi(market_cap)
        if tier is not None:
            low, high = tier_span(tier)
            values["market_cap_single"] = market_cap
            children.append(_condition("market_cap_single", n=1, min=low, max=high))
            values["market_cap_tier"] = float(TIER_INDEX[tier])
        else:
            skipped.append("market_cap_single")
    else:
        skipped.append("market_cap_single")

    # ⑦ 阴阳线结构：这一段的 K 线实体偏红还是偏绿。
    #    计数窗口必须和条件求值窗口**同一批 K 线**：条件写 n=1、m=0（哨兵 =
    #    统计窗口最后一天），求值时遍历 D[1..W] 共 W 根（含 asof 那根）。这里原来
    #    用 bars[:-1] 少算最后一天，两边一旦差一根就会翻盘（15:14 → 15:15），
    #    `more_bullish_candles` 立刻变 false，被自检判「选不中自己」——
    #    实测 1678 条大涨事件就是这样被误判为条件无效的。
    #    平局（阳 == 阴）时也**不写**：两个严格不等式都不成立，写哪个都会失败。
    bull = sum(1 for bar in bars if bar.close > bar.open)
    bear = sum(1 for bar in bars if bar.close < bar.open)
    if bull != bear:
        values["candles"] = float(bull - bear)
        name = "more_bullish_candles" if bull > bear else "more_bearish_candles"
        children.append(_condition(name, n=1, m=0))  # m=0：哨兵 = 统计窗口最后一天
    else:
        skipped.append("candles")

    # ⑧ 均线排列：只写「现在的排列状态」，不写「金叉」这种需要昨天的事。
    # 三条均线完全相等（横盘/新股）时**不写** —— ma_bullish 与 ma_bearish 都是
    # 严格不等式，写哪一个都会让这条条件选不中它自己（自检会直接抛错）。
    if last + 1 >= 20:
        ma5, ma10, ma20 = (_finite(_ma_at(series, last, period)) for period in (5, 10, 20))
        if ma5 and ma10 and ma20:
            if ma5 > ma10 > ma20:
                values["ma"] = 1.0
                children.append(_condition("ma_bullish", periods=[5, 10, 20], n=1, m=1))
            elif ma5 < ma10 < ma20:
                values["ma"] = -1.0
                children.append(_condition("ma_bearish", periods=[5, 10, 20], n=1, m=1))
    if "ma" not in values:
        skipped.append("ma")

    # ⑨ 连续上涨：尾部连着几天收红（只有真的连涨才写，否则这条会自相矛盾）
    streak = 0
    for index in range(last, 0, -1):
        bar = series.bars[index]
        reference = bar.pre_close if bar.pre_close else series.bars[index - 1].close
        if bar.close > reference:
            streak += 1
        else:
            break
        if streak >= 5:
            break
    if streak >= 2:
        values["consecutive_rising"] = float(streak)
        children.append(_condition("consecutive_rising", start=1, days=streak))
    else:
        skipped.append("consecutive_rising")

    if len(children) < 3:
        raise AnalogFeatureError(
            "窗口内可用数据太少，只能生成 "
            f"{len(children)} 个条件（至少 3 个才能做对照）"
        )

    request = {
        "trading_days": len(bars),
        "markets": list(markets),
        "include_st": bool(include_st),
        "rule": {"type": "group", "operator": "AND", "children": children},
    }
    generated = Generated(
        request=request,
        window=len(bars),
        asof=bars[-1].trade_date,
        values=values,
        skipped=skipped,
        tier=tier,
    )
    _self_check(series, generated)
    return generated


def _self_check(series: StockSeries, generated: Generated) -> None:
    """生成的条件必须能选中它自己 —— 选中不中说明阈值或口径写错了。"""
    request = ScreenRequest.model_validate(generated.request)
    compiled = compile_rule(request)
    window = generated.window
    calendar = [bar.trade_date for bar in reversed(series.bars[-window:])]
    context = EvalContext(calendar=calendar, trading_days=int(request.trading_days))
    if not evaluate_node(compiled, series, context):
        raise AnalogFeatureError(
            "生成的条件选不中它自己（窗口数据不足或阈值边界写错），已中止"
        )
