"""向量化条件求值内核（大涨评分/条件探索共用）。

为什么要有它
------------
``score_batch`` 把「一批条件共用一次序列构建」做掉之后，profile 显示剩余时间的
分布变成：``_span_value`` 292s / 347s（84%）、``index_on`` 144M 次字典查找 87s、
``_metric_at`` 28M 次 32s，而 ``_series`` 只剩 12.5s（3.6%）。

也就是说瓶颈不再是「建序列」，而是「每个 (股票 × 评估日 × 条件) 都做一遍纯
Python 循环」。本模块把这一层换成 numpy：

* 面板只解一次，指标按 (股票 × 全局交易日) 落成 float64 矩阵；
* 一条条件整棵树的求值变成若干次 (S × D) 布尔矩阵运算；
* 命中集再按「日优先、股票次之」的顺序回灌给 ``finalize_stats`` —— 累加顺序与
  标量路径逐字相同，所以 p / W / L / E / 分数不会因为求和顺序而漂。

逐位一致的三条纪律
------------------
1. 数据列是 float32（``array("f")``），必须 ``astype(float64)`` 后参与运算，
   否则 Python ``float(f32)`` 与 numpy 的隐式提升会给出不同的中间值。
2. 任何「求和」都按标量路径的顺序逐项累加（``acc = acc + term``），不用
   ``cumsum`` 差值 —— cumsum 只保证数学相等，不保证浮点逐位相等。
3. 比较前对值做与 ``_r`` 相同的 6 位取整。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from .evaluator import CompiledCondition, CompiledGroup, required_bars_of_group
from .scoring import universe_filter

#: 与 ``conditions._r`` 一致
ROUND = 6


def _r(value: float) -> float:
    return round(float(value), ROUND)


def _round_arr(values: np.ndarray) -> np.ndarray:
    return np.round(values, ROUND)


@dataclass
class FastPanel:
    """一次任务的面板：股票 × 全局交易日的列式矩阵（懒加载指标）。"""

    calendar: list[Any]
    stocks: list[Any]
    pos: np.ndarray                     # (S, G) int32，-1 = 该股当日无 K 线
    _local: dict[str, tuple[np.ndarray, np.ndarray]] = field(default_factory=dict)
    _glob: dict[str, np.ndarray] = field(default_factory=dict)

    # ---------------------------------------------------------------- 建面板
    @classmethod
    def build(cls, dataset: Any, markets: Sequence[str], include_st: bool) -> "FastPanel":
        keep = universe_filter(markets, include_st)
        stocks = [stock for stock in dataset.stocks.values() if keep(stock)]
        size, days = len(stocks), len(dataset.calendar)
        pos = np.full((size, days), -1, dtype=np.int32)
        for row, stock in enumerate(stocks):
            dates = np.asarray(stock.dates, dtype=np.int64)
            if dates.size:
                pos[row, dates] = np.arange(dates.size, dtype=np.int32)
        return cls(calendar=list(dataset.calendar), stocks=stocks, pos=pos)

    # ---------------------------------------------------------------- 本地列
    def local(self, name: str) -> tuple[np.ndarray, np.ndarray]:
        """本地矩阵：``(values, lengths)``，values 形状 (S, L)，尾部 NaN 填充。

        ``local index`` 与 ``StockData`` 自己的下标对齐 —— 均线必须按「本股连续
        的 K 线」算（停牌日没有记录，不能按日历日拉平）。
        """
        cached = self._local.get(name)
        if cached is not None:
            return cached
        lengths = np.array([len(stock) for stock in self.stocks], dtype=np.int32)
        width = int(lengths.max()) if lengths.size else 0
        values = np.full((len(self.stocks), width), np.nan, dtype=np.float64)
        for row, stock in enumerate(self.stocks):
            column = getattr(stock, name)
            if column is None or not len(column):
                continue
            data = np.asarray(column, dtype=np.float64)[: lengths[row]]
            values[row, : data.size] = data
        self._local[name] = (values, lengths)
        return values, lengths

    # ---------------------------------------------------------------- 全局列
    def _scatter(self, key: str, values: np.ndarray) -> np.ndarray:
        """本地矩阵 → 全局矩阵 (S, G)，缺席位置 NaN。"""
        cached = self._glob.get(key)
        if cached is not None:
            return cached
        size, days = self.pos.shape
        out = np.full((size, days), np.nan, dtype=np.float64)
        for row, stock in enumerate(self.stocks):
            dates = np.asarray(stock.dates, dtype=np.int64)
            if not dates.size:
                continue
            out[row, dates] = values[row, : dates.size]
        self._glob[key] = out
        return out

    def metric(self, metric: str, window: int = 0) -> np.ndarray:
        """``_metric_at`` 的矩阵版：返回 (S, G) float64，缺数据 = NaN。"""
        key = f"{metric}:{window}"
        cached = self._glob.get(key)
        if cached is not None:
            return cached
        if metric == "pct":
            values = self._pct_local()
        elif metric == "vol_ratio":
            values = self._vol_ratio_local(window)
        elif metric == "turnover":
            values = self.local("turnover")[0]
        elif metric == "volume":
            values = self.local("volume")[0] / 1e6
        elif metric == "amount":
            values = self.local("amount")[0] / 1e8
        elif metric == "market_cap":
            values = self.local("mcap")[0] / 1e8
            values = np.where(values > 0, values, np.nan)
        elif metric == "c_adj":
            values = self.local("c_adj")[0]
        else:  # pragma: no cover - 只由本模块调用
            raise KeyError(metric)
        return self._scatter(key, values)

    def _pct_local(self) -> np.ndarray:
        """``_day_change_pct``：优先 pre_close，缺失回退复权收盘。"""
        cached = self._local.get("pct")
        if cached is not None:
            return cached[0]
        close, lengths = self.local("close")
        pre, _ = self.local("pre_close")
        adj, _ = self.local("c_adj")
        with np.errstate(divide="ignore", invalid="ignore"):
            primary = np.where(pre > 0, (close / pre - 1.0) * 100.0, np.nan)
            previous = np.full_like(adj, np.nan)
            previous[:, 1:] = adj[:, :-1]
            fallback = np.where(previous > 0, (adj / previous - 1.0) * 100.0, np.nan)
        values = np.where(np.isnan(primary), fallback, primary)
        values[np.isnan(close)] = np.nan
        self._local["pct"] = (values, lengths)
        return values

    def _vol_ratio_local(self, window: int) -> np.ndarray:
        """``_vol_ratio``：当日量 ÷ 前 ``window`` 个**有量**日均量（不含当日）。"""
        key = f"vr:{window}"
        cached = self._local.get(key)
        if cached is not None:
            return cached[0]
        volume, lengths = self.local("volume")
        out = np.full_like(volume, np.nan)
        if window <= 0:
            self._local[key] = (out, lengths)
            return out
        for row in range(volume.shape[0]):
            series = volume[row, : lengths[row]]
            if not series.size:
                continue
            usable = np.flatnonzero(series > 0)
            if usable.size == 0:
                continue
            picked = series[usable]
            ranks = np.searchsorted(usable, np.arange(series.size))
            # 逐项累加（顺序与标量路径一致：从 t-1 往前取 window 个）
            acc = np.zeros(series.size, dtype=np.float64)
            ok = ranks >= window
            for step in range(1, window + 1):
                acc = np.where(ok, acc + picked[np.clip(ranks - step, 0, picked.size - 1)], acc)
            today = series
            with np.errstate(divide="ignore", invalid="ignore"):
                value = np.where(ok & (today > 0), today / (acc / window), np.nan)
            out[row, : series.size] = value
        self._local[key] = (out, lengths)
        return out

    def ma_local(self, period: int) -> np.ndarray:
        """``_ma_at``：本股往前 ``period`` 根的复权收盘均值（逐项累加）。"""
        key = f"ma:{period}"
        cached = self._local.get(key)
        if cached is not None:
            return cached[0]
        adj, lengths = self.local("c_adj")
        width = adj.shape[1]
        total = np.zeros_like(adj)
        if period > 0 and width >= period:
            for step in range(period):
                shifted = np.full_like(adj, np.nan)
                if width - step > 0:
                    shifted[:, step:] = adj[:, : width - step]
                total = total + shifted
            values = np.where(np.cumsum(~np.isnan(adj), axis=1) >= period,
                              np.round(total / period, 6), np.nan)
        else:
            values = np.full_like(adj, np.nan)
        self._local[key] = (values, lengths)
        return values


# ---------------------------------------------------------------- 取值工具


def _gather(matrix: np.ndarray, days: np.ndarray, offset: int) -> np.ndarray:
    """(S, G) 矩阵按「倒数第 offset+1 日」取列 → (S, D)；越界取 NaN。"""
    columns = days - offset
    valid = columns >= 0
    taken = matrix[:, np.clip(columns, 0, matrix.shape[1] - 1)]
    return np.where(valid[None, :], taken, np.nan)


def _ma_gather(panel: FastPanel, period: int, days: np.ndarray, offset: int) -> np.ndarray:
    """均线在「倒数第 offset+1 日」的值：(S, D)。"""
    values = panel.ma_local(period)
    scattered = panel._scatter(f"ma:{period}", values)
    return _gather(scattered, days, offset)


def _span_factory(panel: FastPanel, metric: str, window: int, days: np.ndarray,
                  near: int, far: int) -> tuple[np.ndarray, np.ndarray]:
    """区间累加：返回 ``(合计, 有效标记)``，累加顺序与标量路径一致。"""
    matrix = panel.metric(metric, window)
    total = np.zeros((matrix.shape[0], days.size), dtype=np.float64)
    seen = np.zeros_like(total, dtype=bool)
    for offset in range(near, far + 1):
        column = _gather(matrix, days, offset)
        total = total + np.where(np.isnan(column), 0.0, column)
        seen |= ~np.isnan(column)
    complete = np.ones_like(seen)
    for offset in range(near, far + 1):
        complete &= ~np.isnan(_gather(matrix, days, offset))
    return total, complete


def _count_candles(panel: FastPanel, days: np.ndarray, first: int, last: int
                   ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    opening, _ = panel.local("open")
    closing, _ = panel.local("close")
    open_g = panel._scatter("open", opening)
    close_g = panel._scatter("close", closing)
    bull = np.zeros((open_g.shape[0], days.size), dtype=np.int32)
    bear = np.zeros_like(bull)
    seen = np.zeros_like(bull)
    for offset in range(first, last):
        o = _gather(open_g, days, offset)
        c = _gather(close_g, days, offset)
        present = ~np.isnan(o) & ~np.isnan(c)
        seen = seen + present.astype(np.int32)
        bull = bull + (present & (c > o)).astype(np.int32)
        bear = bear + (present & (c < o)).astype(np.int32)
    return bull, bear, seen


def _compare(values: np.ndarray, low: float, high: float) -> np.ndarray:
    rounded = _round_arr(values)
    return (~np.isnan(values)) & (_r(low) < rounded) & (rounded < _r(high))


# ---------------------------------------------------------------- 求值


class Unsupported(Exception):
    """遇到本内核还没覆盖的条件 → 整条退回标量路径（不静默算错）。"""


def evaluate(panel: FastPanel, node: Any, days: np.ndarray, trading_days: int
             ) -> np.ndarray:
    """把整棵条件树求值成 (S, D) 布尔矩阵。"""
    if isinstance(node, CompiledGroup):
        children = [evaluate(panel, child, days, trading_days) for child in node.children]
        if not children:
            shape = (panel.pos.shape[0], days.size)
            return np.full(shape, node.operator == "AND", dtype=bool)
        if node.operator == "AND":
            result = children[0]
            for child in children[1:]:
                result = result & child
            return result
        result = children[0]
        for child in children[1:]:
            result = result | child
        return result
    return _evaluate_condition(panel, node, days, trading_days)


_VALUE_SINGLE = {
    "change_pct": "pct",
    "turnover_single": "turnover",
    "volume_single": "volume",
    "amount_single": "amount",
    "vol_ratio_single": "vol_ratio",
    "market_cap_single": "market_cap",
}

_VALUE_SPAN = {
    "change_pct_span": "pct",
    "turnover_span": "turnover",
    "volume_span": "volume",
    "amount_span": "amount",
    "vol_ratio_avg": "vol_ratio",
}

_VALUE_ALL = {
    "change_pct_all": "pct",
    "turnover_all": "turnover",
    "volume_all": "volume",
    "amount_all": "amount",
    "vol_ratio_all": "vol_ratio",
    "market_cap_all": "market_cap",
}

_VALUE_ANY = {
    "change_pct_any": "pct",
    "turnover_any": "turnover",
    "volume_any": "volume",
    "amount_any": "amount",
    "vol_ratio_any": "vol_ratio",
    "market_cap_any": "market_cap",
}


def _evaluate_condition(panel: FastPanel, node: CompiledCondition, days: np.ndarray,
                        trading_days: int) -> np.ndarray:
    name = node.name
    params = node.params
    window = int(getattr(params, "window", 0) or 0)

    if name in _VALUE_SINGLE:
        metric = _VALUE_SINGLE[name]
        n = int(params.n)
        if n < 1 or n > trading_days:
            raise Unsupported(name)
        values = _gather(panel.metric(metric, window), days, n - 1)
        return _compare(values, params.min, params.max)

    if name in _VALUE_SPAN:
        metric = _VALUE_SPAN[name]
        near, far = int(params.n) - 1, int(params.m) - 1
        if near < 0 or far < near or far >= trading_days:
            raise Unsupported(name)
        if metric == "pct":
            matrix = panel.metric("c_adj")
            newest = _gather(matrix, days, near)
            oldest = _gather(matrix, days, far)
            with np.errstate(divide="ignore", invalid="ignore"):
                values = np.where(oldest > 0, (newest / oldest - 1.0) * 100.0, np.nan)
            return _compare(values, params.min, params.max)
        if metric == "vol_ratio":
            matrix = panel.metric(metric, window)
            total = np.zeros((matrix.shape[0], days.size), dtype=np.float64)
            count = np.zeros_like(total)
            for offset in range(near, far + 1):
                column = _gather(matrix, days, offset)
                present = ~np.isnan(column)
                total = total + np.where(present, column, 0.0)
                count = count + present.astype(np.float64)
            # 与标量 ``_span_value`` 的 vol_ratio 分支同口径，两件事分开判：
            #   a) 区间里**每天都要有 K 线**（停牌日 → 数据不足，整条判否）；
            #   b) 量比本身取不到值的那几天**允许跳过**，对剩下的求均值。
            # 只判 a 会漏掉停牌（第一次修就是漏在这），只判 b 会多出命中
            # （回归用例 test_fork_screen_fastkernel.py 两次都抓到了）。
            bars_ok = np.ones((matrix.shape[0], days.size), dtype=bool)
            for offset in range(near, far + 1):
                columns = days - offset
                valid = columns >= 0
                taken = panel.pos[:, np.clip(columns, 0, panel.pos.shape[1] - 1)]
                bars_ok &= valid[None, :] & (taken >= 0)
            with np.errstate(divide="ignore", invalid="ignore"):
                values = np.where(bars_ok & (count > 0),
                                  total / np.maximum(count, 1.0), np.nan)
            return _compare(values, params.min, params.max)
        total, complete = _span_factory(panel, metric, window, days, near, far)
        values = np.where(complete, total, np.nan)
        return _compare(values, params.min, params.max)

    if name in _VALUE_ALL or name in _VALUE_ANY:
        metric = _VALUE_ALL.get(name) or _VALUE_ANY[name]
        every = name in _VALUE_ALL
        near, far = int(params.n) - 1, int(params.m) - 1
        if near < 0 or far < near or far >= trading_days:
            raise Unsupported(name)
        matrix = panel.metric(metric, window)
        inside = None
        missing = np.zeros((matrix.shape[0], days.size), dtype=bool)
        for offset in range(near, far + 1):
            column = _gather(matrix, days, offset)
            hit = _compare(column, params.min, params.max)
            absent = np.isnan(column)
            if every:
                inside = hit if inside is None else (inside & hit)
                missing = missing | absent
            else:
                inside = hit if inside is None else (inside | hit)
        if inside is None:  # pragma: no cover - near..far 至少一天
            raise Unsupported(name)
        if every:
            return inside & ~missing
        return inside

    if name == "market_cap":
        values = _gather(panel.metric("market_cap"), days, int(params.n) - 1)
        rounded = _round_arr(values)
        limit = _r(params.value)
        with np.errstate(invalid="ignore"):
            if params.op == "gt":
                return rounded > limit
            if params.op == "gte":
                return rounded >= limit
            if params.op == "lt":
                return rounded < limit
            return rounded <= limit

    if name in ("ma_bullish", "ma_bearish"):
        periods = sorted(set(int(p) for p in params.periods))
        stacks = [_ma_gather(panel, period, days, int(params.n) - 1) for period in periods]
        if len(stacks) < 2:
            raise Unsupported(name)
        result = None
        missing = np.zeros(stacks[0].shape, dtype=bool)
        for left, right in zip(stacks, stacks[1:]):
            a, b = _round_arr(left), _round_arr(right)
            step = a > b if name == "ma_bullish" else a < b
            gap = np.isnan(left) | np.isnan(right)
            result = step if result is None else (result & step)
            missing = missing | gap
        if result is None:  # pragma: no cover - periods 至少两条
            raise Unsupported(name)
        return result & ~missing

    if name in ("more_bullish_candles", "more_bearish_candles"):
        first = int(getattr(params, "n", 1) or 1) - 1
        raw = int(getattr(params, "m", 0) or 0)
        last = trading_days if raw <= 0 else raw
        if first < 0 or last < first or last > trading_days:
            raise Unsupported(name)
        bull, bear, seen = _count_candles(panel, days, first, last)
        return (bull > bear) if name == "more_bullish_candles" else (bear > bull)

    raise Unsupported(name)


def supports(node: Any) -> bool:
    """整棵树是否都在本内核的覆盖面内。"""
    if isinstance(node, CompiledGroup):
        return all(supports(child) for child in node.children)
    return (node.name in _VALUE_SINGLE or node.name in _VALUE_SPAN
            or node.name in _VALUE_ALL or node.name in _VALUE_ANY
            or node.name in ("market_cap", "ma_bullish", "ma_bearish",
                             "more_bullish_candles", "more_bearish_candles"))


def bars_of(compiled: CompiledGroup, trading_days: int) -> int:
    return max(1, required_bars_of_group(compiled, trading_days))
