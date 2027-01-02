"""逐个检查项计时，定位 SQLite 上巡检变慢的那一项。

health_check 在 MySQL 上 40s 完成常规轮，迁到 SQLite 后 >170s 且 CPU 打满，
需要知道是哪一项（而不是猜）。这个脚本按 main() 的顺序逐项跑并打耗时。
"""
from __future__ import annotations

import importlib.util
import sys
import time

sys.path.insert(0, "/opt/stock")

spec = importlib.util.spec_from_file_location("hc", "/opt/stock/bin/health_check.py")
hc = importlib.util.module_from_spec(spec)
sys.modules["hc"] = hc
spec.loader.exec_module(hc)  # noqa: E402

REPORT = hc.Report()

# 与 main() 常规轮同序（跳过 triggers/演练）
ORDER = [
    "check_sync_log", "check_latest_day", "check_ma", "check_adj_events",
    "check_tech", "check_stock_info", "check_universe", "check_status_history",
    "check_industry_coverage", "check_index_fresh", "check_index_items",
    "check_index_gap", "check_index_member", "check_volume_unit", "check_delisted",
    "check_scheduler", "check_job_entry", "check_backup", "check_backup_drill",
    "check_trade_probe", "check_cert",
]

OUT = open("/tmp/hc_prof.txt", "w", encoding="utf-8")
OUT.write(f"{'检查项':<26}{'耗时':>10}  结论\n")
slow = []
for name in ORDER:
    fn = getattr(hc, name, None)
    if fn is None:
        continue
    t0 = time.perf_counter()
    try:
        fn(REPORT)
        note = ""
    except Exception as exc:  # noqa: BLE001
        note = f"EXC {type(exc).__name__}: {exc}"
    dt = time.perf_counter() - t0
    OUT.write(f"{name:<26}{dt:>9.2f}s  {note}\n"); OUT.flush()
    if dt > 2:
        slow.append((name, dt))

OUT.write("\n慢项（>2s）: " + (", ".join(f"{n} {d:.1f}s" for n, d in slow) or "无") + "\n"); OUT.close()
hc.db.close_all()
