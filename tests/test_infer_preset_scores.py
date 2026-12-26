"""条件分数：**单分数**（2026-11-29 定稿），分数只进 ``screen_preset.score`` 列。

三条要求：
1. 分数不写进条件名（``_716_491`` 那种后缀退役）—— 名字是人的标识；
2. 一轮跑完，调度器把这一轮的分数写进条件库的分数列，不改名；
3. 两个分数段并存时取验证段（未参与搜索的那段），不取训练段。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from src.modules.market.fork_infer import search
from src.modules.market.fork_screen import presets as presets_mod

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- 单分数取值
def test_两段并存时取验证段():
    """训练段是搜索看过的样本，拿它当分数等于自己给自己打分。"""
    assert search._single_score({"scores": {"train": {"score": 99.9}, "test": {"score": 77.8}}}) == 77.8


def test_只有训练段时也能取到():
    assert search._single_score({"scores": {"train": {"score": 71.6}}}) == 71.6


def test_新口径直接一个score字段():
    assert search._single_score({"scores": {"score": 41.5}}) == 41.5


def test_没有分数返回None():
    assert search._single_score({}) is None
    assert search._single_score({"scores": {"train": {"score": None}}}) is None


def test_老名字的后缀只是被剥掉_不再当分数():
    assert search.strip_score_suffix("r11050610_716_491") == "r11050610"
    assert search.strip_score_suffix("base_1") == "base_1"  # 1 位数字不算评分后缀
    assert search.strip_score_suffix("无条件") == "无条件"


# ---------------------------------------------------------------- 调度器写分
def _seed(name: str, rule: dict | None = None) -> None:
    """往条件库（单测里是内存实现）里塞一条条件。"""
    presets_mod.save(
        name,
        {"rule": rule or {"type": "group"}, "trading_days": 30},
        overwrite=True,
    )


def test_轮次跑完后把分数写进分数列_名字不变():
    scheduler = _load("scheduler_scores", "scripts/infer_scheduler.py")
    _seed("r11050610", {"type": "group", "id": "keep-me"})
    state = {"starts": [{"run_id": "run-1", "preset": "r11050610"}]}
    runs = [{"run_id": "run-1", "status": "done", "score_train": 71.6, "score_test": 49.1}]

    scheduler.rename_preset_with_scores(runs, state)

    record = presets_mod.load("r11050610")
    assert record["name"] == "r11050610"  # 名字一个字没动
    assert record["score"] == 49.1  # 取的是验证段
    assert record["request"]["rule"] == {"type": "group", "id": "keep-me"}


def test_没有分数就不写分():
    scheduler = _load("scheduler_scores2", "scripts/infer_scheduler.py")
    _seed("r11050610")
    state = {"starts": [{"run_id": "run-1", "preset": "r11050610"}]}

    scheduler.rename_preset_with_scores([{"run_id": "run-1", "status": "done"}], state)

    assert presets_mod.load("r11050610")["score"] is None
    assert "renamed" not in state


def test_写分是幂等的():
    scheduler = _load("scheduler_scores3", "scripts/infer_scheduler.py")
    _seed("e11051525")
    state = {"starts": [{"run_id": "run-1", "preset": "e11051525"}]}
    runs = [{"run_id": "run-1", "status": "done", "score_train": 52.0, "score_test": 61.0}]

    scheduler.rename_preset_with_scores(runs, state)
    scheduler.rename_preset_with_scores(runs, state)

    names = sorted(item["name"] for item in presets_mod.list_all())
    assert names == ["e11051525"]
    assert presets_mod.load("e11051525")["score"] == 61.0


# ---------------------------------------------------------------- 导入脚本
def test_导入脚本认数组和items两种格式(tmp_path):
    script = _load("preset_import", "scripts/preset_import.py")
    payload = {
        "name": "e11191720",
        "request": {"trading_days": 30, "rule": {"type": "group"}},
        "score": 32.8,
        "saved_at": "2026-11-19T17:20:19",
    }
    for wrap in ([payload], {"items": [payload]}):
        path = tmp_path / "dump.json"
        path.write_text(json.dumps(wrap, ensure_ascii=False), encoding="utf-8")
        records = script.load_dump(path)
        assert len(records) == 1
        assert records[0]["name"] == "e11191720"
        assert records[0]["score"] == 32.8
        assert records[0]["saved_at"].year == 2026


def test_导入脚本丢掉缺字段的坏行(tmp_path):
    script = _load("preset_import2", "scripts/preset_import.py")
    path = tmp_path / "bad.json"
    path.write_text(
        json.dumps([{"name": "没有请求"}, "不是对象", {"request": {}}], ensure_ascii=False),
        encoding="utf-8",
    )
    assert script.load_dump(path) == []


# ---------------------------------------------------------------- 免登录兜底
def test_关掉应用层登录时用空token继续(tmp_path, monkeypatch):
    """服务器上应用登录被关掉（auth_not_configured）时不能把整轮调度判成 api_unreachable。"""
    scheduler = _load("scheduler_login", "scripts/infer_scheduler.py")
    monkeypatch.setattr(scheduler, "API", "http://api.test")
    cred = tmp_path / ".agent_api.json"
    cred.write_text(json.dumps({"username": "admin", "password": "x"}), encoding="utf-8")
    monkeypatch.setattr(scheduler, "CRED_FILE", str(cred))
    monkeypatch.setattr(scheduler, "LOG_FILE", str(tmp_path / "s.log"))

    class _Err:
        code = 400

        def read(self) -> bytes:
            return b'{"code":400,"error_code":"auth_not_configured","message":"\xe8\xaf\xb7\xe5\x85\x88\xe8\xae\xbe\xe7\xbd\xae\xe8\xb4\xa6\xe5\x8f\xb7"}'

        def __enter__(self):
            raise AssertionError("不应走到这里")

        def __exit__(self, *a):
            return False

        def close(self):
            return None

    def fake_urlopen(req, timeout=0):
        raise scheduler.urllib.error.HTTPError("http://api.test/api/auth/login", 400,
                                               "Bad Request", {}, _Err())

    monkeypatch.setattr(scheduler.urllib.request, "urlopen", fake_urlopen)
    assert scheduler._login() == ""
    # 空 token 不能发 "Bearer " 头
    assert scheduler._headers("") == {}
    assert scheduler._headers("abc") == {"Authorization": "Bearer abc"}


def test_自动保存用轮次自己的时间戳命名():
    """同一个 tick 里保存多个轮次时，名字要能看出是哪一轮（不能全是 p11051755）。"""
    scheduler = _load("scheduler_stamp", "scripts/infer_scheduler.py")
    assert scheduler._run_stamp("20261105-061033-27hz") == "11050610"
    assert scheduler._run_stamp("20261102-082002-8aii") == "11020820"
    assert len(scheduler._run_stamp("")) == 8
