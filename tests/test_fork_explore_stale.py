"""僵尸会话收尾：status='running' 但 worker 早就不在了（2026-12-03）。

现场：12-01 22:17 起的搜索被发布打断，worker 进程没了，行还停在 running。
页面永远「搜索中」，`start()` 又拒绝新搜索 —— 只能人工改库。

这条用例钉住两条：超时窗口内不动、超时后写成 stopped。
"""

from __future__ import annotations

import datetime as dt

from src.modules.market.fork_screen import explore


class _Cur:
    def __init__(self):
        self.executed: list[tuple[str, tuple]] = []
        self.rowcount = 1

    def execute(self, sql, params=None):
        self.executed.append((sql, tuple(params or ())))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Conn:
    def __init__(self, cur):
        self._cur = cur

    def cursor(self):
        return self._cur

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch(monkeypatch, now: dt.datetime):
    cur = _Cur()
    monkeypatch.setattr(explore, "_connect", lambda: _Conn(cur))
    monkeypatch.setattr(explore, "_now", lambda: now)
    return cur


def test_running_且超过窗口_才收尾(monkeypatch):
    now = dt.datetime(2026, 12, 3, 15, 0, 0)
    cur = _patch(monkeypatch, now)
    explore._reap_stale_session()
    sql, params = cur.executed[0]
    assert "update" in sql.lower() and "status = 'running'" in sql
    # 截止时间 = now - STALE_MINUTES
    assert params[-1] == now - dt.timedelta(minutes=explore.STALE_MINUTES)
    assert params[0] == now
    assert "自动收尾" in params[1]


def test_窗口是_20_分钟(monkeypatch):
    # 载入面板 5 分钟 + 一条候选 6~8 分钟，20 分钟是两倍余量
    assert explore.STALE_MINUTES == 20


def test_收尾失败不影响看状态(monkeypatch):
    class _Boom:
        def cursor(self):
            raise RuntimeError("db down")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(explore, "_connect", lambda: _Boom())
    # 不抛：看状态不能因为收尾失败而 500
    explore._reap_stale_session()
