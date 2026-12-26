"""断点续跑：服务重启 / worker 被杀之后，搜索要自己接着跑（用户 2026-12-03 第 3 条）。

现场（12-03）：发布时 systemd 把整个 cgroup 一起停掉，条件探索的 worker 也跟着没了。
旧实现把这种「running 但没进程」的会话直接判死成 stopped —— 用户每次发版都得重新
点一次开始，而且之前的搜索进度看不见了。

现在的契约：
- ``supervise()`` 发现「标着 running、但没有活着的 worker」→ 按日志断点续跑；
- 续跑次数有上限（``MAX_RESUMES``），避免一个必然崩溃的候选把机器打满；
- 用户点过停止（status=stopped）的会话绝不复活。
"""

from __future__ import annotations

import datetime as dt

from src.modules.market.fork_screen import explore


class _Cur:
    def __init__(self, rows=None):
        self.executed: list[tuple[str, tuple]] = []
        self.rowcount = 1
        self._rows = rows or []
        self._view: list[dict] = list(self._rows)

    def execute(self, sql, params=None):
        self.executed.append((sql, tuple(params or ())))
        # running_session() 的 SQL 带 status='running'：仓库里那条如果是 stopped，就查不到。
        # 假游标必须照这个语义过滤，否则「继续上一次」的用例会被自己挡住。
        # 只改「下一次 fetch 看到什么」，不动原始行（后面还要按 id 查同一条）。
        if "status = 'running'" in sql:
            self._view = [row for row in self._rows if row.get("status") == "running"]
        else:
            self._view = list(self._rows)

    def fetchone(self):
        return self._view[0] if self._view else None

    def fetchall(self):
        return list(self._view)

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


def _session(**over):
    row = {
        "id": 7, "status": "running", "base_name": "p11030829",
        "start_date": dt.date(2021, 1, 4), "end_date": dt.date(2026, 12, 3),
        "searched": 12, "kept": 1, "current_name": None, "current_score": None,
        "current_rule": None, "current_op": None, "message": None,
        "worker_pid": None, "resume_count": 0,
        "started_at": dt.datetime(2026, 12, 3, 9, 0, 0),
        "updated_at": dt.datetime(2026, 12, 3, 10, 0, 0),
        "stopped_at": None,
    }
    row.update(over)
    return row


def _patch(monkeypatch, row, now: dt.datetime | None = None):
    cur = _Cur([row] if row else [])
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    monkeypatch.setattr(explore, "_connect", lambda: _Conn(cur))
    monkeypatch.setattr(explore, "_now", lambda: (now or dt.datetime(2026, 12, 3, 10, 5, 0)))
    return cur


def test_worker_还活着就不重复拉起(monkeypatch):
    import os

    _patch(monkeypatch, _session(worker_pid=os.getpid()))
    spawned: list[int] = []
    monkeypatch.setattr(explore, "_spawn_worker", lambda sid: spawned.append(sid))
    explore.supervise()
    assert spawned == []


def test_worker_不在了就续跑(monkeypatch):
    cur = _patch(monkeypatch, _session(worker_pid=999999, resume_count=2))
    spawned: list[int] = []
    monkeypatch.setattr(explore, "_spawn_worker", lambda sid: spawned.append(sid))
    exhausted: list = []
    monkeypatch.setattr(explore, "finish", lambda *a, **k: exhausted.append(a))
    explore.supervise()
    assert spawned == [7]
    assert exhausted == []
    # 续跑次数要 +1，否则封顶永不生效
    bump = [params for sql, params in cur.executed if "resume_count" in sql]
    assert bump and int(bump[-1][0]) == 3


def test_续跑次数用尽就停下_不再拉起(monkeypatch):
    _patch(monkeypatch, _session(worker_pid=999999, resume_count=explore.MAX_RESUMES))
    spawned: list[int] = []
    monkeypatch.setattr(explore, "_spawn_worker", lambda sid: spawned.append(sid))
    stopped: list[tuple] = []
    monkeypatch.setattr(
        explore, "finish", lambda sid, msg, status="stopped": stopped.append((sid, msg, status))
    )
    explore.supervise()
    assert spawned == []
    assert stopped and stopped[0][2] == "failed"


def test_用户点过停止就不复活(monkeypatch):
    # running_session() 用 status='running' 过滤，stopped 的行根本取不到
    _patch(monkeypatch, None)
    spawned: list[int] = []
    monkeypatch.setattr(explore, "_spawn_worker", lambda sid: spawned.append(sid))
    assert explore.supervise() is None
    assert spawned == []


def test_僵尸进程算不在(monkeypatch):
    import os

    assert explore._pid_alive(os.getpid()) is True
    assert explore._pid_alive(999999) is False
    assert explore._pid_alive(None) is False
    assert explore._pid_alive("abc") is False


def test_resume_progress_从日志重建进度(monkeypatch):
    rows = [
        {"name": "base-v1", "rule": '{"type":"group","children":[]}', "kept": 0, "score": None},
        {"name": "base-v2", "rule": '{"type":"group","children":[{"name":"x"}]}', "kept": 1, "score": 41.5},
        {"name": "base-v7", "rule": '{"type":"group","children":[{"name":"y"}]}', "kept": 0, "score": None},
    ]
    cur = _Cur(rows)
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    monkeypatch.setattr(explore, "_connect", lambda: _Conn(cur))
    state = explore.resume_progress(7)
    assert state["searched"] == 3
    assert state["kept"] == 1
    assert len(state["seen"]) == 3
    # 名字里的最大版本号要接上，否则续跑会从 -v1 重新编号、和已有行撞名
    assert state["tag"] == 7
    assert state["kept_rules"][0][0] == 41.5


def test_canon_忽略节点_id():
    left = {"type": "group", "id": "a1", "children": [{"id": "c1", "name": "pct"}]}
    right = {"type": "group", "id": "zz", "children": [{"id": "c9", "name": "pct"}]}
    assert explore.canon(left) == explore.canon(right)
    # 真正不同的规则必须不等（否则「已搜过」会把所有候选当成同一条）
    assert explore.canon({"type": "group", "children": [{"name": "volume"}]}) != explore.canon(left)


def test_手动继续上一次被中断的搜索(monkeypatch):
    # 用户 2026-12-03 第 3 条：被中断的搜索可以「重新开始计算」，且从断点接着来
    row = _session(status="stopped", searched=113, kept=13, worker_pid=None)
    cur = _Cur([row])
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    monkeypatch.setattr(explore, "_connect", lambda: _Conn(cur))
    monkeypatch.setattr(explore, "_now", lambda: dt.datetime(2026, 12, 3, 11, 0, 0))
    spawned: list[int] = []
    monkeypatch.setattr(explore, "_spawn_worker", lambda sid: spawned.append(sid))
    out = explore.resume()
    assert out == {"id": 7, "status": "running", "searched": 113, "kept": 13}
    assert spawned == [7]
    update = [sql for sql, _ in cur.executed if "set status = 'running'" in sql]
    assert update, "必须把会话改回 running，否则 supervisor 不会接管"


def test_继续时已有搜索在跑就拒绝(monkeypatch):
    row = _session(status="running", worker_pid=1)
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    monkeypatch.setattr(explore, "_connect", lambda: _Conn(_Cur([row])))
    monkeypatch.setattr(explore, "_pid_alive", lambda pid: True)
    try:
        explore.resume()
    except explore.ExploreError as exc:
        assert "已经有一条搜索在跑" in str(exc)
    else:  # pragma: no cover - 没抛就是回归
        raise AssertionError("应当拒绝")


def test_worker_脚本优先用部署目录里的那份(monkeypatch, tmp_path):
    """发版只铺 /opt/PanWatch/app，不碰 /opt/PanWatch/scripts。

    如果这里先找 /opt/PanWatch，跑的就是上一次手工拷过去的旧 worker —— 后端支持续跑、
    worker 不支持，续跑等于从 0 重来，且没有任何报错（2026-12-03 实测踩到）。
    """
    (tmp_path / "app" / "scripts").mkdir(parents=True)
    (tmp_path / "root" / "scripts").mkdir(parents=True)
    (tmp_path / "app" / "scripts" / "explore_worker.py").write_text("# app")
    (tmp_path / "root" / "scripts" / "explore_worker.py").write_text("# root")
    monkeypatch.setattr(
        explore, "WORKER_SCRIPT_BASES", (tmp_path / "app", tmp_path / "root")
    )
    assert explore._worker_script() == tmp_path / "app" / "scripts" / "explore_worker.py"


def test_ensure_started_只注册一次(monkeypatch):
    calls: list[int] = []
    threads: list[object] = []

    class _Thread:
        def __init__(self, target, name, daemon):
            threads.append(name)

        def start(self):
            return None

    monkeypatch.setattr(explore, "supervise", lambda: calls.append(1))
    monkeypatch.setattr(explore.threading, "Thread", _Thread)
    monkeypatch.setattr(explore, "_started", False)
    explore.ensure_started()
    explore.ensure_started()
    assert calls == [1]
    assert threads.count("explore-supervisor") == 1
    monkeypatch.setattr(explore, "_started", False)
