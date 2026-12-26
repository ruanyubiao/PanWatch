#!/usr/bin/env python
"""按市值档从零生成条件并打分入库（用户 2026-12-06）。

为什么要新写一套而不是沿用 ``tier_search.py``
----------------------------------------------
``tier_search.py`` 是「把已有条件按档切开」，实测切不动：已有条件的信号
87%–99% 落在小盘，中盘只剩几十个、大盘与超大盘只有个位数，样本量过不了门槛。
根因是历史条件的因子本身就偏小盘（成交额 ≤ 3 亿、换手 1–5%）。

这个脚本改成**每档从零生成候选**：``档位市值约束（不可变）+ 1~2 个因子``。
两轮：
1. 单因子：每档 20 个因子 + 1 条「只带市值约束」的基准；
2. 组合：每档取第一轮里最好的 4 个因子两两组合。

为什么分市场跑再合并
--------------------
这台机器 3.7G，mysqld 常驻 1.6G，四市场一起载入面板要 800MB+，之前因此 OOM 过
（内核挑了 mysqld 杀）。而**四个数可以精确相加**：

    E = (Σwin_sum − Σloss_sum) / Σresolved

所以按市场分别回放、把 ``wins / resolved / win_sum / loss_sum`` 相加，
与一次性全市场回放**逐位相同**，不需要保留任何样本明细。每跑完一个市场就释放面板。

落库的两处（用户 2026-12-06）
-----------------------------
* 合格 → ``screen_preset``（条件列表，``source='search'``）+ ``screen_explore_log``（``kept=1``）
* 不合格 → 只进 ``screen_explore_log``（``kept=0`` 并写明是哪条门槛没过）

``--reset`` 会先导出备份再删光旧条件与搜索历史，删之前一个字节都不动。

用法::

    python scripts/tier_seed_search.py --reset --markets sh --tiers 大盘 --limit 6   # 试跑
    python scripts/tier_seed_search.py --reset --out data/tier_seed/run.jsonl         # 全跑
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

APP = "/opt/PanWatch/app"
ROOT = Path(APP) if os.path.isdir(APP) else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATA = Path("/opt/PanWatch/data") if os.path.isdir("/opt/PanWatch/data") else ROOT / "data"

_ENV_FILE = "/opt/stock/.env"
if os.path.exists(_ENV_FILE):
    for _line in open(_ENV_FILE, encoding="utf-8"):
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from src.modules.market.api import fork_market  # noqa: E402
from src.modules.market.fork_infer.data import (  # noqa: E402
    load_calendar,
    load_dataset,
    load_universe,
)
from src.modules.market.fork_screen.floor import ANALYSIS_FLOOR_ISO  # noqa: E402
from src.modules.market.fork_screen import explore, preset_store, scoring, tiers  # noqa: E402
from src.modules.market.fork_screen import tier_battery as tb  # noqa: E402
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402

BACKUP_DIR = DATA / "backups" / "tiers"


def _store() -> preset_store.MysqlPresetStore:
    st = preset_store.MysqlPresetStore(preset_store.db_config())
    st.ensure_schema()
    return st


def _fallback(value):
    """备份里常见 MySQL 的 Decimal / date / bytes —— 转成 JSON 能表达的类型。"""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _dump(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=_fallback),
                    encoding="utf-8")


def _jsonable(rows) -> list:
    out = []
    for row in rows:
        if isinstance(row, dict):
            out.append({k: (str(v) if isinstance(v, (date, datetime)) else
                            (v.decode() if isinstance(v, bytes) else v))
                        for k, v in row.items()})
        else:
            out.append([str(v) if isinstance(v, (date, datetime)) else v for v in row])
    return out


def reset_all(store) -> dict:
    """导出备份 → 删光条件与搜索历史。返回删除计数。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    rows = []
    for item in (store.list_all() if hasattr(store, "list_all") else []):
        req = item.get("request")
        if isinstance(req, (bytes, str)):
            try:
                req = json.loads(req)
            except (TypeError, ValueError):
                req = None
        rows.append({"name": item.get("name"), "request": req,
                     "note": item.get("note"), "score": item.get("score")})
    _dump(BACKUP_DIR / f"presets_predel_{stamp}.json", rows)

    # 每次操作单独开连接：``with conn`` 退出时会关连接，
    # 复用同一个对象会在第二次拿到「Already closed」。
    with explore._connect() as conn, conn.cursor() as cur:  # noqa: SLF001
        cur.execute(f"select * from {explore.LOG_TABLE} order by id")
        logs = list(cur.fetchall() or [])
        cur.execute(f"select * from {explore.SESSION_TABLE} order by id")
        sessions = list(cur.fetchall() or [])
    _dump(BACKUP_DIR / f"explore_history_{stamp}.json",
          {"log": _jsonable(logs), "session": _jsonable(sessions)})

    del_log = del_sess = 0
    with explore._connect() as conn, conn.cursor() as cur:  # noqa: SLF001
        cur.execute(f"delete from {explore.LOG_TABLE}")
        del_log = cur.rowcount
        cur.execute(f"delete from {explore.SESSION_TABLE}")
        del_sess = cur.rowcount
    with explore._connect() as conn, conn.cursor() as cur:  # noqa: SLF001
        cur.execute("delete from screen_preset")
        del_preset = cur.rowcount
    return {"presets": del_preset, "log": del_log, "session": del_sess, "stamp": stamp}


def new_session(start: str, end: str) -> int:
    """建一条会话行，用来挂历史记录。

    不走 ``explore.start()``：那会插一条 ``running`` 并拉起 worker —— 这个脚本
    自己就是 worker，再拉一个会两个进程抢同一份内存。
    """
    explore.ensure_schema()
    now = datetime.now().replace(microsecond=0)
    with explore._connect() as conn, conn.cursor() as cur:  # noqa: SLF001
        cur.execute(
            f"insert into {explore.SESSION_TABLE} (status, base_name, tier, start_date,"
            " end_date, searched, kept, started_at, updated_at, message)"
            " values ('running', %s, NULL, %s, %s, 0, 0, %s, %s, %s)",
            ("分档生成", start, end, now, now, "按市值档从零生成候选"),
        )
        return int(cur.lastrowid)


def close_session(session_id: int, searched: int, kept: int) -> None:
    now = datetime.now().replace(microsecond=0)
    with explore._connect() as conn, conn.cursor() as cur:  # noqa: SLF001
        cur.execute(
            f"update {explore.SESSION_TABLE} set status='stopped', searched=%s, kept=%s,"
            " updated_at=%s, message=%s where id=%s",
            (searched, kept, now, "按市值档从零生成完成", session_id),
        )


def _acc() -> dict:
    return {"wins": 0, "resolved": 0, "win_sum": 0.0, "loss_sum": 0.0, "signals": 0}


def _pool(acc: dict) -> dict:
    """由累加器出 p / W / L / E / 分数。E = (Σ盈利 − Σ亏损) / n，与逐笔同值。"""
    resolved = acc["resolved"]
    if not resolved:
        return {"win_rate": None, "avg_win": None, "avg_loss": None,
                "expectancy": None, "score": None, "resolved": 0, "signals": 0}
    wins = acc["wins"]
    losses = resolved - wins
    win_rate = wins / resolved
    avg_win = acc["win_sum"] / wins if wins else None
    avg_loss = acc["loss_sum"] / losses if losses else None
    expct = (acc["win_sum"] - acc["loss_sum"]) / resolved
    return {
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "expectancy": expct,
        # 与 scoring._stats 同一个量纲（SCALE = 千分制），别自己再乘一个 10
        "score": round(expct * scoring.SCALE, 1),
        "resolved": resolved,
        "wins": wins,
        "signals": acc["signals"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="先导出备份再删光旧条件与搜索历史")
    ap.add_argument("--start", default=ANALYSIS_FLOOR_ISO)
    ap.add_argument("--every", type=int, default=2, help="每 N 个交易日取 1 天")
    ap.add_argument("--tiers", default=",".join(tiers.TIER_LABELS))
    ap.add_argument("--markets", default=",".join(tb.MARKETS))
    ap.add_argument("--limit", type=int, default=0, help=">0 时只取前 N 条候选（试跑）")
    ap.add_argument("--skip-pairs", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--dry-run", action="store_true", help="只算不落库、不删")
    args = ap.parse_args()

    labels = [t.strip() for t in args.tiers.split(",") if t.strip()]
    markets = [m.strip() for m in args.markets.split(",") if m.strip()]
    out_path = Path(args.out) if args.out else DATA / "tier_seed" / "run.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    store = _store()
    if args.reset and not args.dry_run:
        stats = reset_all(store)
        print(f"[reset] 删条件 {stats['presets']} 条、历史 {stats['log']} 行、"
              f"会话 {stats['session']} 条；备份时间戳 {stats['stamp']}", flush=True)

    started = time.time()

    # ---------------- 候选清单：两轮一起定，分市场复用 ----------------
    round1: list[tuple[str, dict]] = []
    for label in labels:
        for cand in tb.battery(label):
            round1.append((label, cand))
    if args.limit:
        round1 = round1[: args.limit]

    accs: dict[str, dict] = {}
    rules: dict[str, dict] = {}
    metas: dict[str, dict] = {}

    def key_of(label: str, cand: dict) -> str:
        return tb.condition_name(label, cand["key"])

    for label, cand in round1:
        name = key_of(label, cand)
        accs[name] = _acc()
        rules[name] = cand["rule"]
        metas[name] = {"tier": label, "key": cand["key"], "round": 1}

    # 组合轮要等第一轮结果，先按市场跑完第一轮再定 —— 见下面 two_pass
    def evaluate(names: list[str], days: list[int], dataset) -> None:
        """把一批条件在本市场面板上评估一次，结果累加进 accs。"""
        reqs = [ScreenRequest(trading_days=tb.TRADING_DAYS, markets=list(tb.MARKETS),
                              include_st=tb.INCLUDE_ST, rule=rules[name])
                for name in names]  # type: ignore[arg-type]
        t0 = time.time()
        results = scoring.score_batch(reqs, dataset, days)
        print(f"    [batch] {len(names)} 条 {time.time() - t0:.0f}s", flush=True)
        for name, result in zip(names, results):
            acc = accs[name]
            acc["wins"] += int(result.get("wins") or 0)
            acc["resolved"] += int(result.get("resolved") or 0)
            acc["signals"] += int(result.get("signals") or 0)
            # 平均盈利 / 亏损从 result 反推总和：score_batch 只回比率
            resolved = int(result.get("resolved") or 0)
            wins = int(result.get("wins") or 0)
            losses = resolved - wins
            if result.get("avg_win") is not None:
                acc["win_sum"] += float(result["avg_win"]) * wins
            if result.get("avg_loss") is not None:
                acc["loss_sum"] += float(result["avg_loss"]) * losses

    # ---------------- 逐市场：第一轮 ----------------
    for market in markets:
        conn = fork_market._connect()  # noqa: SLF001 - 与 tier_search 同一套取数
        try:
            calendar = load_calendar(conn, date.fromisoformat(args.start), date.today())
            universe = load_universe(conn, [market], tb.INCLUDE_ST)
            print(f"[load] {market}: {len(universe)} 只 × {len(calendar)} 天", flush=True)
            dataset = load_dataset(conn, universe, calendar)
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        usable = scoring.usable_days(dataset)
        step = scoring.sampling_every(len(usable), args.every)
        days = usable[::step]
        print(f"[load] {market} 面板就绪，可用 {len(usable)} 天，每 {step} 取 1 天 → "
              f"评估 {len(days)} 天，累计 {time.time() - started:.0f}s", flush=True)
        evaluate([key_of(label, cand) for label, cand in round1], days, dataset)
        del dataset
        gc.collect()

    # ---------------- 第一轮中检 + 组合轮 ----------------
    records: list[dict] = []
    for name, acc in accs.items():
        result = _pool(acc)
        ok, reason = tb.gate(result)
        records.append({**metas[name], "name": name, "rule": rules[name],
                        "result": result, "kept": ok, "reason": reason})
        print(f"  {name:<30} p={_pct(result.get('win_rate'))} n={result.get('resolved')} "
              f"E={_pct(result.get('expectancy'))} S={_fmt(result.get('score'))} "
              f"{'合格' if ok else '× ' + (reason or '')}", flush=True)

    if not args.skip_pairs:
        pair_cands: list[tuple[str, dict]] = []
        for label in labels:
            singles = [rec for rec in records
                       if rec["tier"] == label and rec["key"] != "cap_only"
                       and (rec["result"].get("resolved") or 0) >= 100]
            singles.sort(key=lambda rec: rec["result"].get("score") or -1e9, reverse=True)
            keys = [rec["key"] for rec in singles[:4]]
            if len(keys) < 2:
                continue
            for cand in tb.pair_battery(label, keys):
                pair_cands.append((label, cand))
        if pair_cands:
            for label, cand in pair_cands:
                name = key_of(label, cand)
                accs[name] = _acc()
                rules[name] = cand["rule"]
                metas[name] = {"tier": label, "key": cand["key"], "round": 2}
            for market in markets:
                conn = fork_market._connect()  # noqa: SLF001
                try:
                    calendar = load_calendar(conn, date.fromisoformat(args.start), date.today())
                    universe = load_universe(conn, [market], tb.INCLUDE_ST)
                    dataset = load_dataset(conn, universe, calendar)
                finally:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                usable = scoring.usable_days(dataset)
                step = scoring.sampling_every(len(usable), args.every)
                days = usable[::step]
                print(f"[round2] {market}: {len(universe)} 只，评估 {len(days)} 天", flush=True)
                evaluate([key_of(label, cand) for label, cand in pair_cands], days, dataset)
                del dataset
                gc.collect()
            for label, cand in pair_cands:
                name = key_of(label, cand)
                result = _pool(accs[name])
                ok, reason = tb.gate(result)
                records.append({**metas[name], "name": name, "rule": rules[name],
                                "result": result, "kept": ok, "reason": reason})
                print(f"  {name:<30} p={_pct(result.get('win_rate'))} n={result.get('resolved')} "
                      f"E={_pct(result.get('expectancy'))} S={_fmt(result.get('score'))} "
                      f"{'合格' if ok else '× ' + (reason or '')}", flush=True)

    # ---------------- 落库 ----------------
    kept = [rec for rec in records if rec["kept"]]
    if not args.dry_run:
        session_id = new_session(args.start, str(date.today()))
        for rec in records:
            explore.log_result(session_id=session_id, name=rec["name"], parent=None,
                               op=f"分档生成 {rec['tier']} · {rec['key']}",
                               rule=rec["rule"], result=rec["result"],
                               kept=rec["kept"], reason=rec["reason"])
        for rec in kept:
            store.save(rec["name"], rec["rule"], overwrite=True,
                       note=f"{rec['tier']}档 · {rec['key']}（按档位从零生成）",
                       score=float(rec["result"]["score"]), source="search")
        close_session(session_id, len(records), len(kept))
    with out_path.open("a", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps({"tier": rec["tier"], "round": rec["round"],
                                 "name": rec["name"], "kept": rec["kept"],
                                 "reason": rec["reason"], "result": rec["result"]},
                                ensure_ascii=False) + "\n")

    print(f"\n[done] 候选 {len(records)} 条、合格 {len(kept)} 条、"
          f"总耗时 {time.time() - started:.0f}s", flush=True)
    for label in labels:
        mine = [rec for rec in kept if rec["tier"] == label]
        print(f"  {label}: 合格 {len(mine)} 条 {[rec['name'] for rec in mine][:6]}", flush=True)
    return 0


def _pct(value) -> str:
    return "—" if value is None else f"{float(value) * 100:.1f}%"


def _fmt(value) -> str:
    return "—" if value is None else f"{float(value):.1f}"


if __name__ == "__main__":
    raise SystemExit(main())
