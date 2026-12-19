"""``panwatch.rally_event`` 表的读写（大涨起涨点）。

为什么单独一个库连接：行情在 ``stock`` 库（只读账号），事件表在 ``panwatch`` 库
（可写账号）。两个库两个账号，混用一个会直接权限报错，所以这里独立一份配置。
"""

from __future__ import annotations

import datetime as _dt
import os
from typing import Any, Optional

TABLE = "rally_event"

#: 起涨前回撤分档的门槛（百分数，负数）。深跌反弹 / 中跌启动 / 浅跌启动。
#: 这三个名字和阈值是 2026-12-08 那轮对照实测的产物：深跌反弹组是三类里
#: 唯一形态可被刻画的（同档内胜率比浅跌高 7~11pp），所以页面默认深跌优先。
DD_DEEP_MAX = -30.0
DD_MID_MAX = -15.0

#: 分档 -> WHERE 片段。全部是常量，不含任何入参拼接。
DD_BUCKETS = {
    "deep": f"pre_dd_pct IS NOT NULL AND pre_dd_pct <= {DD_DEEP_MAX}",
    "mid": (
        f"pre_dd_pct IS NOT NULL AND pre_dd_pct > {DD_DEEP_MAX} "
        f"AND pre_dd_pct <= {DD_MID_MAX}"
    ),
    "shallow": f"pre_dd_pct IS NOT NULL AND pre_dd_pct > {DD_MID_MAX}",
    "unknown": "pre_dd_pct IS NULL",
}

#: 排序用：把分档排成一个序号（深跌 0 → 未知 3）。
_DD_RANK_SQL = (
    "CASE WHEN pre_dd_pct IS NULL THEN 3 "
    f"WHEN pre_dd_pct <= {DD_DEEP_MAX} THEN 0 "
    f"WHEN pre_dd_pct <= {DD_MID_MAX} THEN 1 ELSE 2 END"
)

#: 允许排序的列（白名单 —— 排序字段是拼进 SQL 的，不能直接吃前端入参）。
#: 值可以是列名，也可以是固定表达式（如分档序号），都不是前端传入的字符串。
SORT_COLUMNS = {
    "gain_pct": "gain_pct",
    "max_gain_pct": "max_gain_pct",
    "start_date": "start_date",
    "peak_date": "peak_date",
    "days": "days",
    "days_to_50": "days_to_50",
    "pre_dd_pct": "pre_dd_pct",
    "max_dd_pct": "max_dd_pct",
    "halt_days": "halt_days",
    "score": "cond_score",
    "symbol": "symbol",
    "dd_bucket": _DD_RANK_SQL,
}

#: 同一分档内部怎么排。按分档排的时候，档内必须按涨幅降序，
#: 否则「深跌反弹」第一屏看到的是随机几只，看不出这批票强在哪。
SORT_TIEBREAK = {
    "dd_bucket": "gain_pct DESC",
}


def dd_bucket(pre_dd_pct: float | None) -> str | None:
    """起涨前回撤 -> 分档 key（``deep`` / ``mid`` / ``shallow`` / ``None``）。"""
    if pre_dd_pct is None:
        return None
    if pre_dd_pct <= DD_DEEP_MAX:
        return "deep"
    if pre_dd_pct <= DD_MID_MAX:
        return "mid"
    return "shallow"


class RallyStoreError(RuntimeError):
    """事件表不可用（未配置 / 连接失败 / 表不存在）。"""


def _config() -> dict[str, Any]:
    keys = ("PRESET_DB_HOST", "PRESET_DB_USER", "PRESET_DB_PASSWORD")
    missing = [key for key in keys if not os.environ.get(key)]
    if missing:
        raise RallyStoreError(f"未配置事件库（缺 {', '.join(missing)}）")
    return {
        "host": os.environ["PRESET_DB_HOST"],
        "port": int(os.environ.get("PRESET_DB_PORT") or 3306),
        "user": os.environ["PRESET_DB_USER"],
        "password": os.environ["PRESET_DB_PASSWORD"],
        "database": os.environ.get("PRESET_DB_NAME", "panwatch"),
    }


def _connect():
    try:
        import pymysql
        from pymysql.cursors import DictCursor
    except ImportError as exc:  # pragma: no cover
        raise RallyStoreError("缺少 pymysql") from exc
    try:
        return pymysql.connect(
            charset="utf8mb4",
            cursorclass=DictCursor,
            autocommit=True,
            connect_timeout=5,
            read_timeout=30,
            **_config(),
        )
    except Exception as exc:  # noqa: BLE001
        raise RallyStoreError(f"连接事件库失败：{exc}") from exc


def _as_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.strftime("%Y-%m-%d")
    return str(value)[:10]


def _as_float(value: Any, ndigits: int = 2) -> Optional[float]:
    if value is None:
        return None
    try:
        return round(float(value), ndigits)
    except (TypeError, ValueError):
        return None


def _row(row: dict[str, Any], *, detail: bool = False) -> dict[str, Any]:
    out = {
        "id": int(row["id"]),
        "symbol": row.get("symbol"),
        "code": row.get("code"),
        "name": row.get("name") or "",
        "start_date": _as_date(row.get("start_date")),
        "peak_date": _as_date(row.get("peak_date")),
        "days": int(row.get("days") or 0),
        "days_to_50": row.get("days_to_50"),
        "pre_dd_pct": _as_float(row.get("pre_dd_pct")),
        "dd_bucket": dd_bucket(_as_float(row.get("pre_dd_pct"))),
        "max_dd_pct": _as_float(row.get("max_dd_pct")),
        "buyable": None if row.get("buyable") is None else bool(int(row["buyable"])),
        "halt_days": None if row.get("halt_days") is None else int(row["halt_days"]),
        "gain_pct": _as_float(row.get("gain_pct")),
        "max_gain_pct": _as_float(row.get("max_gain_pct")),
        "tier": row.get("tier"),
        "cap_yi": _as_float(row.get("cap_yi")),
        "status": row.get("cond_status") or "pending",
        "score": _as_float(row.get("cond_score"), 1),
        "prob": _as_float(row.get("cond_prob")),
        "avg_win": _as_float(row.get("cond_avg_win")),
        "avg_loss": _as_float(row.get("cond_avg_loss")),
        "expectancy": _as_float(row.get("cond_expect")),
        "samples": row.get("cond_samples"),
        "message": row.get("cond_msg"),
        "scored_at": _as_date(row.get("scored_at")),
    }
    if detail:
        out["condition"] = row.get("cond_json")
        out["window_days"] = row.get("window_days")
    return out


_WHERE = "1=1"


def list_events(
    *,
    page: int = 1,
    size: int = 50,
    sort: str = "dd_bucket",
    order: str = "asc",
    tier: str | None = None,
    min_gain: float | None = None,
    max_gain: float | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    status: str | None = None,
    max_d50: int | None = None,
    buyable_only: bool = False,
    dd: str | None = None,
) -> dict[str, Any]:
    column = SORT_COLUMNS.get(sort, "start_date")
    direction = "ASC" if str(order).lower() == "asc" else "DESC"
    tie = SORT_TIEBREAK.get(sort) or f"id {direction}"
    clauses = [_WHERE]
    params: list[Any] = []
    if dd:
        frag = DD_BUCKETS.get(dd)
        if frag is None:
            raise ValueError(f"不支持的回撤分档：{dd}")
        clauses.append(f"({frag})")
    if tier:
        clauses.append("tier = %s")
        params.append(tier)
    if min_gain is not None:
        clauses.append("gain_pct >= %s")
        params.append(float(min_gain))
    if max_gain is not None:
        clauses.append("gain_pct <= %s")
        params.append(float(max_gain))
    if date_from:
        clauses.append("start_date >= %s")
        params.append(date_from)
    if date_to:
        clauses.append("start_date <= %s")
        params.append(date_to)
    if status == "scored":
        clauses.append("cond_status = 'done'")
    elif status == "pending":
        clauses.append("cond_status <> 'done'")
    if max_d50 is not None:
        clauses.append("days_to_50 IS NOT NULL AND days_to_50 <= %s")
        params.append(int(max_d50))
    if buyable_only:
        # 「买得进」= 不是一字板 **且** 这段里没停牌。两个是不同的事，一起挡才可用。
        clauses.append("buyable = 1 AND (halt_days IS NULL OR halt_days = 0)")
    where = " AND ".join(clauses)

    size = max(1, min(int(size), 200))
    page = max(1, int(page))
    offset = (page - 1) * size

    conn = _connect()
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"SELECT COUNT(*) AS n FROM `{TABLE}` WHERE {where}", tuple(params))
            total = int((cursor.fetchone() or {}).get("n") or 0)
            cursor.execute(
                f"SELECT * FROM `{TABLE}` WHERE {where} "
                f"ORDER BY {column} {direction}, {tie} LIMIT %s OFFSET %s",
                tuple(params) + (size, offset),
            )
            rows = cursor.fetchall() or []
    finally:
        conn.close()
    return {
        "items": [_row(row) for row in rows],
        "total": total,
        "page": page,
        "size": size,
        "pages": max(1, (total + size - 1) // size),
    }


def get_event(event_id: int) -> dict[str, Any] | None:
    conn = _connect()
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"SELECT * FROM `{TABLE}` WHERE id = %s", (int(event_id),))
            row = cursor.fetchone()
    finally:
        conn.close()
    return None if not row else _row(row, detail=True)


def stats() -> dict[str, Any]:
    """页面顶部那几个计数：总事件、已评分、各档条数。"""
    conn = _connect()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"SELECT COUNT(*) AS total, "
                f"SUM(cond_status = 'done') AS scored, "
                f"SUM(cond_status = 'failed') AS failed FROM `{TABLE}`"
            )
            row = cursor.fetchone() or {}
            cursor.execute(
                f"SELECT tier, COUNT(*) AS n FROM `{TABLE}` GROUP BY tier ORDER BY tier"
            )
            tiers = [{"tier": r.get("tier"), "count": int(r.get("n") or 0)} for r in cursor.fetchall() or []]
            cursor.execute(
                f"SELECT {_DD_RANK_SQL} AS rank_no, COUNT(*) AS n "
                f"FROM `{TABLE}` GROUP BY rank_no ORDER BY rank_no"
            )
            keys = ("deep", "mid", "shallow", "unknown")
            buckets = [
                {"bucket": keys[int(r.get("rank_no") or 0)], "count": int(r.get("n") or 0)}
                for r in cursor.fetchall() or []
            ]
    finally:
        conn.close()
    return {
        "total": int(row.get("total") or 0),
        "scored": int(row.get("scored") or 0),
        "failed": int(row.get("failed") or 0),
        "tiers": tiers,
        "buckets": buckets,
    }


def pending(limit: int = 50, *, order: str = "gain") -> list[dict[str, Any]]:
    """取待评分的队列（worker 用）。

    默认顺序不是「涨幅最大优先」，而是「能买进 + 涨得快」优先：
    按涨幅降序会把重组复牌连拉一字板的历史怪物排在最前面（实测前 11 条全是
    2005–2014 年停牌千日复牌的 900%~1600%），它们买不进、形态也不可学，
    占掉整晚的算力却给不出能用的条件。所以：

    1. ``buyable=1``（谷底次日不是一字板）优先；
    2. ``days_to_50<=60``（60 日内涨够）优先，慢牛排后面；
    3. 同样快慢的，涨得快的先算，最后用 id 兜住顺序稳定。
    """
    column = "gain_pct" if order == "gain" else "start_date"
    conn = _connect()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"SELECT * FROM `{TABLE}` WHERE cond_status = 'pending' "
                f"ORDER BY (buyable IS NULL OR buyable = 0), "
                f"(days_to_50 IS NULL OR days_to_50 > 60), "
                f"days_to_50, {column} DESC, id LIMIT %s",
                (max(1, int(limit)),),
            )
            rows = cursor.fetchall() or []
    finally:
        conn.close()
    return [_row(row, detail=True) for row in rows]


def by_ids(ids: list[int]) -> list[dict[str, Any]]:
    """按 id 取事件（页面上的「立即评分」用）。"""
    if not ids:
        return []
    marks = ",".join(["%s"] * len(ids))
    conn = _connect()
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"SELECT * FROM `{TABLE}` WHERE id IN ({marks})", tuple(int(i) for i in ids))
            rows = cursor.fetchall() or []
    finally:
        conn.close()
    return [_row(row, detail=True) for row in rows]


def mark(event_id: int, *, status: str, result: dict[str, Any] | None = None,
         message: str | None = None) -> None:
    import json

    fields = ["cond_status = %s", "cond_msg = %s", "scored_at = NOW()"]
    params: list[Any] = [status, (message or "")[:255]]
    if result:
        fields += [
            "cond_json = %s",
            "cond_score = %s",
            "cond_prob = %s",
            "cond_avg_win = %s",
            "cond_avg_loss = %s",
            "cond_expect = %s",
            "cond_samples = %s",
            "window_days = %s",
        ]
        params += [
            json.dumps(result["request"], ensure_ascii=False),
            result.get("score"),
            result.get("prob"),
            result.get("avg_win"),
            result.get("avg_loss"),
            result.get("expectancy"),
            result.get("samples"),
            result.get("window"),
        ]
    params.append(int(event_id))
    conn = _connect()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"UPDATE `{TABLE}` SET {', '.join(fields)} WHERE id = %s", tuple(params)
            )
    finally:
        conn.close()
