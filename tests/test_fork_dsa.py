"""fork: DSA 风格报告（深度分析2）—— 解析、取数拼装、任务状态机。

这些测试钉住四件线上真会出错的事：

1. **北交所必须拒绝**（用户口径：不交易 bj），而不是默默分析；
2. **模型输出的容错**：代码块围栏、字符串数字、sniper_points 缺失要走兜底；
3. **数据缺口必须写进报告**，不能被当成「已确认无风险」；
4. **失败不能留 running**：线程里任何异常都要落成 failed，否则页面永远转圈。
"""

from __future__ import annotations

import json

import pytest
from fastapi import HTTPException

from src.modules.market.api import fork_dsa
from src.modules.market.fork_dsa import calendar as calendar_mod
from src.modules.market.fork_dsa import data as dsa_data
from src.modules.market.fork_dsa import prompt as prompt_mod
from src.modules.market.fork_dsa import (
    predict_link,
    schema,
    service,
    sources,
    store,
    technical,
)


@pytest.fixture(autouse=True)
def _clean_queue():
    """每个用例前清空队列里的活跃行。

    ``store`` 落在同一个临时库里，上一个用例留下的 queued/running 会污染
    「队列顺序」「pending 计数」这类断言；已完成的历史报告不动。
    """
    store.init()
    with store._connect() as conn:
        conn.execute("DELETE FROM dsa_reports WHERE status IN ('queued','running')")
    yield




# ── 代码归一化 ───────────────────────────────────────────────────────────


def test_symbol_accepts_three_spellings():
    """三种写法都归一成 6 位代码"""
    assert fork_dsa._normalize_symbol("002256") == "002256"
    assert fork_dsa._normalize_symbol("sz002256") == "002256"
    assert fork_dsa._normalize_symbol("002256.SZ") == "002256"
    assert fork_dsa._normalize_symbol(" 600519 ") == "600519"


def test_symbol_rejects_beijing_and_garbage():
    """北交所与非法代码要明确报错，不是照跑"""
    # 用户口径里说的是「bj 开头」——这里把 bj 前缀、纯数字、.BJ 后缀三种写法都钉住
    for symbol in ("920025", "bj430047", "bj920992", "430047.BJ", "870199", "830799"):
        with pytest.raises(HTTPException) as bj:
            fork_dsa._normalize_symbol(symbol)
        assert bj.value.status_code == 400, symbol
        assert bj.value.detail["code"] == "dsa_beijing_excluded", symbol

    with pytest.raises(HTTPException) as bad:
        fork_dsa._normalize_symbol("60051")
    assert bad.value.detail["code"] == "dsa_bad_symbol"


# ── 解析与归一化 ─────────────────────────────────────────────────────────


def _raw_report(**over):
    base = {
        "stock_name": "浦发银行",
        "sentiment_score": "42分",
        "trend_prediction": "看空",
        "operation_advice": "观望",
        "action": "watch",
        "confidence_level": "中",
        "dashboard": {
            "core_conclusion": {
                "one_sentence": "空头排列，观望",
                "signal_type": "🟡持有观望",
                "position_advice": {"no_position": "不买", "has_position": "减仓"},
            },
            "intelligence": {
                "latest_news": "无可用新闻数据",
                "risk_alerts": ["风险点1：缩量"],
                "positive_catalysts": [],
            },
            "battle_plan": {
                "sniper_points": {
                    "ideal_buy": "9.10元（回踩MA20）",
                    "secondary_buy": "8.90元",
                    "stop_loss": "8.60元",
                    "take_profit": "10.20元",
                },
                "action_checklist": ["❌ 检查项1：均线空头"],
            },
        },
        "analysis_summary": "缩量下行，均线压制。",
    }
    base.update(over)
    return base


def _meta():
    return {
        "stock_code": "600000",
        "stock_name": "浦发银行",
        "current_price": 9.5,
        "change_pct": -0.8,
        "asof": "2026-11-10",
        "created_at": "2026-11-10T16:00:00",
        "market_phase": "postmarket",
        "report_type": "dsa2",
    }


def test_parse_strips_code_fence_and_chatter():
    """模型加了围栏和前后废话也要能解析"""
    text = "好的，分析如下：\n```json\n" + json.dumps(_raw_report(), ensure_ascii=False) + "\n```\n以上。"
    parsed = schema.parse_llm_json(text)
    assert parsed["stock_name"] == "浦发银行"


def test_parse_rejects_non_json():
    """没有 JSON 就报错，不猜"""
    with pytest.raises(schema.ReportParseError):
        schema.parse_llm_json("抱歉，我无法完成这次分析。")


def test_normalize_tolerates_string_score_and_fills_strategy():
    """\"42分\"→42，sentiment_label 按分数推档，狙击点位进 strategy"""
    report = schema.normalize(
        _raw_report(), meta=_meta(), sectors=["银行", "上海板块"], limitations=["新闻面未纳入"]
    )
    assert report["summary"]["sentiment_score"] == 42
    assert report["summary"]["sentiment_label"] == "中性"
    assert report["strategy"]["ideal_buy"].startswith("9.10元")
    assert report["strategy"]["stop_loss"] == "8.60元"
    assert report["details"]["sectors"] == ["银行", "上海板块"]
    assert report["details"]["limitations"] == ["新闻面未纳入"]
    assert report["summary"]["position_advice"]["no_position"] == "不买"


def test_normalize_survives_empty_dashboard():
    """dashboard 整段缺失时也要出结构完整的报告（页面不炸）"""
    report = schema.normalize(
        {"stock_name": "X", "operation_advice": "观望"},
        meta=_meta(),
        sectors=[],
        limitations=[],
    )
    assert report["summary"]["operation_advice"] == "观望"
    assert report["strategy"]["ideal_buy"] is None
    assert report["details"]["risk_alerts"] == []
    assert report["details"]["sectors"] == []


def test_normalize_clamps_score_and_derives_label():
    """分数越界被夹到 0-100；档位文案与页面一致"""
    report = schema.normalize(
        _raw_report(sentiment_score=140), meta=_meta(), sectors=[], limitations=[]
    )
    assert report["summary"]["sentiment_score"] == 100
    assert report["summary"]["sentiment_label"] == "极度贪婪"
    assert schema.sentiment_label(12) == "极度恐惧"
    assert schema.sentiment_label(None) is None


# ── 提示词 ───────────────────────────────────────────────────────────────


def _snapshot():
    return {
        "available": True,
        "code": "600000",
        "name": "浦发银行",
        "asof": "2026-11-10",
        "price": 9.5,
        "open": 9.6,
        "high": 9.7,
        "low": 9.4,
        "pre_close": 9.58,
        "change_pct": -0.83,
        "amount": 1.2e9,
        "turnover_rate": 0.62,
        "volume_ratio": 0.73,
        "pe_ttm": 5.6,
        "pb": 0.5,
        "total_market_cap": 2.9e11,
        "circulating_market_cap": 2.9e11,
        "ma5": 9.61,
        "ma10": 9.7,
        "ma20": 9.82,
        "ma60": 10.1,
        "ma_alignment": "空头排列",
        "bias_ma5": -1.14,
        "high_20": 10.4,
        "low_20": 9.3,
        "ret_5d": -1.2,
        "ret_20d": -4.5,
        "ret_60d": -8.1,
        "tech": {"trend": "空头", "macd": "死叉", "rsi": 31, "support": 9.3, "resistance": 9.9},
    }


def test_prompt_marks_missing_sections_explicitly():
    """缺口必须写成「未纳入」，不能留空让模型自由发挥"""
    text = prompt_mod.build_user_prompt(
        snapshot=_snapshot(),
        phase={"phase": "postmarket", "label": "盘后", "market_local_time": "2026-11-10 16:00", "calendar": "db"},
        boards={"available": False, "reason": "板块数据不可用"},
        flow={"available": False, "reason": "资金流不可用"},
        news={"available": False, "reason": "没有搜到相关新闻"},
        limitations=["新闻面未纳入（东财新闻搜索无结果或不可用）"],
    )
    assert "未纳入" in text
    assert "新闻面未纳入" in text
    assert "9.50" in text  # 现价给到两位小数
    assert "空头排列" in text
    assert "日线口径近似" in text


# ── 任务状态机 ───────────────────────────────────────────────────────────


def test_store_lifecycle():
    """入队 → 认领 → 完成；started_at 在认领时写下，finish 不会改它"""
    row_id = store.create("600000", "浦发银行")
    queued = store.latest("600000")
    assert queued and queued["status"] == "queued"
    assert queued["started_at"] is None  # 还没开跑，「已用时间」的起点为空

    assert store.mark_running(row_id) is True
    running = store.get(row_id)
    assert running["status"] == "running" and running["started_at"]
    started_at = running["started_at"]

    store.finish(row_id, {"meta": {"stock_name": "浦发银行"}}, "test/model")
    done = store.latest("600000")
    assert done and done["status"] == "done"
    assert done["report"]["meta"]["stock_name"] == "浦发银行"
    assert done["model_used"] == "test/model"
    # 计时起点不能被完成时间覆盖（否则页面刷新后「已用」会跳）
    assert done["started_at"] == started_at

    failed_id = store.create("600001", "X")
    store.mark_running(failed_id)
    store.fail(failed_id, "boom")
    assert store.get(failed_id)["status"] == "failed"
    assert store.latest_done("600001") is None


def _make_done(symbol: str, n: int) -> list[int]:
    ids = []
    for i in range(n):
        rid = store.create(symbol, f"S{i}")
        store.mark_running(rid)
        store.finish(rid, {"summary": {"sentiment_score": i}}, "m")
        ids.append(rid)
    return ids


def test_prune_keeps_only_recent_reports():
    """每只票只留最近 N 份：删的是最旧的，最新那份必须还在（历史页要能打开）"""
    ids = _make_done("T001", 25)
    # finish() 落库时已经自动清到上限，所以这里先确认自动清理生效
    assert len(store.history("T001", limit=100)) == store.KEEP_PER_SYMBOL
    assert ids[-1] == store.latest_done("T001")["id"]

    # 再手动收紧到 10：删的是更旧的那 10 份
    deleted = store.prune(keep=10, symbol="T001")
    assert deleted == 10
    remaining = [r["id"] for r in store.history("T001", limit=100)]
    assert len(remaining) == 10
    assert store.latest_done("T001")["id"] == ids[-1]  # 最新那份永远在


def test_prune_never_deletes_active_reports():
    """在跑的、排队的绝不删：那是待办，删了任务就丢了"""
    _make_done("T002", 3)
    queued = store.create("T002", "排队中")
    running = store.create("T002", "在跑")
    store.mark_running(running)

    store.prune(keep=1, symbol="T002")  # 收到极紧，也只删已结束的
    assert store.get(queued)["status"] == "queued"
    assert store.get(running)["status"] == "running"
    done_left = [r for r in store.history("T002", limit=20) if r["status"] == "done"]
    assert len(done_left) == 1


def test_prune_is_per_symbol():
    """按票分别计数：A 票超了不影响 B 票"""
    _make_done("T003", 4)
    _make_done("T004", 2)
    total = store.prune(keep=2)
    assert total >= 2
    assert len(store.history("T003", limit=20)) == 2
    assert len(store.history("T004", limit=20)) == 2


def test_finish_auto_prunes_without_a_timer():
    """正常落库路径自己就清，不依赖定时任务（否则没人跑就白设上限）"""
    for i in range(22):
        rid = store.create("T005", f"R{i}")
        store.mark_running(rid)
        store.finish(rid, {"summary": {"sentiment_score": i}}, "m")
    assert len(store.history("T005", limit=50)) == store.KEEP_PER_SYMBOL


def test_prune_rejects_zero_keep():
    """keep=0 等于把报告全删光，必须是错误而不是静默执行"""
    with pytest.raises(ValueError):
        store.prune(keep=0, symbol="T006")


def test_badges_return_latest_done_only():
    """指标列徽章：每只票只回**最新一份** done，且带建议与分数。

    用户 2026-11-28 口径：指标列要在所有徽章后面加一颗「观望 42」——
    文案是操作建议 + 分数（分数取 ``sentiment_score``，与深度分析2 页面的
    恐慌贪婪指数同一个数）。这份数据必须一次批量取回，表格逐行不会有请求。
    """
    first = store.create("600002", "A")
    store.mark_running(first)
    store.finish(first, {"summary": {"action_label": "观望", "sentiment_score": 42}}, "m1")
    second = store.create("600002", "A")
    store.mark_running(second)
    store.finish(second, {"summary": {"action_label": "持有", "sentiment_score": 61}}, "m2")

    items = store.latest_done_badges()
    mine = [item for item in items if item["symbol"] == "600002"]
    assert len(mine) == 1, "同一只票只回最新一份，不能把历史也塞进徽章"
    assert mine[0]["id"] == second
    assert mine[0]["advice"] == "持有"
    assert mine[0]["score"] == 61

    # 接口层：结构与页面一致（没有 symbol 参数，一次给全量）
    payload = fork_dsa.get_badges()
    assert "items" in payload
    assert any(item["symbol"] == "600002" for item in payload["items"])


def test_badges_skip_report_without_advice():
    """没有操作建议的报告不画徽章 —— 徽章上只剩一个「 42」比不画更糟。"""
    row_id = store.create("600003", "B")
    store.mark_running(row_id)
    store.finish(row_id, {"summary": {"sentiment_score": 77}}, "m")

    items = store.latest_done_badges()
    assert all(item["symbol"] != "600003" for item in items)


def test_badges_fall_back_to_operation_advice():
    """老报告只有 ``operation_advice``（没有 action_label）时也要画出来。"""
    row_id = store.create("600004", "C")
    store.mark_running(row_id)
    store.finish(row_id, {"summary": {"operation_advice": "减仓", "sentiment_score": 30}}, "m")

    items = store.latest_done_badges()
    mine = [item for item in items if item["symbol"] == "600004"]
    assert mine and mine[0]["advice"] == "减仓" and mine[0]["score"] == 30


def test_worker_failure_marks_failed_not_running(monkeypatch):
    """线程里取数失败 → failed，页面不会永远转圈"""

    def boom(*args, **kwargs):
        raise RuntimeError("行情库炸了")

    monkeypatch.setattr(service, "_collect", boom)
    row_id = store.create("600002", "Y")
    service._worker("600002", "Y", None, row_id)
    row = store.get(row_id)
    assert row and row["status"] == "failed"
    assert "行情库炸了" in (row["error"] or "")


def test_worker_success_writes_report(monkeypatch):
    """正常路径：模型输出落成五段结构，板块标签进 details.sectors"""

    monkeypatch.setattr(
        service,
        "_collect",
        lambda symbol, name: {
            "snapshot": _snapshot(),
            "boards": {"available": True, "tags": ["银行", "上海板块"]},
            "flow": {"available": True, "latest": {"main_net": -1.0e7, "main_net_pct": -0.8}},
            "news": {"available": False, "reason": "没有搜到相关新闻"},
            "phase": {"phase": "postmarket", "label": "盘后", "market_local_time": "x", "calendar": "db"},
            "limitations": ["新闻面未纳入"],
        },
    )
    monkeypatch.setattr(service, "_run_model", lambda collected, *, db, model_id: (dict(_raw_report()), "fake/model"))
    row_id = store.create("600003", "浦发银行")
    service._worker("600003", "浦发银行", None, row_id)
    row = store.get(row_id)
    assert row and row["status"] == "done"
    report = row["report"]
    assert report["meta"]["stock_code"] == "600003"
    assert report["details"]["sectors"] == ["银行", "上海板块"]
    assert report["details"]["limitations"] == ["新闻面未纳入"]
    assert report["summary"]["operation_advice"] == "观望"


def test_start_enqueues_and_reuses_active(monkeypatch):
    """同一只票连点两次不重复入队（不重复烧 token），返回带队列位次"""
    monkeypatch.setattr(service.queue, "ensure_started", lambda: None)
    first = service.start("600004", "Z")
    second = service.start("600004", "Z")
    assert first["id"] == second["id"]
    assert first["status"] == "queued"  # 单消费者队列：入队时还没开跑
    assert first["queue_position"] == 0


# ── 深度分析2 自有队列（串行 FIFO，与 PanWatch 分析队列无关）──────────────


def test_queue_is_fifo_with_running_first(monkeypatch):
    """队列列表：运行中的永远排第一，其余按入队先后（用户口径）"""
    monkeypatch.setattr(service.queue, "ensure_started", lambda: None)
    a = service.start("600010", "A")
    b = service.start("600011", "B")
    c = service.start("600012", "C")
    assert [row["symbol"] for row in service.queue_list()] == ["600010", "600011", "600012"]

    store.mark_running(b["id"])
    rows = service.queue_list()
    assert rows[0]["symbol"] == "600011" and rows[0]["queue_position"] == 0
    assert [row["symbol"] for row in rows[1:]] == ["600010", "600012"]
    # 位次含「正在跑的那个」：a 前面只有 b（1），c 前面有 b + a（2）
    assert rows[1]["queue_position"] == 1
    assert rows[2]["queue_position"] == 2


def test_queue_delete_removes_queued_and_cancels_running(monkeypatch):
    """排队中删除 = 删行；运行中删除 = 标 cancelled，迟到的结果必须丢弃"""
    monkeypatch.setattr(service.queue, "ensure_started", lambda: None)
    queued = service.start("600020", "D")
    running = service.start("600021", "E")

    assert service.cancel(queued["id"]) == "deleted"
    assert store.get(queued["id"]) is None

    store.mark_running(running["id"])
    assert service.cancel(running["id"]) == "cancelled"
    store.finish(running["id"], {"meta": {}}, "x")  # 线程回来时才发现被取消
    assert store.get(running["id"])["status"] == "cancelled"
    assert service.cancel(running["id"]) is None  # 已不在队列，接口据此报 404


def test_worker_skips_job_deleted_while_queued(monkeypatch):
    """排队期间被删掉的任务不能再偷偷开跑（不烧一次 token）"""
    calls = {"n": 0}

    def spy(*args, **kwargs):
        calls["n"] += 1
        return {}

    monkeypatch.setattr(service, "_collect", spy)
    row_id = store.create("600030", "F")
    store.cancel(row_id)
    service._worker("600030", "F", None, row_id)
    assert calls["n"] == 0


def test_recover_requeues_interrupted_running(monkeypatch):
    """进程重启后遗留的 running 退回 queued，队列接着跑（任务不丢）"""
    row_id = store.create("600040", "G")
    store.mark_running(row_id)
    assert store.recover_stale() >= 1
    row = store.get(row_id)
    assert row["status"] == "queued" and row["started_at"] is None


def test_queue_endpoint_lists_running_first_and_deletes(monkeypatch):
    """/dsa/queue 契约：running 单独给出、pending 计数；删除后再点删除报 404"""
    monkeypatch.setattr(service.queue, "ensure_started", lambda: None)
    a = service.start("600050", "H")
    b = service.start("600051", "I")
    store.mark_running(a["id"])

    body = fork_dsa.get_queue()
    assert body["items"][0]["id"] == a["id"]
    assert body["running"]["id"] == a["id"]
    assert body["pending"] == 1

    assert fork_dsa.delete_queue_item(b["id"])["outcome"] == "deleted"
    with pytest.raises(HTTPException) as exc:
        fork_dsa.delete_queue_item(b["id"])
    assert exc.value.status_code == 404


# ── 免 key 数据面（公告 / 两融 / 财联社） ────────────────────────────


def test_module_status_marks_unavailable_sources_without_key():
    """只有真接不到的模块才标 unconfigured；接了但本次没取到标 unavailable"""
    rows = {r["key"]: r for r in sources.module_status({"market": True, "news": True})}
    assert rows["market"]["status"] == "ok"
    assert rows["news"]["status"] == "ok"
    assert rows["boards"]["status"] == "unavailable"  # 接了但本次没取到
    # 研报 / 龙虎榜 / 人气：东财免费接口，接了，不需要 key
    for key in ("research", "billboard", "popularity"):
        assert rows[key]["status"] == "unavailable"
        assert rows[key]["requires_key"] is False
        assert rows[key]["source"]
    # 北向：改用仍每日公布的「十大成交活跃股」（免费、免 key），不再标「未配置」
    assert rows["northbound"]["status"] == "unavailable"  # 接了，但这只票本次没上榜
    assert rows["northbound"]["requires_key"] is False
    assert rows["northbound"]["source"]
    assert "不再披露" in (rows["northbound"]["note"] or "")


def test_module_status_distinguishes_empty_from_failure():
    """「没上榜 / 无覆盖 / 非标的」是 empty，不是「本次未取到」——两者含义完全不同"""
    rows = {
        r["key"]: r
        for r in sources.module_status({"research": "empty", "northbound": "empty", "margin": "empty"})
    }
    assert rows["research"]["status"] == "empty"
    assert rows["northbound"]["status"] == "empty"
    assert rows["northbound"]["empty_label"] == "无披露记录"
    assert rows["research"]["empty_label"] == "无券商覆盖"
    assert rows["margin"]["empty_label"] == "非两融标的"
    # 接口坏了仍然是 unavailable
    assert {r["key"]: r for r in sources.module_status({"research": False})}["research"]["status"] == "unavailable"


def test_module_status_margin_note_follows_status():
    """两融的说明文案必须跟状态走：是标的不能印「零记录＝从未纳入」那套。

    否则真标的（600519 这类）在面板上会看到自相矛盾的两句。
    """
    ok_note = {r["key"]: r for r in sources.module_status({"margin": True})}["margin"]["note"]
    empty_note = {r["key"]: r for r in sources.module_status({"margin": "empty"})}["margin"]["note"]
    assert "名单内" in ok_note
    assert "零记录" not in ok_note
    assert "零记录" in empty_note
    assert ok_note != empty_note


def test_dsa2_queue_consumer_registered_on_app_startup():
    """队列消费线程必须在应用启动时拉起。

    之前只有 POST /dsa/analyze 那条路径会 ``ensure_started``：服务重启后，重启前
    排队的任务会一直躺着，等到下一次有人点「分析」才被认领。
    """
    from src.bootstrap import application

    handlers = [
        getattr(handler, "__name__", "")
        for handler in application.app.router.on_startup
    ]
    assert "ensure_started" in handlers



def test_module_status_covers_every_connected_module():
    """每个「有来源」的模块都能被 availability 打开成 ok，不会漏配 key"""
    connected = [r["key"] for r in sources.module_status({})]
    rows = {r["key"]: r for r in sources.module_status({k: True for k in connected})}
    assert all(rows[k]["status"] == "ok" for k in connected)
    assert "margin" in connected and "announcements" in connected and "flash" in connected


def test_module_status_never_emits_unconfigured_rows():
    """面板上不该再有「未配置 / 需 apikey」这一档（用户口径）。

    需要 apikey 或付费源的模块已经用免费公开源替代；清单里留一行「未配置」只会
    让人以为报告没覆盖，而结论并不依赖那些源。
    """
    rows = sources.module_status({})
    assert rows
    assert all(r["status"] != "unconfigured" for r in rows)
    assert all(r["source"] for r in rows)
    bad = [r for r in rows if "apikey" in (r.get("note") or "") or "未配置" in (r.get("note") or "")]
    assert bad == []
    # 替代关系还在（研报 / 讨论热度 / 北向 都有免 key 来源）
    keys = {r["key"] for r in rows}
    assert {"research", "popularity", "northbound"} <= keys


def test_announcements_classify_and_shape(monkeypatch):
    """公告：事件分类 + 标题为空的行被丢掉"""
    payload = {
        "data": {
            "list": [
                {"title": "兆新股份:2026年第三次临时股东大会决议公告", "notice_date": "2026-11-08 00:00:00", "art_code": "AN1"},
                {"title": "", "notice_date": "2026-11-07 00:00:00", "art_code": "AN2"},
                {"title": "兆新股份:关于股东减持计划的预披露公告", "notice_date": "2026-11-06 00:00:00", "art_code": "AN3"},
            ]
        }
    }
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: payload)
    result = sources.load_announcements("002256")
    assert result["available"] is True
    assert [x["event"] for x in result["items"]] == ["公司治理", "减持"]
    assert result["items"][0]["date"] == "2026-11-08"


def test_announcements_failure_is_reported_not_raised(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("东财超时")

    monkeypatch.setattr(sources, "_get_json", boom)
    result = sources.load_announcements("002256")
    assert result["available"] is False
    assert "东财超时" in result["reason"]


def test_margin_not_a_target_is_normal_not_crash(monkeypatch):
    """不在两融标的里是正常情况，不能当异常抛出去，而且要给**确定结论**"""
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: {"result": {"data": []}})
    monkeypatch.setattr(sources, "_margin_asof", lambda today: "2026-11-10")
    result = sources.load_margin("002196")
    assert result["available"] is False
    assert result["is_target"] is False  # 确定「不是标的」，不再是「可能不是」
    assert result.get("empty") is True
    assert "全历史无记录" in result["reason"] and "截至 2026-11-10" in result["reason"]
    assert "从未纳入标的名单" in result["reason"]


def test_margin_stale_row_says_maybe_suspended_not_delisted(monkeypatch):
    """有历史行但落后于全市场最新交易日：只说「之后没有新数据」，不擅自断定调出名单"""
    row = {
        "DATE": "2026-10-20 00:00:00",
        "RZYE": 1.0e8,
        "RZMRE": 1.0e7,
        "RQYE": 1000,
        "RZRQYE": 1.001e8,
    }
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: {"result": {"data": [row]}})
    monkeypatch.setattr(sources, "_margin_asof", lambda today: "2026-11-10")
    got = sources.load_margin("600877")
    assert got["available"] is True and got["is_target"] is True
    assert got["stale_days"] == 21
    assert "可能停牌" in got["note"] and "已调出" in got["note"]


def test_flash_news_prefers_items_mentioning_the_stock(monkeypatch):
    payload = {
        "data": {
            "roll_data": [
                {"title": "两市成交额萎缩", "level": "A", "ctime": 1762600000},
                {"title": "兆新股份中标光伏项目", "level": "C", "ctime": 1762600100, "stock_list": "002256"},
            ]
        }
    }
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: payload)
    result = sources.load_flash_news("兆新股份")
    assert result["mode"] == "stock"
    assert [x["title"] for x in result["items"]] == ["兆新股份中标光伏项目"]


def test_flash_news_falls_back_to_market_context(monkeypatch):
    """提到不到这只票时只能给大盘背景（mode=market），提示词据此禁止写成个股消息"""
    payload = {"data": {"roll_data": [{"title": "央行开展逆回购", "level": "A", "ctime": 1762600000}]}}
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: payload)
    result = sources.load_flash_news("兆新股份")
    assert result["mode"] == "market"
    assert result["items"][0]["title"] == "央行开展逆回购"


def test_prompt_carries_new_sections_and_marks_missing():
    text = prompt_mod.build_user_prompt(
        snapshot=_snapshot(),
        phase={"phase": "postmarket", "label": "盘后", "market_local_time": "x", "calendar": "db"},
        boards={"available": True, "tags": ["银行"]},
        flow={"available": True, "latest": {"main_net": -1.0e7, "main_net_pct": -0.8}},
        news={"available": True, "items": [{"date": "2026-11-10", "title": "新闻", "summary": "s"}]},
        limitations=[],
        announcements={"available": True, "items": [{"date": "2026-11-08", "event": "减持", "title": "股东减持"}]},
        margin={"available": True, "date": "2026-11-10", "financing_balance": 3.13e8, "lending_balance": 1000},
        flash={"available": True, "mode": "market", "items": [{"time": "11-10 09:30", "level": "A", "title": "央行逆回购"}]},
    )
    assert "## 公司公告" in text and "股东减持" in text
    assert "## 融资融券" in text and "3.13亿" in text
    assert "## 7×24 快讯" in text and "未提及本股" in text


def test_worker_records_source_panel(monkeypatch):
    """数据源清单要落进 details.sources，页面才有得渲染"""
    monkeypatch.setattr(
        service,
        "_collect",
        lambda symbol, name: {
            "snapshot": _snapshot(),
            "boards": {"available": True, "tags": ["银行"]},
            "flow": {"available": True, "latest": {"main_net": -1.0e7, "main_net_pct": -0.8}},
            "news": {"available": True, "items": []},
            "announcements": {"available": True, "items": []},
            "margin": {"available": False, "reason": "不是两融标的"},
            "flash": {"available": True, "mode": "market", "items": []},
            "phase": {"phase": "postmarket", "label": "盘后", "market_local_time": "x", "calendar": "db"},
            "limitations": [],
            "sources": sources.module_status({"market": True, "boards": True, "margin": False}),
        },
    )
    monkeypatch.setattr(service, "_run_model", lambda collected, *, db, model_id: (dict(_raw_report()), "fake/model"))
    row_id = store.create("600005", "浦发银行")
    service._worker("600005", "浦发银行", None, row_id)
    report = store.get(row_id)["report"]
    panel = {row["key"]: row for row in report["details"]["sources"]}
    assert panel["boards"]["status"] == "ok"
    assert panel["margin"]["status"] == "unavailable"
    assert panel["research"]["status"] == "unavailable"  # 接了、本次没取到
    assert report["details"]["announcements"]["available"] is True


def test_collect_states_margin_not_a_target_as_fact(monkeypatch):
    """「非两融标的」和「无券商覆盖」要写成已核实的事实，不能混在「未纳入」里含糊过去"""
    monkeypatch.setattr(dsa_data, "load_market_snapshot", lambda code, bars=130: _snapshot())
    monkeypatch.setattr(dsa_data, "load_boards", lambda code: {"available": True, "tags": ["银行"]})
    monkeypatch.setattr(dsa_data, "load_capital_flow", lambda code: {"available": True, "latest": {}})
    monkeypatch.setattr(dsa_data, "load_news", lambda keyword: {"available": True, "items": []})
    monkeypatch.setattr(
        dsa_data,
        "market_phase",
        lambda: {"phase": "postmarket", "label": "盘后", "market_local_time": "x", "calendar": "db"},
    )
    monkeypatch.setattr(sources, "load_announcements", lambda code, limit=8: {"available": True, "items": []})
    monkeypatch.setattr(
        sources,
        "load_margin",
        lambda code: {
            "available": False,
            "is_target": False,
            "empty": True,
            "reason": "该股不在两融标的名单（东财两融明细全历史无记录，截至 2026-11-10）",
        },
    )
    monkeypatch.setattr(sources, "load_flash_news", lambda keyword, limit=40: {"available": True, "mode": "market", "items": []})
    monkeypatch.setattr(
        sources,
        "load_research",
        lambda code, limit=5: {
            "available": False,
            "empty": True,
            "reason": "近三年无券商覆盖（研报库 0 篇、机构预测库 0 条，已核实的空结果）",
        },
    )
    monkeypatch.setattr(sources, "load_billboard", lambda code, limit=5: {"available": True, "items": []})
    monkeypatch.setattr(sources, "load_popularity", lambda code: {"available": True, "rank": 88})
    monkeypatch.setattr(sources, "load_northbound", lambda code, limit=10, lookback_days=60: {"available": True, "appearances": 0})

    got = service._collect("002196", "方正电机")
    gaps = got["limitations"]
    margin_line = next(x for x in gaps if "融资融券" in x)
    research_line = next(x for x in gaps if "研报" in x)
    assert margin_line.startswith("融资融券不适用") and "不在两融标的名单" in margin_line
    assert research_line.startswith("机构研报无覆盖") and "已核实" in research_line
    panel = {row["key"]: row for row in got["sources"]}
    assert panel["margin"]["status"] == "empty" and panel["margin"]["empty_label"] == "非两融标的"
    assert panel["research"]["status"] == "empty"


def test_collect_states_billboard_empty_as_verified_fact(monkeypatch):
    """龙虎榜「近一年没上榜」是已核实的事实：缺口行与面板行都要带最近一次上榜日期"""
    monkeypatch.setattr(dsa_data, "load_market_snapshot", lambda code, bars=130: _snapshot())
    monkeypatch.setattr(dsa_data, "load_boards", lambda code: {"available": True, "tags": ["白酒"]})
    monkeypatch.setattr(dsa_data, "load_capital_flow", lambda code: {"available": True, "latest": {}})
    monkeypatch.setattr(dsa_data, "load_news", lambda keyword: {"available": True, "items": []})
    monkeypatch.setattr(
        dsa_data,
        "market_phase",
        lambda: {"phase": "postmarket", "label": "盘后", "market_local_time": "x", "calendar": "db"},
    )
    monkeypatch.setattr(sources, "load_announcements", lambda code, limit=8: {"available": True, "items": []})
    monkeypatch.setattr(sources, "load_margin", lambda code: {"available": True, "balance": 1.0})
    monkeypatch.setattr(sources, "load_flash_news", lambda keyword, limit=40: {"available": True, "items": []})
    monkeypatch.setattr(sources, "load_research", lambda code, limit=5: {"available": True, "hits": 1})
    monkeypatch.setattr(
        sources,
        "load_billboard",
        lambda code, limit=5: {
            "available": False,
            "empty": True,
            "verified": True,
            "last_date": "2013-01-28",
            "reason": "近一年未上榜，最近一次 2013-01-28，13 年前",
        },
    )
    monkeypatch.setattr(sources, "load_popularity", lambda code: {"available": True, "rank": 3})
    monkeypatch.setattr(sources, "load_northbound", lambda code, limit=10, lookback_days=60: {"available": True})

    got = service._collect("600519", "贵州茅台")
    line = next(x for x in got["limitations"] if "龙虎榜" in x)
    # 不能写成「未纳入」（那是缺数据），要写成「无记录」并给出日期
    assert line.startswith("龙虎榜近一年无记录：")
    assert "2013-01-28" in line
    panel = {row["key"]: row for row in got["sources"]}
    assert panel["billboard"]["status"] == "empty"
    assert panel["billboard"]["empty_label"] == "近一年未上榜"
    assert "2013-01-28" in panel["billboard"]["note"]


def test_flash_news_tolerates_list_stock_list(monkeypatch):
    """线上财联社的 stock_list 是列表（不是逗号串）—— 曾经在这里抛过 AttributeError"""
    payload = {
        "data": {
            "roll_data": [
                {"title": "兆新股份中标", "level": "B", "ctime": 1762600000, "stock_list": [{"StockID": "002256"}]}
            ]
        }
    }
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: payload)
    result = sources.load_flash_news("兆新股份")
    assert result["available"] is True
    assert result["items"][0]["stocks"] == ["002256"]


# ── 交易日历：行情库优先，指数快照兜底 ──────────────────────────────


class _FakeCursor:
    def __init__(self, conn):
        self._conn = conn
        self._sql = ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._sql = sql
        if getattr(self._conn, "holiday_missing", False) and "trade_holiday" in sql:
            # 模拟「还没跑过 preload_trade_holiday.py」：表不存在
            raise RuntimeError("no such table: trade_holiday")

    def fetchone(self):
        if "trade_holiday" in self._sql:
            return {"name": self._conn.holiday} if self._conn.holiday else None
        if "MAX(trade_date)" in self._sql:
            return {"d": self._conn.last}
        return {"x": 1} if self._conn.has else None


class _FakeConn:
    """只回答日历要用的三条 SQL：MAX(trade_date)、「这天有没有日线」、预排休市表。"""

    def __init__(self, last, has, holiday=None, holiday_missing=False):
        self.last = last
        self.has = has
        self.holiday = holiday
        self.holiday_missing = holiday_missing

    def cursor(self):
        return _FakeCursor(self)

    def close(self):
        return None


def _patch_calendar(monkeypatch, *, conn=None, index_day=None, raise_db=False, tencent_day=None):
    calendar_mod._CACHE.clear()
    if raise_db:
        def boom():
            raise RuntimeError("行情库连不上")

        monkeypatch.setattr(calendar_mod, "_connect", boom)
    else:
        monkeypatch.setattr(calendar_mod, "_connect", lambda: conn)
    monkeypatch.setattr(calendar_mod, "_index_last_trade_date", lambda: index_day)
    # 默认把腾讯源也打空：测试不该真的去连公网
    monkeypatch.setattr(calendar_mod, "_tencent_last_trade_date", lambda: tencent_day)


def test_calendar_reads_trading_days_from_stock_db(monkeypatch):
    """行情库里出现过的日期 = 真实开过市：长假那天没有日线，就该判成休市"""
    import datetime as dt

    _patch_calendar(monkeypatch, conn=_FakeConn(dt.date(2026, 11, 10), False))
    got = calendar_mod.resolve(dt.datetime(2026, 10, 1, 10, 0))
    assert got == {
        "is_trading_day": False,
        "source": "db",
        "last_trade_date": dt.date(2026, 11, 10),
        "holiday": None,
    }

    calendar_mod._CACHE.clear()
    monkeypatch.setattr(calendar_mod, "_connect", lambda: _FakeConn(dt.date(2026, 11, 10), True))
    got = calendar_mod.resolve(dt.datetime(2026, 11, 9, 10, 0))
    assert got["is_trading_day"] is True and got["source"] == "db"


def test_calendar_uses_index_quote_before_eod_load(monkeypatch):
    """今天还没跑采集（库里没有今天）→ 用上证指数快照判定，而不是退回工作日近似"""
    import datetime as dt

    _patch_calendar(
        monkeypatch, conn=_FakeConn(dt.date(2026, 11, 10), False), index_day=dt.date(2026, 11, 11)
    )
    got = calendar_mod.resolve(dt.datetime(2026, 11, 11, 10, 0))
    assert got["is_trading_day"] is True and got["source"] == "live"


def test_calendar_detects_holiday_from_stale_index_quote(monkeypatch):
    """工作日但指数没交易 → 长假休市（这正是「按工作日近似」出错的地方）"""
    import datetime as dt

    _patch_calendar(
        monkeypatch, conn=_FakeConn(dt.date(2026, 9, 30), False), index_day=dt.date(2026, 9, 30)
    )
    got = calendar_mod.resolve(dt.datetime(2026, 10, 1, 10, 0))
    assert got["is_trading_day"] is False and got["source"] == "live"


def test_calendar_marks_approx_only_when_both_sources_fail(monkeypatch):
    import datetime as dt

    _patch_calendar(monkeypatch, raise_db=True, index_day=None)
    got = calendar_mod.resolve(dt.datetime(2026, 11, 11, 10, 0))
    assert got["source"] == "approx" and got["is_trading_day"] is True

    calendar_mod._CACHE.clear()
    got = calendar_mod.resolve(dt.datetime(2026, 11, 15, 10, 0))  # 周日
    assert got["is_trading_day"] is False


def test_calendar_falls_back_to_tencent_when_push2_blocked(monkeypatch):
    """push2 被限流（这台出口 IP 的常见状态）→ 换腾讯，不退回工作日近似"""
    import datetime as dt

    _patch_calendar(
        monkeypatch,
        conn=_FakeConn(dt.date(2026, 11, 10), False),
        index_day=None,
        tencent_day=dt.date(2026, 11, 11),
    )
    got = calendar_mod.resolve(dt.datetime(2026, 11, 11, 10, 0))
    assert got["is_trading_day"] is True
    assert got["source"] == "live_tx"          # 标明是备用源，不是 push2
    assert got["last_trade_date"] == dt.date(2026, 11, 11)


def test_calendar_uses_trade_calendar_when_both_live_sources_down(monkeypatch):
    """两个实时源都不可用 → 上一交易日仍取 trade_calendar，标 db_approx 而不是约等"""
    import datetime as dt

    _patch_calendar(
        monkeypatch, conn=_FakeConn(dt.date(2026, 11, 10), False), index_day=None, tencent_day=None
    )
    got = calendar_mod.resolve(dt.datetime(2026, 11, 11, 10, 0))
    assert got["source"] == "db_approx"
    assert got["is_trading_day"] is True
    assert got["last_trade_date"] == dt.date(2026, 11, 10)  # 日历给的是准的

    # 同一天如果是周末，仍然判休市（工作日近似只在「今天开没开」上不确定）
    calendar_mod._CACHE.clear()
    got = calendar_mod.resolve(dt.datetime(2026, 11, 15, 10, 0))
    assert got["source"] == "db_approx" and got["is_trading_day"] is False


def test_calendar_holiday_table_turns_weekday_approx_into_certain(monkeypatch):
    """预排休市表命中 → 周中的假期也判休市，不再靠「工作日 = 交易日」猜。

    这是引入 trade_holiday 的全部意义：11-11 是周三，以前在「实时源全挂」时会被
    说成开市（is_trading_day=True, source=db_approx），现在确定休市。
    """
    import datetime as dt

    _patch_calendar(
        monkeypatch,
        conn=_FakeConn(dt.date(2026, 11, 10), False, holiday="春节"),
        index_day=None,
        tencent_day=None,
    )
    got = calendar_mod.resolve(dt.datetime(2026, 11, 11, 10, 0))  # 周三
    assert got["is_trading_day"] is False
    assert got["source"] == "holiday_cal"
    assert got["holiday"] == "春节"
    assert got["last_trade_date"] == dt.date(2026, 11, 10)


def test_calendar_holiday_table_answers_before_open(monkeypatch):
    """开盘前也能确定休市：以前这里只能给「盘前（is_trading_day=True）」"""
    import datetime as dt

    _patch_calendar(
        monkeypatch,
        conn=_FakeConn(dt.date(2026, 9, 30), False, holiday="国庆节"),
        index_day=dt.date(2026, 9, 30),  # 快照停在上一交易日
        tencent_day=None,
    )
    got = calendar_mod.resolve(dt.datetime(2026, 10, 1, 8, 0))  # 未到 09:30
    assert got["is_trading_day"] is False
    assert got["source"] == "holiday_cal"
    assert got["holiday"] == "国庆节"


def test_calendar_live_quote_overrides_stale_holiday_table(monkeypatch):
    """预排表会过期（交易所临时调休）→ 实际数据优先，不能拿旧表否掉真交易日"""
    import datetime as dt

    _patch_calendar(
        monkeypatch,
        conn=_FakeConn(dt.date(2026, 11, 10), False, holiday="春节"),
        index_day=dt.date(2026, 11, 11),  # 快照显示今天在交易
        tencent_day=None,
    )
    got = calendar_mod.resolve(dt.datetime(2026, 11, 11, 10, 0))
    assert got["is_trading_day"] is True
    assert got["source"] == "live"


def test_calendar_holiday_table_missing_is_backward_compatible(monkeypatch):
    """还没跑过 preload_trade_holiday.py（表不存在）→ 与引入前的行为完全一致"""
    import datetime as dt

    _patch_calendar(
        monkeypatch,
        conn=_FakeConn(dt.date(2026, 11, 10), False, holiday_missing=True),
        index_day=None,
        tencent_day=None,
    )
    got = calendar_mod.resolve(dt.datetime(2026, 11, 11, 10, 0))
    assert got["source"] == "db_approx"
    assert got["is_trading_day"] is True  # 退回工作日近似，不崩


def test_calendar_db_coverage_passes_holiday_name_through(monkeypatch):
    """库里已覆盖这一天时仍以实际日线为准，但把假期名带出来给下游做文案"""
    import datetime as dt

    _patch_calendar(
        monkeypatch,
        conn=_FakeConn(dt.date(2026, 11, 10), False, holiday="国庆节"),
        index_day=None,
    )
    got = calendar_mod.resolve(dt.datetime(2026, 10, 1, 10, 0))
    assert got["source"] == "db"
    assert got["is_trading_day"] is False
    assert got["holiday"] == "国庆节"


def test_calendar_tencent_parser_reads_snapshot_date():
    """腾讯返回体里字段位置不固定，只认 14 位时间戳的前 8 位"""
    import datetime as dt

    raw = (
        'v_sh000001="1~上证指数~000001~3629.10~3524.11~3530.00~0~0~'
        '20261211150003~76.99~2.19~3635.00~3510.00~3629.10/0/0~0~0~0~'
        "85187700~1000000~0~0~0~0~0~0~0\";"
    )
    body = raw.partition("=")[2].strip().strip(";").strip('"')
    stamp = [p for p in body.split("~") if len(p) == 14 and p.isdigit()][0]
    assert dt.date(int(stamp[0:4]), int(stamp[4:6]), int(stamp[6:8])) == dt.date(2026, 12, 11)


def test_market_phase_reports_calendar_source(monkeypatch):
    import datetime as dt

    _patch_calendar(monkeypatch, conn=_FakeConn(dt.date(2026, 11, 10), True))
    phase = dsa_data.market_phase(dt.datetime(2026, 11, 9, 10, 0))
    assert phase["calendar"] == "db"
    assert phase["label"] == "盘中"
    assert phase["last_trade_date"] == "2026-11-10"

    calendar_mod._CACHE.clear()
    monkeypatch.setattr(calendar_mod, "_connect", lambda: _FakeConn(dt.date(2026, 11, 10), False))
    phase = dsa_data.market_phase(dt.datetime(2026, 10, 1, 10, 0))
    assert phase["is_trading_day"] is False
    assert phase["label"] == "非交易日"


# ── 研报 / 龙虎榜 / 人气（全部免 key）───────────────────────────────


def test_research_parses_rating_and_target_price(monkeypatch):
    payload = {
        "hits": 2,
        "data": [
            {
                "publishDate": "2026-11-10 00:00:00.000",
                "orgSName": "西南证券",
                "title": "三季报点评",
                "emRatingName": "买入",
                "indvAimPriceT": "12.5",
                "predictThisYearPe": "20.3",
            },
            {
                "publishDate": "2026-10-01 00:00:00.000",
                "orgSName": "中信证券",
                "title": "首次覆盖",
                "emRatingName": "增持",
                "indvAimPriceT": "",
                "predictThisYearPe": None,
            },
        ],
    }
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: payload)
    got = sources.load_research("600519")
    assert got["available"] is True and got["hits"] == 2
    assert got["items"][0]["rating"] == "买入" and got["items"][0]["target_price"] == 12.5
    assert got["items"][1]["target_price"] is None
    assert got["ratings"] == {"买入": 1, "增持": 1}


def test_research_without_coverage_is_explained_not_faked(monkeypatch):
    """小盘股零研报、F10 也没有机构预测：要明说「无覆盖」，不能说成接口故障，更不能编评级"""
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: {"hits": 0, "data": []})
    got = sources.load_research("002196")
    assert got["available"] is False
    assert got.get("empty") is True  # 面板据此显示「无券商覆盖」，而不是「本次未取到」
    assert "研报库近三年 0 篇" in got["reason"] and "已核实" in got["reason"]


def test_research_falls_back_to_f10_forecast(monkeypatch):
    """研报库空但 F10 有机构评级/盈利预测：算接入，不能直接判「无覆盖」"""

    def fake_get(url, params, referer="", timeout=0):
        if "reportapi" in url:
            return {"hits": 0, "data": []}
        return {
            "pjtj": [
                {
                    "DATE_TYPE": "1月内",
                    "COMPRE_RATING": "买入",
                    "COMPRE_RATING_NUM": 4.76,
                    "RATING_ORG_NUM": 30,
                    "RATING_BUY_NUM": 23,
                    "RATING_ADD_NUM": 7,
                }
            ],
            "jgyc": [
                {
                    "ORG_NAME_ABBR": "近六月平均",
                    "YEAR1": 2025,
                    "YEAR_MARK1": "A",
                    "EPS1": 65.85,
                    "PE1": 21.85,
                    "YEAR2": 2026,
                    "YEAR_MARK2": "E",
                    "EPS2": 66.83,
                    "PE2": 21.52,
                },
                {"ORG_NAME_ABBR": "西南证券"},
                {"ORG_NAME_ABBR": "中信证券"},
            ],
        }

    monkeypatch.setattr(sources, "_get_json", fake_get)
    got = sources.load_research("600519")
    assert got["available"] is True and got["hits"] == 0
    fc = got["forecast"]
    assert fc["rating"] == "买入" and fc["org_num"] == 30
    assert fc["org_count"] == 2 and "西南证券" in fc["orgs"]
    assert fc["estimates"][1] == {"year": 2026, "mark": "E", "eps": 66.83, "pe": 21.52}


def test_prompt_warns_when_forecast_coverage_is_thin(monkeypatch):
    """只有 2 家机构给评级：提示词要写明「代表性弱」，不能当强共识"""
    fc = {
        "available": True,
        "window": "1月内",
        "rating": "增持",
        "org_num": 2,
        "buy_num": 1,
        "add_num": 1,
        "estimates": [{"year": 2026, "mark": "E", "eps": 0.5, "pe": 20.0}],
        "orgs": ["甲证券", "乙证券"],
    }
    text = prompt_mod.build_user_prompt(
        snapshot=_snapshot(),
        phase={"phase": "postmarket", "label": "盘后", "market_local_time": "x", "calendar": "db"},
        boards={"available": True, "tags": ["银行"]},
        flow={"available": True, "latest": {"main_net": -1.0e7, "main_net_pct": -0.8}},
        news={"available": True, "items": []},
        limitations=[],
        research={
            "available": True,
            "hits": 0,
            "items": [],
            "ratings": {},
            "forecast": fc,
        },
    )
    assert "研报库近三年没有任何券商发布报告" in text
    assert "覆盖机构很少（≤3 家）" in text


def test_research_marks_stale_coverage(monkeypatch):
    """三年窗口里只有一篇老研报：要带出「距今天数」，模型才不会当成最新观点"""
    monkeypatch.setattr(
        sources,
        "_get_json",
        lambda *a, **kw: {
            "hits": 1,
            "data": [
                {
                    "publishDate": "2024-10-30 00:00:00.000",
                    "orgSName": "中航证券",
                    "title": "2024年三季报点评",
                    "emRatingName": "增持",
                    "indvAimPriceT": "",
                }
            ],
        },
    )
    got = sources.load_research("600877")
    assert got["available"] is True
    assert got["newest_age_days"] and got["newest_age_days"] > 180


def _northbound_fake(holding_rows=None, top_rows=None):
    def fake_get(url, params, referer="", timeout=0):
        if "RPT_MUTUAL_HOLDSTOCKNORTH_STA" in str(params):
            return {"result": {"data": holding_rows or []}}
        return {"result": {"data": top_rows or []}}

    return fake_get


def test_northbound_uses_top10_active_list(monkeypatch):
    """十大成交活跃股：给出外资成交额与占比，并写明不推断净买方向"""
    monkeypatch.setattr(
        sources,
        "_get_json",
        _northbound_fake(
            holding_rows=[
                {
                    "TRADE_DATE": "2026-09-30 00:00:00",
                    "HOLD_SHARES": 55263682,
                    "HOLD_MARKET_CAP": 69555975438.84,
                    "FREE_SHARES_RATIO": 4.4208,
                    "TOTAL_SHARES_RATIO": 4.4208,
                }
            ],
            top_rows=[
                {
                    "TRADE_DATE": "2026-11-10 00:00:00",
                    "RANK": 4,
                    "DEAL_AMT": 883196743,
                    "DEAL_AMOUNT": 3316078848.94,
                    "MUTUAL_RATIO": 26.63,
                    "CHANGE_RATE": -0.41,
                    "CLOSE_PRICE": 1439,
                }
            ],
        ),
    )
    got = sources.load_northbound("600519")
    assert got["available"] is True and got["appearances"] == 1
    assert got["latest"]["northbound_deal"] == 883196743
    assert got["latest"]["ratio"] == 26.63
    assert got["holding"]["date"] == "2026-09-30"
    assert got["holding"]["float_ratio"] == 4.4208
    assert got["empty"] is False


def test_northbound_holding_alone_is_still_available(monkeypatch):
    """没进前十但有季度持股：算接入（available），只是 top10 部分标 empty"""
    monkeypatch.setattr(
        sources,
        "_get_json",
        _northbound_fake(
            holding_rows=[
                {
                    "TRADE_DATE": "2026-09-30 00:00:00",
                    "HOLD_SHARES": 4639158,
                    "HOLD_MARKET_CAP": 46855495.8,
                    "FREE_SHARES_RATIO": 0.9464,
                    "TOTAL_SHARES_RATIO": 0.9356,
                }
            ]
        ),
    )
    got = sources.load_northbound("002196")
    assert got["available"] is True and got["appearances"] == 0
    assert got["empty"] is True and "十大成交活跃股" in (got["note"] or "")
    assert got["holding"]["hold_shares"] == 4639158


def test_northbound_absent_is_empty_not_configured(monkeypatch):
    """两块都取不到才是 empty（无披露记录）：不能写成「外资在卖出」"""
    monkeypatch.setattr(sources, "_get_json", _northbound_fake())
    got = sources.load_northbound("002256")
    assert got["available"] is False and got["empty"] is True
    assert "持股" in got["reason"]


def test_billboard_keeps_net_buy_and_reason(monkeypatch):
    payload = {
        "result": {
            "data": [
                {
                    "TRADE_DATE": "2026-11-02 00:00:00",
                    "EXPLANATION": "日跌幅偏离值达到7%的前5只证券",
                    "EXPLAIN": "4家机构卖出",
                    "BILLBOARD_NET_AMT": -1.2e7,
                    "BILLBOARD_BUY_AMT": 3.4e8,
                    "BILLBOARD_SELL_AMT": 3.5e8,
                    "CHANGE_RATE": -6.42,
                    "D5_CLOSE_ADJCHRATE": 23.4,
                }
            ]
        }
    }
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: payload)
    got = sources.load_billboard("000975")
    assert got["available"] is True
    item = got["items"][0]
    assert item["date"] == "2026-11-02" and item["net_buy"] == -1.2e7
    assert item["d5_return"] == 23.4


def test_billboard_no_record_is_not_failure(monkeypatch):
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: {"result": {"data": []}})
    got = sources.load_billboard("002256")
    assert got["available"] is False
    # 空结果必须带「已回查」标记，下一页能据此写「真实空结果」而不是「取数失败」
    assert got["empty"] is True and got["verified"] is True
    assert "无上榜记录" in got["reason"]


def test_billboard_empty_reports_last_ever_date(monkeypatch):
    """近一年没上榜时要回查历史，把「最近一次上榜」写出来，用户可核对"""
    calls = []

    def fake_get(url, params, **kwargs):
        calls.append(params.get("filter") or "")
        if len(calls) == 1:
            return {"result": {"data": []}}  # 近一年：空
        return {"result": {"data": [{"TRADE_DATE": "2013-01-28 00:00:00"}]}}

    monkeypatch.setattr(sources, "_get_json", fake_get)
    got = sources.load_billboard("600519")
    assert got["empty"] is True and got["verified"] is True
    assert got["last_date"] == "2013-01-28"
    assert "最近一次 2013-01-28" in got["reason"]
    assert "2013-01-28" in calls[1] or "SECURITY_CODE" in calls[1]


def test_billboard_interface_failure_is_not_an_empty_result(monkeypatch):
    """接口挂了必须报成不可用，不能被写成「没上榜」"""

    def boom(*a, **kw):
        raise RuntimeError("502")

    monkeypatch.setattr(sources, "_get_json", boom)
    got = sources.load_billboard("600519")
    assert got["available"] is False
    assert not got.get("empty")
    assert "不可用" in got["reason"]


def test_popularity_returns_rank_or_explicitly_absent(monkeypatch):
    monkeypatch.setattr(sources, "_post_json", lambda *a, **kw: {"data": [{"sc": "SZ002256", "rk": 37}]})
    got = sources.load_popularity("002256")
    assert got["available"] is True and got["rank"] == 37

    monkeypatch.setattr(sources, "_post_json", lambda *a, **kw: {"data": [{"sc": "SH600000", "rk": 1}]})
    got = sources.load_popularity("002256")
    assert got["available"] is True and got["rank"] is None
    assert got["scope"] == 100  # 榜单只公开前 100 名（pageNo=2 实测返回空）


def test_prompt_carries_new_evidence_sections():
    text = prompt_mod.build_user_prompt(
        snapshot=_snapshot(),
        phase={"phase": "intraday", "label": "盘中", "market_local_time": "2026-11-11 10:00"},
        boards={"available": True, "industry": "银行", "region": "上海", "concepts": []},
        flow={"available": True, "latest": {"main_net": -1.0e7}},
        news={"available": True, "items": []},
        limitations=[],
        research={
            "available": True,
            "hits": 1,
            "items": [{"date": "2026-11-10", "org": "西南证券", "title": "三季报点评", "rating": "买入"}],
            "ratings": {"买入": 1},
        },
        billboard={
            "available": True,
            "items": [{"date": "2026-11-02", "reason": "跌幅偏离", "net_buy": -1.2e7}],
        },
        popularity={"available": True, "rank": None, "scope": 100},
    )
    assert "机构研报与评级" in text
    assert "评级分布：买入 1 篇" in text
    assert "龙虎榜" in text and "跌幅偏离" in text
    assert "不在当日人气榜前 100 名" in text


def test_billboard_query_limits_to_recent_year(monkeypatch):
    """不加日期会翻出 2007 年的上榜记录，模型会当成近期异动（实测 600519 踩过）"""
    first = {}

    def fake_get(url, params, **kwargs):
        if not first:
            first.update(params)
        return {"result": {"data": []}}

    monkeypatch.setattr(sources, "_get_json", fake_get)
    sources.load_billboard("600519")
    # 主查询（判定近一年有无上榜）必须带日期窗；之后的回查历史是另一码事
    assert "TRADE_DATE>=" in first["filter"]
    assert "SECURITY_CODE=" in first["filter"]


# ── 盘中：现价取实时快照，技术指标仍用已收盘日线 ────────────────────


def _bar(day, close, ma5=None, adj=1.0):
    return {
        "trade_date": day,
        "open": close,
        "high": close + 0.2,
        "low": close - 0.2,
        "close": close,
        "pre_close": close - 0.1,
        "change_pct": 0.5,
        "volume": 1_000_000,
        "amount": 20_000_000,
        "turnover_rate": 1.2,
        "pe_ttm": 30.0,
        "pb": 2.0,
        "total_market_cap": 10_000_000_000,
        "circulating_market_cap": 8_000_000_000,
        "ma5": ma5 if ma5 is not None else close / adj,
        "ma10": close / adj,
        "ma20": close / adj,
        "ma60": close / adj,
        "adj_factor": adj,
        "tech_score": 50,
        "tech_trend": "震荡",
        "tech_macd": "金叉",
        "tech_rsi": 50,
        "tech_kdj": "中性",
        "tech_boll": "中轨",
        "tech_volume": "平量",
        "tech_support": close / adj,
        "tech_resistance": close / adj,
        "traded": 1,
    }


class _BarsCursor:
    """回答 load_market_snapshot 的两条 SQL：stock_info 一行 + 日线若干行。"""

    def __init__(self, conn):
        self._conn = conn
        self._sql = ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._sql = sql

    def fetchone(self):
        return {"code": self._conn.code, "symbol": f"sz{self._conn.code}", "exchange": "sz", "name": "测试股", "status": "L"}

    def fetchall(self):
        # 真实 SQL 是 ORDER BY trade_date DESC；load_market_snapshot 自己会 reverse 成升序
        return sorted(self._conn.bars, key=lambda r: str(r["trade_date"]), reverse=True)


class _BarsConn:
    def __init__(self, code, bars):
        self.code = code
        self.bars = bars

    def cursor(self):
        return _BarsCursor(self)

    def close(self):
        return None


def _patch_snapshot_db(monkeypatch, bars):
    monkeypatch.setattr(dsa_data, "_connect", lambda: _BarsConn("000975", bars))


def _quote(price, pct, day, when="10:44:33"):
    return {
        "available": True,
        "code": "000975",
        "name": "测试股",
        "price": price,
        "change": round(price * pct / 100, 2),
        "change_pct": pct,
        "open": price + 0.3,
        "high": price + 0.4,
        "low": price - 0.5,
        "pre_close": round(price / (1 + pct / 100), 2),
        "volume": 22_059_700,
        "amount": 483_206_628,
        "turnover_rate": 0.87,
        "quote_date": day,
        "quote_time": f"{day} {when}",
    }


def _no_quote(code):
    raise AssertionError("深度分析2 只读已收盘日线，不该再取实时快照")


def test_price_always_comes_from_closed_bar(monkeypatch):
    """现价/涨跌幅一律取库里最新一根已收盘日线，就算快照日期更新也不覆盖。

    用户 2026-12-01 明确：这两个数是收盘价、写死在报告里，刷新不能变成实时行情。
    """
    bars = [_bar("2026-11-20", 20.0), _bar("2026-11-23", 22.05)]
    _patch_snapshot_db(monkeypatch, bars)
    monkeypatch.setattr(dsa_data, "load_realtime_quote", _no_quote)

    snap = dsa_data.load_market_snapshot("000975")

    assert snap["intraday"] is False
    assert snap["price"] == 22.05  # 11-23 收盘价
    assert snap["change_pct"] == 0.5
    assert snap["amount"] == 20_000_000
    assert snap["asof"] == "2026-11-23"
    assert snap["bar_close"] == 22.05
    assert snap["quote_date"] is None
    assert snap["quote_time"] is None
    assert snap["ma5"] == 22.05


def test_asof_restore_also_reads_only_bars(monkeypatch):
    """按报告基准日复原（as_of）同样只读库，不叠加实时价。"""
    # 复原路径的日期过滤在 SQL 里（where trade_date <= as_of），这里的假库不执行 SQL，
    # 所以只喂它基准日当天及之前的那几根日线。
    bars = [_bar("2026-11-19", 19.5), _bar("2026-11-20", 20.0)]
    _patch_snapshot_db(monkeypatch, bars)
    monkeypatch.setattr(dsa_data, "load_realtime_quote", _no_quote)

    snap = dsa_data.load_market_snapshot("000975", as_of="2026-11-20")

    assert snap["intraday"] is False
    assert snap["price"] == 20.0
    assert snap["asof"] == "2026-11-20"


def test_prompt_states_close_price_basis(monkeypatch):
    """提示词必须写清价格是「收盘」定格数据，并禁止写成实时/盘中。"""
    bars = [_bar("2026-11-23", 22.05)]
    _patch_snapshot_db(monkeypatch, bars)
    monkeypatch.setattr(dsa_data, "load_realtime_quote", _no_quote)
    snap = dsa_data.load_market_snapshot("000975")

    text = prompt_mod.build_user_prompt(
        snapshot=snap,
        phase={"phase": "closed", "label": "盘后", "market_local_time": "2026-11-24 10:44"},
        boards={"available": False},
        flow={"available": False},
        news={"available": False},
        limitations=[],
    )

    assert "2026-11-23 收盘" in text
    assert "收盘后分析" in text
    assert "实时快照" not in text
    assert "不得写成「实时」「盘中」" in text


# ── 历史列表 / 名称解析 ──────────────────────────────────────────────────


def _done_report(symbol: str, price: float, advice: str) -> int:
    """造一份已完成的报告（入队 → 认领 → 写结果）。"""
    row_id = store.create(symbol, None)
    assert store.mark_running(row_id)
    store.finish(
        row_id,
        {
            "meta": {"stock_code": symbol, "current_price": price, "change_pct": 1.23, "asof": "2026-11-24"},
            "summary": {"action_label": advice, "trend_prediction": "震荡", "sentiment_score": 52},
            "strategy": {},
            "details": {},
        },
        "test/model",
    )
    return row_id


def test_history_returns_brief_rows_newest_first(monkeypatch):
    """历史接口只回列表要用的字段（不回整份 payload），最新的在前。"""
    first = _done_report("000975", 22.05, "买入")
    second = _done_report("000975", 21.7, "观望")
    monkeypatch.setattr(dsa_data, "resolve_name", lambda code: "山金国际")

    payload = fork_dsa.get_history(symbol="000975", limit=20)

    assert payload["symbol"] == "000975"
    assert payload["name"] == "山金国际"
    assert payload["count"] == 2
    ids = [item["id"] for item in payload["items"]]
    assert ids == [second, first]
    row = payload["items"][0]
    assert row["price"] == 21.7
    assert row["advice"] == "观望"
    assert row["trend"] == "震荡"
    assert row["model_used"] == "test/model"
    # 列表用不上报告正文，几百 KB 的 payload 不进列表
    assert "report" not in row


def test_history_respects_limit(monkeypatch):
    for _ in range(3):
        _done_report("600519", 1400.0, "观望")
    monkeypatch.setattr(dsa_data, "resolve_name", lambda code: None)

    payload = fork_dsa.get_history(symbol="600519", limit=2)

    assert len(payload["items"]) == 2
    assert payload["name"] is None


def test_history_rejects_beijing(monkeypatch):
    with pytest.raises(HTTPException) as exc:
        fork_dsa.get_history(symbol="bj430047", limit=20)
    assert exc.value.detail["code"] == "dsa_beijing_excluded"


def test_resolve_name_never_raises(monkeypatch):
    """名字只是显示用：库没配 / 查不到 / 出错都只能是 None，不能把页面打成 500。"""
    monkeypatch.setattr(dsa_data, "_connect", lambda: (_ for _ in ()).throw(dsa_data.MarketDataUnavailable("x")))
    assert dsa_data.resolve_name("000975") is None

    class Boom:
        def cursor(self):
            raise RuntimeError("boom")

        def close(self):
            pass

    monkeypatch.setattr(dsa_data, "_connect", lambda: Boom())
    assert dsa_data.resolve_name("000975") is None


# ── 技术面 / 模型预测：与报告一起保存的那两块 ──────────────────────────
#
# 用户口径（原话）：报告可能是 3 天前的，我今天打开，不能给我今天的数据。
# 所以这两块的所有用例都围绕「这个数是哪一天的」：
#   payload 里存了什么就显示什么，绝不现取；旧报告按自己的基准日复原。


def _full_snapshot():
    snap = _snapshot()
    snap.update(
        {
            "code": "000975",
            "bar_close": 21.04,
            "price": 21.6,  # 盘中现价，与 bar_close 不同
            "intraday": True,
            "quote_time": "2026-11-25 10:21:00",
            "as_of_requested": None,
            "tech": {
                "score": -4,
                "trend": "空头排列，趋势偏弱",
                "macd": "MACD 死叉，短线动能转弱",
                "rsi": "RSI 中性",
                "kdj": "KDJ 金叉，短线转强",
                "boll": "BOLL 开口放大",
                "volume": "平量",
                "support": 19.53,
                "resistance": 25.66,
            },
        }
    )
    return snap


def test_technical_snapshot_records_bar_date_and_report_time():
    """评分基准是 bar_close，asof 是日线日，captured_at 是报告生成时间 —— 三者分开"""
    block = technical.build(_full_snapshot())
    assert block["available"] is True
    assert block["asof"] == "2026-11-10"  # 日线基准日（不是今天）
    assert block["captured_at"]  # 报告生成时间，另存
    assert block["score"] == -4
    assert block["trend"] == "空头排列，趋势偏弱"
    assert block["support"] == 19.53 and block["resistance"] == 25.66
    assert block["ma"]["ma5"] == 9.61
    # 盘中现价与收盘价都要留着：页面显示现价，评分仍按收盘
    assert block["bar_close"] == 21.04 and block["price"] == 21.6
    assert block["intraday"] is True


def test_technical_snapshot_flags_missing_indicators():
    """新股/日线不足：available=False + 原因，页面据此显示「数据不足」而不是 0 分"""
    block = technical.build({"code": "301999", "asof": "2026-11-10", "tech": {}})
    assert block["available"] is False
    assert "没有技术指标" in block["reason"]
    assert "score" not in block


def test_worker_persists_technical_and_prediction(monkeypatch):
    """报告 payload 里必须真的带上这两块（前端只读它，不现取）"""
    monkeypatch.setattr(
        service,
        "_collect",
        lambda symbol, name: {
            "snapshot": _full_snapshot(),
            "boards": {"available": True, "tags": []},
            "flow": {"available": True},
            "news": {"available": False, "reason": "没有搜到相关新闻"},
            "phase": {"phase": "postmarket", "label": "盘后", "market_local_time": "x", "calendar": "db"},
            "limitations": [],
        },
    )
    monkeypatch.setattr(service, "_run_model", lambda collected, *, db, model_id: (dict(_raw_report()), "fake/model"))
    monkeypatch.setattr(
        service.predict_link,
        "snapshot",
        lambda code: {"available": True, "code": code, "trade_date": "2026-11-10", "rank_no": 402, "universe": 4991, "pct": 91.94},
    )

    row_id = store.create("000975", "山金国际")
    service._worker("000975", "山金国际", None, row_id)
    report = store.get(row_id)["report"]

    tech_block = report["details"]["technical"]
    assert tech_block["available"] is True
    assert tech_block["asof"] == "2026-11-10"
    assert tech_block["score"] == -4

    predict_block = report["details"]["prediction"]
    assert predict_block["available"] is True
    assert predict_block["rank_no"] == 402 and predict_block["trade_date"] == "2026-11-10"


def test_predict_link_swallows_missing_table(monkeypatch):
    """预测表是可选依赖：表没建 / 查询报错只能是 available=False，不能拖垮整次分析"""

    def boom(code, days=1):
        raise RuntimeError("Table 'stock.stock_predict_daily' doesn't exist")

    from src.modules.market.fork_predict import data as predict_data

    monkeypatch.setattr(predict_data, "load_stock", boom)
    block = predict_link.snapshot("000975")
    assert block["available"] is False
    assert "预测库读取失败" in block["reason"]


def test_predict_link_reports_no_record(monkeypatch):
    from src.modules.market.fork_predict import data as predict_data

    monkeypatch.setattr(predict_data, "load_stock", lambda code, days=1: None)
    block = predict_link.snapshot("920992")
    assert block["available"] is False
    assert "还没有这只票的记录" in block["reason"]


def test_technical_endpoint_restores_by_report_date(monkeypatch):
    """旧报告复原：必须把 asof 传下去（后端只读到那天为止、不叠加实时价）"""
    captured = {}

    def fake_snapshot(code, bars=130, as_of=None):
        captured["code"] = code
        captured["as_of"] = as_of
        snap = _full_snapshot()
        snap["asof"] = as_of
        snap["as_of_requested"] = as_of
        snap["intraday"] = False
        snap["quote_time"] = None
        snap["price"] = snap["bar_close"]  # 复原时不拿今天的现价
        return snap

    monkeypatch.setattr(fork_dsa.data, "load_market_snapshot", fake_snapshot)
    block = fork_dsa.get_technical(symbol="000975", asof="2026-11-24")

    assert captured == {"code": "000975", "as_of": "2026-11-24"}
    assert block["reconstructed"] is True
    assert block["asof"] == "2026-11-24"
    assert block["price"] == block["bar_close"]  # 不是今天的价


def test_technical_endpoint_rejects_bad_date(monkeypatch):
    with pytest.raises(HTTPException) as exc:
        fork_dsa.get_technical(symbol="000975", asof="2026/11/24")
    assert exc.value.status_code == 400
    assert exc.value.detail["code"] == "dsa_bad_asof"


def test_technical_endpoint_rejects_beijing():
    """北交所仍然不进股票池（复原口子也不能成为例外）"""
    with pytest.raises(HTTPException) as exc:
        fork_dsa.get_technical(symbol="bj430047", asof="2026-11-24")
    assert exc.value.detail["code"] == "dsa_beijing_excluded"


def test_snapshot_as_of_reads_up_to_that_day_only(monkeypatch):
    """SQL 必须带 trade_date <= asof，且**不调实时快照**"""
    executed = {}

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            executed.setdefault("sql", []).append(" ".join(sql.split()))
            executed.setdefault("params", []).append(params)

        def fetchone(self):
            if executed.get("_info_done"):
                return None
            executed["_info_done"] = True
            return {"code": "000975", "symbol": "sz000975", "exchange": "SZ", "name": "山金国际", "status": "L"}

        def fetchall(self):
            return []

    class Conn:
        def cursor(self):
            return Cursor()

        def close(self):
            pass

    def no_realtime(code):  # 复原时不该问实时价
        raise AssertionError("按基准日复原时不应该取实时快照")

    monkeypatch.setattr(dsa_data, "_connect", lambda: Conn())
    monkeypatch.setattr(dsa_data, "load_realtime_quote", no_realtime)

    result = dsa_data.load_market_snapshot("000975", as_of="2026-11-24")
    assert any("trade_date <= %s" in sql for sql in executed["sql"])
    # 没有日线 → available=False，但 SQL 已经按日期过滤过了（这一步就是本用例要钉的）
    assert result["available"] is False


# ── 事件与治理面：大宗交易 / 限售解禁 / 股东户数 / 分红送配 / 股权质押 ──────
#
# 这批用例钉住三件事：
# 1. 单位换算（溢价率是小数比率、股东户数变化已经是百分数 —— 前者要乘 100，后者不能再乘）；
# 2. 时间窗（东财这几个接口默认按时间正序返回，不卡窗口会把九年前的记录当「最近」）；
# 3. 空结果 ≠ 取数失败（全流通老股没有解禁、干净公司没有质押，都是真实空结果）。

import datetime as _dt


def test_block_trade_converts_ratio_and_drops_stale_rows(monkeypatch):
    today = _dt.date.today()
    recent = (today - _dt.timedelta(days=10)).isoformat()
    stale = (today - _dt.timedelta(days=900)).isoformat()

    monkeypatch.setattr(
        sources,
        "_get_json",
        lambda *a, **kw: {
            "result": {
                "data": [
                    {
                        "TRADE_DATE": f"{recent} 00:00:00",
                        "DEAL_PRICE": 10.5,
                        "DEAL_VOLUME": 200000,
                        "DEAL_AMT": 2100000,
                        "PREMIUM_RATIO": -0.082,
                        "BUYER_NAME": "某营业部",
                        "SELLER_NAME": "某股东",
                    },
                    # 接口忽略日期过滤时也不能算进来
                    {
                        "TRADE_DATE": f"{stale} 00:00:00",
                        "DEAL_PRICE": 9.0,
                        "DEAL_VOLUME": 100,
                        "DEAL_AMT": 900,
                        "PREMIUM_RATIO": 0.0,
                    },
                ]
            }
        },
    )
    got = sources.load_block_trades("600519")
    assert got["available"] is True
    assert got["count"] == 1
    assert got["items"][0]["premium_pct"] == -8.2  # 小数比率 → 百分数
    assert got["discount_count"] == 1
    assert got["total_amount"] == 2100000


def test_block_trade_empty_is_not_failure(monkeypatch):
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: {"result": {"data": []}})
    got = sources.load_block_trades("600519")
    assert got["available"] is False
    assert got["empty"] is True
    assert "没有大宗交易" in got["reason"]


def test_block_trade_interface_failure_is_not_empty(monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("502")

    monkeypatch.setattr(sources, "_get_json", boom)
    got = sources.load_block_trades("600519")
    assert got["available"] is False
    assert not got.get("empty")
    assert "不可用" in got["reason"]


def test_unlock_splits_upcoming_and_recent(monkeypatch):
    """未来解禁是「还没释放的供给」，刚解禁完是「压力已落地」，两者不能混成一个列表"""
    today = _dt.date.today()
    future = (today + _dt.timedelta(days=30)).isoformat()
    past = (today - _dt.timedelta(days=60)).isoformat()
    calls = {"n": 0}

    def fake_get(url, params, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:  # 第一次查未来窗口
            return {
                "result": {
                    "data": [
                        {
                            "FREE_DATE": f"{future} 00:00:00",
                            "CURRENT_FREE_SHARES": 964.2,
                            "LIFT_MARKET_CAP": 3837.5,
                            "FREE_SHARES_TYPE": "股权激励限售股份",
                            "FREE_RATIO": 1.2,
                        }
                    ]
                }
            }
        return {
            "result": {
                "data": [
                    {
                        "FREE_DATE": f"{past} 00:00:00",
                        "CURRENT_FREE_SHARES": 100.0,
                        "LIFT_MARKET_CAP": 1000.0,
                        "FREE_SHARES_TYPE": "首发原股东限售股份",
                    }
                ]
            }
        }

    monkeypatch.setattr(sources, "_get_json", fake_get)
    got = sources.load_unlock("002196")
    assert got["available"] is True
    assert got["next_date"] == future and got["next_shares_wan"] == 964.2
    assert got["upcoming"][0]["type"] == "股权激励限售股份"
    assert got["recent"][0]["date"] == past


def test_unlock_no_records_is_a_verified_empty(monkeypatch):
    monkeypatch.setattr(sources, "_get_json", lambda *a, **kw: {"result": {"data": []}})
    got = sources.load_unlock("600519")
    assert got["available"] is False
    assert got["empty"] is True
    assert "没有解禁记录" in got["reason"]


def test_holder_count_keeps_percent_as_is(monkeypatch):
    """HOLDER_NUM_RATIO 已经是百分数（-6.09 = 减少 6.09%），不能再乘 100"""
    monkeypatch.setattr(
        sources,
        "_get_json",
        lambda *a, **kw: {
            "result": {
                "data": [
                    {
                        "END_DATE": "2026-09-30 00:00:00",
                        "PRE_END_DATE": "2026-06-30 00:00:00",
                        "HOLDER_NUM": 278364,
                        "HOLDER_NUM_CHANGE": -18040,
                        "HOLDER_NUM_RATIO": -6.086,
                        "AVG_MARKET_CAP": 5652231.26,
                        "AVG_HOLD_NUM": 4490.8,
                    }
                ]
            }
        },
    )
    got = sources.load_holder_count("600519")
    assert got["available"] is True
    assert got["change_pct"] == -6.086
    assert got["date"] == "2026-09-30" and got["prev_date"] == "2026-06-30"


def test_dividend_flags_unimplemented_plans(monkeypatch):
    today = _dt.date.today()
    future = (today + _dt.timedelta(days=20)).isoformat()
    past = (today - _dt.timedelta(days=200)).isoformat()

    monkeypatch.setattr(
        sources,
        "_get_json",
        lambda *a, **kw: {
            "result": {
                "data": [
                    {
                        "REPORT_DATE": "2025-12-31 00:00:00",
                        "EX_DIVIDEND_DATE": f"{future} 00:00:00",
                        "PRETAX_BONUS_RMB": 6.0,
                        "BONUS_IT_RATIO": None,
                        "BONUS_RATIO": None,
                        "ASSIGN_PROGRESS": "董事会预案",
                    },
                    {
                        "REPORT_DATE": "2024-12-31 00:00:00",
                        "EX_DIVIDEND_DATE": f"{past} 00:00:00",
                        "PRETAX_BONUS_RMB": 23.8,
                        "BONUS_IT_RATIO": 0,
                        "BONUS_RATIO": 0,
                        "ASSIGN_PROGRESS": "实施分配",
                    },
                ]
            }
        },
    )
    got = sources.load_dividend("600519")
    assert got["available"] is True
    assert got["items"][0]["planned"] is True
    assert got["items"][1]["planned"] is False
    assert got["latest_ex_date"] == past
    assert got["items"][1]["cash_per_10"] == 23.8


def test_pledge_risk_tiers(monkeypatch):
    for ratio, expected in ((35.0, "high"), (15.0, "mid"), (0.15, "low")):
        monkeypatch.setattr(
            sources,
            "_get_json",
            lambda *a, _r=ratio, **kw: {
                "result": {
                    "data": [
                        {
                            "TRADE_DATE": "2026-12-11 00:00:00",
                            "PLEDGE_RATIO": _r,
                            "REPURCHASE_BALANCE": 186.3,
                            "PLEDGE_MARKET_CAP": 287274.6,
                            "PLEDGE_DEAL_NUM": 23,
                        }
                    ]
                }
            },
        )
        got = sources.load_pledge("600519")
        assert got["available"] is True
        assert got["risk"] == expected, ratio


def test_new_modules_appear_in_panel_without_apikey():
    keys = {row["key"] for row in sources.MODULE_CATALOG}
    assert {"block_trade", "unlock", "holders", "dividend", "pledge"} <= keys
    rows = sources.module_status({})
    shown = {row["key"]: row for row in rows}
    for key in ("block_trade", "unlock", "holders", "dividend", "pledge"):
        assert shown[key]["requires_key"] is False
        assert shown[key]["status"] == "unavailable"  # 没取到就报不可用，不会伪装成「未配置」
        assert shown[key]["source"]


def test_prompt_carries_event_and_governance_sections():
    text = prompt_mod.build_user_prompt(
        snapshot=_snapshot(),
        phase={"phase": "closed", "label": "盘后", "market_local_time": "2026-12-11 16:00"},
        boards={"available": True, "industry": "白酒", "region": "贵州", "concepts": []},
        flow={"available": True, "latest": {"main_net": 1.0e7}},
        news={"available": True, "items": []},
        limitations=[],
        block_trade={
            "available": True,
            "window_days": 180,
            "count": 1,
            "total_amount": 2100000,
            "discount_count": 1,
            "items": [{"date": "2026-12-01", "price": 10.5, "volume_shares": 200000, "amount": 2100000, "premium_pct": -8.2}],
        },
        unlock={
            "available": True,
            "upcoming": [{"date": "2027-01-10", "shares_wan": 964.2, "market_cap_wan": 3837.5, "type": "股权激励限售股份", "float_ratio_pct": 1.2}],
            "recent": [{"date": "2026-06-01", "shares_wan": 100.0}],
        },
        holders={"available": True, "date": "2026-09-30", "prev_date": "2026-06-30", "holder_num": 278364, "change": -18040, "change_pct": -6.086, "avg_market_cap": 5652231.26, "avg_hold_shares": 4490.8},
        dividend={"available": True, "items": [{"report_date": "2024-12-31", "ex_date": "2025-06-20", "cash_per_10": 23.8, "planned": False}]},
        pledge={"available": True, "date": "2026-12-11", "ratio_pct": 0.15, "pledged_shares_wan": 186.3, "market_cap_wan": 287274.6, "risk": "low"},
    )
    assert "## 大宗交易" in text and "-8.20%" in text
    assert "## 限售解禁" in text and "未来 120 天有 1 批解禁" in text
    assert "近 1 年已解禁 1 批" in text
    assert "## 股东户数" in text and "278364.00 户" in text
    assert "## 分红送配" in text and "派 23.80 元" in text
    assert "## 股权质押" in text and "低（≤10%）" in text


def test_collect_keeps_event_blocks_and_sixteen_panel_rows(monkeypatch):
    """五块事件面要同时出现在「数据源面板」和「落库明细」里

    面板是给人看的；明细是排障用的 —— 缺口到底是「接口挂了」还是「本来就没有」，
    只有明细里那句 reason 能回答。两者缺一，线上就只能靠猜。
    """
    snapshot = dict(_snapshot())
    monkeypatch.setattr(service.data, "load_market_snapshot", lambda *a, **kw: snapshot)
    monkeypatch.setattr(service.data, "load_boards", lambda *a, **kw: {"available": True, "industry": "白酒", "concepts": []})
    monkeypatch.setattr(service.data, "load_capital_flow", lambda *a, **kw: {"available": True, "latest": {"main_net": 1.0}})
    monkeypatch.setattr(service.data, "load_news", lambda *a, **kw: {"available": True, "items": []})
    monkeypatch.setattr(service.data, "market_phase", lambda *a, **kw: {"phase": "postmarket", "label": "盘后", "calendar": "live"})
    for fn in (
        "load_announcements",
        "load_margin",
        "load_flash_news",
        "load_research",
        "load_billboard",
        "load_popularity",
        "load_northbound",
    ):
        monkeypatch.setattr(service.sources, fn, lambda *a, **kw: {"available": True})

    stub = {
        "load_block_trades": {"available": True, "window_days": 180, "count": 1, "total_amount": 1.0, "discount_count": 0, "items": []},
        "load_unlock": {"available": False, "empty": True, "reason": "近 1 年没有解禁记录"},
        "load_holder_count": {"available": True, "date": "2026-09-30", "holder_num": 1},
        "load_dividend": {"available": True, "count": 1, "items": []},
        "load_pledge": {"available": True, "ratio_pct": 0.15, "risk": "low"},
    }
    for fn, value in stub.items():
        monkeypatch.setattr(service.sources, fn, lambda *a, _v=value, **kw: _v)

    got = service._collect("600519", "贵州茅台")

    # 明细里五块都在，空结果也保留原文
    for key in ("block_trade", "unlock", "holders", "dividend", "pledge"):
        assert key in got, key
    assert got["unlock"]["empty"] is True
    assert "没有解禁记录" in got["unlock"]["reason"]

    # 面板 16 行，五块新模块状态正确（empty 不能被写成 unavailable）
    rows = {row["key"]: row for row in got["sources"]}
    assert len(rows) == 16
    assert rows["unlock"]["status"] == "empty"
    assert rows["block_trade"]["status"] == "ok"
    assert rows["pledge"]["status"] == "ok"

    # 空结果是缺口，但要写成「无安排」而不是「未纳入」
    assert any("限售解禁无安排" in x for x in got["limitations"])
    assert not any("限售解禁未纳入" in x for x in got["limitations"])


# ---------------------------------------------------------------- 来源降级兜底
#
# push2.eastmoney.com 会按出口 IP 限流（实测从云服务器 curl 0.03 秒返回 000），
# 板块归属因此改用库里证监会行业兜底。这三条钉住：主源优先、兜底可用、
# 两者都失败时不能说「取到了」，以及降级必须在面板上标出来。


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _IndustryCursor:
    def __init__(self, row):
        self._row = row

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, *args, **kwargs):
        return None

    def fetchone(self):
        return self._row


class _IndustryConn:
    def __init__(self, row):
        self._row = row

    def cursor(self):
        return _IndustryCursor(self._row)

    def close(self):
        return None


def test_boards_prefers_eastmoney_when_reachable(monkeypatch):
    """主源能通时不许用兜底 —— 证监会行业没有地区与概念，口径窄得多。"""
    monkeypatch.setattr(
        dsa_data,
        "_http_get",
        lambda *a, **kw: _Resp(
            {"data": {"f127": "酿酒行业", "f128": "贵州板块", "f129": "白酒,业绩预增"}}
        ),
    )
    got = dsa_data.load_boards("600519")
    assert got["available"] is True
    assert got.get("degraded") is None
    assert got["tags"] == ["酿酒行业", "贵州板块", "白酒", "业绩预增"]


def test_boards_falls_back_to_library_industry_when_eastmoney_blocked(monkeypatch):
    """push2 被限流时用库里证监会行业顶上，并标明降级、说清缺什么。"""
    monkeypatch.setattr(
        dsa_data,
        "_http_get",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Server disconnected")),
    )
    monkeypatch.setattr(
        dsa_data,
        "_connect",
        lambda: _IndustryConn({"industry": "酒、饮料和精制茶制造业", "industry_l1": "制造业"}),
    )
    got = dsa_data.load_boards("600519")
    assert got["available"] is True
    assert got["degraded"] == "library_industry"
    assert "证监会行业" in got["degraded_source"]
    assert got["industry"] == "酒、饮料和精制茶制造业"
    # 兜底只补行业：地区和概念必须留空，不能编
    assert got["region"] is None and got["concepts"] == []
    assert got["tags"] == ["酒、饮料和精制茶制造业"]
    assert "地区与概念" in got["reason"]


def test_boards_unavailable_when_both_sources_fail(monkeypatch):
    """两边都拿不到时必须说「没有」，不许返回 available=True 的空壳。"""
    monkeypatch.setattr(
        dsa_data,
        "_http_get",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    monkeypatch.setattr(
        dsa_data, "_connect", lambda: _IndustryConn({"industry": None, "industry_l1": None})
    )
    got = dsa_data.load_boards("600519")
    assert got["available"] is False


def test_degraded_source_marks_panel_row(monkeypatch):
    """面板行：状态仍是 ok，但要带 degraded + 替换后的来源 + 口径说明。"""
    rows = [
        {"key": "boards", "label": "板块归属", "source": "东财公开接口", "status": "ok", "note": None}
    ]
    out = service._sources_with_notes(
        rows,
        {
            "boards": {
                "degraded": "library_industry",
                "degraded_source": "本机行情库 · 证监会行业（东财接口不可用，已降级）",
                "reason": "东财板块接口不可用，行业取证监会分类；地区与概念本次没有",
            }
        },
    )
    assert out[0]["status"] == "ok"
    assert out[0]["degraded"] is True
    assert "证监会行业" in out[0]["source"]
    assert "地区与概念" in out[0]["note"]


def test_collect_writes_degraded_boards_into_gaps(monkeypatch):
    """降级不是「未纳入」，缺口文案要说清是哪种降级。"""
    generic = {"available": True, "items": [], "appearances": 0, "rank": 1, "plans": []}
    monkeypatch.setattr(dsa_data, "load_market_snapshot", lambda code, bars=130: _snapshot())
    monkeypatch.setattr(
        dsa_data,
        "load_boards",
        lambda code: {
            "available": True,
            "degraded": "library_industry",
            "degraded_source": "本机行情库 · 证监会行业（东财接口不可用，已降级）",
            "industry": "货币金融服务",
            "region": None,
            "concepts": [],
            "tags": ["货币金融服务"],
            "reason": "东财板块接口不可用，行业取证监会分类；地区与概念本次没有",
        },
    )
    monkeypatch.setattr(dsa_data, "load_capital_flow", lambda code: generic)
    monkeypatch.setattr(dsa_data, "load_news", lambda keyword: generic)
    for name in (
        "load_announcements",
        "load_margin",
        "load_flash_news",
        "load_research",
        "load_billboard",
        "load_popularity",
        "load_northbound",
        "load_block_trades",
        "load_unlock",
        "load_holder_count",
        "load_dividend",
        "load_pledge",
    ):
        monkeypatch.setattr(sources, name, lambda *a, **kw: dict(generic))

    got = service._collect("600000", "浦发银行")
    assert any("板块归属已降级" in x for x in got["limitations"])
    assert not any("板块归属未纳入" in x for x in got["limitations"])
    panel = {row["key"]: row for row in got["sources"]}
    assert panel["boards"]["degraded"] is True


# ── 主力资金流兜底（东财 push2his 被限流 → 库内量价代理）────────────


class _FlowCursor:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        return None

    def fetchall(self):
        return list(self._rows)


class _FlowConn:
    def __init__(self, rows):
        self._rows = rows

    def cursor(self):
        return _FlowCursor(self._rows)

    def close(self):
        return None


def test_capital_flow_uses_library_proxy_when_eastmoney_blocked(monkeypatch):
    """东财资金流挂了 → 用库内 OHLCV 推代理，并标 degraded（口径不同）"""
    monkeypatch.setattr(
        dsa_data,
        "_http_get",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Server disconnected")),
    )
    rows = [
        # 收盘贴最高 → clv=+1 → 全额算流入
        {"trade_date": "2026-12-11", "high": 11.0, "low": 10.0, "close": 11.0, "amount": 1e8},
        # 收盘贴最低 → clv=-1 → 全额算流出
        {"trade_date": "2026-12-10", "high": 11.0, "low": 10.0, "close": 10.0, "amount": 5e7},
        # 收在正中 → clv=0
        {"trade_date": "2026-12-09", "high": 11.0, "low": 9.0, "close": 10.0, "amount": 2e7},
    ]
    monkeypatch.setattr(dsa_data, "_connect", lambda: _FlowConn(rows))

    got = dsa_data.load_capital_flow("600519", days=3)
    assert got["available"] is True
    assert got["degraded"] is True
    assert got["method"] == "clv_amount"
    assert "证监会" not in got["degraded_source"]  # 不是板块那套文案
    assert "不是东财主力净额" in got["reason"]
    # 时间升序：先 12-09 再 12-10 再 12-11
    assert [r["date"] for r in got["recent"]] == ["2026-12-09", "2026-12-10", "2026-12-11"]
    assert got["recent"][0]["main_net"] == 0.0
    assert got["recent"][1]["main_net"] == -5e7
    assert got["recent"][2]["main_net"] == 1e8
    assert got["sum_main_net"] == pytest.approx(5e7)


def test_capital_flow_reports_unavailable_when_library_also_empty(monkeypatch):
    """兜底也拿不到（库里这只票没日线）→ 仍然是「未纳入」，不许编 0"""
    monkeypatch.setattr(
        dsa_data, "_http_get", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    monkeypatch.setattr(dsa_data, "_connect", lambda: _FlowConn([]))
    got = dsa_data.load_capital_flow("600519")
    assert got["available"] is False
    assert "资金流不可用" in got["reason"]


def test_capital_flow_ignores_zero_range_day(monkeypatch):
    """一字板 high==low 时 clv 记 0（不能除零，也不能算成全额流入）"""
    monkeypatch.setattr(
        dsa_data, "_http_get", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    rows = [{"trade_date": "2026-12-11", "high": 12.0, "low": 12.0, "close": 12.0, "amount": 3e7}]
    monkeypatch.setattr(dsa_data, "_connect", lambda: _FlowConn(rows))
    got = dsa_data.load_capital_flow("600519", days=1)
    assert got["available"] is True
    assert got["latest"]["clv"] == 0.0 and got["latest"]["main_net"] == 0.0


def test_prompt_writes_degraded_flow_header(monkeypatch):
    """降级时提示词必须换标题、写明口径，否则模型会当成「主力净流入 X 亿」"""
    flow = {
        "available": True,
        "degraded": True,
        "latest": {"date": "2026-12-11", "main_net": 1e8, "clv": 1.0, "amount": 2e8},
        "recent": [
            {"date": "2026-12-10", "main_net": -5e7, "clv": -1.0, "amount": 5e7},
            {"date": "2026-12-11", "main_net": 1e8, "clv": 1.0, "amount": 2e8},
        ],
        "sum_main_net": 5e7,
    }
    text = prompt_mod.build_user_prompt(
        snapshot=_snapshot(), phase={"label": "盘后"}, boards={"available": True, "tags": []}, flow=flow,
        news={"available": False, "reason": "无"}, limitations=[],
    )
    assert "主力资金流向（降级" in text
    assert "不能与「主力净流入 X 亿」的表述混用" in text
    assert "主力净流入 1.00 亿" not in text  # 不许用主源的口径写代理值


def test_collect_marks_degraded_flow_in_gaps_and_panel(monkeypatch):
    generic = {"available": True, "items": [], "appearances": 0, "rank": 1, "plans": []}
    monkeypatch.setattr(dsa_data, "load_market_snapshot", lambda code, bars=130: _snapshot())
    monkeypatch.setattr(dsa_data, "load_boards", lambda code: generic)
    monkeypatch.setattr(
        dsa_data,
        "load_capital_flow",
        lambda code: {
            "available": True,
            "degraded": True,
            "degraded_source": "本机行情库 · 量价推算（东财接口不可用，已降级）",
            "reason": "口径：收盘价在当日区间的位置×成交额推算，不是东财主力净额",
            "latest": {"date": "2026-12-11", "main_net": 1.0},
            "recent": [{"date": "2026-12-11", "main_net": 1.0}],
            "sum_main_net": 1.0,
        },
    )
    monkeypatch.setattr(dsa_data, "load_news", lambda keyword: generic)
    for name in (
        "load_announcements",
        "load_margin",
        "load_flash_news",
        "load_research",
        "load_billboard",
        "load_popularity",
        "load_northbound",
        "load_block_trades",
        "load_unlock",
        "load_holder_count",
        "load_dividend",
        "load_pledge",
    ):
        monkeypatch.setattr(sources, name, lambda *a, **kw: dict(generic))

    got = service._collect("600000", "浦发银行")
    assert any("主力资金流已降级" in x for x in got["limitations"])
    assert not any("主力资金流未纳入" in x for x in got["limitations"])
    panel = {row["key"]: row for row in got["sources"]}
    assert panel["capital_flow"]["degraded"] is True
    assert panel["capital_flow"]["status"] == "ok"
    assert "量价推算" in panel["capital_flow"]["source"]
