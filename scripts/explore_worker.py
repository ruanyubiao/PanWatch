#!/usr/bin/env python3
"""「条件探索」的搜索进程：一条会话，一直变异 + 打分，直到被停止。

为什么是独立进程而不是 web 里的线程
----------------------------------
一次打分要把整份面板（~5000 只 × 上千交易日）载进内存。4C4G 的云服务器上
PanWatch 常驻只剩几百 MB，把面板塞进服务进程会把站点挤爆。所以搜索跑在独立
进程里，状态与结果只通过 MySQL 与 web 共享；进程被杀也不会把站点拖下水。

规则（用户 2026-11-30 / 12-01）
------------------------------
1. 每轮从一条父条件出发做一次变异（动阈值 / 补因子 / 换因子），没有父条件就
   从「空条件」开始 —— 空条件 = 涨跌幅在 -9.9%~9.9%，等价于不筛；
2. 三条门槛（p ≥ 60%、n ≥ 300、E > 0）**且**分数高于父条件才保留；
3. **每一条搜过的候选都记进 ``screen_explore_log``**，不管留还是删 —— 用户要
   能看到搜过什么、为什么没留；
4. 分数只有一个来源：``fork_screen.scoring``（E×10，0 分 = 不赚不赔）。

跑法：由 ``POST /api/stocks/screen/explore/start`` 自动拉起，不需要手工执行。
手工调试：
    /opt/PanWatch/venv/bin/python /opt/PanWatch/scripts/explore_worker.py --session 1
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import random
import signal
import sys
import threading
import time
from pathlib import Path

APP = "/opt/PanWatch/app"
if not os.path.isdir(APP):
    APP = str(Path(__file__).resolve().parents[1])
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
from src.modules.market.fork_screen import (  # noqa: E402
    explore,
    mutate,
    presets as preset_api,
    scoring,
    tiers,
)
from src.modules.market.fork_screen.evaluator import validate_rule  # noqa: E402
from src.modules.market.fork_screen.models import ScreenRequest  # noqa: E402
from src.modules.market.fork_avoid.store import (  # noqa: E402
    AvoidStore,
    SEARCH_CONDITION_LIMIT,
    SEARCH_PREFIX,
)

#: 空条件：涨跌幅 -9.9%~9.9%，几乎等于不筛，给变异算子一个出发点。
EMPTY_RULE = {
    "type": "group", "operator": "AND", "id": None,
    "children": [{"id": None, "type": "condition", "name": "change_pct",
                  "params": {"n": 1, "min": -9.9, "max": 9.9}}],
}

MARKETS = list(explore.EVAL_MARKETS)
TRADING_DAYS = explore.EVAL_TRADING_DAYS
INCLUDE_ST = explore.EVAL_INCLUDE_ST


def _rss_bytes() -> int:
    """当前进程常驻内存（字节）。Linux 的 /proc/self/statm 第二列是 RSS 页数。"""
    try:
        with open("/proc/self/statm", encoding="ascii") as handle:
            pages = int(handle.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return 0


def _guard_memory(limit_gb: float) -> None:
    """内存看门狗：超线就自己退出，别让内核 OOM 把同机的 PanWatch 一起杀掉。

    为什么不用 ``RLIMIT_AS``：numpy/BLAS 的虚拟地址空间远大于实际占用，一设就
    容易在正常运行时误触 MemoryError；按 RSS 判更准。

    退出码 3 + 会话写 failed，页面会显示原因，不会一直「计算中」。
    """
    limit = int(limit_gb * 1024 ** 3)

    def watch() -> None:
        while True:
            time.sleep(10)
            used = _rss_bytes()
            if used <= limit:
                continue
            message = f"内存超限（{used / 1024 ** 3:.1f} GB > {limit_gb:g} GB），已停止搜索"
            _log(message)
            try:
                sid = int(os.environ.get("EXPLORE_SESSION_ID") or 0)
                if sid:
                    explore.update_session(sid, status="failed", message=message)
            finally:
                os._exit(3)

    threading.Thread(target=watch, name="mem-guard", daemon=True).start()


def _log(message: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {message}", flush=True)


def _base_rule(base_name: str | None) -> tuple[dict, str, float | None]:
    """父条件：库里那条（含它已有的分数），没有就用空条件。"""
    if base_name:
        try:
            record = preset_api.load(base_name)
            payload = record["request"]
            if isinstance(payload, (bytes, str)):
                payload = json.loads(payload)
            rule = payload.get("rule")
            if isinstance(rule, dict):
                return copy.deepcopy(rule), base_name, record.get("score")
        except Exception as exc:  # noqa: BLE001 - 条件被删了就从空条件开始，但要说出来
            _log(f"基础条件 {base_name} 读不到（{exc}），改从空条件开始")
    return copy.deepcopy(EMPTY_RULE), base_name or "空条件", None


def _canon(rule: dict) -> str:
    # 唯一实现放在 explore.canon：续跑时要靠它把「已经搜过哪些」从库里重建出来，
    # 两边各写一份迟早会分叉，分叉的后果是重复烧 6~8 分钟一条的算力。
    return explore.canon(rule)


def _save_avoid_condition(sid: int, name: str, request: ScreenRequest, op_text: str,
                          result: dict) -> None:
    """把失败概率高的条件写进回避股票的失败条件目录（``stock_avoid_condition``）。

    用户 2026-12-31：搜索要同时产出成功概率高与失败概率高的条件 —— 成功侧照旧进
    条件列表（``screen_preset``），失败侧进这张表（回避页的「失败条件列表」读它）。
    ``cond_id`` 带 ``search:`` 前缀，每日打分的整表替换只删固定候选，不会抹掉这些行。
    """
    prob = result.get("win_rate")
    expectancy = result.get("expectancy")
    score = result.get("score")
    store = AvoidStore()
    store.ensure_schema()
    store.upsert_condition({
        "key": (SEARCH_PREFIX + name)[:48],
        "label": name[:64],
        "description": f"条件搜索会话 {sid}：{op_text}"[:255],
        "request": request.model_dump(mode="json"),
        "prob": None if prob is None else round(float(prob) * 100, 1),
        "expectancy": None if expectancy is None else round(float(expectancy) * 100, 3),
        "score": None if score is None else round(float(score), 1),
        "signals": result.get("signals"),
    })
    store.trim_search_conditions(SEARCH_CONDITION_LIMIT)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", type=int, required=True)
    ap.add_argument("--every", type=int, default=1, help="抽样：每 N 个交易日取一天（1=全量）")
    ap.add_argument(
        # 云服务器 4G，其中 mysqld 常驻 1.8G、PanWatch 0.19G，真正能借的只有 1G 上下。
        # 定 1.5G：超了先杀自己，绝不触发内核 OOM 去挑最大的进程（那会是 mysqld）。
        "--mem-gb", type=float, default=1.5,
        help="内存上限（GB）。超了让本进程抛 MemoryError 并退出，"
             "而不是把 4G 的整台机器拖到 OOM —— 同机的 PanWatch 不能被搜索连累。",
    )
    args = ap.parse_args()

    _guard_memory(args.mem_gb)

    session = explore.read_session(args.session)
    if not session:
        _log(f"会话 {args.session} 不存在")
        return 2
    if session["status"] != "running":
        _log(f"会话 {args.session} 状态是 {session['status']}，不启动")
        return 0

    sid = args.session
    # **不再**在退出时无条件把会话写成 stopped（用户 2026-12-03 第 3 条：服务重启后要
    # 接着上一次继续跑）。发布 / 重启时 systemd 会给整个 cgroup 发 SIGTERM，worker 被
    # 连带杀掉是常态；那时如果写 stopped，巡检就不会再把它拉起来，搜索就永久停了。
    # 现在只有两种终止：用户点停止（status 已经是 stopped，worker 自己看到就退出）、
    # 以及不可恢复的失败（内存超限 → failed）。其余退出路径一律保持 running，
    # 交给 explore.supervise() 续跑，续跑次数由 MAX_RESUMES 封顶。
    try:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
    except (ValueError, OSError):  # 非主线程 / 不支持的平台
        pass
    explore.update_session(sid, worker_pid=os.getpid())
    start = dt.date.fromisoformat(str(session["start_date"]))
    end = dt.date.fromisoformat(str(session["end_date"]))
    rule, parent_name, parent_score = _base_rule(session.get("base_name"))
    tier = session.get("tier") or None
    if tier:
        # 市值分档（用户 2026-12-06）：压到基础条件上，后代候选全部继承。
        # 名字也带档位后缀，否则「条件列表」里看不出这几个是同一条的四个档。
        rule = tiers.with_tier(rule, tier)
        _log(f"市值分档：只在「{tier}」里搜索（基础条件 {parent_name}）")

    explore.update_session(sid, message=f"正在载入行情面板（{start} ~ {end}）")

    # 断点续跑的进度先读出来（一条很便宜的查询）：这样「载入面板」这句里就能带上
    # 「之前搜过多少条」，页面上一眼能看出是接着跑而不是从 0 重来。
    # 用户 2026-12-03 第 3 条要的就是这个可见性。
    progress = explore.resume_progress(sid)
    if progress["seen"]:
        explore.update_session(
            sid,
            searched=progress["searched"],
            kept=progress["kept"],
            message=(
                f"正在载入行情面板（{start} ~ {end}）；已从断点继续："
                f"之前搜过 {progress['searched']} 条、保留 {progress['kept']} 条"
            ),
        )
        _log(
            f"断点续跑：已搜 {progress['searched']} 条、保留 {progress['kept']} 条，"
            f"最大版本号 v{progress['tag']}"
        )

    # ---- 载入面板（一次，之后每轮只是重跑条件）
    conn = fork_market._connect()  # noqa: SLF001 - 只读行情库
    clipped = False
    try:
        universe = load_universe(conn, MARKETS, True)
        calendar = load_calendar(conn, start, end)
        # 起点太早时只保留最近 MAX_PANEL_DAYS 个交易日（用户 2026-12-03 第 4 条把默认
        # 起点改到 2000-01-01；抽稀减不了面板本身的大小，只能砍载入窗口）。
        clip_from = scoring.panel_start_index(len(calendar))
        if clip_from:
            calendar = calendar[clip_from:]
            clipped = True
        t0 = time.time()
        dataset = load_dataset(conn, universe, calendar)
        _log(f"面板 {len(universe)} 只 × {len(calendar)} 交易日，载入 {time.time() - t0:.1f}s")
    except Exception as exc:  # noqa: BLE001 - 载入失败要让页面看到原因，而不是一直「计算中」
        explore.update_session(sid, status="failed", message=f"载入行情面板失败：{exc}")
        _log(f"载入失败：{exc}")
        return 1
    finally:
        conn.close()

    usable = scoring.usable_days(dataset)
    # 窗口过长时自动抽稀（用户 2026-12-03 第 4 条：默认起点改到 2000-01-01）。
    # 面板是「全股票 × 整天」的矩阵常驻内存，2000 起约 6300 个交易日、约 3.3G，会顶穿
    # 1.5G 的内存看门狗。抽稀规则唯一出处在 scoring.sampling_every（含上限常量）。
    every = scoring.sampling_every(len(usable), max(1, args.every))
    days = usable[::every]
    sampling = "" if every == 1 else f"（窗口过长，每 {every} 个交易日取 1 天）"
    clip_note = (
        f"；起点过早，面板只从 {calendar[0]} 起（最近 {len(calendar)} 个交易日）"
        if clipped else ""
    )
    explore.update_session(sid, message=f"面板就绪，评分日 {len(days)} 天{sampling}{clip_note}")
    _log(f"评分日 {len(days)}（可用 {len(usable)}，every={every}，clipped={clipped}）")

    rng = random.Random()
    # 断点续跑：进度在上面载入面板前就查过了（progress），这里直接接上 ——
    # 服务重启后 worker 会重新载入面板（本来就要 5 分钟），但不会把已经算过的候选再算
    # 一遍：一条 6~8 分钟，重算几十条就是几个小时白烧。
    seen: set[str] = progress["seen"]
    tag = progress["tag"]
    kept_rules: list[tuple[float, str, dict]] = progress["kept_rules"]
    avoid_rules: list[tuple[float, str, dict]] = list(progress.get("avoid_rules") or [])
    searched = progress["searched"]
    kept = progress["kept"]
    best = parent_score
    if seen:
        _log(f"从 v{tag + 1} 开始编号，已搜 {searched} 条不重算")

    while True:
        state = explore.read_session(sid)
        if not state or state["status"] != "running":
            _log("收到停止信号，退出")
            break

        # 父条件：成功侧（分数最高前 5 条）与失败侧（胜率最低前 5 条）各占一半机会，
        # 两侧都没有就用基础条件（用户 2026-12-31：两种方向都要搜）。
        parent_score_now, parent_prob_now = parent_score, None
        parent_name_now, parent_rule = parent_name, rule
        pools: list[tuple[str, list[tuple]]] = []
        if kept_rules:
            pools.append(("success", sorted(kept_rules, key=lambda item: item[0], reverse=True)[:5]))
        if avoid_rules:
            pools.append(("avoid", sorted(avoid_rules, key=lambda item: item[0])[:5]))
        if pools:
            kind, pool = rng.choice(pools)
            picked = rng.choice(pool)
            if kind == "success":
                parent_score_now, parent_name_now, parent_rule = picked
                parent_prob_now = None
            else:
                parent_prob_now, parent_name_now, parent_rule = picked
                parent_score_now = None

        candidate = copy.deepcopy(parent_rule)
        operator = rng.choice(mutate.OPERATORS)
        mutated, op_text = operator(candidate, rng)
        if mutated is None:
            # 这条条件已经没有可变异的地方，换一条父条件再试
            _log(f"变异失败（{op_text or operator.__name__}），换父条件")
            searched += 1
            explore.update_session(sid, searched=searched)
            if not kept_rules and not avoid_rules:
                explore.finish(sid, "基础条件已无可变异空间，停止")
                break
            continue

        key = _canon(mutated)
        if key in seen:
            continue
        seen.add(key)

        tag += 1
        name = mutate.name_for(parent_name_now, set(), tag)
        request = ScreenRequest.model_validate({
            "trading_days": TRADING_DAYS,
            "markets": MARKETS,
            "include_st": INCLUDE_ST,
            "rule": mutated,
        })

        issues = validate_rule(request)
        if issues:
            reason = "；".join(issue.describe() for issue in issues)[:250]
            explore.log_result(session_id=sid, name=name, parent=parent_name_now, op=op_text,
                               rule=mutated, result={}, kept=False, reason=reason)
            searched += 1
            explore.update_session(sid, searched=searched, current_name=name, message=reason)
            _log(f"{name} 校验不过：{reason}")
            continue

        explore.update_session(sid, current_name=name, current_score=None,
                               current_rule=mutated, current_op=op_text,
                               message=f"正在计算 {name}（{op_text}）")
        t0 = time.time()
        try:
            result = scoring.score_request(request, dataset, None, days)
        except Exception as exc:  # noqa: BLE001 - 一条算挂不该把搜索打断
            explore.log_result(session_id=sid, name=name, parent=parent_name_now, op=op_text,
                               rule=mutated, result={}, kept=False, reason=f"打分失败：{exc}"[:250])
            searched += 1
            explore.update_session(sid, searched=searched, message=f"打分失败：{exc}"[:250])
            _log(f"{name} 打分失败：{exc}")
            continue

        score = result.get("score")
        prob = result.get("win_rate")
        expectancy = result.get("expectancy")
        passed = explore.keepable(prob, result.get("signals"), expectancy)
        avoid_ok = explore.avoidable(prob, result.get("signals"), expectancy)
        better = score is not None and (parent_score_now is None or score > parent_score_now)
        # 失败侧的「优于父条件」= 胜率更低（失败概率更高），与成功侧的「分数更高」对称
        worse = prob is not None and (parent_prob_now is None or prob < parent_prob_now)
        keep_success = bool(passed and better)
        keep_avoid = bool(avoid_ok and worse)
        keep = keep_success or keep_avoid
        if keep_success:
            kept += 1
            kept_rules.append((float(score), name, copy.deepcopy(mutated)))
            try:
                preset_api.save(
                    name, request.model_dump(mode="json"),
                    note=f"条件探索会话 {sid}：{op_text}", score=score,
                    source=preset_api.preset_store.SOURCE_SEARCH,
                )
                # 四个描述量单独写一次：save 只接单分数，胜率 / 均盈 / 均亏 / 期望
                # 走 set_score 的 metrics（口径与条件列表页同一列）
                preset_api.set_score(
                    name, score,
                    prob=None if prob is None else round(float(prob) * 100, 2),
                    avg_win=None if result.get("avg_win") is None else round(result["avg_win"] * 100, 3),
                    avg_loss=None if result.get("avg_loss") is None else round(result["avg_loss"] * 100, 3),
                    expectancy=None if expectancy is None else round(float(expectancy) * 100, 3),
                    signals=result.get("signals"),
                )
            except Exception as exc:  # noqa: BLE001 - 存不进去只影响「留在库里」，历史里仍有记录
                _log(f"{name} 入库失败：{exc}")
            reason = f"保留：{op_text}"
        elif keep_avoid:
            kept += 1
            avoid_rules.append((float(prob), name, copy.deepcopy(mutated)))
            try:
                _save_avoid_condition(sid, name, request, op_text, result)
            except Exception as exc:  # noqa: BLE001 - 写不进回避目录只影响页面，历史里仍有记录
                _log(f"{name} 写入回避条件失败：{exc}")
            reason = f"保留（失败概率高）：{op_text}"
        elif passed and not better:
            reason = "分数不高于父条件"
        elif avoid_ok and not worse:
            reason = "失败概率不高于父条件"
        else:
            reason = "不合格（成功侧 / 失败侧门槛都未过）"

        explore.log_result(session_id=sid, name=name, parent=parent_name_now, op=op_text,
                           rule=mutated, result=result, kept=keep, reason=reason)
        searched += 1
        explore.update_session(sid, searched=searched, kept=kept, current_name=name,
                               current_score=score,
                               message=f"{name} 完成：{scoring.describe(result)}")
        _log(f"{name} {scoring.describe(result)} → {reason} {time.time() - t0:.0f}s")

    return 0


if __name__ == "__main__":
    sys.exit(main())
