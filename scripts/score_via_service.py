#!/usr/bin/env python3
"""用常驻评分服务（127.0.0.1:8011）给条件列表里的条件打分并写回。

与 ``score_presets.py`` 的区别只有一个：**算分不在本进程做**，而是把条件
（ScreenRequest）POST 给常驻服务，由它那份已经载入内存的面板算完返回；
本脚本只负责读条件、发请求、写库。口径完全相同（服务内部就是
``scoring.score_batch``），所以分数逐位一致。

用法::

    python3 scripts/score_via_service.py --names p11030829 --write
    python3 scripts/score_via_service.py --all --write
    python3 scripts/score_via_service.py --name-from-file /tmp/x --json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _cand in (ROOT, ROOT / "app"):
    if (_cand / "src").is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from src.modules.market.fork_screen.floor import ANALYSIS_FLOOR_ISO  # noqa: E402


def _write_score(name: str, result: dict) -> None:
    """与 score_presets._write_score 同一写入口径（都是百分数；缺的不编）。"""
    from src.modules.market.fork_screen import presets as preset_api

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
    ap.add_argument("--names", default="", help="逗号分隔")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--start", default=ANALYSIS_FLOOR_ISO)
    ap.add_argument("--end", default="")
    ap.add_argument("--every", type=int, default=1)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--json", action="store_true", help="把结果打成一行 JSON 输出")
    args = ap.parse_args()

    from src.modules.market.fork_screen import presets as preset_api
    from src.modules.market.fork_screen import score_client

    if args.all:
        names = [row["name"] for row in preset_api.list_all()]
    else:
        names = [n.strip() for n in args.names.split(",") if n.strip()]
    if not names:
        print("没有要评分的条件", flush=True)
        return 1

    requests = {}
    for name in names:
        record = preset_api.load(name)
        requests[name] = record["request"]

    began = time.time()
    # 不先探 /health：两个 worker 都在算分时 /health 会排队超时（不是服务挂了），
    # 2026-12-15 实测因此丢掉两整轮（先探 10 分钟也探不到，因为 worker 一直在忙）。
    # 直接 POST /score —— 服务活着时连接会被内核接进 backlog 排队，等 worker 空闲就处理；
    # 真挂了才会连不上（ECONNREFUSED），那时再重试 3 次就报错。
    out = None
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            out = score_client.score(requests, start=args.start, end=args.end or None, every=args.every)
            break
        except Exception as exc:  # noqa: BLE001 - 连接失败重试，其余也一并记录后重试
            last_exc = exc
            print(f"评分服务调用失败（第 {attempt + 1} 次）：{exc}", flush=True)
            time.sleep(15)
    if out is None:
        print(f"评分服务不可用（127.0.0.1:8011 无响应）：{last_exc}，请检查 panwatch-score.service",
              flush=True)
        return 2
    results = out.get("results") or {}
    for name, result in results.items():
        if args.write and result.get("score") is not None:
            _write_score(name, result)
        if not args.json:
            print(f"  {name}: score={result.get('score')} "
                  f"win_rate={result.get('win_rate')} signals={result.get('signals')}", flush=True)
    if args.json:
        print(json.dumps(results, ensure_ascii=False))
    print(f"完成 {len(results)} 条（{time.time() - began:.1f}s，服务端评估日 {out.get('days')}）",
          flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
