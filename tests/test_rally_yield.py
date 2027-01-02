"""大涨评分「让位股票推荐」的口径。

背景（2026-12-10 实测）：让位检查原来只在两个市场之间做，而一个市场 200 条约 90 分钟。
推荐 20:20 起跑时若正好撞在中间，整场都不让位——推荐跑了 2.9 小时，评分同一时间满载，
mysqld 被换出 768MB，日志里一条让位记录都没有。

修法是把检查下沉到每个事件前。这里钉住三件事：
- 推荐在跑时阻塞并间隔 60 秒复查；
- 推荐结束后放行，并补一行日志；
- 没有推荐时立即放行、不打印（否则日志每秒都在刷）。
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest


def _load_score():
    spec = importlib.util.spec_from_file_location(
        "rally_score_market", Path(__file__).resolve().parents[1] / "scripts" / "rally_score_market.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


score = _load_score()


def _install_busy(monkeypatch, answers: list[list[int]]) -> list[int]:
    """把 rally_busy 换掉：pick_worker_pids() 依次返回 answers，记录 sleep 的时长。"""

    queue = list(answers)

    def pick_worker_pids() -> list[int]:
        return queue.pop(0) if queue else []

    monkeypatch.setitem(sys.modules, "rally_busy", types.SimpleNamespace(pick_worker_pids=pick_worker_pids))
    return []


def _record_sleeps(monkeypatch) -> list[int]:
    sleeps: list[int] = []
    monkeypatch.setattr(score.time, "sleep", lambda seconds: sleeps.append(seconds))
    return sleeps


def test_blocks_while_pick_running_then_resumes(monkeypatch, capsys):
    _install_busy(monkeypatch, [[1234], [1234], []])
    sleeps = _record_sleeps(monkeypatch)

    score.yield_to_pick("sh")

    out = capsys.readouterr().out
    assert "股票推荐在跑（pid 1234）" in out
    assert "股票推荐已结束，评分继续" in out
    # 两次查到在跑 → 睡两次；查到没有 → 放行
    assert sleeps == [60, 60]


def test_returns_immediately_when_idle(monkeypatch, capsys):
    _install_busy(monkeypatch, [[]])
    sleeps = _record_sleeps(monkeypatch)

    score.yield_to_pick("sh")

    assert sleeps == []
    assert capsys.readouterr().out == ""


def test_detection_failure_does_not_kill_scoring(monkeypatch, capsys):
    """判不出来时不能把评分钉死：直接放行，一个异常都不抛。"""

    def boom() -> list[int]:
        raise RuntimeError("/proc 读不了")

    monkeypatch.setitem(sys.modules, "rally_busy", types.SimpleNamespace(pick_worker_pids=boom))
    sleeps = _record_sleeps(monkeypatch)

    score.yield_to_pick("sh")

    assert sleeps == []
    assert capsys.readouterr().out == ""


def test_yield_is_checked_before_every_block():
    """源码层面钉住：每一批开跑前第一件事就是让位检查（不是只在市场之间查）。

    2026-12-13 起评分按 50 条一批走 ``score_batch``（一批共用一次序列构建），
    循环从「逐事件」变成「逐批」，但让位语义不能退化：一批 50 条约 6 分钟，
    仍然远小于「只在市场之间查」时的 90 分钟盲区。
    """

    source = (Path(__file__).resolve().parents[1] / "scripts" / "rally_score_market.py").read_text(encoding="utf-8")
    loop = source.index("for base in range(0, len(items), step):")
    body = source[loop : loop + 260]
    assert "yield_to_pick(args.market)" in body
    # 逐事件循环不该再单独留一个（留了就是两处都要维护，迟早只改一处）
    assert "for event_id, value in prepared.items():" not in source


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__])
