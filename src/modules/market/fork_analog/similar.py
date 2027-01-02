"""相似 K 线：按最近 N 个交易日的**形状**在历史里找像的窗口（用户 2026-12-16 第 2 条）。

口径
----
* 窗口固定 10 个交易日（可在调用处调），三条曲线各看一条：
  - 价格：后复权收盘的 ``log`` 序列（去均值后就是相对涨跌形状）；
  - 成交量：``log(volume + 1)``；
  - K 线形态：每根 K 线拆成三份（占比之和 = 1，对价格绝对水平免疫）——
    - 实体 ``body = (close - open) / (high - low)``（带符号，阳正阴负；十字星 ≈ 0）；
    - 上影线 ``upper = (high - max(open, close)) / (high - low)``；
    - 下影线 ``lower = (min(open, close) - low) / (high - low)``。
    三份各自跟目标窗口对应那份算相关，取平均当「形态相似度」。
    （用户 2026-12-18 第 3 条：换手和量信息重叠，换成每根 K 线的形态。）
* 「移动可以近乎重叠」＝ 允许**上下平移**（也允许缩放）：所以每条曲线都先去均值，
  相似度用 Pearson 相关（平移、缩放不变），不用欧氏距离（那会把价格水平算进去）。
  形态三份是占比（0~1 的有界量），不需要平移，但统一走同一套计算，量纲一致。
* 综合相似度 = 0.5·价格 + 0.3·量 + 0.2·形态（价格是主角，量与形态是确认）。
* 只有当窗口内 10 天**每天都有行情**（没有停牌断档）才算一个候选窗口 ——
  断档的窗口连不成一条曲线，比出来没有意义。
* 自己那只票的「截至日当天」窗口要排除（否则第一名永远是它自己）。
* 缺 OHLC 的老数据（手工面板）：形态这一份按「没有形状」处理，权重自动让给价格与量，
  不编一个 0 去拉低相似度。

为什么从 ``Dataset`` 拿数据而不是重新查库
----------------------------------------
对照 worker 本来就把面板载进内存了（``fork_infer.data.load_dataset``），再查一遍
库等于把同一份数据读两次。所以这里只接受 ``Dataset``，不碰 SQL —— 也让它能用
手工构造的小面板做单测。
"""

from __future__ import annotations

from typing import Any, Optional, Sequence

import numpy as np

#: 窗口长度（交易日）与默认取前几名
BARS = 10
TOP = 20
#: 三条曲线的权重
_W_PRICE, _W_VOL, _W_SHAPE = 0.5, 0.3, 0.2
#: 形态的三份（顺序固定，输出字段同名）
SHAPE_PARTS = ("body", "upper", "lower")
#: 低于这个相似度的不进列表（相关系数 0.8 大概长什么样：形状大致同向，细节能差）
MIN_SIM = 0.85


def _center(a: np.ndarray) -> np.ndarray:
    """去均值（平移不变）。整行同一常数（比如停牌）会被后面判成 NaN 丢掉。"""
    out = a - a.mean(axis=-1, keepdims=True)
    return out


#: 标准差低于这个值就当「没有形状」（浮点噪声不算形状）。
#: 为什么不能只判 > 0：面板里价格是 float32，同一组比例存回来会有 1e-7 量级的抖动，
#: 不设门槛的话「一列完全相同的影线」会被当成一条有波动的形状，参与加权后
#: 把本来 1.0 的相似度拉到 0.71。
_MIN_STD = 1e-5


def _unit(a: np.ndarray) -> np.ndarray:
    """归一成单位长度（缩放不变）。零方差行返回全 0，相似度就是 0。"""
    norm = np.sqrt((a * a).sum(axis=-1, keepdims=True))
    ok = norm > _MIN_STD * np.sqrt(a.shape[-1])
    with np.errstate(divide="ignore", invalid="ignore"):
        unit = np.where(norm > 0, a / norm, 0.0)
    return np.where(ok, unit, 0.0)


def _candle_parts(
    open_: np.ndarray, high: np.ndarray, low: np.ndarray, close: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """一根（或一排）K 线拆成 实体 / 上影线 / 下影线 三份占比（和 = 1）。

    一字板（high == low）没有区间可分，三份都记 0（不是编数：它确实没有「形态」）。
    """
    rng = high - low
    with np.errstate(divide="ignore", invalid="ignore"):
        ok = rng > 1e-12
        body = np.where(ok, (close - open_) / rng, 0.0)
        upper = np.where(ok, (high - np.maximum(open_, close)) / rng, 0.0)
        lower = np.where(ok, (np.minimum(open_, close) - low) / rng, 0.0)
    return body, upper, lower


def shape(
    price: np.ndarray,
    volume: np.ndarray,
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
) -> tuple[np.ndarray, ...]:
    """三条曲线的形状向量（已去均值 + 单位化）。

    入参是同一窗口内的五条一维数组（长度 = 窗口天数）。返回
    ``(sp, sv, sbody, supper, slower)``，五者同长。
    """
    p = np.log(np.maximum(price, 1e-9))
    v = np.log(np.maximum(volume, 0.0) + 1.0)
    body, upper, lower = _candle_parts(open_, high, low, price)
    return (
        _unit(_center(p)),
        _unit(_center(v)),
        _unit(_center(body)),
        _unit(_center(upper)),
        _unit(_center(lower)),
    )


def _combine(cp: float, cv: float, cs: float, vp: bool, vv: bool, vs: bool) -> float:
    """按有效分量加权：某个分量在任一侧是常数（方差 0）时它不参与打分，权重按剩下的重新归一。

    不这么做的话「量恒等于 1e6」这种退化窗口会被当成相关系数 0，把一条本来同形的
    价格曲线从 0.5 拉到 0.85 以下直接丢掉。这是「不编数」而不是「猜」：没方差的曲线
    本来就没有形状信息。
    """
    total_w = 0.0
    acc = 0.0
    if vp:
        acc += _W_PRICE * cp
        total_w += _W_PRICE
    if vv:
        acc += _W_VOL * cv
        total_w += _W_VOL
    if vs:
        acc += _W_SHAPE * cs
        total_w += _W_SHAPE
    return acc / total_w if total_w > 0 else 0.0


def similarity(
    a: tuple[np.ndarray, ...], b: tuple[np.ndarray, ...]
) -> tuple[float, float, float, float]:
    """两条窗口的 (综合相似度, 价格相关, 量相关, 形态相关)。"""
    cp = float(np.dot(a[0], b[0]))
    cv = float(np.dot(a[1], b[1]))
    parts: list[float] = []
    has_any = False
    for i in range(2, 5):
        if np.any(a[i]) and np.any(b[i]):
            parts.append(float(np.dot(a[i], b[i])))
            has_any = True
    cs = sum(parts) / len(parts) if parts else 0.0
    vp = bool(np.any(a[0]) and np.any(b[0]))
    vv = bool(np.any(a[1]) and np.any(b[1]))
    return _combine(cp, cv, cs, vp, vv, has_any), cp, cv, cs


def _pick_array(stock: Any, adj_name: str, raw_name: str) -> Optional[Any]:
    """优先取后复权列（与 c_adj 同口径），长度对不上就退回原始列；都没有返回 None。"""
    n = len(getattr(stock, "dates", []) or [])
    for name in (adj_name, raw_name):
        arr = getattr(stock, name, None)
        if arr is not None and len(arr) == n and n > 0:
            return arr
    return None


def _dense(stock: Any, n_days: int) -> tuple[np.ndarray, ...]:
    """把一只票的稀疏序列铺成按日历对齐的稠密数组（缺的天是 NaN）。

    返回 ``(price, volume, open, high, low)``；没有 OHLC 列时后三条整条 NaN。
    """
    price = np.full(n_days, np.nan, dtype=np.float64)
    volume = np.full(n_days, np.nan, dtype=np.float64)
    open_ = np.full(n_days, np.nan, dtype=np.float64)
    high = np.full(n_days, np.nan, dtype=np.float64)
    low = np.full(n_days, np.nan, dtype=np.float64)
    opens = _pick_array(stock, "open_adj", "open")
    highs = _pick_array(stock, "high_adj", "high")
    lows = _pick_array(stock, "low_adj", "low")
    dates = getattr(stock, "dates", []) or []
    for pos, day_index in enumerate(dates):
        if 0 <= int(day_index) < n_days:
            at = int(day_index)
            price[at] = float(stock.c_adj[pos])
            volume[at] = float(stock.volume[pos])
            if opens is not None and highs is not None and lows is not None:
                open_[at] = float(opens[pos])
                high[at] = float(highs[pos])
                low[at] = float(lows[pos])
    return price, volume, open_, high, low


def _windows(matrix: np.ndarray, bars: int) -> np.ndarray:
    """(n_days,) → (n_days - bars + 1, bars) 的滑动窗口视图。"""
    return np.lib.stride_tricks.sliding_window_view(matrix, bars)


def find_similar(
    dataset: Any,
    symbol: str,
    asof_index: int,
    *,
    bars: int = BARS,
    top: int = TOP,
    min_sim: float = MIN_SIM,
    chunk: int = 300,
    include_st: bool = True,
) -> list[dict[str, Any]]:
    """在 ``dataset`` 里找与 ``symbol``（截至 ``asof_index``）形状最像的窗口。

    返回按相似度降序的列表（最多 ``top`` 条）；每条：
    ``symbol/code/name/date/sim/corr_p/corr_v/corr_s/price/volume/body/upper/lower``，
    其中三条 10 日曲线是**画图用的值**（价格相对首日的百分比、量相对首日的倍数、
    形态是占比 0~1）。
    """
    target = dataset.stocks.get(symbol)
    if target is None or asof_index < bars - 1:
        return []
    n_days = len(dataset.calendar)

    # ---- 目标窗口：截至 asof_index 的 bars 根，必须连续有数据 ----
    t_price, t_volume, t_open, t_high, t_low = _dense(target, n_days)
    lo = int(asof_index) - bars + 1
    if lo < 0:
        return []
    tp = t_price[lo: asof_index + 1]
    tv = t_volume[lo: asof_index + 1]
    if np.isnan(tp).any() or np.isnan(tv).any():
        return []
    to, th, tl = t_open[lo: asof_index + 1], t_high[lo: asof_index + 1], t_low[lo: asof_index + 1]
    if np.isnan(to).any() or np.isnan(th).any() or np.isnan(tl).any():
        # 缺 OHLC：形态这一份按「没有形状」处理（整组 0），价格和量照算
        to = np.where(np.isnan(to), tp, to)
        th = np.where(np.isnan(th), tp, th)
        tl = np.where(np.isnan(tl), tp, tl)
    target_shape = shape(tp, tv, to, th, tl)

    hits: list[tuple[float, str, int, float, float, float]] = []
    symbols = list(dataset.stocks.keys())
    for offset in range(0, len(symbols), chunk):
        part = symbols[offset: offset + chunk]
        for sym in part:
            stock = dataset.stocks.get(sym)
            if stock is None:
                continue
            if not include_st and bool(getattr(stock, "is_st", False)):
                continue
            price, volume, open_, high, low = _dense(stock, n_days)
            # 窗口视图：任何一根 NaN 或 <=0 都让这个窗口作废
            wp = _windows(price, bars)
            wv = _windows(volume, bars)
            ok = (
                (~np.isnan(wp)).all(axis=1)
                & (~np.isnan(wv)).all(axis=1)
                & (wp > 0).all(axis=1)
            )
            if not ok.any():
                continue
            idx = np.nonzero(ok)[0]
            # 自己那只票的「截至当天」窗口排除（否则第一名永远是它自己）
            if sym == symbol:
                idx = idx[idx != (int(asof_index) - bars + 1)]
            if not len(idx):
                continue
            sel_p, sel_v = wp[idx], wv[idx]
            sp = _unit(_center(np.log(np.maximum(sel_p, 1e-9))))
            sv = _unit(_center(np.log(np.maximum(sel_v, 0.0) + 1.0)))
            wo, wh, wl = _windows(open_, bars)[idx], _windows(high, bars)[idx], _windows(low, bars)[idx]
            oh_ok = (~np.isnan(wo)).all(axis=1) & (~np.isnan(wh)).all(axis=1) & (~np.isnan(wl)).all(axis=1)
            # 缺 OHLC 的窗口用收盘价顶（区间 0 → 三份全 0 → 形态分量不参与）
            wo = np.where(oh_ok[:, None], wo, sel_p)
            wh = np.where(oh_ok[:, None], wh, sel_p)
            wl = np.where(oh_ok[:, None], wl, sel_p)
            sbody, supper, slower = _candle_parts(wo, wh, wl, sel_p)
            sbody = _unit(_center(sbody))
            supper = _unit(_center(supper))
            slower = _unit(_center(slower))

            cp = sp @ target_shape[0]
            cv = sv @ target_shape[1]
            # 形态三份：各自只在「两侧都有形状」时算相关，再取有效份的平均
            part_corr = [sbody @ target_shape[2], supper @ target_shape[3], slower @ target_shape[4]]
            part_rows = [sbody, supper, slower]
            shape_sum = np.zeros(len(idx), dtype=np.float64)
            shape_n = np.zeros(len(idx), dtype=np.float64)
            for i in range(3):
                has_target = bool(np.any(target_shape[2 + i]))
                valid = has_target & np.any(part_rows[i], axis=1)
                shape_sum = np.where(valid, shape_sum + part_corr[i], shape_sum)
                shape_n = np.where(valid, shape_n + 1.0, shape_n)
            with np.errstate(divide="ignore", invalid="ignore"):
                cs = np.where(shape_n > 0, shape_sum / shape_n, 0.0)
            has_shape = shape_n > 0

            # 每条曲线的「有没有形状」：两侧都非零才算有效
            tp_has, tv_has = bool(np.any(target_shape[0])), bool(np.any(target_shape[1]))
            w = np.zeros(len(idx), dtype=np.float64)
            total = np.zeros(len(idx), dtype=np.float64)
            for corr, has_target, has_rows, weight in (
                (cp, tp_has, np.any(sp, axis=1), _W_PRICE),
                (cv, tv_has, np.any(sv, axis=1), _W_VOL),
                (cs, True, has_shape, _W_SHAPE),
            ):
                ok_part = np.full(len(idx), has_target, dtype=bool) & has_rows
                w = np.where(ok_part, w + weight * corr, w)
                total = np.where(ok_part, total + weight, total)
            with np.errstate(divide="ignore", invalid="ignore"):
                sim = np.where(total > 0, w / total, 0.0)
            keep = np.nonzero(sim >= min_sim)[0]
            for k in keep:
                end = int(idx[k]) + bars - 1
                hits.append((float(sim[k]), sym, end, float(cp[k]), float(cv[k]), float(cs[k])))

    hits.sort(key=lambda x: (-x[0], x[1], x[2]))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sim, sym, end, cp, cv, cs in hits:
        if sym in seen:  # 同一只票只留最像的那一天，否则一屏全是同一只
            continue
        seen.add(sym)
        stock = dataset.stocks.get(sym)
        s_price, s_volume, s_open, s_high, s_low = _dense(stock, n_days)
        start = end - bars + 1
        p_win = s_price[start: end + 1]
        v_win = s_volume[start: end + 1]
        o_win = s_open[start: end + 1]
        h_win = s_high[start: end + 1]
        l_win = s_low[start: end + 1]
        base_p = float(p_win[0]) if p_win[0] else 0.0
        base_v = float(v_win[0]) if v_win[0] else 0.0
        body, upper, lower = _candle_parts(
            np.where(np.isnan(o_win), p_win, o_win),
            np.where(np.isnan(h_win), p_win, h_win),
            np.where(np.isnan(l_win), p_win, l_win),
            p_win,
        )
        out.append({
            "symbol": sym,
            "code": str(getattr(stock, "code", "") or ""),
            "name": str(getattr(stock, "name", "") or ""),
            "date": dataset.calendar[end].isoformat(),
            "sim": round(float(sim), 4),
            "corr_p": round(cp, 4),
            "corr_v": round(cv, 4),
            "corr_s": round(cs, 4),
            # 画图用：价格按首日归一成百分比，量按首日归一成倍数，形态是占比 0~1
            "price": [round((float(x) / base_p - 1.0) * 100, 2) if base_p else 0.0 for x in p_win],
            "volume": [round(float(x) / base_v, 2) if base_v else 0.0 for x in v_win],
            "body": [round(float(x), 3) for x in body],
            "upper": [round(float(x), 3) for x in upper],
            "lower": [round(float(x), 3) for x in lower],
        })
        if len(out) >= top:
            break
    return out


def target_curve(dataset: Any, symbol: str, asof_index: int, bars: int = BARS) -> dict[str, Any]:
    """目标票自己的 10 日曲线（页面画在列表上方那张图）。拿不到就返回空 dict。"""
    target = dataset.stocks.get(symbol)
    if target is None or asof_index < bars - 1:
        return {}
    n_days = len(dataset.calendar)
    price, volume, open_, high, low = _dense(target, n_days)
    lo = int(asof_index) - bars + 1
    p_win = price[lo: asof_index + 1]
    if np.isnan(p_win).any() or p_win[0] <= 0:
        return {}
    v_win = volume[lo: asof_index + 1]
    o_win = open_[lo: asof_index + 1]
    h_win = high[lo: asof_index + 1]
    l_win = low[lo: asof_index + 1]
    body, upper, lower = _candle_parts(
        np.where(np.isnan(o_win), p_win, o_win),
        np.where(np.isnan(h_win), p_win, h_win),
        np.where(np.isnan(l_win), p_win, l_win),
        p_win,
    )
    base_p, base_v = float(p_win[0]), float(v_win[0]) if v_win[0] else 0.0
    return {
        "date": dataset.calendar[asof_index].isoformat(),
        "start": dataset.calendar[lo].isoformat(),
        "price": [round((float(x) / base_p - 1.0) * 100, 2) for x in p_win],
        "volume": [round(float(x) / base_v, 2) if base_v else 0.0 for x in v_win],
        "body": [round(float(x), 3) for x in body],
        "upper": [round(float(x), 3) for x in upper],
        "lower": [round(float(x), 3) for x in lower],
    }
