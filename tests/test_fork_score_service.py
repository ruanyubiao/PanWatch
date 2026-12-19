"""评分服务（scripts/score_service.py）与客户端（fork_screen.score_client）的口径测试。

不连数据库、不起服务：只钉纯函数与 HTTP 调用形状。
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_service_module():
    spec = importlib.util.spec_from_file_location("score_service_mod", ROOT / "scripts" / "score_service.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_due_times_hits_only_matching_slot():
    svc = _load_service_module()
    svc.RELOAD_TIMES[:] = ["06:05", "18:05"]
    now = dt.datetime(2026, 12, 15, 18, 5, 30)
    due = svc._due_times(now, set())
    assert due == ["2026-12-15 18:05"]
    # 同一分钟已经触发过就不再触发（避免同分钟重复重载）
    assert svc._due_times(now, set(due)) == []
    # 不是重载时刻
    assert svc._due_times(dt.datetime(2026, 12, 15, 18, 6), set()) == []


def test_days_in_range_filters_by_calendar_bounds():
    svc = _load_service_module()
    cal = [dt.date(2026, 12, d) for d in range(1, 11)]
    usable = [0, 1, 2, 3, 4, 5, 6, 7]
    days = svc._days_in_range(usable, cal, dt.date(2026, 12, 3), dt.date(2026, 12, 8))
    # 日历下标 2..7 → 12-03..12-08
    assert days == [2, 3, 4, 5, 6, 7]


def test_service_has_no_polling_refresh_loop():
    """用户 2026-12-14：不要「每 5 分钟查一次最新交易日」那种轮询，改成到点重载。"""
    text = (ROOT / "scripts" / "score_service.py").read_text(encoding="utf-8")
    assert "REFRESH_SEC" not in text
    assert "ThreadingHTTPServer" not in text
    assert "os.fork()" in text
    assert "SCORE_RELOAD_TIMES" in text


def test_client_posts_expected_payload(monkeypatch):
    from src.modules.market.fork_screen import score_client

    captured = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"ok": True, "results": {"x": {"score": 1.0}}}).encode()

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode())
        return _Resp()

    monkeypatch.setattr(score_client.urllib.request, "urlopen", fake_urlopen)
    out = score_client.score({"x": {"markets": ["sh"]}}, start="2021-01-04",
                             max_days=400, every=1)
    assert out["results"]["x"]["score"] == 1.0
    assert captured["url"].endswith("/score")
    assert captured["body"]["start"] == "2021-01-04"
    assert captured["body"]["max_days"] == 400


def test_client_raises_when_service_reports_failure(monkeypatch):
    from src.modules.market.fork_screen import score_client

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"ok": False, "error": "boom"}).encode()

    monkeypatch.setattr(score_client.urllib.request, "urlopen", lambda req, timeout=None: _Resp())
    with pytest.raises(RuntimeError):
        score_client.score({"x": {}})


def test_client_health_returns_none_when_down(monkeypatch):
    from src.modules.market.fork_screen import score_client

    def boom(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(score_client.urllib.request, "urlopen", boom)
    assert score_client.health() is None
