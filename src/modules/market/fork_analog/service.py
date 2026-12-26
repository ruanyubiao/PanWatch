"""历史曲线对照的服务层：生成条件 → 后台回放打分 → 保存成正式条件。

为什么要后台子进程
------------------
回放一次是「全市场 × 三年 × 每天求值」，实测 2–4 分钟、面板常驻几百 MB。
同步 HTTP 一定超时（nginx 60s），而且在 uvicorn 的单事件循环里跑会把所有接口
卡死。所以这里只负责「排一个任务、立刻返回」，真正的活在
``scripts/analog_worker.py`` 里，页面轮询状态。

与「条件探索」的区别（别混）
--------------------------
条件探索是**搜索**：变异 → 打分 → 保留高分。本模块是**对照**：把一只票现在的
形态写死成一条条件，再去历史里找同类窗口，回答「它现在这个样子，过去出现过几次、
后来怎么走的」。所以只有一条条件、没有变异、没有队列，结果可以复现。
"""

from __future__ import annotations

import datetime as _dt
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Sequence

from ..api import fork_market
from ..fork_screen import presets as preset_api
from ..fork_screen.evaluator import build_series
from ..fork_screen.repository import bars_sql, extras_select, latest_trade_date
from . import features, store
from .features import AnalogFeatureError, WINDOW_MAX, WINDOW_MIN, WINDOW_DEFAULT

#: 回放区间：最近 3 年。更长不会让结论更可靠（老市场的形态分布不一样），
#: 但会让面板和耗时线性上涨，4C4G 上不划算。
LOOKBACK_YEARS = 3
#: 评估日上限：超过就按每 N 天抽 1 天，页面上会写明抽了多少，
#: 不允许「偷偷降精度」——抽稀会放大方差，用户有权知道。
MAX_EVAL_DAYS = 600
#: 特征计算需要的列（量比用 volume、成交额用 amount、换手与市值各一列）
_EXTRA_COLUMNS: tuple[str, ...] = ("volume", "amount", "turnover_rate", "total_market_cap")
#: 取多少根日线：窗口最多 60，再留 20 根给均线预热
_WARMUP_BARS = 20


class AnalogError(Exception):
    """业务错误（400/404/409 由 API 层翻译）。"""


class AnalogBusy(AnalogError):
    """已经有一次对照在跑（4C4G 同时只允许一个）。"""


def _repo_root() -> Path:
    """脚本所在根目录：**优先 app**，回退到仓库根。

    发布脚本只铺 ``app/``，``/opt/PanWatch/scripts`` 是手工同步的副本 ——
    取后者会让线上跑到旧脚本而且完全不报错（2026-12-03 条件探索踩过：
    worker 用旧版跑，续跑等于从 0 重来）。所以这里 app 优先。
    """
    app = Path(__file__).resolve().parents[4]
    if (app / "scripts").is_dir():
        return app
    return app.parent


def _data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or "/opt/PanWatch/data")


def _is_zombie(pid: int) -> bool:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    try:
        return raw.rsplit(")", 1)[1].split()[0] == "Z"
    except (IndexError, ValueError):
        return False


def _pid_alive(pid: Any) -> bool:
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    try:
        os.kill(value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return not _is_zombie(value)


# --------------------------------------------------------------------------- #
# 代码归一
# --------------------------------------------------------------------------- #
def normalize_symbol(raw: str) -> tuple[str, str]:
    """``600519`` / ``sh600519`` / ``600519.SH`` → ``("sh600519", "600519")``。

    北交所（bj / 4xxx / 8xxx / 920xxx）直接拒：股票池里没有它（用户 2026-11-12 口径）。
    """
    text = (raw or "").strip().lower()
    if not text:
        raise AnalogError("缺少股票代码")
    prefix = ""
    code = text
    if text[:2] in ("sh", "sz", "bj"):
        prefix, code = text[:2], text[2:]
    elif "." in text:
        code, _, suffix = text.partition(".")
        prefix = suffix[:2]
    code = code.strip()
    if not (len(code) == 6 and code.isdigit()):
        raise AnalogError(f"代码格式不对：{raw}")
    if not prefix:
        if code[0] == "6":
            prefix = "sh"
        elif code[0] in ("4", "8") or code.startswith("920"):
            prefix = "bj"
        else:
            prefix = "sz"
    if prefix == "bj" or code[0] in ("4", "8") or code.startswith("920"):
        raise AnalogError("北交所标的（bj / 4xx / 8xx / 920xxx）不在股票池内")
    return f"{prefix}{code}", code


# --------------------------------------------------------------------------- #
# 取目标股票的窗口
# --------------------------------------------------------------------------- #
def _resolve_asof(conn: Any, asof: Any) -> _dt.date:
    """把「数据截至」落到交易日上：给定日期 → 不晚于它的最近交易日；不给 → 最新交易日。

    用户 2026-12-16 第 3 条：「统计窗口」前加日期选择，默认当前日期，也可选别的日期。
    选到周末/节假日不能直接当窗口终点（那天没有 K 线），所以往下找最近交易日；
    比库里最新一天还晚就退回最新一天，不让它变成空窗口。
    """
    # 用模块级 ``latest_trade_date``（测试与其它函数都 patch 这个名字），不再就地 import，
    # 否则 monkeypatch 打不到、测试里的假连接会被真连库替换掉。
    newest = latest_trade_date()
    if newest is None:
        raise AnalogError("行情库里没有数据")
    if asof is None or str(asof).strip() == "":
        return newest
    try:
        wanted = _dt.date.fromisoformat(str(asof)[:10])
    except ValueError as exc:
        raise AnalogError(f"日期格式不对：{asof}") from exc
    if wanted >= newest:
        return newest
    with conn.cursor() as cur:
        cur.execute(
            "SELECT MAX(trade_date) AS d FROM stock_daily WHERE trade_date <= %s",
            (wanted,),
        )
        picked = cur.fetchone() or {}
    value = picked.get("d") if isinstance(picked, dict) else (picked[0] if picked else None)
    if value is None:
        raise AnalogError(f"{wanted.isoformat()} 之前行情库里没有日线")
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    return _dt.date.fromisoformat(str(value)[:10])


def load_target_series(symbol: str, asof: Any = None) -> tuple[Any, str, str | None]:
    """读这只票的日线，返回 ``(StockSeries, asof, name)``。

    日线必须走 **tuple 游标**（``repository._tuple_cursor``）：连接默认是 DictCursor，
    ``row[1:]`` 会退化成「按键切片」并抛 ``slice(1, None, None)``；而且单只票也要
    服务端游标，一次性把全表读进内存没有意义。
    """
    from ..fork_screen.repository import _tuple_cursor

    # 调用方可能传裸代码（``300854``）：库里的 ``symbol`` 一律带 sh/sz 前缀，
    # 不归一就查不到日线（股票推荐曾因此每一条都拿不到分，2026-12-06 修）。
    # ``normalize_symbol`` 对已带前缀的输入是幂等的，/analog 那条路径不受影响。
    symbol, _code = normalize_symbol(symbol)

    conn = fork_market._connect()
    try:
        asof = _resolve_asof(conn, asof)
        start = asof - _dt.timedelta(days=(WINDOW_MAX + _WARMUP_BARS) * 3)
        columns = extras_select(_EXTRA_COLUMNS)
        rows: list[Sequence[Any]] = []
        # 先把日线读干净（SSCursor 在没读完之前会占住连接），再查名称
        with _tuple_cursor(conn) as cursor:
            cursor.execute(
                bars_sql(_EXTRA_COLUMNS),
                {"symbols": (symbol,), "start": start, "asof": asof},
            )
            rows = [tuple(row[1:]) for row in cursor.fetchall() or []]
        if not rows:
            raise AnalogError(f"行情库里没有 {symbol} 的日线")
        series = build_series(symbol, rows, columns)
        if series is None or not series.bars:
            raise AnalogError(f"{symbol} 的日线全部无效（停牌或数据缺失）")
        name = None
        with conn.cursor() as cursor:
            cursor.execute("SELECT name FROM stock_info WHERE symbol = %s", (symbol,))
            picked = cursor.fetchone()
            if picked:
                name = picked.get("name")
        return series, series.bars[-1].trade_date.isoformat(), name
    except fork_market.ForkDbUnavailable:
        raise
    except AnalogError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一成 503
        raise fork_market.ForkDbUnavailable(f"读行情库失败：{exc}") from exc
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 排任务
# --------------------------------------------------------------------------- #
def start(symbol: str, window: int = WINDOW_DEFAULT, asof: Any = None) -> dict[str, Any]:
    """生成条件并排一次回放。返回 run 行（含 request，页面直接显示规则）。

    ``asof`` = 「数据截至」那天（可选，默认最新交易日）：选历史某天 = 用那天为末端的
    窗口生成条件，回放区间也跟着那天走（worker 里读的是 run 行里的 asof）。
    """
    full, code = normalize_symbol(symbol)
    window = int(window or WINDOW_DEFAULT)
    if not WINDOW_MIN <= window <= WINDOW_MAX:
        raise AnalogError(f"窗口需在 {WINDOW_MIN}–{WINDOW_MAX} 个交易日之间")

    # 单飞：云端 4C4G，两个全市场面板就是 OOM（2026-12-03 已经踩过一次）
    busy = _alive_runs()
    if busy:
        raise AnalogBusy(
            f"已经有一次对照在跑（{busy[0]['code']} #{busy[0]['id']}），同时只跑一个"
        )

    series, asof_text, name = load_target_series(full, asof)
    try:
        generated = features.build_request(series, window)
    except AnalogFeatureError as exc:
        raise AnalogError(str(exc)) from exc

    run_id = store.create(
        symbol=full,
        code=code,
        name=name,
        window=generated.window,
        asof=asof_text,
        request=generated.request,
    )
    row = store.get(run_id)
    if row is None:
        raise AnalogError("任务创建失败")
    try:
        pid = _spawn(run_id)
    except Exception as exc:  # noqa: BLE001 - 起不来要说清楚，不要假装排上了
        store.finish(run_id, status=store.STATUS_FAILED, message=f"启动失败：{exc}")
        raise AnalogError(f"启动失败：{exc}") from exc
    store.mark_running(run_id, pid=pid, trade_days=generated.window)
    updated = store.get(run_id) or row
    updated["values"] = generated.values
    updated["skipped"] = generated.skipped
    updated["tier"] = generated.tier
    return updated


def _alive_runs() -> list[dict[str, Any]]:
    """还在跑的对照（按 pid 判活，僵尸算已结束）。

    ``queued`` 也算占用：它的进程可能正在起。宁可让用户等两秒，
    也不要起第二个全市场面板（4C4G，两个面板就是 OOM）。
    """
    alive: list[dict[str, Any]] = []
    for status in (store.STATUS_QUEUED, store.STATUS_RUNNING):
        for row in store.rows_with_status(status):
            if status == store.STATUS_QUEUED or _pid_alive(row.get("pid")):
                alive.append(row)
    return alive



def _log_path(run_id: int) -> Path:
    folder = _data_dir() / "analog_logs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{int(run_id)}.log"


def _spawn(run_id: int) -> int:
    script = _repo_root() / "scripts" / "analog_worker.py"
    if not script.exists():
        raise FileNotFoundError(f"回放脚本不存在：{script}")
    log = _log_path(run_id).open("ab")
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    proc = subprocess.Popen(  # noqa: S603 - 固定脚本 + 整数参数，没有用户输入拼进命令行
        [
            sys.executable,
            str(script),
            "--run-id", str(int(run_id)),
            "--years", str(LOOKBACK_YEARS),
            "--max-days", str(MAX_EVAL_DAYS),
        ],
        cwd=str(_repo_root()),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    log.close()
    return proc.pid


# --------------------------------------------------------------------------- #
# 状态 / 停止 / 保存
# --------------------------------------------------------------------------- #
def status(run_id: int | None = None, *, symbol: str | None = None) -> dict[str, Any]:
    """取一次对照的状态。``run_id`` 优先，其次按代码取最新一条。"""
    row = store.get(run_id) if run_id else None
    if row is None and symbol:
        full, _ = normalize_symbol(symbol)
        row = store.latest_for(full)
    if row is None:
        return {"run": None}
    if row["status"] in (store.STATUS_QUEUED, store.STATUS_RUNNING):
        _settle(row)
        row = store.get(int(row["id"])) or row
    return {"run": _public(row)}


def _settle(row: dict[str, Any]) -> None:
    """标着 running 但进程已不在：按「有没有结果」判 done / failed。"""
    if row["status"] == store.STATUS_RUNNING and not _pid_alive(row.get("pid")):
        if row.get("result"):
            store.finish(int(row["id"]), status=store.STATUS_DONE, message="算完了",
                         result=row["result"])
        else:
            # 用户按过停止 → 是「已停止」，不是「失败」
            status = store.STATUS_STOPPED if row.get("stop_requested") else store.STATUS_FAILED
            store.finish(
                int(row["id"]), status=status,
                message="已停止" if status == store.STATUS_STOPPED else "回放中断（看日志）",
            )


def _public(row: dict[str, Any]) -> dict[str, Any]:
    """对外形状：去掉 pid / stop_requested 这类内部字段，保留规则与结果。"""
    result = row.get("result") or {}
    return {
        "id": row["id"],
        "symbol": row["symbol"],
        "code": row["code"],
        "name": row.get("name"),
        "window": row.get("window"),
        "asof": row.get("asof"),
        "status": row.get("status"),
        "message": row.get("message"),
        "request": row.get("request"),
        "saved_name": row.get("saved_name"),
        "trade_days": row.get("trade_days"),
        "eval_days": row.get("eval_days"),
        "start_date": row.get("start_date"),
        "end_date": row.get("end_date"),
        "created_at": row.get("created_at"),
        "finished_at": row.get("finished_at"),
        "score": row.get("score"),
        "win_rate": row.get("win_rate"),
        "avg_win": row.get("avg_win"),
        "avg_loss": row.get("avg_loss"),
        "expectancy": row.get("expectancy"),
        "signals": row.get("signals"),
        "result": result or None,
    }


def stop(run_id: int) -> dict[str, Any]:
    row = store.get(int(run_id))
    if row is None:
        raise AnalogError("这次对照不存在")
    if row["status"] not in (store.STATUS_QUEUED, store.STATUS_RUNNING):
        return {"run": _public(row)}
    store.request_stop(int(run_id))
    # 排队中还没起进程的，直接收尾；已在跑的由 worker 自己看到标记后退出
    if row["status"] == store.STATUS_QUEUED or not _pid_alive(row.get("pid")):
        store.finish(int(run_id), status=store.STATUS_STOPPED, message="已停止")
    return {"run": _public(store.get(int(run_id)) or row)}


def save(run_id: int) -> dict[str, Any]:
    """把这次对照生成的条件存成正式条件，名字 = 代码_交易日（用户口径）。"""
    row = store.get(int(run_id))
    if row is None:
        raise AnalogError("这次对照不存在")
    if not row.get("request"):
        raise AnalogError("这次对照还没有生成条件")
    if row["status"] != store.STATUS_DONE:
        raise AnalogError("回放还没跑完，跑完再保存")
    code = str(row["code"])
    day = str(row.get("asof") or "")[:10].replace("-", "") or time.strftime("%Y%m%d")
    name = f"{code}_{day}"
    try:
        record = preset_api.save(
            name,
            row["request"],
            overwrite=False,
            note=f"历史曲线对照：{code} {row.get('asof') or ''} 最近 {row.get('window')} 个交易日",
            score=row.get("score"),
            source=preset_api.preset_store.SOURCE_ANALOG,
        )
    except preset_api.PresetNameInvalid as exc:
        raise AnalogError(str(exc)) from exc
    except preset_api.PresetExists as exc:
        raise AnalogError(f"已存在同名条件「{name}」（同名不会覆盖，先删掉旧的）") from exc
    store.mark_saved(int(run_id), name)
    return {"name": name, "item": record}


def window_start(asof: str | None, window: int) -> str | None:
    """窗口第一天 = ``asof`` 往前 ``window-1`` 个交易日。

    页面上要写成「2026-11-21 ~ 2026-12-04（30 个交易日）」—— 只说「最近 30 个
    交易日」看不出起点，隔几天回看就对不上是哪一段了。
    """
    if not asof:
        return None
    try:
        day = _dt.date.fromisoformat(str(asof)[:10])
    except ValueError:
        return None
    try:
        conn = fork_market._connect()
    except Exception:  # noqa: BLE001 - 拿不到日历就只是少显示一行，不影响主体
        return None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT trade_date FROM stock_daily WHERE trade_date <= %s "
                "ORDER BY trade_date DESC LIMIT %s",
                (day, int(window)),
            )
            rows = cur.fetchall() or []
    except Exception:  # noqa: BLE001
        return None
    finally:
        conn.close()
    if len(rows) < int(window):
        return None
    last = rows[-1]
    value = last[0] if isinstance(last, (list, tuple)) else list(last.values())[0]
    return str(value)[:10]


def list_runs(symbol: str, limit: int = 60) -> dict[str, Any]:
    """这只票跑过的所有对照（新→旧）。左栏「已分析日期」列表用。

    只回列表要用的字段（日期 / 窗口 / 分数 / 胜率 / 样本 / 状态），不下发整份
    规则和结果 —— 一页几十条，带正文会白传几百 KB。
    """
    full, _market = normalize_symbol(symbol)
    rows = store.list_for(full, limit=limit)
    items = []
    for row in rows:
        items.append(
            {
                "id": row["id"],
                "name": row.get("name"),
                "asof": row.get("asof"),
                "window": row.get("window"),
                "window_start": window_start(row.get("asof"), int(row.get("window") or 0)),
                "status": row.get("status"),
                "score": row.get("score"),
                "win_rate": row.get("win_rate"),
                "signals": row.get("signals"),
                "saved_name": row.get("saved_name"),
                "created_at": row.get("created_at"),
            }
        )
    return {"symbol": full, "items": items}
