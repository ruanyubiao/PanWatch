#!/usr/bin/env python
"""按当前 ``fork_screen.tiers`` 重算 ``rally_event.tier``（2026-12-07 分档改版）。

``tier`` 列是**冗余**的：它完全由 ``cap_yi``（起涨日市值，亿元）决定。改分档口径时
不必重扫全库（重扫要 10 分钟且会重算起涨点），只要把这一列按新口径刷一遍。

幂等：只更新 tier 与计算结果不同的行，重复跑不会产生写入。

    /opt/PanWatch/venv/bin/python app/scripts/rally_retier.py           # 看统计
    /opt/PanWatch/venv/bin/python app/scripts/rally_retier.py --write   # 写库
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from pathlib import Path

APP = "/opt/PanWatch/app"
ROOT = Path(APP) if os.path.isdir(APP) else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_ENV = "/opt/stock/.env"
if os.path.exists(_ENV):
    for _l in open(_ENV, encoding="utf-8"):
        _l = _l.strip()
        if _l and not _l.startswith("#") and "=" in _l:
            _k, _v = _l.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

import pymysql  # noqa: E402

from src.modules.market.fork_screen.tiers import tier_of  # noqa: E402


def _conn():
    e = {}
    for line in open("/opt/stock/.env", encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            e[k.strip()] = v.strip().strip('"').strip("'")
    return pymysql.connect(
        host=e["PRESET_DB_HOST"], port=int(e["PRESET_DB_PORT"]),
        user=e["PRESET_DB_USER"], password=e["PRESET_DB_PASSWORD"],
        database=e["PRESET_DB_NAME"], charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor, autocommit=True,
    )


def _cap_yuan(row: dict) -> float | None:
    """``cap_yi`` 是**亿元**（decimal(14,2)，实测 3080.79 = 3080 亿），转成「元」再交给
    ``tiers.tier_of`` —— 那个函数吃的是元（内部除 1e8）。单位错一次就会把全库判成小盘，
    而且不报错，所以这里不做任何「猜单位」的启发式。
    """
    cap = row.get("cap_yi")
    return None if cap is None else float(cap) * 1e8


def main() -> int:
    write = "--write" in sys.argv
    conn = _conn()
    with conn.cursor() as cur:
        cur.execute("SELECT id, cap_yi, tier FROM rally_event")
        rows = cur.fetchall()
        before = Counter((r["tier"] or "—") for r in rows)

        changes = []
        for r in rows:
            want = tier_of(_cap_yuan(r))
            if (r["tier"] or None) != want:
                changes.append((want, r["id"]))

        print(f"[rows] {len(rows)} 条；需要改档 {len(changes)} 条")
        print("[before] " + "、".join(f"{k} {v}" for k, v in sorted(before.items())))

        after = Counter()
        for r in rows:
            want = tier_of(_cap_yuan(r))
            after[want or "—"] += 1
        print("[after]  " + "、".join(f"{k} {v}" for k, v in sorted(after.items())))

        # 自检：四档里至少要有两档非空，否则几乎一定是单位/口径错了（全判成一档是典型症状）
        non_empty = sum(1 for k, v in after.items() if k != "—" and v > 0)
        if non_empty < 2:
            print(f"[ABORT] 只有 {non_empty} 档非空 —— 单位或口径错了，拒绝写库", file=sys.stderr)
            return 2

        if not write:
            print("[dry] 未写库（加 --write 才写）")
            return 0

        for want, rid in changes:
            cur.execute("UPDATE rally_event SET tier=%s WHERE id=%s", (want, rid))
        print(f"[write] 已更新 {len(changes)} 行")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
