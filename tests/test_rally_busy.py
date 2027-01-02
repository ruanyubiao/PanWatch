"""rally_busy.py 的判活口径：只看 argv[1]，别被"命令行里含这串字"骗到。

背景（都是实测踩过的）：
- ``pgrep -f 'scripts/pick_worker.py'`` 会匹配到检查者自己（bash -c 的命令行里含这串字），
  让位函数于是永久阻塞，大涨评分流水线再也不动。
- ``pgrep -f '[p]ython .*pick_worker\\.py'`` 也不够：把整段脚本作为一条命令传给远端 shell 时，
  那条 ``bash -c`` 的命令行本身含 "python ... pick_worker.py"。
所以改成读 /proc/<pid>/cmdline，只认 argv[1] 以 scripts/pick_worker.py 结尾、且 argv[0] 是 python。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "rally_busy", Path(__file__).resolve().parents[1] / "scripts" / "rally_busy.py"
)
busy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(busy)

PROC_GLOB = "/proc/[0-9]*/cmdline"


def _fake_proc(monkeypatch, cmdlines: list[list[str] | None]) -> list[int]:
    """把 /proc 扫描替换成固定表；返回每份 cmdline 期望对应的 pid。"""
    paths = [f"/proc/{100 + i}/cmdline" for i in range(len(cmdlines))]
    table = dict(zip(paths, cmdlines))
    real_glob = busy.glob.glob
    monkeypatch.setattr(
        busy.glob, "glob", lambda pattern: paths if pattern == PROC_GLOB else real_glob(pattern)
    )
    monkeypatch.setattr(busy, "_cmdline", lambda path: table.get(path))
    return [100 + i for i in range(len(cmdlines))]


def test_detects_real_pick_worker_invocation(monkeypatch):
    _fake_proc(
        monkeypatch,
        [["/opt/PanWatch/venv/bin/python", "/opt/PanWatch/app/scripts/pick_worker.py", "--date", "2026-12-11"]],
    )
    assert busy.pick_worker_pids() == [100]


def test_ignores_python_dash_c_that_mentions_the_script(monkeypatch):
    """python -c 的 argv[1] 是 -c，脚本名只出现在代码字符串里，不能算在跑。"""
    _fake_proc(
        monkeypatch,
        [["/opt/PanWatch/venv/bin/python", "-c", "import time; time.sleep(9)  # scripts/pick_worker.py"]],
    )
    assert busy.pick_worker_pids() == []


def test_ignores_non_python_process(monkeypatch):
    """编辑器 / grep / shell 打开这个文件，命令行里也有这串字，但不能算推荐在跑。"""
    _fake_proc(
        monkeypatch,
        [
            ["/bin/bash", "-c", "grep -n scripts/pick_worker.py scripts/rally_pipeline.sh"],
            ["/usr/bin/vim", "/opt/PanWatch/app/scripts/pick_worker.py"],
        ],
    )
    assert busy.pick_worker_pids() == []


def test_skips_unreadable_and_empty_cmdline(monkeypatch):
    _fake_proc(monkeypatch, [None, []])
    assert busy.pick_worker_pids() == []


def test_picks_only_the_matching_one_among_many(monkeypatch):
    _fake_proc(
        monkeypatch,
        [
            ["python", "-V"],
            ["python3", "/opt/PanWatch/app/scripts/pick_worker.py"],
            ["python", "/opt/PanWatch/app/scripts/rally_score_market.py", "--market", "sh"],
        ],
    )
    assert busy.pick_worker_pids() == [101]


def test_exit_codes_are_stable(monkeypatch, capsys):
    _fake_proc(monkeypatch, [["python", "scripts/pick_worker.py"]])
    assert busy.main() == 0
    assert capsys.readouterr().out.strip() == "100"

    _fake_proc(monkeypatch, [["python", "-V"]])
    assert busy.main() == 1


def test_unknown_verdict_does_not_block(monkeypatch):
    """判不出来时返回 2，让 shell 那边按"没在跑"处理——绝不能把流水线永久钉死。"""
    monkeypatch.setattr(busy.glob, "glob", lambda pattern: pytest.fail("should not reach glob"))
    monkeypatch.setattr(
        busy, "pick_worker_pids", lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    assert busy.main() == 2
