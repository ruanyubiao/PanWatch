"""交易日历：本机行情库里出现过的日期 = 真实开过市的日期。

为什么不再用「工作日 = 交易日」
-------------------------------
五一/国庆/春节这类长假会让「工作日近似」把休市日说成「盘中」，摘要里就会凭空写出
「今日盘中主力流出」这种背景。`trade_calendar` 每个真实交易日一行（`is_trading=1`，
由日线数据反推，1990 年至今全量），**某一天在表里出现过就等于那天真的开过市** ——
这是最便宜也最准的日历，不用拉第三方日历接口，也不用逐年维护节假日表。

库里还没有的那一天（今天，收盘前采集任务还没跑），用东财上证指数快照的时间戳
（``push2`` 的 ``f86``）兜底：

- 快照日期 == 今天            → 今天开市（盘中 / 午休 / 收盘竞价都能判）
- 快照日期 <  今天 且已过 09:30 → 今天休市（长假）
- 快照日期 <  今天 且未到 09:30 → 开盘前无法确认，按开市处理（此时标签只会是「盘前」）

三种来源用 ``source`` 区分：``db`` / ``live``（东财 push2）/ ``live_tx``（腾讯，
push2 被这台的出口 IP 限流时的第二实时源）/ ``holiday_cal``（预排休市表命中，**确定**
休市）/ ``preopen`` / ``db_approx``（两个实时源都不可用，但日历表给出了准确的上一交易日）
/ ``approx``（连日历表都没有）。``service`` 只在 ``approx`` 和 ``db_approx`` 时写进
「数据缺口」，而且两者措辞不同 —— 前者是「日历不可用」，后者是「日历准、今天的开市状态
按工作日推断」，不能混成一句。

预排休市表 ``trade_holiday``（``bin/preload_trade_holiday.py`` 写入，来源是交易所年度
公告／国务院放假通知）把第三级兜底从「近似」变成「确定」：某天在表里就判休市，不再
依赖「工作日 = 交易日」。它不能盖过**实际数据**——库里当天有开市记录、或实时快照已经
显示今天在交易，一律以实际数据为准（交易所临时调休时预排表会过期，代码会打警告）。
"""

from __future__ import annotations

import datetime as _dt
import logging
import threading
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
_INDEX_SECID = "1.000001"  # 上证指数
_TENCENT_INDEX_URL = "https://qt.gtimg.cn/q=sh000001"  # 第二实时源（push2 被限流时用）
_QUOTE_TIMEOUT = 6
_CACHE_TTL_SECONDS = 300  # 5 分钟：盘中足够准，又不至于每次分析都打一次行情库

_CACHE: dict[str, Any] = {}
_LOCK = threading.Lock()


def _connect() -> Any:
    """复用 ``data._connect``：凭据只有一份（STOCK_DB_RO_*），不在这里重复读环境变量。"""
    from . import data as _data

    return _data._connect()


def _db_last_trade_date(conn: Any) -> Optional[_dt.date]:
    with conn.cursor() as cur:
        cur.execute("SELECT MAX(trade_date) AS d FROM trade_calendar WHERE is_trading = 1")
        row = cur.fetchone()
    value = (row or {}).get("d")
    if isinstance(value, _dt.datetime):
        return value.date()
    return value if isinstance(value, _dt.date) else None


def _db_has(conn: Any, day: _dt.date) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 AS x FROM trade_calendar WHERE trade_date = %s AND is_trading = 1 LIMIT 1",
            (day,),
        )
        return cur.fetchone() is not None


def _db_holiday(conn: Any, day: _dt.date) -> Optional[str]:
    """预排休市表命中就给假期名，否则 None。

    表不存在（还没跑过 ``bin/preload_trade_holiday.py``）时返回 None，行为与引入这张
    表之前完全一致 —— 不能因为缺一张可选表就让整条分析失败。
    """
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT name FROM trade_holiday WHERE trade_date = %s LIMIT 1",
                (day,),
            )
            row = cur.fetchone()
    except Exception as exc:  # noqa: BLE001 - 表不存在/权限问题都不该拖垮日历
        logger.debug("读预排休市表失败（忽略）：%s", exc)
        return None
    if not row:
        return None
    # 游标形状两种都可能：dict（默认）与 tuple（SSCursor 语义）
    if isinstance(row, dict):
        value = row.get("name")
    else:
        value = row[0] if row else None
    return str(value) if value else "节假日"


def _index_last_trade_date() -> Optional[_dt.date]:
    """上证指数快照对应的日期（东财 push2，免 key）。失败给 None。"""
    try:
        import httpx

        with httpx.Client(timeout=_QUOTE_TIMEOUT, follow_redirects=True) as client:
            resp = client.get(
                "https://push2.eastmoney.com/api/qt/stock/get",
                params={"secid": _INDEX_SECID, "fields": "f57,f58,f86"},
                headers={"User-Agent": _UA, "Referer": "https://quote.eastmoney.com/"},
            )
            resp.raise_for_status()
            stamp = ((resp.json() or {}).get("data") or {}).get("f86")
        if not stamp:
            return None
        return _dt.datetime.fromtimestamp(int(stamp)).date()
    except Exception as exc:  # noqa: BLE001 - 日历兜底失败不该让整条分析失败
        logger.warning("取指数快照失败，交易日历退回工作日近似：%s", exc)
        return None


def _tencent_last_trade_date() -> Optional[_dt.date]:
    """腾讯行情快照的日期（push2 被这台的出口 IP 限流时的第二实时源）。

    只解析日期，不取价格 —— 日历只关心「今天开没开市」。字段位置不写死：腾讯
    在中间穿插大量占位 0，可靠锚点是 14 位时间戳（``YYYYMMDDHHMMSS``），它前 4 位
    就是快照日期。管道同步本身就用腾讯，口径同源，不是新引入的第三方。
    """
    try:
        import httpx

        with httpx.Client(timeout=_QUOTE_TIMEOUT, follow_redirects=True) as client:
            resp = client.get(
                _TENCENT_INDEX_URL,
                headers={"User-Agent": _UA, "Referer": "https://gu.qq.com/"},
            )
            resp.raise_for_status()
            text = resp.content.decode("gbk", errors="replace")
    except Exception as exc:  # noqa: BLE001
        logger.warning("取腾讯快照失败：%s", exc)
        return None

    for line in text.splitlines():
        if "=" not in line:
            continue
        body = line.partition("=")[2].strip().strip(";").strip('"')
        for part in body.split("~"):
            if len(part) == 14 and part.isdigit() and part.startswith("20"):
                try:
                    return _dt.date(int(part[0:4]), int(part[4:6]), int(part[6:8]))
                except ValueError:
                    break
    return None


def _resolve_uncached(now: _dt.datetime) -> dict[str, Any]:
    day = now.date()
    last: Optional[_dt.date] = None
    holiday: Optional[str] = None
    try:
        conn = _connect()
        try:
            last = _db_last_trade_date(conn)
            holiday = _db_holiday(conn, day)
            if last is not None and day <= last:
                # 库里已覆盖这一天：出现过 = 开过市，没出现 = 休市（周末 / 长假）
                return {
                    "is_trading_day": _db_has(conn, day),
                    "source": "db",
                    "last_trade_date": last,
                    "holiday": holiday,
                }
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读行情库日历失败：%s", exc)

    # 库里还没有今天（收盘前没跑采集），用指数快照兜底
    index_day = _index_last_trade_date()
    live_source = "live"
    if index_day is None:
        # push2 被限流时换腾讯：管道同步本来就用腾讯，口径同源
        index_day = _tencent_last_trade_date()
        live_source = "live_tx"
    if index_day is not None:
        if index_day >= day:
            if holiday:
                # 预排表说休市、但快照显示今天在交易 → 交易所临时调休，以实际数据为准
                logger.warning(
                    "预排休市表标 %s 为「%s」，但指数快照显示今天在交易；以实际交易为准，"
                    "请核实后在 config/cn_holidays.json 修正",
                    day,
                    holiday,
                )
            return {
                "is_trading_day": True,
                "source": live_source,
                "last_trade_date": index_day,
                "holiday": holiday,
            }
        if holiday:
            # 快照停在上一交易日 + 预排表说今天休市 → 确定休市（开盘前也能判）
            return {
                "is_trading_day": False,
                "source": "holiday_cal",
                "last_trade_date": index_day,
                "holiday": holiday,
            }
        if now.time() < _dt.time(9, 30):
            # 开盘前快照还没更新，今天是否开市无法确认；此时阶段只会显示「盘前」
            return {"is_trading_day": True, "source": "preopen", "last_trade_date": index_day}
        if day.weekday() < 5:
            # 工作日但指数没交易 → 长假休市
            return {"is_trading_day": False, "source": live_source, "last_trade_date": index_day}

    # 两个实时源都不可用。
    # 预排休市表命中就是**确定**休市，不必再靠「工作日 = 交易日」猜。
    if holiday:
        return {
            "is_trading_day": False,
            "source": "holiday_cal",
            "last_trade_date": last,
            "holiday": holiday,
        }

    # 日历表仍然给出了「上一个交易日」，据此只做工作日近似。
    # 和「连日历表都没有」区分开 —— 前者上一交易日是准的，后者连这个都没有。
    if last is not None:
        return {
            "is_trading_day": day.weekday() < 5,
            "source": "db_approx",
            "last_trade_date": last,
        }

    # 三个来源都拿不到：退回工作日近似，并让 service 把它写进数据缺口
    return {
        "is_trading_day": day.weekday() < 5,
        "source": "approx",
        "last_trade_date": last or index_day,
    }


def resolve(now: Optional[_dt.datetime] = None) -> dict[str, Any]:
    """今天的交易日状态：``is_trading_day`` / ``source`` / ``last_trade_date`` / ``holiday``。

    ``source``：``db``（行情库日历，最准）/ ``live``（指数快照）/ ``live_tx``（腾讯快照）/
    ``holiday_cal``（预排休市表命中，确定休市）/ ``preopen``（开盘前）/ ``db_approx``
    （实时源不可用，退到日历表给出的上一交易日）/ ``approx``（连日历表都没有）。
    ``holiday`` 是命中的假期名（如「春节」），没命中为 None。
    """
    now = now or _dt.datetime.now()
    key = now.strftime("%Y-%m-%dT%H:%M")[:-1]  # 10 分钟一档，避免盘中反复查库
    with _LOCK:
        cached = _CACHE.get("value")
        if cached and cached.get("key") == key and time.time() - cached.get("ts", 0) < _CACHE_TTL_SECONDS:
            return dict(cached["data"])

    data = _resolve_uncached(now)
    with _LOCK:
        _CACHE["value"] = {"key": key, "ts": time.time(), "data": data}
    return dict(data)
