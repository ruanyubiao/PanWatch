#!/usr/bin/env python3
"""按新口径给已保存的选股条件打分（正式脚本，口径见 ``fork_screen/scoring.py``）。

一条命令把「条件库 → 一次面板载入 → 基准 → 逐条打分 → 写库」跑完：

    /opt/PanWatch/venv/bin/python scripts/score_presets.py --all            # 只算，不写库
    /opt/PanWatch/venv/bin/python scripts/score_presets.py --all --write    # 算完写 score 列
    ... --names p11030829,p11171525 --write
    ... --start 2021-01-04 --end 2026-11-28 --every 3                       # 抽样加速

为什么不是一条一条跑
--------------------
面板载入本身要几分钟（5000 只 × 1400 天），而基准必须对**同一批日子**算一遍。
所以顺序是：载入一次 → 每个口径（市场组合 + 是否含 ST）算一份逐日基准 → 再逐条回放。
基准缓存在 ``--baseline-cache``，改口径只重算基准、不重跑条件。

慢的地方与预期
--------------
* 基准：逐日扫全池，实测约 2 秒/天 → 全历史（约 1400 天）40~50 分钟。
* 每条条件：约 0.25 秒/天 → 全历史约 6 分钟。
前台会超过工具超时，云上跑请 ``nohup nice -n 19 ... &`` 后读日志。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time

APP = "/opt/PanWatch/app"
if os.path.isdir(APP):
    sys.path.insert(0, APP)

# 手工跑时自己读一遍只读行情库凭据（线上由 systemd 注入；不覆盖已有值）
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
from src.modules.market.fork_screen.floor import ANALYSIS_FLOOR_ISO
from src.modules.market.fork_screen import presets as preset_api  # noqa: E402
from src.modules.market.fork_screen import scoring  # noqa: E402
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402


def _load_baseline_cache(path: str, key: str) -> scoring.Baseline | None:
    if not os.path.exists(path):
        return None
    try:
        raw = json.load(open(path, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    entry = raw.get(key)
    if not entry:
        return None
    return scoring.Baseline(
        trimmed={int(k): float(v) for k, v in entry["trimmed"].items()},
        raw={int(k): float(v) for k, v in entry["raw"].items()},
        counts={int(k): int(v) for k, v in entry["counts"].items()},
        markets=tuple(entry["markets"]),
        include_st=bool(entry["include_st"]),
    )


def _load_pool_win(path: str, key: str) -> dict[int, float] | None:
    cache = path + ".win.json"
    if not os.path.exists(cache):
        return None
    try:
        raw = json.load(open(cache, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    entry = raw.get(key)
    if not entry:
        return None
    return {int(k): float(v) for k, v in entry.items()}


def _save_pool_win(path: str, key: str, table: dict[int, float]) -> None:
    cache = path + ".win.json"
    raw = {}
    if os.path.exists(cache):
        try:
            raw = json.load(open(cache, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = {}
    raw[key] = {str(k): v for k, v in table.items()}
    with open(cache, "w", encoding="utf-8") as handle:
        json.dump(raw, handle)


def _save_baseline_cache(path: str, key: str, base: scoring.Baseline) -> None:
    raw = {}
    if os.path.exists(path):
        try:
            raw = json.load(open(path, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = {}
    raw[key] = {
        "trimmed": {str(k): v for k, v in base.trimmed.items()},
        "raw": {str(k): v for k, v in base.raw.items()},
        "counts": {str(k): v for k, v in base.counts.items()},
        "markets": list(base.markets),
        "include_st": base.include_st,
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(raw, handle)
    os.replace(tmp, path)


def _strip_ids(node):
    """去掉规则树里的节点 id（同一条规则被反复保存时，只有 id 不同）。"""
    if isinstance(node, dict):
        return {key: _strip_ids(value) for key, value in sorted(node.items()) if key != "id"}
    if isinstance(node, list):
        return [_strip_ids(value) for value in node]
    return node


def _canon(request) -> str:
    """规则的去重键：忽略节点 id，其余逐字比较（含 markets / include_st / 阈值）。"""
    return json.dumps(_strip_ids(request.model_dump(mode="json")), sort_keys=True,
                      ensure_ascii=False)


def _write_score(name: str, result: dict) -> None:
    """把分数与四个描述量写回条件库（都是百分数；缺的不编）。"""
    prob = result.get("win_rate")
    win = result.get("avg_win")
    loss = result.get("avg_loss")
    expect = result.get("expectancy")
    preset_api.set_score(
        name,
        result["score"],
        None if prob is None else round(float(prob) * 100, 1),
        avg_win=None if win is None else round(float(win) * 100, 3),
        avg_loss=None if loss is None else round(float(loss) * 100, 3),
        expectancy=None if expect is None else round(float(expect) * 100, 3),
        signals=result.get("signals"),
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--names", default="", help="逗号分隔；留空配合 --all")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--from-json", default="", help="额外的条件来源（备份文件，库里的同名优先）")
    ap.add_argument("--start", default=ANALYSIS_FLOOR_ISO)
    ap.add_argument("--end", default="")
    ap.add_argument("--every", type=int, default=1, help="抽样：每 N 个交易日取一天（1=全量）")
    ap.add_argument("--write", action="store_true", help="算完把分数写进库里（score 列）")
    ap.add_argument(
        "--baseline", choices=("auto", "skip", "build"), default="auto",
        help="绝对分不需要基准；auto=有缓存就用来算 excess/t，skip=完全不算，"
             "build=强制重算（约 40 分钟）")
    ap.add_argument("--out", default="/opt/PanWatch/data/preset_scores.jsonl")
    ap.add_argument("--baseline-cache", default="/opt/PanWatch/data/preset_baseline.json")
    args = ap.parse_args()

    wanted = [item.strip() for item in args.names.split(",") if item.strip()]
    rows = preset_api.list_all()
    by_name = {str(row["name"]): row for row in rows}
    db_names = set(by_name)
    # --from-json：从备份/候选文件里取条件（例如已被删除的条件），库里的同名优先
    if args.from_json:
        extra = json.load(open(args.from_json, encoding="utf-8"))
        if isinstance(extra, dict):
            # 备份文件的形状是 {"exported_at":…, "rows": 96, "items": [...]}；
            # 注意 "rows" 可能是**数量**而不是列表，所以只认列表值的键。
            picked = None
            for key in ("presets", "items", "rows"):
                value = extra.get(key)
                if isinstance(value, list):
                    picked = value
                    break
            extra = picked or []
        for row in extra:
            name = str(row.get("name", "")).strip()
            if name and name not in by_name:
                by_name[name] = row
    if args.all or not wanted:
        wanted = sorted(by_name)
    missing = [name for name in wanted if name not in by_name]
    if missing:
        print(f"!! 库里没有这些条件：{', '.join(missing)}", flush=True)
        wanted = [name for name in wanted if name in by_name]
    if not wanted:
        print("没有可打分的条件", flush=True)
        return 2

    requests: dict[str, ScreenRequest] = {}
    for name in wanted:
        record = by_name[name] if name in by_name and "request" in by_name[name] else preset_api.load(name)
        payload = record["request"]
        if isinstance(payload, bytes):
            payload = payload.decode()
        if isinstance(payload, str):
            payload = json.loads(payload)
        requests[name] = ScreenRequest.model_validate(payload)

    conn = fork_market._connect()
    try:
        cur = conn.cursor()
        cur.execute("select max(trade_date) as d from stock_daily")
        end = dt.date.fromisoformat(args.end) if args.end else cur.fetchone()["d"]
        start = dt.date.fromisoformat(args.start)
        markets = sorted({m for req in requests.values() for m in req.markets})
        # 载入一次面板：市场取并集、含 ST（各条件自己的 include_st 在打分时再过滤）
        universe = load_universe(conn, markets, True)
        calendar = load_calendar(conn, start, end)
        t0 = time.time()
        dataset = load_dataset(conn, universe, calendar)
        print(f"面板 {len(universe)} 只 × {len(calendar)} 交易日 载入 {time.time() - t0:.1f}s", flush=True)
    finally:
        conn.close()

    usable = scoring.usable_days(dataset)
    days = usable[:: max(1, args.every)]
    print(f"评分日 {len(days)}（可用 {len(usable)}，every={args.every}）", flush=True)

    # 每个口径一份基准；口径键相同就只算一次
    keys: dict[tuple, list[str]] = {}
    for name in wanted:
        req = requests[name]
        keys.setdefault((tuple(sorted(req.markets)), bool(req.include_st)), []).append(name)

    baseline_cache_key_base = f"{start.isoformat()}~{end.isoformat()}~every{max(1, args.every)}"

    done: dict[str, dict] = {}
    # 续跑：--out 里已经有结果的（同区间、同采样、同口径）直接复用，不重跑。
    if os.path.exists(args.out):
        for line in open(args.out, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            row_name = row.get("name")
            if (row_name in requests and row.get("start") == start.isoformat()
                    and row.get("end") == end.isoformat()
                    and int(row.get("every") or 0) == max(1, args.every)):
                done.setdefault(_canon(requests[row_name]), row)
        if done:
            print(f"续跑：复用已有结果 {len(done)} 组", flush=True)
    out = open(args.out, "a", encoding="utf-8")
    results: list[dict] = []
    for (markets_key, include_st), names in keys.items():
        cache_key = f"{baseline_cache_key_base}|{','.join(markets_key)}|st{int(include_st)}"
        base = None
        if args.baseline != "skip":
            base = _load_baseline_cache(args.baseline_cache, cache_key)
        if base is None and args.baseline == "build":
            started = time.time()
            print(f"基准：{','.join(markets_key)} st={include_st} …", flush=True)
            base = scoring.build_baseline(
                dataset, days, markets=markets_key, include_st=include_st,
                progress=lambda done, total: print(
                    f"  基准 {done}/{total} 天 {time.time() - started:.0f}s", flush=True),
            )
            _save_baseline_cache(args.baseline_cache, cache_key, base)
            print(f"基准完成 {time.time() - started:.1f}s（样本日 {len(base.trimmed)}）", flush=True)
        elif base is not None:
            print(f"基准从缓存读入（{len(base.trimmed)} 天）", flush=True)
        else:
            print("没有基准缓存：本次只出绝对分，excess / t 留空", flush=True)

        pool_win: dict[int, float] | None = _load_pool_win(args.baseline_cache, cache_key)
        if pool_win is None:
            started_win = time.time()
            print(f"全池胜率：{','.join(markets_key)} st={include_st} …", flush=True)
            pool_win = scoring.pool_win_rate(
                dataset, days, markets=markets_key, include_st=include_st,
                progress=lambda done, total: print(
                    f"  胜率基准 {done}/{total} 天 {time.time() - started_win:.0f}s", flush=True),
            )
            _save_pool_win(args.baseline_cache, cache_key, pool_win)
            print(f"全池胜率完成 {time.time() - started_win:.1f}s（{len(pool_win)} 天）", flush=True)
        else:
            print(f"全池胜率从缓存读入（{len(pool_win)} 天）", flush=True)

        for name in names:
            # 同一条规则被反复保存时（96 条里只有 26 种行为），同口径只回放一次，
            # 其余名字直接复用结果。判定看请求的规范化 JSON（含 markets/include_st）。
            canon = _canon(requests[name])
            if canon in done:
                replay = dict(done[canon])
                replay.update({"name": name, "seconds": 0.0, "dup_of": done[canon]["name"],
                               "start": start.isoformat(), "end": end.isoformat(),
                               "every": max(1, args.every)})
                print(f"  {name}: 与 {done[canon]['name']} 规则相同，复用结果", flush=True)
                results.append(replay)
                out.write(json.dumps(replay, ensure_ascii=False) + "\n")
                out.flush()
                if args.write and replay["score"] is not None and name in db_names:
                    _write_score(name, replay)
                continue
            started = time.perf_counter()
            result = scoring.score_request(requests[name], dataset, base, days, pool_win)
            result["name"] = name
            result["seconds"] = round(time.perf_counter() - started, 1)
            result["start"] = start.isoformat()
            result["end"] = end.isoformat()
            result["every"] = max(1, args.every)
            print(f"  {name}: {scoring.describe(result)} {result['seconds']}s", flush=True)
            results.append(result)
            out.write(json.dumps(result, ensure_ascii=False) + "\n")
            out.flush()
            done[canon] = dict(result)
            if args.write and result["score"] is not None and name in db_names:
                _write_score(name, result)
    out.close()

    print("—— 汇总 ——", flush=True)
    for result in results:
        print(f"{result['name']}\t{result['score']}\t{scoring.describe(result)}", flush=True)
    if args.write:
        print("已写回 score 列", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
