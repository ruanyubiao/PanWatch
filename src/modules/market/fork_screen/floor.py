"""统一的「可信数据起点」——analysis_floor（用户 2026-12-16 定）。

为什么单独一个模块
------------------
同一个日期散落在评分服务、条件搜索、大涨扫描、各种脚本里各写一份，改一次就要
全仓 grep，而且总会漏掉一处（漏掉的那处就成了「口径不一致但没有任何报错」）。
所以只在这里写一次，其他模块一律 import 这个常量。

为什么是 2016-01-04
-------------------
* 2015 股灾 + 2016-01 熔断之后，市场结构（杠杆、监管、发行节奏）明显变化，
  再往前的样本被当时的结构主导，拿来给今天做统计会系统性地偏。
* 2016 起退市常态化，幸存者偏差比 2007–2014 小一档。
* 涨跌停口径按板块与日期分支（``fork_analysis.forward.limit_pct`` /
  ``fork_review.data.limit_pct``）：主板 10%、科创板 20%（2019-07-22 起）、
  创业板 20%（2020-08-24 起）、ST 主板 5%。允许分支，所以 2016 可用。
* **市值**（``stock_daily.total_market_cap``）历史行是「现在的股本 × 当日收盘」
  倒推的（``mcap_estimated=1``），跨档不可信。2016 起的市值类条件以
  「补历史股本」为前提：``bin/backfill_market_cap.py``（东财 RPT_F10_EH_EQUITY），
  补完之后历史行 mcap_estimated=0。没补之前，市值档只能当 2019 年后的参考。
* 1 月 4 日、7 日两天是熔断，想避开那两天的实现可以自行再加 20 个交易日。
"""

from __future__ import annotations

import datetime as _dt
from typing import Any

#: 统一起点（首个交易日）。字符串形式给默认参数、SQL 与前端直接用。
ANALYSIS_FLOOR_ISO = "2016-01-04"
ANALYSIS_FLOOR = _dt.date(2016, 1, 4)


def floor_iso() -> str:
    """``YYYY-MM-DD``。"""
    return ANALYSIS_FLOOR_ISO


def floor_date() -> _dt.date:
    return ANALYSIS_FLOOR


def clamp_start(value: Any) -> str:
    """把任意「起点」抬到不早于 analysis_floor，返回 ISO 字符串。

    用途：默认值与外部传入的 start 都过这里，避免某处悄悄用 2000-01-01 把
    1990–2015 的数据又拉回统计里（那正是这个常量要挡的）。
    ``None`` / 空串 → 直接给 floor。解析不了的值原样返回（让上层报错，不猜）。
    """
    if value is None:
        return ANALYSIS_FLOOR_ISO
    text = str(value).strip()
    if not text:
        return ANALYSIS_FLOOR_ISO
    try:
        day = _dt.date.fromisoformat(text[:10])
    except ValueError:
        return text
    if day < ANALYSIS_FLOOR:
        return ANALYSIS_FLOOR_ISO
    return day.isoformat()
