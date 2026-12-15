"""箱体-突破-回踩链路（``box``）单测。

一条条件覆盖 A/B/C/D 四段：前置下跌 → 矩形箱体 → 放量突破 → 回踩确认。
判定函数是纯函数（不碰数据库），所以这里直接造日线：

    前置下跌 140 根（从 base*1.4 阴跌到 base）
    → 箱体 60 根（每 10 根一个周期：峰顶顶到上沿、谷底压到下沿，收盘在中段）
    → 突破 1 根（收盘 > 上沿 4%、涨幅 6%、量能 3 倍）
    → 回踩 1 根（最低价回到上沿 2% 以内、收阳）

命中语义是「**今天**就是回踩确认日」，所以默认样本的最后一根是回踩日。
"""

from __future__ import annotations

import datetime as dt
import math

import pytest

from src.modules.market.fork_screen import repository
from src.modules.market.fork_screen.conditions import (
    CONDITIONS,
    BoxParams,
    EvalContext,
    StockSeries,
)
from src.modules.market.fork_screen.evaluator import build_series

END = dt.date(2026, 12, 2)
#: 与 ``CONDITIONS["box"].extras_columns`` 一致的取数列（顺序按 repository 的固定顺序）
RAW_EXTRAS = ("high", "low", "amount", "total_market_cap")
EXTRAS = repository.extras_select(RAW_EXTRAS)


def build(
    *,
    pre: int = 140,
    box: int = 60,
    retest: int = 1,
    base: float = 10.0,
    height: float = 1.0,
    mcap: float = 3.0e9,
    pre_peak: float = 1.4,
    box_amount: float = 5.0e7,
    pre_amount_mult: float = 0.6,
    brk_over: float = 0.04,
    brk_chg: float = 6.0,
    brk_amount_mult: float = 3.0,
    retest_touch_at: int | None = None,
    retest_green: bool = True,
    retest_close_mult: float | None = None,
    stopped: set[int] | None = None,
    adj: float = 1.0,
) -> StockSeries:
    """造一条完整的「箱体 → 突破 → 回踩」样本，最后一根 = 回踩确认日。"""
    upper = base + height
    mid = base + height / 2
    rows: list[tuple] = []
    stopped = stopped or set()

    def push(open_: float, close: float, pre_close: float | None, high: float, low: float, amount: float) -> None:
        rows.append((open_, close, pre_close, high, low, amount))

    # ---- 前置下跌：从 base*pre_peak 一路阴跌到 base
    start = base * pre_peak
    for i in range(pre):
        close = start - (start - base) * (i / max(1, pre - 1))
        push(close, close, None, close, close, box_amount * pre_amount_mult)

    # ---- 箱体：每 10 根一个周期
    for i in range(box):
        phase = i % 10
        if phase == 5:
            high, low = upper, mid
        elif phase == 0:
            high, low = mid, base
        else:
            high, low = mid + 0.02 * height, base + 0.05 * height
        close = mid + 0.25 * height * math.sin(2 * math.pi * i / 10)
        push(close, close, None, high, low, box_amount)

    # ---- 突破日（pre_close 按目标涨幅反推，保证 _day_change_pct 就是 brk_chg）
    brk_close = upper * (1 + brk_over)
    brk_open = brk_close / (1 + brk_chg / 100.0)
    push(brk_open, brk_close, brk_open, brk_close * 1.002, brk_open * 0.998, box_amount * brk_amount_mult)

    # ---- 回踩
    if retest_touch_at is None:
        retest_touch_at = retest - 1
    prev_close = brk_close
    for i in range(retest):
        close = upper * (retest_close_mult if retest_close_mult is not None else 1.03)
        open_ = close * 0.99 if (retest_green or i != retest_touch_at) else close * 1.01
        if i == retest_touch_at:
            low = upper * 1.02  # 进入上沿 5% 以内
        else:
            low = upper * 1.08  # 还没回踩
        push(open_, close, prev_close, max(close, low) * 1.001, low, box_amount)
        prev_close = close

    # 统一填日期与其余列（连续自然日足够：条件只按数组下标前后对齐，不看日历缺口）
    dated = []
    for index, row in enumerate(rows):
        open_, close, pre_close, high, low, amount = row
        dated.append(
            (
                END - dt.timedelta(days=len(rows) - 1 - index),
                open_,
                close,
                pre_close,
                adj,
                0 if index in stopped else 1,
                amount,
                mcap,
                high,
                low,
            )
        )
    series = build_series("sz000001", dated, EXTRAS)
    assert series is not None
    return series


def ctx_of(series: StockSeries, trading_days: int = 30) -> EvalContext:
    calendar = [bar.trade_date for bar in reversed(series.bars)]
    return EvalContext(calendar=calendar, trading_days=trading_days)


def run(series: StockSeries, **params) -> bool:
    spec = CONDITIONS["box"]
    parsed = spec.params_model.model_validate(params)
    return spec.evaluate(series, parsed, ctx_of(series))


# ---------------------------------------------------------------- 命中


def test_标准链路命中():
    assert run(build()) is True


def test_回踩后3天内仍算有效_命中():
    # 2026-12-03 放宽：第一次回踩之后 retest_valid_days（默认 3）天内都算有效，
    # 不再要求「回踩当天正好是今天」。
    series = build(retest=3, retest_touch_at=0)
    assert run(series) is True


def test_回踩超出有效天数不命中():
    # 回踩发生在 7 个交易日前，超过默认 3 天的有效期
    series = build(retest=8, retest_touch_at=0)
    assert run(series) is False


def test_回踩有效天数填0_只有当天命中():
    series = build(retest=3, retest_touch_at=0)
    assert run(series, retest_valid_days=0) is False
    assert run(build(retest=1, retest_touch_at=0), retest_valid_days=0) is True


def test_回踩日收阴不命中():
    assert run(build(retest_green=False)) is False


def test_回踩破位不命中():
    # 收盘跌到上沿 2% 以下 → 破箱体，信号作废
    assert run(build(retest_close_mult=0.97)) is False


# ---------------------------------------------------------------- 突破（C）


def test_突破幅度不够不命中():
    # 收盘只高出上沿 1%（要求 2%）
    assert run(build(brk_over=0.01)) is False


def test_突破日涨幅不够不命中():
    assert run(build(brk_chg=1.0)) is False


def test_突破量能不足不命中():
    assert run(build(brk_amount_mult=1.2)) is False


def test_突破量能过大视为出货不命中():
    # 实测 ≥6 倍最差，默认上限 6 倍
    assert run(build(brk_amount_mult=8.0)) is False


def test_关掉量能上限后同一条样本命中():
    assert run(build(brk_amount_mult=8.0), brk_amt_cap_x=0) is True


# ---------------------------------------------------------------- 箱体（B）与前置（A）


def test_振幅过大不命中():
    assert run(build(height=4.0)) is False


def test_振幅过小不命中():
    assert run(build(height=0.2)) is False


def test_没有前置下跌不命中():
    # 一路贴着箱体上来（前置最高价就是上沿），不算「远离套牢区」
    assert run(build(pre_peak=1.0)) is False


def test_箱体成交额低于前置一半不命中():
    # 箱体日均只有前置的 40%（默认门槛 50%）→ 更像出货
    assert run(build(box_amount=5.0e7, pre_amount_mult=2.5)) is False


def test_箱体日均成交额下限不命中():
    assert run(build(box_amount=1.0e7, pre_amount_mult=0.6)) is False


# ---------------------------------------------------------------- 市值分档（A3）


def test_超大盘不做():
    assert run(build(mcap=4.0e10)) is False


def test_大盘档要120日箱体_60日样本不命中():
    # mcap 200 亿 → 大盘档，箱体要 120 根；60 根样本在它眼里不是箱体
    assert run(build(box=60, mcap=2.0e10)) is False


def test_大盘档120日箱体命中():
    series = build(pre=265, box=120, retest=1, mcap=2.0e10)
    assert run(series) is True


# ---------------------------------------------------------------- 数据与口径


def test_数据不足判不足而不是通过():
    series = build(pre=40, box=30)
    spec = CONDITIONS["box"]
    parsed = spec.params_model.model_validate({})
    ctx = ctx_of(series)
    assert spec.evaluate(series, parsed, ctx) is False
    assert ctx.insufficient is True


def test_复权倍数不影响结论():
    assert run(build(adj=1.0)) == run(build(adj=2.5)) is True


def test_停牌日被剔除不影响结论():
    assert run(build(stopped={5, 25, 60, 120})) is True


def test_require_retest_关掉时突破当天即命中():
    # 不造回踩日：最后一根就是突破日，关掉回踩后应当命中
    series = build(retest=0)
    spec = CONDITIONS["box"]
    parsed = spec.params_model.model_validate({"require_retest": False})
    ctx = ctx_of(series)
    assert spec.evaluate(series, parsed, ctx) is True


# ---------------------------------------------------------------- 注册与参数


def test_取数列包含_high_low_成交额与市值():
    assert CONDITIONS["box"].extras_columns == ("high", "low", "amount", "total_market_cap")
    assert EXTRAS == ("traded", "amount", "total_market_cap", "high", "low")


def test_取数根数覆盖_最大档():
    p = BoxParams()
    needed = CONDITIONS["box"].required_bars(p, 30)
    # 前置 250 + 箱体 120 + 回踩 15 + 余量
    assert needed >= 250 + 120 + 15


def test_默认参数是2026_12_04调参后的一组值():
    p = BoxParams()
    # 规格里的分档与突破口径不变
    assert (p.box_days_small, p.box_days_large) == (60, 120)
    assert (p.pre_days_small, p.pre_days_large) == (120, 250)
    assert (p.cap_mid_yi, p.cap_large_yi) == (100.0, 300.0)
    assert (p.brk_pct, p.brk_chg_pct, p.brk_amt_x, p.brk_amt_cap_x) == (2.0, 2.5, 1.8, 6.0)
    assert p.require_retest is True
    # 2026-12-04 调参：沪市主板实测 0.53 只/日（调前 0.24）
    assert (p.pre_drop_pct, p.amp_min, p.max_disp) == (8.0, 4.0, 25.0)
    assert (p.retest_tol_pct, p.retest_valid_days, p.tol_zone) == (6.0, 5, 20.0)
    # 刻意没动的两闸：插针挡「箱体带影线」，量能上限挡「一次性巨量出货」
    assert (p.spike_pct, p.brk_amt_cap_x) == (2.0, 6.0)


@pytest.mark.parametrize(
    "params,fragment",
    [
        ({"box_days_small": 10}, "中小盘箱体长度"),
        ({"amp_min": 40.0}, "振幅下限"),
        ({"retest_days": 0}, "回踩窗口"),
        ({"brk_amt_x": 0.0}, "突破量能倍数"),
        ({"cap_mid_yi": 400.0, "cap_large_yi": 300.0}, "市值分档"),
        ({"tol_zone": 60.0}, "触碰容差"),
    ],
)
def test_参数校验给中文错误(params, fragment):
    spec = CONDITIONS["box"]
    parsed = spec.params_model.model_validate(params)
    errors = spec.validate(parsed, 250)
    assert any(fragment in e for e in errors), errors


def test_未知参数被拒绝():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        BoxParams.model_validate({"n": 60})


def test_前置天数不够时返回不足而不是越界() -> None:
    """pre_start 可能比 box_start 更早，只校验 box_start/pre_amt_start 不够。

    2026-12-15 夜间条件维护就是在这里崩的：bars[i] 用负数下标越界
    （IndexError → ScreenEvalError「条件计算失败（box）：list index out of range」），
    整条重打分/变异流程随之中止。
    """
    series = build(pre=80, box=60)  # 前 80 根够箱体，但小于小盘档要求的 120 根前置
    spec = CONDITIONS["box"]
    parsed = spec.params_model.model_validate({})
    ctx = ctx_of(series)
    assert spec.evaluate(series, parsed, ctx) is False
    assert ctx.insufficient is True
