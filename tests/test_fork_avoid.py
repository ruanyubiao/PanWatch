"""回避股票：失败条件目录的合法性、并集聚合、按失败概率排序、落库与路由前缀。"""

from __future__ import annotations

import datetime as _dt

import pytest

from src.modules.market.fork_avoid import conditions as catalog
from src.modules.market.fork_avoid import service, store


# ------------------------------------------------------------------ 条件目录

def test_candidate_rules_are_all_valid_screen_requests():
    """候选失败条件必须能通过条件库自己的校验（否则每天跑会整条跳过）。"""
    from src.modules.market.fork_screen.evaluator import validate_rule
    from src.modules.market.fork_screen.models import ScreenRequest

    items = catalog.candidate_requests()
    assert len(items) >= 8
    keys = [item["key"] for item in items]
    assert len(keys) == len(set(keys)), "key 是表主键，不能重复"
    for item in items:
        request = ScreenRequest.model_validate(item["request"])
        assert request.markets == list(catalog.MARKETS)
        assert request.include_st is True
        assert "bj" not in request.markets, "北交所一律排除"
        assert validate_rule(request) == [], f"{item['label']} 校验不过"


def test_candidates_are_shared_pool_for_scoring():
    """打分要共用一次序列构建，所以所有候选的 markets / include_st 必须一致。"""
    items = catalog.candidate_requests()
    pools = {(tuple(item["request"]["markets"]), item["request"]["include_st"]) for item in items}
    assert len(pools) == 1


# ---------------------------------------------------------------- 并集聚合

class _FakeScreen:
    def __init__(self, bodies):
        self._bodies = bodies
        self.seen: list[str] = []

    def run_screen(self, request, asof=None):
        title = request.title
        self.seen.append(str(asof))
        body = self._bodies.get(title)
        if isinstance(body, Exception):
            raise body
        return body


class _Req:
    def __init__(self, request):
        self.title = request.get("title") or request["rule"].get("title") or ""

    @staticmethod
    def model_validate(value):
        return _Req(value)


def _cond(key, title, prob, score, signals):
    return {
        "key": key,
        "label": title,
        "request": {"title": title, "rule": {}, "markets": ["sh"], "include_st": True, "trading_days": 30},
        "prob": prob,
        "score": score,
        "signals": signals,
    }


def test_collect_hits_takes_union_and_averages_hit_conditions(monkeypatch):
    from src.modules.market.fork_screen import service as screen_service

    bodies = {
        "A": {"items": [{"c": "600519", "n": "贵州茅台"}, {"c": "000001", "n": "平安银行"}]},
        "B": {"items": [{"c": "600519", "n": "贵州茅台"}]},
    }
    fake = _FakeScreen(bodies)
    monkeypatch.setattr(screen_service, "run_screen", fake.run_screen)
    monkeypatch.setattr(service, "ScreenRequest", _Req)

    conds = [_cond("a", "A", 30.0, -20.0, 1000), _cond("b", "B", 40.0, -40.0, 500)]
    hits, per_condition = service.collect_hits(_dt.date(2026, 12, 31), conds)

    assert set(hits) == {"600519", "000001"}
    slot = hits["600519"]
    assert slot["conditions"] == ["A", "B"], "命中两条要按顺序记下、且不重复"
    assert slot["probs"] == [30.0, 40.0]
    assert slot["scores"] == [-20.0, -40.0]
    assert slot["signals"] == [1000, 500]
    assert per_condition == [
        {"key": "a", "label": "A", "hits": 2},
        {"key": "b", "label": "B", "hits": 1},
    ]
    assert fake.seen == ["2026-12-31", "2026-12-31"], "每条条件都要用当天 asof（不能用最新一天）"


def test_collect_hits_skips_failing_condition_but_keeps_others(monkeypatch):
    from src.modules.market.fork_screen import service as screen_service

    bodies = {"A": {"items": [{"c": "600519", "n": "贵州茅台"}]}, "B": RuntimeError("boom")}
    fake = _FakeScreen(bodies)
    monkeypatch.setattr(screen_service, "run_screen", fake.run_screen)
    monkeypatch.setattr(service, "ScreenRequest", _Req)

    conds = [_cond("a", "A", 30.0, -20.0, 1000), _cond("b", "B", 35.0, -10.0, 800)]
    hits, per_condition = service.collect_hits(_dt.date(2026, 12, 31), conds)

    assert set(hits) == {"600519"}
    assert per_condition[1]["hits"] == 0
    assert per_condition[1].get("error")


def test_collect_hits_skips_invalid_request(monkeypatch):
    from src.modules.market.fork_screen import service as screen_service

    fake = _FakeScreen({})
    monkeypatch.setattr(screen_service, "run_screen", fake.run_screen)

    class _Bad:
        @staticmethod
        def model_validate(value):
            raise ValueError("bad")

    monkeypatch.setattr(service, "ScreenRequest", _Bad)
    hits, per_condition = service.collect_hits(
        _dt.date(2026, 12, 31), [_cond("bad", "坏条件", 30.0, -20.0, 100)]
    )
    assert hits == {}
    assert per_condition[0]["hits"] == 0
    assert fake.seen == []


# ---------------------------------------------------------------- 排序规则

def test_run_sorts_lowest_win_rate_first(monkeypatch):
    """最该躲的排最前：平均胜率最低 → 平均分数最低 → 代码。"""
    from src.modules.market.fork_pick import service as pick_service

    class _Store:
        def __init__(self):
            self.day_items: list[dict] = []
            self.finished = None

        def ensure_schema(self):
            pass

        def list_conditions(self):
            return [
                _cond("a", "A", 30.0, -20.0, 1000),
                _cond("b", "B", 20.0, -35.0, 800),
            ]

        def start_run(self, day):
            return 1

        def finish_run(self, run_id, status, **kwargs):
            self.finished = (run_id, status, kwargs)

        def replace_day(self, day, items):
            self.day_items = list(items)
            return len(items)

    store_obj = _Store()
    monkeypatch.setattr(service.store, "AvoidStore", lambda *a, **k: store_obj)
    monkeypatch.setattr(
        service, "collect_hits", lambda day, conds, progress=None: (
            {
                "000002": {"symbol": "000002", "name": "万科A", "conditions": ["A"], "probs": [30.0], "scores": [-20.0], "signals": [1000]},
                "600519": {"symbol": "600519", "name": "贵州茅台", "conditions": ["B"], "probs": [25.0], "scores": [-35.0], "signals": [800]},
                "000001": {"symbol": "000001", "name": "平安银行", "conditions": ["B"], "probs": [25.0], "scores": [-30.0], "signals": [900]},
            },
            [
                {"key": "a", "label": "A", "hits": 1},
                {"key": "b", "label": "B", "hits": 2},
            ],
        ),
    )
    monkeypatch.setattr(service, "predict_ranks", lambda day: {"600519": {"pred_rank": 4800, "pred_percentile": 4.0}})
    monkeypatch.setattr(pick_service, "entry_stop_map", lambda day: {"600519": (1500.0, 1400.0, 1600.0)})

    summary = service.run(_dt.date(2026, 12, 31))

    assert summary["avoid_date"] == "2026-12-31"
    assert summary["conditions"] == 2
    assert summary["picked"] == 3
    order = [item["symbol"] for item in store_obj.day_items]
    assert order == ["600519", "000001", "000002"], "胜率低在前；同胜率看分数（越负越前）；最后按代码"
    top = store_obj.day_items[0]
    assert top["fail_prob"] == 25.0 and top["fail_score"] == -35.0
    moutai = next(item for item in store_obj.day_items if item["symbol"] == "600519")
    assert moutai["pred_rank"] == 4800 and moutai["entry_price"] == 1500.0
    assert store_obj.finished[1] == store.RUN_DONE


def test_run_raises_when_condition_catalog_is_empty(monkeypatch):
    class _Store:
        def ensure_schema(self):
            pass

        def list_conditions(self):
            return []

    monkeypatch.setattr(service.store, "AvoidStore", lambda *a, **k: _Store())
    with pytest.raises(service.AvoidError):
        service.run(_dt.date(2026, 12, 31))


def test_predict_ranks_takes_latest_date_not_after_day(monkeypatch):
    class _FakePredict:
        def __init__(self):
            self.calls: list[str] = []

        def available_dates(self, limit: int = 240):
            return {"available": True, "dates": [{"trade_date": "2026-12-31"}, {"trade_date": "2026-12-30"}]}

        def load_scores(self, trade_date=None):
            self.calls.append(str(trade_date))
            return {"scores": {"600519": {"rank_no": 3, "pct": 99.9}}}

    fake = _FakePredict()
    monkeypatch.setattr(service, "predict_data", fake)
    out = service.predict_ranks(_dt.date(2026, 12, 30))
    assert fake.calls == ["2026-12-30"], "不能用 day 之后的预测（未来数据）"
    assert out["600519"]["pred_rank"] == 3


# ---------------------------------------------------------------- 条件列表弹窗

def test_conditions_view_reports_fail_rate_and_hits(monkeypatch):
    class _Store:
        def ensure_schema(self):
            pass

        def list_conditions(self):
            return [
                {
                    "key": "k1", "label": "均线空头排列", "description": "说明",
                    "prob": 32.5, "expectancy": -1.2, "score": -12.0, "signals": 4000,
                    "computed_at": "2026-12-31T19:00:00", "request": {},
                }
            ]

        def latest_date(self):
            return _dt.date(2026, 12, 31)

        def day_items(self, day):
            return [
                {"symbol": "600519", "conditions": ["均线空头排列", "创 20 日新低"]},
                {"symbol": "000001", "conditions": ["均线空头排列"]},
            ]

    monkeypatch.setattr(service.store, "AvoidStore", lambda *a, **k: _Store())
    body = service.conditions_view()
    assert body["avoid_date"] == "2026-12-31"
    item = body["items"][0]
    assert item["fail_rate"] == 67.5, "失败概率 = 100 − 胜率"
    assert item["hits"] == 2


# ---------------------------------------------------------------- 落库

def test_replace_day_and_conditions_persist_in_sqlite(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "fork.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("STOCK_DB_ENGINE", "sqlite")
    monkeypatch.setenv("PRESET_DB_SQLITE", str(path))
    monkeypatch.setattr(
        store, "db_config",
        lambda: {"host": "h", "port": 3306, "user": "u", "password": "p", "database": "panwatch"},
    )
    st = store.AvoidStore()
    st.ensure_schema()
    n = st.replace_day(_dt.date(2026, 12, 31), [{
        "symbol": "600519", "name": "贵州茅台", "conditions": ["均线空头排列"], "cond_count": 1,
        "fail_score": -12.5, "fail_prob": 32.5, "fail_samples": 4000,
        "pred_rank": 4800, "pred_percentile": 4.2,
        "entry_price": 1500.0, "stop_price": 1400.0, "resist_price": 1600.0,
    }])
    assert n == 1
    con = sqlite3.connect(path)
    assert con.execute("SELECT count(*) FROM stock_avoid_daily WHERE avoid_date='2026-12-31'").fetchone()[0] == 1
    con.close()
    items = st.day_items(_dt.date(2026, 12, 31))
    assert items[0]["conditions"] == ["均线空头排列"]
    assert items[0]["fail_prob"] == 32.5

    written = st.replace_conditions([{
        "key": "k1", "label": "均线空头排列", "description": "说明",
        "request": {"rule": {}}, "prob": 32.5, "expectancy": -1.2, "score": -12.0, "signals": 4000,
    }])
    assert written == 1
    conds = st.list_conditions()
    assert conds[0]["key"] == "k1" and conds[0]["prob"] == 32.5


# ---------------------------------------------------------------- 路由前缀

def test_routes_do_not_repeat_the_stocks_prefix():
    import inspect

    from src.modules.market.api import fork_avoid

    source = inspect.getsource(fork_avoid)
    for path in ('"/avoid/dates"', '"/avoid/day"', '"/avoid/conditions"', '"/avoid/run"'):
        assert path in source, f"路由应该是 {path}（不带 /stocks 前缀）"
    assert '"/stocks/avoid/' not in source, "不要在 router 里重复 /stocks 前缀"


# ---------------------------------------------------------------- 每日链顺序

def test_daily_chain_runs_pick_then_pullback_then_score_then_avoid():
    from pathlib import Path

    source = Path("scripts/pick_daily_chain.py").read_text(encoding="utf-8")
    # 只认 _run(...) 调用点，别被文件头注释里提到的脚本名带偏
    i_pick = source.index('_run("pick_worker.py"')
    i_pullback = source.index('_run("pullback_worker.py"')
    i_score = source.index('_run("score_avoid_conditions.py"')
    i_avoid = source.index('_run("avoid_worker.py"')
    assert i_pick < i_pullback < i_score < i_avoid, "顺序：推荐 → 回踩买点 → 失败条件打分 → 回避股票"
    assert '"--write"' in source, "失败条件打分必须带 --write 才会重写 stock_avoid_condition"
    assert "rc_pick == 0 and rc_pb == 0 and rc_score == 0 and rc_avoid == 0" in source, "四者都成功才返回 0"


def test_score_script_accepts_chain_args_and_refuses_empty_write():
    from pathlib import Path

    source = Path("scripts/score_avoid_conditions.py").read_text(encoding="utf-8")
    assert '"--window"' in source, "链脚本统一传 --window，打分脚本得收下（哪怕不用）"
    assert '"--allow-empty"' in source and "if not passing and not args.allow_empty" in source, (
        "过门槛 0 条时必须拒绝整表替换，否则目录被清空、当天回避清单直接报错"
    )
