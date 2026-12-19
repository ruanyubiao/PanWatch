"""回踩买点的存储层：每天一份「回踩买点清单」+ 每次运行的执行记录。

口径与股票推荐一致（每天盘后生成一份、同一天重跑是覆盖、跨天新增、**不提供 delete**）：
这份清单是后续统计「信号后 N 天真实表现」的原始数据，删了就算不回来了。

两张表
------
``stock_pullback_daily``
    主键 ``(pb_date, symbol)``。除了评分（与条件列表同口径）之外，多存了这一类信号
    特有的字段：启动阳线日/启动开盘价、回踩低点、回踩天数、缩量比、止跌形态，
    以及**买入点 entry_price / 止损点 stop_price**。

``stock_pullback_run``
    执行记录：状态、起止时间、候选数、结果条数、失败原因、耗时。
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
from typing import Any, Optional, Sequence

from ..fork_pick.store import _ensure_columns
from ..fork_screen.preset_store import StoreError, db_config

logger = logging.getLogger(__name__)

TABLE_DAILY = "stock_pullback_daily"
TABLE_RUN = "stock_pullback_run"

DDL_DAILY = """
CREATE TABLE IF NOT EXISTS {table} (
  pb_date DATE NOT NULL,
  symbol VARCHAR(16) NOT NULL,
  name VARCHAR(32) DEFAULT NULL,
  start_date DATE DEFAULT NULL,
  start_open DECIMAL(12,3) DEFAULT NULL,
  pullback_low DECIMAL(12,3) DEFAULT NULL,
  pullback_days INT DEFAULT NULL,
  vol_ratio DECIMAL(8,3) DEFAULT NULL,
  signal VARCHAR(64) DEFAULT NULL,
  entry_price DECIMAL(12,3) DEFAULT NULL,
  stop_price DECIMAL(12,3) DEFAULT NULL,
  resist_price DECIMAL(12,3) DEFAULT NULL,
  analog_score DECIMAL(8,1) DEFAULT NULL,
  analog_prob DECIMAL(6,1) DEFAULT NULL,
  analog_samples INT DEFAULT NULL,
  analog_rule JSON DEFAULT NULL,
  created_at DATETIME NOT NULL,
  PRIMARY KEY (pb_date, symbol),
  KEY idx_pb_score (pb_date, analog_score)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""

DDL_RUN = """
CREATE TABLE IF NOT EXISTS {table} (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  pb_date DATE NOT NULL,
  status VARCHAR(16) NOT NULL,
  started_at DATETIME NOT NULL,
  finished_at DATETIME DEFAULT NULL,
  candidates INT NOT NULL DEFAULT 0,
  picked INT NOT NULL DEFAULT 0,
  message VARCHAR(500) DEFAULT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_pb_run_date (pb_date),
  KEY idx_pb_run_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""

RUN_RUNNING = "running"
RUN_DONE = "done"
RUN_FAILED = "failed"


class PullbackStoreError(StoreError):
    """回踩买点库读写失败。"""


class PullbackStore:
    """与条件库/推荐库同一个库（复用同一份连接配置）。"""

    def __init__(self, config: Optional[dict[str, Any]] = None) -> None:
        cfg = dict(config or db_config())
        self._cfg = cfg
        self._database = cfg.get("database") or "panwatch"

    def _connect(self):
        try:
            import pymysql
        except ImportError as exc:  # pragma: no cover
            raise PullbackStoreError("缺少 pymysql，无法连接回踩买点库") from exc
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
            raise PullbackStoreError(f"连接回踩买点库失败：{exc}") from exc

    def ensure_schema(self) -> None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(DDL_DAILY.format(table=TABLE_DAILY))
                cur.execute(DDL_RUN.format(table=TABLE_RUN))
                _ensure_columns(cur, TABLE_DAILY, {
                    "resist_price": "DECIMAL(12,3) DEFAULT NULL",
                })

    # -- 运行记录 -----------------------------------------------------------

    def start_run(self, pb_date: _dt.date, started_at: Optional[_dt.datetime] = None) -> int:
        stamp = started_at or _dt.datetime.now()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"INSERT INTO {TABLE_RUN} (pb_date, status, started_at) VALUES (%s, %s, %s) "
                    "ON DUPLICATE KEY UPDATE status=VALUES(status), started_at=VALUES(started_at), "
                    "finished_at=NULL, candidates=0, picked=0, message=NULL",
                    (pb_date, RUN_RUNNING, stamp),
                )
                cur.execute(f"SELECT id FROM {TABLE_RUN} WHERE pb_date=%s", (pb_date,))
                row = cur.fetchone()
        if not row:
            raise PullbackStoreError("写入运行记录后读不回来")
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

    def run_of(self, pb_date: _dt.date) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT id, pb_date, status, started_at, finished_at, candidates, picked, message "
                    f"FROM {TABLE_RUN} WHERE pb_date=%s",
                    (pb_date,),
                )
                row = cur.fetchone()
        return dict(row) if row else None

    def list_runs(self, limit: int = 60) -> list[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT id, pb_date, status, started_at, finished_at, candidates, picked, message "
                    f"FROM {TABLE_RUN} ORDER BY pb_date DESC LIMIT %s",
                    (int(limit),),
                )
                rows = cur.fetchall() or []
        return [dict(row) for row in rows]

    # -- 清单 ---------------------------------------------------------------

    def replace_day(self, pb_date: _dt.date, items: Sequence[dict[str, Any]]) -> int:
        now = _dt.datetime.now()
        with self._connect() as conn:
            try:
                conn.begin()
                with conn.cursor() as cur:
                    cur.execute(f"DELETE FROM {TABLE_DAILY} WHERE pb_date=%s", (pb_date,))
                    if items:
                        cur.executemany(
                            f"INSERT INTO {TABLE_DAILY} "
                            "(pb_date, symbol, name, start_date, start_open, pullback_low, pullback_days, "
                            " vol_ratio, signal, entry_price, stop_price, resist_price,"
                            " analog_score, analog_prob, "
                            " analog_samples, analog_rule, created_at) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            [
                                (
                                    pb_date,
                                    item["symbol"],
                                    item.get("name"),
                                    item.get("start_date"),
                                    item.get("start_open"),
                                    item.get("pullback_low"),
                                    item.get("pullback_days"),
                                    item.get("vol_ratio"),
                                    item.get("signal"),
                                    item.get("entry_price"),
                                    item.get("stop_price"),
                                    item.get("resist_price"),
                                    item.get("analog_score"),
                                    item.get("analog_prob"),
                                    item.get("analog_samples"),
                                    json.dumps(item.get("analog_rule"), ensure_ascii=False)
                                    if item.get("analog_rule")
                                    else None,
                                    now,
                                )
                                for item in items
                            ],
                        )
                conn.commit()
            except Exception as exc:  # noqa: BLE001
                conn.rollback()
                raise PullbackStoreError(f"写入回踩买点清单失败：{exc}") from exc
        return len(items)

    def day_items(self, pb_date: _dt.date) -> list[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT symbol, name, start_date, start_open, pullback_low, pullback_days, "
                    f"vol_ratio, signal, entry_price, stop_price, resist_price, analog_score, analog_prob, "
                    f"analog_samples, analog_rule, created_at "
                    f"FROM {TABLE_DAILY} WHERE pb_date=%s ORDER BY analog_score DESC, symbol ASC",
                    (pb_date,),
                )
                rows = cur.fetchall() or []
        return [_decode(row) for row in rows]

    def available_dates(self, limit: int = 120) -> list[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT pb_date, COUNT(*) AS total, ROUND(AVG(analog_score), 1) AS avg_score "
                    f"FROM {TABLE_DAILY} GROUP BY pb_date ORDER BY pb_date DESC LIMIT %s",
                    (int(limit),),
                )
                rows = cur.fetchall() or []
        return [dict(row) for row in rows]

    def latest_date(self) -> Optional[_dt.date]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT MAX(pb_date) AS d FROM {TABLE_DAILY}")
                row = cur.fetchone()
        if not row or row.get("d") is None:
            return None
        value = row["d"]
        return value if isinstance(value, _dt.date) else _dt.date.fromisoformat(str(value))


def _decode(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    raw = out.get("analog_rule")
    if isinstance(raw, (str, bytes)):
        try:
            out["analog_rule"] = json.loads(raw)
        except ValueError:
            out["analog_rule"] = None
    for key in ("start_open", "pullback_low", "vol_ratio", "entry_price", "stop_price",
                "resist_price", "analog_score", "analog_prob"):
        value = out.get(key)
        if value is not None:
            try:
                out[key] = float(value)
            except (TypeError, ValueError):
                out[key] = None
    for key in ("start_date", "pb_date", "created_at"):
        value = out.get(key)
        if isinstance(value, (_dt.datetime, _dt.date)):
            out[key] = value.isoformat(timespec="seconds") if isinstance(value, _dt.datetime) else str(value)
    return out


__all__ = [
    "PullbackStore",
    "PullbackStoreError",
    "RUN_DONE",
    "RUN_FAILED",
    "RUN_RUNNING",
]
