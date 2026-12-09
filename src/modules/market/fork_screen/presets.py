"""条件选股「已保存条件」的存储入口。

2026-11-06 第 3 条：**存储从 JSON 文件改为 MySQL**（``panwatch.screen_preset``，
见 :mod:`preset_store`）。这个模块只保留两件事：

1. 名字的业务校验（仍要拦路径分隔符等 —— 条件名还会被拿去当
   ``data/analysis_runs/<条件名>/`` 的目录名，见 ``fork_analysis/store.py``）；
2. 把 ``save / load / list_all / delete / rename / exists`` 转给存储实现。

测试注入内存实现（``set_store``），线上用 :class:`preset_store.MysqlPresetStore`；
两边接口一致，所以调用方（``runner`` / ``search`` / ``ablation`` / 各 API）一行都不用改。
"""

from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any

from . import preset_store
from . import tiers
from .preset_store import PresetStore

logger = logging.getLogger(__name__)

#: 名字上限（字符）。2026-11-02 从 10 放开到 32：推理保存的条件要在名字里带两个评分
#: （``xg-999-778`` 就是 10 个字符），原来的 10 位放不下「基础名 + 评分」。
NAME_MAX_LEN = 32

#: 保留一条条件的三条硬门槛（用户 2026-11-30 定稿）：三条同时满足才算合格。
#: 只有一个分数不够 —— 胜率 62% 但亏多赢少的条件期望是负的，必须一起看。
#:
#: 2026-12-09 修订：这三条是**绝对口径**，只在「不分档、全市场同一条基准」的语境下成立。
#: 现在的合格判定走 :func:`tiered_verdict`（相对本档基准），这两个函数并存是因为
#: 界面上那个「合格/不合格」徽章还在用绝对口径，切换需要单独一轮。**清理/删除
#: 一律用 tiered_verdict，不要用 keepable** —— 12-09 那次误删就是这么来的。
KEEP_PROB_MIN = 60.0
KEEP_SIGNALS_MIN = 300
KEEP_EXPECTANCY_MIN = 0.0

#: 分档口径的两条线。**入库线必须高于删除线**，否则一次重算就把刚入库的整批删掉。
#:
#: 12-09 事故：夜间清理用的是绝对 ``p ≥ 60%``，而库里 101 条是按「相对本档基准」
#: 留下的（小盘 p 只有 53~58%），于是 06:15 那一夜把 101 条删到只剩 1 条。
#: 教训不是「门槛太严」，而是「入库和删除用了两把不同的尺子」。
#:
#: 现在的设计：
#:
#: * 入库：``相对本档基准 ≥ +2pp`` 且 ``n ≥ 300`` 且 ``E > 0``
#: * 删除：``E ≤ 0`` **且** ``相对本档基准 ≤ 0pp``（两条同时成立才算「无争议的差」）
#: * 其余（相对 0~2pp）落在迟滞带里：不新收，但也不删
#:
#: 迟滞带是故意的：p 每次重算都会抖零点几个点，如果入库线和删除线是同一条，
#: 条件会在边界上反复「刚及格→又不合格→再及格」，每晚少几条。
KEEP_REL_PP = 2.0
DROP_REL_PP = 0.0
DROP_EXPECTANCY = 0.0


def relative_pp(record: dict[str, Any], request: Any = None) -> tuple[float | None, str | None]:
    """``(相对本档基准的胜率差, 档位名)``；判不出档位或没评分时差为 ``None``。

    ``request`` 优先；没传就从 ``record["request"]`` 取（列表接口的行就是这个形状）。
    ``request`` 可能是 dict、也可能是 JSON 串（DB 里 ``request`` 列读出来是 dict，
    但备份文件里见过字符串形态）。
    """
    payload = request if request is not None else record.get("request")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            payload = None
    rule = (payload or {}).get("rule") if isinstance(payload, dict) else None
    tier = tiers.tier_of_rule(rule or {})
    base = tiers.TIER_BASE_PROB.get(tier) if tier else None
    prob = record.get("prob")
    if base is None or prob is None:
        return None, tier
    try:
        return float(prob) - float(base), tier
    except (TypeError, ValueError):
        return None, tier


def tiered_verdict(
    record: dict[str, Any], request: Any = None
) -> tuple[str, str | None, float | None]:
    """按「相对本档基准」判定一条条件：``(结论, 档位, 相对百分点)``。

    结论四态：

    ``admit``
        够入库：相对本档基准 ≥ +2pp、样本 ≥ 300、期望 > 0。
    ``drop``
        该删：期望 ≤ 0 **且** 相对本档基准 ≤ 0pp —— 既不赚钱、也不比本档随机好。
    ``hold``
        在迟滞带里（相对 0~2pp）：不新收，但也**不删**。
    ``unknown``
        没评分，或判不出档位：没有证据，一律不删。

    关键约束：``drop`` 必须是**两条同时成立**。只看胜率会误杀「抛硬币 + 靠盈亏比」
    的策略（实测存在：p≈50.5%、E=+1.8%），只看期望则会留下「小盘 46% 胜率、
    期望勉强为正」的条件。两个都要踩线才算无争议。
    """
    prob = record.get("prob")
    signals = record.get("signals")
    expect = record.get("expectancy")
    rel, tier = relative_pp(record, request)
    if prob is None or signals is None or expect is None:
        return "unknown", tier, rel
    try:
        prob_f = float(prob)
        sig_i = int(signals)
        expect_f = float(expect)
    except (TypeError, ValueError):
        return "unknown", tier, rel

    if rel is None:
        # 没有唯一档位（不限市值，或边界跨档/旧边界）→ 没有基准可用。
        #
        # 这类条件退回**绝对门槛**判入库（和 2026-11-30 定稿一致），但**永不自动删除**：
        # 判不出档就判不出「是否比本档随机差」，删它属于无证据处罚。人工保存的不限档
        # 条件属于这一类，它们本来就是按绝对口径写的。
        if keepable(record):
            return "admit", tier, rel
        return "hold", tier, rel

    if expect_f <= DROP_EXPECTANCY and rel <= DROP_REL_PP:
        return "drop", tier, rel
    if rel >= KEEP_REL_PP and sig_i >= KEEP_SIGNALS_MIN and expect_f > KEEP_EXPECTANCY_MIN:
        return "admit", tier, rel
    return "hold", tier, rel


def keepable(record: dict[str, Any]) -> bool:
    """这条条件是否满足「p ≥ 60%、n ≥ 300、E > 0」三条门槛。

    任一字段为 ``None``（还没评分）都判不合格 —— 没有证据的条件不该留在库里，
    也不该被当成「暂时合格」。
    """
    try:
        prob = record.get("prob")
        signals = record.get("signals")
        expect = record.get("expectancy")
        if prob is None or signals is None or expect is None:
            return False
        return (
            float(prob) >= KEEP_PROB_MIN
            and int(signals) >= KEEP_SIGNALS_MIN
            and float(expect) > KEEP_EXPECTANCY_MIN
        )
    except (TypeError, ValueError):
        return False

#: 名字里不允许出现的字符。数据库列本身不怕这些，但条件名还是分析任务目录名，
#: 所以照旧拦（防止 ``..`` 之类跑出 data 目录）。
_FORBIDDEN_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

#: Windows 保留设备名（大小写不敏感）。保留这条是为了兼容老条件名与导出文件。
_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

_LOCK = threading.Lock()
_STORE: PresetStore | None = None


class PresetError(Exception):
    """已保存条件的存储层错误基类。"""


class PresetNameInvalid(PresetError):
    """名字为空、超长或含有不能用的字符。"""


class PresetExists(PresetError):
    """同名条件已存在，且调用方没有要求覆盖。"""


class PresetNotFound(PresetError):
    """条件不存在（或名字非法 —— 不会去猜）。"""


class PresetStorageError(PresetError):
    """条件库连不上 / SQL 失败。调用方按 5xx 处理，并带上原因。"""


def normalize_name(raw: str) -> str:
    """校验并返回合规的条件名。非法时抛 :class:`PresetNameInvalid`。"""
    name = (raw or "").strip()
    if not name:
        raise PresetNameInvalid("条件名称不能为空")
    if len(name) > NAME_MAX_LEN:
        raise PresetNameInvalid(f"条件名称最多 {NAME_MAX_LEN} 个字符")
    if _FORBIDDEN_CHARS.search(name):
        raise PresetNameInvalid('条件名称不能包含 / \\ : * ? " < > | 等字符')
    if name.startswith("."):
        raise PresetNameInvalid("条件名称不能以 . 开头")
    if name.endswith("."):
        raise PresetNameInvalid("条件名称不能以 . 结尾")
    if name.lower() in _RESERVED_NAMES:
        raise PresetNameInvalid("该名称是系统保留名，换一个")
    return name


def get_store() -> PresetStore:
    """当前存储实现（默认惰性建 MySQL 连接参数，不在这里连库）。"""
    global _STORE
    if _STORE is None:
        with _LOCK:
            if _STORE is None:
                _STORE = preset_store.MysqlPresetStore()
    return _STORE


def set_store(store: PresetStore | None) -> None:
    """替换存储实现（测试用；传 None 恢复默认的 MySQL 实现）。"""
    global _STORE
    with _LOCK:
        _STORE = store


def _wrap(action: str):
    """把存储层错误翻成对外错误类型。"""

    def translate(exc: Exception) -> PresetError:
        if isinstance(exc, preset_store.StoreExists):
            return PresetExists(f"已存在同名的条件「{exc}」")
        if isinstance(exc, preset_store.StoreNotFound):
            return PresetNotFound(f"条件「{exc}」不存在")
        return PresetStorageError(f"{action}失败：{exc}")

    return translate


def strip_score_suffix(name: str) -> str:
    """去掉老名字里的评分后缀（``xg_999_778`` → ``xg``）。迁移用。"""
    return preset_store.strip_score_suffix(name)


def save(
    name: str,
    request: Any,
    *,
    overwrite: bool = False,
    note: str | None = None,
    score: float | None = None,
    source: str | None = None,
    edited: bool = False,
) -> dict[str, Any]:
    """保存一个条件。同名已存在时，``overwrite=False`` 抛 :class:`PresetExists`。

    ``score`` 是**单分数**（新口径，0 = 与随机买相同）。覆盖保存且不带分数时，
    旧分会被清成 NULL —— 规则变了，旧分就不再属于这条条件。

    ``source`` 是来源：搜索 / 对照 / 导入三条机器路径必须显式传
    （``preset_store.SOURCE_*``）；**人工保存不传**，由存储层沿用库里已有的出身，
    只补一个「人工改过」的时间戳 —— 出身不会因为人改了一次就变成 manual。
    """
    safe = normalize_name(name)
    try:
        record = get_store().save(
            safe, request, overwrite=overwrite, note=note, score=score,
            source=source, edited=edited,
        )
    except preset_store.StoreError as exc:
        raise _wrap("保存条件")(exc) from exc
    logger.info("保存选股条件：%s（来源 %s）", safe, record.get("source"))
    return record


def set_score(name: str, score: float | None, prob: float | None = None, **metrics: Any) -> dict[str, Any]:
    """只写分数与四个描述量，不改条件内容、不改名字（评分脚本和每日重打分走这里）。

    ``prob`` 是胜率百分数（60.0 表示 60% 的命中持有到期为正）；``metrics`` 里可以带
    ``avg_win / avg_loss / expectancy``（都是百分数）与 ``signals``（命中样本数），
    缺哪个就写 NULL —— 没算出来的数不编。
    """
    safe = normalize_name(name)
    try:
        record = get_store().set_score(safe, score, prob=prob, **metrics)
    except preset_store.StoreError as exc:
        raise _wrap("写入分数")(exc) from exc
    logger.info("条件评分：%s = %s 分 / 胜率 %s%%", safe, score, prob)
    return record


def load(name: str) -> dict[str, Any]:
    safe = normalize_name(name)
    try:
        return get_store().load(safe)
    except preset_store.StoreError as exc:
        raise _wrap("读取条件")(exc) from exc


def list_all() -> list[dict[str, Any]]:
    try:
        return get_store().list_all()
    except preset_store.StoreError as exc:
        raise _wrap("读取条件列表")(exc) from exc


def delete(name: str) -> None:
    safe = normalize_name(name)
    try:
        get_store().delete(safe)
    except preset_store.StoreError as exc:
        raise _wrap("删除条件")(exc) from exc
    logger.info("删除选股条件：%s", safe)


def rename(old: str, new: str) -> dict[str, Any]:
    """改名（分数不跟着动 —— 名字与分数已经解耦）。同名目标已存在时抛 :class:`PresetExists`。"""
    safe_old = normalize_name(old)
    safe_new = normalize_name(new)
    if safe_old == safe_new:
        return load(safe_old)
    try:
        record = get_store().rename(safe_old, safe_new)
    except preset_store.StoreError as exc:
        raise _wrap("条件改名")(exc) from exc
    logger.info("条件改名：%s → %s", safe_old, safe_new)
    return record


def exists(name: str) -> bool:
    try:
        return get_store().exists(normalize_name(name))
    except preset_store.StoreError as exc:
        raise _wrap("查询条件")(exc) from exc
