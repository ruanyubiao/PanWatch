"""打分任务的状态判定：僵尸进程要算「已退出」（2026-11-30 云端实测的坑）。

子进程跑完但不回收会变成 ``<defunct>``，``os.kill(pid, 0)`` 依然成功，于是任务永远
显示「计算中」，用户会以为打分卡死了。这里钉住：僵尸 = 已退出，并据此判 done/failed。
"""

from __future__ import annotations

import json

import pytest

from src.modules.market.fork_screen import score_jobs


@pytest.fixture()
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    return tmp_path


def test_zombie_detection_reads_proc(monkeypatch):
    monkeypatch.setattr(score_jobs, "_is_zombie", lambda pid: True)
    monkeypatch.setattr(score_jobs.os, "kill", lambda pid, sig: None)
    assert score_jobs._pid_alive(1234) is False


def test_running_process_is_alive(monkeypatch):
    monkeypatch.setattr(score_jobs, "_is_zombie", lambda pid: False)
    monkeypatch.setattr(score_jobs.os, "kill", lambda pid, sig: None)
    assert score_jobs._pid_alive(1234) is True


def test_dead_pid_is_not_alive(monkeypatch):
    def boom(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(score_jobs.os, "kill", boom)
    assert score_jobs._pid_alive(999999) is False


def test_finished_job_flips_to_done_when_score_landed(state_dir, monkeypatch):
    """进程变僵尸 + 库里 score_at 变了 → done（不是一直 running）。"""
    state_dir.joinpath(score_jobs.STATE_FILE).write_text(json.dumps({"jobs": {
        "p11040240": {
            "state": "running", "pid": 4242, "started_at": "2026-11-30T16:38:24",
            "started_ts": 1.0, "score_at_before": "2026-11-30T15:41:20",
        }
    }}), encoding="utf-8")
    monkeypatch.setattr(score_jobs, "_pid_alive", lambda pid: False)
    monkeypatch.setattr(score_jobs, "_score_at_of", lambda name: "2026-11-30T16:48:29")
    assert score_jobs.status("p11040240")["state"] == "done"


def test_finished_job_flips_to_failed_without_score(state_dir, monkeypatch):
    state_dir.joinpath(score_jobs.STATE_FILE).write_text(json.dumps({"jobs": {
        "x": {"state": "running", "pid": 4243, "started_at": "2026-11-30T16:38:24",
              "started_ts": 1.0, "score_at_before": None}
    }}), encoding="utf-8")
    monkeypatch.setattr(score_jobs, "_pid_alive", lambda pid: False)
    monkeypatch.setattr(score_jobs, "_score_at_of", lambda name: None)
    assert score_jobs.status("x")["state"] == "failed"
