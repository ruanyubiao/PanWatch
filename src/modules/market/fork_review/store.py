"""大盘复盘的存储：``<DATA_DIR>/market_reviews.db``（SQLite）。

为什么独立文件
--------------
和 ``dsa_reports.db`` 同一个理由：这是「可随时整表删掉」的分析产物，不该混进上游管理的
``panwatch.db``；独立文件也便于单独备份/清理。

一行 = 一次复盘（不是一天）
--------------------------
用户口径（Q5）是「冻结快照 + 重跑新增一份、不覆盖」：所以同一天可以有多行，
页面默认取该日 ``id`` 最大的 ``done``；列表按「每天最新一份」归并显示。

``kind`` 区分两种产物：``ai``（结构化 + 模型叙述）与 ``skeleton``（只有数字，回补用）。
回补的 60 天只有数字骨架 —— 页面必须把这件事标出来，不能让人以为是当时的 AI 判断。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from src.platform.runtime.paths import get_data_dir

_LOCK = threading.Lock()


def _db_path() -> Path:
    directory = get_data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "market_reviews.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init() -> None:
    with _LOCK, _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS market_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_date TEXT NOT NULL,
                status TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'ai',
                created_at TEXT NOT NULL,
                finished_at TEXT,
                model_used TEXT,
                error TEXT,
                payload TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_market_reviews_date ON market_reviews(trade_date, id DESC)"
        )


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def create(trade_date: str, kind: str = "ai") -> int:
    init()
    with _LOCK, _connect() as conn:
        cur = conn.execute(
            "INSERT INTO market_reviews(trade_date, status, kind, created_at) VALUES (?,?,?,?)",
            (trade_date, "running", kind, _now()),
        )
        return int(cur.lastrowid or 0)


def finish(review_id: int, payload: dict[str, Any], model_used: Optional[str] = None) -> None:
    with _LOCK, _connect() as conn:
        conn.execute(
            "UPDATE market_reviews SET status='done', finished_at=?, model_used=?, payload=? WHERE id=?",
            (_now(), model_used, json.dumps(payload, ensure_ascii=False), review_id),
        )


def fail(review_id: int, error: str) -> None:
    with _LOCK, _connect() as conn:
        conn.execute(
            "UPDATE market_reviews SET status='failed', finished_at=?, error=? WHERE id=?",
            (_now(), (error or "")[:2000], review_id),
        )


def _row_to_dict(row: sqlite3.Row | None) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    item = dict(row)
    raw = item.pop("payload", None)
    if raw:
        try:
            item["payload"] = json.loads(raw)
        except json.JSONDecodeError:
            item["payload"] = None
    else:
        item["payload"] = None
    return item


def get(review_id: int) -> Optional[dict[str, Any]]:
    init()
    with _connect() as conn:
        row = conn.execute("SELECT * FROM market_reviews WHERE id = ?", (review_id,)).fetchone()
    return _row_to_dict(row)


def latest(trade_date: Optional[str] = None, *, status: str = "done") -> Optional[dict[str, Any]]:
    init()
    with _connect() as conn:
        if trade_date:
            row = conn.execute(
                "SELECT * FROM market_reviews WHERE trade_date = ? AND status = ? ORDER BY id DESC LIMIT 1",
                (trade_date, status),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM market_reviews WHERE status = ? ORDER BY trade_date DESC, id DESC LIMIT 1",
                (status,),
            ).fetchone()
    return _row_to_dict(row)


def recent(limit: int = 90) -> list[dict[str, Any]]:
    """列表：每天取最新一份（含失败的，页面要显示「未生成」）。"""
    init()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM market_reviews r
            WHERE r.id = (
                SELECT MAX(id) FROM market_reviews x WHERE x.trade_date = r.trade_date
            )
            ORDER BY r.trade_date DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = _row_to_dict(row)
        if item is not None:
            out.append(item)
    return out


def running() -> Optional[dict[str, Any]]:
    init()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM market_reviews WHERE status = 'running' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return _row_to_dict(row)


def has_done(trade_date: str, kind: Optional[str] = None) -> bool:
    init()
    with _connect() as conn:
        if kind:
            row = conn.execute(
                "SELECT 1 FROM market_reviews WHERE trade_date = ? AND status='done' AND kind = ? LIMIT 1",
                (trade_date, kind),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT 1 FROM market_reviews WHERE trade_date = ? AND status='done' LIMIT 1",
                (trade_date,),
            ).fetchone()
    return row is not None


def recover_stale() -> int:
    """进程重启：遗留的 running 不可能再有人写结果，标失败并说明原因。"""
    init()
    with _LOCK, _connect() as conn:
        cur = conn.execute(
            "UPDATE market_reviews SET status='failed', finished_at=?, error='进程重启中断' WHERE status='running'",
            (_now(),),
        )
        return int(cur.rowcount or 0)
