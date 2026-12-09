#!/usr/bin/env python3
"""每日「变异 + 重打分」：在现有条件上改一改，只留下分数更高、且三条门槛都过的。

用户 2026-11-30 定的规则
------------------------
1. 变异范围**两种都要**：动阈值（把某个数值参数往上/下走一步）、换因子
   （补一个条件 / 换掉一个条件）。
2. 只有同时满足 ``p ≥ 60%``、``n ≥ 300``、``E > 0`` 的新条件才存 —— 三条缺一不可。
3. 新条件还必须**比父条件分数高**才有存在价值，否则天天生成一堆同分垃圾。
4. 库里不满足三条门槛的旧条件，删之前先导出 JSON（``--no-prune`` 可关）。

口径唯一来源是 ``fork_screen/scoring.py``：这里不复制任何公式，只负责
「生成候选 → 调打分 → 决定存不存」。

跑法（云端，前台会超时，用 nohup）::

    nohup nice -n 19 /opt/PanWatch/venv/bin/python scripts/mutate_presets.py \
        --limit 12 --write > /opt/PanWatch/data/preset_mutate.log 2>&1 &

一条条件的全历史打分约 6 分钟，所以「每天 12 个候选」≈ 75 分钟，19:10 起跑、20:30 前收工。
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import random
import sys
import time
from pathlib import Path

APP = "/opt/PanWatch/app"
if os.path.isdir(APP):
    sys.path.insert(0, APP)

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
from src.modules.market.fork_screen import presets as preset_api  # noqa: E402
from src.modules.market.fork_screen import scoring  # noqa: E402
from src.modules.market.fork_screen.evaluator import validate_rule  # noqa: E402
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402

# 变异算子只有一份实现：``fork_screen/mutate.py``。这里 import 过来，不再复制 ——
# 两处各写一份的话，「变异范围」会在某次改动后悄悄分叉，而本脚本是无人值守跑的，
# 分叉了没人会发现。
from src.modules.market.fork_screen.mutate import (  # noqa: E402
    FACTOR_TEMPLATES,
    OPERATORS,
    mutate_add,
    mutate_jitter,
    mutate_swap,
    name_for as _name_for_impl,
)
from src.modules.market.fork_screen.mutate import leaves as _leaves  # noqa: E402


def _name_for(parent: str, taken: set[str], tag: int) -> str:
    return _name_for_impl(parent, taken, tag)


def _backup(rows: list[dict], tag: str) -> Path:
    folder = Path("/opt/PanWatch/data/backups/presets")
    folder.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    path = folder / f"{tag}-{stamp}.json"
    path.write_text(json.dumps(
        {"exported_at": dt.datetime.now().isoformat(timespec="seconds"),
         "rows": len(rows), "items": rows},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=12, help="这轮最多试几个变体")
    ap.add_argument("--write", action="store_true", help="把合格的变体存进库")
    ap.add_argument("--prune", dest="prune", action="store_true", default=True,
                    help="删掉不满足三条门槛的旧条件（默认开，删前导出）")
    ap.add_argument("--no-prune", dest="prune", action="store_false")
    ap.add_argument("--seed", type=int, default=0, help="随机种子（0=按日期变）")
    args = ap.parse_args()

    rng = random.Random(args.seed or int(dt.date.today().strftime("%Y%m%d")))

    rows = preset_api.list_all()
    if not rows:
        print("库里没有条件，先跑 score_presets.py 或手工建一条", flush=True)
        return 2
    parents = [row for row in rows if row.get("score") is not None]
    if not parents:
        print("没有已评分的条件，先跑一次 score_presets.py --all --write", flush=True)
        return 2

    # 先把不合格的旧条件清掉（删前导出）。这一步放在前面：搜索空间越窄，预算越值钱。
    # 只删「已经评过分且不合格」的：没评过分的（刚建的条件、打分中途失败）不动 ——
    # 把「没有证据」当成「证据不利」删掉，等于一次打分失败就清空条件库。
    if args.prune:
        scored = [row for row in rows if row.get("score") is not None]
        # 按「相对本档基准」判定（2026-12-09）：删除只看 drop 这一态。
        # 不能用 keepable（绝对 p≥60%）—— 库里条件是按相对口径入库的，用绝对线判会整批删光。
        verdicts = [(row, *preset_api.tiered_verdict(row)) for row in scored]
        bad = [row for row, verdict, _tier, _rel in verdicts if verdict == "drop"]
        held = sum(1 for _row, verdict, _t, _r in verdicts if verdict == "hold")
        unknown = sum(1 for _row, verdict, _t, _r in verdicts if verdict == "unknown")
        admitted = sum(1 for _row, verdict, _t, _r in verdicts if verdict == "admit")
        print(f"判定：合格 {admitted} / 迟滞带 {held} / 该删 {len(bad)} / 判不出 {unknown}"
              f"（删除线 E≤{preset_api.DROP_EXPECTANCY:g}% 且 相对本档基准 ≤{preset_api.DROP_REL_PP:+g}pp）",
              flush=True)
        skipped = [row for row in rows if row.get("score") is None]
        if skipped:
            print(f"跳过 {len(skipped)} 条未评分的（没证据不等于不合格）", flush=True)
        if bad:
            path = _backup(bad, "presets_pruned")
            print(f"不合格 {len(bad)} 条，已导出 {path}", flush=True)
            for row in bad:
                try:
                    preset_api.delete(str(row["name"]))
                    print(f"  删 {row['name']}（p={row.get('prob')} n={row.get('signals')} E={row.get('expectancy')}）", flush=True)
                except Exception as exc:
                    print(f"  删失败 {row['name']}：{exc}", flush=True)

    # 载入一次面板，所有变体共用
    conn = fork_market._connect()
    try:
        cur = conn.cursor()
        cur.execute("select max(trade_date) as d from stock_daily")
        end = cur.fetchone()["d"]
        start = dt.date(2021, 1, 4)
        markets = sorted({m for row in parents for m in row["request"].get("markets", [])})
        universe = load_universe(conn, markets, True)
        calendar = load_calendar(conn, start, end)
        t0 = time.time()
        dataset = load_dataset(conn, universe, calendar)
        print(f"面板 {len(universe)} 只 × {len(calendar)} 天 载入 {time.time() - t0:.1f}s", flush=True)
    finally:
        conn.close()

    days = scoring.usable_days(dataset)
    print(f"评分日 {len(days)}", flush=True)

    taken = {str(row["name"]) for row in rows}
    created: list[dict] = []
    tried = 0
    for round_index in range(args.limit):
        parent = parents[round_index % len(parents)]
        req_payload = parent["request"]
        if isinstance(req_payload, str):
            req_payload = json.loads(req_payload)
        base_request = ScreenRequest.model_validate(req_payload)
        operator = OPERATORS[round_index % len(OPERATORS)]
        rule = copy.deepcopy(base_request.model_dump(mode="json")["rule"])
        mutated, note = operator(rule, rng)
        if mutated is None:
            print(f"- 跳过（{operator.__name__} 无法应用）", flush=True)
            continue
        try:
            ScreenRequest.model_validate({**base_request.model_dump(mode="json"), "rule": mutated})
            issues = validate_rule(ScreenRequest.model_validate(
                {**base_request.model_dump(mode="json"), "rule": mutated}))
            if issues:
                print(f"- 跳过（规则不合法：{issues[0].describe()}）", flush=True)
                continue
        except Exception as exc:
            print(f"- 跳过（校验失败：{exc}）", flush=True)
            continue

        variant_request = ScreenRequest.model_validate(
            {**base_request.model_dump(mode="json"), "rule": mutated})
        started = time.perf_counter()
        result = scoring.score_request(variant_request, dataset, None, days, None)
        score = result.get("score")
        took = time.perf_counter() - started
        tried += 1
        prob = result.get("win_rate")
        expect = result.get("expectancy")
        print(f"· {parent['name']} {note} → 分数 {score} 胜率 "
              f"{'—' if prob is None else f'{prob * 100:.1f}%'} 期望 "
              f"{'—' if expect is None else f'{expect * 100:.2f}%'} "
              f"n={result.get('signals')}（{took:.0f}s）", flush=True)

        candidate = {
            "prob": None if prob is None else round(prob * 100, 1),
            "signals": result.get("signals"),
            "expectancy": None if expect is None else round(expect * 100, 3),
        }
        parent_score = float(parent.get("score") or 0.0)
        verdict, _tier, rel = preset_api.tiered_verdict(
            candidate, variant_request.model_dump(mode="json"))
        if score is None or verdict != "admit":
            where = "" if rel is None else f"、相对本档基准 {rel:+.1f}pp"
            print(f"  未达入库线（{verdict}{where}），丢弃", flush=True)
            continue
        if score <= parent_score:
            print(f"  分数 {score} 没超过父条件 {parent_score}，丢弃", flush=True)
            continue

        name = _name_for(str(parent["name"]), taken, round_index + 1)
        if not args.write:
            print(f"  → 合格（可存为 {name}，本次 --write 未开）", flush=True)
            continue
        try:
            preset_api.save(
                name, variant_request.model_dump(mode="json"), overwrite=False,
                note=f"变异自 {parent['name']}：{note}",
                source=preset_api.preset_store.SOURCE_SEARCH,
            )
            preset_api.set_score(
                name, score, candidate["prob"],
                avg_win=None if result.get("avg_win") is None else round(result["avg_win"] * 100, 3),
                avg_loss=None if result.get("avg_loss") is None else round(result["avg_loss"] * 100, 3),
                expectancy=candidate["expectancy"],
                signals=candidate["signals"],
            )
            taken.add(name)
            created.append({"name": name, "parent": parent["name"], "note": note,
                            "score": score, **candidate})
            print(f"  ✔ 已存为新条件 {name}（分数 {score}）", flush=True)
        except Exception as exc:
            print(f"  存库失败：{exc}", flush=True)

    print(f"—— 本轮试了 {tried} 个变体，新增 {len(created)} 条 ——", flush=True)
    for item in created:
        print(f"{item['name']}\t{item['score']}\t来自 {item['parent']}（{item['note']}）", flush=True)
    if created:
        path = _backup(created, "presets_mutated")
        print(f"新增条件已导出 {path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
