#!/usr/bin/env python3
"""常驻评分服务：一份内存面板 + 一个计算入口（条件列表评分 / 大涨评分共用）。

为什么要有它
------------
条件列表的重打分、大涨事件评分、股票推荐里的逐只对照，各自起进程、各自把
全市场面板读进内存、各自按同一套口径算——同一份数据被重复载入 N 次，内存
白白多花几百 MB，口径也容易出现分叉。

这个服务把两件事收成一份：
  * **数据一份**：按「市场集合 + 起止日期」把面板读进内存并缓存（进程内）；
    同参数的下一次请求直接复用，不再重读。
  * **入口一个**：HTTP（127.0.0.1:8011）收 ScreenRequest 列表，返回每条条件的
    score / prob / samples / expectancy 等；内部串行（一次只算一批，避免多批
    同时把内存打满）。

数据每天自动更新
----------------
后台线程每 5 分钟查一次 ``stock_daily`` 的最新交易日；日期变了（即日终同步
已把当天数据写完）就丢弃缓存，下一次请求用新数据重新载入。不需要外部触发。

防重复启动
----------
* 单实例：绑定端口失败即退出（systemd ``Restart=always`` 只在端口空出来后
  才会再起）；
* 服务本身不启动子进程，无残留。

用法::

    python3 scripts/score_service.py --host 127.0.0.1 --port 8011

    curl -s http://127.0.0.1:8011/health
    curl -s -X POST http://127.0.0.1:8011/score -d '{"requests": {...}}'
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
# 脚本可能在 /opt/PanWatch/scripts（发布只铺 app/，这个目录是手动同步的），
# 而 src 包在 /opt/PanWatch/app —— 两个都塞进 sys.path，哪种位置都能跑。
for _cand in (ROOT, ROOT / "app"):
    if (_cand / "src").is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

#: 面板缓存：key = (markets tuple, include_st, start iso, end iso)
_CACHE: dict[tuple, dict[str, Any]] = {}
_LOCK = threading.Lock()        # 保护 _CACHE 与串行化计算
_DATA_VERSION: dict[str, Any] = {"day": None}
REFRESH_SEC = 300               # 5 分钟查一次最新交易日


def _latest_day(conn: Any) -> str | None:
    cur = conn.cursor()
    cur.execute("SELECT MAX(trade_date) AS d FROM stock_daily")
    row = cur.fetchone()
    return str(row["d"] if isinstance(row, dict) else row[0]) if row else None


def _load_panel(markets: list[str], start: dt.date, end: dt.date) -> dict[str, Any]:
    from src.modules.market.api import fork_market
    from src.modules.market.fork_infer.data import load_calendar, load_dataset, load_universe
    from src.modules.market.fork_screen import scoring

    conn = fork_market._connect()
    try:
        universe = load_universe(conn, markets, True)
        calendar = load_calendar(conn, start, end)
        dataset = load_dataset(conn, universe, calendar) if universe and calendar else None
    finally:
        conn.close()
    if dataset is None:
        raise RuntimeError("面板为空（无数据）")
    usable = scoring.usable_days(dataset)
    return {"dataset": dataset, "usable": usable, "loaded_at": time.time()}


def _get_panel(markets: list[str], start: dt.date, end: dt.date) -> dict[str, Any]:
    key = (tuple(sorted(markets)), start.isoformat(), end.isoformat())
    panel = _CACHE.get(key)
    if panel is not None:
        return panel
    panel = _load_panel(markets, start, end)
    _CACHE[key] = panel
    return panel


def score_requests(payload: dict[str, Any]) -> dict[str, Any]:
    """入参：``{"requests": {name: ScreenRequest-dict}, "start": "2021-01-04",
    "end": null, "every": 1}``；返回 ``{"results": {name: result}}``。"""
    from src.modules.market.api import fork_market
    from src.modules.market.fork_screen import scoring
    from src.modules.market.fork_screen.models import ScreenRequest

    raw_reqs = payload.get("requests") or {}
    if not isinstance(raw_reqs, dict) or not raw_reqs:
        raise ValueError("requests 必须是非空对象 {name: request}")
    reqs = {name: ScreenRequest.model_validate(body) for name, body in raw_reqs.items()}
    markets = sorted({m for req in reqs.values() for m in req.markets})

    conn = fork_market._connect()
    try:
        end = dt.date.fromisoformat(payload["end"]) if payload.get("end") else None
        if end is None:
            day = _latest_day(conn)
            if not day:
                raise RuntimeError("stock_daily 没有数据")
            end = dt.date.fromisoformat(day[:10])
    finally:
        conn.close()
    start = dt.date.fromisoformat(payload.get("start") or "2021-01-04")
    every = max(1, int(payload.get("every") or 1))

    with _LOCK:
        # score_batch 要求同一批共用同一组 markets/include_st，所以按口径分组
        groups: dict[tuple[tuple[str, ...], bool], list[str]] = {}
        for name, req in reqs.items():
            groups.setdefault((tuple(sorted(req.markets)), bool(req.include_st)), []).append(name)
        out: dict[str, Any] = {}
        days_used = 0
        for (mk, _st), names in groups.items():
            panel = _get_panel(list(mk), start, end)
            days = panel["usable"][::every]
            days_used = max(days_used, len(days))
            results = scoring.score_batch([reqs[n] for n in names], panel["dataset"], days)
            for name, res in zip(names, results):
                out[name] = res
    return {"results": out, "days": days_used, "start": start.isoformat(),
            "end": end.isoformat(), "markets": markets}


def _refresh_loop() -> None:
    while True:
        try:
            from src.modules.market.api import fork_market
            conn = fork_market._connect()
            try:
                day = _latest_day(conn)
            finally:
                conn.close()
            prev = _DATA_VERSION.get("day")
            if prev and day and day != prev:
                with _LOCK:
                    _CACHE.clear()
                print(f"[score-service] 数据更新 {prev} -> {day}，面板缓存已清空", flush=True)
            if day:
                _DATA_VERSION["day"] = day
        except Exception:  # noqa: BLE001 - 刷新失败不影响现有服务
            traceback.print_exc(limit=1)
        time.sleep(REFRESH_SEC)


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
            self._json(200, {"ok": True, "day": _DATA_VERSION.get("day"),
                             "panels": [list(k) for k in list(_CACHE.keys())]})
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
            try:
                self._json(200, {"ok": True, **score_requests(payload)})
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc(limit=3)
                self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/refresh":
            with _LOCK:
                _CACHE.clear()
            self._json(200, {"ok": True, "cleared": True})
            return
        self._json(404, {"ok": False, "error": "not found"})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8011)
    args = ap.parse_args()

    # 先把数据版本记下来（不给 /health 空值），缓存按需惰性载入
    try:
        from src.modules.market.api import fork_market
        conn = fork_market._connect()
        try:
            _DATA_VERSION["day"] = _latest_day(conn)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        traceback.print_exc(limit=1)

    threading.Thread(target=_refresh_loop, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[score-service] listening on {args.host}:{args.port} day={_DATA_VERSION.get('day')}",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
