"""条件选股接口 ``POST /api/stocks/screen``（需求规格 §8）。

只做四件事：校验 → 并发闸 → 取数 → 求值组装。业务规则全在
``fork_screen.evaluator`` / ``conditions`` 里，那里可以脱离数据库单测。

错误契约（前端 ``client.ts`` 的 ``API_ERROR_TEXT_EN`` 有对应英文）：

=================  =====  ==========================
error_code         HTTP   触发
=================  =====  ==========================
screen_invalid_params  400  统计窗口 / 市场 / 市值不合法
screen_invalid_rule    400  未知条件、空子组、超深、参数不合法
screen_busy            429  同时进行中的选股请求超过 2 个
screen_data_stale      503  日历最新日 ≠ asof（行情表没更新完）
screen_eval_failed     500  求值时出现非预期异常
=================  =====  ==========================

（``ForkDbUnavailable`` 沿用 ``market-table`` 的行为：503 + 字符串 detail。）
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..api import fork_market
from ..fork_screen import presets, score_jobs, tiers
from ..fork_screen.evaluator import (
    ScreenEvalError,
    ScreenRuleInvalid,
    validate_params,
    validate_rule,
)
from ..fork_screen.models import ScreenRequest
from ..fork_screen.service import (
    ScreenBusy,
    ScreenDataStale,
    ScreenNoData,
    ScreenParamsInvalid,
    run_screen,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _bad(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


@router.post("/screen")
def screen(payload: ScreenRequest) -> dict[str, Any]:
    """按基础范围 + 技术条件筛选 A 股。结果直接替换分析页的表格数据源。

    业务全在 ``fork_screen.service.run_screen``（同一入口给脚本/cron 复用），
    这里只把它的异常翻译成 §8 的错误码。
    """
    try:
        return run_screen(payload)
    except ScreenParamsInvalid as exc:
        raise _bad(status=400, code="screen_invalid_params", message=str(exc)) from exc
    except ScreenRuleInvalid as exc:
        raise _bad(status=400, code="screen_invalid_rule", message=str(exc)) from exc
    except ScreenNoData as exc:
        raise _bad(status=400, code="screen_no_data", message=str(exc)) from exc
    except ScreenBusy as exc:
        raise _bad(status=429, code="screen_busy", message=str(exc)) from exc
    except ScreenDataStale as exc:
        raise _bad(status=503, code="screen_data_stale", message=str(exc)) from exc
    except fork_market.ForkDbUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ScreenEvalError as exc:
        logger.exception("条件选股求值失败：%s", exc)
        raise _bad(
            status=500,
            code="screen_eval_failed",
            message=f"条件计算失败（{exc.condition}），请联系管理员",
        ) from exc


# --------------------------------------------------------------------------
# 已保存条件（用户反馈 2026-10-20 第 1 / 2 条）
#
# 2026-11-06 第 3 条：存储从「一个条件一个 JSON 文件」改成 MySQL
# （``panwatch.screen_preset``，见 ``fork_screen/preset_store.py``）。接口形状不变，
# 列表多返回一个 ``scores``（名字后缀里的评分，列表页直接用）。
# 保存的是一个**完整的选股请求**，所以「编辑」时能把窗口 / 市场 / 市值 / 条件树
# 一并带回来，而不是只回填条件树。
# --------------------------------------------------------------------------


class PresetSaveBody(BaseModel):
    """保存条件的请求体。``extra="forbid"`` 与 ``ScreenRequest`` 保持一致。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=presets.NAME_MAX_LEN)
    request: ScreenRequest
    #: 同名时是否覆盖：前端先问一句，用户点了「覆盖」才带 true 重发
    overwrite: bool = False


def _check_request(payload: ScreenRequest) -> None:
    """保存前把请求按选股同一套规则校验一遍：坏的规则不该被存下来。"""
    param_issues = validate_params(payload)
    if param_issues:
        raise _bad(
            status=400,
            code="screen_invalid_params",
            message="；".join(issue.describe() for issue in param_issues),
        )
    rule_issues = validate_rule(payload)
    if rule_issues:
        raise _bad(
            status=400,
            code="screen_invalid_rule",
            message="；".join(issue.describe() for issue in rule_issues),
        )


@router.get("/screen/presets")
def list_screen_presets() -> dict[str, Any]:
    """全部已保存条件（新的在前）。空库返回空列表，不是错误。

    每条顺带给出 ``keep``（是否满足 p≥60 / n≥300 / E>0 三条门槛）与
    ``in_progress``（这条是不是正在后台打分），列表页据此显示「合格 / 不合格」，
    不用前端再算一遍门槛、也不会把门槛抄成两份。
    """
    try:
        items = presets.list_all()
    except presets.PresetStorageError as exc:
        logger.exception("读取条件列表失败：%s", exc)
        raise _bad(
            status=503, code="screen_preset_store_unavailable", message=str(exc)
        ) from exc
    jobs = (score_jobs.status().get("jobs") or {})
    for item in items:
        name = str(item.get("name") or "")
        # 分档口径（2026-12-09）：入库看「相对本档基准 +2pp」，删除看「E≤0 且 相对≤0」。
        # 同时下发 verdict 与 rel_pp，前端不复制门槛，只做显示映射。
        verdict, tier, rel = presets.tiered_verdict(item)
        item["verdict"] = verdict
        item["tier"] = tier
        item["rel_pp"] = None if rel is None else round(rel, 2)
        item["keep"] = verdict == "admit"
        item["in_progress"] = bool((jobs.get(name) or {}).get("state") == "running")
    return {
        "items": items,
        "thresholds": {
            "prob_min": presets.KEEP_PROB_MIN,
            "signals_min": presets.KEEP_SIGNALS_MIN,
            "expectancy_min": presets.KEEP_EXPECTANCY_MIN,
            "rel_pp": presets.KEEP_REL_PP,
            "drop_rel_pp": presets.DROP_REL_PP,
            "drop_expectancy": presets.DROP_EXPECTANCY,
            "tier_base_prob": dict(tiers.TIER_BASE_PROB),
        },
    }


@router.post("/screen/presets/{name}/score")
def score_screen_preset(name: str) -> dict[str, Any]:
    """给一条条件排一次打分（后台跑，立刻返回）。

    同一条已经在算 → 200 + ``state=running``（不重复起进程）；
    已有别的条件在算 → 200 + ``state=busy``，都带一句人话说明，前端直接显示。
    """
    try:
        presets.load(name)
    except presets.PresetError as exc:
        raise _bad(status=404, code="screen_preset_not_found", message=str(exc)) from exc
    return score_jobs.start(name)


@router.get("/screen/presets/score-jobs")
def list_score_jobs() -> dict[str, Any]:
    """所有打分任务的状态（页面轮询它，一次拿全）。"""
    return score_jobs.status()


@router.post("/screen/presets")
def save_screen_preset(payload: PresetSaveBody) -> dict[str, Any]:
    """保存（或覆盖）一个条件。名字非法 400，同名未确认覆盖 409。"""
    _check_request(payload.request)
    try:
        record = presets.save(
            payload.name,
            payload.request.model_dump(mode="json"),
            overwrite=payload.overwrite,
        )
    except presets.PresetNameInvalid as exc:
        raise _bad(status=400, code="screen_preset_name_invalid", message=str(exc)) from exc
    except presets.PresetExists as exc:
        raise _bad(status=409, code="screen_preset_exists", message=str(exc)) from exc
    except presets.PresetStorageError as exc:
        logger.exception("保存选股条件失败：%s", exc)
        raise _bad(
            status=503, code="screen_preset_store_unavailable", message=str(exc)
        ) from exc
    return {"item": record}


@router.delete("/screen/presets/{name}")
def delete_screen_preset(name: str) -> dict[str, Any]:
    """删除一个已保存条件。名字非法或不存在都按 404（不去猜用户的意图）。"""
    try:
        presets.delete(name)
    except presets.PresetStorageError as exc:
        logger.exception("删除选股条件失败：%s", exc)
        raise _bad(
            status=503, code="screen_preset_store_unavailable", message=str(exc)
        ) from exc
    except presets.PresetError as exc:
        raise _bad(status=404, code="screen_preset_not_found", message=str(exc)) from exc
    return {"deleted": name}
