"""条件评分（2026-11-30 口径）：20 日内盘中最高价的**绝对分**。

口径的唯一出处就在这个 docstring，改口径先改这里
--------------------------------------------------
* 信号：条件在 d0 收盘后成立（求值器逐字复用 :mod:`evaluator`，不另写一套）。
* 入场：d1 开盘（后复权）。次日开盘是实盘唯一可成交的价；用 d0 收盘价入场
  会偷偷吃掉一根阳线，用最高价入场则是自欺。
* 涨幅：``max(high_adj[d1 .. d0+20]) / 入场 - 1``，**不扣成本**。
  用**盘中最高价**而不是最高收盘价，是用户 2026-11-29 明确要的口径；
  它的代价必须写在报告里：隐含「卖在 20 天里最漂亮的那一刻」。
* 分数：``期望值 E × 1000``，0.1% = 1 分，**可以为负**（用户 2026-11-30 末定稿）。
  四个数一起看，不拼综合权重：

  - ``p``  胜率：持有到期（d0+20 收盘）为正的命中占比
  - ``W``  平均盈利：盈利样本的到期收益均值
  - ``L``  平均亏损：亏损样本到期收益均值的绝对值
  - ``E``  期望值 = ``p×W − (1−p)×L``，就是「每笔平均能拿到多少」

  ``score = E × 1000``，0 分 = 不赚不赔，负分 = 做多会亏，照实显示不藏。
  E 恒等于全部命中到期收益的算术平均，用 p/W/L 写出来只是为了让口径可读可核。

  为什么不再用「20 日最高价」打分：最高价口径下全池 97% 的样本都是正的，
  绝对分人人 100 分上下，既筛不动、也分不清「赢的时候赢多大」和「多久赢一次」。
  最高价相关的 ``mean_hit`` / ``excess`` / ``t`` 保留为参考字段，不进分数。

绝对分的后果必须一起说
----------------------
全池 20 日最高价均值实测约 10%，也就是**随机买入本身就有 100 分上下**。
所以 30 分的门槛在绝对分下形同虚设（会全过），30 分也不再等于「跑赢随机 3 个点」。
要判断一条条件好不好，必须同时看 ``excess``（减同日平均的超额）和 ``t``；
这两个字段保留在返回值里作为参考，但**不参与打分**。

基准怎么取（踩过的坑，仍然影响 excess / t）
------------------------------------------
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
判断条件好坏要看「分数 + excess + t + 信号数」四个一起。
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
#: 往返成本。2026-11-30 用户要求不扣成本，所以这里是 0。
#: 要恢复扣成本，把它改回 0.003 即可，其余代码不用动。
COST = 0.0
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


def forward_return(stock: Any, pos: int, day_index: int, size: int,
                   *, horizon: int = H, cost: float = COST) -> Optional[float]:
    """``pos`` 当日信号成立时，**持有到期**（d0+20 收盘）的收益率。

    与 :func:`forward_gain` 的区别只有一处：这里取窗口末端的**收盘价**，而不是
    窗口内的**最高价**。最高价口径下全池 97% 的样本都是正的，胜率会全部堆在
    97%~99%，没有区分度；「能不能拿到手」必须看到期收盘。

    入场价、停牌容忍、算不了返回 ``None`` 的判定与 :func:`forward_gain` 完全一致。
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
    exit_price = stock.c_adj[tail]
    if exit_price is None or exit_price <= 0:
        return None
    return exit_price / entry - 1.0 - cost


def wilson_interval(wins: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """胜率的 Wilson 95% 区间。样本为 0 时返回 ``(0, 1)``（什么都不知道）。"""
    if total <= 0:
        return (0.0, 1.0)
    p = wins / total
    denom = 1.0 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    half = z * ((p * (1 - p) / total + z * z / (4 * total * total)) ** 0.5) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def pool_win_rate(dataset: Any, days: Sequence[int], *, markets: Sequence[str],
                  include_st: bool, horizon: int = H, progress=None) -> dict[int, float]:
    """逐日全池「持有到期为正」的比例，用作胜率的对照基准（一天一个浮点数）。"""
    keep = universe_filter(markets, include_st)
    size = len(dataset.calendar)
    result: dict[int, float] = {}
    for index, day in enumerate(days):
        wins = total = 0
        for stock in dataset.stocks.values():
            if not keep(stock):
                continue
            pos = stock.position(day)
            if pos is None:
                continue
            value = forward_return(stock, pos, day, size, horizon=horizon)
            if value is None:
                continue
            total += 1
            if value > 0:
                wins += 1
        if total:
            result[day] = wins / total
        if progress is not None and (index + 1) % 40 == 0:
            progress(index + 1, len(days))
    return result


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


#: 单次搜索最多保留的评分日数（超过就按每 N 天抽 1 天）。
#:
#: 定 1800：面板是「全股票 × 整天」的矩阵常驻内存，2020 起（1674 天）实测 worker RSS
#: 约 870MB，离 1.5G 的内存看门狗还有余量；2000 起（约 6300 个交易日）约 3.3G，会
#: 直接把面板自己撑死。用户 2026-12-03 把默认起点改到 2000-01-01，所以必须有这一层。
MAX_SCORING_DAYS = 1800

#: 一次**载入**的交易日上限（比评分上限更硬：它决定面板本身多大）。
#:
#: 抽稀只能减少「算多少天」，减不了「面板多大」—— 面板是整天 × 全股票的矩阵。
#: 所以起点早于这个上限时，只保留最近 MAX_PANEL_DAYS 个交易日，并在会话 message 里
#: 写明实际起点（页面上能看到），而不是悄悄跑不起来或被看门狗杀掉。
MAX_PANEL_DAYS = 1800


def panel_start_index(day_count: int, max_days: int = MAX_PANEL_DAYS) -> int:
    """面板从第几天开始载（前面的日子丢掉），返回切片起点。"""
    if max_days <= 0 or day_count <= max_days:
        return 0
    return day_count - max_days


def sampling_every(day_count: int, every: int = 1, max_days: int = MAX_SCORING_DAYS) -> int:
    """评分时「每 N 个交易日取 1 天」的 N（用户 2026-12-03 第 4 条带来的约束）。

    窗口太长时自动抽稀，覆盖的年份不变，只降低采样密度 —— 否则默认 2000 起根本载不动。
    抽稀比例会写进会话 message，页面上看得见，不是偷偷降精度。
    """
    step = max(1, int(every))
    if max_days > 0 and day_count > max_days:
        step = max(step, -(-day_count // max_days))   # ceil，避免 math 依赖
    return step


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
def _stats(wins: int, losses: int, win_sum: float, loss_sum: float) -> dict[str, Any]:
    """由四个累加量算 p / W / L / E / 分数。

    全局结果与「按档分流」的每一档都走这一份实现 —— 两边各写一遍公式的话，
    某次改口径只会改到一边，而另一边是无人值守跑的（这正是 ``mutate.py`` 当初
    被搬成单一出处的原因）。
    """
    resolved = wins + losses
    win_rate = (wins / resolved) if resolved else None
    avg_win = (win_sum / wins) if wins else None
    avg_loss = (loss_sum / losses) if losses else None
    expectancy: Optional[float]
    if resolved == 0:
        expectancy = None
    elif wins == 0:
        expectancy = -(loss_sum / resolved)
    elif losses == 0:
        expectancy = win_sum / resolved
    else:
        expectancy = win_rate * avg_win - (1 - win_rate) * avg_loss  # type: ignore[operator]
    score = None if expectancy is None else round(expectancy * SCALE, 1)
    return {
        "score": score,
        "win_rate": None if win_rate is None else round(win_rate, 4),
        "avg_win": None if avg_win is None else round(avg_win, 5),
        "avg_loss": None if avg_loss is None else round(avg_loss, 5),
        "expectancy": None if expectancy is None else round(expectancy, 5),
        "wins": wins,
        "resolved": resolved,
        "signals": resolved,
    }


def score_request(request: ScreenRequest, dataset: Any, baseline: Optional[Baseline],
                  days: Sequence[int],
                  pool_win: Optional[dict[int, float]] = None,
                  tier_key: Optional[Any] = None) -> dict[str, Any]:
    """回放一条条件，算出分数、胜率与显著性。返回的字典就是落库/上报的形状。

    ``baseline`` 只用来算 ``excess`` 与 ``t``（参考值，不进分数）；传 ``None``
    时这两个字段为 ``None``，分数照算 —— 绝对分不依赖基准。

    ``pool_win`` 是逐日全池胜率（``pool_win_rate`` 的产物），用来算
    ``win_base``（同期随机买的胜率）。传 ``None`` 时该字段为 ``None``。
    胜率的定义：**持有到期（d0+20 收盘）为正的命中占比**，不是「最高价摸到过」。

    ``tier_key(stock, pos)`` 给了就额外返回 ``by_tier``：把命中按档位分流，每档
    一套 p/W/L/E/分数。它和「分别回放带市值约束的条件」等价（见 ``tiers`` 模块
    docstring），所以 4 档只需一次回放。传 ``None`` 时结果形状与以前逐字相同。
    """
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
    wins = 0
    win_sum = 0.0     # 盈利样本的到期收益之和
    loss_sum = 0.0    # 亏损样本的到期亏损之和（取正数）
    returns: list[float] = []
    #: 档位 → [wins, losses, win_sum, loss_sum]；只有给了 tier_key 才会被填
    buckets: dict[str, list[float]] = {}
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
            value = forward_return(stock, pos, day, size)
            if value is not None:
                returns.append(value)
                if value > 0:
                    wins += 1
                    win_sum += value
                else:
                    loss_sum -= value
            if tier_key is not None:
                label = tier_key(stock, pos)
                if label is not None:
                    acc = buckets.get(label)
                    if acc is None:
                        acc = buckets[label] = [0, 0, 0.0, 0.0]
                    if value is not None:
                        if value > 0:
                            acc[0] += 1
                            acc[2] += value
                        else:
                            acc[1] += 1
                            acc[3] -= value
            day_sum += gain
            day_n += 1
        if day_n:
            hit_days.append(day)
            pool_raw = baseline.raw.get(day) if baseline is not None else None
            if pool_raw is not None:
                per_day.append(day_sum / day_n - pool_raw)

    return finalize_stats(hits, returns, wins, win_sum, loss_sum, per_day,
                          hit_days, days, baseline=baseline, pool_win=pool_win,
                          buckets=buckets, tier_key=tier_key)


def finalize_stats(hits: list[float], returns: list[float], wins: int,
                   win_sum: float, loss_sum: float, per_day: list[float],
                   hit_days: list[int], days: Sequence[int],
                   *, baseline: Optional[Baseline] = None,
                   pool_win: Optional[dict[int, float]] = None,
                   buckets: Optional[dict[str, list[float]]] = None,
                   tier_key: Optional[Any] = None) -> dict[str, Any]:
    """由累加器出最终结果 —— 收尾逻辑的单一出处。

    ``score_request``（单条回放）与 ``score_batch``（多条共用一次序列构建）都走这里。
    两边各写一份收尾的话，某天只改了一边，分数就会悄悄不同，而且不会有任何报错。
    """
    buckets = buckets or {}
    hit_mean = trimmed_mean(hits)
    pool_mean = baseline.mean_trimmed(hit_days) if baseline is not None else None
    excess = None
    if hit_mean is not None and pool_mean is not None:
        excess = hit_mean - pool_mean
    t_value = t_stat(per_day)

    resolved = len(returns)
    losses = resolved - wins
    base_stats = _stats(wins, losses, win_sum, loss_sum)
    win_rate = base_stats["win_rate"]
    avg_win = base_stats["avg_win"]
    avg_loss = base_stats["avg_loss"]
    expectancy = base_stats["expectancy"]
    score = base_stats["score"]
    win_base = None
    if pool_win is not None:
        picked = [pool_win[day] for day in hit_days if day in pool_win]
        if picked:
            win_base = sum(picked) / len(picked)
    ci_low, ci_high = wilson_interval(wins, resolved)
    return {
        "score": score,
        "score_abs": score,
        "win_rate": None if win_rate is None else round(win_rate, 4),
        "avg_win": None if avg_win is None else round(avg_win, 5),
        "avg_loss": None if avg_loss is None else round(avg_loss, 5),
        "expectancy": None if expectancy is None else round(expectancy, 5),
        "wins": wins,
        "resolved": resolved,
        "win_base": None if win_base is None else round(win_base, 4),
        "win_ci_low": None if win_rate is None else round(ci_low, 4),
        "win_ci_high": None if win_rate is None else round(ci_high, 4),
        "excess": None if excess is None else round(excess, 5),
        "mean_hit": None if hit_mean is None else round(hit_mean, 5),
        "mean_pool": None if pool_mean is None else round(pool_mean, 5),
        "t": None if t_value is None else round(t_value, 2),
        "signals": len(hits),
        "days_hit": len(hit_days),
        "days": len(days),
        "days_with_baseline": 0 if baseline is None else sum(
            1 for day in hit_days if day in baseline.trimmed),
        "horizon": H,
        "cost": COST,
        "mode": "expectancy",
        "by_tier": None if tier_key is None else {
            label: _stats(int(acc[0]), int(acc[1]), acc[2], acc[3])
            for label, acc in buckets.items()
        },
    }


def score_batch(requests: Sequence[ScreenRequest], dataset: Any,
                days: Sequence[int], *, baseline: Optional[Baseline] = None,
                pool_win: Optional[dict[int, float]] = None) -> list[dict[str, Any]]:
    """多条条件**共用一次序列构建**，逐条返回与 ``score_request`` 逐位相同的结果。

    为什么要有它：``engine._series`` 是逐股逐日构建的，占了回放时间的绝大部分。
    一次回放里评估 K 条条件，只要按「bar 需求的最大值」和「附加列需求的并集」各建
    一次序列，再对每条条件各判一次，代价就接近 1 条而不是 K 条。
    实测 71 条各跑一遍要 7 小时，共用之后十几分钟。

    硬约束：所有请求必须共用同一组 ``markets`` / ``include_st``（股票池不同就不能
    共用 ``keep``），否则直接报错 —— 静默按第一条的池子算才是灾难。
    ``trading_days`` 可以不同（``EvalContext`` 逐条件构造，``bars`` 取最大值）。
    """
    from ..fork_infer.engine import Engine  # 延迟导入：评分脚本要能单独 import

    if not requests:
        return []
    head = requests[0]
    keep = universe_filter(head.markets, head.include_st)
    for req in requests[1:]:
        if (tuple(req.markets) != tuple(head.markets)
                or bool(req.include_st) != bool(head.include_st)):
            raise ValueError("score_batch 要求所有条件共用同一组 markets / include_st")

    compiled_list = [compile_rule(req) for req in requests]
    bars = max(1, max(required_bars_of_group(c, int(r.trading_days))
                      for c, r in zip(compiled_list, requests)))
    columns: list[str] = []
    for compiled in compiled_list:
        for column in extras_columns_of(compiled):
            if column not in columns:
                columns.append(column)
    columns_set = frozenset(columns)

    engine = Engine(dataset, head)
    size = len(dataset.calendar)
    acc: list[dict[str, Any]] = [
        {"hits": [], "returns": [], "wins": 0, "win_sum": 0.0, "loss_sum": 0.0,
         "per_day": [], "hit_days": []}
        for _ in requests
    ]

    for day in days:
        window = dataset.calendar_window(day, bars)
        day_sum = [0.0] * len(requests)
        day_n = [0] * len(requests)
        for stock in dataset.stocks.values():
            if not keep(stock):
                continue
            pos = stock.position(day)
            if pos is None:
                continue
            series = engine._series(stock, pos, bars, columns_set)
            gain: Optional[float] = None
            skip = False
            for index, compiled in enumerate(compiled_list):
                context = EvalContext(calendar=window,
                                      trading_days=int(requests[index].trading_days),
                                      code=stock.code, name=stock.name)
                if not evaluate_node(compiled, series, context):
                    continue
                if gain is None:
                    gain = forward_gain(stock, pos, day, size)
                    if gain is None:
                        skip = True
                        break
                bucket = acc[index]
                bucket["hits"].append(gain)
                value = forward_return(stock, pos, day, size)
                if value is not None:
                    bucket["returns"].append(value)
                    if value > 0:
                        bucket["wins"] += 1
                        bucket["win_sum"] += value
                    else:
                        bucket["loss_sum"] -= value
                day_sum[index] += gain
                day_n[index] += 1
            if skip:
                continue
        for index in range(len(requests)):
            if day_n[index]:
                acc[index]["hit_days"].append(day)
                if baseline is not None:
                    pool_raw = baseline.raw.get(day)
                    if pool_raw is not None:
                        acc[index]["per_day"].append(day_sum[index] / day_n[index] - pool_raw)

    out: list[dict[str, Any]] = []
    for bucket in acc:
        out.append(finalize_stats(bucket["hits"], bucket["returns"], bucket["wins"],
                                  bucket["win_sum"], bucket["loss_sum"],
                                  bucket["per_day"], bucket["hit_days"], days,
                                  baseline=baseline, pool_win=pool_win))
    return out


def describe(result: dict[str, Any]) -> str:
    """一行摘要，给 CLI 与日志用：E×10 分数 + p / W / L 三个描述量。

    用户 2026-11-30：**不要随机列、不要和随机对比**，所以这里不再打印基准胜率
    （``win_base`` 仍然算出来放在返回值里，只是不进摘要、不进界面）。
    """
    score = result.get("score")
    score_text = "—" if score is None else f"{score:.1f}"
    win = result.get("win_rate")
    if win is None:
        win_text = "—"
    else:
        win_text = f"{win * 100:.1f}% n={result.get('resolved', 0)}"
    win_avg = result.get("avg_win")
    loss_avg = result.get("avg_loss")
    win_avg_text = "—" if win_avg is None else f"{win_avg * 100:.2f}%"
    loss_avg_text = "—" if loss_avg is None else f"{loss_avg * 100:.2f}%"
    expect = result.get("expectancy")
    expect_text = "—" if expect is None else f"{expect * 100:.2f}%"
    return (f"分数 {score_text}、胜率 {win_text}、平均盈利 {win_avg_text}、"
            f"平均亏损 {loss_avg_text}、期望 {expect_text}"
            f"（信号 {result.get('signals', 0)}，命中 {result.get('days_hit', 0)}"
            f"/{result.get('days', 0)} 天）")


__all__ = [
    "H", "COST", "TRIM", "SUSPEND_CAP", "SCALE",
    "Baseline", "forward_gain", "trimmed_mean", "t_stat",
    "universe_filter", "usable_days", "build_baseline", "score_request", "describe",
    "score_batch", "finalize_stats",
    "forward_return", "wilson_interval", "pool_win_rate",
]

# datetime 只用于类型注释里的日期，保留引用避免 linters 当成未使用
_ = _dt
