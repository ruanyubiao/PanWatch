"""箱体条件的历史命中率校准（可复算）。

用法（云端，需 STOCK_DB_* 环境变量）：

    set -a; . /opt/stock/.env; set +a
    /opt/PanWatch/venv/bin/python scripts/box_hitrate.py            # 默认：N=60、容差扫描
    /opt/PanWatch/venv/bin/python scripts/box_hitrate.py --n 40 60 90

口径与线上条件完全一致（2026-12-03 校准）：
  上沿 = 最高价 95 分位、下沿 = 最低价 5 分位（后复权，与 c_adj 同口径）
  振幅 3%–35%；触碰容差按**箱体高度**的百分比；摆动点左右各 3 根；
  净位移 ≤ 0.5 倍箱高且 ≤ 20%；回归斜率 ≤ 10%/窗口；中段收盘占比 ≥ 50%；
  单根异常 ≤ 1；越界插针 ≤ 1%。

为什么容差按箱高而不是按价格：按箱高才与「箱子多高」无关。早期用「5% 箱高」
（≈0.5% 价）时严格口径只剩 0.3 只/日，用「5% 价」时又松到 334 只/日 —— 同一套
规则差三个数量级，只是因为这一处单位。

实测（2024-06-03 ~ 2026-11-30，122 个评估日，5359 只，N=60）：
  容差 15% 箱高 + 插针 0.5% → 30.2 只/日（0.56%）  ← 线上默认（2026-12-03 收紧）
  插针是最强限制项：同样 15% 容差把插针放回 1% 就回到 111.4 只/日。
以下三行是插针 1% 口径下的历史值，留作对照：
  容差 10% 箱高 → 91.6 只/日（1.71%）
  容差 15% 箱高 → 111.4 只/日（2.08%）
  容差 20% 箱高 → 129.1 只/日（2.41%）   ← 线上默认
  容差 30% 箱高 → 155.2 只/日（2.90%）
单项通过率（容差 20%）：振幅 59.1% / 摆动 51.0% / 趋势 25.7% / 中段 81.0% / 异常 95.9%
2026-12-02 单日：默认 110 只；关插针 393 只；关插针且只看触碰 505 只。
"""

from __future__ import annotations

import argparse
import datetime
import os

import numpy as np
import pymysql

Q_UP, Q_LO = 0.95, 0.05
MIN_LEN_FRAC = 0.8


def load(start="2023-06-01"):
    """面板：dates × codes 的后复权 high/low/close（流式读，云上只有 1GB 可用）。"""
    conn = pymysql.connect(
        host=os.environ["STOCK_DB_HOST"], port=int(os.environ["STOCK_DB_PORT"]),
        user=os.environ["STOCK_DB_USER"], password=os.environ["STOCK_DB_PASSWORD"],
        database=os.environ["STOCK_DB_NAME"], charset="utf8mb4")
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT trade_date FROM stock_daily WHERE trade_date >= %s ORDER BY trade_date", (start,))
    dates = [r[0] for r in cur.fetchall()]
    di = {d: i for i, d in enumerate(dates)}
    cur.execute("SELECT DISTINCT code FROM stock_daily WHERE trade_date >= %s", (start,))
    codes = sorted({r[0] for r in cur.fetchall() if not str(r[0]).startswith(("4", "8", "92"))})
    ci = {c: i for i, c in enumerate(codes)}
    H = np.full((len(dates), len(codes)), np.nan, np.float32)
    L = np.full((len(dates), len(codes)), np.nan, np.float32)
    C = np.full((len(dates), len(codes)), np.nan, np.float32)
    sc = conn.cursor(pymysql.cursors.SSCursor)
    sc.execute("SELECT trade_date, code, high, low, close, adj_factor, traded "
               "FROM stock_daily WHERE trade_date >= %s", (start,))
    for d, code, high, low, close, adj, traded in sc:
        j = ci.get(code)
        if j is None or traded == 0 or high is None or low is None or close is None:
            continue
        f = float(adj or 1.0)
        i = di[d]
        H[i, j] = float(high) * f
        L[i, j] = float(low) * f
        C[i, j] = float(close) * f
    sc.close()
    conn.close()
    return dates, codes, H, L, C


def swings(P, k=3, kind="max"):
    """i 处是否是摆动点。

    ``kind="max"`` 找局部高点（用于 high），``"min"`` 找局部低点（用于 low）。
    早期版本对 low 也用了「局部高点」的比较，导致「摆动低点」几乎永远数不到 2 个，
    命中率被低估一个数量级（20% 容差下 12 只/日 vs 实际 ~110 只/日）——引擎一直
    是对的，错的是这个回测脚本。
    """
    D, S = P.shape
    out = np.ones((D, S), bool)
    out[:k] = False
    out[-k:] = False
    for off in range(1, k + 1):
        if kind == "max":
            out[k:-k] &= P[k:-k] >= P[k - off:-k - off]
            out[k:-k] &= P[k:-k] >= P[k + off:D - k + off]
        else:
            out[k:-k] &= P[k:-k] <= P[k - off:-k - off]
            out[k:-k] &= P[k:-k] <= P[k + off:D - k + off]
    return out


def evaluate(H, L, C, end_idx, n, zone, swing_k=3, mid_frac=0.50, amp=(0.03, 0.35),
             max_disp=0.20, max_slope=0.10, spike=0.01):
    s = end_idx - n + 1
    if s < 0:
        return None
    hW, lW, cW = H[s:end_idx + 1], L[s:end_idx + 1], C[s:end_idx + 1]
    valid = np.isfinite(hW) & np.isfinite(lW) & np.isfinite(cW)
    vcount = valid.sum(axis=0)
    Hf = np.where(valid, hW, np.nan)
    Lf = np.where(valid, lW, np.nan)
    Cf = np.where(valid, cW, np.nan)
    upper = np.nanquantile(Hf, Q_UP, axis=0)
    lower = np.nanquantile(Lf, Q_LO, axis=0)
    height = upper - lower
    with np.errstate(invalid="ignore", divide="ignore"):
        rate = height / lower
        mean_c = np.nanmean(Cf, axis=0)
        z = height * zone
        tol = z  # 与引擎一致：容差就是箱高的百分比，不再另加价格封顶
    ok_n = vcount >= n * MIN_LEN_FRAC
    amp_ok = np.isfinite(rate) & (rate >= amp[0]) & (rate <= amp[1])

    up_t = valid & (hW >= upper - tol)
    lo_t = valid & (lW <= lower + tol)
    idx = np.arange(n)[:, None]
    up_f = np.where(up_t, idx, n).min(axis=0)
    up_l = np.where(up_t, idx, -1).max(axis=0)
    lo_f = np.where(lo_t, idx, n).min(axis=0)
    lo_l = np.where(lo_t, idx, -1).max(axis=0)
    touch_ok = (up_t.sum(axis=0) >= 2) & (lo_t.sum(axis=0) >= 2) & \
               ((up_l - up_f) >= 5) & ((lo_l - lo_f) >= 5)

    sh = swings(hW, swing_k, "max") & (hW >= upper - z)
    sl = swings(lW, swing_k, "min") & (lW <= lower + z)
    swing_ok = (sh.sum(axis=0) >= 2) & (sl.sum(axis=0) >= 2)

    with np.errstate(invalid="ignore", divide="ignore"):
        disp_h = np.abs(Cf[-1] - Cf[0]) / height
        disp_p = np.abs(Cf[-1] - Cf[0]) / mean_c
    t = np.arange(n, dtype=np.float64) - (n - 1) / 2
    slope = np.nansum(t[:, None] * (Cf - mean_c), axis=0) / (t ** 2).sum()
    with np.errstate(invalid="ignore", divide="ignore"):
        slope_rel = np.abs(slope) * n / mean_c
    trend_ok = (disp_h <= 0.5) & (disp_p <= max_disp) & (slope_rel <= max_slope)

    mid = (Cf >= (lower + 0.2 * height)) & (Cf <= (upper - 0.2 * height))
    mid_ok = mid.sum(axis=0) / np.maximum(vcount, 1) >= mid_frac
    with np.errstate(invalid="ignore", divide="ignore"):
        bar_amp = (hW - lW) / mean_c
    anomaly_ok = (valid & (bar_amp > 0.6 * height)).sum(axis=0) <= 1
    with np.errstate(invalid="ignore", divide="ignore"):
        spike_ok = np.nanmax(np.where(valid, hW, np.nan), axis=0) <= upper * (1 + spike)

    full = ok_n & amp_ok & touch_ok & swing_ok & trend_ok & mid_ok & anomaly_ok & spike_ok \
        & np.isfinite(height) & (height > 0)
    return dict(full=full, amp=amp_ok & ok_n, swing=swing_ok & ok_n, trend=trend_ok & ok_n,
                mid=mid_ok & ok_n, anomaly=anomaly_ok & ok_n)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, nargs="+", default=[60])
    ap.add_argument("--zone", type=float, nargs="+", default=[0.10, 0.15, 0.20, 0.30])
    ap.add_argument("--start", default="2024-06-01", help="评估起点（面板会多载一年预热）")
    ap.add_argument("--step", type=int, default=5, help="每几个交易日取一个评估日")
    ap.add_argument("--spike", type=float, default=0.01, help="越界插针容差，0 = 关闭（与引擎 spike_pct 对应）")
    args = ap.parse_args()

    # 面板多载约一年预热（n 最大 250 时自行调大 --start 前的预热由 load 的 start 决定）
    dates, codes, H, L, C = load(start="2023-06-01")
    start_i = next(i for i, d in enumerate(dates) if d >= datetime.date.fromisoformat(args.start))
    eval_idx = list(range(start_i, len(dates), args.step))
    print(f"panel {len(codes)} codes x {len(dates)} days, {len(eval_idx)} eval dates "
          f"({dates[eval_idx[0]]} .. {dates[eval_idx[-1]]})", flush=True)
    for n in args.n:
        for zone in args.zone:
            per_day = []
            acc = {k: 0.0 for k in ("amp", "swing", "trend", "mid", "anomaly")}
            for ei in eval_idx:
                r = evaluate(H, L, C, ei, n, zone, spike=args.spike)
                if r is None:
                    continue
                per_day.append(int(r["full"].sum()))
                for k in acc:
                    acc[k] += float(r[k].sum())
            a = np.array(per_day, float)
            print(f"N={n} zone={zone:.0%} 箱高 spike={args.spike:.1%} → 均值 {a.mean():6.1f} 只/日  中位 {np.median(a):4.0f}  "
                  f"p90 {np.percentile(a,90):4.0f}  有信号日 {np.mean(a>0):3.0%}  占全市场 {a.mean()/len(codes):.2%}  "
                  f"| 单项 振幅 {acc['amp']/len(eval_idx)/len(codes):.0%} 摆动 {acc['swing']/len(eval_idx)/len(codes):.1%} "
                  f"趋势 {acc['trend']/len(eval_idx)/len(codes):.0%} 中段 {acc['mid']/len(eval_idx)/len(codes):.0%} "
                  f"异常 {acc['anomaly']/len(eval_idx)/len(codes):.0%}", flush=True)


if __name__ == "__main__":
    main()
