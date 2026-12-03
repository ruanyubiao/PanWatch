"""箱体条件（``box``）单测：形状判定、参数边界、复权口径、取数列。

判定函数是纯函数（不碰数据库），所以这里直接造日线：每 10 根一个周期，
峰顶把 high 顶到上沿、谷底把 low 压到下沿，收盘在中间来回 —— 这是「矩形」的
最小可判定样本。
"""

from __future__ import annotations

import datetime as dt
import math

import pytest

from src.modules.market.fork_screen.conditions import (
    CONDITIONS,
    BoxParams,
    EvalContext,
    StockSeries,
)
from src.modules.market.fork_screen.evaluator import build_series
from src.modules.market.fork_screen import repository

END = dt.date(2026, 12, 2)
EXTRAS = ("traded", "high", "low")


def _date(index: int, total: int) -> dt.date:
    return END - dt.timedelta(days=total - 1 - index)


def box_series(
    n: int = 60,
    base: float = 10.0,
    height: float = 1.0,
    adj: float = 1.0,
    trend: float = 0.0,
    stopped: set[int] | None = None,
    close_mode: str = "mid",
) -> StockSeries:
    """造一个矩形：峰顶 6 根贴上沿、谷底 6 根贴下沿，收盘在中段震荡。

    ``trend`` 给每根加一个线性漂移，用来造「上升通道」（净位移超限）；
    ``close_mode="edge"`` 让收盘贴上下沿来回，用来验证中段占比这道闸。
    """
    mid = base + height / 2
    rows = []
    for i in range(n):
        drift = trend * i / max(1, n - 1)
        phase = i % 10
        if phase == 5:  # 峰顶
            high, low = base + height, mid
        elif phase == 0:  # 谷底
            high, low = mid, base
        else:
            high, low = mid + 0.02 * height, base + 0.05 * height
        if close_mode == "edge":
            close = base + (0.9 if phase < 5 else 0.1) * height
        else:
            close = mid + 0.25 * height * math.sin(2 * math.pi * i / 10)
        close += drift
        stop = 0 if stopped and i in stopped else 1
        rows.append((_date(i, n), close, close, close, adj, stop, high + drift, low + drift))
    series = build_series("sh600000", rows, EXTRAS)
    assert series is not None
    return series


def ctx_of(series: StockSeries, trading_days: int = 30) -> EvalContext:
    calendar = [bar.trade_date for bar in reversed(series.bars)]
    return EvalContext(calendar=calendar, trading_days=trading_days)


def run(series: StockSeries, **params) -> bool:
    spec = CONDITIONS["box"]
    parsed = spec.params_model.model_validate({"n": 60, **params})
    ctx = ctx_of(series)
    return spec.evaluate(series, parsed, ctx)


# ---------------------------------------------------------------- 形状


def test_标准矩形通过():
    assert run(box_series()) is True


def test_上升通道不通过_净位移超限():
    # 10% 的箱体里整体抬升 10%，净位移占比远超 0.5 倍箱高
    assert run(box_series(trend=1.0)) is False


def test_振幅过大不通过():
    # 高低差 100%（base 10、height 10）
    assert run(box_series(height=10.0)) is False


def test_振幅过小不通过():
    # 0.2/10 = 2% < 默认下限 3%
    assert run(box_series(height=0.2)) is False


def test_中段占比这道闸真的在起作用():
    # 收盘贴上下沿来回（中段为空）→ 判不是箱体；中段震荡的样本才通过
    assert run(box_series(close_mode="edge")) is False
    assert run(box_series()) is True


def test_数据不足判不足而不是通过():
    series = box_series(n=40)
    spec = CONDITIONS["box"]
    parsed = spec.params_model.model_validate({"n": 60})
    ctx = ctx_of(series)
    assert spec.evaluate(series, parsed, ctx) is False
    assert ctx.insufficient is True


def test_复权口径一致_倍数不影响结论():
    # high/low 与 c_adj 用同一个 factor，倍数变了判定不能变
    assert run(box_series(adj=1.0)) == run(box_series(adj=2.5))


def test_停牌日被剔除_不影响判定():
    stopped = {3, 13, 23}
    assert run(box_series(stopped=stopped)) is True


def test_mode_只接受两个取值():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        BoxParams.model_validate({"mode": "loose"})


# ---------------------------------------------------------------- 参数与取数


def test_注册了_high_low_取数列():
    assert CONDITIONS["box"].extras_columns == ("high", "low")
    assert repository.extras_select({"high", "low"}) == ("traded", "high", "low")


def test_默认参数就是标定值():
    p = BoxParams()
    assert (p.n, p.f, p.amp_min, p.amp_max) == (60, 0, 3.0, 35.0)
    # 2026-12-03 收紧：容差 20% → 15%，插针 1% → 0.5%（命中率 129 只/日 → 30 只/日）
    assert (p.tol_zone, p.swing, p.min_touch) == (15.0, 3, 2)
    assert p.mode == "strict"


@pytest.mark.parametrize(
    "params,fragment",
    [
        ({"n": 10}, "箱体窗口"),
        ({"amp_min": 40.0}, "振幅下限"),
        ({"tol_zone": 60.0}, "触碰容差"),
        ({"swing": 0}, "摆动窗口"),
        ({"mid_ratio": 120.0}, "中段占比"),
        ({"f": 61}, "终点偏移"),
    ],
)
def test_参数校验给中文错误(params, fragment):
    spec = CONDITIONS["box"]
    parsed = spec.params_model.model_validate({"n": 60, **params})
    errors = spec.validate(parsed, 250)
    assert any(fragment in e for e in errors), errors
