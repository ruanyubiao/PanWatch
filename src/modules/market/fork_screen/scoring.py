"""条件评分（新口径）：20 日内盘中最高价的**超额分**。

口径的唯一出处就在这个 docstring，改口径先改这里
--------------------------------------------------
* 信号：条件在 d0 收盘后成立（求值器逐字复用 :mod:`evaluator`，不另写一套）。
* 入场：d1 开盘（后复权）。次日开盘是实盘唯一可成交的价；用 d0 收盘价入场
  会偷偷吃掉一根阳线，用最高价入场则是自欺。
* 涨幅：``max(high_adj[d1 .. d0+20]) / 入场 - 1``，再扣 0.3% 往返成本。
  用**盘中最高价**而不是最高收盘价，是用户 2026-11-29 明确要的口径；
  它的代价必须写在报告里：这个口径隐含「卖在 20 天里最漂亮的那一刻」，
  97% 的样本都是正的，绝对分没有区分度（见下）。
* 分数：``(命中截尾均值 - 同日全池截尾均值) × 1000``，0.1% = 1 分。
  0 分 = 和同日随机买一样；负分 = 跑不过随机。只有超额分能拿来划线 ——
  全池 20 日最高价均值约 12%，任何条件都落在 140 分附近。

基准怎么取（踩过的坑）
----------------------
* **必须和命中集用同一个估计量、同一批样本**：命中集用截尾均值、基准用未截尾，
  会系统性少给约 1.9pp（19 分）。
* **不能把命中股从池子里剔掉再算基准**：信号量大的条件（例如无条件种子）会把
  池子挖空，实测出现过 −32 / −10 分的假读数。
* 逐日算全截面（含命中股）截尾均值、再对样本日取平均：只占「一天一个浮点数」，
  不必把七百万个收益全存下来。

显著性
------
``t`` 按逐日超额序列算（当日命中均值 − 当日全池均值，未截尾），自由度 = 命中天数 − 1。
**分数高不等于站得住**：实测有 40~70 分但 t 不到 0.1 的条件，那是噪声；
门槛用「分数 + t + 信号数」三个一起看。
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

from .conditions import EvalContext, extras_columns_of
from .evaluator import compile_rule, evaluate_node, required_bars_of_group
from .models import ScreenRequest

#: 前瞻窗口（交易日）
H = 20
#: 往返成本（佣金 + 印花税 + 滑点）。同时作用于命中组与基准，改它只动绝对分。
COST = 0.003
#: 两侧各截掉多少（截尾均值）
TRIM = 0.05
#: 停牌容忍：d0 到 d1、或窗口末端到 d0+20 的日历天数超过它就判「算不了」
SUSPEND_CAP = 20
#: 分数量纲：涨幅 × 1000 → 0.1% 记 1 分
SCALE = 1000.0


# --------------------------------------------------------------------------- #
# 单笔前瞻收益
# --------------------------------------------------------------------------- #
def forward_gain(stock: Any, pos: int, day_index: int, size: int,
                 *, horizon: int = H, cost: float = COST) -> Optional[float]:
    """``pos`` 当日（全局日历下标 ``day_index``）信号成立时的 20 日最高价涨幅。

    拿不到可成交的入场价、或窗口末端停牌太久时返回 ``None``（算不了，不是 0）。
    """
    entry_pos = pos + 1
    if entry_pos >= len(stock.dates):
        return None
    if stock.dates[entry_pos] - day_index > SUSPEND_CAP:
        return None
    entry = stock.open_adj[entry_pos]
    if entry <= 0:
        return None
    target = day_index + horizon
    if target >= size:
        return None
    tail = stock.last_at_or_before(target)
    if tail is None or tail <= pos:
        return None
    if target - stock.dates[tail] > SUSPEND_CAP:
        return None
    best = 0.0
    for cursor in range(pos + 1, tail + 1):
        value = stock.high_adj[cursor]
        if value > best:
            best = value
    if best <= 0:
        return None
    return best / entry - 1.0 - cost


def trimmed_mean(values: Sequence[float], frac: float = TRIM) -> Optional[float]:
    """截尾均值。样本太少（截完不足 10 个）时不截，直接平均；空样本返回 None。"""
    if not values:
        return None
    data = sorted(values)
    cut = int(len(data) * frac)
    if cut > 0 and len(data) - 2 * cut >= 10:
        data = data[cut: len(data) - cut]
    return sum(data) / len(data)


def t_stat(series: Sequence[float]) -> Optional[float]:
    """逐日超额序列的 t 值；样本不足 5 天返回 None（判不了）。"""
    n = len(series)
    if n < 5:
        return None
    mu = sum(series) / n
    var = sum((value - mu) ** 2 for value in series) / (n - 1)
    if var <= 0:
        return None
    se = (var / n) ** 0.5
    return mu / se if se > 0 else None


# --------------------------------------------------------------------------- #
# 基准：逐日全截面截尾均值
# --------------------------------------------------------------------------- #
@dataclass
class Baseline:
    """某一口径（市场组合 + 是否含 ST）下的逐日基准。"""

    trimmed: dict[int, float] = field(default_factory=dict)
    raw: dict[int, float] = field(default_factory=dict)
    counts: dict[int, int] = field(default_factory=dict)
    markets: tuple[str, ...] = ()
    include_st: bool = False

    def mean_trimmed(self, days: Iterable[int]) -> Optional[float]:
        picked = [self.trimmed[day] for day in days if day in self.trimmed]
        return (sum(picked) / len(picked)) if picked else None

    def mean_raw(self, days: Iterable[int]) -> Optional[float]:
        picked = [self.raw[day] for day in days if day in self.raw]
        return (sum(picked) / len(picked)) if picked else None


def universe_filter(markets: Sequence[str], include_st: bool):
    """与 ``load_universe`` 同一套判定，返回 ``stock -> bool``。"""
    boards = {str(item) for item in markets}

    def keep(stock: Any) -> bool:
        if getattr(stock, "board", "") not in boards:
            return False
        if getattr(stock, "is_st", False) and not include_st:
            return False
        return True

    return keep


def usable_days(dataset: Any, horizon: int = H) -> list[int]:
    """后面还留得下完整窗口的日子（否则收益算不出来）。"""
    size = len(dataset.calendar)
    return [day for day in range(size) if day + horizon < size]


def build_baseline(dataset: Any, days: Sequence[int], *, markets: Sequence[str],
                   include_st: bool, horizon: int = H, progress=None) -> Baseline:
    """逐日算全截面截尾均值（含命中股）。一天一个浮点数，可直接落盘缓存。"""
    keep = universe_filter(markets, include_st)
    base = Baseline(markets=tuple(markets), include_st=bool(include_st))
    size = len(dataset.calendar)
    for index, day in enumerate(days):
        values: list[float] = []
        for stock in dataset.stocks.values():
            if not keep(stock):
                continue
            pos = stock.position(day)
            if pos is None:
                continue
            gain = forward_gain(stock, pos, day, size, horizon=horizon)
            if gain is not None:
                values.append(gain)
        if values:
            base.trimmed[day] = trimmed_mean(values)  # type: ignore[assignment]
            base.raw[day] = sum(values) / len(values)
            base.counts[day] = len(values)
        if progress is not None and (index + 1) % 40 == 0:
            progress(index + 1, len(days))
    return base


# --------------------------------------------------------------------------- #
# 给一条条件打分
# --------------------------------------------------------------------------- #
def score_request(request: ScreenRequest, dataset: Any, baseline: Baseline,
                  days: Sequence[int]) -> dict[str, Any]:
    """回放一条条件，算出分数与显著性。返回的字典就是落库/上报的形状。"""
    from ..fork_infer.engine import Engine  # 延迟导入：评分脚本要能单独 import

    compiled = compile_rule(request)
    trading_days = int(request.trading_days)
    bars = max(1, required_bars_of_group(compiled, trading_days))
    columns = extras_columns_of(compiled)
    engine = Engine(dataset, request)
    keep = universe_filter(request.markets, request.include_st)
    size = len(dataset.calendar)

    hits: list[float] = []
    per_day: list[float] = []
    hit_days: list[int] = []
    for day in days:
        window = dataset.calendar_window(day, bars)
        day_sum = 0.0
        day_n = 0
        for stock in dataset.stocks.values():
            if not keep(stock):
                continue
            pos = stock.position(day)
            if pos is None:
                continue
            series = engine._series(stock, pos, bars, columns)
            context = EvalContext(calendar=window, trading_days=trading_days,
                                  code=stock.code, name=stock.name)
            if not evaluate_node(compiled, series, context):
                continue
            gain = forward_gain(stock, pos, day, size)
            if gain is None:
                continue
            hits.append(gain)
            day_sum += gain
            day_n += 1
        if day_n:
            hit_days.append(day)
            pool_raw = baseline.raw.get(day)
            if pool_raw is not None:
                per_day.append(day_sum / day_n - pool_raw)

    hit_mean = trimmed_mean(hits)
    pool_mean = baseline.mean_trimmed(hit_days)
    excess = None
    if hit_mean is not None and pool_mean is not None:
        excess = hit_mean - pool_mean
    score = None if excess is None else round(excess * SCALE, 1)
    t_value = t_stat(per_day)
    return {
        "score": score,
        "score_abs": None if hit_mean is None else round(hit_mean * SCALE, 1),
        "excess": None if excess is None else round(excess, 5),
        "mean_hit": None if hit_mean is None else round(hit_mean, 5),
        "mean_pool": None if pool_mean is None else round(pool_mean, 5),
        "t": None if t_value is None else round(t_value, 2),
        "signals": len(hits),
        "days_hit": len(hit_days),
        "days": len(days),
        "days_with_baseline": sum(1 for day in hit_days if day in baseline.trimmed),
        "horizon": H,
        "cost": COST,
    }


def describe(result: dict[str, Any]) -> str:
    """一行摘要，给 CLI 与日志用。"""
    score = result.get("score")
    score_text = "—" if score is None else f"{score:+.1f}"
    t_value = result.get("t")
    t_text = "—" if t_value is None else f"{t_value:.2f}"
    return (f"分数 {score_text}（t {t_text}，信号 {result.get('signals', 0)}，"
            f"命中 {result.get('days_hit', 0)}/{result.get('days', 0)} 天）")


__all__ = [
    "H", "COST", "TRIM", "SUSPEND_CAP", "SCALE",
    "Baseline", "forward_gain", "trimmed_mean", "t_stat",
    "universe_filter", "usable_days", "build_baseline", "score_request", "describe",
]

# datetime 只用于类型注释里的日期，保留引用避免 linters 当成未使用
_ = _dt
