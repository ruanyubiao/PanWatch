#!/usr/bin/env python3
"""sqlite_compat（MySQL -> SQLite 兼容层）单测。

两条硬指标：
1. 仓库里**每一条**真实 DDL 都能被翻译并执行（否则线上启动就挂）。
2. 仓库里**每一条**真实 SQL 翻译后不留 MySQL 方言残留。
其余用例覆盖 install() 语义、类型还原、SHOW INDEX、参数化 INTERVAL 等。
"""
from __future__ import annotations

import pathlib
import re
import sqlite3
import sys
from datetime import datetime
from decimal import Decimal

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from src.platform.persistence import sqlite_compat as sc  # noqa: E402


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_DB_ENGINE", "sqlite")
    monkeypatch.setenv("STOCK_DB_SQLITE", str(tmp_path / "stock.db"))
    monkeypatch.setenv("PRESET_DB_SQLITE", str(tmp_path / "screen.db"))
    path = str(tmp_path / "stock.db")
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v INTEGER, note TEXT, d TEXT)")
    raw.execute("CREATE INDEX idx_v ON t (v)")
    raw.commit()
    raw.close()
    c = sc.connect(database="stock")
    yield c
    c.close()


# ------------------------------------------------------------ 基础翻译
def test_params_and_now(conn):
    got = conn.plan("SELECT * FROM t WHERE v=%s AND d < NOW()", (1,))[0]
    assert "?" in got and "%s" not in got
    assert "CURRENT_TIMESTAMP" in got


def test_if_becomes_iif(conn):
    got = conn.plan("SELECT IF(v>0,1,0) AS x FROM t")[0]
    assert "IIF(" in got.upper()


def test_interval_param(conn):
    got = conn.plan("SELECT * FROM t WHERE d >= CURDATE() - INTERVAL %s DAY", (30,))[0]
    assert "'-' || ? || ' days'" in got
    direct = sqlite3.connect(":memory:").execute(
        "SELECT date('2026-12-11', '-' || ? || ' days')", (30,)).fetchone()[0]
    assert direct == "2026-11-11"


def test_interval_literal(conn):
    got = conn.plan("DELETE FROM t WHERE d < CURDATE() - INTERVAL 7 DAY")[0]
    assert "-7 day" in got or "-7 days" in got


def test_date_format_registered(conn):
    row = conn.execute("SELECT DATE_FORMAT('2026-12-11 10:30:00','%Y-%m') AS m").fetchone()
    assert row["m"] == "2026-12"


def test_group_concat_separator(conn):
    got = conn.plan("SELECT GROUP_CONCAT(k SEPARATOR '|') FROM t")[0]
    assert "group_concat(k, '|')" in got.lower()


def test_upsert_conflict_target(conn):
    sql = ("INSERT INTO t (k,v,note) VALUES (%s,%s,%s) "
           "ON DUPLICATE KEY UPDATE v=VALUES(v), note=VALUES(note)")
    conn.execute(sql, ("a", 1, "x"))
    conn.execute(sql, ("a", 2, "y"))
    assert conn.execute("SELECT * FROM t WHERE k=%s", ("a",)).fetchone() == {
        "k": "a", "v": 2, "note": "y", "d": None}


def test_upsert_keeps_old_on_null(conn):
    """管道真实语义：新值为 NULL 时不覆盖旧值。"""
    sql = ("INSERT INTO t (k,note) VALUES (%s,%s) "
           "ON DUPLICATE KEY UPDATE note=IF(VALUES(note) IS NULL,note,VALUES(note))")
    conn.execute(sql, ("a", "keep"))
    conn.execute(sql, ("a", None))
    assert conn.execute("SELECT note FROM t WHERE k='a'").fetchone()["note"] == "keep"


def test_insert_ignore_and_replace(conn):
    assert "INSERT OR IGNORE" in conn.plan("INSERT IGNORE INTO t (k) VALUES (%s)", ("a",))[0].upper()
    assert "INSERT OR REPLACE" in conn.plan("REPLACE INTO t (k) VALUES (%s)", ("a",))[0].upper()


def test_show_index(conn):
    rows = conn.execute("SHOW INDEX FROM t").fetchall()
    assert "idx_v" in {r["key_name"] for r in rows}


def test_information_schema_columns(conn):
    rows = conn.execute(
        "SELECT COLUMN_NAME FROM information_schema.columns "
        "WHERE table_schema=DATABASE() AND table_name=%s", ("t",)).fetchall()
    assert {"k", "v", "note", "d"} <= {r["COLUMN_NAME"] for r in rows}


def test_information_schema_tables(conn):
    rows = conn.execute("SELECT TABLE_NAME FROM information_schema.tables").fetchall()
    assert "t" in {r["TABLE_NAME"] for r in rows}


def test_set_names_is_noop(conn):
    assert conn.plan("SET NAMES utf8mb4") == []


def test_version_placeholder(conn):
    row = conn.execute("SELECT VERSION() AS v").fetchone()
    assert "sqlite" in row["v"]


# ------------------------------------------------------------ DDL
def test_create_table_split_indexes(conn):
    ddl = """CREATE TABLE IF NOT EXISTS `x1` (
      `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
      `symbol` VARCHAR(16) NOT NULL,
      `cap` DECIMAL(18,4) DEFAULT NULL,
      PRIMARY KEY (`id`),
      UNIQUE KEY `idx_symbol` (`symbol`),
      KEY `idx_cap` (`cap`)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""
    stmts = conn.plan(ddl)
    assert len(stmts) == 3, stmts
    for st in stmts:
        conn._raw.execute(st)
    idx = {r[1] for r in conn._raw.execute("PRAGMA index_list(\"x1\")")}
    assert {"idx_symbol", "idx_cap"} <= idx


def test_alter_add_column_strips_after(conn):
    stmts = conn.plan("ALTER TABLE `t` ADD COLUMN `x2` TINYINT(1) NOT NULL DEFAULT 0 AFTER `v`")
    assert len(stmts) == 1 and "AFTER" not in stmts[0].upper()


def test_alter_add_column_skipped_when_exists(conn):
    assert conn.plan("ALTER TABLE `t` ADD COLUMN `v` INTEGER") == []


def test_alter_add_key_becomes_create_index(conn):
    stmts = conn.plan("ALTER TABLE t ADD KEY idx_note (note)")
    assert stmts and "CREATE INDEX IF NOT EXISTS" in stmts[0] and "idx_note" in stmts[0]
    assert "ADD COLUMN" not in stmts[0].upper()


def test_alter_add_unique_key(conn):
    stmts = conn.plan("ALTER TABLE t ADD UNIQUE KEY uq_note (note)")
    assert stmts and "CREATE UNIQUE INDEX" in stmts[0]


def test_alter_disable_enable_keys_noop(conn):
    assert conn.plan("ALTER TABLE `t` DISABLE KEYS") == []
    assert conn.plan("ALTER TABLE `t` ENABLE KEYS") == []


def test_create_table_skipped_when_exists(conn):
    """表已存在时，MySQL 原生 DDL 必须被跳过而不是抛解析错。"""
    assert conn.plan("""CREATE TABLE IF NOT EXISTS t (k TEXT PRIMARY KEY)
                        ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""") == []


# ------------------------------------------------------------ 类型
def test_decimal_and_datetime_norm(conn):
    conn.execute("INSERT INTO t (k,v,d) VALUES (%s,%s,%s)",
                 ("x", 1, datetime(2026, 12, 11, 10, 0, 0)))
    row = conn.execute("SELECT d FROM t WHERE k='x'").fetchone()
    assert isinstance(row["d"], datetime)
    assert sc._norm_value(Decimal("1.5")) == 1.5


def test_lastrowid(conn):
    cur = conn.execute("INSERT INTO t (k,v) VALUES (%s,%s)", ("z", 9))
    assert cur.lastrowid and cur.lastrowid > 0


def test_install_registers_pymysql(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_DB_ENGINE", "sqlite")
    monkeypatch.setenv("STOCK_DB_SQLITE", str(tmp_path / "stock.db"))
    sqlite3.connect(str(tmp_path / "stock.db")).close()
    saved = {k: v for k, v in sys.modules.items() if k == "pymysql" or k.startswith("pymysql.")}
    try:
        assert sc.install() is True
        import pymysql  # noqa: PLC0415
        assert getattr(pymysql, "__sqlite_compat__", False)
        c = pymysql.connect(database="stock")
        c.close()
    finally:
        for k in [k for k in sys.modules if k == "pymysql" or k.startswith("pymysql.")]:
            del sys.modules[k]
        sys.modules.update(saved)


# ------------------------------------------------------------ 真实代码全量扫描
def _sql_blobs(path: pathlib.Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="ignore")
    out = []
    for m in re.finditer(r'"""(.*?)"""|\'\'\'(.*?)\'\'\'', text, re.S):
        body = m.group(1) or m.group(2) or ""
        if re.search(r"\b(SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|SHOW)\b", body, re.I):
            n = [0]

            def _ph(_m, _n=n):  # 每个占位唯一，避免列名重复
                _n[0] += 1
                return "_ph%d" % _n[0]

            for _ in range(4):  # f-string 模板可能多层 {} 嵌套
                nxt = re.sub(r"\{[^{}]*\}", _ph, body)
                if nxt == body:
                    break
                body = nxt
            out.append(body.strip())
    return out


def _files() -> list[pathlib.Path]:
    files = []
    for r in (REPO / "src", REPO / "scripts"):
        if r.exists():
            files.extend(p for p in r.rglob("*.py") if "__pycache__" not in str(p))
    return files


def test_every_real_ddl_translates(conn):
    bad, checked = [], 0
    for f in _files():
        for blob in _sql_blobs(f):
            for stmt in re.split(r";\s*\n", blob):
                s = stmt.strip()
                if not re.match(r"^\s*(CREATE\s+TABLE|ALTER\s+TABLE)", s, re.I):
                    continue
                checked += 1
                try:
                    for piece in conn.plan(s):
                        conn._raw.execute(piece)
                except Exception as e:  # noqa: BLE001
                    bad.append(f"{f.name}: {type(e).__name__}: {e} | {s[:90]}")
    assert checked > 0, "没扫到 DDL，提取逻辑失效"
    assert not bad, "以下 DDL 无法翻译/执行：\n" + "\n".join(bad[:8])


def test_every_real_sql_translates(conn):
    banned = ("ON DUPLICATE", "LAST_INSERT_ID", "CURDATE()", "NOW()", "AUTO_INCREMENT")
    bad, checked = [], 0
    for f in _files():
        for blob in _sql_blobs(f):
            s = blob.strip()
            if not re.match(r"^(SELECT|INSERT|UPDATE|DELETE|WITH|SHOW)", s, re.I):
                continue
            checked += 1
            try:
                pieces = conn.plan(s, ())
            except Exception as e:  # noqa: BLE001
                bad.append(f"{f.name}: {type(e).__name__}: {e}")
                continue
            for piece in pieces:
                for b in banned:
                    if b in piece.upper():
                        bad.append(f"{f.name}: 残留 {b} | {piece[:110]}")
    assert checked > 0
    assert not bad, "以下 SQL 有方言残留/翻译失败：\n" + "\n".join(bad[:8])
