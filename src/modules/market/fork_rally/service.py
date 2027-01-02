"""大涨事件 → 条件 → 评分。

一条事件（``rally_event`` 的一行）要做三件事：
1. 用**起涨点之前**的窗口生成条件（``fork_analog.features``，与历史曲线对照同一份实现）；
2. 在四个市场的历史面板上回放这条条件，得到 p / W / L / E / S；
3. 结果回写同一行。

为什么必须批量：一次面板载入 3~5 分钟、一条条件回放 6 秒。逐条起进程的话
每条都要重新载面板，一万条事件要跑几个月。批量版把面板载入摊到整批上，
这是这个功能能跑起来的唯一前提。
"""

from __future__ import annotations

import datetime as _dt
import math
from typing import Any, Iterable, Sequence

from ..fork_analog import features
from ..fork_analog.features import AnalogFeatureError
from . import store

#: 生成条件用的窗口（交易日）。与 /analog 默认值一致，便于两处分数可比。
WINDOW_DEFAULT = 30

#: 回放区间（年）：与 /analog 一致，默认 3 年
YEARS_DEFAULT = 3

#: 评估日上限（抽稀而不是截断）：一天不做限制会让单条回放从 6 秒涨到几分钟
MAX_DAYS_DEFAULT = 400

MARKETS_DEFAULT = ("sh", "sz", "cyb", "kcb")


class RallyError(RuntimeError):
    """生成或评分失败（会写进 ``cond_msg``，不抛给用户）。"""


def _load_series_asof(symbol: str, asof: _dt.date, window: int):
    """读 ``symbol`` 到 ``asof`` 为止的日线，返回 ``StockSeries``。

    只读 ``window + 预热`` 根：条件只用到最近 ``window`` 根，均线最多回看 20 根，
    多读无益，而读完 35 年（8000 根）在批量场景里是纯浪费。
    """
    from ..api import fork_market
    from ..fork_analog.service import _EXTRA_COLUMNS, _WARMUP_BARS
    from ..fork_screen.evaluator import build_series
    from ..fork_screen.repository import _tuple_cursor, bars_sql, extras_select

    need = int(window) + int(_WARMUP_BARS)
    start = asof - _dt.timedelta(days=int(need * 2.2) + 40)
    columns = extras_select(_EXTRA_COLUMNS)
    conn = fork_market._connect()
    try:
        with _tuple_cursor(conn) as cursor:
            cursor.execute(
                bars_sql(_EXTRA_COLUMNS),
                {"symbols": (symbol,), "start": start, "asof": asof},
            )
            rows = [tuple(row[1:]) for row in cursor.fetchall() or []]
    finally:
        conn.close()
    if not rows:
        raise RallyError(f"{symbol} 在 {asof} 之前没有日线")
    series = build_series(symbol, rows, columns)
    if series is None or not series.bars:
        raise RallyError(f"{symbol} 的日线全部无效")
    return series


def build_condition(event: dict[str, Any], window: int = WINDOW_DEFAULT) -> dict[str, Any]:
    """给一条事件生成条件。用起涨点**当天收盘**为数据截至（收盘后可知，不算穿越）。"""
    start = _dt.date.fromisoformat(str(event["start_date"]))
    series = _load_series_asof(str(event["symbol"]), start, window)
    generated = features.build_request(series, window)
    return {
        "request": generated.request,
        "window": generated.window,
        "asof": generated.asof.isoformat(),
        "values": generated.values,
        "tier": generated.tier,
        "skipped": generated.skipped,
    }


def _merge(parts: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """把四个市场的聚合结果合并成一个。

    ``scoring`` 只回聚合量（胜率/均盈/均亏），不回原始收益明细。这里用
    ``n × avg`` 反推加权和再合并 —— 聚合量是 5 位小数的四舍五入值，合并后的
    误差在 1e-5 量级，对一位小数的分数没有影响。
    """
    wins = sum(int(part.get("wins") or 0) for part in parts)
    resolved = sum(int(part.get("resolved") or 0) for part in parts)
    signals = sum(int(part.get("signals") or 0) for part in parts)
    win_sum = 0.0
    loss_sum = 0.0
    for part in parts:
        part_wins = int(part.get("wins") or 0)
        part_resolved = int(part.get("resolved") or 0)
        part_losses = part_resolved - part_wins
        if part_wins and part.get("avg_win") is not None:
            win_sum += float(part["avg_win"]) * part_wins
        if part_losses and part.get("avg_loss") is not None:
            loss_sum += float(part["avg_loss"]) * part_losses
    losses = resolved - wins
    if resolved == 0:
        return {"samples": signals, "resolved": 0, "prob": None,
                "avg_win": None, "avg_loss": None, "expectancy": None, "score": None}
    prob = wins / resolved
    avg_win = (win_sum / wins * 100.0) if wins else None
    avg_loss = (loss_sum / losses * 100.0) if losses else None
    if avg_win is None or avg_loss is None:
        expectancy = None
        score = None
    else:
        expectancy = prob * avg_win - (1.0 - prob) * avg_loss
        score = round(expectancy * 10.0, 1)
    return {
        "samples": signals,
        "resolved": resolved,
        "prob": round(prob * 100.0, 2),
        "avg_win": None if avg_win is None else round(avg_win, 2),
        "avg_loss": None if avg_loss is None else round(avg_loss, 2),
        "expectancy": None if expectancy is None else round(expectancy, 2),
        "score": score,
    }


def score_batch(
    events: Sequence[dict[str, Any]],
    *,
    window: int = WINDOW_DEFAULT,
    years: int = YEARS_DEFAULT,
    max_days: int = MAX_DAYS_DEFAULT,
    markets: Iterable[str] = MARKETS_DEFAULT,
    progress: Any = None,
) -> dict[int, dict[str, Any]]:
    """批量评分。返回 ``{event_id: 结果}``；失败的条目结果里带 ``error``。

    面板按市场载入一次，整批共用 —— 这是「一万条事件可跑」与「跑几个月」的
    分界线。载入失败会让整批失败，所以调用方要按批处理（每批 50~200 条）。
    """
    from ..api import fork_market
    from ..fork_infer.data import load_calendar, load_dataset, load_universe
    from ..fork_screen import scoring
    from ..fork_screen.models import ScreenRequest

    prepared: dict[int, dict[str, Any]] = {}
    for event in events:
        try:
            prepared[int(event["id"])] = build_condition(event, window)
        except (RallyError, AnalogFeatureError) as exc:
            prepared[int(event["id"])] = {"error": f"生成条件失败：{exc}"}
        except Exception as exc:  # noqa: BLE001
            prepared[int(event["id"])] = {"error": f"生成条件失败：{exc}"}

    usable_events = {key: value for key, value in prepared.items() if "error" not in value}
    if not usable_events:
        return prepared

    parts: dict[int, list[dict[str, Any]]] = {key: [] for key in usable_events}

    for market in markets:
        conn = fork_market._connect()
        try:
            asof = max(
                _dt.date.fromisoformat(value["asof"]) for value in usable_events.values()
            )
            start = asof - _dt.timedelta(days=365 * max(1, years))
            universe = load_universe(conn, [market], False)
            calendar = load_calendar(conn, start, asof)
            if not universe or not calendar:
                continue
            dataset = load_dataset(conn, universe, calendar)
        finally:
            conn.close()

        usable_days = scoring.usable_days(dataset)
        if not usable_days:
            continue
        skip = max(1, math.ceil(len(usable_days) / max(1, max_days)))
        days = usable_days[::skip]

        for key, value in usable_events.items():
            request_payload = dict(value["request"])
            request_payload["markets"] = [market]
            try:
                request = ScreenRequest.model_validate(request_payload)
                result = scoring.score_request(request, dataset, None, days)
            except Exception as exc:  # noqa: BLE001
                parts[key].append({"error": str(exc)})
                continue
            parts[key].append(result)
            if progress is not None:
                progress(market, key, result)

    out: dict[int, dict[str, Any]] = {}
    for key, value in prepared.items():
        if "error" in value:
            out[key] = value
            continue
        collected = [part for part in parts.get(key, []) if "error" not in part]
        if not collected:
            out[key] = {**value, "error": "回放没有产出（市场面板为空）"}
            continue
        merged = _merge(collected)
        out[key] = {**value, **merged}
    return out


def score_one(event: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    """单条评分（页面上的「立即评分」按钮用）。"""
    result = score_batch([event], **kwargs)
    return result[int(event["id"])]


def score_pending(
    limit: int = 100,
    *,
    batch: int = 50,
    window: int = WINDOW_DEFAULT,
    years: int = YEARS_DEFAULT,
    max_days: int = MAX_DAYS_DEFAULT,
) -> dict[str, Any]:
    """worker 入口：取 ``limit`` 条待评分事件，分批跑，逐条回写。"""
    rows = store.pending(limit, order="gain")
    done = 0
    failed = 0
    for offset in range(0, len(rows), max(1, batch)):
        chunk = rows[offset: offset + batch]
        results = score_batch(chunk, window=window, years=years, max_days=max_days)
        for event in chunk:
            key = int(event["id"])
            result = results.get(key) or {"error": "没有结果"}
            if "error" in result:
                store.mark(key, status="failed", message=str(result["error"]))
                failed += 1
                continue
            if result.get("score") is None:
                store.mark(key, status="failed", message="样本为空（回放没有命中）")
                failed += 1
                continue
            store.mark(
                key,
                status="done",
                result={
                    "request": result["request"],
                    "window": result["window"],
                    "score": result.get("score"),
                    "prob": result.get("prob"),
                    "avg_win": result.get("avg_win"),
                    "avg_loss": result.get("avg_loss"),
                    "expectancy": result.get("expectancy"),
                    "samples": result.get("samples"),
                },
            )
            done += 1
    return {"picked": len(rows), "done": done, "failed": failed}
