"""analysis_floor（统一数据起点 2016-01-04）+ 涨跌停按板块/日期分支（用户 2026-12-16）。"""

from __future__ import annotations

import datetime as _dt

import pytest

from src.modules.market.fork_screen import floor


def test_floor_value_and_clamp():
    assert floor.ANALYSIS_FLOOR_ISO == "2016-01-04"
    assert floor.floor_date() == _dt.date(2016, 1, 4)
    # 早于这条线的起点被抬上来（2000-01-01 那种「数据完整」的老理由不再成立）
    assert floor.clamp_start(None) == "2016-01-04"
    assert floor.clamp_start("") == "2016-01-04"
    assert floor.clamp_start("2000-01-01") == "2016-01-04"
    assert floor.clamp_start("2015-12-31") == "2016-01-04"
    # 晚于这条线的原样保留
    assert floor.clamp_start("2021-06-01") == "2021-06-01"
    # 解析不了的原样返回，让上层报错而不是悄悄替换
    assert floor.clamp_start("abc") == "abc"


def test_explore_default_is_the_floor():
    """条件探索接口的默认起点必须是同一个常量（否则「统一」只是各自为政）。"""
    from src.modules.market.api.fork_explore import StartRequest

    assert StartRequest().start_date == floor.ANALYSIS_FLOOR_ISO


def test_limit_pct_branches_by_board_and_day():
    from src.modules.market.fork_review import data as review_data

    # 主板 / ST
    assert review_data.limit_pct("600877", is_st=False) == 0.10
    assert review_data.limit_pct("600877", is_st=True) == 0.05
    # 科创板开板起就是 20%
    assert review_data.limit_pct("688111", is_st=False, day=_dt.date(2019, 7, 22)) == 0.20
    # 创业板：2020-08-24 前 10%，之后 20%
    assert review_data.limit_pct("300750", is_st=False, day=_dt.date(2020, 8, 21)) == 0.10
    assert review_data.limit_pct("300750", is_st=False, day=_dt.date(2020, 8, 24)) == 0.20
    assert review_data.limit_pct("300750", is_st=False) == 0.20
    # 创业板 ST 仍是 20%（ST 只压主板）
    assert review_data.limit_pct("300750", is_st=True, day=_dt.date(2021, 1, 4)) == 0.20


def test_board_state_uses_row_day():
    """历史行没有传 day 时按它自己的 trade_date 判 —— 2019 年创业板 10% 涨停要判成涨停。"""
    from src.modules.market.fork_review import data as review_data

    old_row = {"code": "300750", "pre_close": 10.0, "close": 11.0, "high": 11.0,
               "trade_date": _dt.date(2019, 5, 6)}
    # 2019 年创业板还是 10%：+10% 就是涨停
    assert review_data.board_state(old_row, is_st=False) == "up"
    # 同一天的 20% 口径（现在）就不是涨停 —— 分支确实生效
    new_row = dict(old_row, trade_date=_dt.date(2021, 5, 6))
    assert review_data.board_state(new_row, is_st=False) == ""
    # 显式传 day 优先于行内 trade_date
    assert review_data.board_state(old_row, is_st=False, day=_dt.date(2020, 8, 24)) == ""


class _NoCursor:
    """只够让「不用查库」的分支跑通：一旦去查 cursor 就崩，说明走了不该走的路。"""

    def __enter__(self):
        raise AssertionError("不该查库")

    def __exit__(self, *exc):
        return False


class _Conn:
    cursor_obj = _NoCursor()

    def cursor(self):
        return self.cursor_obj

    def close(self):
        return None


def test_resolve_asof_uses_latest_when_none(monkeypatch):
    from src.modules.market.fork_analog import service

    monkeypatch.setattr(service, "latest_trade_date", lambda: _dt.date(2026, 12, 11))
    assert service._resolve_asof(_Conn(), None) == _dt.date(2026, 12, 11)
    # 晚于库里最新一天 → 退回最新一天（不产生空窗口）
    assert service._resolve_asof(_Conn(), "2099-01-01") == _dt.date(2026, 12, 11)


def test_resolve_asof_rejects_bad_date(monkeypatch):
    from src.modules.market.fork_analog import service

    monkeypatch.setattr(service, "latest_trade_date", lambda: _dt.date(2026, 12, 11))
    with pytest.raises(service.AnalogError):
        service._resolve_asof(_Conn(), "not-a-date")
