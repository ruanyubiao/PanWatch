"""条件探索：三条门槛 / 变异算子 / 接口默认值。

真实搜索要跑几小时、还要连 MySQL，这里只钉「会悄悄错掉、错了没人发现」的部分：

- 三条门槛的边界（p=60%、n=300、E=0 到底算不算过）；
- 变异算子必须真的改动规则，且 **OR 组不能追加条件**（AND 加一条是收紧，
  OR 加一条是放松，语义是反的）；
- 新条件名不能无限叠加 ``-v3-v4``；
- 接口的起始时间默认 2020-01-01（用户 2026-12-01 明确定的值）。
"""

from __future__ import annotations

import copy
import random

from src.modules.market.api.fork_explore import StartRequest
from src.modules.market.fork_screen import explore, mutate


# --------------------------------------------------------------- 三条门槛


def test_keepable_requires_all_three():
    assert explore.keepable(0.60, 300, 0.01) is True
    # 胜率差一点
    assert explore.keepable(0.5999, 300, 0.01) is False
    # 样本差一条
    assert explore.keepable(0.60, 299, 0.01) is False
    # 期望刚好 0（不赚不赔）不算过
    assert explore.keepable(0.60, 300, 0.0) is False
    # 没算出来
    assert explore.keepable(None, 300, 0.01) is False
    assert explore.keepable(0.60, None, 0.01) is False
    assert explore.keepable(0.60, 300, None) is False


# --------------------------------------------------------------- 变异算子


def _rule(*conditions: str) -> dict:
    return {
        "type": "group", "operator": "AND", "id": None,
        "children": [
            {"id": None, "type": "condition", "name": name, "params": {"min": 1.0, "max": 9.9}}
            for name in conditions
        ],
    }


def test_jitter_changes_a_numeric_param():
    rule = _rule("change_pct")
    rng = random.Random(7)
    mutated, text = mutate.mutate_jitter(copy.deepcopy(rule), rng)
    assert mutated is not None
    assert text.startswith("阈值")
    params = mutated["children"][0]["params"]
    assert (params["min"], params["max"]) != (1.0, 9.9)


def test_add_appends_only_to_and_group():
    rule = _rule("change_pct", "turnover_single")
    mutated, text = mutate.mutate_add(copy.deepcopy(rule), random.Random(3))
    assert mutated is not None and text.startswith("加条件")
    assert len(mutated["children"]) == 3

    or_rule = _rule("change_pct")
    or_rule["operator"] = "OR"
    mutated_or, _ = mutate.mutate_add(copy.deepcopy(or_rule), random.Random(3))
    assert mutated_or is None, "OR 组追加条件等于放松语义，必须拒绝"


def test_swap_replaces_one_condition_keeps_first():
    rule = _rule("change_pct", "turnover_single", "amount_single")
    mutated, text = mutate.mutate_swap(copy.deepcopy(rule), random.Random(11))
    assert mutated is not None and text.startswith("换因子")
    assert len(mutated["children"]) == 3
    # 第一条是立身之本，不允许被换掉
    assert mutated["children"][0]["name"] == "change_pct"


def test_name_for_does_not_stack_version_suffix():
    assert mutate.name_for("p11030829", set(), 3) == "p11030829-v3"
    assert mutate.name_for("p11030829-v3", set(), 4) == "p11030829-v4"
    assert mutate.name_for("空条件", set(), 1) == "空条件-v1"


# --------------------------------------------------------------- 接口默认


def test_start_request_defaults_to_analysis_floor():
    # 用户 2026-12-16：统一数据起点 analysis_floor = 2016-01-04（早于这条线的数据
    # 有制度断档：涨跌停口径、市值倒推、退市常态）。前端默认、评分服务默认、这里
    # 必须是同一个常量，否则「统一」就只是各自为政。
    from src.modules.market.fork_screen.floor import ANALYSIS_FLOOR_ISO

    payload = StartRequest()
    assert payload.start_date == ANALYSIS_FLOOR_ISO == "2016-01-04"
    assert payload.base_name is None
    assert payload.end_date is None


# ------------------------------------------------- 历史条件 → 保存为选股条件


def _log_row(**over):
    row = {
        "id": 9,
        "name": "p11030829-v3",
        "rule": {"operator": "AND", "children": [{"name": "change_pct"}]},
        "score": 201.7,
        "prob": 87.8,
        "avg_win": 24.27,
        "avg_loss": 9.28,
        "expct": 20.17,
        "n_signals": 736,
    }
    row.update(over)
    return row


def test_save_history_item_copies_rule_and_score(monkeypatch):
    """保存要把规则 JSON 与四个数一起搬过去，且绝不覆盖同名条件。"""
    seen: dict[str, object] = {}

    def fake_save(name, request, *, overwrite, note, score, source=None, edited=False):
        seen.update(name=name, request=request, overwrite=overwrite, score=score)
        return {"name": name}

    def fake_set_score(name, score, prob=None, **metrics):
        seen["set_score"] = {"name": name, "score": score, "prob": prob, **metrics}
        return {"name": name}

    monkeypatch.setattr(explore, "read_log", lambda log_id: _log_row(id=log_id))
    monkeypatch.setattr(explore.presets, "save", fake_save)
    monkeypatch.setattr(explore.presets, "set_score", fake_set_score)

    out = explore.save_as_preset(9)

    assert seen["name"] == "p11030829-v3"
    assert seen["request"] == _log_row()["rule"]
    assert seen["overwrite"] is False  # 同名就报错，不静默替换
    assert seen["score"] == 201.7
    assert seen["set_score"] == {
        "name": "p11030829-v3",
        "score": 201.7,
        "prob": 87.8,
        "avg_win": 24.27,
        "avg_loss": 9.28,
        "expectancy": 20.17,
        "signals": 736,
    }
    assert out["score"] == 201.7


def test_save_history_item_rejects_duplicate_name(monkeypatch):
    def boom(*args, **kwargs):
        raise explore.presets.PresetExists("已存在同名的条件「p11030829-v3」")

    monkeypatch.setattr(explore, "read_log", lambda log_id: _log_row(id=log_id))
    monkeypatch.setattr(explore.presets, "save", boom)

    try:
        explore.save_as_preset(9)
    except explore.ExploreError as exc:
        assert "已存在同名条件" in str(exc)
    else:  # pragma: no cover - 走到这里说明覆盖了别人的条件
        raise AssertionError("同名条件必须报错，不能覆盖")


def test_save_history_item_rejects_missing_row(monkeypatch):
    monkeypatch.setattr(explore, "read_log", lambda log_id: None)
    try:
        explore.save_as_preset(404)
    except explore.ExploreError as exc:
        assert "404" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("读不到那一条就该报错")


def test_save_history_item_rejects_empty_rule(monkeypatch):
    monkeypatch.setattr(explore, "read_log", lambda log_id: _log_row(id=log_id, rule={}))
    try:
        explore.save_as_preset(9)
    except explore.ExploreError as exc:
        assert "没有可保存的规则" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("空规则不该存进条件库")


# ------------------------------------------------- 会话收尾（2026-12-02 线上事故）

class _FakeCursor:
    def __init__(self) -> None:
        self.sql: list[str] = []
        self.params: tuple | None = None

    def execute(self, sql, params=None):  # noqa: ANN001 - 仿 DB-API
        self.sql.append(sql)
        self.params = params

    def __enter__(self):
        return self

    def __exit__(self, *exc):  # noqa: ANN002
        return False


class _FakeConn:
    def __init__(self) -> None:
        self.cur = _FakeCursor()

    def cursor(self):
        return self.cur

    def __enter__(self):
        return self

    def __exit__(self, *exc):  # noqa: ANN002
        return False


def test_finish_marks_running_session_stopped(monkeypatch):
    """worker 自己退出时必须把 status 改成 stopped。

    线上事故：基础条件已经变异不出新条件时，worker 只写了 message 就 break，
    status 还停在 running —— 页面永远显示「搜索中」，start() 又以「已有一条在跑」
    拒绝新搜索，等于整台机器卡死而实际没有任何进程。
    """
    conn = _FakeConn()
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    monkeypatch.setattr(explore, "_connect", lambda: conn)

    explore.finish(7, "搜索结束")

    sql = conn.cur.sql[0]
    params = conn.cur.params
    assert params is not None
    assert "set status = %s" in sql
    assert "stopped_at = %s" in sql
    # 幂等靠这条 where：用户已点停止（status 已经是 stopped）时不能再写一次
    assert "status = 'running'" in sql
    assert params[0] == "stopped"
    assert params[1] is not None          # stopped_at 有值
    assert params[-2] == "搜索结束"
    assert params[-1] == 7


def test_finish_can_mark_failed(monkeypatch):
    conn = _FakeConn()
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    monkeypatch.setattr(explore, "_connect", lambda: conn)

    explore.finish(8, "内存超限", status="failed")

    params = conn.cur.params
    assert params is not None
    assert params[0] == "failed"


# ------------------------------------------------- 历史条件排序（2026-12-02 第 2 条）

def test_order_by_clause_defaults_to_newest_first():
    # 不传 sort = 新的在上（id 倒序），和加排序之前的行为一致
    assert explore.order_by_clause(None) == "id desc"
    assert explore.order_by_clause("") == "id desc"
    assert explore.order_by_clause("   ") == "id desc"


def test_order_by_clause_maps_frontend_keys_to_columns():
    assert explore.order_by_clause("score", "desc") == "score is null, score desc, id desc"
    assert explore.order_by_clause("prob", "asc") == "prob is null, prob asc, id desc"
    # 期望在库里叫 expct，样本叫 n_signals —— 这两个最容易写错
    assert "expct" in explore.order_by_clause("expect", "desc")
    assert "n_signals" in explore.order_by_clause("samples", "desc")


def test_order_by_clause_never_interpolates_unknown_input():
    # 排序键是白名单：注入串一律退回默认，不会进 SQL
    assert explore.order_by_clause("score; drop table x") == "id desc"
    assert explore.order_by_clause("id") == "id desc"          # id 不在白名单（用 created）
    # 方向只认 asc，其余都当 desc（不会把用户串拼进去）
    assert explore.order_by_clause("score", "asc; --") == "score is null, score desc, id desc"


def test_order_by_clause_keeps_id_as_second_key():
    # 同分的行必须靠第二键稳定，否则翻页会重复/漏行
    for key in ("score", "prob", "created", "result"):
        assert explore.order_by_clause(key, "desc").endswith(", id desc")


# --------------------------------- 起点 2000-01-01 带来的面板上限（2026-12-03 第 4 条）

def test_sampling_every_keeps_one_day_when_window_is_short():
    from src.modules.market.fork_screen import scoring

    assert scoring.sampling_every(500) == 1
    assert scoring.sampling_every(1800) == 1


def test_sampling_every_thins_long_windows():
    from src.modules.market.fork_screen import scoring

    # 2000 起约 6300 个交易日：窗口再长也不超过 1800 个评分日（内存上限）
    step = scoring.sampling_every(6300)
    assert step == 4
    assert len(range(6300)) // step <= scoring.MAX_SCORING_DAYS + 1
    # 调用方给的 every 更大时以调用方为准（手工抽稀更狠不会被压回去）
    assert scoring.sampling_every(6300, every=10) == 10


def test_panel_start_index_clips_only_overlong_windows():
    from src.modules.market.fork_screen import scoring

    assert scoring.panel_start_index(1200) == 0          # 不需要裁
    assert scoring.panel_start_index(1800) == 0          # 正好等于上限，不裁
    # 6300 天 → 从第 4500 天开始，保留最近 1800 天
    assert scoring.panel_start_index(6300) == 6300 - scoring.MAX_PANEL_DAYS
    assert scoring.MAX_PANEL_DAYS == 1800


# ------------------------------------- 历史条件带规则 JSON（2026-12-03 名字列 tooltip）

class _HistoryCursor:
    """history() 的假游标：第一句 count(*)，第二句取一页行。"""

    def __init__(self, total: int, rows: list[dict]) -> None:
        self._total = total
        self._rows = rows
        self.sql: list[str] = []

    def execute(self, sql, params=None):  # noqa: ANN001 - 仿 DB-API
        self.sql.append(sql)

    def fetchone(self):
        return {"n": self._total}

    def fetchall(self):
        return self._rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):  # noqa: ANN002
        return False


class _HistoryConn:
    def __init__(self, cursor: _HistoryCursor) -> None:
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def __enter__(self):
        return self

    def __exit__(self, *exc):  # noqa: ANN002
        return False


def _history_row(**over):
    row = {
        "id": 9, "session_id": 1, "name": "p11030829-v3", "parent": "p11030829",
        "op": "阈值 min: 1 → 1.5",
        # JSON 列在驱动里可能回成字符串，必须也能解析
        "rule": '{"type": "group", "operator": "AND", "children": []}',
        "score": 201.7, "prob": 87.8, "avg_win": 24.27, "avg_loss": 9.28,
        "expct": 20.17, "n_signals": 736, "kept": 1, "reason": "合格",
        "created_at": None,
    }
    row.update(over)
    return row


def test_history_carries_rule_and_eval_scope_for_tooltip(monkeypatch):
    """「历史条件」的名字列 tooltip = 规则预览，所以每行必须带规则 + 执行口径。

    口径值（30 个交易日 / 四个市场 / 不含 ST）只允许有一份，就在 explore 里；
    前端拿到这三个值再自己拼文案 —— 前端不许写死 30，后端也不许拼中文。
    """
    cursor = _HistoryCursor(1, [_history_row()])
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    monkeypatch.setattr(explore, "_connect", lambda: _HistoryConn(cursor))

    page = explore.history(page=1, size=20)

    item = page["items"][0]
    assert item["rule"] == {"type": "group", "operator": "AND", "children": []}
    assert item["trading_days"] == explore.EVAL_TRADING_DAYS == 30
    assert item["markets"] == ["sh", "sz", "cyb", "kcb"]
    assert item["include_st"] is False
    # select 里必须真的有 rule 这一列 —— 忘了选，tooltip 会静默退化成名字
    assert " rule," in cursor.sql[1]


def test_history_rule_that_cannot_be_parsed_degrades_to_none(monkeypatch):
    """一条坏数据只该让那一格退回名字，不能让整页表格炸掉。"""
    cursor = _HistoryCursor(2, [
        _history_row(id=9, rule="{not json"),
        _history_row(id=8, rule=None),
    ])
    monkeypatch.setattr(explore, "ensure_schema", lambda: None)
    monkeypatch.setattr(explore, "_connect", lambda: _HistoryConn(cursor))

    items = explore.history(page=1, size=20)["items"]

    assert [row["rule"] for row in items] == [None, None]
