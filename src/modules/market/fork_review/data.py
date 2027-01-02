"""大盘复盘的取数与指标计算（「大盘复盘」新窗口的后端）。

口径（用户 2026-11-28 拍板）
----------------------------
- 数字全部来自本机行情库（T 日收盘）：指数、涨跌家数、涨跌停/炸板、连板梯队、成交额。
  理由：库里的数可复算、可对账，历史任意一天都能重跑；实时接口给不出「三个月前的当天」。
- 板块（行业 / 概念）走东财公开接口（免费无 key）。**只有「复盘日 == 生成当天」时才可信**：
  那接口给的是「此刻」的涨跌幅，回补历史日期无法复原，所以历史日一律标「未取到」，
  绝不拿今天的板块涨幅冒充某一天 —— 这正是用户反复强调的「打开旧报告不能变成今天的数据」。
- 情绪分是**确定性公式**（宽度 45% + 指数 35% + 涨跌停 20%），代码算，不由模型给，
  与 DSA 的口径一致。模型只负责写解释，且正文里的数字必须能对上结构化字段。
- 北交所（4/8/92 开头）不在池内：参与统计会让「全市场」变成另一个口径。

涨停判定按「昨收 × (1+涨跌幅上限) 四舍五入到分」算，不用 ``change_pct >= 9.8`` 近似：
主板 10%、创业板/科创板 20%、风险警示（ST）主板 5%，ST 的创业板/科创板仍 20%。
"""

from __future__ import annotations

import datetime as _dt
import logging
import socket
from decimal import ROUND_HALF_UP, Decimal
from statistics import fmean
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

#: 沪深 A 股代码前缀（北交所 4/8/92 一律排除）
_A_PREFIXES = ("60", "68", "00", "30")

#: 连板梯队回溯的交易日天数上限
_STREAK_WINDOW = 12


class ReviewDataUnavailable(RuntimeError):
    """行情库不可用（未配置 / 连不上）。"""


def _connect() -> Any:
    from ..fork_dsa import data as dsa_data

    return dsa_data._connect()


def _f(value: Any) -> Optional[float]:
    return None if value is None else float(value)


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


#: 创业板涨跌幅从 10% 改成 20% 的日子（科创板 2019-07-22 开板起就是 20%）
_CYB_20PCT_FROM = _dt.date(2020, 8, 24)


def _row_day(row: dict[str, Any]) -> Optional[_dt.date]:
    """行里的 trade_date → date（date / datetime / 字符串都认）。"""
    value = row.get("trade_date")
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    try:
        return _dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def limit_pct(code: str, *, is_st: bool, day: Optional[_dt.date] = None) -> float:
    """涨跌幅上限：主板 10%、创业板/科创板 20%、ST 主板 5%。

    按板块与日期分支（用户 2026-12-16 允许，是 analysis_floor 往前放到 2016 的前提）：
    科创板 20%（2019-07-22 开板起，此前没有 688 标的）、创业板 20% 自 2020-08-24
    起（此前 10%）、ST 只压主板（创业板/科创板 ST 仍是 20%）。
    ``day=None`` 按现行口径（不改旧调用方）；传 ``day`` 就按那天的制度算。
    """
    prefix = code[:3]
    if prefix in ("688", "689"):
        return 0.20
    if prefix in ("300", "301", "302"):
        if day is None or day >= _CYB_20PCT_FROM:
            return 0.20
        return 0.10
    return 0.05 if is_st else 0.10


def limit_price(pre_close: float, pct: float) -> float:
    """涨停价：昨收 × (1+pct) 四舍五入到分（交易所口径）。"""
    raw = Decimal(str(pre_close)) * (Decimal(1) + Decimal(str(pct)))
    return float(raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def limit_down_price(pre_close: float, pct: float) -> float:
    raw = Decimal(str(pre_close)) * (Decimal(1) - Decimal(str(pct)))
    return float(raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def board_state(row: dict[str, Any], *, is_st: bool, day: Optional[_dt.date] = None) -> str:
    """``up`` 收盘涨停 / ``down`` 收盘跌停 / ``broken`` 盘中触板但收盘未封 / ``""`` 普通。

    ``day`` 不传就用行里的 ``trade_date``（历史回放必须按那天的涨跌幅制度判，
    否则 2020-08-24 之前的创业板 10% 涨停会被判成「没涨停」）。
    """
    close = _f(row.get("close"))
    high = _f(row.get("high"))
    pre_close = _f(row.get("pre_close"))
    if close is None or pre_close is None or pre_close <= 0:
        return ""
    pct = limit_pct(str(row.get("code", "")), is_st=is_st, day=day or _row_day(row))
    up = limit_price(pre_close, pct)
    down = limit_down_price(pre_close, pct)
    if close >= up - 0.005:
        return "up"
    if high is not None and high >= up - 0.005:
        return "broken"
    if close <= down + 0.005:
        return "down"
    return ""


def _trading_days_before(conn: Any, day: _dt.date, count: int) -> list[_dt.date]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date FROM trade_calendar WHERE is_trading = 1 AND trade_date < %s "
            "ORDER BY trade_date DESC LIMIT %s",
            (day, count),
        )
        rows = cur.fetchall()
    out: list[_dt.date] = []
    for row in rows:
        value = row.get("trade_date")
        out.append(value.date() if isinstance(value, _dt.datetime) else value)
    out.sort()
    return out


def _st_codes(conn: Any, day: _dt.date) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT code FROM stock_status_daily WHERE trade_date = %s AND status_group = 'risk_warning'",
            (day,),
        )
        return {str(r.get("code")) for r in cur.fetchall()}


def _day_rows(conn: Any, day: _dt.date) -> list[dict[str, Any]]:
    prefixes = ",".join(f"'{p}'" for p in _A_PREFIXES)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT code, open, high, low, close, pre_close, change_pct, amount, turnover_rate "
            f"FROM stock_daily WHERE trade_date = %s AND traded = 1 AND LEFT(code, 2) IN ({prefixes})",
            (day,),
        )
        return list(cur.fetchall())


def _indices(conn: Any, day: _dt.date) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT d.index_code, i.name_cn, d.open, d.close, d.pre_close, d.change_pct, d.high, d.low, d.amount "
            "FROM index_daily d JOIN index_info i ON i.index_code = d.index_code "
            "WHERE d.trade_date = %s AND i.market = 'CN' AND i.enable = 1 "
            "ORDER BY i.sort_order",
            (day,),
        )
        rows = list(cur.fetchall())
    out = []
    for row in rows:
        high = _f(row.get("high"))
        low = _f(row.get("low"))
        pre_close = _f(row.get("pre_close"))
        amount = _f(row.get("amount"))
        out.append(
            {
                "code": str(row.get("index_code")),
                "name": row.get("name_cn"),
                "open": _f(row.get("open")),
                "close": _f(row.get("close")),
                "change_pct": _f(row.get("change_pct")),
                "high": high,
                "low": low,
                # 振幅 =（最高-最低）/ 昨收，DSA 的「指数结构」表有这一列
                "amplitude": (
                    round((high - low) / pre_close * 100, 2)
                    if high is not None and low is not None and pre_close
                    else None
                ),
                # index_daily.amount 单位是元（实测 sh000001 2026-11-27 = 9.2977e11 → 9297.77 亿）
                "amount_yi": round(amount / 1e8, 2) if amount else None,
            }
        )
    if out:
        for item in out:
            item["source"] = "library"
        return out
    # 库里当日指数还没入库（同步失败或延迟到 19:00 之后）→ 腾讯行情兜底。
    # 管道同步本身就用腾讯，口径同源；但**只认当日**，见 _tencent_indices。
    return _tencent_indices(conn, day)


def _parse_tencent_index(line: str) -> Optional[dict[str, Any]]:
    """解析一行 ``v_sh000001="1~上证指数~000001~3629.10~...";``。

    字段位置不写死：腾讯在中间穿插了大量占位 0，不同品种条数还不一样。
    可靠锚点是 14 位时间戳（``YYYYMMDDHHMMSS``），它后面紧跟 涨跌额、涨跌幅、
    最高、最低；成交额在固定位置 37（单位：万元）。前 6 位固定为
    名称、代码、现价、昨收、开盘、成交量（手）。
    """
    if "=" not in line:
        return None
    head, _, body = line.partition("=")
    key = head.strip()
    if not key.startswith("v_"):
        return None
    body = body.strip().strip(";")
    if len(body) < 2 or body[0] != '"' or body[-1] != '"':
        return None
    parts = body[1:-1].split("~")
    if len(parts) < 12:
        return None
    ts_index = next(
        (i for i, part in enumerate(parts) if len(part) == 14 and part.isdigit()), None
    )
    if ts_index is None or ts_index + 4 >= len(parts):
        return None
    stamp = parts[ts_index]
    amount_wan = _f(parts[37]) if len(parts) > 37 else None
    return {
        "tencent_code": key[2:],
        "name": parts[1].strip() or None,
        "open": _f(parts[5]),
        "close": _f(parts[3]),
        "pre_close": _f(parts[4]),
        "change_pct": _f(parts[ts_index + 2]),
        "high": _f(parts[ts_index + 3]),
        "low": _f(parts[ts_index + 4]),
        "quote_date": f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]}",
        "amount_yi": round(amount_wan / 1e4, 2) if amount_wan else None,
    }


def _tencent_indices(conn: Any, day: _dt.date) -> list[dict[str, Any]]:
    """腾讯行情兜底：库里当日指数缺失时用。

    三条纪律
    --------
    1. 只认**当日**：``quote_date`` 必须等于 ``day``。库里缺的往往是历史日
       （回补、补跑），腾讯只给最新快照 —— 拿今天的数冒充历史日是造假，
       宁可返回空让 build() 报「指数数据还没入库」。
    2. 代码清单从 ``index_info`` 读，不写死：以后加指数，兜底自动覆盖。
    3. 返回项带 ``source="tencent"``，页面据此标「腾讯备用源」。
    """
    import httpx

    with conn.cursor() as cur:
        cur.execute(
            "SELECT index_code, name_cn FROM index_info "
            "WHERE market = 'CN' AND enable = 1 ORDER BY sort_order"
        )
        meta = [(str(r.get("index_code")), r.get("name_cn")) for r in cur.fetchall()]
    wanted = [(code, name) for code, name in meta if code[:2] in ("sh", "sz")]
    if not wanted:
        return []

    url = "https://qt.gtimg.cn/q=" + ",".join(code for code, _ in wanted)
    try:
        with _prefer_ipv4():
            response = httpx.get(
                url, timeout=8, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}
            )
        text = response.content.decode("gbk", errors="replace")
    except Exception as exc:  # noqa: BLE001
        logger.warning("腾讯指数兜底失败：%s", exc)
        return []

    quotes: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        parsed = _parse_tencent_index(line)
        if parsed:
            quotes[parsed["tencent_code"]] = parsed

    target = day.isoformat()
    out: list[dict[str, Any]] = []
    for code, name in wanted:
        quote = quotes.get(code)
        if not quote or quote.get("quote_date") != target:
            continue
        high = quote.get("high")
        low = quote.get("low")
        pre_close = quote.get("pre_close")
        out.append(
            {
                "code": code,
                "name": name or quote.get("name"),
                "open": quote.get("open"),
                "close": quote.get("close"),
                "change_pct": quote.get("change_pct"),
                "high": high,
                "low": low,
                "amplitude": (
                    round((high - low) / pre_close * 100, 2)
                    if high is not None and low is not None and pre_close
                    else None
                ),
                "amount_yi": quote.get("amount_yi"),
                "source": "tencent",
            }
        )
    return out


def _streaks(
    conn: Any, day: _dt.date, today_rows: list[dict[str, Any]], st_today: set[str]
) -> dict[str, Any]:
    """连板梯队：只对当日涨停的票回溯，避免全市场扫 12 天。"""
    ups = [
        str(r["code"])
        for r in today_rows
        if board_state(r, is_st=str(r["code"]) in st_today, day=day) == "up"
    ]
    if not ups:
        return {"max_streak": 0, "buckets": [], "sample": []}
    days = _trading_days_before(conn, day, _STREAK_WINDOW)
    if not days:
        return {"max_streak": 0, "buckets": [], "sample": []}
    placeholders = ",".join(["%s"] * len(ups))
    with conn.cursor() as cur:
        cur.execute(
            "SELECT trade_date, code, high, close, pre_close FROM stock_daily "
            "WHERE trade_date BETWEEN %s AND %s AND traded = 1 AND code IN (" + placeholders + ")",
            (days[0], day, *ups),
        )
        rows = list(cur.fetchall())
        st_hist: dict[_dt.date, set[str]] = {}
        cur.execute(
            "SELECT trade_date, code FROM stock_status_daily "
            "WHERE trade_date BETWEEN %s AND %s AND status_group = 'risk_warning' "
            "AND code IN (" + placeholders + ")",
            (days[0], day, *ups),
        )
        for row in cur.fetchall():
            value = row.get("trade_date")
            key = value.date() if isinstance(value, _dt.datetime) else value
            st_hist.setdefault(key, set()).add(str(row.get("code")))

    # 按「日期 → 涨停代码集合」重组，再逐票往回走
    by_day: dict[_dt.date, set[str]] = {}
    for row in rows:
        value = row.get("trade_date")
        key = value.date() if isinstance(value, _dt.datetime) else value
        code = str(row.get("code"))
        if board_state(row, is_st=code in st_hist.get(key, set()), day=key) == "up":
            by_day.setdefault(key, set()).add(code)

    ordered = sorted(by_day)
    bucket: dict[int, int] = {}
    sample: list[dict[str, Any]] = []
    for code in ups:
        streak = 0
        for key in reversed(ordered):
            if code in by_day[key]:
                streak += 1
            else:
                break
        bucket[streak] = bucket.get(streak, 0) + 1
        if streak >= 2 and len(sample) < 6:
            sample.append({"code": code, "streak": streak})
    buckets = [{"streak": k, "count": v} for k, v in sorted(bucket.items(), reverse=True)]
    return {
        "max_streak": max(bucket) if bucket else 0,
        "buckets": buckets,
        "sample": sorted(sample, key=lambda item: item["streak"], reverse=True),
    }


def _prefer_ipv4():
    """东财 clist 走 IPv6 会被对端断开（实测 Server disconnected），这段强制 IPv4 优先。"""

    original = socket.getaddrinfo

    def patched(*args: Any, **kwargs: Any):
        return sorted(original(*args, **kwargs), key=lambda item: 0 if item[0] == socket.AF_INET else 1)

    socket.getaddrinfo = patched  # type: ignore[assignment]

    class _Ctx:
        def __enter__(self):
            return None

        def __exit__(self, *exc: Any) -> None:
            socket.getaddrinfo = original  # type: ignore[assignment]

    return _Ctx()


def _board_rank(kind: str) -> dict[str, Any]:
    """行业（t:2）/ 概念（t:3）板块涨跌幅排行。"""
    import httpx

    fs = "m:90+t:2" if kind == "industry" else "m:90+t:3"
    params = {
        "pn": 1,
        "pz": 700,
        "po": 1,
        "np": 1,
        "fltt": 2,
        "invt": 2,
        "fid": "f3",
        "fs": fs,
        "fields": "f12,f14,f3,f104,f105",
    }
    with _prefer_ipv4():
        response = httpx.get(
            "https://push2.eastmoney.com/api/qt/clist/get",
            params=params,
            timeout=10,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"},
        )
    data = (response.json() or {}).get("data") or {}
    items = []
    for row in data.get("diff") or []:
        pct = row.get("f3")
        if not isinstance(pct, (int, float)):
            continue
        items.append(
            {
                "code": row.get("f12"),
                "name": row.get("f14"),
                "change_pct": float(pct),
                "up": row.get("f104"),
                "down": row.get("f105"),
            }
        )
    items.sort(key=lambda item: item["change_pct"], reverse=True)
    return {
        "total": len(items),
        "top": items[:5],
        "bottom": list(reversed(items[-5:])),
    }


def _board_rank_tencent(kind: str) -> dict[str, Any]:
    """备用板块排行：腾讯行情 rank 接口（``proxy.finance.qq.com``）。

    2026-12-14 加：东财 ``push2`` 被出口 IP 限流（实测 40ms 就被重置，curl 返回 000）
    后，复盘页的「板块数据未取到：东财板块接口本次不可用」一直亮着。腾讯这个接口
    同一台机器可达、免 key，字段 ``name`` / ``zdf``（涨跌幅，百分数）。

    口径与东财一致（都是「最近一个交易日的收盘快照」），但不给上涨/下跌家数
    （``up`` / ``down`` 留 None，不编）。行业一次取全（31 个）；概念按每页最多
    200 条翻页取全（约 811 个）后在本地按涨跌幅排序。
    """
    import httpx

    board = "hy" if kind == "industry" else "gn"
    rows: list[dict[str, Any]] = []
    offset = 0
    with _prefer_ipv4():
        for _ in range(10):  # 概念 811 条 → 5 页；10 页封顶防止死循环
            response = httpx.get(
                "https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank",
                params={"board_type": board, "sort_type": "price", "direct": "down",
                        "offset": offset, "count": 200},
                timeout=10,
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"},
            )
            payload = response.json() or {}
            data = payload.get("data") or {}
            page = data.get("rank_list") or []
            for row in page:
                try:
                    pct = float(row.get("zdf"))
                except (TypeError, ValueError):
                    continue
                rows.append({
                    "code": row.get("code"),
                    "name": row.get("name"),
                    "change_pct": round(pct, 4),
                    "up": None,
                    "down": None,
                })
            total = int(data.get("total") or 0)
            offset += len(page)
            if not page or (total and offset >= total) or len(page) < 200:
                break
    if not rows:
        raise RuntimeError("腾讯板块接口返回空")
    rows.sort(key=lambda item: item["change_pct"], reverse=True)
    return {
        "total": len(rows),
        "top": rows[:5],
        "bottom": list(reversed(rows[-5:])),
    }


def _board_rank_with_fallback(kind: str) -> tuple[dict[str, Any], str]:
    """东财优先，失败退腾讯。返回 (排行, 来源)。两边都挂才抛异常。"""
    errors: list[str] = []
    for source, loader in (("eastmoney", _board_rank), ("tencent", _board_rank_tencent)):
        try:
            return loader(kind), source
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{source}: {exc}")
            logger.warning("板块排行取数失败（%s / %s）：%s", kind, source, exc)
    raise RuntimeError("；".join(errors))


def load_sectors(
    trade_date: _dt.date,
    *,
    today: Optional[_dt.date] = None,
    last_session: Optional[_dt.date] = None,
    now: Optional[_dt.datetime] = None,
) -> dict[str, Any]:
    """板块排行（东财 clist）。

    接口只给「最近一个交易日收盘」的板块涨跌幅，所以只有两种情形可信：

    * ``trade_date`` 就是最近一个已收盘交易日 —— 收盘后重跑当天、或周末补跑上周五，
      拿到的正是那一天的数；
    * 更早的历史日期 —— 无法复原，明确返回不可用，**绝不拿今天的数冒充那一天**。

    另外，当日盘中（15:00 前）不取：那时 clist 给的是未收盘的瞬时值，
    写进复盘会变成「半天的涨跌幅当全天」。
    """
    today = today or _dt.date.today()
    now = now or _dt.datetime.now()
    if last_session is None:
        try:
            last_session = last_trading_day(end=today)
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "reason": f"无法确认最近交易日：{exc}",
                "trade_date": trade_date.isoformat(),
            }
    if trade_date != last_session:
        return {
            "available": False,
            "reason": "板块排行只提供最近一个交易日的收盘快照，历史日期无法复原",
            "trade_date": trade_date.isoformat(),
            "last_session": last_session.isoformat() if last_session else None,
        }
    if trade_date == today and now.hour < 15:
        return {
            "available": False,
            "reason": "当日尚未收盘，板块涨幅是盘中瞬时值，不能当全天",
            "trade_date": trade_date.isoformat(),
        }
    out: dict[str, Any] = {
        "available": True,
        "asof": trade_date.isoformat(),
        "trade_date": trade_date.isoformat(),
    }
    sources: set[str] = set()
    for kind, key in (("industry", "industry"), ("concept", "concept")):
        try:
            block, source = _board_rank_with_fallback(kind)
            out[key] = block
            sources.add(source)
        except Exception as exc:  # noqa: BLE001
            logger.warning("板块排行取数失败（%s）：%s", kind, exc)
            out[key] = None
            out.setdefault("errors", []).append(f"{kind}: {exc}")
    if sources:
        # 东财与腾讯口径相同（都是最近一个交易日的收盘快照）；标出来便于排障与页面提示
        out["source"] = "eastmoney" if sources == {"eastmoney"} else "tencent"
    if out.get("industry") is None and out.get("concept") is None:
        return {
            "available": False,
            "reason": "东财与腾讯板块接口本次都不可用",
            "trade_date": trade_date.isoformat(),
        }
    return out


def sentiment_score(indices: list[dict[str, Any]], breadth: dict[str, Any]) -> dict[str, Any]:
    """情绪分：宽度 45% + 指数 35% + 涨跌停 20%（DSA 口径），确定性可复算。"""
    up = int(breadth.get("up") or 0)
    down = int(breadth.get("down") or 0)
    breadth_component = 100.0 * up / (up + down) if (up + down) else 50.0
    changes = [i["change_pct"] for i in indices if i.get("change_pct") is not None]
    index_component = _clamp(50 + (fmean(changes) / 3.0) * 50) if changes else 50.0
    limit_up = int(breadth.get("limit_up") or 0)
    limit_down = int(breadth.get("limit_down") or 0)
    limit_component = (
        100.0 * limit_up / (limit_up + limit_down) if (limit_up + limit_down) else 50.0
    )
    score = round(0.45 * breadth_component + 0.35 * index_component + 0.20 * limit_component)
    score = int(_clamp(score))
    return {
        "score": score,
        "label": sentiment_label(score),
        "parts": {
            "breadth": round(breadth_component, 1),
            "index": round(index_component, 1),
            "limit": round(limit_component, 1),
        },
        "weights": {"breadth": 0.45, "index": 0.35, "limit": 0.20},
    }


_SENTIMENT_BANDS = ((25, "极度恐惧"), (40, "恐惧"), (60, "中性"), (75, "贪婪"), (101, "极度贪婪"))


def sentiment_label(score: Optional[float]) -> Optional[str]:
    if score is None:
        return None
    for bound, label in _SENTIMENT_BANDS:
        if score < bound:
            return label
    return "极度贪婪"


def build(trade_date: _dt.date, *, today: Optional[_dt.date] = None, with_sectors: bool = True) -> dict[str, Any]:
    """组装一天的结构化大盘数据（不调模型）。"""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 AS x FROM trade_calendar WHERE trade_date = %s AND is_trading = 1",
                (trade_date,),
            )
            if not cur.fetchone():
                raise ReviewDataUnavailable(f"{trade_date} 不是交易日（trade_calendar 无记录）")
        indices = _indices(conn, trade_date)
        if not indices:
            raise ReviewDataUnavailable(f"{trade_date} 的指数数据还没入库")
        rows = _day_rows(conn, trade_date)
        if not rows:
            raise ReviewDataUnavailable(f"{trade_date} 的个股日线还没入库")
        st_today = _st_codes(conn, trade_date)
        prev_days = _trading_days_before(conn, trade_date, 1)
        prev_amount = None
        if prev_days:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT SUM(amount) AS amt FROM stock_daily WHERE trade_date = %s AND traded = 1 "
                    f"AND LEFT(code, 2) IN ({','.join(repr(p) for p in _A_PREFIXES)})",
                    (prev_days[-1],),
                )
                prev_amount = _f((cur.fetchone() or {}).get("amt"))
        streaks = _streaks(conn, trade_date, rows, st_today)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    up = down = flat = 0
    limit_up = limit_down = broken = 0
    amount = 0.0
    for row in rows:
        pct = _f(row.get("change_pct"))
        if pct is not None:
            if pct > 0:
                up += 1
            elif pct < 0:
                down += 1
            else:
                flat += 1
        amount += _f(row.get("amount")) or 0.0
        state = board_state(row, is_st=str(row["code"]) in st_today, day=trade_date)
        if state == "up":
            limit_up += 1
        elif state == "down":
            limit_down += 1
        elif state == "broken":
            broken += 1

    total = len(rows)
    touched = limit_up + broken
    breadth = {
        "total": total,
        "up": up,
        "down": down,
        "flat": flat,
        "up_ratio": round(100.0 * up / total, 2) if total else None,
        "limit_up": limit_up,
        "limit_down": limit_down,
        "broken": broken,
        "broken_rate": round(100.0 * broken / touched, 2) if touched else None,
        "st_count": len(st_today),
    }
    amount_yi = round(amount / 1e8, 2)
    turnover = {
        "amount_yi": amount_yi,
        "prev_amount_yi": round(prev_amount / 1e8, 2) if prev_amount else None,
        "change_pct": (
            round((amount - prev_amount) / prev_amount * 100, 2)
            if prev_amount and prev_amount > 0
            else None
        ),
    }
    structured: dict[str, Any] = {
        "trade_date": trade_date.isoformat(),
        "indices": indices,
        # 指数来源：library（库内收盘）/ tencent（库里当日缺失时的备用源）。
        # 页面据此在「二、指数结构」标「腾讯备用源」，不能让人以为是库里的收盘价。
        "indices_source": "tencent" if any(i.get("source") == "tencent" for i in indices) else "library",
        "breadth": breadth,
        "turnover": turnover,
        "ladder": streaks,
        "sectors": load_sectors(trade_date, today=today) if with_sectors else {
            "available": False,
            "reason": "回补的历史日只算数字骨架，不取板块（东财只提供最近一个交易日的快照）",
        },
    }
    structured["sentiment"] = sentiment_score(indices, breadth)
    return structured


def trading_days(limit: int = 60, *, end: Optional[_dt.date] = None) -> list[_dt.date]:
    """最近 N 个交易日（升序），用于回补。"""
    end = end or _dt.date.today()
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT trade_date FROM trade_calendar WHERE is_trading = 1 AND trade_date <= %s "
                "ORDER BY trade_date DESC LIMIT %s",
                (end, limit),
            )
            rows = cur.fetchall()
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    days = []
    for row in rows:
        value = row.get("trade_date")
        days.append(value.date() if isinstance(value, _dt.datetime) else value)
    return sorted(days)


def is_trading_day(day: _dt.date) -> bool:
    """``trade_calendar`` 里出现过的日期就是真实开过市的日子。"""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 AS x FROM trade_calendar WHERE trade_date = %s AND is_trading = 1",
                (day,),
            )
            return cur.fetchone() is not None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def last_trading_day(*, end: Optional[_dt.date] = None) -> Optional[_dt.date]:
    days = trading_days(1, end=end)
    return days[-1] if days else None


def flatten_numbers(value: Any, out: Optional[set[float]] = None) -> set[float]:
    """把结构化数据里所有数字摊平（供叙事的数字校验用）。"""
    out = out if out is not None else set()
    if isinstance(value, bool):
        return out
    if isinstance(value, (int, float)):
        out.add(float(value))
        out.add(round(float(value), 2))
        out.add(round(float(value), 1))
    elif isinstance(value, dict):
        for item in value.values():
            flatten_numbers(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            flatten_numbers(item, out)
    return out



