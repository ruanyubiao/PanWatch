"""评分服务客户端（条件列表打分 / 大涨评分 共用的一个入口）。

服务地址默认 ``http://127.0.0.1:8011``（可用环境变量 ``SCORE_SERVICE_URL`` 覆盖）。
只做三件事：健康检查、提交一批条件、请求重载面板。不在这里做任何计算或改写口径
—— 口径只在 ``scoring.py`` / ``score_service.py`` 一处。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

DEFAULT_URL = "http://127.0.0.1:8011"
DEFAULT_TIMEOUT = float(os.environ.get("SCORE_SERVICE_TIMEOUT") or 3600)


def base_url() -> str:
    return (os.environ.get("SCORE_SERVICE_URL") or DEFAULT_URL).rstrip("/")


def _post(path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(
        base_url() + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 固定本机地址
        return json.loads(resp.read().decode("utf-8") or "{}")


def health(timeout: float = 3.0) -> dict[str, Any] | None:
    """服务活着就返回 /health 的 JSON，否则 None（调用方据此决定是否退回本地算）。"""
    try:
        with urllib.request.urlopen(base_url() + "/health", timeout=timeout) as resp:  # noqa: S310
            return json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:  # noqa: BLE001 - 探活失败一律当不可用
        return None


def score(requests: dict[str, Any], *, start: str | None = None, end: str | None = None,
          every: int = 1, max_days: int | None = None, timeout: float | None = None) -> dict[str, Any]:
    """提交一批条件（name → ScreenRequest dict），返回服务端响应。

    服务返回非 200 或 ``ok=false`` 时抛 ``RuntimeError``，调用方自己决定退回本地。
    """
    payload: dict[str, Any] = {"requests": requests, "every": max(1, int(every))}
    if start:
        payload["start"] = start
    if end:
        payload["end"] = end
    if max_days:
        payload["max_days"] = int(max_days)
    try:
        out = _post("/score", payload, timeout or DEFAULT_TIMEOUT)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"评分服务 {exc.code}: {body}") from exc
    if not out.get("ok"):
        raise RuntimeError(f"评分服务返回失败: {out.get('error')}")
    return out


def reload_request(timeout: float = 5.0) -> dict[str, Any]:
    """请服务在「当前计算结束」后重载面板（不是立刻打断正在算的请求）。"""
    return _post("/reload-request", {}, timeout)
