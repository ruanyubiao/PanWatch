"""复盘叙述：提示词 + 解析 + **数字校验**（用户 Q8 的口径 A）。

为什么数字要校验
----------------
DSA 那份线上复盘出现过「成交额偏十倍」这种数——不是模型蠢，是没人对着数据核它。
这里定死三件事：

1. 所有数字由代码算好、以结构化表格注入，模型只写解释；
2. 正文里出现的每个数字都必须能在结构化字段里找到（允许万/亿换算与四舍五入），
   对不上就带着违规清单重生成一次；
3. 重生成后仍然对不上的那一段**整段丢弃**，并在页面上标「本段因数字对不上已丢弃」，
   绝不留一段看着像真的、其实编的话。

分段丢弃而不是整份丢弃：一段失败不该让其余三段白跑一次 token。
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from ..fork_dsa import schema as dsa_schema

SYSTEM_PROMPT = """你是一名 A 股收盘复盘手，服务对象是一位持仓偏中长线、只看沪深 A 股的个人投资者。
你的任务不是复述行情，而是把「今天发生了什么」翻译成「明天该怎么做」。

## 硬约束（违反任何一条，这段就作废）

1. 只能使用我给你的数据。**不允许凭记忆、常识或推测补任何数字**：不许出现我给的数据里没有的
   点位、家数、成交额、涨跌幅、板块名。写不出数字就写定性描述。
2. 你写的每个数字都必须能在我给的数据表里原样（或按万/亿换算）找到。核不上会被整段丢弃。
3. 不给个股买卖建议，不预测点位，不喊「抄底/逃顶」。可以给条件式表述（「若明日 A 且 B，则…」）。
4. 涨跌方向用词要和数据一致：涨跌家数、指数涨跌、成交额增减不能互相矛盾。
5. 缺失的章节写「未取到」，不要留空、不要编。

## 输出

严格输出一个 JSON 对象，不要代码块围栏、不要任何前后说明：

{
  "headline": "一句话结论（不超过 20 字，判断句）",
  "summary": "复盘摘要：今天市场发生了什么、主因是什么（3-4 句）",
  "rotation": "轮动与资金：哪些板块强、哪些弱、资金往哪里去（3-4 句）",
  "risk": "风险与观察：现在最该防什么（2-3 句）",
  "plan": ["明日动作 1", "明日动作 2", "明日动作 3"],
  "invalidators": ["失效条件 1", "失效条件 2"]
}

plan 每条要具体到「什么条件下做什么」，不能写「注意风险」「保持谨慎」这种空话。
invalidators 写「出现什么情况，上面这套判断就不成立了」。"""


_FIELDS = ("headline", "summary", "rotation", "risk")


def build_user_prompt(structured: dict[str, Any]) -> str:
    lines: list[str] = []
    day = structured.get("trade_date")
    lines.append(f"# 复盘日：{day}（沪深 A 股，T 日收盘数据，数据全部来自本机行情库）")

    sentiment = structured.get("sentiment") or {}
    lines.append(
        f"\n## 市场情绪分\n代码按「宽度45% + 指数35% + 涨跌停20%」算出："
        f"{sentiment.get('score')} / 100（{sentiment.get('label')}）"
        f"，分项 宽度 {sentiment.get('parts', {}).get('breadth')}、"
        f"指数 {sentiment.get('parts', {}).get('index')}、"
        f"涨跌停 {sentiment.get('parts', {}).get('limit')}。这个分数是给定的，不要改。"
    )

    breadth = structured.get("breadth") or {}
    lines.append(
        "\n## 宽度\n"
        f"全市场 {breadth.get('total')} 只（不含北交所）；上涨 {breadth.get('up')} 只、"
        f"下跌 {breadth.get('down')} 只、平盘 {breadth.get('flat')} 只；"
        f"上涨占比 {breadth.get('up_ratio')}%。\n"
        f"涨停 {breadth.get('limit_up')} 家、跌停 {breadth.get('limit_down')} 家、"
        f"炸板 {breadth.get('broken')} 家（炸板率 {breadth.get('broken_rate')}%）；"
        f"风险警示股 {breadth.get('st_count')} 只。"
    )

    turnover = structured.get("turnover") or {}
    lines.append(
        "\n## 成交额\n"
        f"两市 {turnover.get('amount_yi')} 亿元；上一交易日 {turnover.get('prev_amount_yi')} 亿元；"
        f"环比 {turnover.get('change_pct')}%。"
    )

    lines.append("\n## 指数")
    lines.append("| 指数 | 开盘 | 收盘 | 涨跌幅% | 最高 | 最低 | 振幅% | 成交额(亿) |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for item in structured.get("indices") or []:
        lines.append(
            f"| {item.get('name')} | {item.get('open')} | {item.get('close')} | {item.get('change_pct')} | "
            f"{item.get('high')} | {item.get('low')} | {item.get('amplitude')} | {item.get('amount_yi')} |"
        )

    ladder = structured.get("ladder") or {}
    if ladder.get("buckets"):
        desc = "、".join(f"{b['streak']}板 {b['count']} 只" for b in ladder["buckets"])
        lines.append(f"\n## 连板梯队\n最高 {ladder.get('max_streak')} 板；{desc}。")
    else:
        lines.append("\n## 连板梯队\n今日无涨停，无梯队。")

    sectors = structured.get("sectors") or {}
    if sectors.get("available"):
        _src = "腾讯" if sectors.get("source") == "tencent" else "东财"
        lines.append(f"\n## 板块涨跌（{_src}，当日快照）")
        for key, title in (("industry", "行业板块"), ("concept", "概念板块")):
            block = sectors.get(key) or {}
            if not block:
                lines.append(f"\n{title}：未取到。")
                continue
            top = "、".join(f"{x['name']} {x['change_pct']}%" for x in block.get("top") or [])
            bottom = "、".join(f"{x['name']} {x['change_pct']}%" for x in block.get("bottom") or [])
            lines.append(f"\n{title}领涨：{top}\n{title}领跌：{bottom}")
    else:
        lines.append(
            f"\n## 板块涨跌\n未取到（原因：{sectors.get('reason')}）。这一节不要写具体板块名。"
        )

    lines.append(
        "\n## 写作要求\n"
        "summary 要回答「今天为什么涨/跌」，不能只把数字抄一遍；rotation 要说清主线在哪、"
        "资金撤离了哪里；risk 要指出当下最具体的一个风险（例如宽度与指数背离、炸板率高、"
        "成交额缩量），不要泛泛而谈；plan 给 3 条明天的动作，条件是数据里能验证的。"
    )
    return "\n".join(lines)


def parse(text: str) -> dict[str, Any]:
    raw = dsa_schema.parse_llm_json(text)
    out: dict[str, Any] = {}
    for key in _FIELDS:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
        else:
            out[key] = None
    for key in ("plan", "invalidators"):
        value = raw.get(key)
        if isinstance(value, str):
            value = [line.strip(" -·\t") for line in value.splitlines() if line.strip()]
        if isinstance(value, list):
            out[key] = [str(item).strip() for item in value if str(item).strip()][:6]
        else:
            out[key] = []
    return out


_DATE_RES = (
    re.compile(r"\d{4}-\d{2}-\d{2}"),
    re.compile(r"\d{1,2}-\d{1,2}"),
    re.compile(r"\d{1,2}月\d{1,2}日"),
    re.compile(r"\d{1,2}:\d{2}(?::\d{2})?"),
)
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
#: 万 / 亿 / 万亿 之间换算：只允许 10^4 / 10^8 的倍数
#: 归一化容差见 _is_substantiated（不要用 1% 这种相对容差）
_SCALES = (1e4, 1e-4, 1e8, 1e-8)


def allowed_numbers(structured: dict[str, Any]) -> set[float]:
    from .data import flatten_numbers

    allowed = flatten_numbers(structured)
    # 我们自己的标签里就带数字：「上证50」「科创50」「光伏50」这些名字里的 50 不是编的
    for token in _NUM_RE.findall(json.dumps(structured, ensure_ascii=False, default=str)):
        try:
            allowed.add(float(token))
        except ValueError:  # pragma: no cover - 正则不会给出非数字
            continue
    # 情绪分的分项/权重、日期里的年月日都在文中合法出现
    for extra in (45, 35, 20, 100, 0):
        allowed.add(float(extra))
    return allowed


def _is_substantiated(value: float, allowed: set[float]) -> bool:
    if value in allowed:
        return True
    if abs(value) <= 10 and float(value).is_integer():
        return True  # 「三条」「5 日」这类序数/条数
    if 1990 <= value <= 2100 and float(value).is_integer():
        return True  # 年份
    for item in allowed:
        for scale in _SCALES:
            target = item * scale
            # 容差要小：1% 的「相对容差」在万级数上等于 100，会把瞎编的 9999.99 也放过。
            tolerance = min(max(abs(value) * 0.002, 0.05), 1.0)
            if abs(target - value) <= tolerance:
                return True
    return False


def check_numbers(text: Optional[str], allowed: set[float]) -> list[str]:
    """返回正文里「对不上结构化数据」的数字（原样字符串），去重保序。"""
    if not text:
        return []
    cleaned = text
    for pattern in _DATE_RES:
        cleaned = pattern.sub(" ", cleaned)
    bad: list[str] = []
    for token in _NUM_RE.findall(cleaned):
        try:
            value = float(token)
        except ValueError:
            continue
        if not _is_substantiated(value, allowed):
            if token not in bad:
                bad.append(token)
    return bad


def validate(narrative: dict[str, Any], structured: dict[str, Any]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """按段校验；对不上的段落置 None 并登记违规数字。"""
    allowed = allowed_numbers(structured)
    dropped: dict[str, list[str]] = {}
    for key in _FIELDS:
        bad = check_numbers(narrative.get(key), allowed)
        if bad:
            narrative[key] = None
            dropped[key] = bad
    for key in ("plan", "invalidators"):
        items = narrative.get(key) or []
        kept = []
        bad_all: list[str] = []
        for item in items:
            bad = check_numbers(item, allowed)
            if bad:
                bad_all.extend(x for x in bad if x not in bad_all)
            else:
                kept.append(item)
        narrative[key] = kept
        if bad_all:
            dropped[key] = bad_all
    return narrative, dropped


def retry_hint(dropped: dict[str, list[str]]) -> str:
    parts = []
    for key, values in dropped.items():
        parts.append(f"- {key}: {'、'.join(values)}")
    return (
        "\n\n## 重要：上一次输出里有数字对不上数据表\n"
        + "\n".join(parts)
        + "\n上面这些数字在我给的数据里找不到。请重写，**只使用数据表里出现过的数字**，"
        "或者改写成不带数字的定性描述。plan 仍然要给满 3 条，invalidators 给 2 条。"
        "仍然只输出那个 JSON 对象，不要代码块围栏。"
    )


def empty_narrative() -> dict[str, Any]:
    return {**{key: None for key in _FIELDS}, "plan": [], "invalidators": []}


def to_json(narrative: dict[str, Any]) -> str:  # pragma: no cover - 调试用
    return json.dumps(narrative, ensure_ascii=False)
