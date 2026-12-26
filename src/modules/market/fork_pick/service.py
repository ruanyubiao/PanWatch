"""股票推荐：把「条件选股 + 模型预测 + 历史曲线对照」串成一份每日清单。

用户 2026-12-05 定的用法
----------------------
1. 用**合格条件**（p≥60%、n≥300、E>0，含人工保存和自动搜索产出的）选出列表 1；
2. 用**模型预测前 10%**（分位 ≥ 90）选出列表 2；
3. 取两个列表的**交集**；
4. 对交集里每只票，用它的近期形态生成一条条件，回放历史得出**评分**；
5. 按评分排序，存进 MySQL，每天一份、不许删。

为什么这么做（写下来免得以后当成随便凑的）
--------------------------------------
* 单看条件选股：条件本身的分数是**历史平均**，不区分今天这只票的具体形态。
* 单看模型：只有最头部一档有信息（实测），且是 20 日相对强弱，不判断方向。
* 两个都命中 = 「历史上这种选法赚钱」+「模型认为它未来 20 日靠前」，交集很小，
  再叠一层「今天这个形态在历史上出现过几次、后来怎么走」，才值得人工看。
* 所以这里的分数**沿用条件打分口径**（``fork_screen.scoring``），不新造第二套。

一条硬约束
----------
评分是拿生成的条件回放历史，所以必须先把行情面板载进来。4C4G 上一次只允许一个
推荐任务（和条件探索、历史曲线对照共用同一台机器），并发会 OOM 把 mysqld 带走。
"""

from __future__ import annotations

import datetime as _dt
import logging
import time
from typing import Any, Callable, Optional, Sequence

from ..fork_analog import features
from ..fork_infer.data import load_calendar, load_dataset, load_universe
from ..fork_predict import data as predict_data
from ..fork_screen import presets as preset_api
from ..fork_screen import scoring
from ..fork_screen.models import ScreenRequest
from ..fork_screen.repository import latest_trade_date
from . import store

logger = logging.getLogger(__name__)

#: 模型预测「有效区」的分位下限：实测只有最头部一档有正超额（详见 fork_predict）。
PRED_PERCENTILE_MIN = 90.0
#: 形态窗口：与历史曲线对照的默认值一致（30 个交易日）。
ANALOG_WINDOW = 30
#: 回放区间：最近 3 年（与 /analog 一致，4C4G 上再长不划算）。
LOOKBACK_YEARS = 3
MAX_EVAL_DAYS = 600


class PickError(Exception):
    """业务错误（API 层翻译成 400/409/503）。"""


def _today() -> _dt.date:
    return _dt.datetime.now().date()


def resolve_pick_date(requested: Optional[_dt.date]) -> _dt.date:
    """要跑哪一天的盘后。默认最近交易日。"""
    if requested is not None:
        return requested
    day = latest_trade_date()
    if day is None:
        raise PickError("行情库里没有数据")
    return day


def eligible_presets() -> list[dict[str, Any]]:
    """库里的合格条件（按档相对口径，2026-12-09）。

    判定走 :func:`preset_api.tiered_verdict` 的 ``admit``：相对本档基准 ≥ +2pp、
    n ≥ 300、E > 0。

    为什么不能用绝对 ``p ≥ 60%``：库里的条件是按分档口径入库的（小盘 p 只有
    53~58% 是正常的，因为小盘基准本身就有 52%）。用绝对线筛，会让这里返回空列表，
    股票推荐直接变成「每天没有票」，而且没有任何报错。

    没评分的条件**不参与**：没有证据的条件不该决定买什么。
    """
    rows = preset_api.list_all()
    out: list[dict[str, Any]] = []
    for row in rows:
        if not row.get("request"):
            continue
        verdict, _tier, _rel = preset_api.tiered_verdict(row)
        if verdict == "admit":
            out.append(row)
    return out


def collect_candidates(
    pick_date: _dt.date,
    presets: Sequence[dict[str, Any]],
    *,
    progress: Optional[Callable[[int, int], None]] = None,
) -> dict[str, dict[str, Any]]:
    """跑每个合格条件，聚合成 ``{symbol: {name, conditions:[名字...]}}``。

    单条条件失败**不中断整轮**：只跳过并记日志。条件库里一条坏规则不该让当天
    的推荐完全空掉 —— 那会让人以为「今天没有票」，而实际是有一条条件写坏了。
    """
    from ..fork_screen import service as screen_service

    hits: dict[str, dict[str, Any]] = {}
    total = len(presets)
    for index, preset in enumerate(presets, start=1):
        name = str(preset.get("name") or "")
        try:
            request = ScreenRequest.model_validate(preset["request"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("条件 %s 结构不合法，跳过：%s", name, exc)
            if progress:
                progress(index, total)
            continue
        try:
            body = screen_service.run_screen(request, asof=pick_date)
        except Exception as exc:  # noqa: BLE001
            logger.warning("条件 %s 选股失败，跳过：%s", name, exc)
            if progress:
                progress(index, total)
            continue
        for item in body.get("items") or []:
            symbol = str(item.get("c") or "").strip()
            if not symbol:
                continue
            slot = hits.setdefault(
                symbol, {"symbol": symbol, "name": item.get("n") or None, "conditions": []}
            )
            if name and name not in slot["conditions"]:
                slot["conditions"].append(name)
        if progress:
            progress(index, total)
    return hits


def predict_top(pick_date: _dt.date) -> dict[str, dict[str, Any]]:
    """模型预测里分位 ≥ 90 的那部分（列表 2）。取 ≤ pick_date 的最近一个预测日。

    预测日与 pick_date 不同是**正常情况**：预测在 17:00 同步后算，盘后任务在
    之后跑；遇到停更就退回上一个预测日，并把实际用了哪一天写进结果里。
    """
    dates = predict_data.available_dates(limit=240)
    usable = [
        str(row.get("trade_date"))
        for row in (dates.get("items") or dates.get("dates") or [])
        if row.get("trade_date") and _as_date(row.get("trade_date")) <= pick_date
    ]
    if not usable:
        return {}
    used = max(usable)  # ISO 日期字符串可以直接比大小
    payload = predict_data.load_scores(used)
    out: dict[str, dict[str, Any]] = {}
    for code, info in (payload.get("scores") or {}).items():
        # ``load_scores`` 的形态固定是 {code: {rank_no, pct}}
        rank, pct = info.get("rank_no"), info.get("pct")
        if pct is None or float(pct) < PRED_PERCENTILE_MIN:
            continue
        out[str(code)] = {
            "pred_rank": None if rank is None else int(rank),
            "pred_percentile": float(pct),
            "predict_date": used,
        }
    return out


def _as_date(raw: Any) -> _dt.date:
    if isinstance(raw, _dt.date):
        return raw
    return _dt.date.fromisoformat(str(raw)[:10])


def _load_panel(pick_date: _dt.date, markets: Sequence[str], include_st: bool):
    """载入行情面板（给 analog 回放用）。"""
    from ..api import fork_market

    conn = fork_market._connect()
    try:
        start = pick_date - _dt.timedelta(days=365 * LOOKBACK_YEARS)
        universe = load_universe(conn, markets, include_st)
        calendar = load_calendar(conn, start, pick_date)
        if not calendar:
            raise PickError(f"{pick_date} 之前没有可用的交易日")
        dataset = load_dataset(conn, universe, calendar)
    finally:
        conn.close()
    usable = scoring.usable_days(dataset)
    if not usable:
        raise PickError("面板里没有可评估的交易日（数据不足 20 日）")
    # 抽稀而不是截断：截断只会让结论反映最近几个月
    step = max(1, -(-len(usable) // MAX_EVAL_DAYS))
    return dataset, usable[::step]


def _bare(symbol: str) -> str:
    """去掉 sh/sz/bj 前缀。

    股票推荐清单里 symbol 是裸代码（``000926``），行情库 stock_daily 里是带前缀的
    （``sz000926``）—— 之前拿裸代码直接去查带前缀的字典，永远查不到，
    买入点 / 止损点 / 压力位三列一直是空的（用户 2026-12-17：「这两列还没有添加」）。
    """
    text = str(symbol or "")
    return text[2:] if text[:2].lower() in ("sh", "sz", "bj") else text


def entry_stop_map(day: _dt.date) -> dict[str, tuple[float, float, float]]:
    """买入点 / 止损点 / 压力位（股票推荐与回踩买点列表的「操作价位」三列）。

    口径（写在这里，免得以后两处各算一套）：
      * **买入点** = 当天收盘价（清单是盘后生成的，次日能拿到的最近参考价就是它）；
      * **止损点** = 近 20 个交易日最低价 × (1 − 2.5%)；
      * **压力位** = 近 20 个交易日最高价（真实价，加权不复权）——与止损点同一个 20 日窗口，
        对称的「上面那道天花板」，收盘站上去才算右侧确认。

    股票推荐不是回踩买点（没有「启动阳线开盘价」可当止损基准），所以用近 20 日
    低点当结构性止损位：跌破它说明这波形态已经走坏。回踩买点的止损点另有口径
    （回踩低点下方 2.5%），见 ``fork_pullback.rules``。
    """
    from ..api import fork_market

    conn = fork_market._connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT trade_date FROM stock_daily WHERE trade_date <= %s "
                "ORDER BY trade_date DESC LIMIT 20",
                (day,),
            )
            dates = [str(row["trade_date"]) for row in (cur.fetchall() or [])]
            if not dates:
                return {}
            first = min(dates)
            cur.execute(
                "SELECT symbol, close FROM stock_daily WHERE trade_date = %s", (day,)
            )
            closes = {str(r["symbol"]): float(r["close"]) for r in (cur.fetchall() or []) if r.get("close") is not None}
            cur.execute(
                "SELECT symbol, MIN(low) AS low20, MAX(high) AS high20 FROM stock_daily "
                "WHERE trade_date >= %s AND trade_date <= %s GROUP BY symbol",
                (first, day),
            )
            lows: dict[str, float] = {}
            highs: dict[str, float] = {}
            for r in (cur.fetchall() or []):
                if r.get("low20") is not None:
                    lows[str(r["symbol"])] = float(r["low20"])
                if r.get("high20") is not None:
                    highs[str(r["symbol"])] = float(r["high20"])
    finally:
        conn.close()
    out: dict[str, tuple[float, float, float]] = {}
    for symbol, close in closes.items():
        low20 = lows.get(symbol)
        if low20 is None or close <= 0:
            continue
        high20 = highs.get(symbol)
        out[_bare(symbol)] = (round(close, 3), round(low20 * 0.975, 2), round(high20, 2) if high20 else 0.0)
    return out


def _score_one(
    symbol: str, dataset: Any, days: Sequence[int], window: int, asof: Any = None
) -> Optional[dict[str, Any]]:
    """给一只票生成条件并回放打分。形态刻画失败返回 ``None``（不编一个分数）。

    ``asof`` 是「形态看到哪一天」：补跑历史日期时必须传当天，否则会拿最新
    一天的形态去生成条件（未来数据泄漏），历史清单的评分就不可信。
    """
    from ..fork_analog import service as analog_service

    try:
        if asof is None:
            series, _market, _error = analog_service.load_target_series(symbol)
        else:
            series, _market, _error = analog_service.load_target_series(symbol, asof)
    except Exception as exc:  # noqa: BLE001
        logger.info("%s 读取日线失败，跳过打分：%s", symbol, exc)
        return None
    try:
        generated = features.build_request(series, window)
    except Exception as exc:  # noqa: BLE001
        logger.info("%s 形态刻画失败，跳过打分：%s", symbol, exc)
        return None
    try:
        result = scoring.score_request(
            ScreenRequest.model_validate(generated.request), dataset, None, list(days)
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s 回放失败，跳过打分：%s", symbol, exc)
        return None
    # scoring 的 win_rate 是**小数**（0.5426），而这一列和页面都是百分数
    # （`pred_percentile` 同口径，页面 `${v.toFixed(1)}%`）。不乘 100 会写成
    # DECIMAL(6,1) 的 0.5，页面上显示「0.5%」（2026-12-06 实测踩到）。
    win = result.get("win_rate")
    return {
        "analog_score": result.get("score"),
        "analog_prob": None if win is None else round(float(win) * 100, 1),
        "analog_samples": result.get("signals"),
        "analog_rule": generated.request,
    }


def _score_many(symbols: Sequence[str], dataset: Any, days: Sequence[int], window: int,
                on_step: Optional[Callable[[str], None]] = None,
                asof: Any = None) -> dict[str, dict[str, Any]]:
    """批量打分：多条条件共用一次序列构建（``scoring.score_batch``）。

    逐条 ``score_request`` 每条都要重建一遍全市场序列 —— 12-14 那轮 81 只跑了
    2 小时 20 分。批量共用之后同样的 81 只只要几分钟，而且结果逐位相同（这是
    ``score_batch`` 的约定，有 A/B 与单测钉着）。批量失败自动退回逐条，不丢整轮。

    ``asof`` 传当天：补跑历史日期时形态必须截至那天（见 ``_score_one``）。
    """
    from ..fork_analog import service as analog_service

    prepared: list[tuple[str, Any, Any]] = []
    for index, symbol in enumerate(symbols, start=1):
        try:
            if asof is None:
                series, _market, _error = analog_service.load_target_series(symbol)
            else:
                series, _market, _error = analog_service.load_target_series(symbol, asof)
        except Exception as exc:  # noqa: BLE001
            logger.info("%s 读取日线失败，跳过打分：%s", symbol, exc)
            continue
        try:
            generated = features.build_request(series, window)
            req = ScreenRequest.model_validate(generated.request)
        except Exception as exc:  # noqa: BLE001
            logger.info("%s 形态刻画失败，跳过打分：%s", symbol, exc)
            continue
        prepared.append((symbol, req, generated.request))
        if on_step:
            on_step(f"生成条件 {index}/{len(symbols)} · {symbol}")

    out: dict[str, dict[str, Any]] = {}
    if not prepared:
        return out
    reqs = [item[1] for item in prepared]
    results: list[Optional[dict[str, Any]]]
    try:
        results = list(scoring.score_batch(reqs, dataset, list(days)))
    except Exception as exc:  # noqa: BLE001
        logger.warning("批量回放失败，退回逐条：%s", exc)
        results = []
        for req in reqs:
            try:
                results.append(scoring.score_request(req, dataset, None, list(days)))
            except Exception as inner:  # noqa: BLE001
                logger.warning("回放失败，跳过打分：%s", inner)
                results.append(None)
    if on_step:
        on_step(f"批量回放 {len(prepared)} 条条件")
    for (symbol, _req, raw_rule), result in zip(prepared, results):
        if not result:
            continue
        win = result.get("win_rate")
        out[symbol] = {
            "analog_score": result.get("score"),
            "analog_prob": None if win is None else round(float(win) * 100, 1),
            "analog_samples": result.get("signals"),
            "analog_rule": raw_rule,
        }
    return out


def run(
    pick_date: Optional[_dt.date] = None,
    *,
    window: int = ANALOG_WINDOW,
    progress: Optional[Callable[[str, Any], None]] = None,
) -> dict[str, Any]:
    """完整跑一次推荐（同步，几十秒到十几分钟）。返回统计摘要。"""
    day = resolve_pick_date(pick_date)
    st = store.PickStore()
    st.ensure_schema()

    presets = eligible_presets()
    if not presets:
        st.start_run(day)
        st.finish_run(_last_run_id(st, day), store.RUN_DONE, message="没有合格条件，未生成")
        return {"pick_date": str(day), "reason": "no_eligible_preset", "picked": 0}

    run_id = st.start_run(day)
    began = time.perf_counter()
    try:
        if progress:
            progress("screen", f"跑 {len(presets)} 条合格条件")

        def _screen_progress(done: int, total: int) -> None:
            if progress:
                progress("screen", f"条件 {done}/{total}")

        hits = collect_candidates(day, presets, progress=_screen_progress)

        if progress:
            progress("predict", "取模型预测前 10%")
        top = predict_top(day)

        both = {symbol: hits[symbol] for symbol in hits.keys() & top.keys()}
        if not both:
            st.finish_run(
                run_id, store.RUN_DONE,
                candidates=len(hits),
                picked=0,
                message=f"条件命中 {len(hits)} 只、模型前 10% {len(top)} 只，交集为空",
            )
            return {
                "pick_date": str(day),
                "presets": len(presets),
                "cond_hits": len(hits),
                "pred_top": len(top),
                "picked": 0,
            }

        if progress:
            progress("panel", f"交集 {len(both)} 只，载入行情面板")
        dataset, days = _load_panel(day, ("sh", "sz", "cyb", "kcb"), False)

        symbols = sorted(both)
        scored_map = _score_many(
            symbols, dataset, days, window,
            on_step=(lambda msg: progress("score", msg)) if progress else None,
            asof=day,
        )
        items: list[dict[str, Any]] = []
        for symbol in symbols:
            slot = both[symbol]
            merged = {
                "symbol": symbol,
                "name": slot.get("name"),
                "conditions": slot.get("conditions") or [],
                "cond_count": len(slot.get("conditions") or []),
                **top[symbol],
            }
            scored = scored_map.get(symbol)
            if scored:
                merged.update(scored)
            items.append(merged)

        # 买入点 / 止损点（用户 2026-12-17 第 4 条：列表新增两列）
        try:
            levels = entry_stop_map(day)
        except Exception as exc:  # noqa: BLE001 - 取不到价位不该让整轮没清单
            logger.warning("取买入点/止损点失败，本次留空：%s", exc)
            levels = {}
        for item in items:
            pair = levels.get(_bare(item["symbol"]))
            if pair:
                item["entry_price"], item["stop_price"], item["resist_price"] = pair

        # 有分的排前面（分高的在前），没分的按条件数、预测名次兜底
        items.sort(
            key=lambda item: (
                item.get("analog_score") is None,
                -(item.get("analog_score") or 0.0),
                item.get("pred_rank") or 10 ** 9,
                item["symbol"],
            )
        )
        st.replace_day(day, items)
        elapsed = round(time.perf_counter() - began, 1)
        st.finish_run(
            run_id, store.RUN_DONE, candidates=len(hits), picked=len(items),
            message=f"耗时 {elapsed}s",
        )
        return {
            "pick_date": str(day),
            "presets": len(presets),
            "cond_hits": len(hits),
            "pred_top": len(top),
            "picked": len(items),
            "elapsed": elapsed,
        }
    except Exception as exc:  # noqa: BLE001
        st.finish_run(run_id, store.RUN_FAILED, message=str(exc)[:480])
        raise


def _last_run_id(st: store.PickStore, day: _dt.date) -> int:
    row = st.run_of(day)
    if not row:
        raise PickError("运行记录丢失")
    return int(row["id"])


def day_view(day: Optional[_dt.date] = None) -> dict[str, Any]:
    """某一天的清单（默认最新一天）。页面右栏用。"""
    st = store.PickStore()
    st.ensure_schema()
    target = day or st.latest_date()
    if target is None:
        return {"pick_date": None, "items": [], "run": None}
    return {
        "pick_date": str(target),
        "items": st.day_items(target),
        "run": _public_run(st.run_of(target)),
    }


def dates_view(limit: int = 120) -> dict[str, Any]:
    st = store.PickStore()
    st.ensure_schema()
    rows = st.available_dates(limit=limit)
    return {
        "items": [
            {
                "pick_date": str(row["pick_date"]),
                "total": int(row.get("total") or 0),
                "avg_score": None if row.get("avg_score") is None else float(row["avg_score"]),
            }
            for row in rows
        ]
    }


def _public_run(row: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not row:
        return None
    out = dict(row)
    for key in ("pick_date", "started_at", "finished_at"):
        value = out.get(key)
        if isinstance(value, _dt.datetime):
            out[key] = value.isoformat(timespec="seconds")
        elif isinstance(value, _dt.date):
            out[key] = str(value)
    return out


__all__ = [
    "PickError",
    "collect_candidates",
    "dates_view",
    "day_view",
    "eligible_presets",
    "predict_top",
    "resolve_pick_date",
    "run",
]
