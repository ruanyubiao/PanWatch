"""条件探索会话表的补列（current_rule / current_op）—— 2026-12-03 第 4 条。

线上事故：`information_schema.columns` 的列名是**大写** `COLUMN_NAME`，而代码写的是
`row["column_name"]`，于是 `ensure_schema()` 抛 `KeyError: 'column_name'`，
`/api/stocks/screen/explore/status` 直接 500（发布后第一个请求就打出来了）。

这条用例把三种形状都钉住：DictCursor 的大写键、DictCursor 的小写键、普通元组游标。
"""

from __future__ import annotations

from src.modules.market.fork_screen import explore


class _Cur:
    def __init__(self, rows):
        self._rows = rows
        self.executed: list[tuple[str, tuple]] = []
        self._pending = rows

    def execute(self, sql, params=None):  # noqa: D401 - 假游标
        self.executed.append((sql, params or ()))

    def fetchall(self):
        return self._pending


def test_补列能读大写的_COLUMN_NAME():
    cur = _Cur([{"COLUMN_NAME": "ID"}, {"COLUMN_NAME": "CURRENT_NAME"}])
    explore._ensure_columns(cur, "t", {"current_rule": "JSON DEFAULT NULL"})
    alters = [sql for sql, _ in cur.executed if sql.lower().startswith("alter")]
    assert len(alters) == 1 and "current_rule" in alters[0]


def test_已经有这一列就不加():
    cur = _Cur([{"column_name": "current_rule"}, {"column_name": "current_op"}])
    explore._ensure_columns(cur, "t", {
        "current_rule": "JSON DEFAULT NULL",
        "current_op": "VARCHAR(160) DEFAULT NULL",
    })
    assert [sql for sql, _ in cur.executed if sql.lower().startswith("alter")] == []


def test_普通元组游标也能读():
    cur = _Cur([("ID",), ("SEARCHED",)])
    explore._ensure_columns(cur, "t", {"current_op": "VARCHAR(160) DEFAULT NULL"})
    alters = [sql for sql, _ in cur.executed if sql.lower().startswith("alter")]
    assert len(alters) == 1 and "current_op" in alters[0]
