"""全量 A/B：向量化内核（fastscore）vs 标量路径（score_batch），逐字段比对。

为什么单独跑：生产已把内核默认打开（RALLY_FAST_KERNEL=1），依据是「构造面板上
238 次求值全等 + 未覆盖就退回标量」。这一轮做的是**真实数据口径**的验证 ——
拿库里已评分事件，在四个市场的真实面板上把两条路各跑一遍，逐条、逐字段比对。

为什么要按块（--chunk）：单条跑会让两侧都各自付一次完整序列构建，实测标量
45s/条（不是生产方式下的 7s/条），3000 条要 37 小时/单市场。按 25 条一块，
两侧都与生产同形态（一次建序列、多条求值），落到约 2s/条，而比对仍是逐条展开，
证据强度不变。

硬约束：

* 只读。不写 rally_event、不改任何生产数据，结果只落 ``data/ab_full/``。
* 不打断评分流水线：``nice -n 19`` 起，一次只跑一个市场（4 核已被流水线占满）。
* 断点续跑：每个市场一个 jsonl，已比过的 id 直接跳过。

跑法::

    nohup setsid nice -n 19 python3 scripts/rally_ab_full.py \
        --sample 3000 --chunk 25 --out /opt/PanWatch/data/ab_full \
        > /opt/PanWatch/logs/rally_ab_full.log 2>&1 &

``<out>/DONE`` 写出来表示四个市场都跑完；``<out>/summary.json`` 是汇总。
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

MARKETS = ["sh", "sz", "cyb", "kcb"]


def _same(left, right) -> bool:
    """浮点按相对容差比；None 与 None 相等；布尔单独处理。"""
    if left is None and right is None:
        return True
    if left is None or right is None:
        return False
    if isinstance(left, bool) or isinstance(right, bool):
        return bool(left) == bool(right)
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-12)
    return left == right


def _diff(scalar: dict, fast: dict) -> list[str]:
    """返回不一致的字段名（两边的键集合本身也比，防漏比）。"""
    bad = []
    for key in sorted(set(scalar) | set(fast)):
        if key not in scalar or key not in fast:
            bad.append(f"{key}(缺字段)")
            continue
        if not _same(scalar.get(key), fast.get(key)):
            bad.append(f"{key}({scalar.get(key)!r}!={fast.get(key)!r})")
    return bad


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--markets", default=",".join(MARKETS))
    parser.add_argument("--sample", type=int, default=3000,
                        help="最多比对多少条已评分事件（均匀抽样覆盖整个 id 区间）")
    parser.add_argument("--window", type=int, default=30)
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--max-days", type=int, default=400)
    parser.add_argument("--chunk", type=int, default=25,
                        help="每块多少条一起过（两侧都共用一次序列构建）")
    parser.add_argument("--out", default=str(ROOT / "data" / "ab_full"))
    args = parser.parse_args(argv)

    from src.modules.market.api import fork_market
    from src.modules.market.fork_infer.data import load_calendar, load_dataset, load_universe
    from src.modules.market.fork_rally import service, store
    from src.modules.market.fork_screen import fastkernel, fastscore, scoring
    from src.modules.market.fork_screen.models import ScreenRequest

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)

    # ---- 取已评分事件（只读） -------------------------------------------
    conn = store._connect()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"SELECT * FROM `{store.TABLE}` WHERE cond_status = 'done' ORDER BY id"
            )
            rows = [store._row(row, detail=True) for row in (cursor.fetchall() or [])]
    finally:
        conn.close()

    if args.sample > 0 and len(rows) > args.sample:
        step = len(rows) / float(args.sample)
        picked = [rows[min(len(rows) - 1, int(index * step))] for index in range(args.sample)]
        uniq: list[dict] = []
        seen_ids: set[int] = set()
        for row in picked:
            ident = int(row["id"])
            if ident not in seen_ids:
                seen_ids.add(ident)
                uniq.append(row)
        rows = uniq
    print(f"[ab] 已评分事件 {len(rows)} 条参与比对，块大小 {args.chunk}", flush=True)

    markets = [value.strip() for value in args.markets.split(",") if value.strip()]
    total = {"checked": 0, "matched": 0, "mismatched": 0, "skipped": 0,
             "secs_scalar": 0.0, "secs_fast": 0.0}

    # 条件只生成一次（各市场共用），生成失败的记下来
    prepared: list[tuple[int, dict]] = []
    build_failed: list[tuple[int, str]] = []
    for row in rows:
        try:
            built = service.build_condition(row, args.window)
            prepared.append((int(row["id"]), built))
        except Exception as exc:  # noqa: BLE001 - 生成失败的事件两边都没得比
            build_failed.append((int(row["id"]), f"生成失败：{exc}"[:200]))
    print(f"[ab] 条件生成 {len(prepared)} 条成功 / {len(build_failed)} 条失败", flush=True)

    if not prepared:
        outdir.joinpath("DONE").write_text(
            json.dumps({"checked": 0, "reason": "没有可比较的事件"}, ensure_ascii=False),
            encoding="utf-8")
        return 0

    asof = max(_dt.date.fromisoformat(value["asof"]) for _, value in prepared) if prepared else None
    start = asof - _dt.timedelta(days=365 * max(1, args.years)) if asof else None
    symbols = {int(row["id"]): row.get("symbol") for row in rows}

    for market in markets:
        partfile = outdir / f"{market}.jsonl"
        seen: set[int] = set()
        if partfile.exists():
            with partfile.open(encoding="utf-8") as handle:
                for line in handle:
                    try:
                        seen.add(int(json.loads(line)["id"]))
                    except Exception:  # noqa: BLE001
                        continue
            print(f"[ab:{market}] 续跑：已比 {len(seen)} 条", flush=True)

        if not prepared:
            continue

        # ---- 面板（每市场一次） ----------------------------------------
        began = time.time()
        conn = fork_market._connect()
        try:
            universe = load_universe(conn, [market], False)
            calendar = load_calendar(conn, start, asof)
            dataset = load_dataset(conn, universe, calendar) if universe and calendar else None
        finally:
            conn.close()
        if dataset is None:
            print(f"[ab:{market}] 面板为空，跳过", flush=True)
            continue

        usable = scoring.usable_days(dataset)
        skip = max(1, math.ceil(len(usable) / max(1, args.max_days)))
        days = usable[::skip]
        panel = fastkernel.FastPanel.build(dataset, [market], False)
        print(f"[ab:{market}] 面板 {len(universe)} 只 × {len(days)} 个评估日"
              f"（载入 {time.time() - began:.0f}s）", flush=True)

        handle = partfile.open("a", encoding="utf-8")
        checked = matched = mismatched = skipped = 0
        secs_scalar = secs_fast = 0.0

        def emit(payload: dict) -> None:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

        try:
            for event_id, message in build_failed:
                if event_id in seen:
                    continue
                emit({"id": event_id, "skipped": message})
                skipped += 1
            handle.flush()

            todo = [(ident, value) for ident, value in prepared if ident not in seen]
            print(f"[ab:{market}] 待比 {len(todo)} 条", flush=True)

            for base in range(0, len(todo), max(1, args.chunk)):
                block = todo[base:base + max(1, args.chunk)]
                reqs: list = []
                metas: list[tuple[int, dict]] = []
                for event_id, value in block:
                    payload = dict(value["request"])
                    payload["markets"] = [market]
                    try:
                        reqs.append(ScreenRequest.model_validate(payload))
                        metas.append((event_id, value))
                    except Exception as exc:  # noqa: BLE001 - 单条坏条件不拖累整块
                        emit({"id": event_id, "skipped": f"请求非法：{exc}"[:200]})
                        skipped += 1
                if not reqs:
                    handle.flush()
                    continue

                began_scalar = time.time()
                scalar_list = None
                try:
                    scalar_list = scoring.score_batch(reqs, dataset, days)
                except Exception as exc:  # noqa: BLE001 - 整块失败就退回逐条
                    print(f"[ab:{market}] 标量整块失败，退回逐条：{exc}", flush=True)
                cost_scalar = time.time() - began_scalar

                began_fast = time.time()
                fast_list = None
                try:
                    fast_list = fastscore.score_fast(reqs, panel, days)
                except Exception as exc:  # noqa: BLE001 - 内核不覆盖就退回逐条
                    print(f"[ab:{market}] 内核整块退回逐条：{type(exc).__name__}: {exc}", flush=True)
                cost_fast = time.time() - began_fast

                shared = (scalar_list is not None and fast_list is not None
                          and len(scalar_list) == len(fast_list) == len(reqs))
                if shared:
                    per_scalar = cost_scalar / len(reqs)
                    per_fast = cost_fast / len(reqs)
                    secs_scalar += cost_scalar
                    secs_fast += cost_fast

                for index, (event_id, value) in enumerate(metas):
                    if shared:
                        scalar, fast = scalar_list[index], fast_list[index]
                    else:
                        # 逐条兜底：慢，但保证不静默跳过
                        try:
                            scalar = scoring.score_batch([reqs[index]], dataset, days)[0]
                        except Exception as exc:  # noqa: BLE001
                            emit({"id": event_id, "skipped": f"标量失败：{exc}"[:200]})
                            skipped += 1
                            continue
                        try:
                            fast = fastscore.score_fast([reqs[index]], panel, days)[0]
                        except Exception as exc:  # noqa: BLE001
                            emit({"id": event_id, "skipped": f"内核不覆盖：{exc}"[:200]})
                            skipped += 1
                            continue
                        per_scalar = per_fast = 0.0

                    bad = _diff(scalar, fast)
                    checked += 1
                    if bad:
                        mismatched += 1
                    else:
                        matched += 1
                    emit({
                        "id": event_id, "symbol": symbols.get(event_id),
                        "asof": value.get("asof"),
                        "match": not bad, "diff": bad[:8],
                        "score": [scalar.get("score"), fast.get("score")],
                        "prob": [scalar.get("prob"), fast.get("prob")],
                        "samples": [scalar.get("samples"), fast.get("samples")],
                        "secs": [round(per_scalar, 3), round(per_fast, 3)],
                    })
                handle.flush()
                if shared and checked:
                    print(f"[ab:{market}] {checked} 条，等 {matched}，不等 {mismatched}，"
                          f"跳过 {skipped}，标量 {secs_scalar / checked:.2f}s/条 "
                          f"内核 {secs_fast / checked:.2f}s/条", flush=True)
        finally:
            handle.close()

        total["checked"] += checked
        total["matched"] += matched
        total["mismatched"] += mismatched
        total["skipped"] += skipped
        total["secs_scalar"] += secs_scalar
        total["secs_fast"] += secs_fast
        print(f"[ab:{market}] 完成：{checked} 条，等 {matched}，不等 {mismatched}，"
              f"跳过 {skipped}", flush=True)

        summary: dict = {}
        summary.update(total)
        summary["speedup"] = (
            round(total["secs_scalar"] / total["secs_fast"], 2) if total["secs_fast"] else None
        )
        summary["updated_at"] = _dt.datetime.now().isoformat(timespec="seconds")
        (outdir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    (outdir / "DONE").write_text(
        json.dumps(total, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[ab] 全部完成：{json.dumps(total, ensure_ascii=False)}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        raise SystemExit(1)
