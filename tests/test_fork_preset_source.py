"""条件的「来源」字段（用户 2026-12-05）。

用户问的是这三件事，用例就按这三条钉：

1. 手动保存 —— 在「新建条件」里从头写 → ``manual``；
2. 自动搜索 —— 搜索器产出（自动入库 / 历史条件一键保存）→ ``search``；
3. 自动搜索出来又被人工改过 —— 这**不是** ``manual``：出身仍是 ``search``，
   另外记一个 ``edited_at``。抹掉出身就再也看不出这条是不是搜索器刷出来的。

所以模型是「出身（source，不可改写）+ 人工改过时间（edited_at）」两个字段，
页面把两者合成三种显示：手动 / 搜索 / 搜索·改。
"""

from __future__ import annotations

import pytest

from src.modules.market.fork_screen import preset_store, presets


REQUEST = {
    "trading_days": 30,
    "markets": ["sh", "sz", "cyb", "kcb"],
    "include_st": False,
    "rule": {"type": "group", "id": "g-root", "operator": "AND", "children": []},
}


def test_manual_save_is_manual_and_never_edited():
    """从头手写 → manual，edited_at 为空（人工改人工没有新信息）。"""
    record = presets.save("手写条件", REQUEST, overwrite=False)
    assert record["source"] == preset_store.SOURCE_MANUAL
    assert record["edited_at"] is None


def test_search_save_marks_search():
    """搜索器自动入库 → search，且没有「人工改过」。"""
    record = presets.save(
        "p11031735-v999", REQUEST, overwrite=False, source=preset_store.SOURCE_SEARCH
    )
    assert record["source"] == preset_store.SOURCE_SEARCH
    assert record["edited_at"] is None


def test_manual_overwrite_of_search_keeps_origin_and_stamps_edited():
    """用户问的第三种：搜索出来的，我又手动改过 → 出身仍是 search，另记改过时间。

    这条是整组用例的核心：人工保存走的是 ``source=None``（调用方不传），
    存储层必须沿用库里那条的出身，而不是把它写成 manual。
    """
    presets.save("p11031735-v1", REQUEST, overwrite=False, source=preset_store.SOURCE_SEARCH)

    edited = presets.save("p11031735-v1", {**REQUEST, "trading_days": 60}, overwrite=True)

    assert edited["source"] == preset_store.SOURCE_SEARCH, "出身不许被人工覆盖抹掉"
    assert edited["edited_at"], "人工改过要留时间"


def test_manual_overwrite_of_manual_stays_plain():
    """手写的再改一次仍是 manual，而且不会凭空长出 edited_at。"""
    presets.save("手写条件", REQUEST, overwrite=False)
    again = presets.save("手写条件", {**REQUEST, "trading_days": 20}, overwrite=True)
    assert again["source"] == preset_store.SOURCE_MANUAL
    assert again["edited_at"] is None


def test_analog_source_then_manual_edit():
    """历史曲线对照生成的条件，人工改过之后仍是「对照 · 改」。"""
    presets.save("000975_20261204", REQUEST, overwrite=False, source=preset_store.SOURCE_ANALOG)
    edited = presets.save("000975_20261204", {**REQUEST, "trading_days": 45}, overwrite=True)
    assert edited["source"] == preset_store.SOURCE_ANALOG
    assert edited["edited_at"]


def test_edited_at_survives_later_machine_overwrite():
    """搜索器后来覆盖一次（不带 edited），不能把「人工改过」这条痕迹清掉。"""
    presets.save("p11031735-v1", REQUEST, overwrite=False, source=preset_store.SOURCE_SEARCH)
    edited = presets.save("p11031735-v1", {**REQUEST, "trading_days": 60}, overwrite=True)
    stamp = edited["edited_at"]
    assert stamp

    again = presets.save(
        "p11031735-v1", REQUEST, overwrite=True, source=preset_store.SOURCE_SEARCH
    )
    assert again["edited_at"] == stamp, "只累加不清空"


def test_unknown_source_is_rejected():
    """来源写错要当场报错，不能悄悄存成 manual（那会让统计失真）。"""
    with pytest.raises(presets.PresetError):
        presets.save("怪条件", REQUEST, overwrite=False, source="auto-search-?")


def test_list_all_carries_source_and_edited_at():
    """列表接口要带回两个字段，页面才画得出「搜索·改」。"""
    presets.save("p11031735-v1", REQUEST, overwrite=False, source=preset_store.SOURCE_SEARCH)
    presets.save("p11031735-v1", REQUEST, overwrite=True)
    presets.save("手写条件", REQUEST, overwrite=False)

    rows = {row["name"]: row for row in presets.list_all()}
    assert rows["p11031735-v1"]["source"] == preset_store.SOURCE_SEARCH
    assert rows["p11031735-v1"]["edited_at"]
    assert rows["手写条件"]["source"] == preset_store.SOURCE_MANUAL
    assert rows["手写条件"]["edited_at"] is None
