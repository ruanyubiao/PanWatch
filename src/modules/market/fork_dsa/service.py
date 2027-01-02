"""编排：取数 → 拼提示词 → 调模型 → 解析 → 落库。

为什么在后台线程里跑
--------------------
一次分析要打 3 个外网接口 + 一次大模型（实测 1~3 分钟）。DSA 自己也是
``async_mode`` + 轮询，这里照抄这个交互：接口立刻返回 ``report_id``，页面按
``status`` 轮询。线程里自己开 DB session —— SQLAlchemy 的 session 不能跨线程用。

模型选择
--------
``get_configured_failover_client(db, model_id)``：model_id 为空时取库里的默认模型，
与助手/组合页共用同一套「主模型 + 备选」链路。**不新拉 key**，也不写应用库。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from . import (
    data,
    predict_link,
    prompt as prompt_mod,
    queue,
    schema,
    sources,
    store,
    technical,
)

logger = logging.getLogger(__name__)


def _avail(block: dict[str, Any]) -> Any:
    """把数据的 available/empty 映射成面板三态：True / "empty" / False。"""
    if block.get("available"):
        return True
    return "empty" if block.get("empty") else False


def _sources_with_notes(
    rows: list[dict[str, Any]], extras: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """给个别模块补具体说明，并把「来源退化」标出来。

    两种用法：
    - ``degraded``：主源不可用、换了兜底源（例如板块用库内证监会行业）。
      状态仍是 ``ok``（确实取到了数据），但要额外给 ``degraded=True`` 和
      替换后的 ``source``，页面据此打「降级」标记 —— 不标的话会被读成
      「东财行业口径」，那是另一回事。
    - ``status == "empty"`` 的具体原因（例如龙虎榜最近一次上榜日期）。
      通用文案只说明「没数据」，带上日期才能一眼判断「真安静」还是「没取到」。
    """
    for row in rows:
        block = extras.get(row.get("key") or "")
        if not block:
            continue
        if block.get("degraded"):
            row["degraded"] = True
            if block.get("degraded_source"):
                row["source"] = block["degraded_source"]
            reason = block.get("reason")
            if reason:
                row["note"] = f"{row['note']}；{reason}" if row.get("note") else reason
            continue
        if row.get("status") != "empty":
            continue
        reason = block.get("reason")
        if reason:
            row["note"] = f"{row['note']}；{reason}" if row.get("note") else reason
    return rows


def _collect(symbol: str, name: Optional[str]) -> dict[str, Any]:
    """取齐所有数据，返回 (snapshot, boards, flow, news, limitations)。"""
    limitations: list[str] = []
    snapshot = data.load_market_snapshot(symbol)
    if not snapshot.get("available"):
        raise data.MarketDataUnavailable(snapshot.get("reason") or "行情数据不可用")

    boards = data.load_boards(symbol)
    if not boards.get("available"):
        limitations.append("板块归属未纳入（东财板块接口不可用）")
    elif boards.get("degraded"):
        # 降级不是「没取到」，必须写清口径差异：只有行业、且是证监会分类
        limitations.append(
            "板块归属已降级（东财接口不可用，行业用证监会分类，地区与概念本次没有）"
        )

    flow = data.load_capital_flow(symbol)
    if not flow.get("available"):
        limitations.append("主力资金流未纳入（东财资金流接口不可用）")
    elif flow.get("degraded"):
        # 降级不是「没取到」，但口径变了，必须写清 —— 否则会被读成东财主力净额
        limitations.append(
            "主力资金流已降级（东财接口不可用，用库内量价推算的流向代理，不是主力净额口径）"
        )

    news = data.load_news(snapshot.get("name") or name or symbol)
    if not news.get("available"):
        limitations.append("新闻面未纳入（东财新闻搜索无结果或不可用）")

    # 消息面 / 杠杆面：全部免费免 key（财联社用网页签名，不是账号密钥）。
    # 每一块都是尽力而为，取不到就进 limitations，绝不用空字符串冒充「已查」。
    announcements = sources.load_announcements(symbol)
    if not announcements.get("available"):
        limitations.append(f"公司公告未纳入（{announcements.get('reason') or '无公告'}）")

    margin = sources.load_margin(symbol)
    if not margin.get("available"):
        reason = margin.get("reason") or "无两融数据"
        if margin.get("is_target") is False:
            # 已核实的「不是标的」不是数据缺口，是这只票本来就没有杠杆数据
            limitations.append(f"融资融券不适用：{reason}")
        else:
            limitations.append(f"融资融券未纳入（{reason}）")

    flash = sources.load_flash_news(snapshot.get("name") or name)
    if not flash.get("available"):
        limitations.append(f"7×24 快讯未纳入（{flash.get('reason') or '无快讯'}）")

    # 卖方观点 / 资金异动 / 讨论热度：三块都免 key，「零条」是正常结果而不是故障，
    # 但两种情形在 limitations 里要能区分开（无覆盖 vs 接口挂了）。
    research = sources.load_research(symbol)
    if not research.get("available"):
        reason = research.get("reason") or "无研报"
        if research.get("empty"):
            # 已核实的「零覆盖」是事实（研报库与机构预测库都空），不是取数失败
            limitations.append(f"机构研报无覆盖：{reason}")
        else:
            limitations.append(f"机构研报未纳入（{reason}）")

    billboard = sources.load_billboard(symbol)
    if not billboard.get("available"):
        reason = billboard.get("reason") or "无上榜记录"
        if billboard.get("empty"):
            # 接口正常但真的没上榜：这是事实，不是缺数据 —— 写法上就要区分开，
            # 而且带上「最近一次」日期，用户/模型都能自己核对。
            limitations.append(f"龙虎榜近一年无记录：{reason}")
        else:
            limitations.append(f"龙虎榜未纳入（{reason}）")

    popularity = sources.load_popularity(symbol)
    if not popularity.get("available"):
        limitations.append(f"人气排名未纳入（{popularity.get('reason') or '无排名'}）")

    northbound = sources.load_northbound(symbol)
    if not northbound.get("available"):
        limitations.append(f"北向资金未纳入（{northbound.get('reason') or '无北向活跃数据'}）")

    # 事件与治理面：五块都免 key，「零条」在这几张表里是常态（全流通老股没有解禁、
    # 干净公司没有质押），所以空结果和接口失败在 limitations 里必须分开写。
    block_trade = sources.load_block_trades(symbol)
    if not block_trade.get("available"):
        reason = block_trade.get("reason") or "无大宗交易"
        if block_trade.get("empty"):
            limitations.append(f"大宗交易近半年无记录：{reason}")
        else:
            limitations.append(f"大宗交易未纳入（{reason}）")

    unlock = sources.load_unlock(symbol)
    if not unlock.get("available"):
        reason = unlock.get("reason") or "无解禁记录"
        if unlock.get("empty"):
            limitations.append(f"限售解禁无安排：{reason}")
        else:
            limitations.append(f"限售解禁未纳入（{reason}）")

    holders = sources.load_holder_count(symbol)
    if not holders.get("available"):
        reason = holders.get("reason") or "无股东户数"
        if holders.get("empty"):
            limitations.append(f"股东户数无披露：{reason}")
        else:
            limitations.append(f"股东户数未纳入（{reason}）")

    dividend = sources.load_dividend(symbol)
    if not dividend.get("available"):
        reason = dividend.get("reason") or "无分红记录"
        if dividend.get("empty"):
            limitations.append(f"分红送配无记录：{reason}")
        else:
            limitations.append(f"分红送配未纳入（{reason}）")

    pledge = sources.load_pledge(symbol)
    if not pledge.get("available"):
        reason = pledge.get("reason") or "无质押记录"
        if pledge.get("empty"):
            limitations.append(f"股权质押无记录：{reason}")
        else:
            limitations.append(f"股权质押未纳入（{reason}）")

    phase = data.market_phase()
    if phase.get("calendar") == "approx":
        limitations.append("交易日历不可用（行情库与指数快照都没取到），市场阶段按工作日近似")
    elif phase.get("calendar") == "db_approx":
        last_day = phase.get("last_trade_date") or "未知"
        limitations.append(
            f"交易日历已退到 trade_calendar（今天还没入库、实时指数快照不可用），"
            f"上一交易日 {last_day}，今天是否开市按工作日近似"
        )

    for key, label in (
        ("ma20", "MA20"),
        ("ma60", "MA60"),
        ("pe_ttm", "PE(TTM)"),
        ("turnover_rate", "换手率"),
    ):
        if snapshot.get(key) is None:
            limitations.append(f"{label} 缺失（新股或历史数据不足）")
    if not (snapshot.get("tech") or {}).get("support"):
        limitations.append("技术面支撑/压力位缺失")

    return {
        "snapshot": snapshot,
        "boards": boards,
        "flow": flow,
        "news": news,
        "announcements": announcements,
        "margin": margin,
        "flash": flash,
        "research": research,
        "billboard": billboard,
        "popularity": popularity,
        "northbound": northbound,
        "block_trade": block_trade,
        "unlock": unlock,
        "holders": holders,
        "dividend": dividend,
        "pledge": pledge,
        "phase": phase,
        "limitations": limitations,
        # 页面「数据源」面板要的行：每个模块一条，状态 ok / empty / unavailable
        # （需要 apikey / 付费源的模块不会出现在清单里）
        "sources": _sources_with_notes(
            sources.module_status(
                {
                    "market": True,
                    "boards": _avail(boards),
                    "capital_flow": _avail(flow),
                    "news": _avail(news),
                    "announcements": _avail(announcements),
                    "margin": _avail(margin),
                    "flash": _avail(flash),
                    "research": _avail(research),
                    "billboard": _avail(billboard),
                    "popularity": _avail(popularity),
                    "northbound": _avail(northbound),
                    "block_trade": _avail(block_trade),
                    "unlock": _avail(unlock),
                    "holders": _avail(holders),
                    "dividend": _avail(dividend),
                    "pledge": _avail(pledge),
                }
            ),
            {
                # 空结果的「具体日期」比通用文案有用：页面上直接能看到最近一次上榜是哪年
                "billboard": billboard,
                # 板块可能降级到库内证监会行业，面板要标出来
                "boards": boards,
                # 资金流可能降级成库内量价推算的代理值，口径不同必须标
                "capital_flow": flow,
            },
        ),
    }


def _run_model(
    collected: dict[str, Any], *, db: Any, model_id: Optional[int]
) -> tuple[dict[str, Any], Optional[str]]:
    """调模型并解析；JSON 解析失败重试一次（DSA 的口径：不要静默返回半份）。"""
    from src.platform.ai.ai_failover import get_configured_failover_client

    user_prompt = prompt_mod.build_user_prompt(
        snapshot=collected["snapshot"],
        phase=collected["phase"],
        boards=collected["boards"],
        flow=collected["flow"],
        news=collected["news"],
        limitations=collected["limitations"],
        announcements=collected.get("announcements"),
        margin=collected.get("margin"),
        flash=collected.get("flash"),
        research=collected.get("research"),
        billboard=collected.get("billboard"),
        popularity=collected.get("popularity"),
        northbound=collected.get("northbound"),
        block_trade=collected.get("block_trade"),
        unlock=collected.get("unlock"),
        holders=collected.get("holders"),
        dividend=collected.get("dividend"),
        pledge=collected.get("pledge"),
    )
    client = get_configured_failover_client(db, model_id)

    async def _call(extra: str = "") -> str:
        return await client.chat(
            prompt_mod.SYSTEM_PROMPT,
            user_prompt + extra,
            temperature=0.3,
        )

    text = asyncio.run(_call())
    try:
        raw = schema.parse_llm_json(text)
    except schema.ReportParseError as exc:
        logger.warning("DSA2 首次解析失败，重试一次：%s", exc)
        retry_prompt = (
            "\n\n## 重要\n上一次输出无法解析（" + str(exc) + "）。请只输出一个合法 JSON 对象，"
            "不要代码块围栏、不要任何前后说明。"
        )
        text = asyncio.run(_call(retry_prompt))
        raw = schema.parse_llm_json(text)

    model_label = getattr(client, "used_model_label", None) or getattr(client, "model", None)
    return raw, model_label


def _worker(symbol: str, name: Optional[str], model_id: Optional[int], report_id: int) -> None:
    # 先原子认领 queued → running（顺带写 started_at）。认领失败说明排队期间被删掉了，
    # 直接放弃：用户点过「删除」的任务不能再偷偷烧一次 token。
    if not store.mark_running(report_id):
        logger.info("深度分析2 任务 %s 已取消，跳过", report_id)
        return
    db = None
    try:
        from src.platform.persistence.database import SessionLocal

        db = SessionLocal()
        collected = _collect(symbol, name)
        raw, model_label = _run_model(collected, db=db, model_id=model_id)

        snapshot = collected["snapshot"]
        tags = (collected["boards"].get("tags") or []) if collected["boards"].get("available") else []
        meta = {
            "stock_code": symbol,
            "stock_name": name or snapshot.get("name"),
            "current_price": snapshot.get("price"),
            "change_pct": snapshot.get("change_pct"),
            # 头部日期取「数据实际是哪一天的」：盘中给快照日期（今天），收盘后给日线日期
            "asof": snapshot.get("quote_date") or snapshot.get("asof"),
            "bar_asof": snapshot.get("asof"),
            "intraday": bool(snapshot.get("intraday")),
            "quote_time": snapshot.get("quote_time"),
            "created_at": store._now(),
            "market_phase": collected["phase"].get("phase"),
            "market_phase_label": collected["phase"].get("label"),
            "model_used": model_label,
            "report_type": "dsa2",
        }
        report = schema.normalize(
            raw,
            meta=meta,
            sectors=tags,
            limitations=collected["limitations"],
            fallback_name=snapshot.get("name"),
        )
        report["details"]["capital_flow"] = collected["flow"]
        report["details"]["news"] = collected["news"]
        report["details"]["announcements"] = collected.get("announcements") or {"available": False}
        report["details"]["margin"] = collected.get("margin") or {"available": False}
        report["details"]["flash"] = collected.get("flash") or {"available": False}
        report["details"]["research"] = collected.get("research") or {"available": False}
        report["details"]["billboard"] = collected.get("billboard") or {"available": False}
        report["details"]["popularity"] = collected.get("popularity") or {"available": False}
        report["details"]["northbound"] = collected.get("northbound") or {"available": False}
        # 事件与治理面五块也落库：页面不靠它渲染（靠上面的 sources 面板），
        # 但排障时「这条缺口是接口挂了还是本来就没有」只能从这里看原文。
        for _key in ("block_trade", "unlock", "holders", "dividend", "pledge"):
            report["details"][_key] = collected.get(_key) or {"available": False}
        # 数据源面板（页面渲染用）。历史报告没有这一项，前端要能容忍缺失。
        report["details"]["sources"] = collected.get("sources") or sources.module_status({})
        # 技术面快照：与报告一起存，旧报告永远显示旧数据（用户口径：报告可能是
        # 3 天前的，今天打开不能给今天的技术指标）。页面只读它，不现取。
        report["details"]["technical"] = technical.build(snapshot)
        # 模型预测快照：同样存时点，页面显示时带上它自己的 trade_date。
        report["details"]["prediction"] = predict_link.snapshot(symbol)
        report["details"]["data_sources"] = [
            "本机行情库（日线/均线/技术指标）",
            "东财板块归属",
            "东财主力资金流",
            "东财新闻搜索",
            "东财公司公告",
            "东财融资融券",
            "财联社 7×24 快讯",
            "东财研报中心",
            "东财龙虎榜",
            "东财人气榜",
            "东财沪深港通十大成交活跃股",
            "东财大宗交易",
            "东财限售解禁",
            "东财股东户数",
            "东财分红送配",
            "东财股权质押",
        ]
        store.finish(report_id, report, model_label)
    except Exception as exc:  # noqa: BLE001 - 任何失败都要落成 failed，不能留 running
        logger.exception("DSA2 分析失败 %s", symbol)
        store.fail(report_id, f"{type(exc).__name__}: {exc}")
    finally:
        if db is not None:
            db.close()


def start(symbol: str, name: Optional[str] = None, model_id: Optional[int] = None) -> dict[str, Any]:
    """入队一次分析（单消费者 FIFO，与 PanWatch 分析队列无关）。

    同一只票已在队列里（排队中或运行中）就复用它 —— 连点两次不重复烧 token。
    返回值多一个 ``queue_position``：0 = 立刻就是下一个/正在跑，N = 前面还有 N 个。
    """
    return queue.enqueue(symbol, name, model_id)


def queue_list() -> list[dict[str, Any]]:
    """队列快照：运行中的第一，其余按入队顺序。每项带 queue_position（等待位次）。"""
    rows = store.queue_rows()
    for row in rows:
        row["queue_position"] = store.queue_position(row["id"])
    return rows


def cancel(report_id: int) -> Optional[str]:
    """删除队列项（排队中→删行，运行中→标 cancelled）。不在队列里返回 None。"""
    return store.cancel(report_id)


def run_sync(symbol: str, name: Optional[str] = None, model_id: Optional[int] = None) -> dict[str, Any]:
    """同步跑一次（脚本/测试用，接口不用这个）。"""
    report_id = store.create(symbol, name)
    _worker(symbol, name, model_id, report_id)
    row = store.get(report_id)
    if not row:
        raise RuntimeError("报告写入失败")
    return row
