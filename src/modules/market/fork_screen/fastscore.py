"""向量化评分的收尾层：把 (S, D) 布尔矩阵还原成与 ``score_batch`` 逐位相同的字典。

为什么单独一层：numpy 求和与 Python 顺序累加的浮点结果不同，而 ``finalize_stats``
里的 p / W / L / E / 分数是按「日优先、股票次之」的顺序累加出来的。所以矩阵只用来
判「命中」，累加一律回到 Python 顺序 —— 命中数通常只有几百到几千，回灌成本可以忽略。
"""

from __future__ import annotations

from typing import Any, Optional, Sequence

import numpy as np

from . import fastkernel
from .evaluator import compile_rule
from .scoring import finalize_stats, forward_gain, forward_return


def build_targets(panel: fastkernel.FastPanel, days: Sequence[int], size: int
                  ) -> tuple[np.ndarray, np.ndarray]:
    """(S, D) 的 ``forward_gain`` / ``forward_return``，不可算的位置 NaN。"""
    rows = panel.pos.shape[0]
    gain = np.full((rows, len(days)), np.nan, dtype=np.float64)
    ret = np.full_like(gain, np.nan)
    for column, day in enumerate(days):
        for row, stock in enumerate(panel.stocks):
            position = stock.position(day)
            if position is None:
                continue
            value = forward_gain(stock, position, day, size)
            if value is None:
                continue
            gain[row, column] = value
            extra = forward_return(stock, position, day, size)
            if extra is not None:
                ret[row, column] = extra
    return gain, ret


def score_fast(requests: Sequence[Any], panel: fastkernel.FastPanel,
               days: Sequence[int], *, baseline: Optional[Any] = None,
               pool_win: Optional[dict[int, float]] = None) -> list[dict[str, Any]]:
    """逐条返回与 ``score_batch`` 逐位相同的结果；不支持的条件抛 ``Unsupported``。"""
    if not requests:
        return []

    compiled_list = [compile_rule(req) for req in requests]
    for compiled in compiled_list:
        if not fastkernel.supports(compiled):
            raise fastkernel.Unsupported("树里有本内核未覆盖的条件")

    day_list = [int(day) for day in days]
    day_array = np.asarray(day_list, dtype=np.int64)
    size = len(panel.calendar)
    gain, ret = build_targets(panel, day_list, size)
    blocked = np.isnan(gain)
    rows = panel.pos.shape[0]

    out: list[dict[str, Any]] = []
    for compiled, request in zip(compiled_list, requests):
        mask = fastkernel.evaluate(panel, compiled, day_array, int(request.trading_days))
        hit = mask & ~blocked
        picked = np.flatnonzero(hit.T.ravel())   # 日优先、股票次之
        # 扁平下标 = 日 * 股票数 + 股票 → 商是日、余数是股票
        day_columns, stock_rows = np.divmod(picked, rows)
        hits = [float(value) for value in gain[stock_rows, day_columns]]

        win_sum = 0.0
        loss_sum = 0.0
        wins = 0
        returns: list[float] = []
        for value in ret[stock_rows, day_columns]:
            if np.isnan(value):
                continue
            number = float(value)
            returns.append(number)
            if number > 0:
                wins += 1
                win_sum += number
            else:
                loss_sum -= number

        per_day: list[float] = []
        hit_days: list[int] = []
        cursor = 0
        while cursor < len(hits):
            column = int(day_columns[cursor])
            end = cursor
            total = 0.0
            while end < len(hits) and int(day_columns[end]) == column:
                total += hits[end]
                end += 1
            day = day_list[column]
            hit_days.append(day)
            if baseline is not None:
                pool_raw = baseline.raw.get(day)
                if pool_raw is not None:
                    per_day.append(total / (end - cursor) - pool_raw)
            cursor = end

        out.append(finalize_stats(hits, returns, wins, win_sum, loss_sum, per_day,
                                  hit_days, days, baseline=baseline, pool_win=pool_win))
    return out
