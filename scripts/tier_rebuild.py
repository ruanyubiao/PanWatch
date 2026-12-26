#!/usr/bin/env python
"""把已保存的条件重写到 2026-12-07 的新市值分档，并整批重算分数。

为什么要这个脚本
----------------
市值分档从 50/150/300 改成 50/100/300（用户 2026-12-07）。已保存条件里的
``market_cap`` 节点是**写死的旧边界**，改 ``tiers.TIERS`` 不会回头改它们：
不重写节点，库里那批条件仍然按 50–150 的中盘在选股，和页面上写的「50–100」
对不上，而且没人看得出来。

中盘（50–150 → 50–100）池子收窄、大盘（150–300 → 100–300）池子放宽，
所以这两档的基准胜率也跟着变。门槛里的「相对本档基准 +2pp」必须用**重算后的
基准**，否则等于拿旧尺子量新布。

门槛与排序沿用 2026-12-06 定的那套（见 ``tier_final_replay.py``）：
  A 相对本档基准 +2pp、E>0、n≥3000
  B 2025-01-01 起 E>0 且 n≥300
不合格的删除（"不合格不保存"是既定规则），删前整表备份到 JSON。

跑法
----
    /opt/PanWatch/venv/bin/python app/scripts/tier_rebuild.py            # 只看，不写库
    /opt/PanWatch/venv/bin/python app/scripts/tier_rebuild.py --write    # 写分 + 删不合格
"""

from __future__ import annotations

import gc
import json
import os
import sys
import time
from datetime import date, datetime
from pathlib import Path

APP = "/opt/PanWatch/app"
ROOT = Path(APP) if os.path.isdir(APP) else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATA = Path(os.environ.get("DATA_DIR") or "/opt/PanWatch/data")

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
from src.modules.market.fork_screen import scoring, tier_battery as tb, tiers  # noqa: E402
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402

DELTA_P = 2.0
MIN_N = 3000
MIN_N_25 = 300
MARKETS = ("sh", "sz", "cyb", "kcb")
EVERY = 3
START = date(2021, 1, 4)
SINCE = date(2025, 1, 1)

#: 旧分档写进条件里的市值边界值 —— 只剥这些，别的 market_cap 节点是因子不是档位
_OLD_CAP_VALUES = {50.0, 100.0, 150.0, 300.0}


def _conn():
    e = {}
    for line in open("/opt/stock/.env", encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            e[k.strip()] = v.strip().strip('"').strip("'")
    return pymysql.connect(
        host=e["PRESET_DB_HOST"], port=int(e["PRESET_DB_PORT"]),
        user=e["PRESET_DB_USER"], password=e["PRESET_DB_PASSWORD"],
        database=e["PRESET_DB_NAME"], charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor, autocommit=True,
    )


def _strip_tier_nodes(rule: dict) -> dict:
    """摘掉根组上「档位带来的」market_cap 节点（只认旧边界那几个值）。"""
    root = json.loads(json.dumps(rule))  # 深拷贝
    if root.get("type") != "group":
        return root
    kept = []
    for child in root.get("children") or []:
        if (
            isinstance(child, dict)
            and child.get("name") == "market_cap"
            and child.get("type") == "condition"
            and float((child.get("params") or {}).get("n") or 0) == 1
            and (child.get("params") or {}).get("op") in ("lt", "gte")
            and round(float((child.get("params") or {}).get("value") or -1), 6) in _OLD_CAP_VALUES
        ):
            continue
        kept.append(child)
    root["children"] = kept
    return root


def _tier_of_name(name: str) -> str | None:
    for label in tiers.TIER_LABELS:
        if name.startswith(f"{label}-"):
            return label
    return None


def _load(market):
    conn = fork_market._connect()  # noqa: SLF001
    try:
        cal = load_calendar(conn, START, date.today())
        uni = load_universe(conn, [market], tb.INCLUDE_ST)
        return load_dataset(conn, uni, cal)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _days(ds, since=None):
    usable = scoring.usable_days(ds)
    days = usable[::scoring.sampling_every(len(usable), EVERY)]
    if since is not None:
        days = [d for d in days if ds.calendar[d] >= since]
    return days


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
    return {
        "win_rate": wins / res,
        "avg_win": acc["win_sum"] / wins if wins else None,
        "avg_loss": acc["loss_sum"] / (res - wins) if res - wins else None,
        "expectancy": (acc["win_sum"] - acc["loss_sum"]) / res,
        "score": round((acc["win_sum"] - acc["loss_sum"]) / res * scoring.SCALE, 1),
        "resolved": res, "wins": wins, "signals": acc["signals"],
    }


def main() -> int:
    write = "--write" in sys.argv
    t0 = time.time()

    conn = _conn()
    cur = conn.cursor()
    cur.execute("SELECT id, name, request, score, prob, source FROM screen_preset")
    rows = cur.fetchall()
    print(f"[load] 已保存条件 {len(rows)} 条", flush=True)

    backup = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "reason": "市值分档 50/150/300 → 50/100/300 重算前备份",
        "rows": rows,
    }
    bdir = DATA / "backups" / "tiers"
    bdir.mkdir(parents=True, exist_ok=True)
    bpath = bdir / f"presets_prerebuild-{datetime.now():%Y%m%d-%H%M%S}.json"
    bpath.write_text(json.dumps(backup, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"[backup] {bpath}", flush=True)

    cands, skipped = [], []
    for row in rows:
        label = _tier_of_name(row["name"])
        req = row["request"] if isinstance(row["request"], dict) else json.loads(row["request"])
        if label is None:
            # 名字不带档位前缀的条件（手动存的、或非分档搜索的）不在本次重算范围
            skipped.append(row["name"])
            continue
        base_rule = _strip_tier_nodes(req["rule"])
        new_rule = tiers.with_tier(base_rule, label)
        cands.append({
            "id": row["id"], "name": row["name"], "tier": label,
            "rule": new_rule, "rule_old": req["rule"],
            "request": {**req, "rule": new_rule},
            "acc_all": _acc(), "acc_25": _acc(),
        })

    # 每档基准（只带市值约束）—— 中盘/大盘池子变了，基准必须重算
    for label in tiers.TIER_LABELS:
        cands.append({
            "id": None, "name": f"{label}-cap_only", "tier": label,
            "rule": tiers.with_tier({"type": "group", "operator": "AND", "children": []}, label),
            "rule_old": None, "request": None,
            "acc_all": _acc(), "acc_25": _acc(),
        })
    for c in cands:
        if c["request"] is None:
            c["request"] = {"rule": c["rule"], "markets": list(MARKETS),
                            "include_st": tb.INCLUDE_ST, "trading_days": tb.TRADING_DAYS}
    print(f"[prep] 重算 {len(cands)} 条（含 4 条基准），跳过 {len(skipped)} 条无档位前缀", flush=True)

    for mkt in MARKETS:
        ds = _load(mkt)
        d_all, d_25 = _days(ds), _days(ds, SINCE)
        print(f"  [{mkt}] {len(ds.stocks)} 只 × 全史 {len(d_all)} 天 + 2025+ {len(d_25)} 天"
              f"（{time.time() - t0:.0f}s）", flush=True)
        reqs = [ScreenRequest(trading_days=tb.TRADING_DAYS, markets=list(MARKETS),
                              include_st=tb.INCLUDE_ST, rule=c["rule"]) for c in cands]
        t1 = time.time()
        r_all = scoring.score_batch(reqs, ds, d_all)
        r_25 = scoring.score_batch(reqs, ds, d_25)
        for c, a, b in zip(cands, r_all, r_25):
            _merge(c["acc_all"], a)
            _merge(c["acc_25"], b)
        print(f"  [{mkt}] 完成 {time.time() - t1:.0f}s", flush=True)
        del ds, reqs, r_all, r_25
        gc.collect()

    for c in cands:
        c["full"], c["w25"] = _pool(c.pop("acc_all")), _pool(c.pop("acc_25"))

    base = {c["tier"]: c["full"]["win_rate"] * 100
            for c in cands if c["id"] is None and c["full"]["win_rate"] is not None}
    print("\n[tier base] 新分档下的四市场基准胜率："
          + "、".join(f"{k} {v:.2f}%" for k, v in sorted(base.items())), flush=True)

    finals = [c for c in cands if c["id"] is not None]
    for c in finals:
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

    finals.sort(key=lambda c: -c["robust"])
    print(f"\n{'条件':<32}{'档':>5}{'p全史':>8}{'相对':>7}{'n':>8}{'E':>8}{'S':>7}"
          f"{'p2025':>8}{'S2025':>7}{'稳健':>7}  判定", flush=True)
    for c in finals:
        f, w = c["full"], c["w25"]
        def pct(v):
            return "—" if v is None else f"{v * 100:.1f}%"
        def num(v):
            return "—" if v is None else f"{v:.1f}"
        print(f"{c['name'][:31]:<32}{c['tier']:>5}{pct(f['win_rate']):>8}"
              f"{(('%+.1f' % c['rel_p']) if c['rel_p'] is not None else '—'):>7}"
              f"{f['resolved']:>8}{pct(f['expectancy']):>8}{num(f['score']):>7}"
              f"{pct(w['win_rate']):>8}{num(w['score']):>7}{c['robust']:>7.1f}  "
              f"{'合格' if c['keep'] else ('A过B不过' if c['ok_a'] else 'A不过')}", flush=True)

    kept = [c for c in finals if c["keep"]]
    dropped = [c for c in finals if not c["keep"]]
    print(f"\n[summary] 重算 {len(finals)} 条：合格 {len(kept)}、不合格 {len(dropped)}", flush=True)
    by_tier = {}
    for c in kept:
        by_tier.setdefault(c["tier"], 0)
        by_tier[c["tier"]] += 1
    print("[by tier] " + "、".join(f"{k} {v}" for k, v in sorted(by_tier.items())), flush=True)

    out = DATA / "tier_rebuild" / "result.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps([{
        "id": c["id"], "name": c["name"], "tier": c["tier"], "keep": c["keep"],
        "base_p": c["base_p"], "rel_p": c["rel_p"], "full": c["full"], "w25": c["w25"],
        "robust": c["robust"], "rule": c["rule"],
    } for c in finals], ensure_ascii=False, default=str), encoding="utf-8")
    print(f"[out] {out}", flush=True)

    if not write:
        print("[dry] 未写库（加 --write 才写分与删除）", flush=True)
        return 0

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for c in kept:
        f = c["full"]
        # prob / avg_win / avg_loss / expct 库里是**百分数**（页面 pctText 直接加 %），
        # 而 score 是 E×10 的量纲。n_signals 存结算样本数（resolved），不是信号数。
        cur.execute(
            "UPDATE screen_preset SET score=%s, prob=%s, avg_win=%s, avg_loss=%s,"
            " expct=%s, n_signals=%s, score_at=%s, request=%s WHERE id=%s",
            (
                f["score"],
                round((f["win_rate"] or 0) * 100, 1),
                None if f["avg_win"] is None else round(f["avg_win"] * 100, 2),
                None if f["avg_loss"] is None else round(f["avg_loss"] * 100, 2),
                None if f["expectancy"] is None else round(f["expectancy"] * 100, 2),
                f["resolved"],
                now,
                json.dumps(c["request"], ensure_ascii=False),
                c["id"],
            ),
        )
    if dropped:
        ids = [c["id"] for c in dropped]
        cur.execute(f"DELETE FROM screen_preset WHERE id IN ({','.join(['%s'] * len(ids))})", ids)
    # 删掉的也留一份，便于复核
    (bdir / f"presets_dropped-{datetime.now():%Y%m%d-%H%M%S}.json").write_text(
        json.dumps([{"id": c["id"], "name": c["name"], "tier": c["tier"],
                     "full": c["full"], "w25": c["w25"], "rel_p": c["rel_p"],
                     "rule": c["rule"]} for c in dropped], ensure_ascii=False, default=str),
        encoding="utf-8")
    print(f"[write] 更新分数 {len(kept)} 条、删除 {len(dropped)} 条", flush=True)
    conn.close()
    print(f"[done] {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
