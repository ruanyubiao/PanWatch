"""MySQL -> SQLite 兼容层（fork 私有）。

把 pymysql 的连接/游标/方言整体映射到本地 SQLite 文件，使现有代码
（几十处 `import pymysql; pymysql.connect(...)`、`%s` 占位符、
``ON DUPLICATE KEY UPDATE``、``information_schema``、MySQL DDL）无需改写调用点。

启用：每个进程调用一次 ``sqlite_compat.install()``，注册 sys.modules['pymysql']。

库名 -> 文件：
    stock    -> STOCK_DB_SQLITE   (默认 /opt/PanWatch/data/stock.db)
    panwatch -> PRESET_DB_SQLITE  (默认 /opt/PanWatch/data/fork.db)

回滚：STOCK_DB_ENGINE=mysql 或去掉 install() 调用，即恢复 pymysql。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import threading
import types
from datetime import date, datetime
from decimal import Decimal

__all__ = [
    "connect", "install", "enabled", "err", "cursors", "escape", "SSCursor",
    "MySQLError", "DatabaseError", "IntegrityError", "OperationalError",
    "ProgrammingError", "InterfaceError", "NotSupportedError", "DataError",
    "InternalError",
]

MySQLError = Exception
DatabaseError = sqlite3.DatabaseError
IntegrityError = sqlite3.IntegrityError
OperationalError = sqlite3.OperationalError
ProgrammingError = sqlite3.ProgrammingError
InterfaceError = sqlite3.InterfaceError
NotSupportedError = sqlite3.NotSupportedError
DataError = sqlite3.DataError
InternalError = sqlite3.InternalError

err = types.SimpleNamespace(
    MySQLError=MySQLError, Error=MySQLError, DatabaseError=DatabaseError,
    IntegrityError=IntegrityError, OperationalError=OperationalError,
    ProgrammingError=ProgrammingError, InterfaceError=InterfaceError,
    NotSupportedError=NotSupportedError, DataError=DataError,
    InternalError=InternalError, Warning=Exception,
)

DEFAULT_PATHS = {
    "stock": ("STOCK_DB_SQLITE", "/opt/PanWatch/data/stock.db"),
    "panwatch": ("PRESET_DB_SQLITE", "/opt/PanWatch/data/fork.db"),
    "screen": ("PRESET_DB_SQLITE", "/opt/PanWatch/data/fork.db"),
}

_TRUTHY = {"1", "sqlite", "true", "yes", "on"}
_lock = threading.Lock()
_pk_cache: dict[str, tuple[str, ...]] = {}
# 日期字符串 -> datetime/date。交易日状态/时间戳的取值集合很小，缓存命中率极高。
_DT_CACHE: dict[str, object] = {}


def enabled() -> bool:
    return (os.environ.get("STOCK_DB_ENGINE") or "sqlite").strip().lower() in _TRUTHY


def resolve_path(database: str | None) -> str:
    key = (database or "stock").strip().lower()
    env_key, default = DEFAULT_PATHS.get(key, (f"{key.upper()}_DB_SQLITE", f"/opt/PanWatch/data/{key}.db"))
    return os.environ.get(env_key) or default


_RE_INTERVAL_SUB = re.compile(
    r"DATE_SUB\(\s*(NOW\(\)|CURDATE\(\))\s*,\s*INTERVAL\s+(\d+)\s+(DAY|HOUR|MINUTE)\s*\)", re.I)
_RE_INTERVAL_ADD = re.compile(
    r"DATE_ADD\(\s*(NOW\(\)|CURDATE\(\))\s*,\s*INTERVAL\s+(\d+)\s+(DAY|HOUR|MINUTE)\s*\)", re.I)
_RE_UPSERT = re.compile(r"\s+ON\s+DUPLICATE\s+KEY\s+UPDATE\s+(.*)$", re.I | re.S)
_RE_INSERT_TBL = re.compile(r"INSERT\s+(?:IGNORE\s+|OR\s+\w+\s+)?INTO\s+`?(\w+)`?", re.I)
_RE_SEPARATOR = re.compile(r"GROUP_CONCAT\(\s*([^)]*?)\s+SEPARATOR\s+'([^']*)'\s*\)", re.I | re.S)
_RE_DT_STR = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
_RE_D_STR = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_DDL_SUFFIX_PATTERNS = (
    r"\s*ENGINE\s*=\s*\w+",
    r"\s*DEFAULT\s+CHARSET\s*=\s*\w+",
    r"\s*CHARSET\s*=\s*\w+",
    r"\s*COLLATE\s*=\s*\w+",
    r"\s*AUTO_INCREMENT\s*=\s*\d+",
    r"\s*COMMENT\s*=\s*'[^']*'",
    r"\s*ROW_FORMAT\s*=\s*\w+",
)
_RE_UNIQUE_INLINE = re.compile(r",?\s*UNIQUE\s+KEY\s+`?(\w+)`?\s*\(([^)]*)\)", re.I)
_RE_INDEX_INLINE = re.compile(
    r",?\s*(?:FULLTEXT\s+)?(?:KEY|INDEX)\s+`?(\w+)`?\s*\(([^)]*)\)", re.I)


def _strip_comments(sql: str) -> str:
    """剥掉**所有**前导注释行。

    原来只剥一层，遇到 ``sql/predict.sql`` 那种连续的 ``-- ====`` 标题块时，
    ``CREATE TABLE`` 就不是语句首词了 —— 于是既没被识别成 DDL（跳过已存在的表），
    也没被翻译（AUTO_INCREMENT 原样发给 SQLite 直接语法错）。
    """
    text = sql
    for _ in range(200):
        m = re.match(r"\s*--[^\n]*(?:\n|$)", text) or re.match(r"\s*/\*.*?\*/", text, re.S)
        if not m or m.end() == 0:
            break
        text = text[m.end():]
    return text


def _strip_mysql_suffix(sql: str) -> str:
    for pat in _DDL_SUFFIX_PATTERNS:
        sql = re.sub(pat, "", sql, flags=re.I)
    return sql.strip().rstrip(";")


def _split_ddl(sql: str) -> list[str]:
    m = re.match(r"\s*(CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?)`?(\w+)`?\s*\(", sql, re.I)
    if not m:
        return [_strip_mysql_suffix(sql)]
    ifname, table = m.group(1), m.group(2)
    start = m.end()
    depth, idx = 1, start
    while idx < len(sql) and depth:
        if sql[idx] == "(":
            depth += 1
        elif sql[idx] == ")":
            depth -= 1
        idx += 1
    body, idx = sql[start: idx - 1], idx

    indexes: list[str] = []
    # 表级 PRIMARY KEY 必须**先**摘出来：_RE_INDEX_INLINE 会匹配到
    # "PRIMARY KEY (...)" 里的 "KEY (...)"，把主键当普通索引删掉，
    # 留下一个没有主键的表 —— 于是 upsert 没有冲突目标、插入不再幂等。
    # 线上实测后果：trade_calendar 同一天插了 8 行、seq 全乱，
    # 进而让「上一个交易日」算错，巡检误报 20 只除权事件缺失。
    _pk = re.search(r",?\s*PRIMARY\s+KEY\s*\(([^)]*)\)", body, re.I)
    _pk_cols: list[str] = []
    if _pk:
        _pk_cols = [c.strip().strip("`").strip('"') for c in _pk.group(1).split(",") if c.strip()]
        body = body[: _pk.start()] + body[_pk.end():]
    for mt in _RE_UNIQUE_INLINE.finditer(body):
        cols = ", ".join(f'"{c.strip().strip(chr(96))}"' for c in mt.group(2).split(",") if c.strip())
        indexes.append(f'CREATE UNIQUE INDEX IF NOT EXISTS "{mt.group(1)}" ON "{table}" ({cols})')
    body = _RE_UNIQUE_INLINE.sub("", body)
    for mt in _RE_INDEX_INLINE.finditer(body):
        cols = ", ".join(f'"{c.strip().strip(chr(96))}"' for c in mt.group(2).split(",") if c.strip())
        indexes.append(f'CREATE INDEX IF NOT EXISTS "{mt.group(1)}" ON "{table}" ({cols})')
    body = _RE_INDEX_INLINE.sub("", body)

    # AUTO_INCREMENT 必须在移除前先记下来：SQLite 只有
    # "INTEGER PRIMARY KEY AUTOINCREMENT" 才能自增，普通 INT + 表级 PRIMARY KEY 不行。
    auto_col = None
    for mt in re.finditer(r"(?m)^\s*`?(\w+)`?\s+[^,\n]*?\bAUTO_INCREMENT\b", body, re.I):
        auto_col = mt.group(1)
        break
    if auto_col:
        body = re.sub(
            r"(?m)^(\s*)`?" + re.escape(auto_col) + r"`?\s+[^,\n]*?\bAUTO_INCREMENT\b",
            lambda m, _c=auto_col: '%s"%s" INTEGER PRIMARY KEY AUTOINCREMENT' % (m.group(1), _c),
            body, flags=re.I)
        # 表级 PRIMARY KEY (id) 已在上方提前摘走并在此处不再回填（否则会和
        # 列上的 AUTOINCREMENT 重复）；这里只在 _pk_cols 里去掉该列，防止回填。
    body = re.sub(r"\bAUTO_INCREMENT\b", "", body, flags=re.I)
    body = re.sub(r"\bON\s+UPDATE\s+CURRENT_TIMESTAMP(?:\(\))?", "", body, flags=re.I)
    # 列级 COMMENT 是 MySQL 扩展，SQLite 不认，必须剥掉
    body = re.sub(r"\bCOMMENT\s+'(?:[^']|'')*'", "", body, flags=re.I)
    body = re.sub(r"\bCHARACTER\s+SET\s+\w+", "", body, flags=re.I)
    body = body.rstrip().rstrip(",")
    if _pk_cols and not auto_col:
        pk_cols_sql = ", ".join('"%s"' % c for c in _pk_cols)
        body = f"{body},\n  PRIMARY KEY ({pk_cols_sql})"
    return [_strip_mysql_suffix(f'{ifname}"{table}" ({body})')] + indexes


def _translate_alter(sql: str, conn: "Connection") -> list[str]:
    """ALTER TABLE 翻译。返回 0~n 条要执行的语句。

    MySQL 把「加索引」也写成 ALTER TABLE ... ADD KEY，SQLite 不支持，
    必须拆成独立的 CREATE INDEX。这条不处理会让 init_schema 把索引名
    当成列名去 ADD COLUMN（"ALTER TABLE x ADD COLUMN \"KEY\" ..."）。
    """
    if re.match(r"\s*ALTER\s+TABLE\s+`?\w+`?\s+(DISABLE|ENABLE)\s+KEYS", sql, re.I):
        return []
    m = re.match(
        r"\s*ALTER\s+TABLE\s+`?(\w+)`?\s+(ADD|DROP|MODIFY|CHANGE)\s+(?:COLUMN\s+)?(.*)$",
        sql, re.I | re.S)
    if not m:
        return []
    table, op, rest = m.group(1), m.group(2).upper(), m.group(3)

    if op == "ADD":
        km = re.match(r"(UNIQUE\s+)?(?:KEY|INDEX)\s+`?(\w+)`?\s*\(([^)]*)\)", rest, re.I)
        if km:
            uniq = "UNIQUE " if km.group(1) else ""
            name = km.group(2)
            cols = ", ".join('"%s"' % c.strip().strip("`") for c in km.group(3).split(",") if c.strip())
            return [f'CREATE {uniq}INDEX IF NOT EXISTS "{name}" ON "{table}" ({cols})']
        if re.match(r"PRIMARY\s+KEY", rest, re.I):
            return []  # SQLite 不支持后补主键，表已按建表语句带主键
        cm = re.match(r"`?(\w+)`?\s+", rest)
        if not cm:
            return []
        col = cm.group(1)
        if conn.column_exists(table, col):
            return []
        rest = re.sub(r"\s+AFTER\s+`?\w+`?", "", rest, flags=re.I)
        rest = re.sub(r"\bAUTO_INCREMENT\b", "", rest, flags=re.I)
        return [f'ALTER TABLE "{table}" ADD COLUMN "{col}" {_strip_mysql_suffix(rest)}']
    if op == "DROP":
        cm = re.match(r"`?(\w+)`?", rest)
        return [f'ALTER TABLE "{table}" DROP COLUMN "{cm.group(1)}"'] if cm else []
    return []


_RE_PYN = re.compile(r"%\((\w+)\)s")
# 参数化 INTERVAL：CURDATE() - INTERVAL %s DAY（管道里真实写法，天数由参数给）
_RE_INTERVAL_PARAM_MINUS = re.compile(
    r"([`\"\w.()]+)\s*-\s*INTERVAL\s+%s\s+(DAY|HOUR|MINUTE|MONTH|YEAR)", re.I)
_RE_INTERVAL_PARAM_ADD = re.compile(
    r"([`\"\w.()]+)\s*\+\s*INTERVAL\s+%s\s+(DAY|HOUR|MINUTE|MONTH|YEAR)", re.I)
# 字面量形式：CURDATE() - INTERVAL 30 DAY（管道里 12 处，不能只支持 DATE_SUB() 函数式）
_RE_INTERVAL_LIT_MINUS = re.compile(
    r"([`\"\w.()]+)\s*-\s*INTERVAL\s+(\d+)\s+(DAY|HOUR|MINUTE|MONTH|YEAR)", re.I)
_RE_INTERVAL_LIT_ADD = re.compile(
    r"([`\"\w.()]+)\s*\+\s*INTERVAL\s+(\d+)\s+(DAY|HOUR|MINUTE|MONTH|YEAR)", re.I)


def _norm_value(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat()
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (bytes, bytearray, str, int, float)) or v is None:
        return v
    item = getattr(v, "item", None)  # numpy 标量
    if callable(item):
        try:
            return _norm_value(item())
        except Exception:
            pass
    return str(v)


def _norm_args(args):
    if args is None:
        return None
    if isinstance(args, dict):
        out = {}
        for key, value in args.items():
            # 序列必须原样保留成 list：下面 plan() 要靠它识别 ``IN :name``。
            # 以前这里走 _norm_value()，元组会被 str() 成 "('sh600519',)"，
            # 于是「一批 symbol 取日线」的查询在 SQLite 上全部语法错误。
            if isinstance(value, (list, tuple, set, frozenset)):
                out[key] = [_norm_value(v) for v in value]
            else:
                out[key] = _norm_value(value)
        return out
    if isinstance(args, (list, tuple)):
        return tuple(_norm_value(v) for v in args)
    return (_norm_value(args),)


_RE_IN_NAMED = re.compile(r"\bIN\s*:\s*(\w+)", re.I)


def _expand_in_sequence(text: str, args) -> str:
    """``... IN :symbols`` 且 :symbols 是序列时，改写成 json_each 子查询。

    SQLite 不支持 ``x IN :param``（参数不能直接放在 IN 后面，解析期就报
    ``near ":symbols": syntax error``）。MySQL 那边 pymysql 会把序列展开成
    ``IN ('a','b')``，所以这个写法在迁移前一直是好的 —— 迁移后凡是「按一批 symbol
    取日线」的查询（历史曲线对照、大涨条件生成）全部静默失败，实测
    大涨评分「条件生成 0 条成功 / 200 条失败」跑了一整晚。
    """
    if not isinstance(args, dict):
        return text

    def repl(m: re.Match) -> str:
        name = m.group(1)
        value = args.get(name)
        if isinstance(value, (list, tuple, set, frozenset)):
            return f"IN (SELECT value FROM json_each(:{name}))"
        return m.group(0)

    return _RE_IN_NAMED.sub(repl, text)


def _jsonify_sequences(args):
    """把 dict 里的序列值转成 JSON 数组字符串，供 json_each 解析。"""
    if not isinstance(args, dict):
        return args
    out = {}
    for key, value in args.items():
        if isinstance(value, (list, tuple, set, frozenset)):
            out[key] = json.dumps([_norm_value(v) for v in value],
                                  ensure_ascii=False, default=str)
        else:
            out[key] = value
    return out


class Cursor:
    def __init__(self, conn: "Connection", as_dict: bool = True):
        self._conn = conn
        self._cur = conn._raw.cursor()
        #: True = 按列名出 dict（pymysql 的 DictCursor）；False = 出元组（普通 Cursor）
        self.as_dict = as_dict
        self.arraysize = 1
        self._rows: list[dict] | None = None
        self.rowcount = -1
        self.lastrowid = 0
        self.description = None

    def _convert(self, value):
        """把 ISO 字符串还原成 datetime/date（与 pymysql 返回类型一致）。

        性能要点（2026-12-11 实测）：不做缓存时，1800 万行的全表扫描会在这
        一函数上耗掉十几分钟 —— 因为**每行每个字段**都跑一次正则 + strptime，
        而库里不同日期值的总数只有几千个（1800 万行共享同一批 trade_date）。
        所以按字符串值缓存解析结果，命中即返回。

        只缓存"解析成功"的值：解析失败的分支本来就是原样返回，缓存它没收益，
        还会把一列文本（如股票名）全塞进缓存。缓存上限 20 万条，防止带毫秒
        的时间戳把内存撑起来。
        """
        if not isinstance(value, str):
            return value
        hit = _DT_CACHE.get(value)
        if hit is not None:
            return hit
        out = value
        if len(value) == 19 and _RE_DT_STR.match(value):
            try:
                out = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return value
        elif len(value) == 10 and _RE_D_STR.match(value):
            try:
                out = date.fromisoformat(value)
            except ValueError:
                return value
        else:
            return value
        if len(_DT_CACHE) < 200_000:
            _DT_CACHE[value] = out
        return out

    def _fetch_rows(self):
        cols = [d[0] for d in (self._cur.description or [])]
        if not self.as_dict:
            return [tuple(self._convert(v) for v in row) for row in self._cur.fetchall()]
        return [{c: self._convert(v) for c, v in zip(cols, row)} for row in self._cur.fetchall()]

    def execute(self, sql: str, args=None) -> int:
        raw = _norm_args(args)
        # plan() 要看到**序列原值**才能把 ``IN :name`` 改写成 json_each 子查询；
        # 绑定前再转成 JSON 文本（SQLite 不能把一个序列绑到单个参数上）。
        bind = _jsonify_sequences(raw)
        for piece in self._conn.plan(sql, raw):
            use = bind if (bind is not None and ("?" in piece or ":" in piece)) else ()
            try:
                self._cur.execute(piece, use)
            except sqlite3.Error as exc:
                raise type(exc)(f"{exc} | SQL: {piece[:400]}") from exc
            self.rowcount = self._cur.rowcount
            self.lastrowid = self._cur.lastrowid or 0
            self.description = self._cur.description
            self._rows = self._fetch_rows() if self._cur.description else None
        return self.rowcount

    def executemany(self, sql: str, seq) -> int:
        total = 0
        for args in seq:
            self.execute(sql, args)
            total += max(self.rowcount, 0)
        self.rowcount = total
        return total

    def fetchall(self):
        return self._rows or []

    def fetchone(self):
        rows = self._rows or []
        return rows[0] if rows else None

    def fetchmany(self, size=None):
        rows = self._rows or []
        return rows[: (size or self.arraysize)]

    def __iter__(self):
        return iter(self._rows or [])

    def close(self):
        try:
            self._cur.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class SSCursor(Cursor):
    """流式游标（对应 pymysql.cursors.SSCursor）。

    代码里用它来避免把大表整表读进内存（``stock_daily`` 1800 万行）。
    SQLite 的 cursor 本身是惰性迭代器，所以这里 execute 后**不** fetchall，
    直接把 fetchone/fetchmany/迭代代理到 sqlite cursor；内存行为与 pymysql 的
    服务端游标一致，且不需要额外连接。

    注意：流式期间不能在同一连接上再发查询（sqlite 单游标语义），调用方
    （现有代码）本来就是「一次扫描、边读边处理」，符合这个约束。
    """

    def execute(self, sql: str, args=None) -> int:
        raw = _norm_args(args)
        bind = _jsonify_sequences(raw)
        for piece in self._conn.plan(sql, raw):
            use = bind if (bind is not None and ("?" in piece or ":" in piece)) else ()
            self._cur.execute(piece, use)
            self.rowcount = self._cur.rowcount
            self.lastrowid = self._cur.lastrowid or 0
            self.description = self._cur.description
        self._rows = None  # 关键：不缓存
        return self.rowcount

    def __init__(self, conn: "Connection", as_dict: bool = False):
        super().__init__(conn, as_dict=as_dict)

    def _row(self, raw):
        if raw is None:
            return None
        if not self.as_dict:
            return tuple(self._convert(v) for v in raw)
        cols = [d[0] for d in (self._cur.description or [])]
        return {c: self._convert(v) for c, v in zip(cols, raw)}

    def fetchone(self):
        if self._rows is not None:
            return self._rows[0] if self._rows else None
        return self._row(self._cur.fetchone())

    def fetchall(self):
        if self._rows is not None:
            return self._rows
        cols = [d[0] for d in (self._cur.description or [])]
        if not self.as_dict:
            return [tuple(self._convert(v) for v in r) for r in self._cur.fetchall()]
        return [{c: self._convert(v) for c, v in zip(cols, r)} for r in self._cur.fetchall()]

    def fetchmany(self, size=None):
        if self._rows is not None:
            return self._rows[: (size or self.arraysize)]
        cols = [d[0] for d in (self._cur.description or [])]
        rows = self._cur.fetchmany(size or self.arraysize)
        if not self.as_dict:
            return [tuple(self._convert(v) for v in r) for r in rows]
        return [{c: self._convert(v) for c, v in zip(cols, r)} for r in rows]

    def __iter__(self):
        if self._rows is not None:
            return iter(self._rows)
        cols = [d[0] for d in (self._cur.description or [])]
        if not self.as_dict:
            return (tuple(self._convert(v) for v in r) for r in self._cur)
        return ({c: self._convert(v) for c, v in zip(cols, r)} for r in self._cur)


class Connection:
    def __init__(self, path: str, **kw):
        self.path = path
        #: 连接级默认游标类（pymysql 的 ``cursorclass`` kwarg）。
        #: 不传就是 pymysql 的默认语义 —— 普通 Cursor，**出元组**。
        self._cursorclass = kw.get("cursorclass")
        self._raw = sqlite3.connect(path, timeout=30.0, isolation_level=None, check_same_thread=False)
        self._raw.text_factory = str
        self._cur = self._raw.cursor()
        for pragma in (
            "PRAGMA journal_mode=WAL", "PRAGMA synchronous=NORMAL",
            "PRAGMA busy_timeout=30000", "PRAGMA cache_size=-64000",
            "PRAGMA foreign_keys=OFF",
        ):
            try:
                self._cur.execute(pragma)
            except Exception:
                pass

        self._register_functions()
        self._tables: set[str] | None = None

    # -- MySQL 内置函数补丁 -------------------------------------------
    def _register_functions(self) -> None:
        import hashlib

        def _s(v):
            return "" if v is None else str(v)

        def md5(v):
            return hashlib.md5(_s(v).encode("utf-8")).hexdigest() if v is not None else None

        def sha1(v):
            return hashlib.sha1(_s(v).encode("utf-8")).hexdigest() if v is not None else None

        def concat(*vals):
            if any(v is None for v in vals):
                return None
            return "".join(_s(v) for v in vals)

        def left(v, n):
            return None if v is None else _s(v)[: int(n or 0)]

        def right(v, n):
            n = int(n or 0)
            return None if v is None else (_s(v)[-n:] if n else "")

        def locate(sub, s, pos=None):
            """MySQL ``LOCATE(substr, str [, pos])`` —— 1 基位置，找不到回 0。

            注意参数顺序与 SQLite 内置 ``instr(str, substr)`` **相反**（MySQL 是
            子串在前）。分析页主表（fork_market._IS_ST_CASE）与复权前瞻都用它，
            缺了这个函数整个 ``/api/stocks/market-table`` 直接 503。
            """
            if sub is None or s is None:
                return None
            hay, needle = _s(s), _s(sub)
            start = 0 if pos is None else max(int(pos) - 1, 0)
            idx = hay.find(needle, start)
            return idx + 1 if idx >= 0 else 0

        def substring_index(s, delim, count):
            """MySQL ``SUBSTRING_INDEX(str, delim, count)``。

            count>0 取前 count 段、count<0 从右取 |count| 段。fork_market 用
            ``SUBSTRING_INDEX(GROUP_CONCAT(... ORDER BY ...), ',', 1)`` 取每个
            代码「优先级最高」的那条状态，缺了它板块状态列整段 SQL 报错。
            """
            if s is None or delim is None or count is None:
                return None
            text, d, c = _s(s), _s(delim), int(count)
            if d == "" or c == 0:
                return ""
            parts = text.split(d)
            return d.join(parts[:c]) if c > 0 else d.join(parts[c:])

        def greatest(*vals):
            vals = [v for v in vals if v is not None]
            return max(vals) if vals else None

        def least(*vals):
            vals = [v for v in vals if v is not None]
            return min(vals) if vals else None

        def datediff(a, b):
            from datetime import date as _d
            import datetime as _dt

            def parse(x):
                if isinstance(x, _dt.datetime):
                    return x.date()
                if isinstance(x, _d):
                    return x
                return _dt.date.fromisoformat(_s(x)[:10])

            try:
                return (parse(a) - parse(b)).days
            except Exception:
                return None

        def date_format(v, fmt):
            if v is None:
                return None
            import datetime as _dt

            text = _s(v)
            try:
                d = _dt.datetime.fromisoformat(text)
            except ValueError:
                return text
            out = _s(fmt)
            for token, pattern in (
                ("%Y", "%Y"), ("%m", "%m"), ("%d", "%d"),
                ("%H", "%H"), ("%i", "%M"), ("%s", "%S"),
            ):
                out = out.replace(token, d.strftime(pattern))
            return out

        def regexp(pattern, value):
            import re as _re

            try:
                return 1 if _re.search(_s(pattern), _s(value)) else 0
            except Exception:
                return 0

        def _parse_dt(x):
            import datetime as _dt

            if isinstance(x, _dt.datetime):
                return x
            if isinstance(x, _dt.date):
                return _dt.datetime(x.year, x.month, x.day)
            text = _s(x).strip().replace("T", " ")
            for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    return _dt.datetime.strptime(text[:26], fmt)
                except ValueError:
                    continue
            return None

        def year(v):
            d = _parse_dt(v)
            return d.year if d else None

        def month(v):
            d = _parse_dt(v)
            return d.month if d else None

        def day(v):
            d = _parse_dt(v)
            return d.day if d else None

        def timestampdiff(unit, a, b):
            """MySQL ``TIMESTAMPDIFF(UNIT, a, b)``；a/b 为时间，返回 b-a。"""
            da, db_ = _parse_dt(a), _parse_dt(b)
            if da is None or db_ is None:
                return None
            delta = db_ - da
            u = _s(unit).upper()
            if u == "SECOND":
                return int(delta.total_seconds())
            if u == "MINUTE":
                return int(delta.total_seconds() // 60)
            if u == "HOUR":
                return int(delta.total_seconds() // 3600)
            if u == "DAY":
                return int(delta.total_seconds() // 86400)
            if u == "WEEK":
                return int(delta.days // 7)
            if u == "MONTH":
                return (db_.year - da.year) * 12 + (db_.month - da.month)
            if u == "YEAR":
                return db_.year - da.year
            return None

        for name, fn, nargs in (
            ("md5", md5, 1), ("sha1", sha1, 1),
            ("concat", concat, -1), ("left", left, 2), ("right", right, 2),
            ("locate", locate, -1), ("substring_index", substring_index, 3),
            ("greatest", greatest, -1), ("least", least, -1),
            ("datediff", datediff, 2), ("date_format", date_format, 2),
            ("regexp", regexp, 2),
            ("year", year, 1), ("month", month, 1), ("day", day, 1),
            ("timestampdiff", timestampdiff, 3),
        ):
            try:
                self._raw.create_function(name, nargs, fn)
            except Exception:
                pass

    def _table_names(self) -> set[str]:
        if self._tables is None:
            self._cur.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")
            self._tables = {r[0].lower() for r in self._cur.fetchall()}
        return self._tables

    def columns(self, table: str) -> list[tuple]:
        try:
            self._cur.execute(f'PRAGMA table_info("{table}")')
            return list(self._cur.fetchall())
        except Exception:
            return []

    def column_exists(self, table: str, column: str) -> bool:
        return any(r[1].lower() == column.lower() for r in self.columns(table))

    def pk_columns(self, table: str) -> tuple[str, ...]:
        key = table.lower()
        if key in _pk_cache:
            return _pk_cache[key]
        cols = tuple(r[1] for r in sorted(self.columns(table), key=lambda r: r[5]) if r[5])
        if not cols:
            try:
                self._cur.execute(f'PRAGMA index_list("{table}")')
                for idx in self._cur.fetchall():
                    if len(idx) > 3 and idx[3] == "pk":
                        self._cur.execute(f'PRAGMA index_info("{idx[1]}")')
                        cols = tuple(r[2] for r in self._cur.fetchall())
                        if cols:
                            break
            except Exception:
                cols = ()
        _pk_cache[key] = cols
        return cols

    def plan(self, sql: str, args=None) -> list[str]:
        if not isinstance(sql, str):
            raise ProgrammingError("SQL 必须是字符串")
        text = _strip_comments(sql).strip().rstrip(";")
        low = text.lower()

        if re.match(r"^(set\s+(names|time_zone|sql_mode|session|autocommit)|use\s+\w+)", low):
            return []
        if "information_schema.columns" in low or re.match(r"^show\s+(columns|full\s+columns)", low):
            return [self._plan_columns(text, args)]
        if "information_schema.tables" in low or re.match(r"^show\s+tables", low):
            # 「库总大小」查询（SUM(data_length+index_length)）在 SQLite 没有对应
            # 表；以前这里会回一堆表名，调用方取 row["mb"] 直接 KeyError
            # （report.py 第 6 节、health_check 深度巡检 growth.size 都栽在这）。
            # 直接用库文件大小合成一行 mb 返回，口径与 MySQL 的 data+index 近似。
            if "data_length" in low or "index_length" in low:
                try:
                    import os as _os

                    mb = round(_os.path.getsize(self.path) / 1048576.0, 1)
                except OSError:
                    mb = 0.0
                return [f"SELECT {mb} AS mb, {mb} AS size_mb"]
            return [self._plan_objects("table")]
        if "information_schema.views" in low:
            return [self._plan_objects("view")]
        if low.startswith("select") and "v_stock_status_episode" in low:
            return ["SELECT NULL AS symbol, NULL AS trade_date, NULL AS status WHERE 0"]
        if re.match(r"^show\s+(index|indexes|keys)\b", low):
            return [self._plan_indexes(text)]
        if "information_schema.statistics" in low or "information_schema.indexes" in low:
            return [self._plan_objects("index")]
        if "information_schema." in low:
            return ["SELECT 1 WHERE 0"]
        if low.startswith("show "):
            return ["SELECT 1 WHERE 0"]

        if low.startswith("create table") or low.startswith("create temporary table"):
            out = []
            for st in _split_ddl(text):
                tm = re.search(r'(?:EXISTS\s+)?"?(\w+)"?\s*\(', st)
                name = tm.group(1).lower() if tm else ""
                if name and name in self._table_names():
                    continue
                out.append(st)
            return out
        if low.startswith("alter table"):
            return _translate_alter(text, self)
        if low.startswith("truncate"):
            return [re.sub(r"^truncate\s+(table\s+)?", "DELETE FROM ", text, flags=re.I)]

        if low.startswith("update") and re.search(r"\bjoin\b", low):
            text = self._translate_update_join(text)
        if low.startswith("insert") and "on duplicate key update" in low:
            text = self._translate_upsert(text)
        text = re.sub(r"^INSERT\s+IGNORE\b", "INSERT OR IGNORE", text, flags=re.I)
        text = re.sub(r"^REPLACE\s+INTO\b", "INSERT OR REPLACE INTO", text, flags=re.I)
        text = re.sub(r"\bFOR\s+UPDATE\b", "", text, flags=re.I)

        text = _RE_INTERVAL_LIT_MINUS.sub(lambda m: self._interval_literal(m, "-"), text)
        text = _RE_INTERVAL_LIT_ADD.sub(lambda m: self._interval_literal(m, "+"), text)
        text = _RE_INTERVAL_PARAM_MINUS.sub(lambda m: self._interval_param(m, "-"), text)
        text = _RE_INTERVAL_PARAM_ADD.sub(lambda m: self._interval_param(m, "+"), text)
        text = _RE_INTERVAL_SUB.sub(lambda m: self._interval(m, -1), text)
        text = _RE_INTERVAL_ADD.sub(lambda m: self._interval(m, 1), text)
        # NOW()/CURDATE() 必须按**本地时区**展开：MySQL 用会话时区（这台机是 CST），
        # SQLite 的 CURRENT_TIMESTAMP/date('now') 一律是 UTC。不修的话：
        # ① 所有 NOW() 落库的时间戳早 8 小时；② 凌晨 0-8 点 CURDATE() 会算成昨天，
        # 凡是以「今天」为条件的查询（行业同步、巡检、预测重算）在早班时段全部错位。
        text = re.sub(r"\bNOW\(\s*\)", "datetime('now','localtime')", text, flags=re.I)
        text = re.sub(r"\bVERSION\(\s*\)", "'8.0.35-sqlite'", text, flags=re.I)
        text = re.sub(r"\bCONNECTION_ID\(\s*\)", "1", text, flags=re.I)
        text = re.sub(r"\bLAST_INSERT_ID\(\s*\)", "last_insert_rowid()", text, flags=re.I)
        text = re.sub(r"@@(?:session\.|global\.)?version(?:_comment)?", "'8.0.35-sqlite'", text, flags=re.I)
        text = re.sub(r"@@(?:session\.|global\.)?(\w+)", "0", text, flags=re.I)
        text = re.sub(r"\bCURDATE\(\s*\)", "date('now','localtime')", text, flags=re.I)
        text = re.sub(r"\bUNIX_TIMESTAMP\(\s*\)", "strftime('%s','now')", text, flags=re.I)
        # TIMESTAMPDIFF(SECOND, a, b)：单位在 MySQL 是关键字，SQLite 会把它当列名；
        # 改成字符串实参交给自定义函数。
        text = re.sub(r"\bTIMESTAMPDIFF\s*\(\s*(SECOND|MINUTE|HOUR|DAY|WEEK|MONTH|YEAR)\s*,",
                      lambda m: "timestampdiff('" + m.group(1).upper() + "',", text, flags=re.I)
        text = re.sub(r"\bIF\(", "IIF(", text, flags=re.I)
        text = _RE_SEPARATOR.sub(lambda m: f"GROUP_CONCAT({m.group(1)}, '{m.group(2)}')", text)
        text = re.sub(r"\bDATABASE\(\s*\)", "'main'", text, flags=re.I)

        if args is not None:
            if isinstance(args, dict):
                text = _RE_PYN.sub(lambda m: ":" + m.group(1), text)
                text = _expand_in_sequence(text, args)
            else:
                text = text.replace("%s", "?")
        return [text]

    @staticmethod
    def _interval_literal(m: re.Match, op: str) -> str:
        """CURDATE() - INTERVAL 30 DAY -> date(<expr>, '-30 days')。"""
        expr, num, unit = m.group(1).strip(), m.group(2), m.group(3).lower()
        fn = "date" if expr.upper().startswith("CURDATE") else "datetime"
        plural = unit if unit.endswith("s") else unit + "s"
        return "%s(%s, '%s%s %s')" % (fn, expr, op, num, plural)

    @staticmethod
    def _interval_param(m: re.Match, op: str) -> str:
        """CURDATE() - INTERVAL %s DAY -> date(<expr>, '-N days')，N 走参数占位。

        留成 %s，由 plan() 末尾统一换成 ?，参数顺序因此不变。
        """
        expr = m.group(1).strip()
        unit = m.group(2).lower()
        fn = "date" if expr.upper().startswith("CURDATE") else "datetime"
        plural = unit if unit.endswith("s") else unit + "s"   # SQLite 修饰符用复数：-30 days
        return "%s(%s, '%s' || %%s || ' %s')" % (fn, expr, op, plural)

    @staticmethod
    def _interval(m: re.Match, sign: int) -> str:
        base, n, unit = m.group(1).upper(), int(m.group(2)) * sign, m.group(3).lower()
        if base.startswith("CURDATE"):
            return f"date('now','localtime','{n:+d} {unit}')"
        return f"datetime('now','localtime','{n:+d} {unit}')"

    @staticmethod
    def _translate_update_join(text: str) -> str:
        """UPDATE t [alias] JOIN u [ualias] ON cond SET ...  ->  UPDATE ... FROM ...

        MySQL 的「UPDATE 连表」在 SQLite 里要写成 UPDATE ... FROM。两个坑：

        1. SQLite 的 SET 子句**不允许**带别名前缀（``SET d.ma5=...`` 直接语法错），
           必须把目标表的别名前缀剥掉。
        2. JOIN 目标可以是派生表 ``JOIN (SELECT ...) t ON ...``，用 ``\\w+`` 匹配不到，
           会让整条语句漏翻、原样发给 SQLite 报 ``near "si": syntax error``。

        这两条都不报"翻译失败"，而是让 SQLite 在运行期报错，而调用方（run_daily）
        又把这类异常包在 try/except 里只记一条 warning —— 于是表现为
        「均线未计算 / close_adj 全空」，非常难查。所以这里必须翻译干净。
        """
        m = re.match(
            r"\s*UPDATE\s+`?(\w+)`?(?:\s+(?:AS\s+)?(\w+))?\s+"
            r"(?:INNER\s+|LEFT\s+|RIGHT\s+|CROSS\s+)?JOIN\s+",
            text, re.I)
        if not m:
            return text
        table = m.group(1)
        alias = m.group(2) or table
        pos = m.end()

        # --- 解析 JOIN 目标：派生表 (SELECT ...) 或普通表名 ---
        rest = text[pos:]
        lead = len(rest) - len(rest.lstrip())
        pos += lead
        if pos < len(text) and text[pos] == "(":
            depth, j2, in_str, quote = 0, pos, False, ""
            while j2 < len(text):
                ch = text[j2]
                if in_str:
                    if ch == quote:
                        in_str = False
                elif ch in "'\"":
                    in_str, quote = True, ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j2 += 1
            if depth != 0:
                return text
            target = text[pos:j2 + 1]
            after = text[j2 + 1:]
        else:
            tm = re.match(r"`?(\w+)`?", text[pos:])
            if not tm:
                return text
            target = f'"{tm.group(1)}"'
            after = text[pos + tm.end():]

        # --- 可选别名 ---
        stripped = after.lstrip()
        if re.match(r"ON\b", stripped, re.I):
            jalias, after2 = None, stripped
        else:
            am = re.match(r"(?:AS\s+)?`?(\w+)`?\s+", stripped, re.I)
            if not am:
                return text
            jalias, after2 = am.group(1), stripped[am.end():]

        # --- ON 条件 与 SET 子句 ---
        # MySQL 还可以在 SET 之后带 WHERE（UPDATE ... JOIN ... SET ... WHERE ...），
        # 必须单独分出来，否则 WHERE 会被当成 SET 的一部分，整条语句错位。
        ms = re.match(r"ON\s+(.*?)\s+SET\s+(.*?)(?:\s+WHERE\s+(.+))?$", after2, re.I | re.S)
        if not ms:
            return text
        cond, sets, where = ms.group(1).strip(), ms.group(2).strip(), (ms.group(3) or "").strip()

        # 关键：SET 里剥掉目标表别名前缀（SQLite 不接受）
        if alias:
            sets = re.sub(r"(?<![\w.])" + re.escape(alias) + r"\s*\.\s*", "", sets)

        from_clause = target + (f" AS {jalias}" if jalias else "")
        where_sql = f"({cond}) AND ({where})" if where else cond
        return f'UPDATE "{table}" AS {alias} SET {sets} FROM {from_clause} WHERE {where_sql}'

    def _translate_upsert(self, text: str) -> str:
        m = _RE_UPSERT.search(text)
        head, sets = text[: m.start()], m.group(1)
        sets = re.sub(r"VALUES\s*\(\s*`?(\w+)`?\s*\)", r"excluded.\1", sets, flags=re.I)
        tm = _RE_INSERT_TBL.search(head)
        if not tm:
            return text
        target_cols = self._conflict_target(tm.group(1), head)
        if not target_cols:
            return re.sub(r"\s+ON\s+DUPLICATE\s+KEY\s+UPDATE\s+.*$", "", head, flags=re.S | re.I)
        target = ", ".join(f'"{c}"' for c in target_cols)
        return f"{head} ON CONFLICT({target}) DO UPDATE SET {sets}"

    def _conflict_target(self, table: str, head: str) -> tuple[str, ...]:
        """MySQL 的 ON DUPLICATE 对任意唯一键生效；SQLite 必须指定冲突目标。

        取「插入列里能覆盖的第一个唯一键」：优先主键，其次唯一索引。
        """
        cols = set()
        cm = re.search(r"INSERT\s+(?:IGNORE\s+|OR\s+\w+\s+)?INTO\s+`?\w+`?\s*\(([^)]*)\)", head, re.I)
        if cm:
            cols = {c.strip().strip("`").lower() for c in cm.group(1).split(",") if c.strip()}
        pk = self.pk_columns(table)
        if pk and (not cols or set(c.lower() for c in pk) <= cols):
            return pk
        try:
            self._cur.execute(f'PRAGMA index_list("{table}")')
            for idx in self._cur.fetchall():
                if not idx[2]:  # unique 标记
                    continue
                self._cur.execute(f'PRAGMA index_info("{idx[1]}")')
                ucols = tuple(r[2] for r in self._cur.fetchall() if r[2])
                if ucols and (not cols or set(c.lower() for c in ucols) <= cols):
                    return ucols
        except Exception:
            pass
        return pk

    def _plan_columns(self, text: str, args) -> str:
        table = None
        for a in (args or ()):
            if isinstance(a, str) and a.lower() in self._table_names():
                table = a
                break
        if table is None:
            m = re.search(r"\bFROM\s+`?(\w+)`?", text, re.I)
            if m:
                table = m.group(1)
        cols = [r[1] for r in self.columns(table)] if table else []
        if not cols:
            return "SELECT NULL AS COLUMN_NAME, NULL AS column_name WHERE 0"
        values = ",".join("('" + c.replace("'", "''") + "')" for c in cols)
        return ("WITH c(column_name) AS (VALUES " + values + ") "
                "SELECT column_name AS COLUMN_NAME, column_name AS column_name FROM c")

    def _plan_objects(self, kind: str) -> str:
        self._cur.execute("SELECT name FROM sqlite_master WHERE type=?", (kind,))
        names = sorted(r[0] for r in self._cur.fetchall())
        if not names:
            return "SELECT NULL AS name WHERE 0"
        values = ",".join("('" + n.replace("'", "''") + "')" for n in names)
        return ("WITH t(name) AS (VALUES " + values + ") "
                "SELECT name AS TABLE_NAME, name AS TABLE_SCHEMA, name AS table_name, "
                "name AS COLUMN_NAME, name AS INDEX_NAME FROM t")

    def _plan_indexes(self, text: str) -> str:
        """SHOW INDEX FROM t -> 模拟 MySQL 结果（代码读 key_name/index_name）。"""
        m = re.search(r"\bFROM\s+`?(\w+)`?", text, re.I)
        names: list[str] = []
        if m:
            try:
                self._cur.execute('PRAGMA index_list("%s")' % m.group(1))
                names = [r[1] for r in self._cur.fetchall()]
            except Exception:
                names = []
        if not names:
            return "SELECT NULL AS key_name, NULL AS index_name WHERE 0"
        values = ",".join("('" + n.replace("'", "''") + "')" for n in names)
        return ("WITH t(n) AS (VALUES " + values + ") "
                "SELECT n AS key_name, n AS index_name, n AS Key_name, n AS Key_name FROM t")

    def _plan_tables(self) -> str:
        names = sorted(self._table_names())
        if not names:
            return "SELECT NULL AS TABLE_NAME WHERE 0"
        values = ",".join("('" + n.replace("'", "''") + "')" for n in names)
        return ("WITH t(table_name) AS (VALUES " + values + ") "
                "SELECT table_name AS TABLE_NAME, table_name AS table_name FROM t")

    def cursor(self, cursorclass=None):
        """按 pymysql 语义分发游标形状。

        ``conn.cursor()``（不传）默认出 dict —— 库里连接都是
        ``cursorclass=DictCursor``，既有代码按 ``row["name"]`` 取字段，不能改。
        显式传类时必须尊重：``SSCursor`` 出元组（流式扫描的调用方写的是
        ``tuple(row[1:])``）、``DictCursor`` 出 dict、普通 ``Cursor`` 出元组。
        2026-12-12 之前这里一律返回 dict，导致「按 symbol 批量取日线」在
        SQLite 上先语法错、再 KeyError(slice)，大涨评分整晚 0 条成功。
        """
        cls = cursorclass if cursorclass is not None else self._cursorclass
        if cls is None:
            # pymysql 的默认 cursorclass 是 Cursor（元组）。以前这里给 dict，
            # 于是所有「不传 cursorclass」的连接（box_*、tier_*、build_sample_db、
            # predict/serve）拿到 dict 后再 row[0] 就 KeyError: 0。
            return Cursor(self, as_dict=False)
        name = getattr(cls, "__name__", "") or ""
        want_dict = "Dict" in name
        if "SS" in name:
            return SSCursor(self, as_dict=want_dict)
        return Cursor(self, as_dict=want_dict)

    # pymysql 的 Connection 没有 execute，但调用方（脚本/测试/仓储层）常图省事直接用。
    # 语义与 cursor().execute() 完全一致，不改变任何行为。
    def execute(self, sql, args=None):
        # 兼容层自带的便利方法（pymysql 的 Connection 没有它），文档承诺返回
        # dict 形状（调用方写 row["m"]）。不能跟着 cursor() 的默认形状走，
        # 否则不传 cursorclass 的连接会拿到元组、row["m"] 直接 TypeError。
        cur = Cursor(self, as_dict=True)
        cur.execute(sql, args)
        return cur

    def executemany(self, sql, seq):
        cur = Cursor(self, as_dict=True)
        cur.executemany(sql, seq)
        return cur

    def commit(self):
        # isolation_level=None：普通语句自动提交；但显式 begin() 开了事务时，
        # commit() 必须真的 COMMIT —— 否则 with 块结束时 close() 会把事务回滚，
        # 写入静默丢失（2026-12-15 股票推荐 replace_day 就因此一行没落库）。
        if self._raw.in_transaction:
            self._raw.execute("COMMIT")

    def rollback(self):
        try:
            self._raw.execute("ROLLBACK")
        except Exception:
            pass

    def close(self):
        try:
            self._cur.close()
        finally:
            self._raw.close()

    def ping(self, reconnect=True):
        try:
            self._raw.execute("SELECT 1")
            return True
        except Exception:
            if reconnect:
                return True
            raise

    def begin(self):
        if not self._raw.in_transaction:  # 幂等：已在事务里再 BEGIN 会报错
            self._raw.execute("BEGIN")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def connect(*args, **kw):
    database = kw.get("database") or kw.get("db")
    if not database and args and isinstance(args[0], str):
        database = args[0]
    path = resolve_path(database)
    if not os.path.exists(path):
        raise OperationalError(f"SQLite 库不存在：{path}（库名 {database!r}）")
    return Connection(path, **kw)


def escape(value) -> str:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    if value is None:
        return "NULL"
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


class _DictCursor:
    pass


cursors = types.SimpleNamespace(DictCursor=_DictCursor, Cursor=Cursor, SSCursor=SSCursor)


def install(force: bool = False) -> bool:
    if not force and not enabled():
        return False
    with _lock:
        existing = sys.modules.get("pymysql")
        if existing is not None and getattr(existing, "__sqlite_compat__", False):
            return True
        me = sys.modules[__name__]
        me.__sqlite_compat__ = True
        me.__version__ = getattr(existing, "__version__", "1.1.1-sqlite")
        me.cursors = cursors
        me.err = err
        me.connect = connect
        sys.modules["pymysql"] = me
        sys.modules["pymysql.cursors"] = cursors
        sys.modules["pymysql.err"] = err
    return True
