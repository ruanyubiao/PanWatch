"""相似 K 线：按最近 N 个交易日的**形状**在历史里找像的窗口（用户 2026-12-16 第 2 条）。

口径
----
* 窗口固定 10 个交易日（可在调用处调），三条曲线各看一条：
  - 价格：后复权收盘的 ``log`` 序列（去均值后就是相对涨跌形状）；
  - 成交量：``log(volume + 1)``；
  - 换手率：``turnover_rate`` 原值。
* 「移动可以近乎重叠」＝ 允许**上下平移**（也允许缩放）：所以三条曲线都先去均值，
  相似度用 Pearson 相关（平移、缩放不变），不用欧氏距离（那会把价格水平算进去）。
* 综合相似度 = 0.5·价格 + 0.3·量 + 0.2·换手（价格是主角，量与换手是确认）。
* 只有当窗口内 10 天**每天都有行情**（没有停牌断档）才算一个候选窗口 ——
  断档的窗口连不成一条曲线，比出来没有意义。
* 自己那只票的「截至日当天」窗口要排除（否则第一名永远是它自己）。

为什么从 ``Dataset`` 拿数据而不是重新查库
----------------------------------------
对照 worker 本来就把面板载进内存了（``fork_infer.data.load_dataset``），再查一遍
库等于把同一份数据读两次。所以这里只接受 ``Dataset``，不碰 SQL —— 也让它能用
手工构造的小面板做单测。
"""

from __future__ import annotations

import math
from typing import Any, Optional, Sequence

import numpy as np

#: 窗口长度（交易日）与默认取前几名
BARS = 10
TOP = 20
#: 三条曲线的权重
_W_PRICE, _W_VOL, _W_TURN = 0.5, 0.3, 0.2
#: 低于这个相似度的不进列表（相关系数 0.8 大概长什么样：形状大致同向，细节能差）
MIN_SIM = 0.85


def _center(a: np.ndarray) -> np.ndarray:
    """去均值（平移不变）。整行同一常数（比如停牌）会被后面判成 NaN 丢掉。"""
    out = a - a.mean(axis=-1, keepdims=True)
    return out


def _unit(a: np.ndarray) -> np.ndarray:
    """归一成单位长度（缩放不变）。零方差行返回全 0，相似度就是 0。"""
    norm = np.sqrt((a * a).sum(axis=-1, keepdims=True))
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(norm > 1e-12, a / norm, 0.0)


def shape(price: np.ndarray, volume: np.ndarray, turnover: np.ndarray) -> tuple[np.ndarray, ...]:
    """三条曲线的形状向量（已去均值 + 单位化）。

    入参是同一窗口内的三条一维数组（长度 = 窗口天数）。返回 (sp, sv, st)，两两同长。
    """
    p = np.log(np.maximum(price, 1e-9))
    v = np.log(np.maximum(volume, 0.0) + 1.0)
    t = turnover.astype(float)
    return (
        _unit(_center(p)),
        _unit(_center(v)),
        _unit(_center(t)),
    )


def _combine(cp: float, cv: float, ct: float, vp: float, vv: float, vt: float) -> float:
    """按有效分量加权：某条曲线在任一侧是常数（方差 0）时它不参与打分，权重按剩下的重新归一。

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
    if vt:
        acc += _W_TURN * ct
        total_w += _W_TURN
    return acc / total_w if total_w > 0 else 0.0


def similarity(
    a: tuple[np.ndarray, ...], b: tuple[np.ndarray, ...]
) -> tuple[float, float, float, float]:
    """两条窗口的 (综合相似度, 价格相关, 量相关, 换手相关)。"""
    cp = float(np.dot(a[0], b[0]))
    cv = float(np.dot(a[1], b[1]))
    ct = float(np.dot(a[2], b[2]))
    vp = bool(np.any(a[0]) and np.any(b[0]))
    vv = bool(np.any(a[1]) and np.any(b[1]))
    vt = bool(np.any(a[2]) and np.any(b[2]))
    return _combine(cp, cv, ct, vp, vv, vt), cp, cv, ct


def _dense(stock: Any, n_days: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """把一只票的稀疏序列铺成按日历对齐的稠密数组（缺的天是 NaN）。"""
    price = np.full(n_days, np.nan, dtype=np.float64)
    volume = np.full(n_days, np.nan, dtype=np.float64)
    turnover = np.full(n_days, np.nan, dtype=np.float64)
    for pos, day_index in enumerate(getattr(stock, "dates", []) or []):
        if 0 <= int(day_index) < n_days:
            price[int(day_index)] = float(stock.c_adj[pos])
            volume[int(day_index)] = float(stock.volume[pos])
            turnover[int(day_index)] = float(stock.turnover[pos])
    return price, volume, turnover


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
    ``symbol/code/name/day/sim/corr_p/corr_v/corr_t/price/volume/turnover``，
    其中三条 10 日曲线是**画图用的归一化值**（价格相对首日的百分比、量与换手相对首日的倍数）。
    """
    target = dataset.stocks.get(symbol)
    if target is None or asof_index < bars - 1:
        return []
    n_days = len(dataset.calendar)

    # ---- 目标窗口：截至 asof_index 的 bars 根，必须连续有数据 ----
    t_price, t_volume, t_turn = _dense(target, n_days)
    lo = int(asof_index) - bars + 1
    if lo < 0:
        return []
    tp, tv, tt = t_price[lo: asof_index + 1], t_volume[lo: asof_index + 1], t_turn[lo: asof_index + 1]
    if np.isnan(tp).any() or np.isnan(tv).any() or np.isnan(tt).any():
        return []
    target_shape = shape(tp, tv, tt)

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
            price, volume, turnover = _dense(stock, n_days)
            # 窗口视图：任何一根 NaN 或 <=0 都让这个窗口作废
            wp = _windows(price, bars)
            wv = _windows(volume, bars)
            wt = _windows(turnover, bars)
            ok = (
                (~np.isnan(wp)).all(axis=1)
                & (~np.isnan(wv)).all(axis=1)
                & (~np.isnan(wt)).all(axis=1)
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
            sel_p, sel_v, sel_t = wp[idx], wv[idx], wt[idx]
            sp = _unit(_center(np.log(np.maximum(sel_p, 1e-9))))
            sv = _unit(_center(np.log(np.maximum(sel_v, 0.0) + 1.0)))
            st = _unit(_center(sel_t))
            cp = sp @ target_shape[0]
            cv = sv @ target_shape[1]
            ct = st @ target_shape[2]
            # 每条曲线的「有没有形状」：两侧都非零才算有效（两边的组合是穷举的 4 种）
            tp_has, tv_has, tt_has = (bool(np.any(target_shape[i])) for i in range(3))
            w = np.zeros(len(idx), dtype=np.float64)
            total = np.zeros(len(idx), dtype=np.float64)
            for corr, has_p, has_s, weight in (
                (cp, tp_has, np.any(sp, axis=1), _W_PRICE),
                (cv, tv_has, np.any(sv, axis=1), _W_VOL),
                (ct, tt_has, np.any(st, axis=1), _W_TURN),
            ):
                ok_part = np.full(len(idx), has_p, dtype=bool) & has_s
                w = np.where(ok_part, w + weight * corr, w)
                total = np.where(ok_part, total + weight, total)
            with np.errstate(divide="ignore", invalid="ignore"):
                sim = np.where(total > 0, w / total, 0.0)
            keep = np.nonzero(sim >= min_sim)[0]
            for k in keep:
                end = int(idx[k]) + bars - 1
                hits.append((float(sim[k]), sym, end, float(cp[k]), float(cv[k]), float(ct[k])))

    hits.sort(key=lambda x: (-x[0], x[1], x[2]))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sim, sym, end, cp, cv, ct in hits:
        if sym in seen:  # 同一只票只留最像的那一天，否则一屏全是同一只
            continue
        seen.add(sym)
        stock = dataset.stocks.get(sym)
        s_price, s_volume, s_turn = _dense(stock, n_days)
        start = end - bars + 1
        p_win = s_price[start: end + 1]
        v_win = s_volume[start: end + 1]
        t_win = s_turn[start: end + 1]
        base_p = float(p_win[0]) if p_win[0] else 0.0
        base_v = float(v_win[0]) if v_win[0] else 0.0
        out.append({
            "symbol": sym,
            "code": str(getattr(stock, "code", "") or ""),
            "name": str(getattr(stock, "name", "") or ""),
            "date": dataset.calendar[end].isoformat(),
            "sim": round(float(sim), 4),
            "corr_p": round(cp, 4),
            "corr_v": round(cv, 4),
            "corr_t": round(ct, 4),
            # 画图用：价格按首日归一成百分比，量/换手按首日归一成倍数
            "price": [round((float(x) / base_p - 1.0) * 100, 2) if base_p else 0.0 for x in p_win],
            "volume": [round(float(x) / base_v, 2) if base_v else 0.0 for x in v_win],
            "turnover": [round(float(x), 2) for x in t_win],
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
    price, volume, turnover = _dense(target, n_days)
    lo = int(asof_index) - bars + 1
    p_win = price[lo: asof_index + 1]
    if np.isnan(p_win).any() or p_win[0] <= 0:
        return {}
    v_win = volume[lo: asof_index + 1]
    t_win = turnover[lo: asof_index + 1]
    base_p, base_v = float(p_win[0]), float(v_win[0]) if v_win[0] else 0.0
    return {
        "date": dataset.calendar[asof_index].isoformat(),
        "start": dataset.calendar[lo].isoformat(),
        "price": [round((float(x) / base_p - 1.0) * 100, 2) for x in p_win],
        "volume": [round(float(x) / base_v, 2) if base_v else 0.0 for x in v_win],
        "turnover": [round(float(x), 2) for x in t_win],
    }
