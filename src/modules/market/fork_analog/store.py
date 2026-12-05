"""历史曲线对照的存储：``<DATA_DIR>/analog_runs.db``（SQLite）。

为什么独立文件：和 ``market_reviews.db`` / ``dsa_reports.db`` 同一个理由 ——
这是「可随时整表删掉」的分析产物，不该混进上游管理的 ``panwatch.db``。

一行 = 一次对照（不是「一只票」）
--------------------------------
同一只票可以反复对照（换窗口、过几天再来一次），所以按 ``id`` 取最新一份，
不按代码去重。``status`` 只有 queued / running / done / failed / stopped 五种，
``stop_requested`` 是给 worker 轮询的停机标记（不能靠杀进程 —— 杀进程会让
「已经算到一半」的结果全丢）。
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

#: 状态机
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_STOPPED = "stopped"


def _db_path() -> Path:
    directory = get_data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "analog_runs.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init() -> None:
    with _LOCK, _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS analog_run (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT,
                window INTEGER NOT NULL,
                asof TEXT,
                status TEXT NOT NULL,
                message TEXT,
                request TEXT,
                result TEXT,
                score REAL,
                win_rate REAL,
                avg_win REAL,
                avg_loss REAL,
                expectancy REAL,
                signals INTEGER,
                eval_days INTEGER,
                trade_days INTEGER,
                start_date TEXT,
                end_date TEXT,
                saved_name TEXT,
                pid INTEGER,
                stop_requested INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_analog_symbol ON analog_run(symbol, id DESC)"
        )


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _row(row: Optional[sqlite3.Row]) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    for key in ("request", "result"):
        raw = item.get(key)
        if isinstance(raw, str) and raw:
            try:
                item[key] = json.loads(raw)
            except ValueError:
                item[key] = None
    item["stop_requested"] = bool(item.get("stop_requested"))
    return item


def create(
    *,
    symbol: str,
    code: str,
    name: str | None,
    window: int,
    asof: str | None,
    request: dict[str, Any],
) -> int:
    init()
    with _LOCK, _connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO analog_run
                (symbol, code, name, window, asof, status, request, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                symbol,
                code,
                name,
                int(window),
                asof,
                STATUS_QUEUED,
                json.dumps(request, ensure_ascii=False),
                _now(),
                _now(),
            ),
        )
        return int(cursor.lastrowid or 0)


def rows_with_status(status: str, limit: int = 20) -> list[dict[str, Any]]:
    """按状态取最近几条（单飞检查用：只看 queued / running）。"""
    init()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM analog_run WHERE status = ? ORDER BY id DESC LIMIT ?",
            (status, int(limit)),
        ).fetchall()
    return [item for item in (_row(row) for row in rows) if item is not None]



def get(run_id: int) -> dict[str, Any] | None:
    init()
    with _connect() as conn:
        return _row(conn.execute("SELECT * FROM analog_run WHERE id = ?", (int(run_id),)).fetchone())


def latest_for(symbol: str) -> dict[str, Any] | None:
    init()
    with _connect() as conn:
        return _row(
            conn.execute(
                "SELECT * FROM analog_run WHERE symbol = ? ORDER BY id DESC LIMIT 1",
                (symbol,),
            ).fetchone()
        )


def list_for(symbol: str, limit: int = 60) -> list[dict[str, Any]]:
    """这只票跑过的所有对照（新→旧）。左栏「已分析日期」列表用。"""
    init()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM analog_run WHERE symbol = ? ORDER BY id DESC LIMIT ?",
            (symbol, int(limit)),
        ).fetchall()
    return [item for item in (_row(row) for row in rows) if item is not None]


def mark_running(run_id: int, *, pid: int, trade_days: int, skip: int = 1,
                 start_date: str | None = None, end_date: str | None = None) -> None:
    with _LOCK, _connect() as conn:
        conn.execute(
            """
            UPDATE analog_run
               SET status = ?, pid = ?, trade_days = ?, eval_days = ?, message = ?,
                   start_date = ?, end_date = ?, updated_at = ?
             WHERE id = ?
            """,
            (
                STATUS_RUNNING,
                int(pid),
                int(trade_days),
                int(trade_days) // max(1, int(skip)),
                "正在回放历史…",
                start_date,
                end_date,
                _now(),
                int(run_id),
            ),
        )


def finish(run_id: int, *, status: str, message: str | None = None,
           result: dict[str, Any] | None = None) -> None:
    """收尾。``result`` 是 ``scoring.score_request`` 的返回值。"""
    payload = None if result is None else json.dumps(result, ensure_ascii=False)
    with _LOCK, _connect() as conn:
        current = conn.execute(
            "SELECT status FROM analog_run WHERE id = ?", (int(run_id),)
        ).fetchone()
        if current is None:
            return
        # 已经被人按了停止：不要用「算完了」把它盖回去
        if current["status"] == STATUS_STOPPED and status == STATUS_DONE:
            conn.execute(
                "UPDATE analog_run SET updated_at = ?, finished_at = COALESCE(finished_at, ?) WHERE id = ?",
                (_now(), _now(), int(run_id)),
            )
            return
        fields = {
            "status": status,
            "message": message,
            "result": payload,
            "updated_at": _now(),
            "finished_at": _now(),
        }
        if result:
            fields.update(
                {
                    "score": result.get("score"),
                    "win_rate": result.get("win_rate"),
                    "avg_win": result.get("avg_win"),
                    "avg_loss": result.get("avg_loss"),
                    "expectancy": result.get("expectancy"),
                    "signals": result.get("signals"),
                }
            )
        assignments = ", ".join(f"{key} = ?" for key in fields)
        conn.execute(
            f"UPDATE analog_run SET {assignments} WHERE id = ?",  # noqa: S608 - 键来自本函数内的常量
            (*fields.values(), int(run_id)),
        )


def request_stop(run_id: int) -> None:
    with _LOCK, _connect() as conn:
        conn.execute(
            "UPDATE analog_run SET stop_requested = 1, updated_at = ? WHERE id = ?",
            (_now(), int(run_id)),
        )


def stopping(run_id: int) -> bool:
    """worker 每秒问一次：用户按了停止就收工，不要把手上的活干完。"""
    with _connect() as conn:
        row = conn.execute(
            "SELECT stop_requested FROM analog_run WHERE id = ?", (int(run_id),)
        ).fetchone()
    return bool(row and row["stop_requested"])


def mark_saved(run_id: int, name: str) -> None:
    with _LOCK, _connect() as conn:
        conn.execute(
            "UPDATE analog_run SET saved_name = ?, updated_at = ? WHERE id = ?",
            (name, _now(), int(run_id)),
        )
