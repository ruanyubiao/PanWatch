"""扫全库，找出每只票历史上的「大涨一波」起涨点，落库成 rally_event。

口径（本文件是唯一出处）
------------------------
* **价格一律用后复权收盘**（``COALESCE(close_adj, close*adj_factor)``）。用不复权
  的收盘价会凭空造出 50%+：除权除息当天的价格断层会被当成暴涨，这是这类扫描
  最常见的错，而且错得悄无声息。
* **只在 ``traded=1`` 的交易日上找**。停牌日的收盘是沿用的，连续停牌会造出
  「几十天横盘后突然涨 60%」的假事件。
* **谷底（起涨点）必须是局部低点**：左右各 ``--k``（默认 10）个交易日内最低，
  且右侧要有 ``k`` 根来确认 —— 不确认的谷底会随着新数据不断后移，今天扫出来的
  事件明天就变了，条件也就不可复现。
* **起涨 = 从谷底往后至多 ``--max-days``（默认 120）个交易日内，后复权涨幅
  ≥ ``--gain``（默认 100%，2026-12-15 用户要求从 50% 提到 100%）**。取该窗口内的最高收盘作为峰值日。
* **新股阶段剔除**：``--min-listed-days``（默认 250 个交易日 ≈ 1 年）。上市首年属于
  次新股阶段（前 5 日无涨跌幅限制、首日炒作，走势结构与老股完全不同），而且
  起涨条件要回看 30~60 个交易日、胜率统计要有稳定样本。口径用「该票在
  stock_daily 里首个 ``traded=1`` 的交易日」当上市日（不用 stock_info.list_date：
  实测有 800 多条退市/更名股的 list_date 被刷成 2026-11-11，拿它算会得到负数）。
* **扫描起点 ``--start``（默认 2016-01-04 = ``analysis_floor``）**：起涨日早于它的
  事件不记录。2026-12-19 定：市值的历史股本只可靠到 2016 起、涨停制度跨板分支也
  从 2016 起才统一，早于此的事件生成的条件在评分窗口里多半命中 0（「样本为空」）。
  空串表示不限（旧行为）。``--prune`` 也只清理起点及之后的行，早于起点的旧行
  原样保留，删不删由人另行决定。
* ``--prune``：扫描完成后，把库里「这次没扫出来」的旧事件删掉（symbol+start_date
  不匹配的行），保留的行原样不动 —— 它们已经生成过条件、算过分数，不需要重评。
* 一波只记一条：记完跳到峰值日之后再继续找下一个谷底，所以同一波不会因为
  「中间有回撤」被拆成好几条，也不会因为「涨得更久」重复计数。
* 北交所（symbol 以 bj 开头、或代码 4/8/92 开头）不进池 —— 这是全局规则。

为什么 120 天之外还要多记四个字段（2026-12-08 加）
--------------------------------------------------
120 天是「一波」的上限，但「起涨」本身有快慢之分：半年涨 50% 和两周涨 50%，
起涨前的形态完全不是一回事。所以不缩小事件集合（否则旧数据不可比），而是把
快慢、可买性、起涨前的回撤记下来，由查询侧筛：

* ``days_to_50``：从谷底**首次**达到 +gain 用了几个交易日。``days`` 是到峰值的
  天数，两者不是一回事，页面上必须分开显示，否则会被读成「涨 50% 用了几天」。
* ``buyable``：谷底次日 ``high > low``（不是一字板）。重组复牌连拉一字板的事件
  买不进去，用它生成的「起涨前夜条件」也就没有实操意义。
* ``halt_days``：谷底到**首次**涨够 ``gain`` 这段里，该票缺了多少个「交易日历上
  本该交易、但它没有 ``traded=1`` 记录」的日子 = 停牌天数（2026-12-08 加）。
  和 ``buyable`` 分开两个字段，因为两种「买不进」不同：一字板是**买不到**，
  停牌是**根本不能交易**，复盘时该分开看。
* ``pre_dd_pct``：谷底相对前 ``--pre-window``（默认 60）个交易日最高收盘的跌幅，
  用来区分「先跌 40% 再涨」和「横盘直接涨」。
* ``max_dd_pct``：谷底到峰值之间的最大回撤，衡量「拿不拿得住」。


输出表 ``panwatch.rally_event``：一行 = 一只票的一波大涨（symbol+start_date 唯一）。
条件生成与评分结果回填在同一行（cond_* 列），扫描和评分可以分开跑、断点续跑。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))
from typing import Any, Iterator, Sequence

DEFAULT_GAIN = 100.0
DEFAULT_MAX_DAYS = 120
DEFAULT_K = 10
#: 起涨前回撤的参照窗口（交易日）
DEFAULT_PRE_WINDOW = 60
#: 上市不足这么多个交易日（≈1 年）不算 —— 新股阶段，2026-12-15 用户要求
DEFAULT_MIN_LISTED_DAYS = 250
#: 扫描起点（起涨日早于此的事件不记录）。与条件评分的统一起点同源：
#: 2026-12-19 用户定 —— 市值历史股本只可靠到 2016 起、涨停制度跨板分支也从
#: 2016 起才统一，早于此的事件生成的条件在评分窗口里多半命中 0（样本为空）。
from src.modules.market.fork_screen.floor import ANALYSIS_FLOOR_ISO as DEFAULT_START

TABLE = "rally_event"

DDL = f"""
CREATE TABLE IF NOT EXISTS `{TABLE}` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `symbol` VARCHAR(16) NOT NULL,
  `code` VARCHAR(8) NOT NULL,
  `name` VARCHAR(32) NULL,
  `start_date` DATE NOT NULL,
  `peak_date` DATE NOT NULL,
  `days` INT NOT NULL,
  `days_to_50` INT NULL,
  `pre_dd_pct` DECIMAL(8,2) NULL,
  `max_dd_pct` DECIMAL(8,2) NULL,
  `buyable` TINYINT NULL,
  `halt_days` INT NULL,
  `base_close` DECIMAL(16,4) NULL,
  `peak_close` DECIMAL(16,4) NULL,
  `gain_pct` DECIMAL(10,2) NOT NULL,
  `cap_yi` DECIMAL(14,2) NULL,
  `tier` VARCHAR(8) NULL,
  `window_days` INT NULL,
  `cond_json` JSON NULL,
  `cond_score` DECIMAL(8,1) NULL,
  `cond_prob` DECIMAL(6,2) NULL,
  `cond_avg_win` DECIMAL(8,2) NULL,
  `cond_avg_loss` DECIMAL(8,2) NULL,
  `cond_expect` DECIMAL(8,2) NULL,
  `cond_samples` INT NULL,
  `cond_status` VARCHAR(12) NOT NULL DEFAULT 'pending',
  `cond_msg` VARCHAR(255) NULL,
  `scored_at` DATETIME NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_symbol_start` (`symbol`,`start_date`),
  KEY `idx_start` (`start_date`),
  KEY `idx_gain` (`gain_pct`),
  KEY `idx_tier` (`tier`),
  KEY `idx_status` (`cond_status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""

#: 四档的边界**不在本文件定义**：唯一出处是 ``src.modules.market.fork_screen.tiers``。
#: 2026-12-07 这里曾抄过一份 50/150/300，用户改分档后两份就会悄悄分叉 —— 抄一份是
#: 最容易漏改的地方，所以改成惰性 import（本脚本是脱离应用单独跑的，模块级 import
#: 会在 sys.path 还没配好时炸）。
def tier_of(cap_yi: float | None) -> str | None:
    """市值（**亿元**）→ 档位名；缺失/非法返回 ``None``（不分档）。下界含、上界不含。"""
    from src.modules.market.fork_screen.tiers import TIERS

    if cap_yi is None:
        return None
    try:
        cap = float(cap_yi)
    except (TypeError, ValueError):
        return None
    if cap <= 0:
        return None
    for name, low, high in TIERS:
        if low is not None and cap < low:
            continue
        if high is not None and cap >= high:
            continue
        return name
    return None


def is_beijing(symbol: str, code: str) -> bool:
    """北交所：bj 前缀，或 4/8/92 开头的 6 位码。"""
    if symbol.lower().startswith("bj"):
        return True
    return code[:2] in {"43", "83", "87", "88"} or code.startswith("92")


def before_start(start_date: Any, floor: str | None) -> bool:
    """起涨日是否早于扫描起点 ``floor``（ISO 日期）。``floor`` 为空/None 表示不限。

    只比 ``YYYY-MM-DD`` 前 10 个字符，所以传 date / datetime / 字符串都成立。
    """
    if not floor:
        return False
    return str(start_date)[:10] < str(floor)[:10]


# ---------------------------------------------------------------- 数据读取


def _symbols(conn: Any) -> list[str]:
    """全部股票代码。走 ``uk_symbol_date`` 的索引前缀做松散扫描，不做全表。"""
    with conn.cursor() as cursor:
        cursor.execute("SELECT DISTINCT symbol FROM stock_daily WHERE symbol NOT LIKE 'bj%%'")
        return [str(row["symbol"] if isinstance(row, dict) else row[0]) for row in cursor.fetchall() or []]


def _stock_quotes(conn: Any, limit: int | None) -> Iterator[tuple[str, list[tuple]]]:
    """按 symbol 逐个产出 ``(symbol, rows)``；rows 已按 trade_date 升序。

    逐只查而不是一条 ``ORDER BY symbol, trade_date`` 扫全表：后者在 1800 万行上
    要几十秒才开始吐第一行，会直接撞上连接读超时（实测 2013 Lost connection）。
    逐只查走 ``uk_symbol_date (symbol, trade_date)``，一只几十毫秒，
    而且天然的断点就是「第几只」。
    """
    from pymysql.cursors import SSCursor

    symbols = _symbols(conn)
    columns = 6
    for index, symbol in enumerate(symbols):
        if limit is not None and index >= limit:
            return
        cursor = conn.cursor(SSCursor)
        try:
            cursor.execute(
                "SELECT symbol, trade_date, "
                "COALESCE(close_adj, close * COALESCE(adj_factor, 1)) AS c_adj, "
                "total_market_cap, high, low "
                "FROM stock_daily WHERE traded = 1 AND symbol = %s ORDER BY trade_date",
                (symbol,),
            )
            bucket: list[tuple] = []
            for row in cursor:
                if len(row) != columns:
                    raise RuntimeError(f"列数不对：{len(row)}")
                _sym, trade_date, c_adj, mcap, high, low = row
                if c_adj is None:
                    continue
                bucket.append(
                    (
                        trade_date,
                        float(c_adj),
                        float(mcap) if mcap else None,
                        float(high) if high is not None else None,
                        float(low) if low is not None else None,
                    )
                )
        finally:
            cursor.close()
        if bucket:
            yield symbol, bucket


# ---------------------------------------------------------------- 波谷识别


def find_rallies(
    rows: Sequence[tuple],
    *,
    gain: float = DEFAULT_GAIN,
    max_days: int = DEFAULT_MAX_DAYS,
    k: int = DEFAULT_K,
    pre_window: int = DEFAULT_PRE_WINDOW,
    seq_map: dict[Any, int] | None = None,
) -> list[dict[str, Any]]:
    """在一只票的（trade_date, c_adj, mcap[, high, low]）序列里找出所有 ≥gain 的起涨波。

    返回每条：start_index / peak_index / start_date / peak_date / days /
    base_close / peak_close / gain_pct / cap_yi，外加 2026-12-08 新增的
    days_to_50 / pre_dd_pct / max_dd_pct / buyable / halt_days（见模块 docstring）。

    ``rows`` 允许只有 3 列（老测试与本函数的纯函数性质），此时 ``buyable``
    返回 ``None``（未知），不猜。``seq_map`` 是「交易日 → 日历序号」，
    不给时 ``halt_days`` 为 ``None``（同样不猜）。
    """
    n = len(rows)
    if n < k * 2 + 2:
        return []
    prices = [row[1] for row in rows]
    events: list[dict[str, Any]] = []
    index = k
    while index <= n - 1 - k:  # 右侧要留 k 根确认谷底
        # 局部低点：左右各 k 根之内最低
        window = prices[index - k: index + k + 1]
        if prices[index] != min(window):
            index += 1
            continue
        # 从谷底往后找峰值
        end = min(index + max_days, n - 1)
        if end <= index:
            break
        forward = prices[index + 1: end + 1]
        peak_gain = max(forward)
        if peak_gain <= 0:
            index += 1
            continue
        peak_index = index + 1 + forward.index(peak_gain)
        base = prices[index]
        pct = (peak_gain / base - 1.0) * 100.0 if base > 0 else 0.0
        if pct >= gain:
            mcap = rows[index][2]
            days_to_50 = _days_to_target(prices, index, peak_index, base, gain)
            events.append(
                {
                    "start_index": index,
                    "peak_index": peak_index,
                    "start_date": rows[index][0],
                    "peak_date": rows[peak_index][0],
                    "days": peak_index - index,
                    "base_close": base,
                    "peak_close": peak_gain,
                    "gain_pct": round(pct, 2),
                    "cap_yi": round(mcap / 1e8, 2) if mcap else None,
                    "days_to_50": days_to_50,
                    "pre_dd_pct": _pre_drawdown(prices, index, base, pre_window),
                    "max_dd_pct": _max_drawdown(prices, index, peak_index, base),
                    "buyable": _buyable(rows, index + 1),
                    "halt_days": _halt_days(rows, index, days_to_50, seq_map),
                }
            )
            index = peak_index + 1  # 同一波不重复计
        else:
            index += 1
    return events


def _days_to_target(
    prices: Sequence[float], start: int, peak: int, base: float, gain: float
) -> int | None:
    """从谷底**首次**达到 ``base*(1+gain%)`` 用了几个交易日（不含谷底当天）。"""
    if base <= 0:
        return None
    target = base * (1.0 + gain / 100.0)
    for offset in range(1, peak - start + 1):
        if prices[start + offset] >= target:
            return offset
    return None


def _halt_days(
    rows: Sequence[tuple], start: int, offset: int | None, seq_map: dict[Any, int] | None
) -> int | None:
    """谷底到首次涨够 gain 这段里缺了几个交易日（= 停牌天数）。

    ``offset`` 是 ``_days_to_target`` 的结果（相对谷底的交易日数，不含谷底当天）。
    没给日历（``seq_map``）、或算不出来时返回 ``None`` —— 不猜、不填 0。
    """
    if seq_map is None or offset is None:
        return None
    if offset <= 0:
        return 0
    hit = start + offset
    if hit >= len(rows):
        return None
    s0 = _cal_seq(seq_map, rows[start][0])
    s1 = _cal_seq(seq_map, rows[hit][0])
    if s0 is None or s1 is None:
        return None
    return max(0, (s1 - s0) - offset)


def _cal_seq(seq_map: dict[Any, int], day: Any) -> int | None:
    """把行里的日期换成日历序号。行给的是 date，日历也是 date；字符串也兜一下。"""
    if day in seq_map:
        return seq_map[day]
    text = str(day)[:10]
    return seq_map.get(text)


def _since_listing(seq_map: dict[Any, int] | None, first_day: Any, start_day: Any) -> int | None:
    """起涨日距「首个有成交的交易日」过了几个交易日；算不出来返回 ``None``。

    用 stock_daily 里首个 ``traded=1`` 的日期当上市日，不看 stock_info.list_date
    （那个字段对退市/更名股不可靠，实测有 800 多条被刷成 2026-11-11）。
    """
    if seq_map is None:
        return None
    s0 = _cal_seq(seq_map, first_day)
    s1 = _cal_seq(seq_map, start_day)
    if s0 is None or s1 is None:
        return None
    return s1 - s0


def _load_calendar(conn: Any) -> dict[Any, int]:
    """交易日 → 日历序号（只取 is_trading=1）。"""
    cur = conn.cursor()
    try:
        cur.execute("SELECT trade_date, seq FROM trade_calendar WHERE is_trading = 1")
        out: dict[Any, int] = {}
        for row in cur.fetchall() or []:
            # 这个库连接是 DictCursor，行是 dict 不是 tuple —— 按元组解包会把键名
            # 'seq' 拿去 int() 而静默失败（2026-12-08 实际踩过：日历整份作废）。
            if isinstance(row, dict):
                day, seq = row.get("trade_date"), row.get("seq")
            else:
                day, seq = row[0], row[1]
            if day is None or seq is None:
                continue
            out[day] = int(seq)
            out[str(day)[:10]] = int(seq)
        return out
    finally:
        cur.close()


def _pre_drawdown(prices: Sequence[float], start: int, base: float, pre_window: int) -> float | None:
    """谷底相对前 ``pre_window`` 根最高收盘的跌幅（负数 = 先跌后涨）。"""
    prior = prices[max(0, start - pre_window): start]
    if not prior or base <= 0:
        return None
    prior_max = max(prior)
    if prior_max <= 0:
        return None
    return round((base / prior_max - 1.0) * 100.0, 2)


def _max_drawdown(prices: Sequence[float], start: int, peak: int, base: float) -> float | None:
    """谷底到峰值之间的最大回撤（%）。衡量半路能不能拿住。"""
    if base <= 0 or peak <= start:
        return None
    run_max = base
    worst = 0.0
    for offset in range(1, peak - start + 1):
        value = prices[start + offset]
        if value > run_max:
            run_max = value
        if run_max > 0:
            dd = (1.0 - value / run_max) * 100.0
            if dd > worst:
                worst = dd
    return round(worst, 2)


def _buyable(rows: Sequence[tuple], day: int) -> int | None:
    """起涨次日 ``high > low``（不是一字板）→ 1；一字板 → 0；缺 high/low → None。"""
    if day < 0 or day >= len(rows):
        return None
    row = rows[day]
    if len(row) < 5:
        return None
    high, low = row[3], row[4]
    if high is None or low is None:
        return None
    return 1 if high > low else 0


# ---------------------------------------------------------------- 写库


def _preset_connect() -> Any:
    """连 ``panwatch`` 库（PRESET_DB_*）。读行情用 stock 库，写事件用这个库。"""
    import pymysql
    from pymysql.cursors import DictCursor

    user = os.environ.get("PRESET_DB_USER")
    password = os.environ.get("PRESET_DB_PASSWORD")
    if not user or not password:
        raise SystemExit("未配置 PRESET_DB_USER / PRESET_DB_PASSWORD，无法写事件表")
    return pymysql.connect(
        host=os.environ.get("PRESET_DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("PRESET_DB_PORT") or 3306),
        user=user,
        password=password,
        database=os.environ.get("PRESET_DB_NAME", "panwatch"),
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=True,
        connect_timeout=8,
    )


#: 后加的列（CREATE TABLE IF NOT EXISTS 不会给已有表补列，必须显式迁移）
_EXTRA_COLUMNS_MIGRATION = {
    "days_to_50": "INT NULL",
    "pre_dd_pct": "DECIMAL(8,2) NULL",
    "max_dd_pct": "DECIMAL(8,2) NULL",
    "buyable": "TINYINT NULL",
    "halt_days": "INT NULL",
}


def ensure_table(conn: Any) -> None:
    with conn.cursor() as cursor:
        cursor.execute(DDL)
        # information_schema 在 MySQL 8 返回的列名是大写 COLUMN_NAME，
        # dict 游标的键不可靠，所以按「第一个值」取，不按名字取。
        cursor.execute(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
            (TABLE,),
        )
        existing = set()
        for row in cursor.fetchall() or []:
            value = next(iter(row.values())) if isinstance(row, dict) else row[0]
            existing.add(str(value).lower())
        for name, spec in _EXTRA_COLUMNS_MIGRATION.items():
            if name not in existing:
                cursor.execute(f"ALTER TABLE `{TABLE}` ADD COLUMN `{name}` {spec}")


def _names(conn: Any, symbols: Sequence[str]) -> dict[str, str]:
    """一次查一批名字（stock_info），查不到就给空串，不抛错。"""
    if not symbols:
        return {}
    import pymysql
    from pymysql.cursors import DictCursor

    out: dict[str, str] = {}
    conn2 = pymysql.connect(
        host=os.environ["STOCK_DB_HOST"],
        port=int(os.environ.get("STOCK_DB_PORT") or 3306),
        user=os.environ.get("STOCK_DB_RO_USER") or os.environ["STOCK_DB_USER"],
        password=os.environ.get("STOCK_DB_RO_PASSWORD") or os.environ["STOCK_DB_PASSWORD"],
        database=os.environ.get("STOCK_DB_NAME", "stock"),
        charset="utf8mb4",
        cursorclass=DictCursor,
        connect_timeout=8,
    )
    try:
        marks = ",".join(["%s"] * len(symbols))
        with conn2.cursor() as cursor:
            cursor.execute(f"SELECT symbol, name FROM stock_info WHERE symbol IN ({marks})", tuple(symbols))
            for row in cursor.fetchall() or []:
                out[str(row["symbol"])] = str(row.get("name") or "")
    finally:
        conn2.close()
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="扫描全库大涨起涨点")
    parser.add_argument("--gain", type=float, default=DEFAULT_GAIN)
    parser.add_argument("--max-days", type=int, default=DEFAULT_MAX_DAYS)
    parser.add_argument("--k", type=int, default=DEFAULT_K)
    parser.add_argument("--pre-window", type=int, default=DEFAULT_PRE_WINDOW)
    parser.add_argument("--min-listed-days", type=int, default=DEFAULT_MIN_LISTED_DAYS,
                        help="上市不足这么多个交易日的事件跳过（0 = 不过滤）")
    parser.add_argument("--prune", action="store_true",
                        help="扫完后删掉库里这次没扫出来的旧事件（保留的行不动，不重评）")
    parser.add_argument("--start", default=DEFAULT_START,
                        help=f"起涨日早于此日期的事件不记录（默认 {DEFAULT_START}，空串=不限）")
    parser.add_argument("--limit", type=int, default=None, help="只扫前 N 只（自测用）")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写库")
    parser.add_argument("--no-write", action="store_true", help="同 --dry-run，兼容旧写法")
    args = parser.parse_args(argv)

    from src.modules.market.api import fork_market

    write = not (args.dry_run or args.no_write)
    out = _preset_connect() if write else None
    if out is not None:
        ensure_table(out)

    conn = fork_market._connect()
    try:
        seq_map: dict[Any, int] | None = _load_calendar(conn)
    except Exception as exc:  # noqa: BLE001 —— 日历拉不到不该让整轮扫描失败
        print(f"警告：交易日历不可用，halt_days 将为空（{exc}）", flush=True)
        seq_map = None
    total_events = 0
    total_stocks = 0
    skipped_new_listing = 0
    skipped_pre_floor = 0
    seen: set[tuple[str, str]] = set()
    started = _dt.datetime.now()
    try:
        batch: list[dict[str, Any]] = []
        batch_symbols: list[str] = []
        for symbol, rows in _stock_quotes(conn, args.limit):
            code = symbol[-6:] if len(symbol) >= 6 else symbol
            if is_beijing(symbol, code):
                continue
            total_stocks += 1
            events = find_rallies(
                rows,
                gain=args.gain,
                max_days=args.max_days,
                k=args.k,
                pre_window=args.pre_window,
                seq_map=seq_map,
            )
            first_day = rows[0][0] if rows else None
            for event in events:
                if args.min_listed_days > 0:
                    gap = _since_listing(seq_map, first_day, event["start_date"])
                    if gap is not None and gap < args.min_listed_days:
                        skipped_new_listing += 1
                        continue
                if before_start(event["start_date"], args.start):
                    skipped_pre_floor += 1
                    continue
                event["symbol"] = symbol
                event["code"] = code
                event["tier"] = tier_of(event["cap_yi"])
                seen.add((symbol, str(event["start_date"])[:10]))
                batch.append(event)
            batch_symbols.append(symbol)
            if len(batch) >= 500:
                total_events += _flush(out, batch, batch_symbols, write)
                batch, batch_symbols = [], []
            if total_stocks % 500 == 0:
                elapsed = (_dt.datetime.now() - started).total_seconds()
                print(
                    f"[{elapsed:6.0f}s] 股票 {total_stocks}，事件 {total_events + len(batch)}"
                    f"（新股阶段跳过 {skipped_new_listing}，早于起点跳过 {skipped_pre_floor}）",
                    flush=True,
                )
        total_events += _flush(out, batch, batch_symbols, write)
        if write and out is not None:
            # SQLite 建表时没保留 MySQL 的 DEFAULT 'pending'（兼容层 DDL 翻译丢了），
            # 新插入的行 cond_status 会是 NULL；流水线只认 'pending'，不修就永远排不上队。
            with out.cursor() as cursor:
                cursor.execute(
                    "UPDATE `rally_event` SET cond_status = 'pending' WHERE cond_status IS NULL"
                )
        if write and args.prune:
            removed, kept = _prune_missing(out, seen, since=args.start)
            print(
                f"清理：删掉这次没扫出来的旧事件 {removed} 条，保留 {kept} 条"
                f"（早于起点 {args.start or '不限'} 的行不参与清理）",
                flush=True,
            )
    finally:
        conn.close()
        if out is not None:
            out.close()

    elapsed = (_dt.datetime.now() - started).total_seconds()
    print(
        f"完成：股票 {total_stocks} 只，事件 {total_events} 条"
        f"（新股阶段跳过 {skipped_new_listing}，早于起点跳过 {skipped_pre_floor}），"
        f"耗时 {elapsed:.0f}s",
        flush=True,
    )
    return 0


def _prune_missing(
    out: Any, keep: set[tuple[str, str]], since: str | None = None
) -> tuple[int, int]:
    """删掉 ``keep`` 之外的旧事件（symbol+start_date 不匹配）。

    保留的行一个字都不动 —— 它们已经生成过条件、算过分数，不需要重评。
    用「读全表 id+键 → Python 里比对 → 按 id 分批删」而不是一条大 SQL：
    NOT EXISTS 子查询在 6 万行上要扫好几遍，且 SQLite 兼容层对临时表不保证。
    """
    with out.cursor() as cursor:
        cursor.execute("SELECT id, symbol, start_date FROM `rally_event`")
        rows = cursor.fetchall() or []
    doomed: list[int] = []
    for row in rows:
        if isinstance(row, dict):
            rid, symbol, start_date = row.get("id"), row.get("symbol"), row.get("start_date")
        else:
            rid, symbol, start_date = row[0], row[1], row[2]
        if before_start(start_date, since):
            continue          # 早于扫描起点的行不参与清理（保留旧的，由人决定删不删）
        if (str(symbol), str(start_date)[:10]) not in keep:
            doomed.append(int(rid))
    for start in range(0, len(doomed), 400):
        chunk = doomed[start: start + 400]
        marks = ",".join(["%s"] * len(chunk))
        with out.cursor() as cursor:
            cursor.execute(f"DELETE FROM `rally_event` WHERE id IN ({marks})", tuple(chunk))
    return len(doomed), len(rows) - len(doomed)


def _flush(out: Any, batch: list[dict[str, Any]], symbols: list[str], write: bool) -> int:
    if not batch:
        return 0
    names = _names(out, sorted(set(symbols))) if write else {}
    if not write:
        for event in batch[:5]:
            print(
                f"  {event['symbol']} {event['start_date']} → {event['peak_date']} "
                f"+{event['gain_pct']:.1f}% ({event['days']}日) {event['tier']}",
                flush=True,
            )
        return len(batch)
    sql = f"""
        INSERT INTO `{TABLE}`
            (symbol, code, name, start_date, peak_date, days, days_to_50,
             pre_dd_pct, max_dd_pct, buyable, halt_days,
             base_close, peak_close, gain_pct, cap_yi, tier)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON DUPLICATE KEY UPDATE
            peak_date=VALUES(peak_date), days=VALUES(days),
            days_to_50=VALUES(days_to_50), pre_dd_pct=VALUES(pre_dd_pct),
            max_dd_pct=VALUES(max_dd_pct), buyable=VALUES(buyable),
            halt_days=VALUES(halt_days),
            base_close=VALUES(base_close), peak_close=VALUES(peak_close),
            gain_pct=VALUES(gain_pct), cap_yi=VALUES(cap_yi), tier=VALUES(tier)
    """
    rows = [
        (
            e["symbol"], e["code"], names.get(e["symbol"], ""), e["start_date"],
            e["peak_date"], e["days"], e.get("days_to_50"),
            e.get("pre_dd_pct"), e.get("max_dd_pct"), e.get("buyable"),
            e.get("halt_days"),
            round(e["base_close"], 4), round(e["peak_close"], 4),
            e["gain_pct"], e["cap_yi"], e["tier"],
        )
        for e in batch
    ]
    with out.cursor() as cursor:
        cursor.executemany(sql, rows)
    return len(rows)


if __name__ == "__main__":
    sys.exit(main())
