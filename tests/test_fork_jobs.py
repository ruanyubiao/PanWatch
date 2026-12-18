"""fork 定时作业的启动器：让重活起在独立 cgroup 里（systemd-run）。

背景（2026-12-18）：条件维护原来是 panwatch 的 Popen 子进程，和 uvicorn 同一个
cgroup。``systemctl restart panwatch`` 会把整个 cgroup 一起 SIGTERM —— 12-16、
12-17 两晚 20:00 的条件维护都是在发布重启时被无声杀掉（日志无报错、分数两天没刷新）。
这些用例钉的是：走 systemd-run、unit 名可预测（同一天同名 → 去重）、失败自动退回
Popen（行为不退化）。
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_unit_name_is_predictable_and_valid():
    from src.modules.market import fork_jobs

    # 调度器里的 id 本身带 fork_ 前缀，unit 名不该出现 fork-fork-
    assert fork_jobs.unit_name("fork_preset_daily", "20261218") == "fork-preset-daily-20261218"
    assert fork_jobs.unit_name("pick_worker", "20261218") == "fork-pick-worker-20261218"
    # 下划线全换成连字符：systemd unit 名里带 _ 不好看也容易和模板变量混
    assert "_" not in fork_jobs.unit_name("pick_worker", "20261218")


def test_spawn_uses_systemd_run_so_it_gets_its_own_cgroup(monkeypatch, tmp_path):
    from src.modules.market import fork_jobs

    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = list(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(fork_jobs, "_systemd_usable", lambda: True)
    monkeypatch.setattr(fork_jobs, "unit_active", lambda unit: False)
    monkeypatch.setattr(fork_jobs, "_main_pid", lambda unit: 4321)
    monkeypatch.setattr(fork_jobs.subprocess, "run", fake_run)
    monkeypatch.delenv(fork_jobs.NO_SYSTEMD_ENV, raising=False)

    res = fork_jobs.spawn(
        "fork_preset_daily",
        ["/bin/bash", "/opt/PanWatch/app/scripts/preset_daily.sh"],
        log_path=tmp_path / "preset_daily.log",
        app_root=Path("/opt/PanWatch/app"),
        env_extra={"DATA_DIR": str(tmp_path)},
    )

    assert res["mode"] == "systemd"
    assert res["pid"] == 4321
    assert res["unit"] == fork_jobs.unit_name("fork_preset_daily", res["unit"].rsplit("-", 1)[-1])

    args = captured["args"]
    assert args[0] == "sudo" and args[1] == "-n"
    assert any(a.startswith("--unit=") for a in args)
    assert "--collect" in args, "退出后自动回收 unit，不留垃圾"
    assert any(a.startswith("--uid=") for a in args), "仍以 ubuntu 身份跑，不留下 root 属主文件"
    assert any("StandardOutput=append:" in a for a in args)
    assert f"--setenv=DATA_DIR={tmp_path}" in args
    # 真正的命令在 -- 之后
    assert args[args.index("--") + 1:] == ["/bin/bash", "/opt/PanWatch/app/scripts/preset_daily.sh"]


def test_spawn_skips_when_same_unit_still_running(monkeypatch, tmp_path):
    """同名 unit 还在跑 → 跳过（跨重启也成立，这是这套改动的主要目的）。"""
    from src.modules.market import fork_jobs

    monkeypatch.setattr(fork_jobs, "_systemd_usable", lambda: True)
    monkeypatch.setattr(fork_jobs, "unit_active", lambda unit: True)
    called = []
    monkeypatch.setattr(fork_jobs.subprocess, "run", lambda *a, **k: called.append(a))
    monkeypatch.delenv(fork_jobs.NO_SYSTEMD_ENV, raising=False)

    res = fork_jobs.spawn(
        "fork_preset_daily",
        ["/bin/bash", "x.sh"],
        log_path=tmp_path / "x.log",
        app_root=tmp_path,
    )

    assert res["mode"] == "skipped"
    assert res["pid"] is None
    assert called == [], "跳过的意思是一次都不该起"


def test_spawn_falls_back_to_popen_when_systemd_run_fails(monkeypatch, tmp_path):
    from src.modules.market import fork_jobs

    monkeypatch.setattr(fork_jobs, "_systemd_usable", lambda: True)
    monkeypatch.setattr(fork_jobs, "unit_active", lambda unit: False)
    monkeypatch.setattr(
        fork_jobs.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="boom"),
    )

    class FakeProc:
        pid = 999

    monkeypatch.setattr(fork_jobs.subprocess, "Popen", lambda cmd, **kw: FakeProc())

    res = fork_jobs.spawn(
        "fork_preset_daily",
        ["/bin/bash", "x.sh"],
        log_path=tmp_path / "x.log",
        app_root=tmp_path,
    )

    assert res["mode"] == "popen"
    assert res["pid"] == 999


def test_no_systemd_switch_forces_plain_popen(monkeypatch, tmp_path):
    from src.modules.market import fork_jobs

    monkeypatch.setenv(fork_jobs.NO_SYSTEMD_ENV, "1")

    class FakeProc:
        pid = 123

    monkeypatch.setattr(fork_jobs.subprocess, "Popen", lambda cmd, **kw: FakeProc())

    res = fork_jobs.spawn("x", ["/bin/true"], log_path=tmp_path / "x.log", app_root=tmp_path)

    assert res["mode"] == "popen"
    assert res["pid"] == 123


def test_clean_env_drops_values_that_would_break_setenv(monkeypatch):
    from src.modules.market import fork_jobs

    env = fork_jobs._clean_env({"GOOD": "ok", "BAD": "line1\nline2", "ALSO_BAD=key": "x"})

    assert env["GOOD"] == "ok"
    assert "BAD" not in env
    assert "ALSO_BAD=key" not in env
