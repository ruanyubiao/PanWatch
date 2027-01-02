"""「条件探索」：一条任务、开始搜索 / 停止搜索（用户 2026-12-01 定稿）。

和旧的「条件分析 → 创建任务」有什么不同
--------------------------------------
旧模型是「一个任务 = 一次回测」，跑完就结束，一次只能验一条条件。用户要的是
**一条常驻任务**：给一个基础条件（或空条件），机器不停地微调 → 打分 → 高分留下，
直到人点「停止搜索」。所以这里没有「创建任务」的概念，只有 ``start`` / ``stop``，
库里最多只有一条 running 的会话。

为什么状态存数据库而不是内存
----------------------------
搜索要跑几小时，进程重启（发布、崩溃）是常态。状态只存在内存里，重启就丢，
页面会一直显示「计算中」却没有进程在干活。所以会话与每一条搜索结果都落在
MySQL：进程死了状态还在，人能看见停在哪儿、搜过什么。

表
--
``screen_explore_session``  一条会话：状态、区间、进度、当前在算哪条
``screen_explore_log``      每一条搜过的条件：规则 JSON、四个数、留还是删、变异说明

口径单一来源
------------
分数、胜率、期望值全部来自 :mod:`fork_screen.scoring`，这里**不复制任何公式**，
只负责「生成候选 → 调打分 → 决定存不存 → 记账」。三条门槛只在 :func:`keepable`。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from . import preset_store, presets

logger = logging.getLogger(__name__)

#: 会话表 / 日志表。和条件表同一个库（``panwatch``），不碰行情库。
SESSION_TABLE = "screen_explore_session"
LOG_TABLE = "screen_explore_log"

#: 三条门槛（用户 2026-11-30）：胜率 ≥ 60%、样本 ≥ 300、期望 > 0，缺一不可。
KEEP_P = 0.60
KEEP_N = 300
#: 「失败概率高」的镜像门槛（用户 2026-12-31）：搜索要同时产出失败概率高的条件。
#: 胜率 ≤ 40%（失败概率 ≥ 60%）、样本 ≥ 300、期望 < 0 —— 与回避股票的失败条件目录
#: 同一把尺子（``fork_avoid.conditions.MIN_FAIL_RATE / MIN_SIGNALS / MAX_EXPECTANCY``）。
#: 这类条件不进条件列表（不可能推荐），写进 ``stock_avoid_condition``（回避页的
#: 「失败条件列表」读它）。
KEEP_FAIL_P = 0.40

#: 搜索时固定使用的执行口径（统计窗口 / 市场 / 是否含 ST）。
#:
#: ``explore_worker`` 从这三个常量取，历史接口也把它们回给前端 —— 「历史条件」和
#: 「条件列表」的名字列 tooltip 是规则预览，拼的就是「30 个交易日 · 全部市场 ·
#: 不含 ST AND …」。前端不许自己写一份 30 / 四个市场，否则两边一旦有一边改了，
#: tooltip 就会描述一条和实际执行不一样的条件（比没有 tooltip 更糟）。
EVAL_TRADING_DAYS = 30
EVAL_MARKETS = ("sh", "sz", "cyb", "kcb")
EVAL_INCLUDE_ST = False

DDL_SESSION = """
CREATE TABLE IF NOT EXISTS {table} (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  status VARCHAR(16) NOT NULL,
  base_name VARCHAR(64) DEFAULT NULL,
  tier VARCHAR(8) DEFAULT NULL,
  start_date DATE NOT NULL,
  end_date DATE NOT NULL,
  searched INT NOT NULL DEFAULT 0,
  kept INT NOT NULL DEFAULT 0,
  current_name VARCHAR(96) DEFAULT NULL,
  current_score DECIMAL(8,1) DEFAULT NULL,
  current_rule JSON DEFAULT NULL,
  current_op VARCHAR(160) DEFAULT NULL,
  message VARCHAR(255) DEFAULT NULL,
  worker_pid INT DEFAULT NULL,
  resume_count INT NOT NULL DEFAULT 0,
  started_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL,
  stopped_at DATETIME DEFAULT NULL,
  PRIMARY KEY (id),
  KEY idx_{table}_status (status, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""

DDL_LOG = """
CREATE TABLE IF NOT EXISTS {table} (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id BIGINT UNSIGNED NOT NULL,
  name VARCHAR(96) NOT NULL,
  parent VARCHAR(96) DEFAULT NULL,
  op VARCHAR(96) DEFAULT NULL,
  rule JSON NOT NULL,
  score DECIMAL(8,1) DEFAULT NULL,
  prob DECIMAL(6,1) DEFAULT NULL,
  avg_win DECIMAL(8,3) DEFAULT NULL,
  avg_loss DECIMAL(8,3) DEFAULT NULL,
  expct DECIMAL(8,3) DEFAULT NULL,
  n_signals INT DEFAULT NULL,
  kept TINYINT(1) NOT NULL DEFAULT 0,
  reason VARCHAR(255) DEFAULT NULL,
  created_at DATETIME NOT NULL,
  PRIMARY KEY (id),
  KEY idx_{table}_session (session_id, id DESC)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""

_ready = False

#: 服务重启 / 进程被杀之后的自动续跑次数上限。必须有限：一个每次起来就崩的候选
#: 不能让机器无限重试（每条候选本身还要吃 800MB 内存）。
MAX_RESUMES = 20

#: 巡检间隔（秒）。一分钟一次足够：worker 载入面板都要 5 分钟，晚一分钟接上没有感觉。
SUPERVISE_SECONDS = 60

#: 起 worker 的互斥锁：巡检线程与 HTTP 请求可能同时判定「该续跑」，
#: 没有锁就会起两个 worker，两个进程抢同一份内存、写同一批行。
_SPAWN_LOCK = threading.Lock()
_START_LOCK = threading.Lock()


class ExploreError(Exception):
    """探索会话的对外错误（已经是中文，可以直接回给前端）。"""


def _connect():
    config = preset_store.db_config()
    return preset_store.MysqlPresetStore(config)._connect()  # noqa: SLF001 - 复用同一套连接参数


def ensure_schema() -> None:
    global _ready
    if _ready:
        return
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(DDL_SESSION.format(table=SESSION_TABLE))
        cur.execute(DDL_LOG.format(table=LOG_TABLE))
        # 老库补列：CREATE TABLE IF NOT EXISTS 不会给已有表加字段，
        # 而 current_rule / current_op 是「条件搜索」面板显示「正在计算什么」用的
        # （用户 2026-12-03 第 4 条）。缺列时页面那两行只能是空的，不会报错。
        _ensure_columns(cur, SESSION_TABLE, {
            "current_rule": "JSON DEFAULT NULL",
            "current_op": "VARCHAR(160) DEFAULT NULL",
            # worker 身份与续跑次数（2026-12-03 第 3 条：服务重启要接着上一次继续跑）。
            # worker_pid 用来判断「标着 running 的会话到底还有没有进程在干活」；
            # resume_count 给自动续跑封顶，避免一个必然失败的会话无限重试。
            "worker_pid": "INT DEFAULT NULL",
            "resume_count": "INT NOT NULL DEFAULT 0",
            # 市值分档（用户 2026-12-06）：搜索基础条件上再压一条市值约束，
            # 所有后代候选都继承它。空 = 不分档。
            "tier": "VARCHAR(8) DEFAULT NULL",
        })
    _ready = True


def _ensure_columns(cur: Any, table: str, columns: dict[str, str]) -> None:
    """按 information_schema 对比，逐个 ``ALTER TABLE ADD COLUMN`` 缺的列。"""
    cur.execute(
        "select column_name from information_schema.columns"
        " where table_schema = database() and table_name = %s",
        (table,),
    )
    have = set()
    for row in cur.fetchall():
        # information_schema 的列名是大写（COLUMN_NAME），连接也可能是普通元组游标 —— 两种都要认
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
        logger.info("条件探索：给 %s 补列 %s", table, name)


# ------------------------------------------------------------------ 门槛


def keepable(prob: Optional[float], n_signals: Optional[int],
             expectancy: Optional[float]) -> bool:
    """三条门槛是否同时满足。``None``（没算出来）一律不合格。"""
    if prob is None or n_signals is None or expectancy is None:
        return False
    return prob >= KEEP_P and n_signals >= KEEP_N and expectancy > 0


def avoidable(prob: Optional[float], n_signals: Optional[int],
              expectancy: Optional[float]) -> bool:
    """失败侧的镜像门槛：胜率 ≤ 40%（失败概率 ≥ 60%）、样本 ≥ 300、期望 < 0。

    和 :func:`keepable` 是同一组三条门槛，只是方向相反；``None``（没算出来）一律不合格。
    """
    if prob is None or n_signals is None or expectancy is None:
        return False
    return prob <= KEEP_FAIL_P and n_signals >= KEEP_N and expectancy < 0


# ------------------------------------------------------------------ 会话


def _now() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)


def running_session() -> Optional[dict[str, Any]]:
    ensure_schema()
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"select * from {SESSION_TABLE} where status = 'running' order by id desc limit 1"
        )
        return cur.fetchone()


def start(*, base_name: Optional[str], start_date: str, end_date: str,
          tier: Optional[str] = None, spawn: bool = True) -> dict[str, Any]:
    """开一条搜索会话。已经在跑就报错（总共只有一条任务）。

    ``tier`` 给了就表示「只在这一个市值档里搜」：worker 会把这条约束压到基础条件上，
    所有后代候选都继承它（用户 2026-12-06）。

    ``spawn=False`` 时只写会话行、不起 worker（定时作业用，见 :func:`ensure_running`）。
    """
    if tier:
        from . import tiers as _tiers
        _tiers.tier_bounds(tier)      # 未知档位直接报错，不静默当「全部分档」
    ensure_schema()
    # 先救一次：进程可能刚被重启过，会话还挂着 running 但没有 worker。
    # 直接判死会让用户「重启后搜索就没了」（用户 2026-12-03 第 3 条）。
    supervise()
    current = running_session()
    if current:
        raise ExploreError(f"已经有一条搜索在跑（id={current['id']}），先停止它")
    started = _now()
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"insert into {SESSION_TABLE} (status, base_name, tier, start_date, end_date,"
            " searched, kept, started_at, updated_at)"
            " values ('running', %s, %s, %s, %s, 0, 0, %s, %s)",
            (base_name, tier, start_date, end_date, started, started),
        )
        session_id = int(cur.lastrowid)
    if spawn:
        _spawn_worker(session_id)
    return {"id": session_id, "status": "running", "started_at": started.isoformat(" ")}


def ensure_running(*, base_name: Optional[str] = None, start_date: str,
                   end_date: str, tier: Optional[str] = None) -> dict[str, Any]:
    """定时作业入口（用户 2026-12-31）：没有在跑的会话就补一条。

    现状：会话只有在页面上点「开始搜索」才会建；被停止、或续跑次数用尽判 failed
    之后就永久停着（2026-12-06 那次一直停到今天）。这个入口给定时作业用 ——
    每次先看有没有 running 会话：有就什么都不做；有别的重作业占着机器
    （``.explore_hold``）就让位；否则开一条新的（起点 / 市场 / ST 与 worker 同一套常量）。

    **不在这里起 worker**：定时作业跑在 uvicorn 进程里，巡检线程（``supervise``）
    每 60 秒会把「标着 running 但没有 worker」的会话拉起来，起法与页面点开始完全一样
    （同一 cgroup，发版重启后按断点续跑）。这里再 spawn 一次只会和巡检抢。
    """
    ensure_schema()
    current = running_session()
    if current:
        return {"id": int(current["id"]), "created": False, "hold": None, "status": "running"}
    if hold_active():
        return {"id": None, "created": False, "hold": _read_hold(), "status": "hold"}
    created = start(base_name=base_name, start_date=start_date, end_date=end_date,
                    tier=tier, spawn=False)
    return {"id": int(created["id"]), "created": True, "hold": None, "status": "running"}


def stop() -> dict[str, Any]:
    """停止搜索。worker 每轮开头看一次状态，所以要到下一轮才会真的退出。"""
    ensure_schema()
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(f"select id from {SESSION_TABLE} where status = 'running' order by id desc limit 1")
        row = cur.fetchone()
        if not row:
            raise ExploreError("现在没有在跑的搜索")
        now = _now()
        cur.execute(
            f"update {SESSION_TABLE} set status = 'stopped', stopped_at = %s, updated_at = %s"
            " where id = %s",
            (now, now, row["id"]),
        )
    return {"id": int(row["id"]), "status": "stopped", "stopped_at": now.isoformat(" ")}


def status() -> dict[str, Any]:
    """最近一条会话 + 是否在跑。没有会话时 ``id`` 为 ``None``。

    先做一次**续跑检查**：``status='running'`` 但 worker 进程不在了（服务重启、
    发布清目录、被 OOM 杀掉），就把它重新拉起来接着跑（用户 2026-12-03 第 3 条）。
    页面每 15 秒轮询一次这个接口，等于自带一个免费的看门狗。
    """
    ensure_schema()
    supervise()
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(f"select * from {SESSION_TABLE} order by id desc limit 1")
        row = cur.fetchone()
        if not row:
            return {"id": None, "running": False, "searched": 0, "kept": 0,
                    "current_name": None, "current_score": None,
                    "current_rule": None, "current_op": None, "started_at": None}
        out = {
            "id": int(row["id"]),
            "running": row["status"] == "running",
            "status": row["status"],
            "base_name": row["base_name"],
            "start_date": _date(row["start_date"]),
            "end_date": _date(row["end_date"]),
            "searched": int(row["searched"] or 0),
            "kept": int(row["kept"] or 0),
            "current_name": row["current_name"],
            "current_score": _num(row["current_score"]),
            "current_rule": _json(row.get("current_rule")),
            "current_op": row.get("current_op"),
            "message": row["message"],
            "started_at": _stamp(row["started_at"]),
            "updated_at": _stamp(row["updated_at"]),
            "stopped_at": _stamp(row["stopped_at"]),
        }
    return out


#: 「历史条件」表可排序的列（用户 2026-12-02 第 2 条）。
#:
#: 白名单，不是把前端传来的字符串直接拼进 SQL —— ``order by`` 后面拼用户输入就是注入。
#: 键用前端那一列的名字，值是库里的真实列名。
SORT_COLUMNS: dict[str, str] = {
    "name": "name",
    "op": "op",
    "prob": "prob",
    "win": "avg_win",
    "loss": "avg_loss",
    "expect": "expct",
    "score": "score",
    "samples": "n_signals",
    "result": "kept",
    "created": "id",
}


def order_by_clause(sort: Optional[str], order: str = "desc") -> str:
    """把「排序键 + 方向」翻成 ``order by`` 子句（唯一出处，方便不起库就测）。

    白名单之外的一律退回默认（新的在上），绝不把入参拼进 SQL：``order by`` 后面
    拼用户输入就是注入。空值排最后（``col is null`` 先排 0/1），否则「没评分」的行
    会把降序第一页占满。第二键固定 ``id desc``，否则同分的行翻页会重复或漏行。
    """
    column = SORT_COLUMNS.get(str(sort or "").strip())
    if not column:
        return "id desc"
    direction = "asc" if str(order or "").strip().lower() == "asc" else "desc"
    return f"{column} is null, {column} {direction}, id desc"


def history(
    *, page: int = 1, size: int = 20, sort: Optional[str] = None, order: str = "desc"
) -> dict[str, Any]:
    """搜过的条件（分页）。默认新的在上；``sort`` 给了就按那一列排。

    ``page`` 从 1 开始（参照分析页分页）。排序一定要带 ``id desc`` 当第二键：分数相同的
    行（搜索会产出大量同分的微调版）在翻页时不加第二键会重复或漏行。
    """
    ensure_schema()
    page = max(1, int(page))
    size = min(200, max(1, int(size)))
    offset = (page - 1) * size
    order_by = order_by_clause(sort, order)
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(f"select count(*) as n from {LOG_TABLE}")
        total = int((cur.fetchone() or {}).get("n") or 0)
        cur.execute(
            f"select id, session_id, name, parent, op, rule, score, prob, avg_win, avg_loss, expct,"
            f" n_signals, kept, reason, created_at from {LOG_TABLE} order by {order_by}"
            " limit %s offset %s",
            (size, offset),
        )
        rows = cur.fetchall() or []
    items = [{
        "id": int(row["id"]),
        "session_id": int(row["session_id"]),
        "name": row["name"],
        "parent": row["parent"],
        "op": row["op"],
        # 规则 JSON 跟着行走：「历史条件」名字列的 tooltip 是规则预览（用户
        # 2026-12-03），前端拿它 + 下面三个执行口径自己拼，后端不拼文案
        # （条件文案在一处：前端的 formatRule，后端再写一份必然分叉）。
        "rule": _rule(row.get("rule")),
        "trading_days": EVAL_TRADING_DAYS,
        "markets": list(EVAL_MARKETS),
        "include_st": EVAL_INCLUDE_ST,
        "score": _num(row["score"]),
        "prob": _num(row["prob"]),
        "avg_win": _num(row["avg_win"]),
        "avg_loss": _num(row["avg_loss"]),
        "expectancy": _num(row["expct"]),
        "n_signals": None if row["n_signals"] is None else int(row["n_signals"]),
        "kept": bool(row["kept"]),
        "reason": row["reason"],
        "created_at": _stamp(row["created_at"]),
    } for row in rows]
    return {"page": page, "size": size, "total": total, "items": items}


def read_log(log_id: int) -> Optional[dict[str, Any]]:
    ensure_schema()
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(f"select * from {LOG_TABLE} where id = %s", (int(log_id),))
        row = cur.fetchone()
    return None if not row else dict(row)


def save_as_preset(log_id: int) -> dict[str, Any]:
    """把「历史条件」里的一条保存成正式选股条件（页面那一列的「保存」按钮）。

    规则 JSON 原样搬过去；分数与四个描述量一起写，**不重算** —— 页面显示的就是
    当时算出来的那几个数，重算会让两边对不上。

    同名已存在时直接报错，不覆盖：搜索会产出大量微调版，静默覆盖等于悄悄换掉
    一条正在被使用的条件。
    """
    row = read_log(log_id)
    if not row:
        raise ExploreError(f"历史记录里没有 id={log_id} 这一条")
    rule = row.get("rule")
    if isinstance(rule, (str, bytes)):
        try:
            rule = json.loads(rule)
        except ValueError as exc:
            raise ExploreError("这条候选的规则 JSON 已损坏，无法保存") from exc
    if not isinstance(rule, dict) or not rule:
        raise ExploreError("这条候选没有可保存的规则内容")

    name = str(row.get("name") or "").strip()
    if not name:
        raise ExploreError("这条候选没有名字，无法保存")

    score = _num(row.get("score"))
    prob = _num(row.get("prob"))
    try:
        record = presets.save(
            name,
            rule,
            overwrite=False,
            note="来自条件探索（搜索得到）",
            score=score,
            source=preset_store.SOURCE_SEARCH,
        )
    except presets.PresetExists as exc:
        raise ExploreError(f"已存在同名条件「{name}」，请先改名或删掉旧的") from exc
    except presets.PresetError as exc:
        raise ExploreError(str(exc)) from exc

    # 四个描述量一起写；缺哪个留 NULL（没算出来的数不编）
    if score is not None or prob is not None:
        try:
            presets.set_score(
                name,
                score,
                prob=prob,
                avg_win=_num(row.get("avg_win")),
                avg_loss=_num(row.get("avg_loss")),
                expectancy=_num(row.get("expct")),
                signals=None if row.get("n_signals") is None else int(row["n_signals"]),
            )
        except presets.PresetError as exc:
            raise ExploreError(str(exc)) from exc
    logger.info("条件探索：把 %s 保存为选股条件（分数 %s）", name, score)
    return {"name": record.get("name", name), "score": score, "prob": prob}


# ------------------------------------------------------------------ worker 记账


# ------------------------------------------------------------------ 断点续跑


def canon(rule: Any) -> str:
    """规则的规范形：剥掉节点 id、键排序。用来判断「这条是不是已经搜过」。

    worker 与 :func:`resume_progress` 必须用同一份实现，否则续跑后会把已经算过的
    候选重算一遍（一条 6~8 分钟，白白烧几小时）。
    """

    def strip(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: strip(value) for key, value in node.items() if key != "id"}
        if isinstance(node, list):
            return [strip(item) for item in node]
        return node

    return json.dumps(strip(rule), sort_keys=True, ensure_ascii=False)


def _pid_alive(pid: Any) -> bool:
    """进程还在不在。僵尸进程（Z）算不在 —— 它不可能再干活。"""
    if not pid:
        return False
    try:
        number = int(pid)
    except (TypeError, ValueError):
        return False
    try:
        os.kill(number, 0)
    except OSError:
        return False
    try:
        with open(f"/proc/{number}/stat", encoding="ascii") as handle:
            state = handle.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return True
    return state != "Z"


# ---- 让位给别的重作业（用户 2026-12-05：跑股票推荐时停搜索，跑完再开） ----

#: 占位文件：里面记着「谁让我们暂停」和那个进程的 pid。
#:
#: 存在且占位进程还活着 → :func:`supervise` 不续跑；占位进程死了 → 自动清掉。
#: 这比「暂停置位 + 人工恢复」稳：推荐脚本被 OOM 杀掉、机器重启、发布打断，
#: 都不会把搜索永久停在「暂停」上。
HOLD_FILE_NAME = ".explore_hold"


def _hold_path() -> Path:
    from src.platform.runtime.paths import get_data_dir

    return get_data_dir() / HOLD_FILE_NAME


def _read_hold() -> Optional[dict[str, Any]]:
    try:
        raw = _hold_path().read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_hold(reason: str, pid: int) -> None:
    path = _hold_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"reason": reason, "pid": int(pid), "at": _now().isoformat(" ")},
                       ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError:
        logger.warning("条件探索：写占位文件失败，暂停可能被巡检打断", exc_info=True)


def _clear_hold() -> None:
    try:
        _hold_path().unlink()
    except OSError:
        pass


def hold_active() -> bool:
    """现在是不是该让位。

    占位进程已经不在（推荐跑完、被杀、机器重启）就顺手清掉并返回 False ——
    遗留的占位文件不该让搜索永远不开工。
    """
    data = _read_hold()
    if data is None:
        return False
    pid = data.get("pid")
    if pid and _pid_alive(pid):
        return True
    _clear_hold()
    return False


def hold_pause(reason: str, *, pid: Optional[int] = None) -> Optional[dict[str, Any]]:
    """暂停搜索：挡住巡检 + 杀掉正在跑的 worker。

    **不改会话状态**（仍是 ``running``）：状态一改成 stopped，巡检就不会再拉起它，
    还得另存一个「该恢复哪条」的指针。保持 running + 占位文件，恢复时只是让巡检
    重新看到「running 但没进程」，它自己会按断点续跑。
    """
    _write_hold(reason, pid or os.getpid())
    session = running_session()
    if not session:
        return None
    worker = session.get("worker_pid")
    if worker and _pid_alive(worker):
        try:
            os.kill(int(worker), signal.SIGTERM)
        except (OSError, TypeError, ValueError):
            pass
    try:
        update_session(int(session["id"]), message=f"{reason}，已暂停（跑完自动继续）")
    except Exception:  # noqa: BLE001 - 记账失败不该挡着推荐开工
        logger.warning("条件探索：写暂停说明失败", exc_info=True)
    return session


def release_hold() -> Optional[dict[str, Any]]:
    """恢复搜索：清掉占位文件，并立刻巡检一次（不等那 60 秒）。

    同时把续跑计数清零：``MAX_RESUMES`` 是给「一起来就崩」的候选准备的，
    让位给推荐是**计划内**的中断，每天一次、不该吃掉崩溃预算
    （不清零的话，二十天之后一次正常发布就会把搜索判成 failed）。
    """
    _clear_hold()
    session = running_session()
    if session:
        try:
            with _connect() as conn, conn.cursor() as cur:
                cur.execute(
                    f"update {SESSION_TABLE} set resume_count = 0 where id = %s",
                    (int(session["id"]),),
                )
        except Exception:  # noqa: BLE001 - 清零失败只是少一次余量
            logger.warning("条件探索：清零续跑计数失败", exc_info=True)
    try:
        return supervise()
    except Exception:  # noqa: BLE001 - 恢复失败还有巡检线程兜底
        logger.exception("条件探索：恢复失败")
        return None


def resume_progress(session_id: int) -> dict[str, Any]:
    """从 ``screen_explore_log`` 重建 worker 的进度：已搜过哪些、搜了多少条。

    返回 ``seen``（规范形集合）、``tag``（名字里最大的版本号）、``searched``、
    ``kept``、``kept_rules``（成功侧：(分数, 名字, 规则)）、
    ``avoid_rules``（失败侧：(胜率, 名字, 规则)，胜率越低越"好"）。

    两侧靠日志里的 ``prob`` 分：胜率 ≤ ``KEEP_FAIL_P`` 的是失败侧（用户 2026-12-31
    起两侧都保留）。老数据没有 prob 列值（NULL）→ 算成功侧，和旧口径一致。
    """
    ensure_schema()
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"select name, rule, kept, score, prob from {LOG_TABLE}"
            " where session_id = %s order by id",
            (session_id,),
        )
        rows = [dict(row) for row in (cur.fetchall() or [])]
    seen: set[str] = set()
    kept_rules: list[tuple[float, str, dict]] = []
    avoid_rules: list[tuple[float, str, dict]] = []
    tag = 0
    kept = 0
    for row in rows:
        rule = _json(row.get("rule"))
        if isinstance(rule, dict):
            seen.add(canon(rule))
        match = re.search(r"-v(\d+)$", str(row.get("name") or ""))
        if match:
            tag = max(tag, int(match.group(1)))
        if row.get("kept"):
            kept += 1
            if isinstance(rule, dict):
                name = str(row.get("name") or "")
                prob = _num(row.get("prob"))
                if prob is not None and prob <= 100.0 * KEEP_FAIL_P:
                    avoid_rules.append((prob, name, rule))
                else:
                    kept_rules.append((float(row.get("score") or 0), name, rule))
    return {
        "seen": seen,
        "tag": tag,
        "searched": len(rows),
        "kept": kept,
        "kept_rules": kept_rules,
        "avoid_rules": avoid_rules,
    }


def _bump_resume(session_id: int, count: int) -> None:
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"update {SESSION_TABLE} set resume_count = %s, updated_at = %s where id = %s",
            (count, _now(), session_id),
        )


def supervise() -> Optional[dict[str, Any]]:
    """让「标着 running 的会话」真的有一个进程在跑；没有就拉起来。

    运行时机：服务启动（:func:`ensure_started`）、后台线程每 60 秒一次、
    ``GET /status`` 与 ``POST /start`` 之前各一次。所以发布重启、机器重启、
    worker 被 OOM 杀掉之后，搜索都会自己接上，而不是停在那儿等人点。

    封顶 ``MAX_RESUMES`` 次：真的每次起来就崩的候选不能让机器无限重试。
    """
    session = running_session()
    if not session:
        return None
    # 有别的重作业占着机器（股票推荐）就先别续跑：两个全市场面板同时在场会 OOM。
    if hold_active():
        return None
    if _pid_alive(session.get("worker_pid")):
        return session

    resumes = int(session.get("resume_count") or 0)
    if resumes >= MAX_RESUMES:
        finish(
            int(session["id"]),
            f"意外中断 {resumes} 次（服务重启 / 进程被杀），已停止；可重新开始搜索",
            status="failed",
        )
        logger.warning("条件探索：会话 %s 续跑次数用尽，停止", session["id"])
        return None

    with _SPAWN_LOCK:
        # 拿到锁再确认一次：巡检线程和 HTTP 请求可能同时进来，不能起两个 worker
        again = running_session()
        if not again or _pid_alive(again.get("worker_pid")):
            return again
        try:
            _bump_resume(int(again["id"]), resumes + 1)
            _spawn_worker(int(again["id"]))
            update_session(
                int(again["id"]),
                message=f"服务重启，已从断点继续（第 {resumes + 1} 次续跑）",
            )
        except Exception:  # noqa: BLE001 - 拉起失败不该让看状态 500
            logger.exception("条件探索：续跑 worker 失败")
        return again


def resume(session_id: Optional[int] = None) -> dict[str, Any]:
    """把一条被中断的会话接着跑（用户 2026-12-03 第 3 条）。

    「被中断」= 服务重启 / worker 被杀 / 机器重启。「服务重启自动续跑」由
    :func:`supervise` 负责；这里是**手动**入口：上次那条已经被旧机制判死
    （status 已经是 stopped/failed）时，用户可以点「继续上一次搜索」把它接上，
    而不是从 0 开始重搜。

    断点来自 ``screen_explore_log``：已经算过多少条、留下哪些，都不会重算。
    """
    ensure_schema()
    current = running_session()
    if current:
        raise ExploreError(f"已经有一条搜索在跑（id={current['id']}），先停止它")
    with _connect() as conn, conn.cursor() as cur:
        if session_id:
            cur.execute(f"select * from {SESSION_TABLE} where id = %s", (session_id,))
        else:
            cur.execute(
                f"select * from {SESSION_TABLE} where searched > 0 order by id desc limit 1"
            )
        row = cur.fetchone()
    if not row:
        raise ExploreError("没有可继续的搜索：先开始一次搜索")
    if row["status"] not in ("stopped", "failed", "running"):
        raise ExploreError(f"会话状态是 {row['status']}，不能继续")
    target = int(row["id"])
    now = _now()
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"update {SESSION_TABLE} set status = 'running', stopped_at = NULL,"
            " updated_at = %s, message = %s where id = %s",
            (now, "继续上一次搜索，从断点接着算", target),
        )
    _spawn_worker(target)
    return {
        "id": target,
        "status": "running",
        "searched": int(row.get("searched") or 0),
        "kept": int(row.get("kept") or 0),
    }


def _supervise_loop() -> None:
    while True:
        time.sleep(SUPERVISE_SECONDS)
        try:
            supervise()
        except Exception:  # noqa: BLE001 - 巡检线程绝不能死
            logger.exception("条件探索：巡检失败")


_started = False


def ensure_started() -> None:
    """随服务启动注册：立刻接上一次没跑完的搜索，然后每分钟巡检一次。"""
    global _started
    with _START_LOCK:
        if _started:
            return
        _started = True
    try:
        supervise()
    except Exception:  # noqa: BLE001 - 启动阶段数据库可能还没就绪
        logger.exception("条件探索：启动时续跑检查失败")
    threading.Thread(target=_supervise_loop, name="explore-supervisor", daemon=True).start()


def read_session(session_id: int) -> Optional[dict[str, Any]]:
    ensure_schema()
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(f"select * from {SESSION_TABLE} where id = %s", (session_id,))
        row = cur.fetchone()
        return None if not row else dict(row)


def update_session(session_id: int, **fields: Any) -> None:
    """worker 更新进度。只允许白名单字段，避免拼出奇怪的 SQL。"""
    allowed = {
        "status", "searched", "kept", "current_name", "current_score", "current_rule",
        "current_op", "message", "stopped_at", "worker_pid",
    }
    picked = {key: value for key, value in fields.items() if key in allowed}
    if not picked:
        return
    # JSON 列要自己序列化：mysql 驱动不认识 dict
    if "current_rule" in picked and picked["current_rule"] is not None:
        picked["current_rule"] = json.dumps(picked["current_rule"], ensure_ascii=False)
    picked["updated_at"] = _now()
    columns = ", ".join(f"{key} = %s" for key in picked)
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"update {SESSION_TABLE} set {columns} where id = %s",
            (*picked.values(), session_id),
        )


def finish(session_id: int, message: str, *, status: str = "stopped") -> None:
    """把会话收尾成 stopped / failed。**幂等**：已经不是 running 就什么都不做。

    为什么必须有这个函数（2026-12-02 的线上事故）
    -------------------------------------------
    worker 在两条路径上会自己退出：基础条件已经变异不出新条件、以及进程正常结束。
    原来这两处只写了一句 ``message`` 就 ``break`` / ``return``，``status`` 还停在
    ``running``。于是页面永远显示「搜索中」，而 ``start()`` 又因为「已有一条在跑」
    拒绝新搜索 —— 用户看到的是一台卡死的机器，实际什么进程都没有。
    """
    now = _now()
    ensure_schema()
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"update {SESSION_TABLE} set status = %s, stopped_at = %s, updated_at = %s,"
            " message = %s where id = %s and status = 'running'",
            (status, now, now, message[:250], session_id),
        )


def log_result(*, session_id: int, name: str, parent: Optional[str], op: Optional[str],
               rule: dict[str, Any], result: dict[str, Any], kept: bool,
               reason: Optional[str]) -> int:
    """记一条搜过的条件。**失败的候选也记** —— 历史里要能看到搜过什么。"""
    ensure_schema()
    prob = result.get("win_rate")
    expct = result.get("expectancy")
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"insert into {LOG_TABLE} (session_id, name, parent, op, rule, score, prob,"
            " avg_win, avg_loss, expct, n_signals, kept, reason, created_at)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                session_id, name, parent, op, json.dumps(rule, ensure_ascii=False),
                result.get("score"),
                None if prob is None else round(float(prob) * 100, 2),
                _pct(result.get("avg_win")),
                _pct(result.get("avg_loss")),
                _pct(expct),
                result.get("signals"),
                1 if kept else 0,
                reason,
                _now(),
            ),
        )
        return int(cur.lastrowid)


# ------------------------------------------------------------------ 格式工具


def _rule(value: Any) -> Optional[dict[str, Any]]:
    """规则 JSON 列可能是 dict、字符串或 bytes（驱动不同写法），统一成 dict。

    解析不出来时返回 ``None``：前端据此退化成「只显示名字」，绝不因为一条坏数据
    让整页表格炸掉。
    """
    rule = value
    if isinstance(rule, (str, bytes)):
        try:
            rule = json.loads(rule)
        except (TypeError, ValueError):
            return None
    return rule if isinstance(rule, dict) and rule else None


def _num(value: Any) -> Optional[float]:
    return None if value is None else float(value)


def _json(value: Any) -> Any:
    """MySQL 的 JSON 列回来可能是 str、bytes 或已经解析好的对象。"""
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _pct(value: Any) -> Optional[float]:
    """打分返回的是小数（0.1234），库里的列按百分数存（12.34）。"""
    return None if value is None else round(float(value) * 100, 3)


def _date(value: Any) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _stamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value)


#: 找 worker 脚本的候选根目录，**顺序有意义**（见 :func:`_worker_script`）。
WORKER_SCRIPT_BASES: tuple[Path, ...] = (
    Path("/opt/PanWatch/app"),
    Path("/opt/PanWatch"),
    Path(__file__).resolve().parents[4],
)


def _worker_script() -> Path:
    """找 ``scripts/explore_worker.py``：**先看部署目录 app/，再看 /opt/PanWatch**。

    顺序不能反（2026-12-03 踩过）：``deploy/10-publish.sh`` 只铺 ``/opt/PanWatch/app``，
    不碰 ``/opt/PanWatch/scripts``。原来这里先找后者，于是每次发版跑的都是上一次手工
    拷过去的那份 worker —— 后端已经支持断点续跑，worker 还是旧版，续跑等于从 0 重来，
    而且**一点报错都没有**。让部署目录优先，发布一次就同步一次。
    """
    for base in WORKER_SCRIPT_BASES:
        candidate = base / "scripts" / "explore_worker.py"
        if candidate.exists():
            return candidate
    raise ExploreError("找不到 scripts/explore_worker.py，搜索无法启动")


def _spawn_worker(session_id: int) -> None:
    """后台起 worker。子进程独立会话，服务重启不会连带杀掉它。"""
    script = _worker_script()
    log_dir = Path(os.environ.get("PANWATCH_DATA_DIR") or "/opt/PanWatch/data")
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"explore_{session_id}.log"
    env = dict(os.environ)
    # 内存看门狗的退出路径要知道自己在哪条会话里，才能把 failed + 原因写回去
    env["EXPLORE_SESSION_ID"] = str(session_id)
    with open(log_path, "ab") as handle:
        child = subprocess.Popen(  # noqa: S603 - 固定脚本路径 + 固定参数
            [sys.executable, str(script), "--session", str(session_id)],
            stdout=handle, stderr=subprocess.STDOUT, env=env,
            start_new_session=True, close_fds=True,
        )
    # 记下 pid：巡检靠它判断「这条 running 的会话还有没有进程在干活」。
    # 记不上也不致命 —— worker 启动时自己还会再写一次。
    try:
        update_session(session_id, worker_pid=child.pid)
    except Exception:  # noqa: BLE001
        logger.exception("条件探索：记录 worker pid 失败")
