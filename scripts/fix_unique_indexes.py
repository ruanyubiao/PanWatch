"""对比 sql/*.sql 声明的主键/唯一键 与 SQLite 实际索引，补建缺失的唯一索引。

背景：迁移时 DDL 翻译器把 `PRIMARY KEY (x)` 里的 `KEY (x)` 当成普通索引删掉，
导致一批表**没有主键/唯一约束**。后果不是报错，而是 upsert 失去冲突目标 →
`INSERT ... ON DUPLICATE KEY UPDATE` 退化成普通 INSERT → 同一天的数据被插入多遍
（线上实测 trade_calendar 同一天 8 行，seq 全乱，巡检误报除权事件缺失）。
所以必须逐表核对，而不是只修已知的那一张。

用法：
    python scripts/fix_unique_indexes.py            # 只看缺口
    python scripts/fix_unique_indexes.py --apply    # 真建
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys

DB = "/opt/PanWatch/data/stock.db"
SQL_DIR = "/opt/stock/sql"

_RE_PK = re.compile(r"PRIMARY\s+KEY\s*\(([^)]*)\)", re.I)
_RE_UK = re.compile(r"UNIQUE\s+KEY\s+`?(\w+)`?\s*\(([^)]*)\)", re.I)
_RE_TABLE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?(\w+)`?\s*\(", re.I)


def _cols(raw: str) -> list[str]:
    return [c.strip().strip("`").strip('"') for c in raw.split(",") if c.strip()]


def declared() -> dict[str, list[tuple[str, list[str]]]]:
    """{table: [(kind, cols), ...]}，kind 为 pk/uk:<name>。"""
    out: dict[str, list[tuple[str, list[str]]]] = {}
    for line in open(f"{SQL_DIR}/schema.sql", encoding="utf-8").read().split(";"):
        m = _RE_TABLE.search(line)
        if not m:
            continue
        table = m.group(1)
        items: list[tuple[str, list[str]]] = []
        for pm in _RE_PK.finditer(line):
            items.append(("pk", _cols(pm.group(1))))
        for um in _RE_UK.finditer(line):
            items.append((f"uk:{um.group(1)}", _cols(um.group(2))))
        if items:
            out[table] = items
    return out


def existing(conn: sqlite3.Connection, table: str) -> list[list[str]]:
    """表上已有的唯一索引（含主键）对应的列组合。"""
    res = []
    for row in conn.execute(f'PRAGMA index_list("{table}")'):
        name, unique = row[1], row[2]
        if not unique:
            continue
        cols = [r[2] for r in conn.execute(f'PRAGMA index_info("{name}")')]
        res.append(cols)
    # 行内 INTEGER PRIMARY KEY 不出现在 index_list 里，用 table_info 的 pk 标记兜住
    pk = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")') if r[5]]
    if pk:
        res.append(pk)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)

    conn = sqlite3.connect(DB)
    want = declared()
    missing = []
    for table, items in sorted(want.items()):
        has = existing(conn, table)
        for kind, cols in items:
            if cols in has:
                continue
            missing.append((table, kind, cols))

    print(f"声明约束 {sum(len(v) for v in want.values())} 个，缺 {len(missing)} 个\n")
    for table, kind, cols in missing:
        print(f"  缺 {table:<24} {kind:<26} ({', '.join(cols)})")

    if not missing or not args.apply:
        if missing:
            print("\n（未改动；加 --apply 建）")
        return 0

    print()
    for i, (table, kind, cols) in enumerate(missing):
        name = (kind.split(":", 1)[1] if kind.startswith("uk:") else f"uk_auto_{table}_{i}")
        collist = ", ".join(f'"{c}"' for c in cols)
        sql = f'CREATE UNIQUE INDEX IF NOT EXISTS "{name}" ON "{table}" ({collist})'
        try:
            conn.execute(sql)
            print(f"  OK  {name:<34} ON {table} ({collist})")
        except sqlite3.IntegrityError as e:
            print(f"  !!  {table} 存在重复数据，建不了唯一索引：{e}")
    conn.commit()
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
