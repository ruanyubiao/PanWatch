#!/usr/bin/env python
"""把已保存条件按市值分档重跑：小盘 / 中盘 / 大盘 / 超大盘（用户 2026-12-06）。

每条已有条件 → 加一条市值约束 → 得到四条派生条件 → 打分 → 合格的存两处
（条件列表 ``screen_preset`` + 搜索历史 ``screen_explore_log``），不合格只留在
历史里（``kept=0`` 并写明原因），便于回看「搜过什么」。

为什么不用「每条条件乘 4 次回放」：见 ``fork_screen/tiers.py`` 的模块 docstring
—— 加市值约束只改变哪些信号算数，所以按信号日分流与真回放逐位等价，
**一次回放出四档**。``--verify`` 会抽一条做逐位对照，不靠注释自证。

用法::

    python scripts/tier_search.py --start 2021-01-04 --limit 1 --verify
    python scripts/tier_search.py --start 2021-01-04 --every 1 --out data/tier_search/run.jsonl

断点：每跑完一条就往 ``--out`` 追加一行 JSON；重跑时同名的行会被跳过
（``--fresh`` 忽略已有结果）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date
from pathlib import Path

# 线上布局是 /opt/PanWatch/{app,scripts,data}：代码在 app/、脚本在 scripts/。
# 早先这里写成「脚本的父目录」，结果 import 到 /opt/PanWatch/src 直接 ImportError
# —— 和 preset_daily.sh 那个「写死 scripts 目录」的坑是同一类，app 优先。
APP = "/opt/PanWatch/app"
ROOT = Path(APP) if os.path.isdir(APP) else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATA = Path("/opt/PanWatch/data") if os.path.isdir("/opt/PanWatch/data") else ROOT / "data"

# 手工跑时自己读一遍凭据（线上由 systemd 注入；不覆盖已有值）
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
from src.modules.market.fork_screen import explore, mutate, preset_store, scoring, tiers  # noqa: E402
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402

#: 分档派生条件的名字后缀，用来在「条件列表」里一眼认出它们是派生出来的
TIER_MARK = "市值分档"


def _store() -> preset_store.MysqlPresetStore:
    st = preset_store.MysqlPresetStore(preset_store.db_config())
    st.ensure_schema()
    return st


def _payload(record: dict) -> dict:
    req = record["request"]
    if isinstance(req, bytes):
        req = req.decode()
    if isinstance(req, str):
        req = json.loads(req)
    return req


def _tiered(name: str) -> bool:
    return any(name.endswith(f"-{label}") for label in tiers.TIER_LABELS)


def _cap_leaves(rule: dict) -> list[dict]:
    """条件树里已有的「总市值」约束（用来判断这条条件还需不需要分档）。"""
    return [node for node in mutate.leaves(rule) if node.get("name") == "market_cap"]


def _tier_key(stock, pos):
    cap = getattr(stock, "mcap", None)
    if cap is None or pos >= len(cap):
        return None
    return tiers.tier_of(cap[pos])


def _open_session(base_name: str, start: str, end: str) -> int:
    """开一条会话行，让分档结果出现在「历史条件」里（不启 worker）。"""
    explore.ensure_schema()
    now = explore._now()
    with explore._connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"insert into {explore.SESSION_TABLE} (status, base_name, start_date, end_date,"
            " searched, kept, message, started_at, updated_at)"
            " values ('running', %s, %s, %s, 0, 0, %s, %s, %s)",
            (base_name, start, end, TIER_MARK, now, now),
        )
        return int(cur.lastrowid)


def _bump(session_id: int, *, searched: int, kept: int, current: str) -> None:
    with explore._connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"update {explore.SESSION_TABLE} set searched = %s, kept = %s,"
            " current_name = %s, updated_at = %s where id = %s",
            (searched, kept, current[:96], explore._now(), session_id),
        )


def _verify(payload: dict, dataset, days, by_tier: dict) -> int:
    """抽一条真回放，跟分流结果逐位比。不一致直接以非零码退出。"""
    bad = 0
    for label in tiers.TIER_LABELS:
        expect = by_tier.get(label)
        if not expect:
            continue
        req = ScreenRequest.model_validate(tiers.with_tier(payload["rule"], label)
                                          | {k: v for k, v in payload.items() if k != "rule"})
        real = scoring.score_request(req, dataset, None, days)
        for key in ("signals", "score", "win_rate", "expectancy"):
            if real.get(key) != expect.get(key):
                print(f"  ✗ {label} {key}: 分流 {expect.get(key)} ≠ 真回放 {real.get(key)}",
                      flush=True)
                bad += 1
        print(f"  ✓ {label} n={real['signals']} score={real['score']}", flush=True)
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=ANALYSIS_FLOOR_ISO)
    ap.add_argument("--end", default="")
    ap.add_argument("--every", type=int, default=1, help="每 N 个交易日取 1 天")
    ap.add_argument("--limit", type=int, default=0, help="最多跑几条（0=全部）")
    ap.add_argument("--only", default="", help="只跑这一条（名字）")
    ap.add_argument("--skip", default="", help="跳过这些名字（逗号分隔）：结构判定类条件一天要扫几百根日线")
    ap.add_argument("--out", default=str(Path("/opt/PanWatch/data") / "tier_search" / "run.jsonl") if os.path.isdir("/opt/PanWatch/data") else "data/tier_search/run.jsonl")
    ap.add_argument("--fresh", action="store_true", help="忽略已有结果重跑")
    ap.add_argument("--verify", action="store_true", help="每条都做分流 vs 真回放对照")
    ap.add_argument("--no-save", action="store_true", help="只算不落库")
    args = ap.parse_args()

    store = _store()
    rows = store.list_all()
    todo: list[dict] = []
    seen: set[str] = set()
    for rec in rows:
        name = rec["name"]
        if _tiered(name):
            continue
        if args.only and name != args.only:
            continue
        payload = _payload(rec)
        key = explore.canon(payload)
        if key in seen:      # 同一条规则存了多份，只算一次
            continue
        seen.add(key)
        todo.append({"name": name, "payload": payload})
    skip = {x.strip() for x in args.skip.split(",") if x.strip()}
    if skip:
        todo = [item for item in todo if item["name"] not in skip]
    if args.limit:
        todo = todo[: args.limit]
    if not todo:
        print("没有待分档的条件", flush=True)
        return 2
    print(f"待分档条件 {len(todo)} 条（库内共 {len(rows)} 条）", flush=True)

    conn = fork_market._connect()
    try:
        cur = conn.cursor()
        cur.execute("select max(trade_date) as d from stock_daily")
        end = date.fromisoformat(args.end) if args.end else cur.fetchone()["d"]
        start = date.fromisoformat(args.start)
        markets = sorted({m for item in todo for m in item["payload"].get("markets") or ["sh"]})
        universe = load_universe(conn, markets, True)
        calendar = load_calendar(conn, start, end)
        t0 = time.time()
        dataset = load_dataset(conn, universe, calendar)
        print(f"面板 {len(universe)} 只 × {len(calendar)} 交易日 载入 {time.time() - t0:.0f}s",
              flush=True)
    finally:
        conn.close()

    usable = scoring.usable_days(dataset)
    days = usable[:: max(1, args.every)]
    print(f"评分日 {len(days)}（可用 {len(usable)}，every={max(1, args.every)}）", flush=True)

    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    done: set[str] = set()
    if out.exists() and not args.fresh:
        for line in out.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line)["name"])
            except Exception:
                continue
    if done:
        print(f"断点：已有 {len(done)} 条结果，跳过", flush=True)

    session_id = 0 if args.no_save else _open_session("tier-split", start.isoformat(), end.isoformat())
    searched = kept = 0
    saved_total = 0
    t_start = time.time()
    with out.open("a", encoding="utf-8") as fh:
        for index, item in enumerate(todo, 1):
            name, payload = item["name"], item["payload"]
            if name in done:
                continue
            existing = _cap_leaves(payload.get("rule") or {})
            if existing:
                # 这条条件本身就写着「总市值 ≤ 40 亿」这类约束：再加档位时，
                # 小盘档和原条件等价（分数一样），中/大/超大盘结构性为空。
                # 跑一遍纯属浪费（一条 4 分钟），但要在历史里留一行说明，
                # 否则「为什么这条没有四个档」会变成谁也答不上的问题。
                note = "已含市值约束 " + "、".join(
                    f"{c['params'].get('op')} {c['params'].get('value')} 亿" for c in existing)
                print(f"[{index}/{len(todo)}] {name} 跳过：{note}", flush=True)
                fh.write(json.dumps({"name": name, "skipped": note}, ensure_ascii=False) + "\n")
                fh.flush()
                if session_id:
                    explore.log_result(
                        session_id=session_id, name=name, parent=None, op=TIER_MARK,
                        rule=payload.get("rule") or {}, result={"signals": 0},
                        kept=False, reason=f"{note}（其余档结构性为空，不再分档）",
                    )
                searched += 1
                if session_id:
                    _bump(session_id, searched=searched, kept=kept, current=name)
                continue

            t0 = time.time()
            req = ScreenRequest.model_validate(payload)
            try:
                result = scoring.score_request(req, dataset, None, days, tier_key=_tier_key)
            except Exception as exc:                      # noqa: BLE001
                print(f"[{index}/{len(todo)}] {name} 失败：{exc}", flush=True)
                continue
            by_tier = result.get("by_tier") or {}
            elapsed = time.time() - t0
            print(f"[{index}/{len(todo)}] {name} 基准 n={result['signals']} "
                  f"score={result['score']} {elapsed:.0f}s", flush=True)
            for label in tiers.TIER_LABELS:
                row = by_tier.get(label) or {}
                print(f"    {label}: n={row.get('signals')} p={row.get('win_rate')} "
                      f"W={row.get('avg_win')} L={row.get('avg_loss')} "
                      f"E={row.get('expectancy')} S={row.get('score')}", flush=True)

            fh.write(json.dumps({"name": name, "base": result, "tiers": by_tier},
                                ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

            if args.verify:
                bad = _verify(payload, dataset, days, by_tier)
                if bad:
                    print(f"!! 分流与真回放不一致 {bad} 处，停止", flush=True)
                    return 3

            searched += 1
            names = tiers.tier_names(name)
            for label, new_name in zip(tiers.TIER_LABELS, names):
                row = by_tier.get(label) or {}
                if not row.get("signals"):
                    if session_id:
                        explore.log_result(
                            session_id=session_id, name=new_name, parent=name,
                            op=f"{TIER_MARK}：{label}", rule=tiers.with_tier(payload["rule"], label),
                            result={"signals": 0, "win_rate": None, "avg_win": None,
                                    "avg_loss": None, "expectancy": None, "score": None},
                            kept=False, reason=f"{label}：0 个信号",
                        )
                    continue
                kept_flag = explore.keepable(row.get("win_rate"), row.get("signals"),
                                             row.get("expectancy"))
                reason = None if kept_flag else _why(row)
                if session_id:
                    explore.log_result(
                        session_id=session_id, name=new_name, parent=name,
                        op=f"{TIER_MARK}：{label}", rule=tiers.with_tier(payload["rule"], label),
                        result=row, kept=kept_flag, reason=reason,
                    )
                if kept_flag:
                    kept += 1
                    if not args.no_save:
                        _save(store, new_name, payload, row, label)
                        saved_total += 1
            if session_id:
                _bump(session_id, searched=searched, kept=kept, current=name)

    if session_id:
        explore.finish(session_id,
                       f"{TIER_MARK}完成：{searched} 条基础条件 → 合格 {kept} 条派生条件")
    print(f"完成：{searched} 条基础条件、合格 {kept} 条、写库 {saved_total} 条、"
          f"耗时 {(time.time() - t_start) / 60:.1f} 分钟", flush=True)
    return 0


def _why(row: dict) -> str:
    p = row.get("win_rate")
    n = row.get("signals") or 0
    e = row.get("expectancy")
    if p is None or p < explore.KEEP_P:
        return f"胜率 {None if p is None else round(p * 100, 1)}% < 60%"
    if n < explore.KEEP_N:
        return f"样本 {n} < {explore.KEEP_N}"
    if e is None or e <= 0:
        return f"期望 {None if e is None else round(e * 100, 2)}% ≤ 0"
    return "未过门槛"


def _save(store, name: str, payload: dict, row: dict, label: str) -> None:
    """写一条派生条件：规则 = 原规则 + 该档市值约束，分数用分流结果（不重算）。"""
    request = dict(payload)
    request["rule"] = tiers.with_tier(payload["rule"], label)
    request.pop("asof", None)
    store.save(
        name, request, overwrite=True,
        note=f"{TIER_MARK}：{label}（父条件 {name.rsplit('-', 1)[0]}）",
        score=row.get("score"), source=preset_store.SOURCE_SEARCH,
    )
    store.set_score(name, row.get("score"), prob=row.get("win_rate"))


if __name__ == "__main__":
    raise SystemExit(main())
