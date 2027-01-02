"""股票推荐的存储层：每天一份「推荐清单」+ 每次运行的执行记录。

为什么要落 MySQL 而且不许删（用户 2026-12-05 明确）
----------------------------------------------
推荐清单是后续做统计（推荐后 N 天的真实表现）的原始数据。删了就再也算不回来了，
所以这里只提供「写入 / 读取 / 标记」，**故意不提供 delete**。

两张表
------
``stock_pick_daily``
    主键 ``(pick_date, symbol)``，每天的推荐结果。同一天重跑是覆盖（幂等），
    跨天永远新增。

``stock_pick_run``
    每次运行的执行记录：状态、起止时间、处理了多少只、结果条数、失败原因。
    有了它，页面上才说得清「这一天到底跑过没有、为什么是空的」，而不是看到一个
    空列表猜。

两条口径
--------
* 入场与评分口径完全沿用条件打分的口径（``fork_screen.scoring``），这里不新造
  第二套 —— 两套口径一旦分叉，推荐列表的分数和条件列表的分数就不可比。
* 时区：``pick_date`` 是「哪个交易日的盘后」，不是生成时间。
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
from typing import Any, Iterable, Optional, Sequence

from ..fork_screen.preset_store import StoreError, db_config

logger = logging.getLogger(__name__)

TABLE_DAILY = "stock_pick_daily"
TABLE_RUN = "stock_pick_run"

#: 建表（幂等）。字符集与条件库一致，避免 JOIN 时报 1267 排序规则冲突。
DDL_DAILY = """
CREATE TABLE IF NOT EXISTS {table} (
  pick_date DATE NOT NULL,
  symbol VARCHAR(16) NOT NULL,
  name VARCHAR(32) DEFAULT NULL,
  conditions JSON DEFAULT NULL,
  cond_count INT NOT NULL DEFAULT 0,
  pred_rank INT DEFAULT NULL,
  pred_percentile DECIMAL(6,2) DEFAULT NULL,
  analog_score DECIMAL(8,1) DEFAULT NULL,
  analog_prob DECIMAL(6,1) DEFAULT NULL,
  analog_samples INT DEFAULT NULL,
  analog_rule JSON DEFAULT NULL,
  entry_price DECIMAL(12,3) DEFAULT NULL,
  stop_price DECIMAL(12,3) DEFAULT NULL,
  resist_price DECIMAL(12,3) DEFAULT NULL,
  created_at DATETIME NOT NULL,
  PRIMARY KEY (pick_date, symbol),
  KEY idx_pick_score (pick_date, analog_score)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""

DDL_RUN = """
CREATE TABLE IF NOT EXISTS {table} (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  pick_date DATE NOT NULL,
  status VARCHAR(16) NOT NULL,
  started_at DATETIME NOT NULL,
  finished_at DATETIME DEFAULT NULL,
  candidates INT NOT NULL DEFAULT 0,
  picked INT NOT NULL DEFAULT 0,
  message VARCHAR(500) DEFAULT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_pick_run_date (pick_date),
  KEY idx_pick_run_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""

RUN_RUNNING = "running"
RUN_DONE = "done"
RUN_FAILED = "failed"


class PickStoreError(StoreError):
    """推荐库读写失败。"""


class PickStore:
    """MySQL 实现。连接参数复用条件库那一份（同一个库，不另配一套口令）。"""

    def __init__(self, config: Optional[dict[str, Any]] = None) -> None:
        cfg = dict(config or db_config())
        self._cfg = cfg
        self._database = cfg.get("database") or "panwatch"

    # -- 连接 ---------------------------------------------------------------

    def _connect(self):
        try:
            import pymysql
        except ImportError as exc:  # pragma: no cover - 运行环境必有
            raise PickStoreError("缺少 pymysql，无法连接推荐库") from exc
        try:
            return pymysql.connect(
                host=self._cfg["host"],
                port=int(self._cfg.get("port") or 3306),
                user=self._cfg["user"],
                password=self._cfg["password"],
                database=self._database,
                charset="utf8mb4",
                autocommit=True,
                cursorclass=pymysql.cursors.DictCursor,
            )
        except Exception as exc:  # noqa: BLE001
            raise PickStoreError(f"连接推荐库失败：{exc}") from exc

    def ensure_schema(self) -> None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(DDL_DAILY.format(table=TABLE_DAILY))
                cur.execute(DDL_RUN.format(table=TABLE_RUN))
                _ensure_columns(cur, TABLE_DAILY, {
                    "entry_price": "DECIMAL(12,3) DEFAULT NULL",
                    "stop_price": "DECIMAL(12,3) DEFAULT NULL",
                    "resist_price": "DECIMAL(12,3) DEFAULT NULL",
                })

    # -- 运行记录 -----------------------------------------------------------

    def start_run(self, pick_date: _dt.date, started_at: Optional[_dt.datetime] = None) -> int:
        """开一次运行。同一天已有记录就复用那一行（重跑覆盖，不新增行）。"""
        stamp = started_at or _dt.datetime.now()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"INSERT INTO {TABLE_RUN} (pick_date, status, started_at) "
                    "VALUES (%s, %s, %s) "
                    "ON DUPLICATE KEY UPDATE status=VALUES(status), started_at=VALUES(started_at), "
                    "finished_at=NULL, candidates=0, picked=0, message=NULL",
                    (pick_date, RUN_RUNNING, stamp),
                )
                cur.execute(f"SELECT id FROM {TABLE_RUN} WHERE pick_date=%s", (pick_date,))
                row = cur.fetchone()
        if not row:
            raise PickStoreError("写入运行记录后读不回来")
        return int(row["id"])

    def finish_run(
        self,
        run_id: int,
        status: str,
        *,
        candidates: int = 0,
        picked: int = 0,
        message: Optional[str] = None,
        finished_at: Optional[_dt.datetime] = None,
    ) -> None:
        stamp = finished_at or _dt.datetime.now()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE {TABLE_RUN} SET status=%s, finished_at=%s, candidates=%s, "
                    "picked=%s, message=%s WHERE id=%s",
                    (status, stamp, candidates, picked, (message or "")[:500] or None, run_id),
                )

    def touch_run(self, run_id: int, *, candidates: int) -> None:
        """跑的过程中更新进度（页面据此显示「已处理 N 只」）。"""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE {TABLE_RUN} SET candidates=%s WHERE id=%s", (candidates, run_id)
                )

    def list_runs(self, limit: int = 60) -> list[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT id, pick_date, status, started_at, finished_at, candidates, picked, message "
                    f"FROM {TABLE_RUN} ORDER BY pick_date DESC LIMIT %s",
                    (int(limit),),
                )
                rows = cur.fetchall() or []
        return [dict(row) for row in rows]

    def run_of(self, pick_date: _dt.date) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT id, pick_date, status, started_at, finished_at, candidates, picked, message "
                    f"FROM {TABLE_RUN} WHERE pick_date=%s",
                    (pick_date,),
                )
                row = cur.fetchone()
        return dict(row) if row else None

    # -- 推荐结果 -----------------------------------------------------------

    def replace_day(self, pick_date: _dt.date, items: Sequence[dict[str, Any]]) -> int:
        """用 ``items`` 整体替换某一天的清单（同一天重跑幂等）。

        先删后插放在同一个事务里：中途失败不会留下「删了一半」的空列表。
        """
        now = _dt.datetime.now()
        with self._connect() as conn:
            try:
                conn.begin()
                with conn.cursor() as cur:
                    cur.execute(f"DELETE FROM {TABLE_DAILY} WHERE pick_date=%s", (pick_date,))
                    if items:
                        cur.executemany(
                            f"INSERT INTO {TABLE_DAILY} "
                            "(pick_date, symbol, name, conditions, cond_count, pred_rank, "
                            " pred_percentile, analog_score, analog_prob, analog_samples, "
                            " analog_rule, entry_price, stop_price, resist_price, created_at) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            [
                                (
                                    pick_date,
                                    item["symbol"],
                                    item.get("name"),
                                    json.dumps(item.get("conditions") or [], ensure_ascii=False),
                                    int(item.get("cond_count") or 0),
                                    item.get("pred_rank"),
                                    item.get("pred_percentile"),
                                    item.get("analog_score"),
                                    item.get("analog_prob"),
                                    item.get("analog_samples"),
                                    json.dumps(item.get("analog_rule"), ensure_ascii=False)
                                    if item.get("analog_rule")
                                    else None,
                                    item.get("entry_price"),
                                    item.get("stop_price"),
                                    item.get("resist_price"),
                                    now,
                                )
                                for item in items
                            ],
                        )
                conn.commit()
            except Exception as exc:  # noqa: BLE001
                conn.rollback()
                raise PickStoreError(f"写入推荐清单失败：{exc}") from exc
        return len(items)

    def day_items(self, pick_date: _dt.date) -> list[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT symbol, name, conditions, cond_count, pred_rank, pred_percentile, "
                    f"analog_score, analog_prob, analog_samples, analog_rule, entry_price, stop_price, "
                    f"resist_price, created_at "
                    f"FROM {TABLE_DAILY} WHERE pick_date=%s "
                    f"ORDER BY analog_score DESC, symbol ASC",
                    (pick_date,),
                )
                rows = cur.fetchall() or []
        return [_decode(row) for row in rows]

    def available_dates(self, limit: int = 120) -> list[dict[str, Any]]:
        """有推荐清单的日期（左栏列表用），附带条数。"""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT pick_date, COUNT(*) AS total, "
                    f"ROUND(AVG(analog_score), 1) AS avg_score "
                    f"FROM {TABLE_DAILY} GROUP BY pick_date ORDER BY pick_date DESC LIMIT %s",
                    (int(limit),),
                )
                rows = cur.fetchall() or []
        return [dict(row) for row in rows]

    def latest_date(self) -> Optional[_dt.date]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT MAX(pick_date) AS d FROM {TABLE_DAILY}")
                row = cur.fetchone()
        if not row or row.get("d") is None:
            return None
        value = row["d"]
        return value if isinstance(value, _dt.date) else _dt.date.fromisoformat(str(value))


def _ensure_columns(cur: Any, table: str, columns: dict[str, str]) -> None:
    """按 information_schema 对比，补上缺的列（老库升级用，幂等）。"""
    cur.execute(
        "select column_name from information_schema.columns"
        " where table_schema = database() and table_name = %s",
        (table,),
    )
    have = set()
    for row in cur.fetchall():
        if isinstance(row, dict):
            name = next((value for key, value in row.items() if str(key).lower() == "column_name"), None)
        else:
            name = row[0]
        if name:
            have.add(str(name).lower())
    for name, ddl in columns.items():
        if name.lower() in have:
            continue
        cur.execute(f"alter table {table} add column {name} {ddl}")
        logger.info("股票推荐：给 %s 补列 %s", table, name)


def _decode(row: dict[str, Any]) -> dict[str, Any]:
    """把 JSON 列解出来，并把 Decimal 转成 float（前端不用管类型）。"""
    out = dict(row)
    for key in ("conditions", "analog_rule"):
        raw = out.get(key)
        if isinstance(raw, (str, bytes)):
            try:
                out[key] = json.loads(raw)
            except ValueError:
                out[key] = None
    for key in ("pred_percentile", "analog_score", "analog_prob", "entry_price", "stop_price", "resist_price"):
        value = out.get(key)
        if value is not None:
            try:
                out[key] = float(value)
            except (TypeError, ValueError):
                out[key] = None
    created = out.get("created_at")
    if isinstance(created, _dt.datetime):
        out["created_at"] = created.isoformat(timespec="seconds")
    return out


__all__ = [
    "PickStore",
    "PickStoreError",
    "RUN_DONE",
    "RUN_FAILED",
    "RUN_RUNNING",
]
