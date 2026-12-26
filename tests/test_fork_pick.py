"""股票推荐：组合口径与存储解码（不碰真实 MySQL / 行情库）。

覆盖的四件事
------------
1. 模型预测只取分位 ≥ 90（有效区）—— 名单过滤不能靠页面。
2. 条件选股的结果按股票聚合，同一只票命中多条只记一次、条件名去重。
3. 单条条件失败不中断整轮（否则一条坏规则会让当天清单空掉）。
4. 排序：有分的在前，分高的在前；没分的按预测名次兜底。
"""

from __future__ import annotations

import datetime as _dt

import pytest

from src.modules.market.fork_pick import service, store


# ---------------------------------------------------------------- predict_top

class _FakePredict:
    def __init__(self, dates, scores):
        self._dates = dates
        self._scores = scores
        self.calls: list[str] = []

    def available_dates(self, limit: int = 60):
        return {"available": True, "dates": [{"trade_date": d} for d in self._dates], "latest": self._dates[0] if self._dates else None}

    def load_scores(self, trade_date=None):
        self.calls.append(str(trade_date))
        return {"available": True, "trade_date": trade_date, "scores": self._scores.get(str(trade_date), {})}


def test_predict_top_keeps_only_percentile_90_and_above(monkeypatch):
    fake = _FakePredict(
        ["2026-12-04", "2026-12-03"],
        {
            "2026-12-04": {
                "600519": {"rank_no": 5, "pct": 99.9},
                "000001": {"rank_no": 501, "pct": 90.0},
                "000002": {"rank_no": 502, "pct": 89.99},
                "000003": {"rank_no": 4000, "pct": 20.0},
                "000004": {"rank_no": 10, "pct": None},
            }
        },
    )
    monkeypatch.setattr(service, "predict_data", fake)

    out = service.predict_top(_dt.date(2026, 12, 5))

    assert set(out) == {"600519", "000001"}, "89.99 与 pct=None 都不该进有效区"
    assert out["600519"]["pred_rank"] == 5
    assert out["000001"]["pred_rank"] == 501
    assert fake.calls == ["2026-12-04"], "要用 ≤ pick_date 的最近一个预测日"


def test_predict_top_uses_earlier_date_when_latest_is_after_pick_date(monkeypatch):
    fake = _FakePredict(
        ["2026-12-05", "2026-12-04"],
        {"2026-12-04": {"600519": {"rank_no": 1, "pct": 100.0}}},
    )
    monkeypatch.setattr(service, "predict_data", fake)

    out = service.predict_top(_dt.date(2026, 12, 4))

    assert fake.calls == ["2026-12-04"], "不能用 pick_date 之后的预测（那是未来数据）"
    assert "600519" in out


def test_predict_top_returns_empty_when_no_earlier_date(monkeypatch):
    fake = _FakePredict(["2026-12-05"], {})
    monkeypatch.setattr(service, "predict_data", fake)
    assert service.predict_top(_dt.date(2026, 12, 1)) == {}
    assert fake.calls == []


# ---------------------------------------------------------- collect_candidates

class _FakeScreen:
    def __init__(self, bodies):
        self._bodies = bodies
        self.seen: list[str] = []

    def run_screen(self, request, asof=None):
        self.seen.append(request.title)
        body = self._bodies.get(request.title)
        if isinstance(body, Exception):
            raise body
        return body or {"items": []}


class _Req:
    def __init__(self, title: str):
        self.title = title


def test_collect_candidates_merges_by_symbol_and_dedupes(monkeypatch):
    fake = _FakeScreen(
        {
            "a": {"items": [{"c": "600519", "n": "贵州茅台"}, {"c": "000001", "n": "平安银行"}]},
            "b": {"items": [{"c": "600519", "n": "贵州茅台"}]},
        }
    )
    monkeypatch.setattr(
        "src.modules.market.fork_screen.service.run_screen", fake.run_screen
    )
    monkeypatch.setattr(
        service.ScreenRequest, "model_validate", staticmethod(lambda raw: _Req(raw["title"]))
    )

    hits = service.collect_candidates(
        _dt.date(2026, 12, 4),
        [{"name": "a", "request": {"title": "a"}}, {"name": "b", "request": {"title": "b"}}],
    )

    assert set(hits) == {"600519", "000001"}
    assert hits["600519"]["conditions"] == ["a", "b"], "命中多条要都记下，且不重复"
    assert hits["600519"]["name"] == "贵州茅台"


def test_collect_candidates_skips_failing_preset_but_keeps_others(monkeypatch):
    fake = _FakeScreen({"bad": RuntimeError("boom"), "good": {"items": [{"c": "600519"}]}})
    monkeypatch.setattr(
        "src.modules.market.fork_screen.service.run_screen", fake.run_screen
    )
    monkeypatch.setattr(
        service.ScreenRequest, "model_validate", staticmethod(lambda raw: _Req(raw["title"]))
    )

    hits = service.collect_candidates(
        _dt.date(2026, 12, 4),
        [{"name": "bad", "request": {"title": "bad"}}, {"name": "good", "request": {"title": "good"}}],
    )

    assert set(hits) == {"600519"}, "一条条件失败不该让整轮空掉"


def test_collect_candidates_skips_invalid_request(monkeypatch):
    monkeypatch.setattr(
        service.ScreenRequest,
        "model_validate",
        staticmethod(lambda raw: (_ for _ in ()).throw(ValueError("bad shape"))),
    )
    hits = service.collect_candidates(
        _dt.date(2026, 12, 4), [{"name": "x", "request": {"rule": {}}}]
    )
    assert hits == {}


# ---------------------------------------------------------------- 门槛与排序

def test_eligible_presets_requires_keepable_and_request(monkeypatch):
    rows = [
        {"name": "ok", "request": {"rule": {}}, "prob": 61.0, "signals": 400, "expectancy": 0.5},
        {"name": "low_prob", "request": {"rule": {}}, "prob": 55.0, "signals": 400, "expectancy": 0.5},
        {"name": "few", "request": {"rule": {}}, "prob": 70.0, "signals": 100, "expectancy": 0.5},
        {"name": "neg", "request": {"rule": {}}, "prob": 70.0, "signals": 400, "expectancy": -0.1},
        {"name": "unscored", "request": {"rule": {}}, "prob": None, "signals": None, "expectancy": None},
        {"name": "no_request", "request": None, "prob": 70.0, "signals": 400, "expectancy": 0.5},
    ]
    monkeypatch.setattr(service.preset_api, "list_all", lambda: rows)
    monkeypatch.setattr(service.preset_api, "keepable", _keepable)

    names = [row["name"] for row in service.eligible_presets()]
    assert names == ["ok"]


def _keepable(record):
    prob, signals, expect = record.get("prob"), record.get("signals"), record.get("expectancy")
    if prob is None or signals is None or expect is None:
        return False
    return float(prob) >= 60 and int(signals) >= 300 and float(expect) > 0


def test_resolve_pick_date_prefers_explicit():
    day = _dt.date(2026, 12, 4)
    assert service.resolve_pick_date(day) is day


# ------------------------------------------------------------------ 存储解码

def test_decode_turns_json_columns_and_decimals():
    row = {
        "symbol": "600519",
        "conditions": '["a","b"]',
        "analog_rule": '{"trading_days": 30}',
        "pred_percentile": "99.90",
        "analog_score": "-26.2",
        "analog_prob": "33.3",
        "created_at": _dt.datetime(2026, 12, 5, 20, 30, 5),
    }

    out = store._decode(row)

    assert out["conditions"] == ["a", "b"]
    assert out["analog_rule"] == {"trading_days": 30}
    assert out["pred_percentile"] == pytest.approx(99.9)
    assert out["analog_score"] == pytest.approx(-26.2)
    assert out["created_at"] == "2026-12-05T20:30:05"


def test_decode_keeps_broken_json_as_none():
    out = store._decode({"symbol": "x", "conditions": "not json", "analog_rule": None})
    assert out["conditions"] is None
    assert out["analog_rule"] is None


# ---------------------------------------------------------------- 路由前缀

def test_routes_do_not_repeat_the_stocks_prefix():
    """``include_router`` 已经加了 ``/api/stocks``，router 里再写一遍就成了
    ``/api/stocks/stocks/pick/...`` —— 2026-12-05 上线后实测到，页面拿到的是
    SPA 回退的 index.html（HTTP 200 但不是 JSON），和 2026-12-01 条件探索那次
    是同一类事故。所以这里把路径钉死。
    """
    import inspect

    from src.modules.market.api import fork_pick

    source = inspect.getsource(fork_pick)
    for path in ('"/pick/dates"', '"/pick/day"', '"/pick/run"'):
        assert path in source, f"路由应该是 {path}（不带 /stocks 前缀）"
    assert '"/stocks/pick/' not in source, "不要在 router 里重复 /stocks 前缀"


# ------------------------------------------------- 分数/胜率的单位与取数入口

def test_score_one_converts_win_rate_to_percent(monkeypatch):
    """胜率必须写成百分数。

    regression 2026-12-06：scoring 的 win_rate 是小数（0.5426），直接塞进
    DECIMAL(6,1) 的 analog_prob 会变成 0.5，页面上显示「0.5%」。
    """
    from src.modules.market.fork_analog import service as analog_service
    from src.modules.market.fork_screen import scoring

    class _Gen:
        request = {"conditions": []}

    class _Req:
        @staticmethod
        def model_validate(value):
            return object()

    monkeypatch.setattr(analog_service, "load_target_series", lambda s: (object(), "2026-12-04", "天微电子"))
    monkeypatch.setattr(service.features, "build_request", lambda series, window: _Gen())
    monkeypatch.setattr(service, "ScreenRequest", _Req)
    monkeypatch.setattr(scoring, "score_request", lambda *a, **k: {"score": 32.2, "win_rate": 0.563, "signals": 8314})

    out = service._score_one("688511", dataset=None, days=[], window=30)

    assert out["analog_score"] == 32.2
    assert out["analog_prob"] == 56.3          # 百分数，不是 0.563
    assert out["analog_samples"] == 8314


def test_replace_day_persists_in_sqlite(tmp_path, monkeypatch):
    """replace_day 必须真的落库（2026-12-15 的 begin/commit 回归）。

    兼容层 commit() 原来是 no-op、事务要等 close() 被回滚 —— 12-14 那轮 81 条推荐
    一条没写进库，函数却返回 81、运行记录还是 done，页面上是空列表。
    """
    import sqlite3

    path = tmp_path / "fork.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("STOCK_DB_ENGINE", "sqlite")
    monkeypatch.setenv("PRESET_DB_SQLITE", str(path))
    monkeypatch.setattr(
        store, "db_config",
        lambda: {"host": "h", "port": 3306, "user": "u", "password": "p", "database": "panwatch"},
    )
    st = store.PickStore()
    st.ensure_schema()
    n = st.replace_day(_dt.date(2026, 12, 14), [{
        "symbol": "600519", "name": "贵州茅台", "conditions": ["c1"], "cond_count": 1,
        "pred_rank": 1, "pred_percentile": 99.0, "analog_score": 12.3,
        "analog_prob": 55.5, "analog_samples": 100, "analog_rule": {"conditions": []},
    }])
    assert n == 1
    assert sqlite3.connect(path).execute(
        "SELECT count(*) FROM stock_pick_daily WHERE pick_date='2026-12-14'"
    ).fetchone()[0] == 1
    # 同一天重跑是整体替换（幂等），不是累加
    st.replace_day(_dt.date(2026, 12, 14), [{
        "symbol": "600519", "name": "贵州茅台", "conditions": ["c1"], "cond_count": 1,
        "pred_rank": 1, "pred_percentile": 99.0, "analog_score": 12.3,
        "analog_prob": 55.5, "analog_samples": 100, "analog_rule": None,
    }])
    assert sqlite3.connect(path).execute(
        "SELECT count(*) FROM stock_pick_daily WHERE pick_date='2026-12-14'"
    ).fetchone()[0] == 1


def test_score_many_batches_and_converts_units(monkeypatch):
    """批量打分走 score_batch（共用序列），且胜率仍是百分数。"""
    from src.modules.market.fork_analog import service as analog_service
    from src.modules.market.fork_screen import scoring

    class _Gen:
        request = {"conditions": []}

    class _Req:
        @staticmethod
        def model_validate(value):
            return object()

    seen = {}
    monkeypatch.setattr(analog_service, "load_target_series", lambda s: (object(), "m", "n"))
    monkeypatch.setattr(service.features, "build_request", lambda series, window: _Gen())
    monkeypatch.setattr(service, "ScreenRequest", _Req)

    def _batch(reqs, dataset, days):
        seen["n"] = len(reqs)
        return [
            {"score": 12.3, "win_rate": 0.555, "signals": 100},
            {"score": 7.0, "win_rate": 0.40, "signals": 50},
        ]

    monkeypatch.setattr(scoring, "score_batch", _batch)
    out = service._score_many(["600519", "000001"], dataset=None, days=[], window=30)
    assert seen["n"] == 2, "两条条件一次批量提交，而不是各跑一遍"
    assert out["600519"]["analog_prob"] == 55.5
    assert out["000001"]["analog_score"] == 7.0


def test_score_many_falls_back_to_single(monkeypatch):
    """批量失败要退回逐条，不能丢整轮。"""
    from src.modules.market.fork_analog import service as analog_service
    from src.modules.market.fork_screen import scoring

    class _Gen:
        request = {"conditions": []}

    class _Req:
        @staticmethod
        def model_validate(value):
            return object()

    monkeypatch.setattr(analog_service, "load_target_series", lambda s: (object(), "m", "n"))
    monkeypatch.setattr(service.features, "build_request", lambda series, window: _Gen())
    monkeypatch.setattr(service, "ScreenRequest", _Req)
    monkeypatch.setattr(scoring, "score_batch", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(scoring, "score_request", lambda *a, **k: {"score": 3.0, "win_rate": 0.5, "signals": 10})

    out = service._score_many(["600519"], dataset=None, days=[], window=30)
    assert out["600519"]["analog_score"] == 3.0


def test_score_many_passes_asof_to_target_series(monkeypatch):
    """补跑历史日期时形态必须截至当天（不传 asof 会用最新一天的形态 → 未来数据泄漏）。"""
    from src.modules.market.fork_analog import service as analog_service
    from src.modules.market.fork_screen import scoring

    class _Gen:
        request = {"conditions": []}

    class _Req:
        @staticmethod
        def model_validate(value):
            return object()

    calls = []
    monkeypatch.setattr(
        analog_service,
        "load_target_series",
        lambda s, *a: (calls.append((s, a)) or (object(), "m", "n")),
    )
    monkeypatch.setattr(service.features, "build_request", lambda series, window: _Gen())
    monkeypatch.setattr(service, "ScreenRequest", _Req)
    monkeypatch.setattr(
        scoring, "score_batch",
        lambda reqs, dataset, days: [{"score": 1.0, "win_rate": 0.5, "signals": 1}],
    )
    out = service._score_many(
        ["600519"], dataset=None, days=[], window=30, asof=_dt.date(2026, 11, 3)
    )
    assert calls == [("600519", (_dt.date(2026, 11, 3),))]
    assert out["600519"]["analog_score"] == 1.0


def test_bare_symbol_strips_exchange_prefix():
    """推荐清单 symbol 是裸代码、行情库是带前缀的 —— 价位映射要按裸代码对得上。

    2026-12-17 前一直没对：entry/stop/resist 三列永远查不到（页面全「—」）。
    """
    assert service._bare("sz000926") == "000926"
    assert service._bare("sh600519") == "600519"
    assert service._bare("bj920000") == "920000"
    assert service._bare("000926") == "000926"
