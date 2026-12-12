"""免 key 的公开数据面：公司公告 / 融资融券 / 财联社 7×24 快讯。

为什么单独一个文件
------------------
``data.py`` 负责「行情与主力资金」这类核心技术面；这里三块是**消息面与杠杆面**，
来源是东财数据中心与财联社，都**不需要任何 apikey**（财联社用网页签名
``MD5(SHA1(sorted(params)))``，不是账号密钥）。三块的接口地址、参数与分页规则
都直接写在各自的 loader 里，只依赖 ``httpx``，**不依赖任何外部封装包**——
早期参考过一份第三方封装，但它 90% 的内容与本仓库现有采集重复，最终一行都没引入，
那套文件也已从机器上删除，这里不再指向它。

模块清单（页面「数据源」面板）
------------------------------
``MODULE_CATALOG`` 是**唯一真相**：页面按它逐行显示每个模块的来源与状态。
状态两档（外加接口失败的降级）：

- ``ok``           已接入且本次取到
- ``empty``        已接入，但这只票本来就没有这类数据（无覆盖 / 未上榜）
- ``unavailable``  已接入但本次没取到（接口超时），页面折叠成一行，不逐条报警

为什么清单里没有「需要 apikey 的模块」
--------------------------------------
用户口径是「凡是需要外部 apikey 的模块，先用免费的替代，替代不了就别在页面上
留一堆取数失败」。因此研报、社交情绪、北向资金都已换成免 key 的公开源（东财研报
中心 + F10 预测、东财人气榜、东财沪深港通），**清单里根本不存在「未配置」这一档**：
显示它只会让人以为报告没覆盖，而结论并不依赖那些源。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import logging
import urllib.parse
from typing import Any, Optional

logger = logging.getLogger(__name__)

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
_TIMEOUT = 8


# ── 模块清单 ──────────────────────────────────────────────────────────────

#: 每个模块：key / 展示名 / 来源（None = 本页不接） / 是否必须 apikey / 未接入原因
MODULE_CATALOG: tuple[dict[str, Any], ...] = (
    {"key": "market", "label": "行情 / 均线 / 技术指标", "source": "本机行情库 MySQL", "requires_key": False},
    {"key": "boards", "label": "板块归属", "source": "东财公开接口", "requires_key": False},
    {"key": "capital_flow", "label": "主力资金流", "source": "东财公开接口", "requires_key": False},
    {"key": "news", "label": "个股新闻", "source": "东财新闻搜索", "requires_key": False},
    {"key": "announcements", "label": "公司公告", "source": "东财公告接口", "requires_key": False},
    {
        "key": "margin",
        "label": "融资融券",
        "source": "东财数据中心（含标的名单判定）",
        "requires_key": False,
        "empty_label": "非两融标的",
        # 两套文案：ok 时说「是标的」，empty 时解释零记录怎么读 —— 只放一条的话
        # 真标的也会看到「零记录 ＝ 从未纳入」，读起来像自相矛盾。
        "note_ok": "该标的在两融标的名单内，余额为交易所披露的上一交易日数据",
        "note_empty": "表里零记录 ＝ 从未纳入两融标的名单，是确定结论，不是取数失败",
    },
    {"key": "flash", "label": "7×24 快讯", "source": "财联社（网页签名，免 key）", "requires_key": False},
    {
        "key": "research",
        "label": "研报 / 机构评级",
        "source": "东财研报中心 + F10 机构预测（免 key）",
        "requires_key": False,
        "empty_label": "无券商覆盖",
    },
    {
        "key": "billboard",
        "label": "龙虎榜",
        "source": "东财数据中心（免 key）",
        "requires_key": False,
        "empty_label": "近一年未上榜",
        "note_empty": "接口正常、该股近一年确实没有上榜记录（已回查历史取最后一次上榜日期），"
        "不是取数失败",
    },
    {
        "key": "popularity",
        "label": "讨论热度（东财人气榜）",
        "source": "东财人气榜（公开数据）",
        "requires_key": False,
        "note": "用东财人气排名衡量讨论热度，不依赖任何第三方账号",
    },
    {
        "key": "northbound",
        "label": "北向资金（季度持股 + 十大活跃股）",
        "source": "东财沪深港通 · 季度持股 + 每日十大成交活跃股（免 key）",
        "requires_key": False,
        "empty_label": "无披露记录",
        "note": "个股每日北向净买额自 2024-08-19 起交易所不再披露，"
        "本页用「季度持股快照」看外资持仓，用「十大成交活跃股」看当日活跃度",
    },
    {
        "key": "block_trade",
        "label": "大宗交易",
        "source": "东财数据中心（免 key，近半年）",
        "requires_key": False,
        "empty_label": "近半年无大宗",
        "note_empty": "接口正常、近半年确实没有大宗交易记录（真实空结果，不是取数失败）",
    },
    {
        "key": "unlock",
        "label": "限售解禁",
        "source": "东财数据中心（免 key，未来 120 天 + 近 1 年）",
        "requires_key": False,
        "empty_label": "无解禁安排",
        "note_empty": "接口正常、近 1 年没有解禁记录且未来 120 天没有解禁安排（全流通老股常见）",
    },
    {
        "key": "holders",
        "label": "股东户数",
        "source": "东财数据中心（免 key，最新一期）",
        "requires_key": False,
        "empty_label": "无披露",
    },
    {
        "key": "dividend",
        "label": "分红送配",
        "source": "东财数据中心（免 key，近 5 次）",
        "requires_key": False,
        "empty_label": "无分红记录",
    },
    {
        "key": "pledge",
        "label": "股权质押",
        "source": "东财数据中心（免 key，最新快照）",
        "requires_key": False,
        "empty_label": "无质押记录",
        "note_empty": "接口正常、该股没有股权质押记录（真实空结果，不是取数失败）",
    },
)


def module_status(availability: dict[str, Any]) -> list[dict[str, Any]]:
    """把「本次取数结果」映射成页面要的行（status: ok / empty / unavailable）。

    ``availability[key]`` 三态：``True`` 取到、``"empty"`` 接入了但这只票没有数据
    （例如没有任何机构覆盖、没进北向活跃榜）、``False``/缺失 接口失败。

    **不再输出「未配置」行**（用户口径）：需要 apikey 或付费源的模块在
    ``MODULE_CATALOG`` 里就没有条目，缺的那些已经用免费源替代了。面板上出现
    「未配置 / 需 apikey」只会让人以为报告没覆盖，而实际结论并不依赖那些源。
    旧报告（升级前生成、payload 里还带 unconfigured）由前端同样过滤掉。
    """
    rows: list[dict[str, Any]] = []
    for module in MODULE_CATALOG:
        key = module["key"]
        got = availability.get(key)
        if not module.get("source"):
            # 没有可用来源的模块不进清单：不显示、不占一行、也不进数据缺口
            continue
        if got is True:
            status = "ok"
        elif got == "empty":
            status = "empty"
        else:
            status = "unavailable"
        # 文案可以按状态分叉（例如两融：是标的 / 非标的 说明的是相反的事实）
        note = module.get("note")
        if status == "ok" and module.get("note_ok"):
            note = module["note_ok"]
        elif status == "empty" and module.get("note_empty"):
            note = module["note_empty"]
        rows.append(
            {
                "key": key,
                "label": module["label"],
                "source": module.get("source"),
                "requires_key": bool(module.get("requires_key")),
                "status": status,
                "note": note,
                "empty_label": module.get("empty_label"),
            }
        )
    return rows


# ── HTTP ─────────────────────────────────────────────────────────────────


def _get_json(url: str, params: dict[str, Any], referer: str, timeout: int = _TIMEOUT) -> Any:
    import httpx

    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(url, params=params, headers={"User-Agent": _UA, "Referer": referer})
        resp.raise_for_status()
        return resp.json()


def _post_json(url: str, body: dict[str, Any], referer: str, timeout: int = _TIMEOUT) -> Any:
    import httpx

    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.post(url, json=body, headers={"User-Agent": _UA, "Referer": referer})
        resp.raise_for_status()
        return resp.json()


def _secid(code: str) -> str:
    return f"1.{code}" if code[:1] in ("6", "5", "9") else f"0.{code}"


# ── 公司公告 ─────────────────────────────────────────────────────────────


def load_announcements(code: str, limit: int = 8) -> dict[str, Any]:
    """个股公告（年报 / 季报 / 股东会 / 停复牌…）。东财 ``np-anotice-stock``，免费。"""
    try:
        payload = _get_json(
            "https://np-anotice-stock.eastmoney.com/api/security/ann",
            {
                "sr": "-1",
                "page_size": max(1, min(limit, 30)),
                "page_index": 1,
                "ann_type": "A",
                "stock_list": code,
                "f_node": 0,
                "s_node": 0,
            },
            referer="https://data.eastmoney.com/notices/",
        )
    except Exception as exc:  # noqa: BLE001 - 尽力而为，失败写进缺口
        logger.warning("取公告失败 %s：%s", code, exc)
        return {"available": False, "reason": f"公告接口不可用：{exc}"}

    items = ((payload or {}).get("data") or {}).get("list") or []
    rows = []
    for item in items:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        rows.append(
            {
                "title": title,
                "date": (item.get("notice_date") or "")[:10],
                "event": classify_event(title),
                "url": f"https://data.eastmoney.com/notices/detail/{code}/{item.get('art_code') or ''}.html",
            }
        )
    return {"available": bool(rows), "items": rows[:limit]}


#: 事件分类：只用来给模型一个「这是什么性质的事」的粗标签，不做重要性打分。
_EVENT_RULES: tuple[tuple[str, str], ...] = (
    ("业绩预告", "业绩预告"),
    ("业绩快报", "业绩快报"),
    ("年报", "定期报告"),
    ("季报", "定期报告"),
    ("半年报", "定期报告"),
    ("减持", "减持"),
    ("增持", "增持"),
    ("回购", "回购"),
    ("质押", "股权质押"),
    ("定增", "再融资"),
    ("股东大会", "公司治理"),
    ("停牌", "停复牌"),
    ("复牌", "停复牌"),
    ("中标", "经营合同"),
    ("重大合同", "经营合同"),
    ("诉讼", "诉讼仲裁"),
    ("处罚", "监管处罚"),
    ("问询", "监管问询"),
)


def classify_event(title: str) -> str:
    for keyword, label in _EVENT_RULES:
        if keyword in title:
            return label
    return "其他"


# ── 融资融券 ─────────────────────────────────────────────────────────────

#: 两融明细表里最新交易日（「截至哪天」要写进结论）；进程内缓存 6 小时。
_MARGIN_ASOF: dict[str, Any] = {"date": None, "ts": 0.0}
_MARGIN_ASOF_TTL = 6 * 3600


def _margin_asof(today: _dt.date) -> Optional[str]:
    """东财两融个股明细的最新交易日 —— 用来把「截至哪天」写进「是不是标的」的结论。"""
    now = _dt.datetime.now().timestamp()
    if _MARGIN_ASOF["date"] and now - _MARGIN_ASOF["ts"] < _MARGIN_ASOF_TTL:
        return _MARGIN_ASOF["date"]
    try:
        payload = _get_json(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            {
                "reportName": "RPTA_WEB_RZRQ_GGMX",
                "columns": "SCODE,DATE",
                "pageNumber": 1,
                "pageSize": 1,
                "sortColumns": "DATE",
                "sortTypes": -1,
                "source": "WEB",
                "client": "WEB",
            },
            referer="https://data.eastmoney.com/rzrq/",
        )
        rows = ((payload or {}).get("result") or {}).get("data") or []
        date = (rows[0].get("DATE") or "")[:10] if rows else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("取两融最新日期失败：%s", exc)
        date = None
    if date:
        _MARGIN_ASOF.update({"date": date, "ts": now})
    return date or (today.isoformat() if not _MARGIN_ASOF["date"] else _MARGIN_ASOF["date"])


def load_margin(code: str) -> dict[str, Any]:
    """个股最新两融数据（东财 ``RPTA_WEB_RZRQ_GGMX``）。金额单位：元。

    「是不是两融标的」给**确定结论**，不再写「可能不是」
    ------------------------------------------------
    这张表**只装两融标的的逐日明细**：标的停牌只是当天没有新行，历史行仍在。所以
    「按代码查全历史零记录」可以判定为「从未纳入两融标的」，而不是接口没取到。
    实测 002196 方正电机：全历史 0 行，当日 4489 只标的名单里也没有它 → 确定为「否」。

    反过来的边界也标出来：有历史行、但最新一行落后于全市场最新交易日（>5 天），
    只说明「之后没有新数据」（可能停牌或已调出），不擅自断言「已调出」。
    """
    today = _dt.date.today()
    try:
        payload = _get_json(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            {
                "reportName": "RPTA_WEB_RZRQ_GGMX",
                "columns": "ALL",
                "pageNumber": 1,
                "pageSize": 5,
                "sortColumns": "DATE",
                "sortTypes": -1,
                "source": "WEB",
                "client": "WEB",
                "filter": f'(SCODE="{code}")',
            },
            referer="https://data.eastmoney.com/rzrq/",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("取两融失败 %s：%s", code, exc)
        return {"available": False, "is_target": None, "reason": f"两融接口不可用：{exc}"}

    rows = ((payload or {}).get("result") or {}).get("data") or []
    if not rows:
        asof = _margin_asof(today)
        return {
            "available": False,
            "is_target": False,
            "empty": True,
            "reason": f"东财两融明细全历史无记录（截至 {asof}），判定为从未纳入标的名单",
        }

    row = rows[0]
    latest = (row.get("DATE") or "")[:10]
    out: dict[str, Any] = {
        "available": True,
        "is_target": True,
        "date": latest,
        "financing_balance": row.get("RZYE"),
        "financing_buy": row.get("RZMRE"),
        "lending_balance": row.get("RQYE"),
        "total_balance": row.get("RZRQYE"),
    }
    asof = _margin_asof(today)
    if asof and latest and latest < asof:
        try:
            gap = (_dt.date.fromisoformat(asof) - _dt.date.fromisoformat(latest)).days
        except ValueError:
            gap = 0
        if gap > 5:
            out["stale_days"] = gap
            out["note"] = (
                f"最近一次两融明细是 {latest}，比全市场最新交易日 {asof} 落后 {gap} 天"
                "（可能停牌，也可能已调出标的名单；不能断定是哪一种）"
            )
    return out


# ── 财联社 7×24 快讯 ──────────────────────────────────────────────────────


def _cls_sign(params: dict[str, Any]) -> str:
    """财联社网页签名：参数按 key 排序 → urlencode → sha1 → md5。**不是账号密钥。**"""
    raw = urllib.parse.urlencode(sorted(params.items(), key=lambda x: x[0]))
    return hashlib.md5(hashlib.sha1(raw.encode()).hexdigest().encode()).hexdigest()


def _stock_codes(item: dict[str, Any]) -> list[str]:
    """财联社的 ``stock_list`` 有时是 "600519,000858"，有时是 [{"StockID": ...}] 这类列表。"""
    raw = item.get("stock_list")
    if isinstance(raw, str):
        return [x for x in raw.split(",") if x]
    if isinstance(raw, list):
        codes = []
        for entry in raw:
            if isinstance(entry, str):
                codes.append(entry)
            elif isinstance(entry, dict):
                code = entry.get("StockID") or entry.get("code") or entry.get("RiseRange")
                if code:
                    codes.append(str(code))
        return codes
    return []


def load_flash_news(keyword: Optional[str], limit: int = 40) -> dict[str, Any]:
    """财联社电报。**全市场快讯**，按关键词（股票名）挑出相关的，挑不到就给重点栏目。

    返回结构里 ``matched`` 说明这批是不是提到这只票的：
    提到 → 消息面证据；没提到 → 只能当大盘情绪背景，提示词里会写清楚。
    """
    params: dict[str, Any] = {
        "appName": "CailianpressWeb",
        "os": "web",
        "sv": "7.7.5",
        "last_time": "",
        "refresh_type": 1,
        "rn": max(1, min(limit, 100)),
    }
    params["sign"] = _cls_sign(params)
    try:
        payload = _get_json(
            "https://www.cls.cn/v1/roll/get_roll_list",
            params,
            referer="https://www.cls.cn/",
            timeout=_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("取财联社快讯失败：%s", exc)
        return {"available": False, "reason": f"财联社快讯不可用：{exc}"}

    roll = ((payload or {}).get("data") or {}).get("roll_data") or []
    level_rank = {"A": 3, "B": 2, "C": 1}
    items = []
    for item in roll:
        title = (item.get("title") or item.get("brief") or "").strip()
        if not title:
            continue
        body = (item.get("content") or "").strip()
        stocks = _stock_codes(item)
        items.append(
            {
                "title": title,
                "summary": body[:120],
                "level": item.get("level") or "C",
                "importance": level_rank.get(item.get("level") or "C", 1),
                "ctime": item.get("ctime") or 0,
                "stocks": stocks,
            }
        )

    if not items:
        return {"available": False, "reason": "财联社快讯为空"}

    matched = []
    if keyword:
        matched = [x for x in items if keyword in x["title"] or keyword in (x["summary"] or "")]
    if matched:
        picked = matched[:6]
        mode = "stock"
    else:
        # 没有提到这只票：给重要性最高的几条，标注成「大盘背景」，不许写成个股消息
        picked = sorted(items, key=lambda x: (-x["importance"], -x["ctime"]))[:6]
        mode = "market"

    for item in picked:
        item["time"] = _fmt_ctime(item.pop("ctime"))
    return {"available": True, "mode": mode, "items": picked}


def _fmt_ctime(value: Any) -> str:
    try:
        stamp = int(value)
    except (TypeError, ValueError):
        return ""
    if stamp <= 0:
        return ""
    return _dt.datetime.fromtimestamp(stamp).strftime("%m-%d %H:%M")


def _float(value: Any) -> Optional[float]:
    try:
        if value is None or value == "" or value == "-":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def load_forecast(code: str) -> dict[str, Any]:
    """东财 F10「机构评级 / 盈利预测」（免费、免 key）—— 研报库零覆盖时的兜底。

    为什么需要它：研报库（``reportapi``）只装**已发布的研报文章**。小盘股经常是
    「一篇报告都没有，但仍有券商在 F10 里给评级/盈利预测」。只看研报库就会得出
    「无机构覆盖」，把「没有文章」错当成「没有券商观点」。

    实测 600519：评级机构 30 家（买入 23 / 增持 7）、综合评级「买入」；
    002196 方正电机：``pjtj``/``jgyc`` 同时为空 → 这才是真正没有券商覆盖。
    """
    url = (
        "https://emweb.securities.eastmoney.com/PC_HSF10/ProfitForecast/PageAjax"
        f"?code={_market_prefix(code)}{code}"
    )
    try:
        payload = _get_json(url, {}, referer="https://emweb.securities.eastmoney.com/")
    except Exception as exc:  # noqa: BLE001
        logger.warning("取机构预测失败 %s：%s", code, exc)
        return {"available": False, "reason": f"机构预测接口不可用：{exc}"}

    stats = (payload or {}).get("pjtj") or []
    detail = (payload or {}).get("jgyc") or []
    if not stats and not detail:
        return {
            "available": False,
            "empty": True,
            "reason": "研报库与机构预测库都没有覆盖记录",
        }

    stat = stats[0] if stats else {}
    avg = next(
        (row for row in detail if str(row.get("ORG_NAME_ABBR") or "") == "近六月平均"),
        None,
    )
    orgs = sorted(
        {
            str(row.get("ORG_NAME_ABBR"))
            for row in detail
            if row.get("ORG_NAME_ABBR") and row.get("ORG_NAME_ABBR") != "近六月平均"
        }
    )
    # 盈利预测：取近六月平均那一行，按「今年/明年」给 EPS 与 PE
    estimates = []
    if avg:
        for idx in (1, 2, 3):
            year = avg.get(f"YEAR{idx}")
            if not year:
                continue
            estimates.append(
                {
                    "year": year,
                    "mark": avg.get(f"YEAR_MARK{idx}"),
                    "eps": _float(avg.get(f"EPS{idx}")),
                    "pe": _float(avg.get(f"PE{idx}")),
                }
            )
    return {
        "available": True,
        "window": stat.get("DATE_TYPE") or "近一月",
        "rating": stat.get("COMPRE_RATING"),
        "score": _float(stat.get("COMPRE_RATING_NUM")),
        "org_num": stat.get("RATING_ORG_NUM"),
        "buy_num": stat.get("RATING_BUY_NUM"),
        "add_num": stat.get("RATING_ADD_NUM"),
        "neutral_num": stat.get("RATING_NEUTRAL_NUM"),
        "reduce_num": stat.get("RATING_REDUCE_NUM"),
        "sale_num": stat.get("RATING_SALE_NUM"),
        "estimates": estimates,
        "orgs": orgs[:8],
        "org_count": len(orgs),
    }


# ── 研报 / 机构评级（免 key）─────────────────────────────────────────────


def load_research(code: str, limit: int = 5) -> dict[str, Any]:
    """机构研报与评级（东财研报中心 ``reportapi``，免费、无 key）。

    窗口取**近三年**而不是近一年：小盘股的覆盖很稀疏（实测 600877 电科芯片全库只有
    2024 年一篇中航证券的点评，近一年窗口里 hits=0，页面就显示「本次未获取到」——
    看起来像接口坏了）。放宽到三年后这篇能进来，同时把「距今天数」一起返回，提示词
    与页面据此标明「最新一篇已是 N 个月前」，不会被当成新观点。

    零覆盖（三年内一篇都没有）返回 ``available=False, empty=True``：这是「这只票没有
    卖方覆盖」的**事实**，与接口故障是两回事，页面显示「无覆盖」而不是「未配置」。
    """
    today = _dt.date.today()
    begin = today - _dt.timedelta(days=365 * 3)
    params = {
        "industryCode": "*",
        "pageSize": max(1, min(limit, 20)),
        "industry": "*",
        "pageNo": 1,
        "qType": 0,
        "code": code,
        "beginTime": begin.isoformat(),
        "endTime": today.isoformat(),
    }
    try:
        payload = _get_json(
            "https://reportapi.eastmoney.com/report/list",
            params,
            referer="https://data.eastmoney.com/report/",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("取研报失败 %s：%s", code, exc)
        return {"available": False, "reason": f"研报接口不可用：{exc}"}

    rows = (payload or {}).get("data") or []
    if not rows:
        # 研报库空 ≠ 没有券商观点：再看 F10 机构评级/盈利预测，两边都空才是「真无覆盖」。
        forecast = load_forecast(code)
        if forecast.get("available"):
            return {
                "available": True,
                "window_years": 3,
                "hits": 0,
                "items": [],
                "ratings": {},
                "newest_age_days": None,
                "forecast": forecast,
                "channel": "机构评级统计（东财 F10）",
                "reason": "研报库近三年无文章，改用东财 F10 的机构评级/盈利预测",
            }
        return {
            "available": False,
            "empty": True,
            "reason": "研报库近三年 0 篇、机构预测库 0 条（已核实的空结果，不是取数失败）",
        }

    items = []
    ratings: dict[str, int] = {}
    for row in rows:
        rating = str(row.get("emRatingName") or "").strip()
        if rating:
            ratings[rating] = ratings.get(rating, 0) + 1
        items.append(
            {
                "date": str(row.get("publishDate") or "")[:10],
                "org": row.get("orgSName") or row.get("orgName"),
                "title": str(row.get("title") or "").strip(),
                "rating": rating or None,
                "rating_change": str(row.get("ratingChange") or "").strip() or None,
                "target_price": _float(row.get("indvAimPriceT")),
                "pe_this_year": _float(row.get("predictThisYearPe")),
                "pe_next_year": _float(row.get("predictNextYearPe")),
            }
        )
    # 最新一篇距今多久：模型很容易把三年前的点评当成「最新观点」，这个数字直接给它。
    newest_age = _days_since(items[0]["date"], today) if items else None
    return {
        "available": True,
        "window_years": 3,
        "hits": (payload or {}).get("hits") or len(items),
        "items": items,
        "ratings": ratings,
        "newest_age_days": newest_age,
    }


def _days_since(value: str, today: _dt.date) -> Optional[int]:
    try:
        return (today - _dt.date.fromisoformat(value[:10])).days
    except (TypeError, ValueError):
        return None


# ── 龙虎榜（免 key）─────────────────────────────────────────────────────


def _billboard_last_date(code: str) -> Optional[str]:
    """历史上最后一次上榜日期（不设日期窗）。取不到就返回 None，不当成「没记录」。"""
    try:
        payload = _get_json(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            {
                "reportName": "RPT_DAILYBILLBOARD_DETAILS",
                "columns": "SECURITY_CODE,TRADE_DATE",
                "pageNumber": 1,
                "pageSize": 1,
                "sortColumns": "TRADE_DATE",
                "sortTypes": -1,
                "source": "WEB",
                "client": "WEB",
                "filter": f'(SECURITY_CODE="{code}")',
            },
            referer="https://data.eastmoney.com/stock/lhb.html",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("回查龙虎榜历史失败 %s：%s", code, exc)
        return None
    rows = ((payload or {}).get("result") or {}).get("data") or []
    if not rows:
        return None
    return str(rows[0].get("TRADE_DATE") or "")[:10] or None


def load_billboard(code: str, limit: int = 5) -> dict[str, Any]:
    """个股最近上榜记录（东财数据中心 ``RPT_DAILYBILLBOARD_DETAILS``，免费）。

    「近一年没上过榜」是正常结果，不是故障 —— 返回 ``available=False`` 并写明原因，
    这样模型不会把「没查」当成「查过且无异常」。
    """
    try:
        payload = _get_json(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            {
                "reportName": "RPT_DAILYBILLBOARD_DETAILS",
                "columns": "ALL",
                "pageNumber": 1,
                "pageSize": max(1, min(limit, 10)),
                "sortColumns": "TRADE_DATE",
                "sortTypes": -1,
                "source": "WEB",
                "client": "WEB",
                # 限定近一年：不加日期会翻出 2007 年的上榜记录，模型会把十几年前
                # 的异动当成近期证据（实测 600519 返回 2013/2007 两条）。
                "filter": (
                    f'(SECURITY_CODE="{code}")(TRADE_DATE>=\''
                    f'{(_dt.date.today() - _dt.timedelta(days=365)).isoformat()}\')'
                ),
            },
            referer="https://data.eastmoney.com/stock/lhb.html",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("取龙虎榜失败 %s：%s", code, exc)
        return {"available": False, "reason": f"龙虎榜接口不可用：{exc}"}

    rows = ((payload or {}).get("result") or {}).get("data") or []
    if not rows:
        # 「近一年没上榜」要么是这只票真安静，要么是我这一次漏了 —— 光凭空数组
        # 分不清。补一次不带日期窗的查询，拿到历史上最后一次上榜日期，页面就能写
        # 「接口正常、近一年确实没上榜（最近一次 2013-01-28）」，可核对、不是猜。
        last_date = _billboard_last_date(code)
        if last_date is None:
            return {
                "available": False,
                "empty": True,
                "verified": True,
                "reason": "该股历史全量无上榜记录",
            }
        years = _days_since(last_date, _dt.date.today())
        years_txt = f"，{years // 365} 年前" if years is not None and years >= 365 else ""
        return {
            "available": False,
            "empty": True,
            "verified": True,
            "last_date": last_date,
            "reason": f"近一年未上榜，最近一次 {last_date}{years_txt}",
        }

    items = [
        {
            "date": str(row.get("TRADE_DATE") or "")[:10],
            "reason": str(row.get("EXPLANATION") or "").strip(),
            "note": str(row.get("EXPLAIN") or "").strip(),
            "net_buy": row.get("BILLBOARD_NET_AMT"),
            "buy": row.get("BILLBOARD_BUY_AMT"),
            "sell": row.get("BILLBOARD_SELL_AMT"),
            "change_pct": row.get("CHANGE_RATE"),
            "d5_return": row.get("D5_CLOSE_ADJCHRATE"),
        }
        for row in rows
    ]
    return {"available": True, "items": items}


# ── 北向资金：季度持股 + 十大成交活跃股 ──────────────────────────────────


def _market_prefix(code: str) -> str:
    """6 位代码 → 交易所前缀（沪 6/9、深 0/3、北 4/8）。"""
    if code.startswith(("6", "9")):
        return "SH"
    if code.startswith(("4", "8")):
        return "BJ"
    return "SZ"


def load_northbound_holding(code: str) -> dict[str, Any]:
    """北向**季度持股**（东财 ``RPT_MUTUAL_HOLDSTOCKNORTH_STA``，免费、免 key）。

    2024-08-19 之后港交所把北向持股明细改成按季度披露，所以这里只有最近一个季末
    的持股快照（实测截至 2026-09-30）。它回答的是「外资还拿着多少」，不回答
    「昨天买了多少」。有这条，绝大多数票就不再是「未配置」。
    """
    try:
        payload = _get_json(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            {
                "reportName": "RPT_MUTUAL_HOLDSTOCKNORTH_STA",
                "columns": "ALL",
                "pageNumber": 1,
                "pageSize": 1,
                "sortColumns": "TRADE_DATE",
                "sortTypes": -1,
                "source": "WEB",
                "client": "WEB",
                "filter": f'(SECURITY_CODE="{code}")',
            },
            referer="https://data.eastmoney.com/hsgtcg/",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("取北向持股失败 %s：%s", code, exc)
        return {"available": False, "reason": f"北向持股接口不可用：{exc}"}

    rows = ((payload or {}).get("result") or {}).get("data") or []
    if not rows:
        return {"available": False, "empty": True, "reason": "没有北向持股披露记录"}
    row = rows[0]
    return {
        "available": True,
        "date": str(row.get("TRADE_DATE") or "")[:10],
        "hold_shares": row.get("HOLD_SHARES"),
        "hold_market_cap": row.get("HOLD_MARKET_CAP"),
        # 占流通股比 / 占总股本比：两个都给，提示词里用的是流通股比
        "float_ratio": row.get("FREE_SHARES_RATIO"),
        "total_ratio": row.get("TOTAL_SHARES_RATIO"),
        "quarterly": True,
    }


def load_northbound(code: str, limit: int = 10, lookback_days: int = 60) -> dict[str, Any]:
    """北向资金：**季度持股快照** + 每日十大成交活跃股（两块都免费、免 key）。

    为什么不是「北向净买额」
    ------------------------
    港交所明示：自 2024-08-19 起沪深港通北向**持股明细改为按季度披露**，逐日个股
    净买额也随之停止——这个字段在免费源里已经不存在了，不是接入问题。能拿到的两块：

    1. 季度持股（``load_northbound_holding``）：外资还持有多少股、占流通股几成；
    2. 十大成交活跃股（``RPT_MUTUAL_TOP10DEAL``）：当日北向买卖有多活跃。

    合并口径：只要**持股快照**取到就算「已接入」（绝大多数票都有），十大活跃股是
    加分项。「没进前十」不再是数据缺口，只在提示词里注明「近 60 天未进前十」。
    """
    holding = load_northbound_holding(code)
    today = _dt.date.today()
    begin = today - _dt.timedelta(days=lookback_days)
    items: list[dict[str, Any]] = []
    top_error: Optional[str] = None
    try:
        payload = _get_json(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            {
                "reportName": "RPT_MUTUAL_TOP10DEAL",
                "columns": "SECURITY_CODE,SECURITY_NAME,TRADE_DATE,DEAL_AMT,DEAL_AMOUNT,"
                "MUTUAL_RATIO,RANK,CHANGE_RATE,CLOSE_PRICE",
                "pageNumber": 1,
                "pageSize": max(1, min(limit, 30)),
                "sortColumns": "TRADE_DATE",
                "sortTypes": -1,
                "source": "WEB",
                "client": "WEB",
                "filter": f'(SECURITY_CODE="{code}")(TRADE_DATE>=\'{begin.isoformat()}\')',
            },
            referer="https://data.eastmoney.com/hsgt/top10.html",
        )
        rows = ((payload or {}).get("result") or {}).get("data") or []
        items = [
            {
                "date": str(row.get("TRADE_DATE") or "")[:10],
                "rank": row.get("RANK"),
                # DEAL_AMT = 北向当日成交额（买+卖），DEAL_AMOUNT = 该股当日总成交额
                "northbound_deal": row.get("DEAL_AMT"),
                "stock_deal": row.get("DEAL_AMOUNT"),
                "ratio": row.get("MUTUAL_RATIO"),
                "change_pct": row.get("CHANGE_RATE"),
                "close": row.get("CLOSE_PRICE"),
            }
            for row in rows
        ]
    except Exception as exc:  # noqa: BLE001
        logger.warning("取北向活跃股失败 %s：%s", code, exc)
        top_error = f"北向活跃股接口不可用：{exc}"

    if holding.get("available"):
        return {
            "available": True,
            "holding": holding,
            "appearances": len(items),
            "latest": items[0] if items else None,
            "items": items,
            "empty": not items,
            "note": (
                None
                if items
                else f"近 {lookback_days} 天没有进入北向十大成交活跃股（不影响季度持股口径）"
            ),
            "top_error": top_error,
        }

    if items:  # 持股快照缺失但活跃股命中（少见）
        return {
            "available": True,
            "holding": None,
            "appearances": len(items),
            "latest": items[0],
            "items": items,
            "note": holding.get("reason"),
        }

    return {
        "available": False,
        "empty": True,
        "reason": holding.get("reason") or top_error or f"近 {lookback_days} 天没有进入北向十大成交活跃股",
        "note": "个股每日北向净买额自 2024-08-19 起不再披露；未上榜不代表外资在卖出",
    }


# ── 人气排名（替代社交情绪）──────────────────────────────────────────────


def load_popularity(code: str) -> dict[str, Any]:
    """东财人气榜排名 —— 替代需要第三方 apikey 的雪球 / Reddit 社交情绪。

    榜单接口只公开**前 100 名**（``pageNo`` 传 2 返回空，实测），也没有按代码查的入口，
    所以只能在这一百名里找自己；找不到就写「未进入前 100」。这是真实信息（这只票
    不在当日热门榜上），不当成失败，也不能写成「情绪高涨」。
    """
    symbol = ("SH" if code[:1] in ("6", "5", "9") else "SZ") + code
    scope = 100
    rank: Optional[int] = None
    try:
        payload = _post_json(
            "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
            {
                "appId": "appId01",
                "globalId": "786e4c21-70dc-435a-93bb-38",
                "marketType": "",
                "pageNo": 1,
                "pageSize": scope,
            },
            referer="https://guba.eastmoney.com/",
        )
        for row in (payload or {}).get("data") or []:
            if str(row.get("sc") or "").upper() == symbol:
                rank = int(row.get("rk") or 0) or None
                break
    except Exception as exc:  # noqa: BLE001
        logger.warning("取人气榜失败 %s：%s", code, exc)
        return {"available": False, "reason": f"人气榜接口不可用：{exc}"}

    return {"available": True, "rank": rank, "scope": scope}


# ── 事件与治理面：大宗交易 / 限售解禁 / 股东户数 / 分红送配 / 股权质押 ──────
#
# 这五块回答的是「谁在卖、谁马上要卖、筹码在集中还是分散、股东回报多少、
# 大股东有没有把股票押出去」。全部走东财数据中心公开接口，**免 key**，
# 与前面几块共用同一个「数据源」面板。
#
# 单位一律与别的接口交叉核过（不是照字段名猜）：这类表最容易出错的就是量纲，
# 差一个数量级，模型就会把「186 万股」写成「186 股」，而报告里看不出异常。

_DC = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_DC_REF = "https://data.eastmoney.com/"


def _dc_query(
    report: str,
    filt: str,
    *,
    sort: Optional[str] = None,
    types: int = -1,
    size: int = 5,
) -> list[dict[str, Any]]:
    """东财数据中心通用查询，返回 ``result.data``（空则 ``[]``）。"""
    params: dict[str, Any] = {
        "reportName": report,
        "columns": "ALL",
        "pageNumber": 1,
        "pageSize": size,
        "source": "WEB",
        "client": "WEB",
        "filter": filt,
    }
    if sort:
        params["sortColumns"] = sort
        params["sortTypes"] = types
    payload = _get_json(_DC, params, referer=_DC_REF)
    return ((payload or {}).get("result") or {}).get("data") or []


def _day(value: Any) -> Optional[str]:
    """``"2026-12-11 00:00:00"`` → ``"2026-12-11"``；脏值给 None。"""
    text = str(value or "")[:10]
    return text if len(text) == 10 and text[4] == "-" else None


def load_block_trades(code: str, *, limit: int = 5, lookback_days: int = 180) -> dict[str, Any]:
    """近期大宗交易（东财 ``RPT_DATA_BLOCKTRADE``）。

    单位（与成交额交叉核过）：``DEAL_PRICE`` 元、``DEAL_VOLUME`` 股、``DEAL_AMT`` 元；
    ``PREMIUM_RATIO`` 是**小数比率**（0.0003 = 溢价 0.03%），这里换成百分数，
    正 = 溢价成交、负 = 折价成交。

    为什么必须自己卡时间窗：这个接口默认按时间**正序**返回，不设窗口时
    600519 的第一条是 2017-12-04 —— 直接取 rows[0] 会把九年前的一笔当「最近的大宗」。
    """
    today = _dt.date.today()
    since = (today - _dt.timedelta(days=lookback_days)).isoformat()
    try:
        rows = _dc_query(
            "RPT_DATA_BLOCKTRADE",
            f'(SECURITY_CODE="{code}")(TRADE_DATE>=\'{since}\')',
            sort="TRADE_DATE",
            size=limit,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("取大宗交易失败 %s：%s", code, exc)
        return {"available": False, "reason": f"大宗交易接口不可用：{exc}"}

    items: list[dict[str, Any]] = []
    for row in rows:
        date = _day(row.get("TRADE_DATE"))
        if not date or date < since:
            # 接口万一忽略了日期过滤：宁可不给，也不能把旧记录写成「近期」
            continue
        premium = _float(row.get("PREMIUM_RATIO"))
        items.append(
            {
                "date": date,
                "price": _float(row.get("DEAL_PRICE")),
                "volume_shares": _float(row.get("DEAL_VOLUME")),
                "amount": _float(row.get("DEAL_AMT")),
                "premium_pct": round(premium * 100, 2) if premium is not None else None,
                "buyer": (row.get("BUYER_NAME") or "").strip() or None,
                "seller": (row.get("SELLER_NAME") or "").strip() or None,
            }
        )
    if not items:
        return {
            "available": False,
            "empty": True,
            "reason": f"近 {lookback_days} 天没有大宗交易记录（接口正常，是真实空结果）",
        }
    return {
        "available": True,
        "window_days": lookback_days,
        "count": len(items),
        "total_amount": sum(it.get("amount") or 0 for it in items),
        # 折价 >5% 的大宗通常是减持出货，溢价成交多为机构接盘：数量单独统计
        "discount_count": sum(1 for it in items if (it.get("premium_pct") or 0) < -5),
        "items": items,
    }


def _lift_item(row: dict[str, Any]) -> dict[str, Any]:
    ratio = _float(row.get("FREE_RATIO"))
    return {
        "date": _day(row.get("FREE_DATE")),
        "shares_wan": _float(row.get("CURRENT_FREE_SHARES")),
        "market_cap_wan": _float(row.get("LIFT_MARKET_CAP")),
        "type": (row.get("FREE_SHARES_TYPE") or "").strip() or None,
        "float_ratio_pct": ratio,
        "holders": row.get("BATCH_HOLDER_NUM"),
    }


def load_unlock(code: str, *, upcoming_days: int = 120, past_days: int = 365) -> dict[str, Any]:
    """限售解禁（东财 ``RPT_LIFT_STAGE``）。

    单位（以 002196 交叉核过：964.2 万股 × 约 3.98 元 ≈ 3837 万元市值）：
    ``CURRENT_FREE_SHARES`` **万股**、``LIFT_MARKET_CAP`` **万元**、
    ``FREE_RATIO`` 百分数（占流通股）。

    「未来要解禁」是还没释放的供给压力，「刚解禁过」是压力已经落地，两者含义相反，
    所以分成 ``upcoming`` / ``recent`` 两组，绝不混成一个列表让模型自己猜先后。
    """
    today = _dt.date.today()
    end = (today + _dt.timedelta(days=upcoming_days)).isoformat()
    begin = (today - _dt.timedelta(days=past_days)).isoformat()
    try:
        up_rows = _dc_query(
            "RPT_LIFT_STAGE",
            f'(SECURITY_CODE="{code}")(FREE_DATE>=\'{today.isoformat()}\')(FREE_DATE<=\'{end}\')',
            sort="FREE_DATE",
            types=1,
            size=5,
        )
        past_rows = _dc_query(
            "RPT_LIFT_STAGE",
            f'(SECURITY_CODE="{code}")(FREE_DATE<\'{today.isoformat()}\')(FREE_DATE>=\'{begin}\')',
            sort="FREE_DATE",
            size=3,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("取限售解禁失败 %s：%s", code, exc)
        return {"available": False, "reason": f"限售解禁接口不可用：{exc}"}

    upcoming = [_lift_item(r) for r in up_rows if _day(r.get("FREE_DATE"))]
    recent = [_lift_item(r) for r in past_rows if _day(r.get("FREE_DATE"))]
    if not upcoming and not recent:
        return {
            "available": False,
            "empty": True,
            "reason": (
                f"近 {past_days // 365} 年没有解禁记录、未来 {upcoming_days} 天也没有解禁安排"
                "（接口正常，真实空结果；全流通老股常见）"
            ),
        }
    return {
        "available": True,
        "upcoming": upcoming,
        "recent": recent,
        "next_date": upcoming[0]["date"] if upcoming else None,
        "next_shares_wan": upcoming[0]["shares_wan"] if upcoming else None,
    }


def load_holder_count(code: str) -> dict[str, Any]:
    """股东户数（东财 ``RPT_HOLDERNUMLATEST``，最新一期）。

    ``HOLDER_NUM_RATIO`` 是**百分数**（-6.09 = 减少 6.09%）、``AVG_MARKET_CAP`` 元/户、
    ``AVG_HOLD_NUM`` 股/户（茅台 2026-09-30：27.84 万户、户均 565 万元市值）。

    读法：户数**减少** = 筹码往少数人手里集中（通常偏多）；户数大增 = 筹码分散。
    但一期数据只是截面，别当成趋势 —— 所以同时给出上一期日期与变化量。
    """
    try:
        rows = _dc_query("RPT_HOLDERNUMLATEST", f'(SECURITY_CODE="{code}")', size=1)
    except Exception as exc:  # noqa: BLE001
        logger.warning("取股东户数失败 %s：%s", code, exc)
        return {"available": False, "reason": f"股东户数接口不可用：{exc}"}
    if not rows:
        return {
            "available": False,
            "empty": True,
            "reason": "没有股东户数披露记录（接口正常，真实空结果）",
        }
    row = rows[0]
    return {
        "available": True,
        "date": _day(row.get("END_DATE")),
        "prev_date": _day(row.get("PRE_END_DATE")),
        "holder_num": row.get("HOLDER_NUM"),
        "change": row.get("HOLDER_NUM_CHANGE"),
        "change_pct": _float(row.get("HOLDER_NUM_RATIO")),
        "avg_market_cap": _float(row.get("AVG_MARKET_CAP")),
        "avg_hold_shares": _float(row.get("AVG_HOLD_NUM")),
    }


def load_dividend(code: str, *, limit: int = 5) -> dict[str, Any]:
    """分红送配（东财 ``RPT_SHAREBONUS_DET``，按除权日倒序近 ``limit`` 次）。

    单位：``PRETAX_BONUS_RMB`` 元/**每 10 股**、``BONUS_IT_RATIO`` 送股/10 股、
    ``BONUS_RATIO`` 转增/10 股（茅台 2001 年报那行是「10 派 6 元」，与 6.0 对得上）。

    只给「税前的每 10 股」原值，不替模型折算股息率 —— 股息率要用当日股价算，
    折错了它不会自己发现。还没到除权日的标 ``planned=True``。
    """
    today = _dt.date.today()
    try:
        rows = _dc_query(
            "RPT_SHAREBONUS_DET",
            f'(SECURITY_CODE="{code}")',
            sort="EX_DIVIDEND_DATE",
            size=limit,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("取分红送配失败 %s：%s", code, exc)
        return {"available": False, "reason": f"分红送配接口不可用：{exc}"}
    items: list[dict[str, Any]] = []
    for row in rows:
        ex_date = _day(row.get("EX_DIVIDEND_DATE"))
        items.append(
            {
                "report_date": _day(row.get("REPORT_DATE")),
                "plan_date": _day(row.get("PLAN_NOTICE_DATE")),
                "ex_date": ex_date,
                "cash_per_10": _float(row.get("PRETAX_BONUS_RMB")),
                "bonus_per_10": _float(row.get("BONUS_IT_RATIO")),
                "transfer_per_10": _float(row.get("BONUS_RATIO")),
                "progress": (row.get("ASSIGN_PROGRESS") or "").strip() or None,
                "planned": bool(ex_date and ex_date > today.isoformat()),
            }
        )
    if not items:
        return {
            "available": False,
            "empty": True,
            "reason": "没有分红送配记录（接口正常，真实空结果）",
        }
    done = [it for it in items if not it["planned"]]
    return {
        "available": True,
        "count": len(items),
        "latest_ex_date": done[0]["ex_date"] if done else None,
        "items": items,
    }


def load_pledge(code: str) -> dict[str, Any]:
    """股权质押（东财 ``RPT_CSDC_LIST_NEWEST``，最新快照）。

    单位（三个数互相核过：186.3 万股 × 1542 元 ≈ 28.7 亿元）：
    ``PLEDGE_RATIO`` 百分数（质押股数占总股本）、``REPURCHASE_BALANCE`` **万股**、
    ``PLEDGE_MARKET_CAP`` **万元**。

    读法：比例高（>30%）说明大股东资金紧张、有平仓风险；0.1% 这种是正常水平。
    比例低不等于「利好」，只能说明没有质押风险这一项。
    """
    try:
        rows = _dc_query("RPT_CSDC_LIST_NEWEST", f'(SECURITY_CODE="{code}")', size=1)
    except Exception as exc:  # noqa: BLE001
        logger.warning("取股权质押失败 %s：%s", code, exc)
        return {"available": False, "reason": f"股权质押接口不可用：{exc}"}
    if not rows:
        return {
            "available": False,
            "empty": True,
            "reason": "没有股权质押记录（接口正常，真实空结果）",
        }
    row = rows[0]
    ratio = _float(row.get("PLEDGE_RATIO"))
    return {
        "available": True,
        "date": _day(row.get("TRADE_DATE")),
        "ratio_pct": ratio,
        "pledged_shares_wan": _float(row.get("REPURCHASE_BALANCE")),
        "market_cap_wan": _float(row.get("PLEDGE_MARKET_CAP")),
        "deal_num": row.get("PLEDGE_DEAL_NUM"),
        # 风险档由代码算，不让模型自由裁量：>30% 才算高质押
        "risk": "high" if (ratio or 0) > 30 else ("mid" if (ratio or 0) > 10 else "low"),
    }

