#!/usr/bin/env python3
"""给「回避股票」的候选失败条件打分，并把过门槛的写进 ``stock_avoid_condition``。

口径与条件库完全一致（``fork_screen.scoring``）：d1 开盘入场、持有到 d0+20 收盘、
不扣成本；面板与股票推荐 / 历史曲线对照相同（最近 3 年、最多 600 个抽样交易日）。
股票池与候选条件声明一致（四个市场、含 ST —— 回避清单要连 ST 一起提醒）。

门槛（``fork_avoid.conditions``）：失败概率 ≥ 60%（胜率 ≤ 40%）、样本 ≥ 300、期望 < 0。
只有同时满足的三条才会写进库；写库是**整表替换**（先删后插、同一事务），所以库里
的条件就是最近一次打分的结论。

    /opt/PanWatch/venv/bin/python scripts/score_avoid_conditions.py            # 只算不写
    /opt/PanWatch/venv/bin/python scripts/score_avoid_conditions.py --write    # 算完写库

面板载入约 1 分钟，15 条条件共用一次序列构建（``score_batch``），约几分钟。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import time
from pathlib import Path

APP = "/opt/PanWatch/app"
if os.path.isdir(APP) and APP not in sys.path:
    sys.path.insert(0, APP)

for _env_file in ("/opt/stock/.env", "/opt/PanWatch/.env"):
    if os.path.exists(_env_file):
        for _line in open(_env_file, encoding="utf-8"):
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _key, _value = _line.split("=", 1)
                os.environ.setdefault(_key.strip(), _value.strip().strip('"').strip("'"))


def _say(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default="", help="面板截止日（默认最近交易日）")
    parser.add_argument("--window", type=int, default=30, help="链脚本统一传的窗口参数（本脚本不用）")
    parser.add_argument("--write", action="store_true", help="过门槛的条件写进 stock_avoid_condition")
    parser.add_argument("--allow-empty", action="store_true", help="过门槛 0 条时也写库（会清空目录，慎用）")
    parser.add_argument("--out", default="", help="把逐条结果同时写一份 JSON（绝对路径）")
    args = parser.parse_args()

    from src.modules.market.fork_avoid import conditions as catalog
    from src.modules.market.fork_avoid.store import AvoidStore
    from src.modules.market.fork_pick import service as pick_service
    from src.modules.market.fork_screen import scoring
    from src.modules.market.fork_screen.evaluator import validate_rule
    from src.modules.market.fork_screen.models import ScreenRequest

    day = (
        _dt.date.fromisoformat(args.date)
        if args.date
        else pick_service.resolve_pick_date(None)
    )
    candidates = catalog.candidate_requests()
    _say(f"面板截止日 {day}，候选失败条件 {len(candidates)} 条")

    requests: list[ScreenRequest] = []
    valid: list[dict] = []
    for item in candidates:
        try:
            request = ScreenRequest.model_validate(item["request"])
        except Exception as exc:  # noqa: BLE001
            _say(f"✗ {item['label']} 结构不合法：{exc}")
            continue
        issues = validate_rule(request)
        if issues:
            _say(f"✗ {item['label']} 校验不过：{issues}")
            continue
        requests.append(request)
        valid.append(item)
    if not requests:
        _say("没有合法的候选条件")
        return 1

    dataset, days = pick_service._load_panel(day, catalog.MARKETS, catalog.INCLUDE_ST)
    _say(f"面板就绪：{len(dataset.stocks)} 只 × {len(dataset.calendar)} 天，评分日 {len(days)}")

    results = scoring.score_batch(requests, dataset, list(days))

    rows: list[dict] = []
    for item, result in zip(valid, results):
        # scoring 的 win_rate / expectancy 是**小数**（0.4526 = 45.26%），落库和页面
        # 都用百分数（与 stock_pick_daily.pred_percentile 同口径），这里乘 100。
        win = result.get("win_rate")
        prob = None if win is None else round(float(win) * 100, 1)
        raw_expect = result.get("expectancy")
        expect = None if raw_expect is None else round(float(raw_expect) * 100, 3)
        signals = result.get("signals")
        score = result.get("score")
        fail_rate = None if prob is None else round(100.0 - float(prob), 1)
        passed = (
            prob is not None
            and expect is not None
            and signals is not None
            and fail_rate >= catalog.MIN_FAIL_RATE
            and int(signals) >= catalog.MIN_SIGNALS
            and float(expect) < catalog.MAX_EXPECTANCY
        )
        row = {
            "key": item["key"],
            "label": item["label"],
            "description": item["description"],
            "request": item["request"],
            "prob": prob,
            "failure_rate": fail_rate,
            "expectancy": expect,
            "score": None if score is None else round(float(score), 1),
            "signals": None if signals is None else int(signals),
            "passed": passed,
        }
        rows.append(row)
        mark = "✓" if passed else "✗"
        _say(
            f"{mark} {item['label']:<16} 失败率 {row['failure_rate']}%  胜率 {row['prob']}%  "
            f"期望 {row['expectancy']}%  分数 {row['score']}  样本 {row['signals']}"
        )

    passing = [row for row in rows if row["passed"]]
    _say(f"过门槛 {len(passing)} / {len(rows)} 条（失败概率 ≥ {catalog.MIN_FAIL_RATE}%、样本 ≥ {catalog.MIN_SIGNALS}、期望 < 0）")

    if args.out:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        _say(f"逐条结果写入 {args.out}")

    if args.write:
        if not passing and not args.allow_empty:
            # 过门槛 0 条时拒绝写库：replace_conditions 是整表替换，写进去就是把目录清空，
            # 当天的回避股票会直接报「失败条件目录为空」。宁可留着上一次的目录。
            _say("过门槛 0 条，拒绝写库（目录保持上一次结果；确要清空加 --allow-empty）")
            return 1
        store = AvoidStore()
        store.ensure_schema()
        written = store.replace_conditions(passing)
        _say(f"已写库 stock_avoid_condition：{written} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
