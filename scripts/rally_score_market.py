"""大涨事件评分：单市场分片 worker（多进程并行用）。

为什么另写一个：``rally_score.py`` 每批（默认 25 条）都要把四个市场的面板
重新载入一次，载入成本被反复支付 —— 61,816 条按那条路要 38 天。这里把粒度
换成「一个市场一个进程」：

* 面板只载一次，然后跑完分给这个市场的所有事件；
* 结果按块追加写 jsonl（``data/rally_parts/<market>.jsonl``），中断可续跑；
* 落库交给 ``rally_score_merge.py``，它按块 ``executemany`` 批量更新。

口径与 ``service.score_batch`` 完全一致：同 ``build_condition``、同
``scoring.score_request``、同 ``usable_days`` 抽样、同 ``_merge`` 合并。

用法::

    python3 scripts/rally_score_market.py --market sh --limit 1000 --out /tmp/parts
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _score_batch(reqs: list, dataset, days, state: dict):
    """优先走向量化内核；它没覆盖到的条件树退回 ``score_batch``（绝不静默算错）。"""
    import os

    if state.get("fast") is None:
        state["fast"] = os.environ.get("RALLY_FAST_KERNEL", "0") == "1"
    if state["fast"]:
        try:
            panel = state.get("panel")
            if panel is None:
                from src.modules.market.fork_screen import fastkernel
                panel = fastkernel.FastPanel.build(dataset, reqs[0].markets,
                                                   bool(reqs[0].include_st))
                state["panel"] = panel
            from src.modules.market.fork_screen import fastscore
            return fastscore.score_fast(reqs, panel, days)
        except Exception as exc:  # noqa: BLE001 - 内核不覆盖/出错都退回标量
            first = state.setdefault("fast_fallback_logged", 0)
            if first < 3:
                print(f"[fast] 退回标量路径：{type(exc).__name__}: {exc}", flush=True)
                state["fast_fallback_logged"] = first + 1
    from src.modules.market.fork_screen import scoring
    return scoring.score_batch(reqs, dataset, days)


def yield_to_pick(market: str) -> None:
    """股票推荐在跑时让出内存与 CPU。

    为什么在**每个事件前**查，而不是只在市场之间查：一个市场 200 条约 90 分钟，
    推荐（当时定在 20:20，现已改 18:30）起跑时若正好撞在中间，等到下个市场才检查就等于全程没让位
    （2026-12-10 实测：推荐跑了 2.9 小时，评分同一时间满载，mysqld 被换出 768MB，
    日志里一条让位记录都没有）。

    判活交给 rally_busy.py（读 /proc/<pid>/cmdline），不用 pgrep -f：后者会把命令行里
    含这个字符串的 shell/grep 算进去，导致永久阻塞。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from rally_busy import pick_worker_pids
    except Exception:  # noqa: BLE001 - 判不了就让位功能失效，不能把评分打死
        return

    warned = False
    while True:
        try:
            pids = pick_worker_pids()
        except Exception:  # noqa: BLE001
            return
        if not pids:
            if warned:
                print(f"[{market}] 股票推荐已结束，评分继续", flush=True)
            return
        if not warned:
            print(
                f"[{market}] 股票推荐在跑（pid {','.join(str(p) for p in pids)}），"
                f"评分让出内存，等它跑完自动继续",
                flush=True,
            )
            warned = True
        time.sleep(60)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", required=True, choices=["sh", "sz", "cyb", "kcb"])
    parser.add_argument("--limit", type=int, default=200000)
    parser.add_argument("--out", default=str(ROOT / "data" / "rally_parts"))
    parser.add_argument("--window", type=int, default=30)
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--max-days", type=int, default=400)
    parser.add_argument("--chunk", type=int, default=200)
    parser.add_argument("--via-service", choices=("auto", "off"), default="auto",
                        help="算分走常驻评分服务（默认 auto：服务活着就用，不可用退回本地载面板）")
    parser.add_argument("--batch-k", type=int, default=50,
                        help="一次 score_batch 合几条条件（共用一次序列构建）；1 = 退回逐条")
    args = parser.parse_args(argv)

    from src.modules.market.api import fork_market
    from src.modules.market.fork_infer.data import load_calendar, load_dataset, load_universe
    from src.modules.market.fork_rally import service, store
    from src.modules.market.fork_screen import fastkernel, fastscore, scoring
    from src.modules.market.fork_screen.models import ScreenRequest

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    partfile = outdir / f"{args.market}.jsonl"
    sentinel = outdir / f"{args.market}.done"

    seen: set[int] = set()
    if partfile.exists():
        with partfile.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    seen.add(int(json.loads(line)["id"]))
                except Exception:  # noqa: BLE001
                    continue
        print(f"[{args.market}] 续跑：已有 {len(seen)} 条结果", flush=True)

    rows = store.pending(args.limit)
    rows = [row for row in rows if int(row["id"]) not in seen]
    if not rows:
        print(f"[{args.market}] 没有待评分事件", flush=True)
        sentinel.write_text(str(int(time.time())), encoding="utf-8")
        return 0
    print(f"[{args.market}] 待评 {len(rows)} 条", flush=True)

    prepared: dict[int, dict] = {}
    build_errors: list[tuple[int, str]] = []
    for row in rows:
        try:
            prepared[int(row["id"])] = service.build_condition(row, args.window)
        except Exception as exc:  # noqa: BLE001
            build_errors.append((int(row["id"]), f"生成条件失败：{exc}"))
    print(f"[{args.market}] 条件生成 {len(prepared)} 条成功 / {len(build_errors)} 条失败", flush=True)

    handle = partfile.open("a", encoding="utf-8")

    def emit(payload: dict) -> None:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    for event_id, message in build_errors:
        emit({"id": event_id, "market": args.market, "error": message[:200]})
    handle.flush()

    if not prepared:
        sentinel.write_text(str(int(time.time())), encoding="utf-8")
        return 0

    asof = max(_dt.date.fromisoformat(value["asof"]) for value in prepared.values())
    start = asof - _dt.timedelta(days=365 * max(1, args.years))

    began = time.time()
    use_service = False
    if args.via_service != "off":
        try:
            from src.modules.market.fork_screen import score_client as _sc

            use_service = bool(_sc.health())
        except Exception:  # noqa: BLE001
            use_service = False

    dataset = None
    days: list[int] = []

    def ensure_local() -> bool:
        """加载本地面板（服务不可用时 / 服务中途挂了时的退路）。"""
        nonlocal dataset, days
        if dataset is not None:
            return True
        conn = fork_market._connect()
        try:
            universe = load_universe(conn, [args.market], False)
            calendar = load_calendar(conn, start, asof)
            dataset = load_dataset(conn, universe, calendar) if universe and calendar else None
        finally:
            conn.close()
        if dataset is None:
            return False
        usable = scoring.usable_days(dataset)
        if not usable:
            return False
        skip = max(1, math.ceil(len(usable) / max(1, args.max_days)))
        days = usable[::skip]
        print(
            f"[{args.market}] 面板就绪 {len(universe)} 只 × {len(days)} 个评估日"
            f"（载入 {time.time() - began:.0f}s），开始回放",
            flush=True,
        )
        return True

    if use_service:
        print(f"[{args.market}] 走常驻评分服务（127.0.0.1:8011），本进程不载面板", flush=True)
    elif not ensure_local():
        print(f"[{args.market}] 面板为空，写哨兵退出", flush=True)
        sentinel.write_text(str(int(time.time())), encoding="utf-8")
        return 0

    done = 0
    state: dict = {}
    started = time.time()
    items = list(prepared.items())
    step = max(1, args.batch_k)
    for base in range(0, len(items), step):
        block = items[base:base + step]
        yield_to_pick(args.market)  # 每一批前都查：推荐在跑就让位，不留 90 分钟盲区
        began_batch = time.time()
        reqs: list = []
        metas: list[tuple[int, dict]] = []
        for event_id, value in block:
            payload = dict(value["request"])
            payload["markets"] = [args.market]
            try:
                reqs.append(ScreenRequest.model_validate(payload))
                metas.append((event_id, value))
            except Exception as exc:  # noqa: BLE001 - 单条坏条件不该拖累整批
                emit({"id": event_id, "market": args.market, "error": str(exc)[:200]})
                done += 1
        results = None
        if reqs:
            if use_service:
                try:
                    from src.modules.market.fork_screen import score_client

                    payloads = {f"e{event_id}": req.model_dump(mode="json")
                                for (event_id, _v), req in zip(metas, reqs)}
                    out = score_client.score(
                        payloads, start=start.isoformat(), end=asof.isoformat(),
                        max_days=args.max_days,
                    )
                    got = out.get("results") or {}
                    results = [got.get(f"e{event_id}") for (event_id, _v) in metas]
                    if any(r is None for r in results):
                        raise RuntimeError("评分服务返回缺少条目")
                except Exception as exc:  # noqa: BLE001 - 服务挂了退回本地面板
                    print(f"[{args.market}] 评分服务不可用，退回本地面板：{exc}", flush=True)
                    use_service = False
                    if not ensure_local():
                        results = None
                    else:
                        results = None
                        try:
                            results = _score_batch(reqs, dataset, days, state)
                        except Exception as exc2:  # noqa: BLE001
                            print(f"[{args.market}] 本地批量也失败：{exc2}", flush=True)
                            results = None
            else:
                try:
                    # 一批共用一次序列构建：实测 5.4 倍（20 条 32.6s/条 → 6.1s/条），
                    # 且与逐条结果逐位相同（8 字段 0 差异，四市场合并后亦然）。
                    results = _score_batch(reqs, dataset, days, state)
                except Exception as exc:  # noqa: BLE001
                    print(f"[{args.market}] 批量失败，回退逐条：{exc}", flush=True)
                    results = None
        if results is None:
            if dataset is None:
                # 服务挂了且本地面板也没载起来：如实写失败，不编结果
                for event_id, _value in metas:
                    emit({"id": event_id, "market": args.market,
                          "error": "评分服务与本地回放都不可用"})
                    done += 1
                results = []
            # 兜底：批量整体失败时退回逐条，绝不因为一批出错就丢 200 条结果
            for (event_id, value), req in zip(metas, reqs) if dataset is not None else []:
                try:
                    result = scoring.score_request(req, dataset, None, days)
                except Exception as exc:  # noqa: BLE001
                    emit({"id": event_id, "market": args.market, "error": str(exc)[:200]})
                    done += 1
                    continue
                emit({"id": event_id, "market": args.market, "request": value["request"],
                      "window": value["window"], "part": result,
                      "secs": round(time.time() - began_batch, 3), "batch_k": 1})
                done += 1
        else:
            per = (time.time() - began_batch) / max(1, len(results))
            for (event_id, value), result in zip(metas, results):
                emit({"id": event_id, "market": args.market, "request": value["request"],
                      "window": value["window"], "part": result,
                      "secs": round(per, 3), "batch_k": len(metas)})
                done += 1
        handle.flush()
        elapsed = time.time() - started
        rate = done / elapsed if elapsed else 0
        left = (len(prepared) - done) / rate if rate else 0
        print(
            f"[{args.market}] {done}/{len(prepared)}  {rate:.2f} 条/秒  剩余 {left/60:.0f} 分"
            f"（批量 {len(metas)} 条 {time.time() - began_batch:.0f}s）",
            flush=True,
        )
    handle.flush()
    handle.close()
    sentinel.write_text(str(int(time.time())), encoding="utf-8")
    total = time.time() - began
    print(f"[{args.market}] 完成 {done} 条，总耗时 {total:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)
