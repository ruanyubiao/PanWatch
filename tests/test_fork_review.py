"""fork: 大盘复盘 —— 涨停判定、情绪分、数字校验、落库与接口契约。

这些测试钉住五件线上真会出错的事：

1. **涨停不能用 ``change_pct >= 9.8`` 近似**：ST 主板 5%、创业板 20%，近似会把
   「涨 9.9% 但没封板」当成涨停，宽度和梯队全跟着错；
2. **情绪分必须可复算**：同一个结构化输入必须给同一个分，不能有随机或时间依赖；
3. **正文里编的数字必须被抓住**：数字对不上的段落整段丢弃，不许留一段看着像真的话；
4. **历史日期不能拿今天的板块冒充**：``load_sectors`` 对非当天直接返回不可用；
5. **重跑新增一份不覆盖**，列表每天只显示最新一条。
"""

from __future__ import annotations

import datetime as dt

import pytest

from src.modules.market.api import fork_review as review_api
from src.modules.market.fork_review import data as review_data
from src.modules.market.fork_review import narrative as narrative_mod
from src.modules.market.fork_review import service, store


@pytest.fixture(autouse=True)
def _clean_store():
    store.init()
    with store._connect() as conn:
        conn.execute("DELETE FROM market_reviews")
    yield


# ---------------------------------------------------------------- 指数结构


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, *args, **kwargs):
        return None

    def fetchall(self):
        return self._rows


class _FakeConn:
    def __init__(self, rows):
        self._rows = rows

    def cursor(self):
        return _FakeCursor(self._rows)


def test_indices_carry_open_amplitude_and_amount_in_yi():
    """「二、指数结构」要开盘/振幅/成交额(亿)。

    成交额单位是坑：``index_daily.amount`` 存的是**元**（实测 sh000001
    2026-11-27 = 9.297772e11），除以 1e8 才是 DSA 那种「9298 亿」；
    振幅按（最高-最低）/昨收算，两者都由后端算好，前端不再自己推。
    """
    rows = [
        {
            "index_code": "sh000001",
            "name_cn": "上证指数",
            "open": 3482.38,
            "close": 3606.49,
            "pre_close": 3476.88,
            "change_pct": 3.7278,
            "high": 3610.72,
            "low": 3467.41,
            "amount": 929777242100.0,
        }
    ]
    out = review_data._indices(_FakeConn(rows), dt.date(2026, 11, 27))
    assert out[0]["open"] == 3482.38
    assert out[0]["amplitude"] == 4.12
    assert out[0]["amount_yi"] == 9297.77


def test_index_amplitude_is_null_without_pre_close():
    rows = [
        {
            "index_code": "sh000001",
            "name_cn": "上证指数",
            "open": None,
            "close": 3606.49,
            "pre_close": None,
            "change_pct": 3.7278,
            "high": 3610.72,
            "low": 3467.41,
            "amount": 0,
        }
    ]
    out = review_data._indices(_FakeConn(rows), dt.date(2026, 11, 27))
    assert out[0]["amplitude"] is None
    assert out[0]["amount_yi"] is None


# ---------------------------------------------------------------- 涨停判定


@pytest.mark.parametrize(
    "pre_close,pct,expected",
    [
        (10.00, 0.10, 11.00),
        (9.99, 0.10, 10.99),   # 10.989 → 四舍五入到分
        (3.33, 0.10, 3.66),    # 3.663 → 3.66
        (10.00, 0.05, 10.50),  # ST 主板
        (10.00, 0.20, 12.00),  # 创业板/科创板
    ],
)
def test_limit_price_rounds_half_up_to_cent(pre_close, pct, expected):
    assert review_data.limit_price(pre_close, pct) == pytest.approx(expected)


def test_limit_pct_by_board_and_st():
    assert review_data.limit_pct("600877", is_st=False) == 0.10
    assert review_data.limit_pct("002196", is_st=False) == 0.10
    assert review_data.limit_pct("300750", is_st=False) == 0.20
    assert review_data.limit_pct("688111", is_st=False) == 0.20
    assert review_data.limit_pct("600877", is_st=True) == 0.05
    # 创业板的 ST 仍是 20%
    assert review_data.limit_pct("300750", is_st=True) == 0.20


def test_board_state_variants():
    up = {"code": "600877", "pre_close": 10.0, "close": 11.0, "high": 11.0}
    assert review_data.board_state(up, is_st=False) == "up"

    broken = {"code": "600877", "pre_close": 10.0, "close": 10.62, "high": 11.0}
    assert review_data.board_state(broken, is_st=False) == "broken"

    down = {"code": "600877", "pre_close": 10.0, "close": 9.0, "high": 10.1}
    assert review_data.board_state(down, is_st=False) == "down"

    normal = {"code": "600877", "pre_close": 10.0, "close": 10.5, "high": 10.6}
    assert review_data.board_state(normal, is_st=False) == ""


def test_nine_point_nine_is_not_limit_up():
    """没有封板就不能算涨停 —— 近似法会在这里出错。"""
    row = {"code": "600877", "pre_close": 10.0, "close": 10.99, "high": 10.99}
    assert review_data.board_state(row, is_st=False) == ""


# ---------------------------------------------------------------- 情绪分


def _indices(*changes):
    return [{"name": f"idx{i}", "change_pct": c} for i, c in enumerate(changes)]


def test_sentiment_all_up_and_indices_up():
    result = review_data.sentiment_score(
        _indices(2.0, 3.0),
        {"up": 4000, "down": 800, "limit_up": 50, "limit_down": 2},
    )
    assert result["score"] >= 85
    assert result["label"] in ("贪婪", "极度贪婪")
    assert result["parts"]["breadth"] == pytest.approx(83.3, abs=0.1)


def test_sentiment_all_down():
    result = review_data.sentiment_score(
        _indices(-3.0, -4.0),
        {"up": 100, "down": 4800, "limit_up": 2, "limit_down": 40},
    )
    assert result["score"] <= 15
    assert result["label"] == "极度恐惧"


def test_sentiment_is_deterministic_and_bounded():
    args = (_indices(1.0, -0.5), {"up": 2500, "down": 2400, "limit_up": 30, "limit_down": 8})
    first = review_data.sentiment_score(*args)
    second = review_data.sentiment_score(*args)
    assert first == second
    assert 0 <= first["score"] <= 100


def test_sentiment_label_bands():
    assert review_data.sentiment_label(10) == "极度恐惧"
    assert review_data.sentiment_label(30) == "恐惧"
    assert review_data.sentiment_label(50) == "中性"
    assert review_data.sentiment_label(70) == "贪婪"
    assert review_data.sentiment_label(95) == "极度贪婪"


# ---------------------------------------------------------------- 数字校验


def _structured():
    return {
        "trade_date": "2026-11-27",
        "indices": [{"name": "上证指数", "close": 2834.68, "change_pct": 2.94}],
        "breadth": {"total": 5219, "up": 5025, "down": 181, "limit_up": 32, "limit_down": 15},
        "turnover": {"amount_yi": 19994.8, "prev_amount_yi": 17000.0, "change_pct": 17.62},
        "sentiment": {"score": 78, "label": "贪婪"},
    }


def test_numbers_in_data_pass():
    allowed = narrative_mod.allowed_numbers(_structured())
    text = "上证指数涨 2.94%，上涨 5025 家、下跌 181 家，成交 19994.8 亿元，情绪分 78。"
    assert narrative_mod.check_numbers(text, allowed) == []


def test_invented_number_is_caught():
    allowed = narrative_mod.allowed_numbers(_structured())
    assert narrative_mod.check_numbers("主力净流出 3449.29 万元", allowed) == ["3449.29"]


def test_wan_yi_conversion_is_allowed():
    allowed = narrative_mod.allowed_numbers(_structured())
    # 19994.8 亿 ≈ 2.0 万亿
    assert narrative_mod.check_numbers("两市成交约 2.0 万亿元", allowed) == []


def test_dates_and_small_counts_are_not_flagged():
    allowed = narrative_mod.allowed_numbers(_structured())
    text = "2026-11-27 收盘，11-27 当天有 3 条主线，5 日累计上涨。"
    assert narrative_mod.check_numbers(text, allowed) == []


def test_index_name_digits_are_allowed():
    """「上证50」里的 50 是我们自己标签里的数字，不能当成编的。"""
    structured = _structured()
    structured["indices"].append({"name": "上证50", "close": 2834.68, "change_pct": 2.94})
    allowed = narrative_mod.allowed_numbers(structured)
    assert narrative_mod.check_numbers("上证50 涨 2.94%，科创50 同向。", allowed) == []


def test_validate_drops_only_the_offending_section():
    narrative = {
        "headline": "宽度极强",
        "summary": "上涨 5025 家，情绪分 78。",
        "rotation": "主力净流出 3449.29 万元，资金撤离电子。",
        "risk": "炸板率高。",
        "plan": ["明日上证站稳 2834.68 再动", "别追高 9999.99 的票"],
        "invalidators": ["宽度转负"],
    }
    result, dropped = narrative_mod.validate(narrative, _structured())
    assert result["summary"] is not None
    assert result["rotation"] is None          # 编的数字 → 这段丢掉
    assert "rotation" in dropped
    assert result["plan"] == ["明日上证站稳 2834.68 再动"]  # 只丢那一条
    assert dropped["plan"] == ["9999.99"]


def test_retry_hint_lists_offending_numbers():
    hint = narrative_mod.retry_hint({"summary": ["3449.29"]})
    assert "3449.29" in hint
    assert "只使用数据表里出现过的数字" in hint


# ---------------------------------------------------------------- 板块口径


def test_sectors_unavailable_for_historical_date(monkeypatch):
    called = []
    monkeypatch.setattr(review_data, "_board_rank", lambda kind: called.append(kind) or {})
    result = review_data.load_sectors(
        dt.date(2026, 11, 1), today=dt.date(2026, 11, 27), last_session=dt.date(2026, 11, 27)
    )
    assert result["available"] is False
    assert "历史日期无法复原" in result["reason"]
    assert called == []  # 连接口都不该打


def test_sectors_available_when_day_is_last_session(monkeypatch):
    payload = {"total": 10, "top": [{"name": "半导体", "change_pct": 5.0}], "bottom": []}
    monkeypatch.setattr(review_data, "_board_rank", lambda kind: payload)
    result = review_data.load_sectors(
        dt.date(2026, 11, 27),
        today=dt.date(2026, 11, 27),
        last_session=dt.date(2026, 11, 27),
        now=dt.datetime(2026, 11, 27, 19, 0),
    )
    assert result["available"] is True
    assert result["industry"]["top"][0]["name"] == "半导体"


def test_sectors_available_for_weekend_rerun_of_friday(monkeypatch):
    """周六重跑周五的复盘：clist 给的就是周五收盘，可用（不是「历史」）。"""
    payload = {"total": 10, "top": [{"name": "半导体设备", "change_pct": 17.6}], "bottom": []}
    monkeypatch.setattr(review_data, "_board_rank", lambda kind: payload)
    result = review_data.load_sectors(
        dt.date(2026, 11, 27),
        today=dt.date(2026, 11, 28),
        last_session=dt.date(2026, 11, 27),
        now=dt.datetime(2026, 11, 28, 10, 0),
    )
    assert result["available"] is True
    assert result["asof"] == "2026-11-27"


def test_sectors_fallback_to_tencent_when_eastmoney_fails(monkeypatch):
    """东财 push2 被限流时退腾讯：板块排行照样有，来源标 tencent。"""
    def boom(kind):
        raise RuntimeError("push2 disconnected")

    payload = {"total": 31, "top": [{"name": "半导体设备", "change_pct": 17.6}], "bottom": []}
    monkeypatch.setattr(review_data, "_board_rank", boom)
    monkeypatch.setattr(review_data, "_board_rank_tencent", lambda kind: payload)
    result = review_data.load_sectors(
        dt.date(2026, 12, 11),
        today=dt.date(2026, 12, 11),
        last_session=dt.date(2026, 12, 11),
        now=dt.datetime(2026, 12, 11, 19, 0),
    )
    assert result["available"] is True
    assert result["source"] == "tencent"
    assert result["industry"]["top"][0]["name"] == "半导体设备"


def test_sectors_both_sources_fail_reports_unavailable(monkeypatch):
    def boom(kind):
        raise RuntimeError("down")

    monkeypatch.setattr(review_data, "_board_rank", boom)
    monkeypatch.setattr(review_data, "_board_rank_tencent", boom)
    result = review_data.load_sectors(
        dt.date(2026, 12, 11),
        today=dt.date(2026, 12, 11),
        last_session=dt.date(2026, 12, 11),
        now=dt.datetime(2026, 12, 11, 19, 0),
    )
    assert result["available"] is False
    assert "都不可用" in result["reason"]


def test_sectors_refused_intraday(monkeypatch):
    """盘中不取：那时是半天的瞬时值，不能当全天写进复盘。"""
    called = []
    monkeypatch.setattr(review_data, "_board_rank", lambda kind: called.append(kind) or {})
    result = review_data.load_sectors(
        dt.date(2026, 11, 27),
        today=dt.date(2026, 11, 27),
        last_session=dt.date(2026, 11, 27),
        now=dt.datetime(2026, 11, 27, 10, 30),
    )
    assert result["available"] is False
    assert "尚未收盘" in result["reason"]
    assert called == []


# ---------------------------------------------------------------- 提示词


def test_prompt_carries_numbers_and_forbids_inventing():
    prompt = narrative_mod.build_user_prompt(_structured())
    assert "2026-11-27" in prompt
    assert "5025" in prompt
    assert "19994.8" in prompt
    assert "不允许凭记忆" in narrative_mod.SYSTEM_PROMPT


def test_prompt_marks_sectors_missing_explicitly():
    structured = _structured()
    structured["sectors"] = {"available": False, "reason": "历史日期无法复原"}
    prompt = narrative_mod.build_user_prompt(structured)
    assert "未取到" in prompt
    assert "不要写具体板块名" in prompt


# ---------------------------------------------------------------- 存储与接口


def test_store_keeps_every_run_and_list_shows_latest():
    first = store.create("2026-11-26", "ai")
    store.finish(first, {"trade_date": "2026-11-26", "structured": {}, "narrative": None})
    second = store.create("2026-11-26", "ai")
    store.finish(second, {"trade_date": "2026-11-26", "structured": {}, "narrative": None})

    rows = store.recent(10)
    assert len(rows) == 1               # 每天只显示最新一份
    assert rows[0]["id"] == second
    assert store.get(first) is not None  # 但旧的没被覆盖/删除


def test_recover_stale_marks_running_as_failed():
    review_id = store.create("2026-11-27", "ai")
    assert store.running() is not None
    assert store.recover_stale() == 1
    row = store.get(review_id) or {}
    assert row["status"] == "failed"
    assert "进程重启" in (row["error"] or "")
    assert store.running() is None


def test_api_list_and_detail_shapes():
    review_id = store.create("2026-11-27", "ai")
    store.finish(
        review_id,
        {
            "trade_date": "2026-11-27",
            "structured": {"sentiment": {"score": 78, "label": "贪婪"}, "breadth": {"up": 5025}},
            "narrative": {"headline": "宽度极强", "summary": "上涨为主"},
        },
        "腾讯/hy4",
    )
    listing = review_api.review_list(limit=10)
    assert listing["count"] == 1
    item = listing["items"][0]
    assert item["sentiment"] == 78
    assert item["headline"] == "宽度极强"
    assert item["has_narrative"] is True

    detail = review_api.review_detail(review_id)
    assert detail["payload"]["structured"]["sentiment"]["score"] == 78
    assert detail["summary"]["model_used"] == "腾讯/hy4"


def test_api_unknown_id_is_404():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        review_api.review_detail(999999)
    assert exc.value.status_code == 404
    assert exc.value.detail["code"] == "not_found"


def test_api_bad_date_is_400():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        review_api.review_latest(date="2026/11/27")
    assert exc.value.status_code == 400
    assert exc.value.detail["code"] == "bad_date"


def test_start_reuses_running_row(monkeypatch):
    """19:00 的重试不会叠着跑：已有 running 就直接复用它。"""
    review_id = store.create("2026-11-27", "ai")
    monkeypatch.setattr(service, "resolve_day", lambda raw=None: dt.date(2026, 11, 27))
    result = service.start("2026-11-27")
    assert result["reused"] is True
    assert result["id"] == review_id


def test_backfill_writes_skeleton_without_model(monkeypatch):
    """回补只含数字骨架：不许调模型，且必须标出来。"""
    calls = []

    def fake_call(*args, **kwargs):  # pragma: no cover - 被调用即失败
        calls.append(args)
        raise AssertionError("回补不该调用模型")

    monkeypatch.setattr(service, "_call_model", fake_call)
    monkeypatch.setattr(
        review_data, "build", lambda day, **kwargs: {"trade_date": day.isoformat(), "sentiment": {"score": 50}}
    )
    result = service.run_sync(dt.date(2026, 11, 26), backfill=True)
    row = store.get(int(result["id"])) or {}
    assert row["kind"] == "skeleton"
    assert row["payload"]["narrative"] is None
    assert "回补" in (row["payload"]["ai_error"] or "")
    assert calls == []


# ------------------------------------------------------------ 指数腾讯备用源
#
# 库里当日指数缺失（同步失败或 19:00 之前触发复盘）时，指数表退到腾讯行情。
# 两条底线：① 只认当日，绝不拿今天的快照冒充历史日；② 必须带 source 标记，
# 页面据此标「腾讯备用源」——快照和「收盘入库」不是同一件事。

#: 真实抓包（2026-12-11 16:14 腾讯 sh000001），用来验证字段位置假设没跑偏
_TENCENT_REAL_LINE = (
    'v_sh000001="1~上证指数~000001~3629.10~3652.71~3616.70~558403534~0~0~0.00~0~0.00~'
    '0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~~20261211161427~'
    '-23.61~-0.65~3634.02~3604.43~3629.10/558403534/851878483470~558403534~85187848~'
    '1.15~16.54~~3634.02~3604.43~0.81~571464.01";'
)


class _SeqCursor:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, *args, **kwargs):
        return None

    def fetchall(self):
        return self._rows


class _SeqConn:
    """按调用顺序返回不同结果：第一次查 index_daily（空），第二次查 index_info。"""

    def __init__(self, *batches):
        self._batches = list(batches)

    def cursor(self):
        rows = self._batches.pop(0) if self._batches else []
        return _SeqCursor(rows)


class _FakeTencentResp:
    def __init__(self, text: str):
        self.content = text.encode("gbk")


def test_tencent_line_parses_against_real_capture():
    """用真实抓包钉住字段位置：锚点是 14 位时间戳，成交额在 37（万元）。"""
    parsed = review_data._parse_tencent_index(_TENCENT_REAL_LINE)
    assert parsed is not None
    assert parsed["tencent_code"] == "sh000001"
    assert parsed["quote_date"] == "2026-12-11"
    assert parsed["close"] == 3629.10
    assert parsed["pre_close"] == 3652.71
    assert parsed["open"] == 3616.70
    assert parsed["change_pct"] == -0.65
    assert parsed["high"] == 3634.02
    assert parsed["low"] == 3604.43
    # 85187848 万元 → 8518.78 亿
    assert parsed["amount_yi"] == 8518.78
    # 交叉验证：自己算的振幅要和腾讯给的 0.81 一致
    amplitude = round((3634.02 - 3604.43) / 3652.71 * 100, 2)
    assert amplitude == 0.81


def test_indices_fall_back_to_tencent_when_library_missing(monkeypatch):
    import httpx

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: _FakeTencentResp(_TENCENT_REAL_LINE))
    conn = _SeqConn([], [{"index_code": "sh000001", "name_cn": "上证指数"}])
    out = review_data._indices(conn, dt.date(2026, 12, 11))
    assert len(out) == 1
    assert out[0]["source"] == "tencent"
    assert out[0]["name"] == "上证指数"
    assert out[0]["close"] == 3629.10
    assert out[0]["amount_yi"] == 8518.78


def test_tencent_fallback_rejects_other_dates(monkeypatch):
    """库里缺的是历史日时，腾讯只给最新快照 —— 必须返回空，不许冒充。"""
    import httpx

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: _FakeTencentResp(_TENCENT_REAL_LINE))
    conn = _SeqConn([], [{"index_code": "sh000001", "name_cn": "上证指数"}])
    out = review_data._indices(conn, dt.date(2026, 12, 10))
    assert out == []
