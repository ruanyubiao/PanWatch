"""技术条件的精确定义（规格 §9）。

设计要点
--------
每个条件是**单股谓词** ``evaluate(series, params, ctx) -> bool``，不是
「map → map」的批量过滤器。理由：条件树里 AND / OR 要短路求值，谓词形式天然
支持；也不必为每个条件复制一份行情数组。

三条约束（与规格 §1 的非功能目标一致）：
- **纯函数**：不改 ``series.bars``（指标缓存在 ``series.cache`` 里，是每只股票
  每根均线只算一次的惰性缓存，不影响结果）；
- **可单测**：构造 ``StockSeries`` 就能测，不需要数据库；
- **数据不足判 False 并置 ``ctx.insufficient``**，绝不抛异常 —— 抛异常只留给
  「不该发生」的程序错误（由端点转成 500）。

复权口径：均线与回退涨跌幅都只在**复权空间**（``c_adj = close × adj_factor``）
计算，否则除权缺口会被误判成「空头排列」。
"""

from __future__ import annotations

import datetime as _dt
import math
from array import array as _array
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------- 数据结构


@dataclass(frozen=True, slots=True)
class Bar:
    """一根**有效**日线（``open``/``close`` 都 > 0）。

    ``slots=True``：最坏情况要同时持有约 120 万根（5577 只 × 251 天），
    普通 dataclass 的 ``__dict__`` 会让内存峰值翻倍。
    """

    trade_date: _dt.date
    open: float
    close: float
    pre_close: float | None
    c_adj: float  # close × f


@dataclass
class BarExtras:
    """量价列（与 ``StockSeries.bars`` **按下标对齐**）。

    为什么不用往 ``Bar`` 里加字段：只有量价类条件才需要这些列，而 ``Bar`` 是
    全市场都要持有的对象（最坏 5577 只 × 251 天 ≈ 126 万根）。加 5 个 float 字段
    会让峰值多出约 150MB；用 ``array`` 平行数组、并且**只建请求真正用到的那几列**
    （见 ``repository.bars_sql``），不需要时一个字节都不付。

    ``traded`` 是**停牌标记**（0 = 当日无成交：``high/low`` 为 NULL、
    ``volume/amount/turnover_rate`` 都是 0）。实测云端 2026-10-21 三个条件完全等价
    （10 只停牌股三项同时成立），用它比拿 ``high IS NULL`` 当标记更明确，也省两列。

    没取的列是 ``None``；取到的列里缺失值是 ``NaN``。
    """

    traded: "_array"  # 0/1
    volume: "_array | None"  # 股
    amount: "_array | None"  # 元
    turnover: "_array | None"  # 百分数（管道已算好）
    #: 当日总市值（元）。只给总市值类条件用；停牌日也有值（停牌不改股本）
    mcap: "_array | None" = None
    #: 当日后复权最高价 / 最低价。只给「箱体」这类结构条件用（2026-12-03 新增）。
    #: 复权口径与 ``Bar.c_adj`` 一致：``high × adj_factor``，否则除权日会在箱体
    #: 中间凭空出现一个跳空缺口，把上下沿算歪。
    high: "_array | None" = None
    low: "_array | None" = None

    @classmethod
    def empty_for(cls, columns: "frozenset[str]") -> "BarExtras":
        def maybe(name: str) -> "_array | None":
            return _array("d") if name in columns else None

        return cls(
            traded=_array("b"),
            volume=maybe("volume"),
            amount=maybe("amount"),
            turnover=maybe("turnover_rate"),
            mcap=maybe("total_market_cap"),
            high=maybe("high"),
            low=maybe("low"),
        )


@dataclass
class StockSeries:
    """一只股票在窗口内的有效日线，按日期升序（最后一根应当是 asof）。"""

    symbol: str
    bars: list[Bar]
    by_date: dict[_dt.date, int] = field(default_factory=dict)
    # 指标惰性缓存：("ma", 20) → 值。只在单次请求、单只股票内有效。
    cache: dict[tuple, Any] = field(default_factory=dict)
    #: 量价列；请求里没有量价条件时为 None（见 ``BarExtras``）
    extras: BarExtras | None = None

    @classmethod
    def build(cls, symbol: str, bars: list[Bar], extras: BarExtras | None = None) -> "StockSeries":
        """同一天重复的行只保留第一条（库里有唯一键，这里只是防御）。"""
        ordered = sorted(bars, key=lambda b: b.trade_date)
        unique: list[Bar] = []
        for bar in ordered:
            if unique and unique[-1].trade_date == bar.trade_date:
                continue
            unique.append(bar)
        return cls(
            symbol=symbol,
            bars=unique,
            by_date={bar.trade_date: i for i, bar in enumerate(unique)},
            extras=extras,
        )

    def bar_on(self, day: _dt.date) -> Bar | None:
        index = self.by_date.get(day)
        return None if index is None else self.bars[index]

    def index_on(self, day: _dt.date) -> int | None:
        return self.by_date.get(day)


@dataclass
class EvalContext:
    """求值上下文。**每只股票新建一个** —— ``insufficient`` 不能跨股票共享。"""

    calendar: list[_dt.date]  # D[1..K]，下标 0 = asof
    trading_days: int  # W：统计类条件只看 D[1..W]
    insufficient: bool = False
    #: 候选行自带的代码/名称（6 位代码、名称含 ST 前缀）—— 只给「股票代码或名称
    #: 完整匹配」用，其他条件不读。默认空串，老测试不用改。
    code: str = ""
    name: str = ""


# ---------------------------------------------------------------- 参数模型


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


#：允许的均线周期（规格 §7.1 ``MA_PERIODS``）。库里有同名的 ma5..ma250 列，
#：但我们一律自己按 c_adj 现算，避免「库里的均线口径」和条件口径不一致。
MA_PERIODS: tuple[int, ...] = (5, 10, 20, 30, 60, 120, 250)


class MaOrderParams(_Strict):
    """均线排列的参数。

    ``n`` —— 倒数第几个交易日（默认 1 = 窗口最后一天，与加这个参数之前一致）。
    ``m`` —— 只给「范围内每日 / 范围内任意一天」两个变体用：倒数第 n～m 个交易日。
    """

    periods: list[int] = Field(default_factory=lambda: [5, 10, 20, 60])
    n: int = 1
    m: int = 1


class MaParams(_Strict):
    """股价站上均线：``period`` + 倒数第 ``n`` 日（范围变体用 ``m``）。"""

    period: int = 5
    n: int = 1
    m: int = 1


class NoParams(_Strict):
    pass


class CandleRangeParams(_Strict):
    """阴阳线计数：统计 D[n..m] 这段窗口（用户 2026-10-23 第 5 条）。

    ``m=0`` 是**哨兵**，表示「统计窗口的最后一天」＝ ``ctx.trading_days``。
    用哨兵而不是直接把 W 写进默认值：条件存成预设后再换统计窗口（30 → 60）时，
    「最后一天」应当跟着窗口走，而不是钉死在存下来那天的 30。
    """

    n: int = 1
    m: int = 0


#: 连续阳线：起点（倒数第几个交易日）+ 天数 的跨度上限
MAX_CONSECUTIVE_SPAN = 30


class ConsecutiveParams(_Strict):
    """从倒数第 ``start`` 个交易日起，连续 ``days`` 天每天都收阳。

    ``start=1`` 就是「最近 days 天」，与加这个参数之前的语义完全一致，
    所以老请求（只带 days）不需要迁移。
    """

    start: int = 1
    days: int = 4


class ChangePctParams(_Strict):
    n: int = 1
    min: float = -30
    max: float = 30


@dataclass(frozen=True)
class ConditionSpec:
    """一个条件的注册项。新增条件 = 注册一条 + 补测试。"""

    name: str
    params_model: type[BaseModel]
    #: (params, W) → 需要的日历根数（预热部分不算进窗口）
    #: 参数类型写成 Any：每个条件吃的是自己那个 params_model 的实例，
    #: 用 BaseModel 会让 Pyright 对 ``p.periods`` 这类访问报错
    required_bars: Callable[[Any, int], int]
    #: (params, W) → 中文错误清单
    validate: Callable[[Any, int], list[str]]
    #: 纯谓词；数据不足时置 ``ctx.insufficient`` 并返回 False
    evaluate: Callable[[StockSeries, Any, EvalContext], bool]
    #: 这个条件要从库里多取哪些列（``volume`` / ``amount`` / ``turnover_rate``）。
    #: 空 = 只用 OHLC。取数层按并集取列 —— 取数体积实测每多一列都涨，能省就省。
    extras_columns: tuple[str, ...] = ()
    #: 「股票代码 / 股票名称」这类**身份条件**：只比候选行自带的代码/名称，
    #: 不读日线。同一个 AND 组里出现多个身份条件时按「或」合并（见
    #: ``evaluator._merge_identity``），并且能下推成候选 SQL（见
    #: ``evaluator.identity_filter_groups``）。
    identity: bool = False


# ---------------------------------------------------------------- 指标


def ma(series: StockSeries, period: int) -> float | None:
    """最后一根起往前 ``period`` 根 ``c_adj`` 的算术平均；不足则 None。

    用**个股自己的**最后 period 根有效日线（停牌日顺延），与行情软件常见口径一致。
    同一只股票内多个条件共用结果（``series.cache``）。
    """
    key = ("ma", period)
    if key in series.cache:
        return series.cache[key]
    if period <= 0 or len(series.bars) < period:
        value: float | None = None
    else:
        total = 0.0
        for bar in series.bars[-period:]:
            total += bar.c_adj
        value = round(total / period, 6)
    series.cache[key] = value
    return value


def _r(value: float) -> float:
    """比较前统一保留 6 位，避免浮点尾差导致「看起来相等却判 >」。"""
    return round(float(value), 6)


# ---------------------------------------------------------------- 7 个条件


# ---------------------------------------------------------------- 按日定位
#
# 2026-10-23 第 6 条：「所有条件都能指定 倒数第N日」，原来没指定的一律等价于 N=1。
#
# 统一靠这三个小工具落地：
#   ``_offset_index`` 日历偏移（倒数第 k 日）→ 该股在 ``series.bars`` 里的下标
#   ``_each_day``     D[n..m] **每一天**都满足
#   ``_some_day``     D[n..m] **至少一天**满足
#
# 「缺数据」与「不满足」严格分开：缺数据一律 ``ctx.insufficient = True`` 且返回
# False，绝不把停牌 / 历史不足当成「条件不成立」悄悄放过去。


def _offset_index(series: StockSeries, ctx: EvalContext, offset: int) -> int | None:
    """日历偏移 ``offset``（0 = 窗口末日）→ 该股日线下标；越界或停牌缺行返回 None。"""
    if offset < 0 or offset >= len(ctx.calendar):
        ctx.insufficient = True
        return None
    index = series.index_on(ctx.calendar[offset])
    if index is None:
        ctx.insufficient = True
    return index


def _effective_m(params: Any, ctx: EvalContext) -> int:
    """区间终点 f：``0`` 是「窗口最后一天」的哨兵（见 ``CandleRangeParams``）。"""
    m = int(getattr(params, "m", 0) or 0)
    return ctx.trading_days if m <= 0 else m


def _each_day(
    series: StockSeries,
    ctx: EvalContext,
    first: int,
    last: int,
    check: Callable[[int], bool | None],
) -> bool:
    """日历偏移 ``[first, last)`` 每天都通过 ``check(index)``；``None`` = 数据不足。"""
    if last > len(ctx.calendar) or first < 0:
        ctx.insufficient = True
        return False
    for offset in range(first, last):
        index = _offset_index(series, ctx, offset)
        if index is None:
            return False
        result = check(index)
        if result is None:
            ctx.insufficient = True
            return False
        if not result:
            return False
    return True


def _some_day(
    series: StockSeries,
    ctx: EvalContext,
    first: int,
    last: int,
    check: Callable[[int], bool | None],
) -> bool:
    """日历偏移 ``[first, last)`` 至少一天通过；整天数都没数据 → 数据不足。"""
    if last > len(ctx.calendar):
        last = len(ctx.calendar)
    seen = False
    for offset in range(max(0, first), last):
        index = series.index_on(ctx.calendar[offset])
        if index is None:
            continue
        result = check(index)
        if result is None:
            continue
        seen = True
        if result:
            return True
    if not seen:
        ctx.insufficient = True
    return False


def _ma_order_at(series: StockSeries, index: int, periods: list[int], bullish: bool) -> bool | None:
    """第 ``index`` 根那天的均线排列；任一条均线算不出来返回 None。"""
    values: list[float] = []
    for period in sorted(set(periods)):
        value = _ma_at(series, index, period)
        if value is None:
            return None
        values.append(_r(value))
    if bullish:
        return all(values[i] > values[i + 1] for i in range(len(values) - 1))
    return all(values[i] < values[i + 1] for i in range(len(values) - 1))


def _close_above_at(series: StockSeries, index: int, period: int) -> bool | None:
    value = _ma_at(series, index, period)
    if value is None:
        return None
    return _r(series.bars[index].c_adj) > _r(value)


def _cross_at(series: StockSeries, index: int, fast: int, slow: int, upward: bool) -> bool | None:
    """第 ``index`` 根是否发生金叉 / 死叉（当天与前一根比较）。"""
    if index < 1:
        return None
    fast_now = _ma_at(series, index, fast)
    slow_now = _ma_at(series, index, slow)
    fast_prev = _ma_at(series, index - 1, fast)
    slow_prev = _ma_at(series, index - 1, slow)
    if fast_now is None or slow_now is None or fast_prev is None or slow_prev is None:
        return None
    if upward:
        return fast_prev <= slow_prev and fast_now > slow_now
    return fast_prev >= slow_prev and fast_now < slow_now


def _extreme_at(series: StockSeries, index: int, lookback: int, highest: bool) -> bool | None:
    """第 ``index`` 根收盘（复权）是否创前 ``lookback`` 根新高 / 新低。"""
    if lookback <= 0 or index - lookback < 0:
        return None
    last = series.bars[index].c_adj
    previous = [bar.c_adj for bar in series.bars[index - lookback : index]]
    return last > max(previous) if highest else last < min(previous)


# ---------------------------------------------------------------- 均线系列


def ma_bullish(series: StockSeries, params: MaOrderParams, ctx: EvalContext) -> bool:
    """倒数第 n 日：短期均线全在长期均线之上。"""
    index = _offset_index(series, ctx, int(params.n) - 1)
    if index is None:
        return False
    result = _ma_order_at(series, index, list(params.periods), bullish=True)
    if result is None:
        ctx.insufficient = True
        return False
    return result


def ma_bullish_all(series: StockSeries, params: MaOrderParams, ctx: EvalContext) -> bool:
    """D[n..m] 每一天都多头排列。"""
    return _each_day(
        series,
        ctx,
        int(params.n) - 1,
        int(params.m),
        lambda index: _ma_order_at(series, index, list(params.periods), bullish=True),
    )


def ma_bullish_any(series: StockSeries, params: MaOrderParams, ctx: EvalContext) -> bool:
    """D[n..m] 里至少有一天多头排列。"""
    return _some_day(
        series,
        ctx,
        int(params.n) - 1,
        int(params.m),
        lambda index: _ma_order_at(series, index, list(params.periods), bullish=True),
    )


def ma_bearish(series: StockSeries, params: MaOrderParams, ctx: EvalContext) -> bool:
    """倒数第 n 日：短期均线全在长期均线之下。"""
    index = _offset_index(series, ctx, int(params.n) - 1)
    if index is None:
        return False
    result = _ma_order_at(series, index, list(params.periods), bullish=False)
    if result is None:
        ctx.insufficient = True
        return False
    return result


def ma_bearish_all(series: StockSeries, params: MaOrderParams, ctx: EvalContext) -> bool:
    """D[n..m] 每一天都空头排列。"""
    return _each_day(
        series,
        ctx,
        int(params.n) - 1,
        int(params.m),
        lambda index: _ma_order_at(series, index, list(params.periods), bullish=False),
    )


def ma_bearish_any(series: StockSeries, params: MaOrderParams, ctx: EvalContext) -> bool:
    """D[n..m] 里至少有一天空头排列。"""
    return _some_day(
        series,
        ctx,
        int(params.n) - 1,
        int(params.m),
        lambda index: _ma_order_at(series, index, list(params.periods), bullish=False),
    )


def close_above_ma(series: StockSeries, params: MaParams, ctx: EvalContext) -> bool:
    """倒数第 n 日：收盘（复权）高于 MA(period)。"""
    index = _offset_index(series, ctx, int(params.n) - 1)
    if index is None:
        return False
    result = _close_above_at(series, index, int(params.period))
    if result is None:
        ctx.insufficient = True
        return False
    return result


def close_above_ma_all(series: StockSeries, params: MaParams, ctx: EvalContext) -> bool:
    """D[n..m] 每一天收盘都站上 MA(period)。"""
    return _each_day(
        series,
        ctx,
        int(params.n) - 1,
        int(params.m),
        lambda index: _close_above_at(series, index, int(params.period)),
    )


def close_above_ma_any(series: StockSeries, params: MaParams, ctx: EvalContext) -> bool:
    """D[n..m] 里至少有一天收盘站上 MA(period)。"""
    return _some_day(
        series,
        ctx,
        int(params.n) - 1,
        int(params.m),
        lambda index: _close_above_at(series, index, int(params.period)),
    )


# ---------------------------------------------------------------- 阴阳线计数


def _candle_span(params: Any, ctx: EvalContext) -> tuple[int, int]:
    """阴阳线计数的日历偏移区间 ``[first, last)``（M 支持「窗口最后一天」哨兵）。"""
    return int(getattr(params, "n", 1) or 1) - 1, _effective_m(params, ctx)


def _candle_counts(series: StockSeries, ctx: EvalContext, first: int, last: int) -> tuple[int, int, int]:
    """D[n..m] 内的（阳线, 阴线, 有效日线条数）。停牌日没有记录，不计入。"""
    bull = bear = seen = 0
    for offset in range(first, min(last, len(ctx.calendar))):
        bar = series.bar_on(ctx.calendar[offset])
        if bar is None:
            continue
        seen += 1
        if bar.close > bar.open:
            bull += 1
        elif bar.close < bar.open:
            bear += 1
    return bull, bear, seen


def more_bullish_candles(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """D[n..m] 里收阳的天数多于收阴的天数（平盘不计）。"""
    bull, bear, seen = _candle_counts(series, ctx, *_candle_span(params, ctx))
    if seen == 0:
        ctx.insufficient = True
        return False
    return bull > bear


def more_bearish_candles(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """D[n..m] 里收阴的天数多于收阳的天数（平盘不计）。"""
    bull, bear, seen = _candle_counts(series, ctx, *_candle_span(params, ctx))
    if seen == 0:
        ctx.insufficient = True
        return False
    return bear > bull


def _consecutive_bullish(series: StockSeries, params: ConsecutiveParams, ctx: EvalContext) -> bool:
    # 起点 = 倒数第 start 个交易日（start=1 → 日历下标 0），落到窗口末尾
    first = params.start - 1
    last = first + params.days  # 不含
    if last > len(ctx.calendar):
        ctx.insufficient = True
        return False
    for offset in range(first, last):
        index = series.index_on(ctx.calendar[offset])
        if index is None:
            # 停牌缺一条就不成立，也计入「数据不足」—— 这一条要求窗口内**每天都有**记录
            ctx.insufficient = True
            return False
        bar = series.bars[index]
        if not bar.close > bar.open:
            return False
    return True


def _day_change_pct(series: StockSeries, index: int) -> float | None:
    """单根日线的**真实涨跌幅**（%）：优先交易所 ``pre_close``，缺失才回退复权收盘。

    与 ``_change_pct`` 同一个口径，只是这里按**下标**取某一天（条件要连着看好几天）。
    """
    bar = series.bars[index]
    if bar.pre_close is not None and bar.pre_close > 0:
        return (bar.close / bar.pre_close - 1.0) * 100.0
    if index == 0:
        return None
    prev = series.bars[index - 1]
    if prev.c_adj <= 0:
        return None
    return (bar.c_adj / prev.c_adj - 1.0) * 100.0


def _consecutive_rising(series: StockSeries, params: ConsecutiveParams, ctx: EvalContext) -> bool:
    """连续 N 日**涨幅为正**（收盘 > 前收）。

    与 ``consecutive_bullish`` 的区别（用户要求两个条件分开、名字写清区别）：

    - ``consecutive_bullish``（阳线）看 **open → close**：低开高走的下跌日也算阳线；
    - ``consecutive_rising``（上涨）看 **pre_close → close**：那根低开回升但全天仍跌
      1.4% 的 K 线是阳线、但**不是**上涨。
    """
    first = params.start - 1
    last = first + params.days  # 不含
    if last > len(ctx.calendar):
        ctx.insufficient = True
        return False
    for offset in range(first, last):
        index = series.index_on(ctx.calendar[offset])
        if index is None:
            ctx.insufficient = True
            return False
        pct = _day_change_pct(series, index)
        if pct is None:
            ctx.insufficient = True
            return False
        if not _r(pct) > 0:
            return False
    return True


def _change_pct(series: StockSeries, params: ChangePctParams, ctx: EvalContext) -> bool:
    if params.n > len(ctx.calendar):
        ctx.insufficient = True
        return False
    index = series.index_on(ctx.calendar[params.n - 1])
    if index is None:
        ctx.insufficient = True
        return False
    bar = series.bars[index]

    # 优先用 pre_close：交易所前收已经处理过除权，结果和表格「涨跌」列一致。
    # 回退（pre_close 缺失）才用前一根有效日线的复权收盘。
    pct: float | None = None
    if bar.pre_close is not None and bar.pre_close > 0:
        pct = (bar.close / bar.pre_close - 1.0) * 100.0
    else:
        if index == 0:
            ctx.insufficient = True
            return False
        prev = series.bars[index - 1]
        if prev.c_adj <= 0:
            ctx.insufficient = True
            return False
        pct = (bar.c_adj / prev.c_adj - 1.0) * 100.0

    pct = round(pct, 2)
    return _r(params.min) < pct < _r(params.max)


# ---------------------------------------------------------------- 校验


def _validate_ma_order(params: MaOrderParams, trading_days: int) -> list[str]:
    periods = list(params.periods)
    if len(set(periods)) != len(periods):
        return ["均线周期不能重复"]
    if not 2 <= len(periods) <= 6:
        return ["均线周期至少选 2 个且不能重复"]
    bad = [p for p in periods if p not in MA_PERIODS]
    if bad:
        return [f"均线周期不合法：{bad[0]}（可选 {', '.join(str(p) for p in MA_PERIODS)}）"]
    return []


def _validate_ma(params: MaParams, trading_days: int) -> list[str]:
    if params.period not in MA_PERIODS:
        return ["均线周期不合法"]
    return []


def _day_limit(trading_days: int) -> int:
    """「倒数第 N 日」的上界 = 统计窗口（≤ 250）。"""
    return max(1, int(trading_days))


def _check_day(n: int, trading_days: int) -> list[str]:
    limit = _day_limit(trading_days)
    if not 1 <= int(n) <= limit:
        return [f"倒数第几个交易日需为 1 至 {limit} 的整数"]
    return []


def _check_span(n: int, m: int, trading_days: int) -> list[str]:
    """区间 N ≤ M ≤ 窗口，且跨度不超过 30 根（与量价条件同一套上限）。"""
    limit = _day_limit(trading_days)
    errors: list[str] = []
    if not 1 <= int(n) <= limit:
        errors.append(f"起点 n 需为 1 至 {limit} 的整数")
    if not int(n) <= int(m) <= limit:
        errors.append(f"终点 f 需为 {n} 至 {limit} 的整数（f ≥ n）")
    elif int(m) - int(n) + 1 > limit:
        # 跨度上限 = 统计窗口（用户 2026-10-22 第 8 条：30 不是常数）
        errors.append(f"区间跨度不能超过 {limit} 个交易日")
    return errors


def _validate_ma_order_day(params: MaOrderParams, trading_days: int) -> list[str]:
    return _validate_ma_order(params, trading_days) + _check_day(params.n, trading_days)


def _validate_ma_order_span(params: MaOrderParams, trading_days: int) -> list[str]:
    return _validate_ma_order(params, trading_days) + _check_span(params.n, params.m, trading_days)


def _validate_ma_day(params: MaParams, trading_days: int) -> list[str]:
    return _validate_ma(params, trading_days) + _check_day(params.n, trading_days)


def _validate_ma_span(params: MaParams, trading_days: int) -> list[str]:
    return _validate_ma(params, trading_days) + _check_span(params.n, params.m, trading_days)


def _validate_none(params: NoParams, trading_days: int) -> list[str]:
    return []


def _validate_candle_range(params: Any, trading_days: int) -> list[str]:
    """阴阳线计数：``m=0`` = 整个统计窗口（不套 30 根跨度上限，与加参数前一致）。

    显式给了 M（> 0）才按 D[n..m] 校验：N ≤ M ≤ 窗口、跨度 ≤ 30。
    """
    n = int(getattr(params, "n", 1) or 1)
    m = int(getattr(params, "m", 0) or 0)
    if m <= 0:
        return _check_day(n, trading_days)
    return _check_span(n, m, trading_days)


def _validate_consecutive(params: ConsecutiveParams, trading_days: int) -> list[str]:
    # 起点与天数各自 ≤ 窗口（跨度上限 = 统计窗口，见第 8 条），且两者合起来必须落在窗口内
    limit = _day_limit(trading_days)
    errors: list[str] = []
    if not 1 <= params.start <= limit:
        errors.append(f"倒数第几个交易日需为 1 至 {limit} 的整数")
    if not 1 <= params.days <= limit:
        errors.append(f"连续天数需为 1 至 {limit} 的整数")
    if not errors and params.start - 1 + params.days > limit:
        errors.append(f"起点与天数之和不能超过 {limit}（当前统计窗口上限）")
    return errors


def _validate_change_pct(params: ChangePctParams, trading_days: int) -> list[str]:
    errors: list[str] = []
    if not 1 <= params.n <= int(trading_days):
        errors.append("N 需为 1 至统计窗口之间的整数")
    if not params.min < params.max:
        errors.append("涨跌幅下限必须小于上限")
    elif not -100 <= params.min <= 1000 or not -100 <= params.max <= 1000:
        errors.append("涨跌幅需在 -100 至 1000 之间")
    return errors


# ---------------------------------------------------------------- 注册表

def _ma_need(periods: list[int]) -> int:
    return max(periods) if periods else 1


CONDITIONS: dict[str, ConditionSpec] = {
    # ---- 均线排列：倒数第 N 日 / 范围内每日 / 范围内任意一天（2026-10-23 第 3 条）
    "ma_bullish": ConditionSpec(
        name="ma_bullish",
        params_model=MaOrderParams,
        required_bars=lambda p, w: (int(p.n) - 1) + _ma_need(p.periods),
        validate=_validate_ma_order_day,
        evaluate=ma_bullish,
    ),
    "ma_bullish_all": ConditionSpec(
        name="ma_bullish_all",
        params_model=MaOrderParams,
        required_bars=lambda p, w: (int(p.m) - 1) + _ma_need(p.periods),
        validate=_validate_ma_order_span,
        evaluate=ma_bullish_all,
    ),
    "ma_bullish_any": ConditionSpec(
        name="ma_bullish_any",
        params_model=MaOrderParams,
        required_bars=lambda p, w: (int(p.m) - 1) + _ma_need(p.periods),
        validate=_validate_ma_order_span,
        evaluate=ma_bullish_any,
    ),
    "ma_bearish": ConditionSpec(
        name="ma_bearish",
        params_model=MaOrderParams,
        required_bars=lambda p, w: (int(p.n) - 1) + _ma_need(p.periods),
        validate=_validate_ma_order_day,
        evaluate=ma_bearish,
    ),
    "ma_bearish_all": ConditionSpec(
        name="ma_bearish_all",
        params_model=MaOrderParams,
        required_bars=lambda p, w: (int(p.m) - 1) + _ma_need(p.periods),
        validate=_validate_ma_order_span,
        evaluate=ma_bearish_all,
    ),
    "ma_bearish_any": ConditionSpec(
        name="ma_bearish_any",
        params_model=MaOrderParams,
        required_bars=lambda p, w: (int(p.m) - 1) + _ma_need(p.periods),
        validate=_validate_ma_order_span,
        evaluate=ma_bearish_any,
    ),
    "close_above_ma": ConditionSpec(
        name="close_above_ma",
        params_model=MaParams,
        required_bars=lambda p, w: (int(p.n) - 1) + int(p.period),
        validate=_validate_ma_day,
        evaluate=close_above_ma,
    ),
    "close_above_ma_all": ConditionSpec(
        name="close_above_ma_all",
        params_model=MaParams,
        required_bars=lambda p, w: (int(p.m) - 1) + int(p.period),
        validate=_validate_ma_span,
        evaluate=close_above_ma_all,
    ),
    "close_above_ma_any": ConditionSpec(
        name="close_above_ma_any",
        params_model=MaParams,
        required_bars=lambda p, w: (int(p.m) - 1) + int(p.period),
        validate=_validate_ma_span,
        evaluate=close_above_ma_any,
    ),
    # ---- 阴阳线计数：可指定 D[n..m]（M 默认 = 窗口最后一天）
    "more_bullish_candles": ConditionSpec(
        name="more_bullish_candles",
        params_model=CandleRangeParams,
        required_bars=lambda p, w: int(p.m) if int(p.m) > 0 else int(w),
        validate=_validate_candle_range,
        evaluate=more_bullish_candles,
    ),
    "more_bearish_candles": ConditionSpec(
        name="more_bearish_candles",
        params_model=CandleRangeParams,
        required_bars=lambda p, w: int(p.m) if int(p.m) > 0 else int(w),
        validate=_validate_candle_range,
        evaluate=more_bearish_candles,
    ),
    "consecutive_bullish": ConditionSpec(
        name="consecutive_bullish",
        params_model=ConsecutiveParams,
        # 起点之前那 start-1 根也要取到日历（窗口上限 30，实际影响很小）
        required_bars=lambda p, w: p.start - 1 + p.days,
        validate=_validate_consecutive,
        evaluate=_consecutive_bullish,
    ),
    "change_pct": ConditionSpec(
        name="change_pct",
        params_model=ChangePctParams,
        # +1：pre_close 缺失时要往回多取一根做回退
        required_bars=lambda p, w: p.n + 1,
        validate=_validate_change_pct,
        evaluate=_change_pct,
    ),
    "consecutive_rising": ConditionSpec(
        name="consecutive_rising",
        params_model=ConsecutiveParams,
        # 起点之前那 start-1 根也要取到日历；+1 给 pre_close 缺失时回退前一根
        required_bars=lambda p, w: p.start - 1 + p.days + 1,
        validate=_validate_consecutive,
        evaluate=_consecutive_rising,
    ),
}


# ==========================================================================
# 量价条件（2026-10 第二批）
#
# 设计：**指标是参数、形状是循环**，一条条件不写一份求值循环。
#
#   形状 single      倒数第 n 日
#   形状 all         D[n..m] 每一天都在区间内（任一缺数据 → 数据不足）
#   形状 any         D[n..m] 至少一天在区间内（缺数据的那天跳过）
#   形状 span        累计：涨跌幅算复权区间涨幅，量能算合计，量比算均值
#   形状 consecutive 起点 + 天数（复用 ConsecutiveParams 的语义）
#
# 指标 pct / turnover / volume / amount / vol_ratio，共 5 个取值分支；
# 形状 5 个 → 20 条注册项（pct 的 single 就是既有的 ``change_pct``）。
#
# 单位（界面口径，与行情表一致）：成交量**万手**、成交额**亿元**、换手率**百分数**、
# 涨跌幅**百分数**、量比**倍**。区间一律**开区间** :math:`lo < x < hi`。
#
# 停牌日：库里有行，但 ``volume/amount/turnover_rate = 0``、``high/low`` 为 NULL。
# 这类行按**数据不足**处理（不当 0 用）—— 否则「每日换手率 < 5%」会命中一堆停牌股。
# ==========================================================================

#: 量价 / 市值指标
METRICS: tuple[str, ...] = ("pct", "turnover", "volume", "amount", "vol_ratio", "market_cap")

#: 指标的界面名称（后端只用于拼错误文案，界面文案在前端）
_METRIC_LABEL: dict[str, str] = {
    "pct": "涨跌幅",
    "turnover": "换手率",
    "volume": "成交量",
    "amount": "成交额",
    "vol_ratio": "量比",
    "market_cap": "总市值",
}

#: 指标允许的取值边界（界面单位）
_METRIC_BOUNDS: dict[str, tuple[float, float]] = {
    "pct": (-100.0, 1000.0),
    "turnover": (0.0, 1000.0),
    "volume": (0.0, 1e9),
    "amount": (0.0, 1e9),
    "vol_ratio": (0.0, 1e6),
    "market_cap": (0.0, 1e6),
}

#: 参数缺省时的区间（正常请求里前端总会带全，这里只给程序化调用兜底）
_METRIC_DEFAULTS: dict[str, tuple[float, float]] = {
    "pct": (-30.0, 30.0),
    "turnover": (0.0, 30.0),
    "volume": (0.0, 100000.0),
    "amount": (0.0, 100.0),
    "vol_ratio": (0.0, 10.0),
    "market_cap": (0.0, 1000.0),
}

#: 量比默认回看几日均量（不含当日）
DEFAULT_VOL_RATIO_WINDOW = 5
#: 区间形状的跨度上限（与连续类条件一致）
MAX_VALUE_SPAN = 30
#: 「股票代码或名称」一次最多写几个
MAX_MATCH_TOKENS = 10

#: 指标 → 需要从库里多取的列（pct 用收盘价，不需要额外列）
_METRIC_COLUMN: dict[str, tuple[str, ...]] = {
    "pct": (),
    "turnover": ("turnover_rate",),
    "volume": ("volume",),
    "amount": ("amount",),
    "vol_ratio": ("volume",),
    "market_cap": ("total_market_cap",),
}


def _make_value_models(metric: str) -> tuple[type[BaseModel], type[BaseModel], type[BaseModel]]:
    """按指标生成三种形状的参数模型（缺省区间随指标走）。"""
    lo, hi = _METRIC_DEFAULTS[metric]

    class _Single(_Strict):
        n: int = 1
        min: float = lo
        max: float = hi
        #: 只有 vol_ratio 读它：量比 = 当日量 ÷ 前 window 日均量
        window: int = DEFAULT_VOL_RATIO_WINDOW

    class _Range(_Strict):
        n: int = 1
        m: int = 1
        min: float = lo
        max: float = hi
        window: int = DEFAULT_VOL_RATIO_WINDOW

    class _Consecutive(_Strict):
        start: int = 1
        days: int = 4
        min: float = lo
        max: float = hi
        window: int = DEFAULT_VOL_RATIO_WINDOW

    _Single.__name__ = f"{metric}_single_params"
    _Range.__name__ = f"{metric}_range_params"
    _Consecutive.__name__ = f"{metric}_consecutive_params"
    return _Single, _Range, _Consecutive


# ---------------------------------------------------------------- 取值


def _ma_at(series: StockSeries, index: int, period: int) -> float | None:
    """第 ``index`` 根往前 ``period`` 根的复权收盘均值（金叉/死叉要算昨天那根）。"""
    if period <= 0 or index + 1 < period:
        return None
    key = ("ma@", index, period)
    cached = series.cache.get(key, _MISSING)
    if cached is not _MISSING:
        return cached
    total = 0.0
    for bar in series.bars[index - period + 1 : index + 1]:
        total += bar.c_adj
    value = round(total / period, 6)
    series.cache[key] = value
    return value


_MISSING = object()


def _vol_ratio(series: StockSeries, index: int, window: int) -> float | None:
    """量比 = 当日成交量 ÷ 前 ``window`` 个**有量**交易日的均量（不含当日）。"""
    extras = series.extras
    volumes = None if extras is None else extras.volume
    if volumes is None or window <= 0:
        return None
    today = volumes[index]
    if not today or today <= 0:
        return None
    picked: list[float] = []
    cursor = index - 1
    while cursor >= 0 and len(picked) < window:
        value = volumes[cursor]
        if value and value > 0:
            picked.append(value)
        cursor -= 1
    if len(picked) < window:
        return None
    return today / (sum(picked) / window)


def _metric_at(series: StockSeries, index: int, metric: str, window: int) -> float | None:
    """某根日线上指标的值（已换算成界面单位）；停牌或缺列 → None。"""
    if metric == "pct":
        return _day_change_pct(series, index)
    extras = series.extras
    if extras is None:
        return None
    if metric == "market_cap":
        # 停牌日 total_market_cap 仍是有效值（停牌不改股本），所以**不**走 traded 判定
        column = extras.mcap
        if column is None:
            return None
        cap = column[index]
        if math.isnan(cap) or cap <= 0:
            return None
        return cap / 1e8  # 元 → 亿元
    if not extras.traded[index]:
        # 停牌行：volume/amount/turnover 都是 0，但「0 成交」不是事实，按缺数据处理
        return None
    if metric == "vol_ratio":
        return _vol_ratio(series, index, window)
    if metric == "turnover":
        column = extras.turnover
        divisor = 1.0
    elif metric == "volume":
        column = extras.volume
        divisor = 1e6  # 股 → 万手
    elif metric == "amount":
        column = extras.amount
        divisor = 1e8  # 元 → 亿元
    else:
        return None
    if column is None:
        return None
    value = column[index]
    return None if math.isnan(value) else value / divisor


# ---------------------------------------------------------------- 求值器


def _single_value(series: StockSeries, params: Any, ctx: EvalContext, metric: str) -> bool:
    """倒数第 N 日的指标落在区间内（开区间）。"""
    n = int(params.n)
    if n > len(ctx.calendar):
        ctx.insufficient = True
        return False
    index = series.index_on(ctx.calendar[n - 1])
    if index is None:
        ctx.insufficient = True
        return False
    value = _metric_at(series, index, metric, _window_of(params))
    if value is None:
        ctx.insufficient = True
        return False
    return _r(params.min) < _r(value) < _r(params.max)


def _all_value(series: StockSeries, params: Any, ctx: EvalContext, metric: str) -> bool:
    """倒数第 N～M 日的**每一天**都在区间内（开区间）。"""
    for offset in range(int(params.n) - 1, int(params.m)):
        if offset >= len(ctx.calendar):
            ctx.insufficient = True
            return False
        index = series.index_on(ctx.calendar[offset])
        if index is None:
            ctx.insufficient = True
            return False
        value = _metric_at(series, index, metric, _window_of(params))
        if value is None:
            ctx.insufficient = True
            return False
        if not _r(params.min) < _r(value) < _r(params.max):
            return False
    return True


def _any_value(series: StockSeries, params: Any, ctx: EvalContext, metric: str) -> bool:
    """倒数第 N～M 日里**至少有一天**在区间内（开区间）。"""
    seen = False
    for offset in range(int(params.n) - 1, int(params.m)):
        if offset >= len(ctx.calendar):
            break
        index = series.index_on(ctx.calendar[offset])
        if index is None:
            continue
        value = _metric_at(series, index, metric, _window_of(params))
        if value is None:
            continue
        seen = True
        if _r(params.min) < _r(value) < _r(params.max):
            return True
    if not seen:
        # 区间内一天数据都没有 —— 是「算不出来」，不是「不满足」
        ctx.insufficient = True
    return False


def _span_value(series: StockSeries, params: Any, ctx: EvalContext, metric: str) -> bool:
    """区间口径：涨跌幅算复权区间涨幅、量能算合计、量比算均值，结果落在区间内。"""
    near, far = int(params.n) - 1, int(params.m) - 1
    if far >= len(ctx.calendar):
        ctx.insufficient = True
        return False
    indexes: list[int] = []
    for offset in range(near, far + 1):
        index = series.index_on(ctx.calendar[offset])
        if index is None:
            ctx.insufficient = True
            return False
        indexes.append(index)
    window = _window_of(params)
    if metric == "pct":
        # 区间涨跌幅用**后复权**价，否则除权日会算出假涨幅
        newest = series.bars[indexes[0]]
        oldest = series.bars[indexes[-1]]
        if oldest.c_adj <= 0:
            ctx.insufficient = True
            return False
        value = (newest.c_adj / oldest.c_adj - 1.0) * 100.0
    elif metric == "vol_ratio":
        values = [
            item
            for item in (_metric_at(series, index, metric, window) for index in indexes)
            if item is not None
        ]
        if not values:
            ctx.insufficient = True
            return False
        value = sum(values) / len(values)
    else:
        total = 0.0
        for index in indexes:
            item = _metric_at(series, index, metric, window)
            if item is None:
                ctx.insufficient = True
                return False
            total += item
        value = total
    return _r(params.min) < _r(value) < _r(params.max)


def _consecutive_value(series: StockSeries, params: Any, ctx: EvalContext, metric: str) -> bool:
    """自倒数第 start 日起连续 days 天，每天都落在区间内。"""
    first = int(params.start) - 1
    last = first + int(params.days)
    if last > len(ctx.calendar):
        ctx.insufficient = True
        return False
    for offset in range(first, last):
        index = series.index_on(ctx.calendar[offset])
        if index is None:
            ctx.insufficient = True
            return False
        value = _metric_at(series, index, metric, _window_of(params))
        if value is None:
            ctx.insufficient = True
            return False
        if not _r(params.min) < _r(value) < _r(params.max):
            return False
    return True


# ---------------------------------------------------------------- 校验


def _check_value_range(params: Any, metric: str) -> list[str]:
    lo, hi = _METRIC_BOUNDS[metric]
    label = _METRIC_LABEL[metric]
    errors: list[str] = []
    if not _r(params.min) < _r(params.max):
        errors.append(f"{label}下限必须小于上限")
    elif not lo <= params.min <= hi or not lo <= params.max <= hi:
        errors.append(f"{label}需在 {lo:g} 至 {hi:g} 之间")
    return errors


def _check_window(params: Any) -> list[str]:
    if not 1 <= int(params.window) <= 60:
        return ["量比回看天数需为 1 至 60 的整数"]
    return []


def _validate_value_single(metric: str):
    def run(params: Any, trading_days: int) -> list[str]:
        limit = max(1, int(trading_days))
        errors: list[str] = []
        if not 1 <= int(params.n) <= limit:
            errors.append(f"N 需为 1 至 {limit} 之间的整数")
        errors.extend(_check_value_range(params, metric))
        if metric == "vol_ratio":
            errors.extend(_check_window(params))
        return errors

    return run


def _validate_value_range(metric: str):
    def run(params: Any, trading_days: int) -> list[str]:
        limit = max(1, int(trading_days))
        errors: list[str] = []
        if not 1 <= int(params.n) <= limit:
            errors.append(f"起点 n 需为 1 至 {limit} 的整数")
        if not int(params.n) <= int(params.m) <= limit:
            errors.append(f"终点 f 需为 n 至 {limit} 的整数（f ≥ n）")
        elif int(params.m) - int(params.n) + 1 > _day_limit(trading_days):
            errors.append(f"区间跨度不能超过 {_day_limit(trading_days)} 个交易日")
        errors.extend(_check_value_range(params, metric))
        if metric == "vol_ratio":
            errors.extend(_check_window(params))
        return errors

    return run


def _validate_value_consecutive(metric: str):
    def run(params: Any, trading_days: int) -> list[str]:
        errors = _validate_consecutive(ConsecutiveParams(start=params.start, days=params.days), trading_days)
        errors.extend(_check_value_range(params, metric))
        if metric == "vol_ratio":
            errors.extend(_check_window(params))
        return errors

    return run


# ---------------------------------------------------------------- 根数


def _warmup(metric: str, params: Any) -> int:
    """条件本身之外还需要多取几根。"""
    if metric == "pct":
        return 1  # pre_close 缺失时回退前一根
    if metric == "vol_ratio":
        return max(1, int(params.window))
    return 0


def _required_single(metric: str):
    return lambda p, w: int(p.n) + _warmup(metric, p)


def _required_range(metric: str):
    return lambda p, w: int(p.m) + _warmup(metric, p)


def _required_consecutive(metric: str):
    return lambda p, w: int(p.start) - 1 + int(p.days) + _warmup(metric, p)


# ---------------------------------------------------------------- 每个条件一个函数
#
# 用户要求：**每个条件是单独的函数**。以前注册表里是 `_single_eval("turnover")`
# 这样的闭包 —— 读不出这条条件在算什么，也没法单独测、单独改。现在一条条件一个
# 具名函数，语义写在 docstring 里；循环形状的实现仍共享上面那五个「内核」
# （`_single_value` / `_all_value` / `_any_value` / `_span_value` /
# `_consecutive_value`），所以改形状口径不用改 20 多个函数、也不会各写一份走偏。


def _window_of(params: Any) -> int:
    """量比的回看天数；其他条件没有这个字段。"""
    return int(getattr(params, "window", DEFAULT_VOL_RATIO_WINDOW))


# ---- 涨跌幅（第 N 日就是既有的 change_pct，不再重复注册）


def change_pct_all(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日**每一天**的涨跌幅都在区间内（开区间）。"""
    return _all_value(series, params, ctx, "pct")


def change_pct_any(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日**至少一天**的涨跌幅在区间内（开区间）。"""
    return _any_value(series, params, ctx, "pct")


def change_pct_span(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """区间涨跌幅（后复权）落在区间内（开区间）。"""
    return _span_value(series, params, ctx, "pct")


# ---- 换手率


def turnover_single(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N 日换手率落在区间内（开区间，百分数）。"""
    return _single_value(series, params, ctx, "turnover")


def turnover_all(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日每天的换手率都在区间内（开区间）。"""
    return _all_value(series, params, ctx, "turnover")


def turnover_any(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日至少一天的换手率在区间内（开区间）。"""
    return _any_value(series, params, ctx, "turnover")


def turnover_span(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """区间累计换手率（各日之和）落在区间内（开区间）。"""
    return _span_value(series, params, ctx, "turnover")


# ---- 成交量


def volume_single(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N 日成交量落在区间内（开区间，万手）。"""
    return _single_value(series, params, ctx, "volume")


def volume_all(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日每天的成交量都在区间内（开区间，万手）。"""
    return _all_value(series, params, ctx, "volume")


def volume_any(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日至少一天的成交量在区间内（开区间，万手）。"""
    return _any_value(series, params, ctx, "volume")


def volume_span(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """区间累计成交量落在区间内（开区间，万手）。"""
    return _span_value(series, params, ctx, "volume")


# ---- 成交额


def amount_single(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N 日成交额落在区间内（开区间，亿元）。"""
    return _single_value(series, params, ctx, "amount")


def amount_all(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日每天的成交额都在区间内（开区间，亿元）。"""
    return _all_value(series, params, ctx, "amount")


def amount_any(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日至少一天的成交额在区间内（开区间，亿元）。"""
    return _any_value(series, params, ctx, "amount")


def amount_span(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """区间累计成交额落在区间内（开区间，亿元）。"""
    return _span_value(series, params, ctx, "amount")


# ---- 量比（放量 / 缩量）


def vol_ratio_single(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N 日量比落在区间内（开区间，倍）。"""
    return _single_value(series, params, ctx, "vol_ratio")


def vol_ratio_all(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日每天的量比都在区间内（开区间）。"""
    return _all_value(series, params, ctx, "vol_ratio")


def vol_ratio_any(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日至少一天的量比在区间内（开区间）。"""
    return _any_value(series, params, ctx, "vol_ratio")


def vol_ratio_avg(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """区间平均量比落在区间内（开区间）。"""
    return _span_value(series, params, ctx, "vol_ratio")


def vol_ratio_consecutive(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """自倒数第 start 日起连续 days 天量比都落在区间内（开区间）。"""
    return _consecutive_value(series, params, ctx, "vol_ratio")


# ---- 总市值（历史值来自 stock_daily.total_market_cap，停牌日也有值）


def market_cap_single(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N 日的总市值落在区间内（开区间，亿元）。"""
    return _single_value(series, params, ctx, "market_cap")


def market_cap_all(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日每天的总市值都在区间内（开区间，亿元）。"""
    return _all_value(series, params, ctx, "market_cap")


def market_cap_any(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """倒数第 N～M 日至少一天的总市值在区间内（开区间，亿元）。"""
    return _any_value(series, params, ctx, "market_cap")


# ---------------------------------------------------------------- 注册


#: (条件名, 指标, 形状, 求值函数) —— 求值函数**一条一个**
_VALUE_CONDITIONS: tuple[tuple[str, str, str, Callable[..., bool]], ...] = (
    ("change_pct_all", "pct", "all", change_pct_all),
    ("change_pct_any", "pct", "any", change_pct_any),
    ("change_pct_span", "pct", "span", change_pct_span),
    ("turnover_single", "turnover", "single", turnover_single),
    ("turnover_all", "turnover", "all", turnover_all),
    ("turnover_any", "turnover", "any", turnover_any),
    ("turnover_span", "turnover", "span", turnover_span),
    ("volume_single", "volume", "single", volume_single),
    ("volume_all", "volume", "all", volume_all),
    ("volume_any", "volume", "any", volume_any),
    ("volume_span", "volume", "span", volume_span),
    ("amount_single", "amount", "single", amount_single),
    ("amount_all", "amount", "all", amount_all),
    ("amount_any", "amount", "any", amount_any),
    ("amount_span", "amount", "span", amount_span),
    ("vol_ratio_single", "vol_ratio", "single", vol_ratio_single),
    ("vol_ratio_all", "vol_ratio", "all", vol_ratio_all),
    ("vol_ratio_any", "vol_ratio", "any", vol_ratio_any),
    ("vol_ratio_avg", "vol_ratio", "span", vol_ratio_avg),
    ("vol_ratio_consecutive", "vol_ratio", "consecutive", vol_ratio_consecutive),
    ("market_cap_single", "market_cap", "single", market_cap_single),
    ("market_cap_all", "market_cap", "all", market_cap_all),
    ("market_cap_any", "market_cap", "any", market_cap_any),
)

_VALUE_MODELS: dict[str, tuple[type[BaseModel], type[BaseModel], type[BaseModel]]] = {
    metric: _make_value_models(metric) for metric in METRICS
}


def _value_spec(
    name: str, metric: str, shape: str, evaluate: Callable[..., bool]
) -> ConditionSpec:
    """把一个具名求值函数接上参数模型 / 校验 / 根数。"""
    single_model, range_model, consecutive_model = _VALUE_MODELS[metric]
    if shape == "single":
        params_model = single_model
        validate = _validate_value_single(metric)
        required = _required_single(metric)
    elif shape in ("all", "any", "span"):
        params_model = range_model
        validate = _validate_value_range(metric)
        required = _required_range(metric)
    else:
        params_model = consecutive_model
        validate = _validate_value_consecutive(metric)
        required = _required_consecutive(metric)
    return ConditionSpec(
        name=name,
        params_model=params_model,
        required_bars=required,
        validate=validate,
        evaluate=evaluate,
        extras_columns=_METRIC_COLUMN[metric],
    )


def _build_value_conditions() -> dict[str, ConditionSpec]:
    return {
        name: _value_spec(name, metric, shape, evaluate)
        for name, metric, shape, evaluate in _VALUE_CONDITIONS
    }


CONDITIONS.update(_build_value_conditions())


# ==========================================================================
# 总市值阈值（> / ≥ / < / ≤）＋ 股票代码 / 股票名称（各自一个条件）
#
# 用户 2026-10-21：把「总市值」从基础筛选搬进条件列表 —— 基础筛选只做市场 / ST，
# 市值也要能参与 AND / OR 组合，并且能按历史某一天算。
# ==========================================================================


class MarketCapOpParams(_Strict):
    """总市值阈值：``op`` + ``value``（亿元），比较的是**倒数第 n 个交易日**那根。"""

    op: Literal["gt", "gte", "lt", "lte"] = "gte"
    value: float = 100.0
    #: 倒数第几个交易日（默认 1 = 窗口末日，与加这个参数之前一致）
    n: int = 1


class StockCodeParams(_Strict):
    """股票代码（6 位）完整匹配；多个用逗号 / 顿号 / 空格分隔。"""

    text: str = ""


class StockNameParams(_Strict):
    """股票名称**完整匹配**（可带也可不带 ST / *ST 这类前缀）。"""

    text: str = ""


def market_cap_op(series: StockSeries, params: MarketCapOpParams, ctx: EvalContext) -> bool:
    """倒数第 n 日的总市值与阈值比较（gt / gte / lt / lte），单位亿元。"""
    index = _offset_index(series, ctx, int(params.n) - 1)
    if index is None:
        return False
    cap = _metric_at(series, index, "market_cap", 0)
    if cap is None:
        ctx.insufficient = True
        return False
    limit = _r(params.value)
    if params.op == "gt":
        return _r(cap) > limit
    if params.op == "gte":
        return _r(cap) >= limit
    if params.op == "lt":
        return _r(cap) < limit
    return _r(cap) <= limit


def stock_code(series: StockSeries, params: StockCodeParams, ctx: EvalContext) -> bool:
    """股票代码完整相等（6 位），不做模糊匹配。"""
    tokens = _match_tokens(params.text)
    if not tokens:
        ctx.insufficient = True
        return False
    return ctx.code in tokens


def stock_name(series: StockSeries, params: StockNameParams, ctx: EvalContext) -> bool:
    """股票名称完整相等；比对时忽略 ``ST/*ST/XD/XR`` 这类前缀，写不写都能命中。"""
    tokens = _match_tokens(params.text)
    if not tokens:
        ctx.insufficient = True
        return False
    raw = (ctx.name or "").strip()
    bare = _bare_name(raw)
    for token in tokens:
        if token == raw:
            return True
        if bare and _bare_name(token) == bare:
            return True
    return False


#: 名称前缀里「不是名字本身」的部分（ST 系列 + 除权除息标记）
_NAME_PREFIXES: tuple[str, ...] = ("*ST", "SST", "S*ST", "ST", "XD", "XR", "DR")


def _bare_name(name: str) -> str:
    """去掉开头的 ST / *ST / XD / XR / DR（可能叠两个，如 *ST 与 XD）。"""
    text = (name or "").strip()
    trimmed = True
    while trimmed and text:
        trimmed = False
        for prefix in _NAME_PREFIXES:
            if text.upper().startswith(prefix):
                text = text[len(prefix) :].strip()
                trimmed = True
                break
    return text


def _validate_market_cap_op(params: MarketCapOpParams, trading_days: int) -> list[str]:
    lo, hi = _METRIC_BOUNDS["market_cap"]
    errors: list[str] = []
    if not lo <= params.value <= hi:
        errors.append(f"总市值需在 {lo:g} 至 {hi:g} 亿元之间")
    errors.extend(_check_day(params.n, trading_days))
    return errors


def _validate_stock_code(params: StockCodeParams, trading_days: int) -> list[str]:
    tokens = _match_tokens(params.text)
    if not tokens:
        return ["请填写股票代码"]
    if len(tokens) > MAX_MATCH_TOKENS:
        return [f"一次最多 {MAX_MATCH_TOKENS} 个股票代码"]
    return []


def _validate_stock_name(params: StockNameParams, trading_days: int) -> list[str]:
    tokens = _match_tokens(params.text)
    if not tokens:
        return ["请填写股票名称"]
    if len(tokens) > MAX_MATCH_TOKENS:
        return [f"一次最多 {MAX_MATCH_TOKENS} 个股票名称"]
    if any(len(token) > 20 for token in tokens):
        return ["股票名称过长"]
    return []


CONDITIONS.update(
    {
        "market_cap": ConditionSpec(
            name="market_cap",
            params_model=MarketCapOpParams,
            required_bars=lambda p, w: int(p.n),
            validate=_validate_market_cap_op,
            evaluate=market_cap_op,
            extras_columns=("total_market_cap",),
        ),
        "stock_code": ConditionSpec(
            name="stock_code",
            params_model=StockCodeParams,
            required_bars=lambda p, w: 1,
            validate=_validate_stock_code,
            evaluate=stock_code,
            identity=True,
        ),
        "stock_name": ConditionSpec(
            name="stock_name",
            params_model=StockNameParams,
            required_bars=lambda p, w: 1,
            validate=_validate_stock_name,
            evaluate=stock_name,
            identity=True,
        ),
    }
)


# ==========================================================================
# 第二批：连续下跌 / 连续缩量 / 创 M 日新高新低 / 均线金叉死叉
#          ＋「股票代码或名称完整匹配」
# ==========================================================================


class LookbackParams(_Strict):
    """回看 M 根（创 M 日新高/新低），在倒数第 ``n`` 日判断。"""

    m: int = 20
    n: int = 1


class BoxParams(_Strict):
    """箱体横盘 → 突破 → 回踩确认，**整条链路一个条件**（用户 2026-12-03 定稿）。

    语义：**今天是「箱体突破后回踩确认日」才命中**（买入点 = 次日开盘）。不是
    「今天处在一个箱体里」—— 那是这条条件的前半段，单独看它没有交易含义。

    判定顺序（任何一步不过就算没命中，够快，不回溯解释）：

    1. 市值分档（A3）：<中盘上限 = 中小盘档，<大盘上限 = 大盘档，≥上限不做。
    2. 找突破日：最近 ``retest_days`` 个交易日内，收盘 > 箱体上沿 ``brk_pct``、
       当日涨幅 ≥ ``brk_chg_pct``、当日成交额 ≥ 箱体日均 ``brk_amt_x`` 倍
       （超过 ``brk_amt_cap_x`` 倍视为一次性出货，判不成立；填 0 关掉这条）。
    3. 箱体（B）：突破日**之前** ``box_days`` 根日线构成矩形 —— 振幅
       ``amp_min``～``amp_max``、首尾净位移 ≤ ``max_disp``、日均成交额 ≥
       ``amt_min_wan`` 万元且 ≥ 前置 ``pre_amt_days`` 日均的 ``amt_vs_pre_pct``。
    4. 前置下跌（A1）：箱体之前 ``pre_days`` 根里出现过的最高收盘，要高出箱体
       上沿 ``pre_drop_pct`` —— 保证箱体「远离套牢区」，不是一路贴着天花板横。
    5. 回踩（D）：突破后最低价第一次回到上沿 ``retest_tol_pct`` 以内那天，就是
       「回踩确认起点」；**命中日 = 那一天，或其后 ``retest_valid_days`` 个交易日
       内**（0 = 只有回踩当天算），且今天收阳；从突破日到今天收盘从不跌破上沿
       ``retest_hold_pct``。

    ``require_retest=False`` 时退化成「突破当天就命中」，只用于调试比对，默认关。

    形状部分的额外护栏（触碰 / 摆动点 / 中段 / 斜率 / 插针）默认用 2026-12-04 调参后
    的一组值（pre_drop 8、amp_min 4、max_disp 25、tol_zone 20、retest_tol 6、
    retest_valid 5），沪市主板实测 0.53 只/日；插针 2% 与突破量能上限 6 倍刻意没动 ——
    它们挡的是「箱体带影线」和「一次性巨量出货」，放松了就不是这条策略了。
    它们的作用是挡掉「单边通道伪装成矩形」，与上面的 A/B/C/D 是叠加关系，不是替代。
    """

    # ---- 市值分档与长度（A1/A2/A3）
    #: 中盘上限（亿元）：低于它是中小盘档。与 ``fork_screen.tiers`` 的
    #: 「中盘/大盘」分界同源（2026-12-07 起是 100，初版是 150）
    cap_mid_yi: float = 100.0
    #: 大盘上限（亿元）：高于它就不做（超大盘）
    cap_large_yi: float = 300.0
    #: 中小盘档的箱体长度（交易日）
    box_days_small: int = 60
    #: 大盘档的箱体长度（交易日）
    box_days_large: int = 120
    #: 中小盘档的前置下跌回看（交易日）
    pre_days_small: int = 120
    #: 大盘档的前置下跌回看（交易日）
    pre_days_large: int = 250
    #: 前置最高收盘需高出箱体上沿多少（%）才算「跌下来过」
    pre_drop_pct: float = 8.0

    # ---- 箱体（B）
    #: 振幅下限 / 上限（%）
    amp_min: float = 4.0
    amp_max: float = 35.0
    #: 首尾收盘净位移上限（%）
    max_disp: float = 25.0
    #: 箱体日均成交额下限（万元）
    amt_min_wan: float = 3000.0
    #: 箱体日均成交额 / 前置 ``pre_amt_days`` 日均（%），下限
    amt_vs_pre_pct: float = 50.0
    #: 计算「前置日均」的窗口（交易日）
    pre_amt_days: int = 60

    # ---- 突破（C）
    #: 收盘高出上沿（%）
    brk_pct: float = 2.0
    #: 突破日涨幅下限（%）
    brk_chg_pct: float = 2.5
    #: 突破日成交额 / 箱体日均，下限（倍）
    brk_amt_x: float = 1.8
    #: 突破日成交额 / 箱体日均，上限（倍）；0 = 不设上限
    brk_amt_cap_x: float = 6.0

    # ---- 回踩（D）
    #: 突破后多少个交易日内回踩
    retest_days: int = 15
    #: 最低价进入上沿多少（%）以内算回踩到位
    retest_tol_pct: float = 6.0
    #: 回踩全程收盘不得跌破上沿多少（%）
    retest_hold_pct: float = 2.0
    #: 第一次回踩之后，多少个交易日内仍然算有效（0 = 只有回踩当天算）
    retest_valid_days: int = 5
    #: False = 不要回踩，突破当天即命中（只用于调试）
    require_retest: bool = True

    # ---- 形状护栏（2026-12-04 调参后的默认值）
    #: 触碰 / 摆动点的容差（占箱体高度的百分比）
    tol_zone: float = 20.0
    #: 摆动点左右各看几根
    swing: int = 3
    #: 上沿、下沿各至少几次触碰
    min_touch: int = 2
    #: 中段（去掉上下各 20%）收盘占比下限（%）
    mid_ratio: float = 50.0
    #: 回归斜率上限（窗口涨幅口径，%）
    max_slope: float = 10.0
    #: 越界插针容差（%）：窗口内最高价不得超过上沿这么多，0 = 关闭
    #: 2026-12-03 校准值 0.5 实际上等于「箱体里不允许带影线」，整条链路一年只出
    #: 几次信号；按用户 2026-12-03 的决定放宽到 2.0。
    spike_pct: float = 2.0


class MaCrossParams(_Strict):
    """金叉 / 死叉：``fast``、``slow`` + 倒数第 ``n`` 日（范围变体用 ``m``）。"""

    fast: int = 5
    slow: int = 10
    n: int = 1
    m: int = 1


class StockMatchParams(_Strict):
    """股票代码或名称，**完整匹配**；多个用逗号/顿号/空格分隔。"""

    text: str = ""


def _consecutive_falling(series: StockSeries, params: ConsecutiveParams, ctx: EvalContext) -> bool:
    """连续 N 日下跌（收盘 < 前收）—— ``consecutive_rising`` 的镜像。"""
    first = params.start - 1
    last = first + params.days
    if last > len(ctx.calendar):
        ctx.insufficient = True
        return False
    for offset in range(first, last):
        index = series.index_on(ctx.calendar[offset])
        if index is None:
            ctx.insufficient = True
            return False
        pct = _day_change_pct(series, index)
        if pct is None:
            ctx.insufficient = True
            return False
        if not _r(pct) < 0:
            return False
    return True


def _extreme(series: StockSeries, params: LookbackParams, ctx: EvalContext, highest: bool) -> bool:
    """倒数第 n 日：收盘（复权）相对它之前的 M 根创出新高 / 新低（不含当天）。"""
    index = _offset_index(series, ctx, int(params.n) - 1)
    if index is None:
        return False
    result = _extreme_at(series, index, int(params.m), highest)
    if result is None:
        ctx.insufficient = True
        return False
    return result


def _quantile(values: list[float], q: float) -> float:
    """线性插值分位数，与 ``numpy.quantile`` 默认口径一致（回测脚本用的就是它）。"""
    ordered = sorted(values)
    pos = q * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(ordered) - 1)
    weight = pos - lo
    return ordered[lo] * (1 - weight) + ordered[hi] * weight


def _box_shape(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    params: BoxParams,
) -> tuple[float, float] | None:
    """窗口是不是一个矩形：是就返回 (上沿, 下沿)，否则 ``None``。

    上/下沿取最高价 95 分位、最低价 5 分位：一根插针能把 20 日箱体撑成 40%，
    之后所有「触碰」判定都会失真。分位把那一根挡在外面，再用 ``spike_pct``
    单独约束「不允许有越过上沿太多的插针」。
    """
    m = len(highs)
    if m < 20:
        return None
    upper = _quantile(highs, 0.95)
    lower = _quantile(lows, 0.05)
    height = upper - lower
    if height <= 0 or lower <= 0:
        return None

    rate = height / lower * 100.0
    if rate < float(params.amp_min) or rate > float(params.amp_max):
        return None

    mean_close = sum(closes) / m
    if mean_close <= 0:
        return None
    zone = height * float(params.tol_zone) / 100.0

    # 触碰：上沿 / 下沿各至少 min_touch 次，且最早与最晚一次相隔 >= 5 根
    up_touch = [i for i, high in enumerate(highs) if high >= upper - zone]
    lo_touch = [i for i, low in enumerate(lows) if low <= lower + zone]
    if len(up_touch) < int(params.min_touch) or len(lo_touch) < int(params.min_touch):
        return None
    if up_touch[-1] - up_touch[0] < 5 or lo_touch[-1] - lo_touch[0] < 5:
        return None

    k = int(params.swing)
    if m <= 2 * k:
        return None
    swing_high = 0
    swing_low = 0
    for i in range(k, m - k):
        high = highs[i]
        if high >= upper - zone and all(
            high >= highs[i - j] and high >= highs[i + j] for j in range(1, k + 1)
        ):
            swing_high += 1
        low = lows[i]
        if low <= lower + zone and all(
            low <= lows[i - j] and low <= lows[i + j] for j in range(1, k + 1)
        ):
            swing_low += 1
    # 上下各要两个摆动点：只碰到不算，碰完还拐头才算一条被验证过的边
    if swing_high < 2 or swing_low < 2:
        return None

    # 净位移：必须是横盘，不能是缓慢阴跌或上升通道
    move = abs(closes[-1] - closes[0])
    if move / height > 0.5:
        return None
    if move / mean_close * 100.0 > float(params.max_disp):
        return None
    t_mean = (m - 1) / 2.0
    t_var = sum((i - t_mean) ** 2 for i in range(m))
    slope = sum((i - t_mean) * (c - mean_close) for i, c in enumerate(closes)) / t_var
    if abs(slope) * m / mean_close * 100.0 > float(params.max_slope):
        return None

    # 中段要有货：排除「贴下沿走一段 + 贴上沿走一段」的假矩形
    band_low = lower + 0.2 * height
    band_high = upper - 0.2 * height
    middle = sum(1 for c in closes if band_low <= c <= band_high)
    if middle / m * 100.0 < float(params.mid_ratio):
        return None

    # 单根异常：被一根大阳 / 大阴主宰的窗口不是箱体
    if sum(1 for i in range(m) if (highs[i] - lows[i]) / mean_close > 0.6 * height) > 1:
        return None

    # 越界插针
    spike = float(params.spike_pct)
    if spike > 0 and max(highs) > upper * (1 + spike / 100.0):
        return None
    return upper, lower


def _valid(value: float) -> bool:
    return value == value and value > 0


def box(series: StockSeries, params: BoxParams, ctx: EvalContext) -> bool:
    """箱体 → 突破 → 回踩确认（整条链路，见 :class:`BoxParams`）。

    命中含义：**今天就是回踩确认日**，买入点在次日开盘。用**后复权**的最高 /
    最低价（与 ``c_adj`` 同口径）；停牌日（``high`` 为 NaN）在箱体窗口里剔掉，
    剔除后不足 80% 判数据不足。
    """
    extras = series.extras
    if (
        extras is None
        or extras.high is None
        or extras.low is None
        or extras.amount is None
        or extras.mcap is None
    ):
        ctx.insufficient = True
        return False

    bars = series.bars
    last = len(bars) - 1
    if last < 1:
        ctx.insufficient = True
        return False

    mcap = extras.mcap[last]
    if not _valid(mcap):
        ctx.insufficient = True
        return False
    cap_large = float(params.cap_large_yi) * 1e8
    if cap_large > 0 and mcap > cap_large:
        # 超大盘不在 A3 的分档口径里（只给到「大盘 < 300 亿」），不做
        return False
    small = mcap < float(params.cap_mid_yi) * 1e8
    box_days = int(params.box_days_small if small else params.box_days_large)
    pre_days = int(params.pre_days_small if small else params.pre_days_large)
    if box_days < 20 or pre_days < 0:
        return False

    # 「回踩日收阳」是最便宜的过滤，先做，避免为 5000 只票白算箱体
    require_retest = bool(params.require_retest)
    if require_retest and not (_r(bars[last].close) > _r(bars[last].open)):
        return False

    retest_days = max(0, int(params.retest_days))
    brk_pct = float(params.brk_pct)
    brk_chg = float(params.brk_chg_pct)
    brk_x = float(params.brk_amt_x)
    brk_cap_x = float(params.brk_amt_cap_x)
    amt_min = float(params.amt_min_wan) * 1e4
    amt_vs_pre = float(params.amt_vs_pre_pct)
    pre_amt_days = max(1, int(params.pre_amt_days))
    pre_drop = float(params.pre_drop_pct)
    tol = float(params.retest_tol_pct)
    hold = float(params.retest_hold_pct)
    retest_valid = max(0, int(params.retest_valid_days))

    # 突破日从最近往回找；找到一条成立就命中
    for off in range(1, retest_days + 1) if require_retest else (0,):
        b = last - off
        box_end = b - 1
        box_start = box_end - box_days + 1
        pre_start = box_start - pre_days
        pre_amt_start = box_start - pre_amt_days
        if box_start < 0 or pre_start < 0 or pre_amt_start < 0:
            ctx.insufficient = True
            return False

        # C5：突破当日涨幅（最便宜，先判）
        change = _day_change_pct(series, b)
        if change is None:
            continue
        if _r(change) < brk_chg:
            continue

        highs: list[float] = []
        lows: list[float] = []
        closes: list[float] = []
        amounts: list[float] = []
        for i in range(box_start, box_end + 1):
            high = extras.high[i]
            low = extras.low[i]
            if not _valid(high) or not _valid(low):
                continue
            highs.append(high)
            lows.append(low)
            closes.append(bars[i].c_adj)
            amounts.append(extras.amount[i])
        if len(highs) < box_days * 0.8:
            ctx.insufficient = True
            return False

        shape = _box_shape(highs, lows, closes, params)
        if shape is None:
            continue
        upper, _lower = shape

        # C4：收盘高出上沿（比的是**复权**收盘，与上沿同口径）
        if not _r(bars[b].c_adj) > _r(upper * (1 + brk_pct / 100.0)):
            continue

        valid_amounts = [a for a in amounts if _valid(a)]
        if not valid_amounts:
            continue
        box_amt = sum(valid_amounts) / len(valid_amounts)
        if box_amt < amt_min:
            continue

        # B3：吸筹而不是出货 —— 不低于前置日均的 amt_vs_pre_pct
        pre_amounts = [
            extras.amount[i] for i in range(pre_amt_start, box_start) if _valid(extras.amount[i])
        ]
        if pre_amounts:
            pre_avg = sum(pre_amounts) / len(pre_amounts)
            if pre_avg > 0 and box_amt < pre_avg * amt_vs_pre / 100.0:
                continue

        # A1：箱体之前要有过下跌（最高收盘高出上沿 pre_drop_pct）
        pre_high = 0.0
        for i in range(pre_start, box_start):
            if bars[i].c_adj > pre_high:
                pre_high = bars[i].c_adj
        if pre_drop > 0 and pre_high < upper * (1 + pre_drop / 100.0):
            continue

        # C6：突破量能倍数（过高视为一次性出货）
        amount_b = extras.amount[b]
        if not _valid(amount_b):
            continue
        ratio = amount_b / box_amt
        if _r(ratio) < brk_x:
            continue
        if brk_cap_x > 0 and _r(ratio) > brk_cap_x:
            continue

        if not require_retest:
            return True

        # D：突破后第一次回踩日；命中日 = 回踩当天，或其后 retest_valid 天内
        #（回踩日之后到今天仍不得收盘破位，一旦破位整个信号作废）
        floor = upper * (1 - hold / 100.0)
        touch_limit = upper * (1 + tol / 100.0)
        first_touch = None
        for t in range(b + 1, last + 1):
            if _r(bars[t].c_adj) < _r(floor):
                first_touch = -1
                break
            low_t = extras.low[t]
            if _valid(low_t) and _r(low_t) <= _r(touch_limit):
                first_touch = t
                break
        if first_touch is None or first_touch < 0:
            continue
        if last > first_touch + retest_valid:
            continue
        if first_touch < last:
            broken = False
            for t in range(first_touch + 1, last + 1):
                if _r(bars[t].c_adj) < _r(floor):
                    broken = True
                    break
            if broken:
                continue
        return True
    return False


def new_high(series: StockSeries, params: LookbackParams, ctx: EvalContext) -> bool:
    """倒数第 n 日收盘（复权）创前 M 个交易日新高，不含当天。"""
    return _extreme(series, params, ctx, highest=True)


def new_low(series: StockSeries, params: LookbackParams, ctx: EvalContext) -> bool:
    """倒数第 n 日收盘（复权）创前 M 个交易日新低，不含当天。"""
    return _extreme(series, params, ctx, highest=False)


def _cross(series: StockSeries, params: MaCrossParams, ctx: EvalContext, upward: bool) -> bool:
    """倒数第 n 日是否发生金叉 / 死叉。"""
    index = _offset_index(series, ctx, int(params.n) - 1)
    if index is None:
        return False
    result = _cross_at(series, index, int(params.fast), int(params.slow), upward)
    if result is None:
        ctx.insufficient = True
        return False
    return result


def ma_golden_cross(series: StockSeries, params: MaCrossParams, ctx: EvalContext) -> bool:
    """倒数第 n 日：快线上一交易日不高于慢线、当天高于慢线。"""
    return _cross(series, params, ctx, upward=True)


def ma_dead_cross(series: StockSeries, params: MaCrossParams, ctx: EvalContext) -> bool:
    """倒数第 n 日：快线上一交易日不低于慢线、当天低于慢线。"""
    return _cross(series, params, ctx, upward=False)


def ma_golden_cross_any(series: StockSeries, params: MaCrossParams, ctx: EvalContext) -> bool:
    """D[n..m] 里至少有一天发生金叉。"""
    return _some_day(
        series,
        ctx,
        int(params.n) - 1,
        int(params.m),
        lambda index: _cross_at(series, index, int(params.fast), int(params.slow), True),
    )


def ma_dead_cross_any(series: StockSeries, params: MaCrossParams, ctx: EvalContext) -> bool:
    """D[n..m] 里至少有一天发生死叉。"""
    return _some_day(
        series,
        ctx,
        int(params.n) - 1,
        int(params.m),
        lambda index: _cross_at(series, index, int(params.fast), int(params.slow), False),
    )


def _match_tokens(text: str) -> list[str]:
    raw = (text or "").replace("，", ",").replace("、", ",").replace(";", ",").replace("；", ",")
    tokens: list[str] = []
    for chunk in raw.split(","):
        for token in chunk.split():
            if token:
                tokens.append(token)
    return tokens


def _stock_match(series: StockSeries, params: StockMatchParams, ctx: EvalContext) -> bool:
    """代码（6 位）或名称（含 ST 前缀）**完整相等**才算命中。"""
    tokens = _match_tokens(params.text)
    if not tokens:
        ctx.insufficient = True
        return False
    return ctx.code in tokens or ctx.name in tokens


def identity_tokens(
    spec: ConditionSpec, params: Any
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """身份条件里的 (代码词表, 名称词表)。**同一条件内的多个词是「或」**。

    名称返回**剥掉 ST/XD/XR/DR 前缀**后的形式：求值侧比对前也剥前缀，所以
    ``ST爱柯迪`` 与 ``爱柯迪`` 等价。SQL 层只拿它做超集过滤（``name LIKE '%词'``），
    多放进来的行由 Python 精确判掉 —— 快但是绝不漏。
    """
    if not spec.identity:
        return (), ()
    tokens = _match_tokens(getattr(params, "text", "") or "")
    if not tokens:
        return (), ()
    if spec.name == "stock_code":
        return tuple(tokens), ()
    names = tuple(_bare_name(token) for token in tokens if _bare_name(token))
    if spec.name == "stock_name":
        return (), names
    # stock_match：代码或名称，两边都要
    return tuple(tokens), names


def consecutive_shrinking(series: StockSeries, params: Any, ctx: EvalContext) -> bool:
    """连续缩量：自倒数第 start 日起连续 days 天量比都落在区间内（默认上限 1）。"""
    return _consecutive_value(series, params, ctx, "vol_ratio")


def _validate_box(params: BoxParams, trading_days: int) -> list[str]:
    """箱体-突破-回踩参数校验。

    窗口上限固定，**不跟** ``trading_days``（统计窗口）走：``box`` 的
    ``required_bars`` 会自己把取数根数顶到「前置下跌 + 箱体 + 回踩」，所以
    「统计窗口 30 天 + 箱体 60 天」是合法组合，不该被 W 卡住。
    """
    errors: list[str] = []
    if not 1 <= float(params.cap_mid_yi) < float(params.cap_large_yi) <= 20000:
        errors.append("市值分档需满足「中盘上限 < 大盘上限」，且在 1–20000 亿之间")
    if not 20 <= int(params.box_days_small) <= 250:
        errors.append("中小盘箱体长度需为 20 至 250 个交易日")
    if not 20 <= int(params.box_days_large) <= 400:
        errors.append("大盘箱体长度需为 20 至 400 个交易日")
    if not 0 <= int(params.pre_days_small) <= 500:
        errors.append("中小盘前置下跌回看需为 0 至 500 个交易日")
    if not 0 <= int(params.pre_days_large) <= 500:
        errors.append("大盘前置下跌回看需为 0 至 500 个交易日")
    if not 0 <= float(params.pre_drop_pct) <= 90:
        errors.append("前置下跌幅度需为 0% 至 90%")
    if not 0.5 <= float(params.amp_min) < float(params.amp_max) <= 100:
        errors.append("振幅下限需小于上限，且都在 0.5% 至 100% 之间")
    if not 1 <= float(params.max_disp) <= 100:
        errors.append("净位移上限需为 1% 至 100%")
    if not 0 <= float(params.amt_min_wan) <= 10_000_000:
        errors.append("箱体日均成交额需为 0 至 1000 亿元")
    if not 1 <= int(params.pre_amt_days) <= 250:
        errors.append("前置日均窗口需为 1 至 250 个交易日")
    if not 0 <= float(params.amt_vs_pre_pct) <= 1000:
        errors.append("箱体日均 / 前置日均需为 0% 至 1000%")
    if not 0 <= float(params.brk_pct) <= 50:
        errors.append("突破幅度需为 0% 至 50%")
    if not 0 <= float(params.brk_chg_pct) <= 30:
        errors.append("突破日涨幅需为 0% 至 30%")
    if not 0.1 <= float(params.brk_amt_x) <= 50:
        errors.append("突破量能倍数需为 0.1 至 50 倍")
    if not 0 <= float(params.brk_amt_cap_x) <= 100:
        errors.append("突破量能上限需为 0 至 100 倍（0 = 不设上限）")
    if not 1 <= int(params.retest_days) <= 60:
        errors.append("回踩窗口需为 1 至 60 个交易日")
    if not 1 <= float(params.retest_tol_pct) <= 30:
        errors.append("回踩容差需为 1% 至 30%")
    if not 0 <= float(params.retest_hold_pct) <= 30:
        errors.append("回踩不破位幅度需为 0% 至 30%")
    if not 0 <= int(params.retest_valid_days) <= 30:
        errors.append("回踩有效天数需为 0 至 30 个交易日")
    if not 1 <= float(params.tol_zone) <= 50:
        errors.append("触碰容差需为箱体高度的 1% 至 50%")
    if not 1 <= int(params.swing) <= 10:
        errors.append("摆动窗口需为 1 至 10 根")
    if not 1 <= int(params.min_touch) <= 5:
        errors.append("最少触碰次数需为 1 至 5")
    if not 0 <= float(params.mid_ratio) <= 100:
        errors.append("中段占比需为 0% 至 100%")
    if not 0 <= float(params.max_slope) <= 100:
        errors.append("斜率上限需为 0% 至 100%")
    if not 0 <= float(params.spike_pct) <= 20:
        errors.append("越界插针容差需为 0% 至 20%")
    return errors


def _validate_lookback(params: LookbackParams, trading_days: int) -> list[str]:
    limit = min(max(1, int(trading_days)), 250)
    errors: list[str] = []
    if not 1 <= int(params.m) <= limit:
        errors.append(f"回看天数需为 1 至 {limit} 的整数")
    errors.extend(_check_day(params.n, trading_days))
    return errors


def _validate_ma_cross(params: MaCrossParams, trading_days: int) -> list[str]:
    if params.fast not in MA_PERIODS or params.slow not in MA_PERIODS:
        return [f"均线周期不合法（可选 {', '.join(str(p) for p in MA_PERIODS)}）"]
    if params.fast >= params.slow:
        return ["快线周期必须小于慢线周期"]
    return []


def _validate_ma_cross_day(params: MaCrossParams, trading_days: int) -> list[str]:
    return _validate_ma_cross(params, trading_days) + _check_day(params.n, trading_days)


def _validate_ma_cross_span(params: MaCrossParams, trading_days: int) -> list[str]:
    return _validate_ma_cross(params, trading_days) + _check_span(params.n, params.m, trading_days)


def _validate_stock_match(params: StockMatchParams, trading_days: int) -> list[str]:
    tokens = _match_tokens(params.text)
    if not tokens:
        return ["请填写股票代码或名称"]
    if len(tokens) > MAX_MATCH_TOKENS:
        return [f"一次最多 {MAX_MATCH_TOKENS} 个股票代码或名称"]
    if any(len(token) > 20 for token in tokens):
        return ["股票代码或名称过长"]
    return []


CONDITIONS.update(
    {
        "consecutive_falling": ConditionSpec(
            name="consecutive_falling",
            params_model=ConsecutiveParams,
            required_bars=lambda p, w: p.start - 1 + p.days + 1,
            validate=_validate_consecutive,
            evaluate=_consecutive_falling,
        ),
        "consecutive_shrinking": ConditionSpec(
            name="consecutive_shrinking",
            params_model=_VALUE_MODELS["vol_ratio"][2],
            required_bars=_required_consecutive("vol_ratio"),
            validate=_validate_value_consecutive("vol_ratio"),
            evaluate=consecutive_shrinking,
            extras_columns=("volume",),
        ),
        "new_high": ConditionSpec(
            name="new_high",
            params_model=LookbackParams,
            required_bars=lambda p, w: (int(p.n) - 1) + int(p.m) + 1,
            validate=_validate_lookback,
            evaluate=new_high,
        ),
        "box": ConditionSpec(
            name="box",
            params_model=BoxParams,
            # 前置下跌 + 箱体 + 回踩窗口 + 突破日偏移，全用**最大档**算：
            # 中小盘档用不到这么多，但少取一根就会让大盘档静默判 false
            required_bars=lambda p, w: (
                max(int(p.pre_days_small), int(p.pre_days_large))
                + max(int(p.box_days_small), int(p.box_days_large))
                + int(p.retest_days)
                + 2
            ),
            validate=_validate_box,
            evaluate=box,
            extras_columns=("high", "low", "amount", "total_market_cap"),
        ),
        "new_low": ConditionSpec(
            name="new_low",
            params_model=LookbackParams,
            required_bars=lambda p, w: (int(p.n) - 1) + int(p.m) + 1,
            validate=_validate_lookback,
            evaluate=new_low,
        ),
        "ma_golden_cross": ConditionSpec(
            name="ma_golden_cross",
            params_model=MaCrossParams,
            required_bars=lambda p, w: (int(p.n) - 1) + int(p.slow) + 1,
            validate=_validate_ma_cross_day,
            evaluate=ma_golden_cross,
        ),
        "ma_dead_cross": ConditionSpec(
            name="ma_dead_cross",
            params_model=MaCrossParams,
            required_bars=lambda p, w: (int(p.n) - 1) + int(p.slow) + 1,
            validate=_validate_ma_cross_day,
            evaluate=ma_dead_cross,
        ),
        "ma_golden_cross_any": ConditionSpec(
            name="ma_golden_cross_any",
            params_model=MaCrossParams,
            required_bars=lambda p, w: (int(p.m) - 1) + int(p.slow) + 1,
            validate=_validate_ma_cross_span,
            evaluate=ma_golden_cross_any,
        ),
        "ma_dead_cross_any": ConditionSpec(
            name="ma_dead_cross_any",
            params_model=MaCrossParams,
            required_bars=lambda p, w: (int(p.m) - 1) + int(p.slow) + 1,
            validate=_validate_ma_cross_span,
            evaluate=ma_dead_cross_any,
        ),
        "stock_match": ConditionSpec(
            name="stock_match",
            params_model=StockMatchParams,
            # 至少返回 1：K=0 会让取数层整段跳过（连日历都不取），股票就全被当成「数据不足」
            required_bars=lambda p, w: 1,
            validate=_validate_stock_match,
            evaluate=_stock_match,
            identity=True,
        ),
    }
)


def extras_columns_of(rule: Any) -> frozenset[str]:
    """编译后的树要用到哪些额外列（取数层据此决定 SELECT 加哪几列）。

    空集 = 只用 OHLC，一分钱不付。量比条件也要 ``volume``。
    """
    used: set[str] = set()
    children = getattr(rule, "children", ())
    for child in children:
        if hasattr(child, "children"):
            used |= extras_columns_of(child)
        else:
            used |= set(child.spec.extras_columns)
    return frozenset(used)
