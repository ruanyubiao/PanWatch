"""把「取数 → 模型写解释 → 数字校验 → 落库」串起来（大盘复盘）。

与「深度分析2」的差别
--------------------
那份是逐票、进队列、可排队多份；复盘是**每天一份**、19:00 一次，所以不排队，
只用一把进程内锁保证同一时刻不并发（19:00 的 cron 每 10 分钟重试一次，重叠时第二次直接跳过）。

模型仍然走 PanWatch 自己那份配置（``get_configured_failover_client``），不读任何 DSA 的
env / config；没配置模型时**不兜底、不编**，结构化数字照样落库，叙述留空并写明原因。
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging
import threading
from typing import Any, Optional

from . import data as data_mod
from . import narrative as narrative_mod
from . import store

logger = logging.getLogger(__name__)

#: 同一时刻只允许一份复盘在跑（19:00 cron 的重试不会叠着跑）
_RUN_LOCK = threading.Lock()


def _today() -> _dt.date:
    return _dt.date.today()


def resolve_day(raw: Optional[str] = None) -> _dt.date:
    """``None`` → 最近一个交易日；也接受 ``2026-11-27``。"""
    if not raw:
        day = data_mod.last_trading_day()
        if day is None:
            raise data_mod.ReviewDataUnavailable("行情库里没有交易日")
        return day
    return _dt.date.fromisoformat(raw)


def _call_model(
    structured: dict[str, Any], *, db: Any, model_id: Optional[int]
) -> tuple[dict[str, Any], dict[str, list[str]], Optional[str], Optional[str]]:
    """返回 (叙述, 丢弃登记, 模型名, 失败原因)。模型不可用不抛，交给调用方落「未生成」。"""
    from src.platform.ai.ai_failover import get_configured_failover_client

    try:
        client = get_configured_failover_client(db, model_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("大盘复盘：取不到已配置的模型：%s", exc)
        return narrative_mod.empty_narrative(), {}, None, f"未配置可用模型：{exc}"

    user_prompt = narrative_mod.build_user_prompt(structured)

    label = getattr(client, "used_model_label", None) or getattr(client, "model", None)

    async def _ask(extra: str = "") -> str:
        return await client.chat(
            narrative_mod.SYSTEM_PROMPT, user_prompt + extra, temperature=0.3
        )

    async def _ask_with_retry() -> tuple[dict[str, Any], dict[str, list[str]]]:
        """两次调用必须在**同一个事件循环**里：客户端的连接池绑定在第一个 loop 上，
        第二次 ``asyncio.run`` 会直接报 ``Event loop is closed``（实测踩过）。"""
        parsed = narrative_mod.parse(await _ask())
        parsed, dropped = narrative_mod.validate(parsed, structured)
        if not dropped:
            return parsed, dropped
        logger.warning("大盘复盘：数字对不上，带清单重生成一次：%s", dropped)
        retried, dropped2 = narrative_mod.validate(
            narrative_mod.parse(await _ask(narrative_mod.retry_hint(dropped))), structured
        )
        for key in narrative_mod._FIELDS:
            if parsed.get(key) is None and retried.get(key):
                parsed[key] = retried[key]
        for key in ("plan", "invalidators"):
            if not parsed.get(key) and retried.get(key):
                parsed[key] = retried[key]
        return parsed, dropped2

    try:
        parsed, dropped = asyncio.run(_ask_with_retry())
    except Exception as exc:  # noqa: BLE001
        logger.warning("大盘复盘：模型调用/解析失败：%s", exc)
        return narrative_mod.empty_narrative(), {}, label, f"模型调用失败：{exc}"
    return parsed, dropped, label, None


def _execute(
    day: _dt.date,
    *,
    model_id: Optional[int] = None,
    backfill: bool = False,
    review_id: Optional[int] = None,
) -> dict[str, Any]:
    """真正干活的那一段：run_sync 与后台线程共用，保证只有一条记录。"""
    store.init()
    kind = "skeleton" if backfill else "ai"
    if review_id is None:
        review_id = store.create(day.isoformat(), kind)
    try:
        structured = data_mod.build(day, today=_today(), with_sectors=not backfill)
    except Exception as exc:  # noqa: BLE001
        store.fail(review_id, str(exc))
        raise

    payload: dict[str, Any] = {
        "trade_date": day.isoformat(),
        "structured": structured,
        "narrative": None,
        "numbers_dropped": {},
        "ai_error": None,
        "kind": kind,
    }
    model_label: Optional[str] = None

    if backfill:
        payload["ai_error"] = "回补只含数字骨架，不含模型叙述"
    else:
        db = None
        try:
            from src.platform.persistence.database import SessionLocal

            db = SessionLocal()
            narrative, dropped, model_label, error = _call_model(
                structured, db=db, model_id=model_id
            )
            payload["narrative"] = narrative
            payload["numbers_dropped"] = dropped
            payload["ai_error"] = error
            if not any(narrative.get(k) for k in narrative_mod._FIELDS):
                payload["ai_error"] = error or "模型没有产出可用叙述"
        except Exception as exc:  # noqa: BLE001
            logger.exception("大盘复盘：叙述阶段异常")
            payload["ai_error"] = f"叙述阶段异常：{exc}"
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:  # noqa: BLE001
                    pass

    store.finish(review_id, payload, model_label)
    return {"id": review_id, "trade_date": day.isoformat(), "status": "done", "kind": kind}


def run_sync(
    day: Optional[_dt.date] = None,
    *,
    model_id: Optional[int] = None,
    backfill: bool = False,
) -> dict[str, Any]:
    """同步跑一天。``backfill=True`` 时只算数字骨架、不调模型（用户 Q7 的口径 A）。"""
    day = day or resolve_day()
    if not _RUN_LOCK.acquire(timeout=600 if not backfill else 120):
        raise RuntimeError("已有一份复盘在生成，稍后再试")
    try:
        return _execute(day, model_id=model_id, backfill=backfill)
    finally:
        _RUN_LOCK.release()


def _worker(day: _dt.date, model_id: Optional[int], review_id: int) -> None:
    try:
        if not _RUN_LOCK.acquire(timeout=600):
            store.fail(review_id, "已有一份复盘在生成，本次跳过")
            return
        try:
            _execute(day, model_id=model_id, review_id=review_id)
        finally:
            _RUN_LOCK.release()
    except Exception as exc:  # noqa: BLE001
        logger.warning("大盘复盘后台任务失败：%s", exc)
        store.fail(review_id, str(exc))


def start(day: Optional[str] = None, *, model_id: Optional[int] = None) -> dict[str, Any]:
    """后台跑一天（页面「重跑」按钮 / 19:00 定时用）。已有 running 时复用它，不重复烧 token。"""
    target = resolve_day(day)
    store.init()
    existing = store.running()
    if existing:
        return {
            "id": existing["id"],
            "trade_date": existing["trade_date"],
            "status": "running",
            "reused": True,
        }
    review_id = store.create(target.isoformat(), "ai")
    threading.Thread(
        target=_worker, args=(target, model_id, review_id), name="market-review", daemon=True
    ).start()
    return {"id": review_id, "trade_date": target.isoformat(), "status": "running", "reused": False}


def ensure_started() -> None:
    """服务启动：把上一个进程遗留的 running 标为失败（否则它会一直挡住新的生成）。"""
    try:
        count = store.recover_stale()
        if count:
            logger.info("大盘复盘：%s 条遗留的 running 已标记为中断", count)
    except Exception as exc:  # noqa: BLE001
        logger.warning("大盘复盘：启动清理失败：%s", exc)


def backfill(days: int = 60) -> dict[str, Any]:
    """回补数字骨架：逐日 build 并落库，只补缺的。"""
    created: list[str] = []
    skipped: list[str] = []
    failed: list[dict[str, str]] = []
    for day in data_mod.trading_days(days):
        key = day.isoformat()
        if store.has_done(key):
            skipped.append(key)
            continue
        try:
            run_sync(day, backfill=True)
            created.append(key)
        except Exception as exc:  # noqa: BLE001
            failed.append({"date": key, "error": str(exc)})
    return {
        "created": created,
        "skipped": skipped,
        "failed": failed,
        "created_count": len(created),
        "skipped_count": len(skipped),
    }
