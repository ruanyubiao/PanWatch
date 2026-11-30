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

#: 可以「补进来」的因子白名单：只放参数简单、语义清楚、历史可用的条件。
#: 参数默认值是保守的中间档，打分决定它值不值得留。
FACTOR_TEMPLATES: list[tuple[str, dict]] = [
    ("change_pct", {"n": 1, "min": 1.0, "max": 9.9}),
    ("vol_ratio_single", {"n": 1, "min": 1.2, "max": 10.0, "window": 5}),
    ("turnover_single", {"n": 1, "min": 1.0, "max": 5.0}),
    ("amount_single", {"n": 1, "min": 0.0, "max": 3.0}),
    ("market_cap", {"n": 2, "op": "lte", "value": 50.0}),
    ("more_bullish_candles", {"m": 5, "n": 2}),
    ("consecutive_rising", {"days": 2, "start": 1}),
]

#: 参数步长：百分数 0.5、天/周期 1、市值 5 亿（0.5 亿的差别几乎等价，白烧预算）
_STEP = {
    "min": 0.5, "max": 0.5, "value": 5.0, "days": 1.0, "start": 1.0,
    "n": 1.0, "m": 1.0, "window": 1.0,
}
_INT_KEYS = {"days", "start", "n", "m", "window"}
_SKIP_KEYS = {"op", "mode"}


def _leaves(node: dict) -> list[dict]:
    if node.get("type") == "condition":
        return [node]
    out: list[dict] = []
    for child in node.get("children") or []:
        out.extend(_leaves(child))
    return out


def _root_children(rule: dict) -> list[dict] | None:
    """根节点的 children 列表（只有 AND 组才能安全追加条件）。"""
    if rule.get("type") == "group" and rule.get("operator", "AND") == "AND":
        return rule.setdefault("children", [])
    return None


def mutate_jitter(rule: dict, rng: random.Random) -> tuple[dict | None, str]:
    """动阈值：随机挑一个数值参数，往上或往下走一步。"""
    targets: list[tuple[dict, str]] = []
    for leaf in _leaves(rule):
        for key, value in (leaf.get("params") or {}).items():
            if key in _SKIP_KEYS:
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                targets.append((leaf, key))
    if not targets:
        return None, ""
    leaf, key = rng.choice(targets)
    params = leaf.setdefault("params", {})
    current = float(params[key])
    step = _STEP.get(key, 1.0)
    sign = 1.0 if rng.random() < 0.5 else -1.0
    value = current + sign * step
    if key in _INT_KEYS:
        value = max(1.0, round(value))
        if float(value) == current:
            value = current + step
        params[key] = int(value)
    else:
        value = round(max(0.0, value), 2)
        if value == current:
            value = round(current + step, 2)
        params[key] = value
    return rule, f"阈值 {leaf.get('name')}.{key}: {current:g} → {params[key]:g}"


def mutate_add(rule: dict, rng: random.Random) -> tuple[dict | None, str]:
    """换因子之一：补一个当前没有的条件。"""
    children = _root_children(rule)
    if children is None:
        return None, ""
    used = {leaf.get("name") for leaf in _leaves(rule)}
    choices = [(name, params) for name, params in FACTOR_TEMPLATES if name not in used]
    if not choices:
        return None, ""
    name, params = rng.choice(choices)
    children.append({"id": None, "type": "condition", "name": name,
                     "params": dict(params)})
    return rule, f"加条件 {name}"


def mutate_swap(rule: dict, rng: random.Random) -> tuple[dict | None, str]:
    """换因子之二：把某个条件整条换掉（去掉它、换成候选池里另一个）。

    「换因子」和「动阈值」的区别就在这：一个是换判据本身，一个是改判据的门槛。
    根节点第一个条件不换 —— 那是这条条件的立身之本，换掉等于换了另一条条件。
    """
    children = _root_children(rule)
    if children is None or len(children) < 2:
        return None, ""
    index = rng.randrange(1, len(children))
    removed = children[index]
    if removed.get("type") != "condition":
        return None, ""
    used = {leaf.get("name") for leaf in _leaves(rule)}
    choices = [(name, params) for name, params in FACTOR_TEMPLATES
               if name not in used and name != removed.get("name")]
    if not choices:
        return None, ""
    name, params = rng.choice(choices)
    children[index] = {"id": None, "type": "condition", "name": name,
                       "params": dict(params)}
    return rule, f"换因子 {removed.get('name')} → {name}"


OPERATORS = (mutate_jitter, mutate_add, mutate_swap)


def _name_for(parent: str, taken: set[str], tag: int) -> str:
    """新条件名：父名 + 版本号，不带分数（名字与分数已解耦）。"""
    base = parent[:24]
    candidate = f"{base}-v{tag}"
    while candidate in taken:
        tag += 1
        candidate = f"{base}-v{tag}"
    return candidate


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
        bad = [row for row in scored if not preset_api.keepable(row)]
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
        if score is None or not preset_api.keepable(candidate):
            print("  不合格（三条门槛），丢弃", flush=True)
            continue
        if score <= parent_score:
            print(f"  分数 {score} 没超过父条件 {parent_score}，丢弃", flush=True)
            continue

        name = _name_for(str(parent["name"]), taken, round_index + 1)
        if not args.write:
            print(f"  → 合格（可存为 {name}，本次 --write 未开）", flush=True)
            continue
        try:
            preset_api.save(name, variant_request.model_dump(mode="json"), overwrite=False,
                            note=f"变异自 {parent['name']}：{note}")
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
