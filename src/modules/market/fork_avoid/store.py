"""回避股票的存储层：每天一份「回避清单」+ 每次运行记录 + 失败条件目录。

三张表
------
``stock_avoid_daily``
    主键 ``(avoid_date, symbol)``。当天的回避清单：命中了几条失败条件、这些条件
    的平均胜率 / 平均分数 / 合计样本，以及现价三列（买入点 / 止损点 / 压力位，
    口径与股票推荐完全一致，见 ``fork_pick.service.entry_stop_map``）。

``stock_avoid_run``
    执行记录，形状与 ``stock_pick_run`` 一致（状态 / 起止时间 / 候选数 / 条数 / 失败原因）。

``stock_avoid_condition``
    失败的「条件清单」：每条候选条件的名字、说明、完整选股请求，以及历史回放出来的
    胜率 p / 期望 E / 分数 S / 样本 n。页面那颗「失败条件列表」按钮读的就是这张表。
    只有过了门槛（失败概率 ≥ 60%、样本 ≥ 300、期望 < 0）的条件才会写进来
    （见 ``scripts/score_avoid_conditions.py``）。

与股票推荐同一套纪律：同一天重跑是覆盖（幂等）、跨天新增、**不提供 delete**。
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
from typing import Any, Optional, Sequence

from ..fork_pick.store import _ensure_columns
from ..fork_screen.preset_store import StoreError, db_config

logger = logging.getLogger(__name__)

TABLE_DAILY = "stock_avoid_daily"
TABLE_RUN = "stock_avoid_run"
TABLE_CONDITION = "stock_avoid_condition"

#: 搜索产出的失败条件 cond_id 前缀（用户 2026-12-31：失败概率高的条件也要搜）。
#: 每日 ``score_avoid_conditions.py`` 的整表替换只删「非 search: 前缀」的固定候选行，
#: 搜索写进来的行留在表里，回避清单每天照跑。搜索侧最多保留
#: ``SEARCH_CONDITION_LIMIT`` 条（失败概率最高的那些），避免越堆越多。
SEARCH_PREFIX = "search:"
SEARCH_CONDITION_LIMIT = 30

DDL_DAILY = """
CREATE TABLE IF NOT EXISTS {table} (
  avoid_date DATE NOT NULL,
  symbol VARCHAR(16) NOT NULL,
  name VARCHAR(32) DEFAULT NULL,
  conditions JSON DEFAULT NULL,
  cond_count INT NOT NULL DEFAULT 0,
  fail_score DECIMAL(8,1) DEFAULT NULL,
  fail_prob DECIMAL(6,1) DEFAULT NULL,
  fail_samples INT DEFAULT NULL,
  pred_rank INT DEFAULT NULL,
  pred_percentile DECIMAL(6,2) DEFAULT NULL,
  entry_price DECIMAL(12,3) DEFAULT NULL,
  stop_price DECIMAL(12,3) DEFAULT NULL,
  resist_price DECIMAL(12,3) DEFAULT NULL,
  created_at DATETIME NOT NULL,
  PRIMARY KEY (avoid_date, symbol),
  KEY idx_avoid_prob (avoid_date, fail_prob)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""

DDL_RUN = """
CREATE TABLE IF NOT EXISTS {table} (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  avoid_date DATE NOT NULL,
  status VARCHAR(16) NOT NULL,
  started_at DATETIME NOT NULL,
  finished_at DATETIME DEFAULT NULL,
  candidates INT NOT NULL DEFAULT 0,
  picked INT NOT NULL DEFAULT 0,
  message VARCHAR(500) DEFAULT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_avoid_run_date (avoid_date),
  KEY idx_avoid_run_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""

DDL_CONDITION = """
CREATE TABLE IF NOT EXISTS {table} (
  cond_id VARCHAR(48) NOT NULL,
  label VARCHAR(64) NOT NULL,
  description VARCHAR(255) DEFAULT NULL,
  request JSON NOT NULL,
  prob DECIMAL(6,1) DEFAULT NULL,
  expectancy DECIMAL(8,3) DEFAULT NULL,
  score DECIMAL(8,1) DEFAULT NULL,
  signals INT DEFAULT NULL,
  computed_at DATETIME NOT NULL,
  PRIMARY KEY (cond_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""

RUN_RUNNING = "running"
RUN_DONE = "done"
RUN_FAILED = "failed"


class AvoidStoreError(StoreError):
    """回避股票库读写失败。"""


class AvoidStore:
    """MySQL 实现。连接参数复用条件库那一份（同一个库，不另配一套口令）。"""

    def __init__(self, config: Optional[dict[str, Any]] = None) -> None:
        cfg = dict(config or db_config())
        self._cfg = cfg
        self._database = cfg.get("database") or "panwatch"

    def _connect(self):
        try:
            import pymysql
        except ImportError as exc:  # pragma: no cover - 运行环境必有
            raise AvoidStoreError("缺少 pymysql，无法连接回避库") from exc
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
            raise AvoidStoreError(f"连接回避库失败：{exc}") from exc

    def ensure_schema(self) -> None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(DDL_DAILY.format(table=TABLE_DAILY))
                cur.execute(DDL_RUN.format(table=TABLE_RUN))
                cur.execute(DDL_CONDITION.format(table=TABLE_CONDITION))
                _ensure_columns(cur, TABLE_DAILY, {
                    "entry_price": "DECIMAL(12,3) DEFAULT NULL",
                    "stop_price": "DECIMAL(12,3) DEFAULT NULL",
                    "resist_price": "DECIMAL(12,3) DEFAULT NULL",
                })

    # -- 运行记录 -----------------------------------------------------------

    def start_run(self, avoid_date: _dt.date, started_at: Optional[_dt.datetime] = None) -> int:
        stamp = started_at or _dt.datetime.now()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"INSERT INTO {TABLE_RUN} (avoid_date, status, started_at) "
                    "VALUES (%s, %s, %s) "
                    "ON DUPLICATE KEY UPDATE status=VALUES(status), started_at=VALUES(started_at), "
                    "finished_at=NULL, candidates=0, picked=0, message=NULL",
                    (avoid_date, RUN_RUNNING, stamp),
                )
                cur.execute(f"SELECT id FROM {TABLE_RUN} WHERE avoid_date=%s", (avoid_date,))
                row = cur.fetchone()
        if not row:
            raise AvoidStoreError("写入运行记录后读不回来")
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

    def run_of(self, avoid_date: _dt.date) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT id, avoid_date, status, started_at, finished_at, candidates, picked, message "
                    f"FROM {TABLE_RUN} WHERE avoid_date=%s",
                    (avoid_date,),
                )
                row = cur.fetchone()
        return dict(row) if row else None

    # -- 回避清单 -----------------------------------------------------------

    def replace_day(self, avoid_date: _dt.date, items: Sequence[dict[str, Any]]) -> int:
        """整体替换某一天的回避清单（同一天重跑幂等）。"""
        now = _dt.datetime.now()
        with self._connect() as conn:
            try:
                conn.begin()
                with conn.cursor() as cur:
                    cur.execute(f"DELETE FROM {TABLE_DAILY} WHERE avoid_date=%s", (avoid_date,))
                    if items:
                        cur.executemany(
                            f"INSERT INTO {TABLE_DAILY} "
                            "(avoid_date, symbol, name, conditions, cond_count, fail_score, fail_prob, "
                            " fail_samples, pred_rank, pred_percentile, entry_price, stop_price, "
                            " resist_price, created_at) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            [
                                (
                                    avoid_date,
                                    item["symbol"],
                                    item.get("name"),
                                    json.dumps(item.get("conditions") or [], ensure_ascii=False),
                                    int(item.get("cond_count") or 0),
                                    item.get("fail_score"),
                                    item.get("fail_prob"),
                                    item.get("fail_samples"),
                                    item.get("pred_rank"),
                                    item.get("pred_percentile"),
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
                raise AvoidStoreError(f"写入回避清单失败：{exc}") from exc
        return len(items)

    def day_items(self, avoid_date: _dt.date) -> list[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT symbol, name, conditions, cond_count, fail_score, fail_prob, fail_samples, "
                    f"pred_rank, pred_percentile, entry_price, stop_price, resist_price, created_at "
                    f"FROM {TABLE_DAILY} WHERE avoid_date=%s "
                    f"ORDER BY fail_prob ASC, fail_score ASC, symbol ASC",
                    (avoid_date,),
                )
                rows = cur.fetchall() or []
        return [_decode(row) for row in rows]

    def available_dates(self, limit: int = 120) -> list[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT avoid_date, COUNT(*) AS total, "
                    f"ROUND(AVG(fail_prob), 1) AS avg_prob, "
                    f"ROUND(AVG(fail_score), 1) AS avg_score "
                    f"FROM {TABLE_DAILY} GROUP BY avoid_date ORDER BY avoid_date DESC LIMIT %s",
                    (int(limit),),
                )
                rows = cur.fetchall() or []
        return [dict(row) for row in rows]

    def latest_date(self) -> Optional[_dt.date]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT MAX(avoid_date) AS d FROM {TABLE_DAILY}")
                row = cur.fetchone()
        if not row or row.get("d") is None:
            return None
        value = row["d"]
        return value if isinstance(value, _dt.date) else _dt.date.fromisoformat(str(value))

    # -- 失败条件目录 -------------------------------------------------------

    def replace_conditions(self, rows: Sequence[dict[str, Any]]) -> int:
        """整表替换失败条件目录（打分脚本跑完写回；先删后插，同一事务）。

        只替换固定候选（cond_id 不带 ``search:`` 前缀的行）；条件搜索产出的行保留
        （用户 2026-12-31：失败概率高的条件也要搜，两侧共用一个目录）。
        """
        now = _dt.datetime.now()
        with self._connect() as conn:
            try:
                conn.begin()
                with conn.cursor() as cur:
                    cur.execute(
                        f"DELETE FROM {TABLE_CONDITION} WHERE cond_id NOT LIKE %s",
                        (SEARCH_PREFIX + "%",),
                    )
                    if rows:
                        cur.executemany(
                            f"INSERT INTO {TABLE_CONDITION} "
                            "(cond_id, label, description, request, prob, expectancy, score, signals, computed_at) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            [
                                (
                                    row["key"],
                                    row["label"],
                                    row.get("description"),
                                    json.dumps(row.get("request") or {}, ensure_ascii=False),
                                    row.get("prob"),
                                    row.get("expectancy"),
                                    row.get("score"),
                                    row.get("signals"),
                                    now,
                                )
                                for row in rows
                            ],
                        )
                conn.commit()
            except Exception as exc:  # noqa: BLE001
                conn.rollback()
                raise AvoidStoreError(f"写入失败条件目录失败：{exc}") from exc
        return len(rows)

    def upsert_condition(self, row: dict[str, Any]) -> None:
        """按 cond_id 写一条搜索产出的失败条件（存在则更新分数，不新增行）。

        ``row`` 与 :meth:`replace_conditions` 吃的行同形：``key/label/description/
        request/prob/expectancy/score/signals``；``key`` 必须以 ``search:`` 开头
        （否则会被每天的整表替换当成固定候选删掉）。
        """
        now = _dt.datetime.now()
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"INSERT INTO {TABLE_CONDITION} "
                        "(cond_id, label, description, request, prob, expectancy, score, "
                        " signals, computed_at) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                        "ON DUPLICATE KEY UPDATE label=VALUES(label), "
                        "description=VALUES(description), request=VALUES(request), "
                        "prob=VALUES(prob), expectancy=VALUES(expectancy), "
                        "score=VALUES(score), signals=VALUES(signals), "
                        "computed_at=VALUES(computed_at)",
                        (
                            row["key"],
                            row["label"],
                            row.get("description"),
                            json.dumps(row.get("request") or {}, ensure_ascii=False),
                            row.get("prob"),
                            row.get("expectancy"),
                            row.get("score"),
                            row.get("signals"),
                            now,
                        ),
                    )
        except Exception as exc:  # noqa: BLE001
            raise AvoidStoreError(f"写入失败条件失败：{exc}") from exc

    def trim_search_conditions(self, limit: int = SEARCH_CONDITION_LIMIT) -> int:
        """搜索产出的失败条件超过 ``limit`` 条时，只留失败概率最高（胜率最低）的那些。

        返回删掉几条。固定候选（非 ``search:`` 前缀）一条都不动。
        """
        if limit <= 0:
            return 0
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT cond_id FROM {TABLE_CONDITION} WHERE cond_id LIKE %s "
                    "ORDER BY prob ASC, cond_id ASC",
                    (SEARCH_PREFIX + "%",),
                )
                keys = [row["cond_id"] if isinstance(row, dict) else row[0]
                        for row in (cur.fetchall() or [])]
                extra = keys[int(limit):]
                if not extra:
                    return 0
                marks = ",".join(["%s"] * len(extra))
                cur.execute(
                    f"DELETE FROM {TABLE_CONDITION} WHERE cond_id IN ({marks})",
                    tuple(extra),
                )
        return len(extra)

    def list_conditions(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"SELECT cond_id, label, description, request, prob, expectancy, score, signals, computed_at "
                    f"FROM {TABLE_CONDITION} ORDER BY prob ASC, expectancy ASC, cond_id ASC"
                )
                rows = cur.fetchall() or []
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            # 表里的列名是 cond_id（key 是 SQL 保留字），对外仍叫 key
            item["key"] = item.pop("cond_id", None)
            payload = item.get("request")
            if isinstance(payload, (str, bytes)):
                try:
                    item["request"] = json.loads(payload)
                except ValueError:
                    item["request"] = None
            computed = item.get("computed_at")
            if isinstance(computed, _dt.datetime):
                item["computed_at"] = computed.isoformat(timespec="seconds")
            for key in ("prob", "expectancy", "score"):
                if item.get(key) is not None:
                    item[key] = float(item[key])
            if item.get("signals") is not None:
                item["signals"] = int(item["signals"])
            out.append(item)
        return out


def _decode(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    raw = out.get("conditions")
    if isinstance(raw, (str, bytes)):
        try:
            out["conditions"] = json.loads(raw)
        except ValueError:
            out["conditions"] = None
    for key in ("fail_score", "fail_prob", "pred_percentile", "entry_price", "stop_price", "resist_price"):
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
    "AvoidStore",
    "AvoidStoreError",
    "RUN_DONE",
    "RUN_FAILED",
    "RUN_RUNNING",
]
