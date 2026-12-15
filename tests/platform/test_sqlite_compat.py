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
    # 必须按本地时区展开：MySQL 的 NOW() 用会话时区，SQLite 的 CURRENT_TIMESTAMP 是 UTC，
    # 直接用会差 8 小时（见 sqlite_compat 里的注释）。
    assert "datetime('now','localtime')" in got
    assert "CURRENT_TIMESTAMP" not in got


def test_curdate_uses_local_time(conn):
    got = conn.plan("SELECT * FROM t WHERE d = CURDATE()")[0]
    assert "date('now','localtime')" in got
    got = conn.plan("SELECT * FROM t WHERE d >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)")[0]
    assert "localtime" in got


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


def test_locate_registered(conn):
    """分析页主表的 ST 判定用 LOCATE；缺它会整个 /api/stocks/market-table 503。"""
    row = conn.execute("SELECT LOCATE('ST', UPPER(REPLACE(' st 股份', ' ', ''))) AS p").fetchone()
    assert row["p"] == 1
    assert conn.execute("SELECT LOCATE('ST', '平安银行') AS p").fetchone()["p"] == 0
    # 参数顺序是 MySQL 的（子串在前），要显式断言方向，否则写成 instr 的顺序也「恰好能跑」
    assert conn.execute("SELECT LOCATE('bc', 'abcd') AS p").fetchone()["p"] == 2
    assert conn.execute("SELECT LOCATE('bc', 'abcd', 3) AS p").fetchone()["p"] == 0


def test_substring_index_registered(conn):
    """fork_market 用 SUBSTRING_INDEX(GROUP_CONCAT(... ORDER BY ...), ',', 1) 取状态。"""
    assert conn.execute("SELECT SUBSTRING_INDEX('a,b,c', ',', 1) AS x").fetchone()["x"] == "a"
    assert conn.execute("SELECT SUBSTRING_INDEX('a,b,c', ',', -1) AS x").fetchone()["x"] == "c"
    assert conn.execute("SELECT SUBSTRING_INDEX('a,b,c', ',', 5) AS x").fetchone()["x"] == "a,b,c"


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
            files.extend(p for p in r.rglob("*.py")
                         if "__pycache__" not in str(p)
                         # 翻译器自身的 docstring 里有方言示例，不是 SQL 使用方
                         and p.name != "sqlite_compat.py")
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
                up = piece.upper()
                for b in banned:
                    if b in up:
                        bad.append(f"{f.name}: 残留 {b} | {piece[:110]}")
                # UPDATE 连表必须被翻成 UPDATE ... FROM；漏翻会在 SQLite 里
                # 报 near "<alias>": syntax error，而调用方常常只记一条 warning。
                if up.lstrip().startswith("UPDATE") and re.search(r"\bJOIN\b", up):
                    bad.append(f"{f.name}: UPDATE 连表未翻译 | {piece[:110]}")
    assert checked > 0
    assert not bad, "以下 SQL 有方言残留/翻译失败：\n" + "\n".join(bad[:8])


# ------------------------------------------------------------ UPDATE ... JOIN
def test_update_join_plain_table(conn):
    """MySQL 的 UPDATE 连表 -> UPDATE ... FROM，且 SET 里必须剥掉别名前缀。

    SQLite 的 SET 子句不接受 `d.col`，漏剥会让整条语句语法错。管道里
    ma.compute_for_date 就长这样，失败后 close_adj 会全变 NULL。
    """
    conn._raw.execute("CREATE TABLE _tmp_ma (symbol TEXT, trade_date TEXT, ma5 REAL, close_adj REAL)")
    conn._raw.execute("INSERT INTO _tmp_ma VALUES ('sh600519','2026-12-11', 1500.0, 1903.4028)")
    conn._raw.execute("INSERT INTO t (k,v) VALUES ('sh600519', 0)")
    conn._raw.execute("ALTER TABLE t ADD COLUMN ma5 REAL")
    conn._raw.execute("ALTER TABLE t ADD COLUMN close_adj REAL")
    conn._raw.commit()

    sql = ("UPDATE t d JOIN _tmp_ma x ON x.symbol=d.k "
           "SET d.`ma5`=x.`ma5`, d.`close_adj`=x.`close_adj`")
    for piece in conn.plan(sql):
        assert "SET d." not in piece, piece
        conn._raw.execute(piece)
    row = conn.execute("SELECT ma5, close_adj FROM t WHERE k='sh600519'").fetchone()
    assert row["ma5"] == 1500.0 and row["close_adj"] == 1903.4028


def test_update_join_derived_table_with_where(conn):
    """JOIN 派生表 + SET 后带 WHERE（真实写法，漏翻会报 near "si": syntax error）。"""
    conn._raw.execute("INSERT INTO t (k,v) VALUES ('a', 1), ('b', 2)")
    conn._raw.execute("CREATE TABLE info (symbol TEXT, list_date TEXT, enable INTEGER)")
    conn._raw.execute("INSERT INTO info VALUES ('a', NULL, 1), ('b', NULL, 0)")
    conn._raw.commit()

    sql = """UPDATE info si
               JOIN (SELECT k AS symbol, v AS d FROM t) x ON x.symbol = si.symbol
                SET si.list_date = x.d
              WHERE si.list_date IS NULL AND si.enable=1"""
    for piece in conn.plan(sql):
        conn._raw.execute(piece)
    rows = dict(conn.execute("SELECT symbol, list_date FROM info").fetchall() and
                [(r["symbol"], r["list_date"]) for r in conn.execute("SELECT symbol,list_date FROM info").fetchall()])
    assert rows["a"] == "1"            # 被更新
    assert rows["b"] is None           # enable=0，没被动


def test_begin_commit_persists(tmp_path, monkeypatch):
    """显式 begin() 之后 commit() 必须真的提交。

    2026-12-15 的 bug：commit() 原本是 no-op（按 isolation_level=None 的 autocommit
    语义写），而股票推荐的 replace_day() 是 begin → 删 → 插 → commit，事务一直开着，
    with 块结束 close() 被回滚 —— 81 条推荐一条没落库，函数却返回 1、运行记录还是 done。
    """
    monkeypatch.setenv("STOCK_DB_ENGINE", "sqlite")
    path = str(tmp_path / "stock.db")
    monkeypatch.setenv("STOCK_DB_SQLITE", path)
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v INTEGER)")
    raw.commit()
    raw.close()

    c = sc.connect(database="stock")
    with c:
        c.begin()
        c.begin()  # 幂等：已在事务里再 BEGIN 不该炸
        c.execute("INSERT INTO t (k, v) VALUES (%s, %s)", ("a", 1))
        c.commit()

    assert sqlite3.connect(path).execute("SELECT count(*) FROM t WHERE k='a'").fetchone()[0] == 1


def test_begin_rollback_discards(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_DB_ENGINE", "sqlite")
    path = str(tmp_path / "stock.db")
    monkeypatch.setenv("STOCK_DB_SQLITE", path)
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v INTEGER)")
    raw.commit()
    raw.close()

    c = sc.connect(database="stock")
    with c:
        c.begin()
        c.execute("INSERT INTO t (k, v) VALUES (%s, %s)", ("a", 1))
        c.rollback()

    assert sqlite3.connect(path).execute("SELECT count(*) FROM t").fetchone()[0] == 0


def test_all_sql_files_translate(conn):
    """sql/*.sql 里的 DDL 也必须能建出来。

    这是之前的盲区：只扫了 .py 里的字符串，而管道真正的建表语句在
    sql/schema.sql、sql/predict.sql 这些文件里（含 COMMENT / ENGINE /
    AUTO_INCREMENT）。predict_daily 就是在这里挂的。
    """
    import os

    roots = [REPO / "sql", pathlib.Path(os.environ.get("STOCK_PIPE_DIR") or "/opt/stock") / "sql"]
    checked = 0
    bad = []
    for root in roots:
        if not root.is_dir():
            continue
        for f in sorted(root.glob("*.sql")):
            text = f.read_text(encoding="utf-8", errors="ignore")
            body = sc._strip_comments(text)
            for stmt in sc._split_ddl(body):
                st = stmt.strip()
                if not st or not re.match(r"^(CREATE|ALTER)\b", st, re.I):
                    continue
                checked += 1
                try:
                    conn._raw.execute(st)
                except Exception as e:  # noqa: BLE001
                    bad.append(f"{f.name}: {type(e).__name__}: {e} | {st[:80]}")
    if checked == 0:
        pytest.skip("本机没有 sql/*.sql（管道仓库不在默认路径）")
    assert not bad, "以下 sql 文件语句建不出来：\n" + "\n".join(bad[:8])


def test_information_schema_db_size(conn):
    row = conn.execute(
        "SELECT ROUND(SUM(data_length+index_length)/1024/1024,1) AS mb "
        "FROM information_schema.tables WHERE table_schema=DATABASE()").fetchone()
    assert row and "mb" in row and row["mb"] is not None and row["mb"] >= 0


def test_year_month_day_and_timestampdiff(conn):
    conn.execute("INSERT INTO t (k, v, note, d) VALUES (%s, %s, %s, %s)",
                 ("a", 1, "x", "2026-12-15 10:00:00"))
    row = conn.execute(
        "SELECT YEAR(d) y, MONTH(d) m, DAY(d) dd, "
        "TIMESTAMPDIFF(SECOND, d, '2026-12-15 10:01:30') s, "
        "TIMESTAMPDIFF(DAY, d, '2026-12-17 10:00:00') dd2 "
        "FROM t WHERE k=%s", ("a",)).fetchone()
    assert (row["y"], row["m"], row["dd"], row["s"], row["dd2"]) == (2026, 12, 15, 90, 2)
