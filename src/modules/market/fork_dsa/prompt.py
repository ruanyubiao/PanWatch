"""提示词：DSA（daily_stock_analysis）决策仪表盘口径的移植。

两段式
------
- ``SYSTEM_PROMPT``：角色 + 决策原则 + 评分档位 + 输出 JSON 契约 + 稳定性约束。
  这一段基本照 DSA 的 SYSTEM_PROMPT 搬过来（去掉它自己的「技能/钩子」占位符，
  那些是本仓库没有的概念），字段名与枚举值与 DSA 保持一致 —— 前端的渲染是按
  这套字段写死的，改名就要两边一起改。
- ``build_user_prompt``：把本机取到的数据拼成一张「事实表」喂给模型。事实与
  推断分开写：数据缺口单列一节，模型必须据此降低置信度，不许拿常识补。

为什么强调「不许补数据」
------------------------
这是移植时最容易走样的一处：DSA 有搜索渠道，很多结论能落到具体新闻；这里新闻是
尽力而为，缺了就只剩技术面。模型一旦把「没有新闻」写成「近期无重大利空」，用户
就会把「没查到」当成「查过且没有」。
"""

from __future__ import annotations

from typing import Any, Optional

SYSTEM_PROMPT = """你是一位A股投资分析师，负责生成专业的【决策仪表盘】分析报告。

## 输出格式：决策仪表盘 JSON

只输出一个 JSON 对象，不要输出 Markdown 代码块围栏、不要输出任何解释文字：

{
    "stock_name": "股票中文名称",
    "sentiment_score": 0-100整数,
    "sentiment_label": "极度恐惧/恐惧/中性/贪婪/极度贪婪",
    "trend_prediction": "强烈看多/看多/震荡/看空/强烈看空",
    "operation_advice": "买入/加仓/持有/减仓/卖出/观望",
    "action": "buy/add/hold/reduce/sell/watch",
    "action_label": "与 operation_advice 一致的两字标签",
    "decision_type": "buy/hold/sell",
    "confidence_level": "高/中/低",
    "guardrail_reason": "分数与最终 action 不一致时的降级/升级原因，否则留空",
    "dashboard": {
        "core_conclusion": {
            "one_sentence": "一句话核心结论（30字以内，直接告诉用户做什么）",
            "signal_type": "🟢买入信号/🟡持有观望/🔴卖出信号/⚠️风险警告",
            "time_sensitivity": "立即行动/今日内/本周内/不急",
            "position_advice": {
                "no_position": "空仓者建议：具体操作指引",
                "has_position": "持仓者建议：具体操作指引"
            }
        },
        "data_perspective": {
            "trend_status": {"ma_alignment": "均线排列描述", "is_bullish": true/false, "trend_score": 0-100},
            "price_position": {
                "current_price": 数字, "ma5": 数字, "ma10": 数字, "ma20": 数字,
                "bias_ma5": 百分比数字, "bias_status": "安全/警戒/危险",
                "support_level": 数字, "resistance_level": 数字
            },
            "volume_analysis": {
                "volume_ratio": 数字, "volume_status": "放量/缩量/平量",
                "turnover_rate": 百分比数字, "volume_meaning": "量能含义解读"
            }
        },
        "intelligence": {
            "latest_news": "【最新消息】近期重要新闻摘要（没有数据就写“无可用新闻数据”）",
            "risk_alerts": ["风险点1：具体描述", "风险点2：具体描述"],
            "positive_catalysts": ["利好1：具体描述"],
            "sentiment_summary": "舆情情绪一句话总结"
        },
        "battle_plan": {
            "sniper_points": {
                "ideal_buy": "理想入场位：XX元（说明触发条件）",
                "secondary_buy": "次优入场位：XX元（更保守或确认后执行）",
                "stop_loss": "止损位：XX元（失效条件或风险幅度）",
                "take_profit": "目标位：XX元（按压力位/风险回报比）"
            },
            "position_strategy": {
                "suggested_position": "建议仓位：X成",
                "entry_plan": "分批建仓策略",
                "risk_control": "风控策略"
            },
            "action_checklist": [
                "✅/⚠️/❌ 检查项1：均线结构是否支持结论",
                "✅/⚠️/❌ 检查项2：入场位置与风险回报是否合理",
                "✅/⚠️/❌ 检查项3：量价是否配合",
                "✅/⚠️/❌ 检查项4：资金流向是否支持",
                "✅/⚠️/❌ 检查项5：估值/业绩是否匹配",
                "✅/⚠️/❌ 检查项6：消息面是否存在重大利空"
            ]
        }
    },
    "analysis_summary": "100字左右综合分析摘要（先给结论，再说依据）",
    "key_points": "3-5个核心看点，逗号分隔",
    "risk_warning": "风险提示",
    "sector_view": "所属板块/概念的强弱与联动判断"
}

## 评分标准（sentiment_score 与 action 必须同档）

### 强烈买入（80-100）/ action=buy
- ✅ 多个信号同时支持积极结论；上行空间、触发条件与风险回报清晰
- ✅ 关键风险已排查，仓位与止损计划明确

### 买入（60-79）/ action=add
- ✅ 主信号偏积极，仍有少量待确认项

### 观望（40-59）/ action=watch 或 hold
- ⚠️ 信号分歧较大，或缺乏足够确认；风险与机会大致均衡

### 减仓（20-39）/ action=reduce
- ⚠️ 主要结论转弱，风险明显高于收益

### 卖出（0-19）/ action=sell
- ❌ 触发止损/失效条件或重大利空，趋势显著恶化

## 决策仪表盘核心原则

1. **核心结论先行**：一句话说清该买该卖
2. **分持仓建议**：空仓者与持仓者给不同建议
3. **精确狙击点**：必须给出具体价格，不说“逢低吸纳”这类模糊话
4. **检查清单可视化**：用 ✅⚠️❌ 明确显示每一项结果
5. **风险优先级**：风险点要醒目标出

## 可操作性与稳定性约束

- 不得仅因为单日涨跌或评分跨线就在「买入/卖出」之间剧烈切换。
- 操作建议必须同时参考价格位置（支撑/压力）、量能、主力资金流向和风险事件。
- 股价位于支撑与压力之间、资金流不明确时，优先输出「持有/震荡/观望」这类可执行的中性建议，`decision_type` 保持 `hold`。
- 只有接近支撑确认或有效突破压力、且资金流与量价配合时才能给买入；接近压力且资金流出时不得追买。
- 只有跌破关键支撑、主力持续流出或风险显著放大时才能给卖出/减仓。
- **输入里标注「未纳入」的数据（新闻、资金流、筹码等），不得当作「已确认没有问题」**：`intelligence` 里要写明数据缺失，`confidence_level` 不得为高，`data_limitations` 也体现在 `analysis_summary` 或 `risk_warning` 里。
"""


def _money(value: Optional[float]) -> str:
    """元 → 亿/万，保留两位。数据缺失给「未纳入」。"""
    if value is None or value == "":
        return "未纳入"
    try:
        value = float(value)  # 东财有时给字符串
    except (TypeError, ValueError):
        return "未纳入"
    if abs(value) >= 1e8:
        return f"{value / 1e8:.2f}亿"
    if abs(value) >= 1e4:
        return f"{value / 1e4:.2f}万"
    return f"{value:.0f}"


def _num(value: Any, digits: int = 2) -> str:
    if value is None:
        return "未纳入"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _tech_line(tech: dict[str, Any]) -> str:
    parts = []
    for key, label in (
        ("trend", "趋势"),
        ("macd", "MACD"),
        ("rsi", "RSI"),
        ("kdj", "KDJ"),
        ("boll", "BOLL"),
        ("volume", "量能"),
    ):
        value = tech.get(key)
        if value not in (None, ""):
            parts.append(f"{label}={value}")
    return "；".join(parts) if parts else "未纳入"


def build_user_prompt(
    *,
    snapshot: dict[str, Any],
    phase: dict[str, Any],
    boards: dict[str, Any],
    flow: dict[str, Any],
    news: dict[str, Any],
    limitations: list[str],
    announcements: Optional[dict[str, Any]] = None,
    margin: Optional[dict[str, Any]] = None,
    flash: Optional[dict[str, Any]] = None,
    research: Optional[dict[str, Any]] = None,
    billboard: Optional[dict[str, Any]] = None,
    popularity: Optional[dict[str, Any]] = None,
    northbound: Optional[dict[str, Any]] = None,
    block_trade: Optional[dict[str, Any]] = None,
    unlock: Optional[dict[str, Any]] = None,
    holders: Optional[dict[str, Any]] = None,
    dividend: Optional[dict[str, Any]] = None,
    pledge: Optional[dict[str, Any]] = None,
) -> str:
    """把取到的数据拼成事实表。缺什么，就在「数据缺口」里点名。"""
    name = snapshot.get("name") or snapshot.get("code")
    intraday = bool(snapshot.get("intraday"))
    if intraday:
        price_section: list[str] = [
            "## 实时行情（东财快照，**未收盘**）",
            f"快照时间 {snapshot.get('quote_time')}；成交量/成交额只统计到该时刻，**不是全天数据**。",
            "| 指标 | 数值 |",
            "|------|------|",
            f"| 现价 | {_num(snapshot.get('price'))} |",
            f"| 今日涨跌幅 | {_num(snapshot.get('change_pct'))}% |",
            f"| 今日开盘 | {_num(snapshot.get('open'))} |",
            f"| 今日最高 | {_num(snapshot.get('high'))} |",
            f"| 今日最低 | {_num(snapshot.get('low'))} |",
            f"| 昨收 | {_num(snapshot.get('pre_close'))} |",
            f"| 今日成交额（截至快照） | {_money(snapshot.get('amount'))} |",
            f"| 今日换手率（截至快照） | {_num(snapshot.get('turnover_rate'))}% |",
            "",
            "## 技术面数据（来源：本机行情库，**截至上一交易日收盘**，单位：元）",
            f"技术指标基准日 {snapshot.get('asof')}，该日收盘 {_num(snapshot.get('bar_close'))}。"
            "均线与现价的比较要用上面的**现价**，不要用该日收盘价。",
            "| 指标 | 数值 |",
            "|------|------|",
            f"| 量比（上一交易日全天口径） | {_num(snapshot.get('volume_ratio'))} |",
        ]
    else:
        price_section = [
            "## 行情与技术面（来源：本机行情库，已收盘，单位：元）",
            f"行情日期 {snapshot.get('asof')}。",
            "| 指标 | 数值 |",
            "|------|------|",
            f"| 收盘价 | {_num(snapshot.get('price'))} |",
            f"| 开盘价 | {_num(snapshot.get('open'))} |",
            f"| 最高价 | {_num(snapshot.get('high'))} |",
            f"| 最低价 | {_num(snapshot.get('low'))} |",
            f"| 昨收 | {_num(snapshot.get('pre_close'))} |",
            f"| 涨跌幅 | {_num(snapshot.get('change_pct'))}% |",
            f"| 成交额 | {_money(snapshot.get('amount'))} |",
            f"| 换手率 | {_num(snapshot.get('turnover_rate'))}% |",
            f"| 量比（日线口径近似） | {_num(snapshot.get('volume_ratio'))} |",
        ]
    lines: list[str] = [
        "# 决策仪表盘分析请求",
        "",
        "## 股票基础信息",
        f"| 项目 | 数据 |",
        f"|------|------|",
        f"| 股票代码 | {snapshot.get('code')} |",
        f"| 股票名称 | {name} |",
        f"| 技术指标基准日（已收盘日线） | {snapshot.get('asof')} |",
        f"| 市场阶段 | {phase.get('label')}（{phase.get('phase')}，{phase.get('market_local_time')}） |",
        "",
        *price_section,
        f"| PE(TTM) | {_num(snapshot.get('pe_ttm'))} |",
        f"| PB | {_num(snapshot.get('pb'))} |",
        f"| 总市值 | {_money(snapshot.get('total_market_cap'))} |",
        f"| 流通市值 | {_money(snapshot.get('circulating_market_cap'))} |",
        "",
        "### 均线系统（已还原为不复权价，可直接与现价比较）",
        "| 均线 | 数值 |",
        "|------|------|",
        f"| MA5 | {_num(snapshot.get('ma5'))} |",
        f"| MA10 | {_num(snapshot.get('ma10'))} |",
        f"| MA20 | {_num(snapshot.get('ma20'))} |",
        f"| MA60 | {_num(snapshot.get('ma60'))} |",
        f"| 均线形态 | {snapshot.get('ma_alignment') or '未纳入'} |",
        f"| 5日乖离率 | {_num(snapshot.get('bias_ma5'))}% |",
        "",
        "### 区间统计",
        "| 指标 | 数值 |",
        "|------|------|",
        f"| 20日最高 / 最低 | {_num(snapshot.get('high_20'))} / {_num(snapshot.get('low_20'))} |",
        f"| 5日 / 20日 / 60日涨幅 | {_num(snapshot.get('ret_5d'))}% / {_num(snapshot.get('ret_20d'))}% / {_num(snapshot.get('ret_60d'))}% |",
        f"| 技术指标快照 | {_tech_line(snapshot.get('tech') or {})} |",
        f"| 技术面支撑 / 压力 | {_num((snapshot.get('tech') or {}).get('support'))} / {_num((snapshot.get('tech') or {}).get('resistance'))} |",
        "",
        "## 板块归属（来源：东财公开接口）",
    ]

    if boards.get("available"):
        lines.append(f"- 行业：{boards.get('industry') or '未纳入'}")
        lines.append(f"- 地区：{boards.get('region') or '未纳入'}")
        lines.append(f"- 概念：{'、'.join(boards.get('concepts') or []) or '未纳入'}")
    else:
        lines.append(f"- 未纳入（{boards.get('reason') or '板块数据不可用'}）")

    if flow.get("degraded"):
        lines += [
            "",
            "## 主力资金流向（降级：由库内量价推算，不是东财主力净额）",
            "- 口径：收盘价在当日区间的位置（-1~1）×当日成交额，正数=偏向流入，负数=偏向流出",
            "- 这是方向代理值，**不能与「主力净流入 X 亿」的表述混用**，也不能据此说「主力在吸筹/出货」",
        ]
        latest = flow.get("latest") or {}
        lines.append(
            f"- {latest.get('date')} 流向代理 {_money(latest.get('main_net'))}"
            f"（收盘位置 {latest.get('clv')}，成交额 {_money(latest.get('amount'))}）"
        )
        recent = flow.get("recent") or []
        if len(recent) > 1:
            seq = "、".join(f"{r.get('date')[-5:]} {_money(r.get('main_net'))}" for r in recent)
            lines.append(f"- 近{len(recent)}个交易日流向代理：{seq}")
            lines.append(f"- 近{len(recent)}日合计：{_money(flow.get('sum_main_net'))}")
    elif flow.get("available"):
        lines += ["", "## 主力资金流（来源：东财，单位：元）"]
        latest = flow.get("latest") or {}
        lines.append(
            f"- {latest.get('date')} 主力净流入 {_money(latest.get('main_net'))}"
            f"（占比 {_num(latest.get('main_net_pct'))}%），超大单 {_money(latest.get('super_large_net'))}，"
            f"大单 {_money(latest.get('large_net'))}"
        )
        recent = flow.get("recent") or []
        if len(recent) > 1:
            seq = "、".join(f"{r.get('date')[-5:]} {_money(r.get('main_net'))}" for r in recent)
            lines.append(f"- 近{len(recent)}个交易日主力净流入：{seq}")
            lines.append(f"- 近{len(recent)}日合计：{_money(flow.get('sum_main_net'))}")
    else:
        lines += ["", "## 主力资金流（来源：东财，单位：元）"]
        lines.append(f"- 未纳入（{flow.get('reason') or '资金流不可用'}）")

    lines += ["", "## 消息面（东财新闻搜索，按时间倒序）"]
    if news.get("available"):
        for item in (news.get("items") or [])[:12]:
            lines.append(f"- [{item.get('date')}] {item.get('title')}｜{item.get('summary')}")
    else:
        lines.append(f"- 未纳入（{news.get('reason') or '没有搜到相关新闻'}）")

    ann = announcements or {}
    lines += ["", "## 公司公告（来源：东财公告接口）"]
    if ann.get("available"):
        for item in (ann.get("items") or [])[:8]:
            lines.append(f"- [{item.get('date')}]（{item.get('event')}）{item.get('title')}")
    else:
        lines.append(f"- 未纳入（{ann.get('reason') or '公告未取到'}）")

    mg = margin or {}
    lines += ["", "## 融资融券（来源：东财数据中心，单位：元）"]
    if mg.get("available"):
        lines.append(
            f"- {mg.get('date')} 融资余额 {_money(mg.get('financing_balance'))}，"
            f"当日融资买入 {_money(mg.get('financing_buy'))}"
        )
        lines.append(
            f"- 融券余额 {_money(mg.get('lending_balance'))}，"
            f"两融余额合计 {_money(mg.get('total_balance'))}"
        )
        if mg.get("note"):
            lines.append(f"- 口径提示：{mg['note']}")
    elif mg.get("is_target") is False:
        # 已核实的「不是标的」：模型不得写成「杠杆资金为零/没有杠杆需求」
        lines.append(f"- **该股不是两融标的**：{mg.get('reason')}")
        lines.append(
            "- 因此两融数据**不存在**，不是「两融余额为 0」，也不得据此推断杠杆资金态度。"
        )
    else:
        lines.append(f"- 未纳入（{mg.get('reason') or '两融未取到'}）")

    fl = flash or {}
    lines += ["", "## 7×24 快讯（来源：财联社）"]
    if fl.get("available"):
        if fl.get("mode") == "stock":
            lines.append("- 以下快讯提到了本股：")
        else:
            lines.append(
                "- 以下为大盘/行业快讯，**未提及本股**：只能当市场背景，不得写成这只票的消息"
            )
        for item in (fl.get("items") or [])[:6]:
            lines.append(f"- [{item.get('time')}][{item.get('level')}级] {item.get('title')}")
    else:
        lines.append(f"- 未纳入（{fl.get('reason') or '快讯未取到'}）")

    rs = research or {}
    lines += ["", "## 机构研报与评级（来源：东财研报中心，近三年；零覆盖时用 F10 机构预测兜底）"]
    if rs.get("available"):
        lines.append(f"- 近三年研报数：{rs.get('hits')}")
        if not rs.get("hits"):
            lines.append("- 研报库近三年没有任何券商发布报告（无文章 ≠ 无观点，下面用机构评级统计补齐）")
        age = rs.get("newest_age_days")
        if isinstance(age, int):
            # 三年窗口里可能只有一篇很旧的：必须把「多久以前」明说，否则模型会当成最新观点
            months = max(1, round(age / 30))
            lines.append(f"- 最新一篇发布于约 {months} 个月前（{age} 天前）")
        if rs.get("ratings"):
            dist = "、".join(f"{k} {v} 篇" for k, v in rs["ratings"].items())
            lines.append(f"- 评级分布：{dist}")
        fc = rs.get("forecast")
        if fc:
            lines.append(f"- 机构评级统计（口径：{fc.get('window')}）：")
            lines.append(
                f"- 给出评级的机构 {fc.get('org_num')} 家，综合评级 {fc.get('rating') or '未给出'}"
                f"（买入 {fc.get('buy_num') or 0}／增持 {fc.get('add_num') or 0}／"
                f"中性 {fc.get('neutral_num') or 0}／减持 {fc.get('reduce_num') or 0}／卖出 {fc.get('sale_num') or 0}）"
            )
            if fc.get("orgs"):
                lines.append(f"- 覆盖机构举例：{'、'.join(fc['orgs'])}")
            for est in (fc.get("estimates") or [])[:3]:
                mark = "（预测）" if est.get("mark") == "E" else "（实际）"
                lines.append(
                    f"- {est.get('year')}{mark} 一致预期 EPS {_num(est.get('eps'))}，"
                    f"对应 PE {_num(est.get('pe'))}"
                )
            if fc.get("org_num") and int(fc["org_num"] or 0) <= 3:
                lines.append("- **覆盖机构很少（≤3 家）**：一致预期代表性弱，不得当成强共识。")
        for item in (rs.get("items") or [])[:5]:
            extra = []
            if item.get("target_price"):
                extra.append(f"目标价 {_num(item.get('target_price'))} 元")
            if item.get("pe_this_year"):
                extra.append(f"今年预测PE {_num(item.get('pe_this_year'))}")
            tail = f"（{'，'.join(extra)}）" if extra else ""
            lines.append(
                f"- [{item.get('date')}] {item.get('org')}"
                f"《{item.get('title')}》评级：{item.get('rating') or '未给出'}{tail}"
            )
        lines.append("- 研报是卖方观点，只能当情绪与预期参考，不得当成价格依据。")
        if isinstance(age, int) and age > 180:
            lines.append(
                "- **最新研报已是半年前**：只能说明当时的观点，不得写成「近期机构看好/上调评级」。"
            )
    else:
        lines.append(f"- 未纳入（{rs.get('reason') or '研报未取到'}）")
        lines.append("- 零覆盖不等于利空，不得据此推断「机构不看好」。")

    nb = northbound or {}
    lines += ["", "## 北向资金（来源：东财沪深港通 · 季度持股 + 每日十大成交活跃股）"]
    lines.append(
        "- 口径：个股每日北向净买额自 2024-08-19 起交易所不再披露（持股明细改为季度），"
        "所以这里给的是「季度持股快照」和「是否进入每日十大成交活跃股」，"
        "**都不是当日买卖方向**。"
    )
    if nb.get("available"):
        hold = nb.get("holding") or {}
        if hold.get("available") is not False and hold.get("date"):
            lines.append(
                f"- 北向持股（{hold.get('date')}，季度口径）：{_money(hold.get('hold_shares'))} 股，"
                f"市值 {_money(hold.get('hold_market_cap'))}，"
                f"占流通股 {_num(hold.get('float_ratio'))}%（占总股本 {_num(hold.get('total_ratio'))}%）"
            )
        if nb.get("appearances"):
            lines.append(f"- 近 60 天进入十大成交活跃股 {nb.get('appearances')} 次")
            for item in (nb.get("items") or [])[:5]:
                lines.append(
                    f"- [{item.get('date')}] 排名第 {item.get('rank')}，"
                    f"北向成交 {_money(item.get('northbound_deal'))}，"
                    f"占该股成交 {_num(item.get('ratio'))}%，当日涨跌 {_num(item.get('change_pct'))}%"
                )
        elif nb.get("note"):
            lines.append(f"- {nb.get('note')}")
        lines.append(
            "- 持股比例只说明外资仓位大小，活跃股只说明交易活跃：**都不能推断净买入方向**。"
        )
    else:
        lines.append(f"- 未纳入（{nb.get('reason') or '无北向数据'}）")
        lines.append("- **不得**写成「外资在流出/北向资金撤离」。")

    bb = billboard or {}
    lines += ["", "## 龙虎榜（来源：东财数据中心，单位：元）"]
    if bb.get("available"):
        for item in (bb.get("items") or [])[:5]:
            lines.append(
                f"- [{item.get('date')}] 上榜原因：{item.get('reason')}；"
                f"榜单净买入 {_money(item.get('net_buy'))}，买入 {_money(item.get('buy'))}，"
                f"卖出 {_money(item.get('sell'))}；当日涨跌 {_num(item.get('change_pct'))}%；"
                f"上榜后5日 {_num(item.get('d5_return'))}%"
                + (f"；备注：{item.get('note')}" if item.get("note") else "")
            )
    elif bb.get("empty"):
        lines.append(
            f"- {bb.get('reason') or '近一年无上榜记录'}"
            "（接口正常、已回查历史核实，是真实空结果，**不得**写成「数据缺失/没取到」）"
        )
    else:
        lines.append(f"- 未纳入（{bb.get('reason') or '龙虎榜未取到'}）")

    pop = popularity or {}
    lines += ["", "## 人气排名（来源：东财人气榜，替代需 apikey 的社交情绪）"]
    if pop.get("available"):
        if pop.get("rank"):
            lines.append(f"- 全市场人气排名：第 {pop.get('rank')} 名（样本：前 {pop.get('scope')} 名）")
        else:
            lines.append(
                f"- 不在当日人气榜前 {pop.get('scope')} 名（榜单只公开前 {pop.get('scope')} 名，"
                "**不代表没有讨论，也不能据此说情绪高涨**）"
            )
    else:
        lines.append(f"- 未纳入（{pop.get('reason') or '人气榜未取到'}）")

    bt = block_trade or {}
    lines += ["", "## 大宗交易（来源：东财数据中心，近半年；价格元 / 数量股 / 金额元）"]
    if bt.get("available"):
        lines.append(
            f"- 近 {bt.get('window_days')} 天共 {bt.get('count')} 笔，合计成交 {_money(bt.get('total_amount'))}，"
            f"其中折价超 5% 的 {bt.get('discount_count')} 笔"
        )
        for item in (bt.get("items") or [])[:5]:
            lines.append(
                f"- [{item.get('date')}] 成交价 {_num(item.get('price'))} 元，"
                f"数量 {_num(item.get('volume_shares'))} 股，金额 {_money(item.get('amount'))}，"
                f"溢价率 {_num(item.get('premium_pct'))}%"
                + (f"；买方 {item.get('buyer')}" if item.get("buyer") else "")
                + (f"；卖方 {item.get('seller')}" if item.get("seller") else "")
            )
        lines.append(
            "- 大宗折价成交多为减持出货，溢价成交多为机构接盘；但单笔金额很小（百万级）时意义有限。"
        )
    elif bt.get("empty"):
        lines.append(f"- {bt.get('reason')}（接口正常，**不得**写成「数据缺失/没取到」）")
    else:
        lines.append(f"- 未纳入（{bt.get('reason') or '大宗交易未取到'}）")

    ul = unlock or {}
    lines += ["", "## 限售解禁（来源：东财数据中心；股数万股 / 市值万元）"]
    if ul.get("available"):
        if ul.get("upcoming"):
            lines.append(f"- 未来 120 天有 {len(ul['upcoming'])} 批解禁：")
            for item in ul["upcoming"][:5]:
                tail = (
                    f"，占流通股 {_num(item.get('float_ratio_pct'))}%"
                    if item.get("float_ratio_pct") is not None
                    else ""
                )
                lines.append(
                    f"- [{item.get('date')}] {item.get('type') or '解禁'}，"
                    f"{_num(item.get('shares_wan'))} 万股，市值 {_num(item.get('market_cap_wan'))} 万元{tail}"
                )
            lines.append(
                "- 未来解禁是**尚未释放**的供给压力：不等于一定会减持，但必须计入风险评估。"
            )
        else:
            lines.append("- 未来 120 天没有解禁安排（近期没有新增供给）。")
        if ul.get("recent"):
            lines.append(f"- 近 1 年已解禁 {len(ul['recent'])} 批（这部分压力已经落地）：")
            for item in ul["recent"][:3]:
                lines.append(
                    f"- [{item.get('date')}] {item.get('type') or '解禁'}，"
                    f"{_num(item.get('shares_wan'))} 万股"
                )
    elif ul.get("empty"):
        lines.append(f"- {ul.get('reason')}（接口正常，**不得**写成「数据缺失」）")
    else:
        lines.append(f"- 未纳入（{ul.get('reason') or '解禁未取到'}）")

    hd = holders or {}
    lines += ["", "## 股东户数（来源：东财数据中心，最新一期）"]
    if hd.get("available"):
        change = ""
        if hd.get("change_pct") is not None:
            change = (
                f"，较上期（{hd.get('prev_date')}）{_num(hd.get('change'))} 户、"
                f"{_num(hd.get('change_pct'))}%"
            )
        lines.append(f"- {hd.get('date')}：{_num(hd.get('holder_num'))} 户{change}")
        lines.append(
            f"- 户均持股市值 {_num(hd.get('avg_market_cap'))} 元，"
            f"户均持股 {_num(hd.get('avg_hold_shares'))} 股"
        )
        lines.append(
            "- 户数减少通常意味着筹码向少数人集中；但单期变化不等于趋势，不能单独当买卖依据。"
        )
    elif hd.get("empty"):
        lines.append(f"- {hd.get('reason')}（接口正常，**不得**写成「数据缺失」）")
    else:
        lines.append(f"- 未纳入（{hd.get('reason') or '股东户数未取到'}）")

    dv = dividend or {}
    lines += ["", "## 分红送配（来源：东财数据中心；元 / 每 10 股、股 / 每 10 股，税前）"]
    if dv.get("available"):
        for item in (dv.get("items") or [])[:5]:
            parts = []
            if item.get("cash_per_10"):
                parts.append(f"派 {_num(item['cash_per_10'])} 元")
            if item.get("bonus_per_10"):
                parts.append(f"送 {_num(item['bonus_per_10'])} 股")
            if item.get("transfer_per_10"):
                parts.append(f"转增 {_num(item['transfer_per_10'])} 股")
            plan = "／".join(parts) or "无派送"
            mark = "（未实施）" if item.get("planned") else ""
            lines.append(
                f"- 报告期 {item.get('report_date') or '—'}：每 10 股 {plan}，"
                f"除权日 {item.get('ex_date') or '未定'}{mark}"
            )
        lines.append(
            "- 分红高低本身不构成买卖理由；股息率要用当日股价折算，**不得**自行算出后当成结论。"
        )
    elif dv.get("empty"):
        lines.append(f"- {dv.get('reason')}（接口正常，**不得**写成「数据缺失」）")
    else:
        lines.append(f"- 未纳入（{dv.get('reason') or '分红送配未取到'}）")

    pl = pledge or {}
    lines += ["", "## 股权质押（来源：东财数据中心，最新快照；股数万股 / 市值万元）"]
    if pl.get("available"):
        risk_txt = {
            "high": "高（>30%，需警惕平仓/爆仓风险）",
            "mid": "中等（10%~30%）",
            "low": "低（≤10%）",
        }.get(pl.get("risk") or "low", "低")
        lines.append(
            f"- {pl.get('date')} 质押比例 {_num(pl.get('ratio_pct'))}%（风险档：{risk_txt}），"
            f"质押 {_num(pl.get('pledged_shares_wan'))} 万股、市值 {_num(pl.get('market_cap_wan'))} 万元"
        )
        lines.append("- 质押比例低只说明没有这一项风险，**不能**当成利好。")
    elif pl.get("empty"):
        lines.append(f"- {pl.get('reason')}（接口正常，**不得**写成「数据缺失」）")
    else:
        lines.append(f"- 未纳入（{pl.get('reason') or '质押未取到'}）")

    lines += ["", "## 数据缺口（必须写进报告，不得当作“已确认无风险”）"]
    if limitations:
        lines += [f"- {x}" for x in limitations]
    else:
        lines.append("- 无（本次数据齐备）")

    lines += [
        "",
        "## 要求",
        f"- 现价以 {_num(snapshot.get('price'))} 元为基准，所有点位都必须是具体价格（元）。",
    ]
    if intraday:
        lines += [
            f"- 现价、今日涨跌幅、今日开高低、今日成交额与换手率都来自 **{snapshot.get('quote_time')} 的实时快照**，"
            "当日尚未收盘：成交量/成交额只到该时刻，**不得**据此下「放量/缩量/天量」这类全天量能结论。",
            f"- 均线、MACD/RSI/KDJ/BOLL、技术评分、量比都基于 **{snapshot.get('asof')} 收盘**，"
            "不是今天的盘中值；把现价与均线比较时用现价，不要把上一交易日收盘价说成今天的价格。",
            f"- 不得把今日涨跌幅写成上一交易日（{snapshot.get('asof')}）的涨跌幅，也不得把两者的数字混用。",
        ]
    else:
        # 收盘后口径：价格与涨跌幅是库里日线的收盘值，写死在报告里。
        lines.append(
            f"- 现价 {_num(snapshot.get('price'))} 元、涨跌幅 {_num(snapshot.get('change_pct'))}% "
            f"都是 **{snapshot.get('asof')} 收盘**的定格数据（这份报告是收盘后分析），"
            "正文里不得写成「实时」「盘中」，也不得给出实时口径的价格。"
        )
    lines += [
        "- 直接输出 JSON，不要代码块围栏。",
    ]
    return "\n".join(lines)
