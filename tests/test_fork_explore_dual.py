"""条件搜索两侧都留（用户 2026-12-31）：成功概率高 + 失败概率高。

契约
----
- 成功侧照旧：``explore.keepable``（胜率 ≥ 60%、n ≥ 300、E > 0）+ 分数高于父条件
  → 条件列表（``screen_preset``，source=search）。
- 失败侧新增：``explore.avoidable``（胜率 ≤ 40% = 失败概率 ≥ 60%、n ≥ 300、E < 0）
  + 胜率低于父条件 → 回避股票的失败条件目录（``stock_avoid_condition``，
  cond_id 带 ``search:`` 前缀）。
- 每日 ``replace_conditions`` 的整表替换只动固定候选，不抹掉搜索产出的行。
- 定时作业 ``explore_jobs`` 每 30 分钟补位：没有 running 会话就建一条（spawn=False），
  占位文件（别的重作业在跑）时让位。
"""

from __future__ import annotations

import datetime as _dt

from src.modules.market.fork_avoid import store as avoid_store
from src.modules.market.fork_screen import explore, explore_jobs


# ------------------------------------------------------------------ 门槛

def test_avoidable_is_the_mirror_gate():
    assert explore.avoidable(0.40, 300, -0.01) is True
    assert explore.avoidable(0.30, 500, -0.02) is True
    assert explore.avoidable(0.401, 300, -0.01) is False, "失败概率不足 60%"
    assert explore.avoidable(0.40, 299, -0.01) is False
    assert explore.avoidable(0.40, 300, 0.0) is False, "期望必须为负"
    assert explore.avoidable(0.40, 300, 0.01) is False
    assert explore.avoidable(None, 300, -0.01) is False
    assert explore.avoidable(0.40, None, -0.01) is False
    assert explore.avoidable(0.40, 300, None) is False


def test_two_sides_do_not_overlap():
    # 成功门槛与失败门槛之间是空的（55% 胜率两边都不算）
    assert explore.keepable(0.55, 1000, 0.01) is False
    assert explore.avoidable(0.55, 1000, -0.01) is False
    assert explore.keepable(0.60, 300, 0.01) is True
    assert explore.avoidable(0.60, 300, 0.01) is False


# ------------------------------------------------------------------ 续跑进度

class _Cur:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql, params=None):
        return None

    def fetchall(self):
        return list(self._rows)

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


def test_resume_progress_splits_success_and_avoid(monkeypatch):
    rows = [
        {"name": "base-v1", "rule": '{"type":"group","children":[]}', "kept": 0,
         "score": None, "prob": None},
        {"name": "base-v2", "rule": '{"type":"group","children":[{"name":"a"}]}', "kept": 1,
         "score": 41.5, "prob": 61.0},
        {"name": "base-v3", "rule": '{"type":"group","children":[{"name":"b"}]}', "kept": 1,
         "score": -18.0, "prob": 31.2},
        {"name": "base-v4", "rule": '{"type":"group","children":[{"name":"c"}]}', "kept": 1,
         "score": None, "prob": None},
    ]
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    monkeypatch.setattr(explore, "_connect", lambda: _Conn(_Cur(rows)))
    state = explore.resume_progress(9)
    assert state["searched"] == 4 and state["kept"] == 3
    assert [item[1] for item in state["kept_rules"]] == ["base-v2", "base-v4"], \
        "没有 prob 的老数据仍算成功侧"
    assert [item[1] for item in state["avoid_rules"]] == ["base-v3"]
    assert state["avoid_rules"][0][0] == 31.2


# ------------------------------------------------------------------ 定时补位

def _patch_running(monkeypatch, *, running, hold=False, spawned=None):
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    monkeypatch.setattr(explore, "running_session", lambda: running)
    monkeypatch.setattr(explore, "hold_active", lambda: hold)
    calls: list[dict] = []

    def _start(**kwargs):
        calls.append(kwargs)
        return {"id": 77, "status": "running"}

    monkeypatch.setattr(explore, "start", _start)
    return calls


def test_ensure_running_creates_when_idle_without_spawning(monkeypatch):
    calls = _patch_running(monkeypatch, running=None)
    out = explore.ensure_running(base_name=None, start_date="2016-01-04", end_date="2026-12-31")
    assert out["created"] is True and out["id"] == 77
    assert calls and calls[0]["spawn"] is False, "定时补位不自己起 worker，交给巡检线程"


def test_ensure_running_is_noop_when_running(monkeypatch):
    calls = _patch_running(monkeypatch, running={"id": 12})
    out = explore.ensure_running(start_date="2016-01-04", end_date="2026-12-31")
    assert out == {"id": 12, "created": False, "hold": None, "status": "running"}
    assert calls == []


def test_ensure_running_yields_to_hold(monkeypatch):
    calls = _patch_running(monkeypatch, running=None, hold=True)
    monkeypatch.setattr(explore, "_read_hold", lambda: {"reason": "股票推荐运行中"})
    out = explore.ensure_running(start_date="2016-01-04", end_date="2026-12-31")
    assert out["created"] is False and out["status"] == "hold"
    assert out["hold"]["reason"] == "股票推荐运行中"
    assert calls == [], "占位在的时候不许建会话"


def test_explore_autostart_job_runs_every_30_minutes(monkeypatch):
    from types import SimpleNamespace

    class _Sched:
        def __init__(self):
            self.jobs: dict[str, dict] = {}

        def add_job(self, func, trigger, **kwargs):
            self.jobs[kwargs["id"]] = {"func": func, "trigger": trigger, **kwargs}

        def remove_job(self, job_id):
            self.jobs.pop(job_id, None)

        def get_job(self, job_id):
            raw = self.jobs.get(job_id)
            if raw is None:
                return None
            return SimpleNamespace(id=job_id, name=raw.get("name"), next_run_time=None)

    sched = _Sched()
    explore_jobs.register_jobs(sched)
    job = sched.jobs[explore_jobs.JOB_ID]
    assert job["trigger"] == "interval" and job["minutes"] == 30
    assert explore_jobs.list_jobs(sched)[0]["id"] == explore_jobs.JOB_ID


def test_explore_autostart_run_ensure_passes_analysis_floor(monkeypatch):
    captured: list[dict] = []
    monkeypatch.setattr(explore, "ensure_running",
                        lambda **kwargs: captured.append(kwargs) or {"created": True, "id": 5})
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    from src.modules.market.fork_screen import floor, repository

    monkeypatch.setattr(repository, "latest_trade_date", lambda: _dt.date(2026, 12, 31))
    explore_jobs.run_ensure()
    assert captured == [{
        "base_name": None,
        "start_date": floor.ANALYSIS_FLOOR_ISO,
        "end_date": "2026-12-31",
        "tier": None,
    }]


# ------------------------------------------------------------------ 失败条件目录

def _sqlite_store(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "fork.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("STOCK_DB_ENGINE", "sqlite")
    monkeypatch.setenv("PRESET_DB_SQLITE", str(path))
    monkeypatch.setattr(
        avoid_store, "db_config",
        lambda: {"host": "h", "port": 3306, "user": "u", "password": "p", "database": "panwatch"},
    )
    st = avoid_store.AvoidStore()
    st.ensure_schema()
    return st, path


def _row(key, prob):
    return {"key": key, "label": key, "description": "", "request": {"rule": {}},
            "prob": prob, "expectancy": -1.0, "score": -10.0, "signals": 500}


def test_search_conditions_survive_daily_replace_and_cap(tmp_path, monkeypatch):
    import sqlite3

    st, path = _sqlite_store(tmp_path, monkeypatch)
    st.replace_conditions([_row("catalog_a", 30.0)])
    st.upsert_condition(_row("search:one", 25.0))
    st.upsert_condition(_row("search:one", 24.0))   # 同键更新，不新增行
    assert [c["key"] for c in st.list_conditions()] == ["search:one", "catalog_a"]
    assert st.list_conditions()[0]["prob"] == 24.0

    # 每日整表替换只换固定候选，搜索产出的行必须还在
    st.replace_conditions([_row("catalog_b", 28.0)])
    keys = [c["key"] for c in st.list_conditions()]
    assert keys == ["search:one", "catalog_b"], "search: 行不能被每日替换抹掉"

    # 上限：只留失败概率最高（胜率最低）的 limit 条
    for index in range(5):
        st.upsert_condition(_row(f"search:x{index}", 20.0 + index))
    removed = st.trim_search_conditions(limit=3)
    assert removed == 3
    con = sqlite3.connect(path)
    kept = [r[0] for r in con.execute(
        "SELECT cond_id FROM stock_avoid_condition WHERE cond_id LIKE 'search:%' ORDER BY prob")]
    catalog = con.execute(
        "SELECT count(*) FROM stock_avoid_condition WHERE cond_id NOT LIKE 'search:%'").fetchone()[0]
    con.close()
    assert kept == ["search:x0", "search:x1", "search:x2"]
    assert catalog == 1, "trim 只动 search: 行"
