"""搜索让位：跑股票推荐时停搜索，跑完自动继续（用户 2026-12-05）。

背景：推荐和条件搜索都要几百 MB 的全市场面板，4C4G 上并跑会 OOM（12-03 已发生）。
所以推荐开跑前把搜索停掉，跑完再放它按断点续跑。

契约：
- 暂停**不改会话状态**（仍是 running），只挡巡检 + 杀掉 worker。改成 stopped 的话
  巡检就再也不拉起它，还得另存「该恢复哪条」。
- 占位文件记着推荐进程的 pid：那个进程死了（崩溃 / 被 OOM / 机器重启），占位自动
  失效 —— 遗留文件不该让搜索永远不开工。
- 恢复 = 清占位 + 立刻巡检一次，不等那 60 秒。
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

from src.modules.market.fork_screen import explore


def _hold_at(monkeypatch, tmp_path):
    path = tmp_path / explore.HOLD_FILE_NAME
    monkeypatch.setattr(explore, "_hold_path", lambda: path)
    return path


class _Cur:
    def __init__(self):
        self.executed: list[tuple[str, tuple]] = []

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


def test_没有占位文件就不拦巡检(monkeypatch, tmp_path):
    _hold_at(monkeypatch, tmp_path)
    assert explore.hold_active() is False


def test_占位进程还活着就拦(monkeypatch, tmp_path):
    path = _hold_at(monkeypatch, tmp_path)
    path.write_text(json.dumps({"reason": "股票推荐运行中", "pid": os.getpid()}), encoding="utf-8")
    assert explore.hold_active() is True


def test_占位进程已经死了就自动清掉(monkeypatch, tmp_path):
    path = _hold_at(monkeypatch, tmp_path)
    path.write_text(json.dumps({"reason": "股票推荐运行中", "pid": 999999}), encoding="utf-8")
    assert explore.hold_active() is False
    assert not path.exists(), "遗留的占位文件必须自己消失，否则搜索永远不开工"


def test_有占位时不续跑(monkeypatch, tmp_path):
    path = _hold_at(monkeypatch, tmp_path)
    path.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    monkeypatch.setattr(explore, "running_session", lambda: {"id": 7, "status": "running", "worker_pid": None})
    spawned: list[int] = []
    monkeypatch.setattr(explore, "_spawn_worker", lambda sid: spawned.append(sid))
    assert explore.supervise() is None
    assert spawned == []


def test_暂停杀worker但会话仍是running(monkeypatch, tmp_path):
    path = _hold_at(monkeypatch, tmp_path)
    monkeypatch.setattr(explore, "running_session",
                        lambda: {"id": 7, "status": "running", "worker_pid": 4242})
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(explore.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(explore, "_pid_alive", lambda pid: True)
    notes: list[tuple] = []
    monkeypatch.setattr(explore, "update_session", lambda sid, **kw: notes.append((sid, kw)))

    out = explore.hold_pause("股票推荐运行中", pid=1234)

    assert out and out["id"] == 7
    assert killed == [(4242, explore.signal.SIGTERM)]
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["pid"] == 1234
    # 只写说明，不改状态：状态一改 stopped，巡检就不会再拉起它
    assert notes and "status" not in notes[0][1]
    assert "已暂停" in notes[0][1]["message"]


def test_暂停时没有搜索在跑就不报错(monkeypatch, tmp_path):
    path = _hold_at(monkeypatch, tmp_path)
    monkeypatch.setattr(explore, "running_session", lambda: None)
    assert explore.hold_pause("股票推荐运行中", pid=1) is None
    assert path.exists(), "即使没有会话也要占位，避免推荐跑到一半巡检拉起一个"


def test_恢复清掉占位并立刻巡检(monkeypatch, tmp_path):
    path = _hold_at(monkeypatch, tmp_path)
    path.write_text(json.dumps({"pid": 1}), encoding="utf-8")
    monkeypatch.setattr(explore, "running_session", lambda: {"id": 7, "status": "running", "worker_pid": None})
    cur = _Cur()
    monkeypatch.setattr(explore, "_connect", lambda: _Conn(cur))
    called: list[int] = []
    monkeypatch.setattr(explore, "supervise", lambda: called.append(1))
    explore.release_hold()
    assert not path.exists()
    assert called == [1], "恢复不能只清文件，要立刻接上（否则要等 60 秒巡检）"
    assert any("resume_count = 0" in sql for sql, _ in cur.executed), \
        "计划内的让位要吃崩溃预算的话，二十天后一次正常发布就会把搜索判成 failed"


# --------------------------------------------------------------- pick_worker

def _load_worker():
    path = Path(__file__).resolve().parents[1] / "scripts" / "pick_worker.py"
    spec = importlib.util.spec_from_file_location("pick_worker_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pick_worker_开跑前暂停_失败也要恢复(monkeypatch):
    """推荐失败（这里是故意抛异常）时，finally 里必须把搜索放回去。"""
    worker = _load_worker()
    from src.modules.market.fork_pick import service, store

    calls: list[str] = []
    monkeypatch.setattr(explore, "hold_pause", lambda reason, **kw: calls.append(f"pause:{reason}") or {"id": 3})
    monkeypatch.setattr(explore, "release_hold", lambda: calls.append("release"))

    def _run(day, window=30, progress=None):
        calls.append("run")
        raise RuntimeError("boom")

    class _Store:
        def ensure_schema(self):
            pass

        def run_of(self, day):
            return None

        def finish_run(self, *a, **k):
            pass

    monkeypatch.setattr(service, "run", _run)
    monkeypatch.setattr(store, "PickStore", _Store)
    monkeypatch.setattr(sys, "argv", ["pick_worker.py", "--date", "2026-12-05", "--window", "30"])

    assert worker.main() == 1
    assert calls[0] == "pause:股票推荐运行中"
    assert "run" in calls
    assert calls[-1] == "release", "推荐崩了也必须把搜索放回去"
