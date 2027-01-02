"""备份恢复必须把「四个描述量」一起搬回来（2026-12-09 事故）。

事故经过：恢复 100 条条件时，``preset_import`` 只搬了 ``score``，``prob`` /
``signals`` / ``expectancy`` / ``avg_win`` / ``avg_loss`` 全丢。后果不是报错，而是
**静默失效**：判定拿不到 prob → 一律 ``unknown`` → 页面显示「待观察」、
股票推荐筛不出任何条件。库里看起来「恢复成功 100 条」，实际全是空壳。

所以这里钉两件事：导出文件里的四个数必须读进 records；写库时必须以
``set_score`` 再写一遍（``save`` 只认 score）。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "preset_import.py"


def _module():
    spec = importlib.util.spec_from_file_location("preset_import_under_test", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_load_dump_keeps_the_four_numbers(tmp_path):
    dump = tmp_path / "d.json"
    dump.write_text(json.dumps({"items": [{
        "name": "小盘-x", "request": {"rule": {}}, "score": 30.4,
        "prob": 53.7, "signals": 209881, "expectancy": 3.04,
        "avg_win": 12.1, "avg_loss": 8.1, "score_at": "2026-12-09T06:00:00",
        "source": "search",
    }]}, ensure_ascii=False), encoding="utf-8")

    rows = _module().load_dump(dump)
    assert len(rows) == 1
    row = rows[0]
    assert row["prob"] == pytest.approx(53.7)
    assert row["signals"] == 209881
    assert row["expectancy"] == pytest.approx(3.04)
    assert row["avg_win"] == pytest.approx(12.1)
    assert row["avg_loss"] == pytest.approx(8.1)
    assert row["source"] == "search"
    assert row["score_at"] == "2026-12-09T06:00:00"


def test_missing_numbers_stay_none_not_zero(tmp_path):
    """没有概率 ≠ 概率 0：缺列必须是 None，否则会被判成「胜率 0%」直接删掉。"""
    dump = tmp_path / "d.json"
    dump.write_text(json.dumps([{"name": "n", "request": {"rule": {}}, "score": 1.0}]),
                    encoding="utf-8")
    row = _module().load_dump(dump)[0]
    assert row["prob"] is None and row["signals"] is None and row["expectancy"] is None
