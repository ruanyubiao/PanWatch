#!/usr/bin/env python
"""按新门槛复核四档候选（2026-12-06，Hermes 决定的方向）。

门槛为什么改
------------
旧门槛是绝对胜率 60%。四档的池基准胜率分别是 52.9 / 47.4 / 46.5 / 46.5，
要求 60% 等于要求超大盘做出 +13.5pp 的抬升 —— 4000 条候选里最好的一条
只做到 +2.3pp。这不是"没搜到"，是门槛与池基准脱节。

新门槛两条：
  A 相对本档基准 +DELTA pp（DELTA=2.0），E>0，n>=3000；
  B 2025+ 窗口 E>0 且 n>=300（样本外仍在赚钱）。
B 是必须的：上一批 201 分的条件在 2025 窗口掉到 -44 分就是这个原因。

排序用「稳健分」= min(全史分, 2025分)，最弱的那个窗口说话。
"""
from __future__ import annotations

import gc
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

APP = "/opt/PanWatch/app"
ROOT = Path(APP) if os.path.isdir(APP) else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATA = Path("/opt/PanWatch/data")

_ENV = "/opt/stock/.env"
if os.path.exists(_ENV):
    for _l in open(_ENV, encoding="utf-8"):
        _l = _l.strip()
        if _l and not _l.startswith("#") and "=" in _l:
            _k, _v = _l.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

import pymysql  # noqa: E402

from src.modules.market.api import fork_market  # noqa: E402
from src.modules.market.fork_infer.data import (  # noqa: E402
    load_calendar, load_dataset, load_universe)
from src.modules.market.fork_screen import scoring, tier_battery as tb  # noqa: E402
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402

DELTA_P = 2.0      # 相对本档基准的胜率抬升（百分点）
MIN_N = 3000       # 全史最少样本
MIN_N_25 = 300     # 2025+ 最少样本
TOP_PER_TIER = 20  # 每档取 E 最高的多少条进复核
MARKETS = ("sh", "sz", "cyb", "kcb")
EVERY = 3
START = date(2021, 1, 4)
SINCE = date(2025, 1, 1)


def _pool_conn():
    e = {}
    for l in open("/opt/stock/.env", encoding="utf-8"):
        l = l.strip()
        if l and not l.startswith("#") and "=" in l:
            k, v = l.split("=", 1)
            e[k.strip()] = v.strip().strip('"').strip("'")
    pw = e.get("PRESET_DB_PASSWORD") or e.get("STOCK_DB_PASSWORD")
    return pymysql.connect(host=e["PRESET_DB_HOST"], port=int(e["PRESET_DB_PORT"]),
                           user=e["PRESET_DB_USER"], password=pw,
                           database=e["PRESET_DB_NAME"], charset="utf8mb4")


def load_candidates():
    """取每档 E 最高的 TOP_PER_TIER 条（n>=3000, E>0）+ 该档 cap_only 基准。"""
    c = _pool_conn()
    cur = c.cursor()
    cur.execute("select name,op,rule,prob,expct,n_signals from screen_explore_log where session_id=15")
    rows = cur.fetchall()
    c.close()
    by = {}
    for name, op, rule, p, ex, n in rows:
        tier = op.split("/")[-1]
        by.setdefault(tier, []).append(dict(
            tier=tier, name=name, rule=json.loads(rule) if isinstance(rule, str) else rule,
            p=float(p) if p is not None else None,
            ex=float(ex) if ex is not None else None,
            n=int(n or 0)))
    picked = []
    for tier, lst in by.items():
        base = [x for x in lst if x["name"].endswith("-cap_only")]
        picked.extend(base[:1])
        ok = [x for x in lst if x["n"] >= MIN_N and x["ex"] is not None and x["ex"] > 0
              and x["name"] != (base[0]["name"] if base else "")]
        ok.sort(key=lambda x: -x["ex"])
        picked.extend(ok[:TOP_PER_TIER])
    return picked


def _acc():
    return {"wins": 0, "resolved": 0, "win_sum": 0.0, "loss_sum": 0.0, "signals": 0}


def _merge(acc, r):
    wins = int(r.get("wins") or 0)
    res = int(r.get("resolved") or 0)
    acc["wins"] += wins
    acc["resolved"] += res
    acc["signals"] += int(r.get("signals") or 0)
    if r.get("avg_win") is not None:
        acc["win_sum"] += float(r["avg_win"]) * wins
    if r.get("avg_loss") is not None:
        acc["loss_sum"] += float(r["avg_loss"]) * (res - wins)


def _pool(acc):
    res = acc["resolved"]
    if not res:
        return {"win_rate": None, "avg_win": None, "avg_loss": None,
                "expectancy": None, "score": None, "resolved": 0, "signals": acc["signals"]}
    wins = acc["wins"]
    aw = acc["win_sum"] / wins if wins else None
    al = acc["loss_sum"] / (res - wins) if res - wins else None
    ex = (acc["win_sum"] - acc["loss_sum"]) / res
    return {"win_rate": wins / res, "avg_win": aw, "avg_loss": al, "expectancy": ex,
            "score": round(ex * scoring.SCALE, 1), "resolved": res,
            "wins": wins, "signals": acc["signals"]}


def _load(market):
    conn = fork_market._connect()  # noqa: SLF001
    try:
        cal = load_calendar(conn, START, date.today())
        uni = load_universe(conn, [market], tb.INCLUDE_ST)
        ds = load_dataset(conn, uni, cal)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return ds


def _days(ds, since=None):
    usable = scoring.usable_days(ds)
    step = scoring.sampling_every(len(usable), EVERY)
    days = usable[::step]
    if since is not None:
        days = [d for d in days if ds.calendar[d] >= since]
    return days


def _req(rule):
    return ScreenRequest(trading_days=tb.TRADING_DAYS, markets=list(tb.MARKETS),
                         include_st=tb.INCLUDE_ST, rule=rule)


def main():
    t_all = time.time()
    cands = load_candidates()
    print(f"[cand] {len(cands)} 条进复核"
          f"（每档 E 最高 {TOP_PER_TIER} 条 + 基准）", flush=True)
    for c in cands:
        c["acc_all"] = _acc()
        c["acc_25"] = _acc()

    for mkt in MARKETS:
        print(f"[load] {mkt} …", flush=True)
        ds = _load(mkt)
        d_all = _days(ds)
        d_25 = _days(ds, SINCE)
        print(f"  [{mkt}] {len(ds.stocks)} 只 × 全史 {len(d_all)} 天 + 2025+ {len(d_25)} 天"
              f"（累计 {time.time() - t_all:.0f}s）", flush=True)
        reqs = [_req(c["rule"]) for c in cands]
        t0 = time.time()
        r_all = scoring.score_batch(reqs, ds, d_all)
        r_25 = scoring.score_batch(reqs, ds, d_25)
        for c, a, b in zip(cands, r_all, r_25):
            _merge(c["acc_all"], a)
            _merge(c["acc_25"], b)
        print(f"  [{mkt}] 评估完成 {time.time() - t0:.0f}s", flush=True)
        del ds, reqs, r_all, r_25
        gc.collect()

    for c in cands:
        c["full"] = _pool(c.pop("acc_all"))
        c["w25"] = _pool(c.pop("acc_25"))

    # 每档基准用四市场重算的 cap_only，不用代理市场的数
    base = {}
    for c in cands:
        if c["name"].endswith("-cap_only") and c["full"]["win_rate"] is not None:
            base[c["tier"]] = c["full"]["win_rate"] * 100

    print("\n[tier base] 四市场基准胜率：" +
          "、".join(f"{k} {v:.2f}%" for k, v in sorted(base.items())), flush=True)

    for c in cands:
        f, w = c["full"], c["w25"]
        b = base.get(c["tier"])
        c["base_p"] = b
        c["rel_p"] = None if (f["win_rate"] is None or b is None) else f["win_rate"] * 100 - b
        ok_a = (c["rel_p"] is not None and c["rel_p"] >= DELTA_P
                and (f["expectancy"] or 0) > 0 and (f["resolved"] or 0) >= MIN_N)
        ok_b = (w["expectancy"] is not None and w["expectancy"] > 0
                and (w["resolved"] or 0) >= MIN_N_25)
        c["ok_a"], c["ok_b"] = ok_a, ok_b
        c["keep"] = bool(ok_a and ok_b)
        c["robust"] = min(f["score"] or 0, w["score"] or 0)
        if c["name"].endswith("-cap_only"):
            c["keep"] = False

    finals = [c for c in cands if not c["name"].endswith("-cap_only")]
    finals.sort(key=lambda c: -c["robust"])

    print("\n[result] 四市场合并（按稳健分排序，稳健分 = min(全史, 2025+)）", flush=True)
    print(f"{'条件':<34}{'p全史':>8}{'相对':>7}{'n':>8}{'E全史':>8}{'S全史':>7}"
          f"{'p2025':>8}{'E2025':>8}{'S2025':>7}{'稳健':>7}  判定", flush=True)
    for c in finals:
        f, w = c["full"], c["w25"]
        def pct(v):
            return "—" if v is None else f"{v * 100:.1f}%"
        def num(v):
            return "—" if v is None else f"{v:.1f}"
        print(f"{c['name'][:33]:<34}{pct(f['win_rate']):>8}"
              f"{(('%+.1f' % c['rel_p']) if c['rel_p'] is not None else '—'):>7}"
              f"{f['resolved']:>8}{pct(f['expectancy']):>8}{num(f['score']):>7}"
              f"{pct(w['win_rate']):>8}{pct(w['expectancy']):>8}{num(w['score']):>7}"
              f"{c['robust']:>7.1f}  "
              f"{'合格' if c['keep'] else ('A过/B不过' if c['ok_a'] else 'A不过')}", flush=True)

    out = DATA / "tier_final" / "result.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps([
        {"name": c["name"], "tier": c["tier"], "keep": c["keep"],
         "ok_a": c["ok_a"], "ok_b": c["ok_b"], "rel_p": c["rel_p"],
         "full": c["full"], "w25": c["w25"], "robust": c["robust"],
         "rule": c["rule"]} for c in cands], ensure_ascii=False, default=str), encoding="utf-8")
    print(f"\n[out] {out}", flush=True)

    kept = [c for c in finals if c["keep"]]
    print(f"[done] 复核 {len(finals)} 条，合格 {len(kept)} 条，"
          f"耗时 {time.time() - t_all:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
