#!/usr/bin/env python3
"""常驻评分服务：一份全量内存面板 + 多进程共享 + 一个计算入口。

设计（2026-12-14 用户定的四条）
--------------------------------
1. **数据只载一次、按全量读**：启动时把四市场（sh/sz/cyb/kcb，含 ST）的全部
   历史日线读进内存（约 18.3M 根 K 线，实测 1.8GB / 143s）。评分请求里的
   ``start`` / ``end`` 只是在内存里**筛评估日**，不再重新读库 —— 请求参数再花样
   也不会多占一份内存；结果与「按区间载入」逐位一致（区间外的历史只做回看，
   不参与统计）。
2. **多进程 + 共享内存**：父进程载完面板后 fork N 个 worker（默认 2），worker
   只读面板 —— 靠 fork 的写时复制共享同一份物理页，不是各读一份。worker 之间
   没有锁：每个 worker 自己顺序处理请求（单线程），内核负责把连接分给空闲的那
   个（都忙就排队）。对外只有一个监听 socket，由父进程创建、子进程继承，不会
   出现「多个进程抢同一个端口」的问题。
3. **缓存重载按时刻触发，不在算分中途打断**：每天 ``SCORE_RELOAD_TIMES``
   （默认 ``06:05,18:05``，对应 6 点与 18 点的日终数据落库）到点记一个「待重载」；
   等所有 worker 都空闲（当前分析任务结束）才停 worker → 重读数据 → 重新 fork，
   然后继续接单。也可以外部触发：``POST /reload-request`` 或
   ``touch data/.score_reload_request``（诊断、手工补数据后用）。
4. **不重复启动**：端口绑定失败即退出（systemd Restart=always 会在端口空出后再起）。

接口（127.0.0.1:8011）
----------------------
* ``GET  /health`` → ``{ok, day, workers, panels, loaded_at}``
* ``POST /score``  ``{"requests": {name: ScreenRequest}, "start": "2021-01-04",
  "end": null, "every": 1}`` → ``{"results": {name: result}, ...}``
* ``POST /reload-request`` → 记一个待重载（父进程在空闲时执行）
* ``POST /refresh`` → 同 ``/reload-request``（旧名兼容）

用法::

    python3 scripts/score_service.py --host 127.0.0.1 --port 8011 --workers 2
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import json
import os
import signal
import socket
import socketserver
import sys
import time
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
# 脚本可能在 /opt/PanWatch/scripts（发布只铺 app/，这个目录是手动同步的），
# 而 src 包在 /opt/PanWatch/app —— 两个都塞进 sys.path，哪种位置都能跑。
for _cand in (ROOT, ROOT / "app"):
    if (_cand / "src").is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

DATA_DIR = Path(os.environ.get("DATA_DIR") or "/opt/PanWatch/data")
RELOAD_FLAG = DATA_DIR / ".score_reload_request"
RELOAD_TIMES = [x.strip() for x in (os.environ.get("SCORE_RELOAD_TIMES") or "06:05,18:05").split(",") if x.strip()]
#: 统一起点（用户 2026-12-16：analysis_floor）—— 只从 fork_screen.floor 取一次，
#: 不在脚本里另写一份日期，否则改一次要全仓 grep。
from src.modules.market.fork_screen.floor import ANALYSIS_FLOOR_ISO as DEFAULT_START  # noqa: E402
ALL_MARKETS = ("sh", "sz", "cyb", "kcb")

#: 内存里的全量面板（父进程载入，fork 后所有 worker 共享）
PANEL: dict[str, Any] | None = None
#: 视图缓存：(markets, include_st) → Dataset 视图（只引用同一批 StockData，不复制数组）
VIEWS: dict[tuple, Any] = {}
#: worker 忙闲标记（mp.Array），父子共享
BUSY: Any = None
WORKER_INDEX = 0


def _log(msg: str) -> None:
    print(f"[score-service] {msg}", flush=True)


# --------------------------------------------------------------------------- 载入


def _load_panel() -> dict[str, Any]:
    """全量载入：四市场含 ST，日历从库里最早一天到最新一天。"""
    from src.modules.market.api import fork_market
    from src.modules.market.fork_infer.data import load_calendar, load_dataset, load_universe
    from src.modules.market.fork_screen import scoring

    began = time.time()
    conn = fork_market._connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT MAX(trade_date) AS d FROM stock_daily")
        row = cur.fetchone()
        latest = str(row["d"] if isinstance(row, dict) else row[0])[:10]
        cur2 = conn.cursor()
        cur2.execute("SELECT MIN(trade_date) AS d FROM stock_daily")
        row2 = cur2.fetchone()
        earliest = str(row2["d"] if isinstance(row2, dict) else row2[0])[:10]
        universe = load_universe(conn, list(ALL_MARKETS), True)
        calendar = load_calendar(conn, dt.date.fromisoformat(earliest), dt.date.fromisoformat(latest))
        dataset = load_dataset(conn, universe, calendar) if universe and calendar else None
    finally:
        conn.close()
    if dataset is None:
        raise RuntimeError("面板为空（无数据）")
    usable = scoring.usable_days(dataset)
    _log(
        f"全量面板就绪：{len(universe)} 只 × {len(calendar)} 天（{earliest}~{latest}），"
        f"评估日 {len(usable)}，载入 {time.time() - began:.0f}s"
    )
    return {"dataset": dataset, "usable": usable, "loaded_at": time.time(),
            "first": earliest, "last": latest}


def _view(markets: list[str], include_st: bool) -> Any:
    """按 (markets, include_st) 给出面板的子集视图 —— **不复制任何数组**，只挑引用。"""
    global PANEL, VIEWS
    key = (tuple(sorted(markets)), bool(include_st))
    if key in VIEWS:
        return VIEWS[key]
    assert PANEL is not None
    base = PANEL["dataset"]
    from src.modules.market.fork_infer.data import Dataset

    want = set(markets)
    stocks = {}
    for sym, sd in base.stocks.items():
        if not include_st and sd.is_st:
            continue
        board = getattr(sd, "board", "") or ""
        if board and board not in want:
            continue
        stocks[sym] = sd
    ds = Dataset(calendar=base.calendar, cal_index=base.cal_index, stocks=stocks,
                 version=dict(getattr(base, "version", {}) or {}))
    VIEWS[key] = ds
    return ds


# --------------------------------------------------------------------------- 计算


def _days_in_range(usable: list[int], calendar: list[dt.date], start: dt.date, end: dt.date) -> list[int]:
    """可用评估日里落在 [start, end] 的那些（评估日是日历下标，日历升序 → 二分即可）。"""
    lo = bisect.bisect_left(calendar, start)
    hi = bisect.bisect_right(calendar, end)
    return [d for d in usable if lo <= d < hi]


def score_requests(payload: dict[str, Any]) -> dict[str, Any]:
    """入参：``{"requests": {name: ScreenRequest-dict}, "start": "2021-01-04",
    "end": null, "every": 1}``；返回 ``{"results": {name: result}}``。"""
    from src.modules.market.fork_screen import scoring
    from src.modules.market.fork_screen.models import ScreenRequest

    if PANEL is None:
        raise RuntimeError("面板尚未载入")
    raw_reqs = payload.get("requests") or {}
    if not isinstance(raw_reqs, dict) or not raw_reqs:
        raise ValueError("requests 必须是非空对象 {name: request}")
    reqs = {name: ScreenRequest.model_validate(body) for name, body in raw_reqs.items()}

    calendar = PANEL["dataset"].calendar
    start = dt.date.fromisoformat(payload.get("start") or DEFAULT_START)
    end_s = payload.get("end")
    end = dt.date.fromisoformat(end_s) if end_s else calendar[-1]
    every = max(1, int(payload.get("every") or 1))
    max_days = payload.get("max_days")
    if max_days:
        # 抽样语义与调用方（大涨流水线）一致：可用评估日超过上限就等间隔抽
        import math

        in_range = _days_in_range(PANEL["usable"], calendar, start, end)
        every = max(every, math.ceil(len(in_range) / max(1, int(max_days))))

    days = _days_in_range(PANEL["usable"], calendar, start, end)[::every]
    if not days:
        raise ValueError(f"区间内没有可用评估日（{start}~{end}）")

    groups: dict[tuple[tuple[str, ...], bool], list[str]] = {}
    for name, req in reqs.items():
        groups.setdefault((tuple(sorted(req.markets)), bool(req.include_st)), []).append(name)

    out: dict[str, Any] = {}
    for (mk, st), names in groups.items():
        ds = _view(list(mk), st)
        results = scoring.score_batch([reqs[n] for n in names], ds, days)
        for name, res in zip(names, results):
            out[name] = res
    return {"results": out, "days": len(days), "start": start.isoformat(),
            "end": end.isoformat(),
            "markets": sorted({m for req in reqs.values() for m in req.markets})}


# --------------------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
        sys.stderr.write(f"[score-service] {fmt % args}\n")

    def _json(self, code: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.split("?")[0] == "/health":
            self._json(200, {
                "ok": True,
                "day": PANEL["last"] if PANEL else None,
                "first": PANEL["first"] if PANEL else None,
                "usable_days": len(PANEL["usable"]) if PANEL else 0,
                "workers": len(BUSY) if BUSY is not None else 0,
                "worker_index": WORKER_INDEX,
                "panels": 1 if PANEL else 0,
                "loaded_at": PANEL["loaded_at"] if PANEL else None,
            })
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except ValueError as exc:
            self._json(400, {"ok": False, "error": f"bad json: {exc}"})
            return
        if path == "/score":
            if BUSY is not None and WORKER_INDEX < len(BUSY):
                BUSY[WORKER_INDEX] = 1
            try:
                self._json(200, {"ok": True, **score_requests(payload)})
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc(limit=3)
                self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            finally:
                if BUSY is not None and WORKER_INDEX < len(BUSY):
                    BUSY[WORKER_INDEX] = 0
            return
        if path in ("/reload-request", "/refresh"):
            try:
                RELOAD_FLAG.parent.mkdir(parents=True, exist_ok=True)
                RELOAD_FLAG.write_text(str(time.time()), encoding="utf-8")
            except OSError as exc:
                self._json(500, {"ok": False, "error": str(exc)})
                return
            self._json(200, {"ok": True, "queued": True,
                             "message": "已记下重载请求：等当前计算结束（所有 worker 空闲）后执行"})
            return
        self._json(404, {"ok": False, "error": "not found"})


class InheritServer(socketserver.TCPServer):
    """继承父进程已经 bind+listen 的 socket，自己不再 bind（多 worker 共享一个入口）。"""

    allow_reuse_address = True

    def server_bind(self) -> None:  # noqa: D401 - 不重新绑定
        pass

    def server_activate(self) -> None:
        pass


def _worker(listen_sock: socket.socket, index: int) -> None:
    global WORKER_INDEX
    WORKER_INDEX = index
    addr = listen_sock.getsockname()
    srv = InheritServer((addr[0], addr[1]), Handler)
    srv.socket.close()
    srv.socket = listen_sock
    srv.server_address = addr
    srv.serve_forever()


# --------------------------------------------------------------------------- 父进程


def _due_times(now: dt.datetime, done: set[str]) -> list[str]:
    due = []
    hhmm = now.strftime("%H:%M")
    for slot in RELOAD_TIMES:
        key = f"{now.date().isoformat()} {slot}"
        if hhmm == slot and key not in done:
            due.append(key)
    return due


def main() -> int:
    global PANEL, VIEWS, BUSY
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8011)
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args()

    import multiprocessing as mp

    # 1) 先绑定端口：起不来就退出（单实例，systemd 会隔 10s 重试）
    listen_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listen_sock.bind((args.host, args.port))
    except OSError as exc:
        _log(f"端口 {args.host}:{args.port} 绑定失败（已有实例在跑？）：{exc}")
        return 1
    listen_sock.listen(128)

    # 2) 全量面板
    PANEL = _load_panel()
    BUSY = mp.Array("i", max(1, args.workers))
    children: list[int] = []

    def spawn_one(index: int) -> int:
        pid = os.fork()
        if pid == 0:  # worker
            try:
                signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
                _worker(listen_sock, index)
            except SystemExit:
                pass
            except Exception:  # noqa: BLE001
                traceback.print_exc(limit=2)
            finally:
                os._exit(0)
        children.append(pid)
        return pid

    def stop_all() -> None:
        for pid in list(children):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        deadline = time.time() + 15
        while children and time.time() < deadline:
            for pid in list(children):
                try:
                    done, _ = os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    done = pid
                if done:
                    children.remove(pid)
                    BUSY[children.index(pid) if pid in children else 0] = 0
            time.sleep(0.1)
        for pid in list(children):
            try:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
            except Exception:  # noqa: BLE001
                pass
            children.remove(pid)
        for i in range(len(BUSY)):
            BUSY[i] = 0

    for i in range(max(1, args.workers)):
        spawn_one(i)
    _log(f"listening on {args.host}:{args.port} workers={len(children)} "
         f"reload_times={','.join(RELOAD_TIMES)}")

    done_slots: set[str] = set()
    pending = False
    while True:
        time.sleep(1.0)
        # 回收死掉的 worker（未处于重载时补一个，崩溃自愈）
        for pid in list(children):
            try:
                gone, _ = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                gone = pid
            if gone:
                idx = children.index(pid)
                children.remove(pid)
                _log(f"worker {pid} 已退出，补起（index={idx}）")
                if not pending:
                    spawn_one(idx)

        now = dt.datetime.now()
        for key in _due_times(now, done_slots):
            done_slots.add(key)
            pending = True
            _log(f"到达重载时刻 {key}，等当前计算结束")
        if RELOAD_FLAG.exists():
            try:
                RELOAD_FLAG.unlink()
            except OSError:
                pass
            pending = True
            _log("收到外部重载请求，等当前计算结束")

        if pending and all(int(x) == 0 for x in BUSY):
            pending = False
            _log("所有 worker 空闲，开始重载面板")
            stop_all()
            VIEWS.clear()
            PANEL = None
            try:
                PANEL = _load_panel()
                _log("面板重载完成")
            except Exception:  # noqa: BLE001
                traceback.print_exc(limit=2)
                _log("面板重载失败，5 分钟后重试")
                pending = True
                time.sleep(300)
            for i in range(max(1, args.workers)):
                spawn_one(i)
            _log(f"worker 已重启：{len(children)} 个")


if __name__ == "__main__":
    sys.exit(main())
