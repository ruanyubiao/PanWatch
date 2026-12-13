"""大涨事件按「起涨前回撤」分组，比较条件评分差异。只读生产库，不写任何表。

用途：验证「深跌反弹 / 中跌启动 / 浅跌启动」三组里，哪一组的形态能被 30 日窗口
刻画出来。结论（2026-12-08 实测，全市场 3 年窗口）：深跌反弹是唯一同档内显著领先
的一组，中盘/大盘/超大盘同档对比领先 7~11pp，小盘只有 +0.36pp —— 于是 /rally 页面
把「回撤分组」做成列 + 筛选，并默认深跌优先排序。

用的是夹具口径：days_to_50<=60 且 buyable=1（只看快速起涨且买得进的），
区间固定 3 年，四市场分别回放后按 resolved 加权池化。

跑法（云端）：
    cd /opt/PanWatch/app && .venv/bin/python scripts/rally_dd_compare.py
产物默认落 ``data/rally_dd/dd_compare.json``，可用 RALLY_DD_OUT 改。

注意：这个脚本走 ``fork_market._connect()``，需要 ``STOCK_DB_RO_*``。
手工 shell 没有 systemd 的 EnvironmentFile，所以下面先从 .env 自己注入 ——
2026-12-07 那次跑失败（90 条一条没生成）就是漏了这一步。
"""
from __future__ import annotations

import sys, os, json, math, random, time
import datetime as _dt

# 仓库根：scripts/ 的上一级。发布后代码在 /opt/PanWatch/app，所以这样算出来的
# 就是 app/，与线上 import 路径一致；不要再写死 /opt/PanWatch/app。
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def env(path=None):
    path = path or os.getenv("STOCK_ENV_FILE", "/opt/stock/.env")
    d = {}
    for line in open(path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            d[k] = v
    return d


E = env()
# 关键：补上只读行情库凭据（生产环境由 systemd EnvironmentFile 注入）
for _k in ("STOCK_DB_RO_USER", "STOCK_DB_RO_PASSWORD", "STOCK_DB_HOST",
           "STOCK_DB_PORT", "STOCK_DB_NAME"):
    if _k in E and not os.getenv(_k):
        os.environ[_k] = E[_k]
# 兼容：有些部署把只读库写成 STOCK_DB_* 的另一套名字
if not os.getenv("STOCK_DB_RO_USER") and E.get("STOCK_DB_USER"):
    os.environ["STOCK_DB_RO_USER"] = E["STOCK_DB_USER"]
    os.environ["STOCK_DB_RO_PASSWORD"] = E["STOCK_DB_PASSWORD"]

import pymysql

from src.modules.market.fork_rally.store import DD_DEEP_MAX, DD_MID_MAX

OUT = os.getenv("RALLY_DD_OUT") or os.path.join(ROOT, "data", "rally_dd")
os.makedirs(OUT, exist_ok=True)

#: 分档阈值不在这里重写一份 —— 页面（store.DD_BUCKETS）和分析必须同源，
#: 两处各写一个 -30 就会悄悄分叉，报告出来的结论和页面的筛选对不上。
BUCKETS = [
    ("深跌反弹", f"pre_dd_pct <= {DD_DEEP_MAX}", 30),
    ("中跌启动", f"pre_dd_pct > {DD_DEEP_MAX} AND pre_dd_pct <= {DD_MID_MAX}", 30),
    ("浅跌启动", f"pre_dd_pct > {DD_MID_MAX}", 30),
]
SEED = 20261207
WINDOW = 30
YEARS = 3
MAX_DAYS = 400
MARKETS = ("sh", "sz", "cyb", "kcb")


def q(sql, args=None):
    conn = pymysql.connect(host=E["PRESET_DB_HOST"], port=int(E["PRESET_DB_PORT"]),
                           user=E["PRESET_DB_USER"], password=E["PRESET_DB_PASSWORD"],
                           database=E["PRESET_DB_NAME"], charset="utf8mb4",
                           cursorclass=pymysql.cursors.DictCursor)
    try:
        with conn.cursor() as c:
            c.execute(sql, args)
            return c.fetchall()
    finally:
        conn.close()


def pool(evs):
    """把若干事件的聚合量池化成一组（按 resolved 加权）。"""
    evs = [e for e in evs if e.get("resolved")]
    if not evs:
        return None
    sig = sum(e["samples"] for e in evs)
    res = sum(e["resolved"] for e in evs)
    wins = sum(e["prob"] / 100.0 * e["resolved"] for e in evs)
    wsum = sum((e.get("avg_win") or 0) * (e["prob"] / 100.0 * e["resolved"]) for e in evs)
    lsum = sum((e.get("avg_loss") or 0) * (e["resolved"] - e["prob"] / 100.0 * e["resolved"])
               for e in evs)
    if not res or not wins:
        return None
    p = wins / res
    W = wsum / wins
    lossn = res - wins
    L = (lsum / lossn) if lossn else None
    E_ = (p * W - (1 - p) * L) if (L is not None) else None
    ps = sorted(e["prob"] for e in evs)
    return {
        "n_events": len(evs), "signals": sig, "resolved": int(res),
        "prob": round(p * 100, 2),
        "avg_win": round(W, 2),
        "avg_loss": round(L, 2) if L is not None else None,
        "expectancy": round(E_, 2) if E_ is not None else None,
        "score": round(E_ * 10, 1) if E_ is not None else None,
        "median_prob": round(ps[len(ps) // 2], 2),
        "share_p_ge55": round(sum(1 for e in evs if e["prob"] >= 55) / len(evs) * 100, 1),
        "share_p_ge60": round(sum(1 for e in evs if e["prob"] >= 60) / len(evs) * 100, 1),
        "share_E_pos": round(sum(1 for e in evs if (e.get("expectancy") or 0) > 0) / len(evs) * 100, 1),
        "median_gain": round(sorted(e["gain_pct"] for e in evs)[len(evs) // 2], 1),
        "median_cap_yi": round(sorted(e["cap_yi"] for e in evs
                                      if e.get("cap_yi"))[len([e for e in evs if e.get("cap_yi")]) // 2], 1)
        if any(e.get("cap_yi") for e in evs) else None,
        "share_era_2023": round(sum(1 for e in evs if int(str(e["start_date"])[:4]) >= 2023)
                                / len(evs) * 100, 1),
    }


def main():
    base = ("FROM rally_event WHERE days_to_50<=60 AND buyable=1 "
            "AND pre_dd_pct IS NOT NULL")
    counts = {}
    for label, where, _n in BUCKETS:
        counts[label] = q(f"SELECT COUNT(*) n {base} AND {where}")[0]["n"]
    print("分组规模：", counts, flush=True)

    rng = random.Random(SEED)
    picked = {}
    for label, where, n in BUCKETS:
        ids = [r["id"] for r in q(f"SELECT id {base} AND {where}")]
        rng.shuffle(ids)
        picked[label] = sorted(ids[:n])
        print(f"  {label}: 全量 {len(ids)}，抽样 {len(picked[label])}", flush=True)

    all_ids = sorted({i for v in picked.values() for i in v})
    rows = q("SELECT id, symbol, code, name, start_date, gain_pct, cap_yi, tier, "
             "pre_dd_pct, max_dd_pct, days_to_50 "
             f"FROM rally_event WHERE id IN ({','.join(['%s'] * len(all_ids))})", all_ids)
    by_id = {r["id"]: r for r in rows}
    for r in rows:
        r["start_date"] = str(r["start_date"])
        for k in ("gain_pct", "cap_yi", "pre_dd_pct", "max_dd_pct"):
            r[k] = None if r[k] is None else float(r[k])

    from src.modules.market.fork_rally import service
    from src.modules.market.fork_screen import scoring
    from src.modules.market.fork_screen.models import ScreenRequest
    from src.modules.market.fork_infer.data import load_calendar, load_dataset, load_universe
    from src.modules.market.api import fork_market

    t0 = time.time()
    conds = {}
    fails = {}
    for i in all_ids:
        try:
            conds[i] = service.build_condition(by_id[i], WINDOW)
        except Exception as exc:
            conds[i] = {"error": f"{type(exc).__name__}: {exc}"}
            fails[type(exc).__name__] = fails.get(type(exc).__name__, 0) + 1
    ok_ids = [i for i in all_ids if "error" not in conds[i]]
    print(f"生成条件：成功 {len(ok_ids)} / {len(all_ids)}，{time.time() - t0:.0f}s", flush=True)
    if not ok_ids:
        print("!! 生成条件全部失败，先修生成再跑回放。错误分布：", fails, flush=True)
        for i in all_ids[:3]:
            print("   ", by_id[i]["symbol"], conds[i]["error"], flush=True)
        sys.exit(2)

    asof = max(_dt.date.fromisoformat(conds[i]["asof"]) for i in ok_ids)
    print(f"回放截至 {asof}，窗口 {YEARS} 年", flush=True)
    per_market = {i: [] for i in ok_ids}

    # include_st 必须全一致才能共用一次序列构建；统一成 False（对 90 条一视同仁，
    # 不影响组间对比，只影响绝对水平）。
    for i in ok_ids:
        conds[i]["request"]["include_st"] = False

    for market in MARKETS:
        tm = time.time()
        conn = fork_market._connect()
        try:
            start = asof - _dt.timedelta(days=365 * YEARS)
            universe = load_universe(conn, [market], False)
            calendar = load_calendar(conn, start, asof)
            dataset = load_dataset(conn, universe, calendar)
        finally:
            conn.close()
        usable = scoring.usable_days(dataset)
        skip = max(1, math.ceil(len(usable) / MAX_DAYS))
        days = usable[::skip]
        print(f"[{market}] 载入 {time.time() - tm:.0f}s，{len(universe)} 只，"
              f"{len(usable)} 个可用日，抽稀后 {len(days)}", flush=True)

        reqs, keys = [], []
        for i in ok_ids:
            payload = dict(conds[i]["request"])
            payload["markets"] = [market]
            reqs.append(ScreenRequest.model_validate(payload))
            keys.append(i)
        tv = time.time()
        try:
            res = scoring.score_batch(reqs, dataset, days)
            for k, r in zip(keys, res):
                per_market[k].append(r)
            print(f"[{market}] 评估 {len(reqs)} 条 {time.time() - tv:.0f}s", flush=True)
        except Exception as exc:
            print(f"[{market}] 评估失败 {type(exc).__name__}: {exc}", flush=True)
        finally:
            del dataset

    out = {"generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
           "window": WINDOW, "years": YEARS, "max_days": MAX_DAYS,
           "markets": list(MARKETS), "seed": SEED, "asof": str(asof),
           "include_st": False,
           "counts": counts, "gen_ok": len(ok_ids), "gen_fail": len(all_ids) - len(ok_ids),
           "groups": {}, "by_tier": {}, "events": []}

    for label, _w, _n in BUCKETS:
        for i in picked[label]:
            ev = dict(by_id[i])
            ev["group"] = label
            ev["tier_used"] = conds.get(i, {}).get("tier")
            if i not in conds or "error" in conds[i]:
                ev["error"] = conds.get(i, {}).get("error", "未生成")
                out["events"].append(ev)
                continue
            collected = [p for p in per_market[i] if "error" not in p]
            if not collected:
                ev["error"] = "回放无产出"
                out["events"].append(ev)
                continue
            ev.update(service._merge(collected))
            out["events"].append(ev)

    for label, _w, _n in BUCKETS:
        g = pool([e for e in out["events"] if e["group"] == label and "error" not in e])
        out["groups"][label] = g or {"n_events": 0}

    # 同档内：按 (分组, 市值档) 池化
    for label, _w, _n in BUCKETS:
        for tier in ("小盘", "中盘", "大盘", "超大盘", None):
            evs = [e for e in out["events"]
                   if e["group"] == label and e.get("tier_used") == tier and "error" not in e]
            if not evs:
                continue
            g = pool(evs)
            if g:
                out["by_tier"][f"{label}|{tier}"] = g

    # 同档内差异 + 加权
    deltas = []
    for tier in ("小盘", "中盘", "大盘", "超大盘", None):
        a = out["by_tier"].get(f"深跌反弹|{tier}")
        b = out["by_tier"].get(f"浅跌启动|{tier}")
        if not a or not b:
            continue
        w = min(a["resolved"], b["resolved"])
        deltas.append({"tier": tier or "无档",
                       "deep_p": a["prob"], "shallow_p": b["prob"],
                       "delta_p": round(b["prob"] - a["prob"], 2),
                       "deep_E": a["expectancy"], "shallow_E": b["expectancy"],
                       "delta_E": (round(b["expectancy"] - a["expectancy"], 2)
                                   if (a["expectancy"] is not None and b["expectancy"] is not None) else None),
                       "weight": w})
    tw = sum(d["weight"] for d in deltas)
    out["within_tier"] = deltas
    out["weighted_delta_p"] = (round(sum(d["delta_p"] * d["weight"] for d in deltas) / tw, 2)
                               if tw else None)
    out["weighted_delta_E"] = (round(sum((d["delta_E"] or 0) * d["weight"] for d in deltas) / tw, 2)
                               if tw else None)

    path = os.path.join(OUT, "dd_compare.json")
    json.dump(out, open(path, "w"), ensure_ascii=False, indent=1, default=str)

    print("\n==== 分组汇总（池化） ====", flush=True)
    for label in out["groups"]:
        print(label, json.dumps(out["groups"][label], ensure_ascii=False), flush=True)
    print("\n==== 同档内对比 ====", flush=True)
    for d in deltas:
        print(d["tier"], f"深跌 {d['deep_p']}% / 浅跌 {d['shallow_p']}% → "
              f"Δp {d['delta_p']:+.2f}pp，ΔE {(d['delta_E'] or 0):+.2f}pp，权重 {d['weight']}",
              flush=True)
    print(f"\n加权 Δp = {out['weighted_delta_p']}pp，加权 ΔE = {out['weighted_delta_E']}pp",
          flush=True)
    print(f"\n写入 {path}，总耗时 {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
