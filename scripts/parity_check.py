"""SQLite vs MySQL 数据对账（迁移验收用）。

只读，不改任何数据。SQLite 侧走原生 sqlite3，MySQL 侧走 mysql CLI，
刻意绕开兼容层，保证比较的是两个真实存储。
"""
from __future__ import annotations

import subprocess
import sqlite3
import sys

DB = "/opt/PanWatch/data/stock.db"
DATE = sys.argv[1] if len(sys.argv) > 1 else "2026-12-11"

env: dict[str, str] = {}
for line in open("/opt/stock/.env", encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, _, v = line.partition("=")
        env[k.strip()] = v.strip().strip("\"'")


def mysql(sql: str) -> str:
    cmd = ["mysql", "-h", "127.0.0.1", "-P", env["STOCK_DB_PORT"],
           "-u", env["STOCK_DB_USER"], "-p" + env["STOCK_DB_PASSWORD"],
           env["STOCK_DB_NAME"], "-N", "-B", "-e", sql]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(out.stderr[:300])
    return out.stdout.strip()


lite = sqlite3.connect(DB)

CHECKS = [
    ("stock_daily 行数", "SELECT COUNT(*) FROM stock_daily WHERE trade_date='{d}'"),
    ("close_adj 非空", "SELECT COUNT(*) FROM stock_daily WHERE trade_date='{d}' AND close_adj IS NOT NULL"),
    ("ma5 非空", "SELECT COUNT(*) FROM stock_daily WHERE trade_date='{d}' AND ma5 IS NOT NULL"),
    ("ma250 非空", "SELECT COUNT(*) FROM stock_daily WHERE trade_date='{d}' AND ma250 IS NOT NULL"),
    ("tech_score 非空", "SELECT COUNT(*) FROM stock_daily WHERE trade_date='{d}' AND tech_score IS NOT NULL"),
    ("traded=1", "SELECT COUNT(*) FROM stock_daily WHERE trade_date='{d}' AND traded=1"),
    ("状态表行数", "SELECT COUNT(*) FROM stock_status_daily WHERE trade_date='{d}'"),
    ("指数行数", "SELECT COUNT(*) FROM index_daily WHERE trade_date='{d}'"),
    ("预测行数", "SELECT COUNT(*) FROM stock_predict_daily WHERE trade_date='{d}'"),
    ("否决行数", "SELECT COUNT(*) FROM stock_reject_daily WHERE trade_date='{d}'"),
    ("股票信息在市", "SELECT COUNT(*) FROM stock_info WHERE enable=1"),
    ("全库日线总数", "SELECT COUNT(*) FROM stock_daily"),
]

print(f"{'指标':<18}{'MySQL':>12}{'SQLite':>12}   一致")
bad = 0
for name, tpl in CHECKS:
    sql = tpl.format(d=DATE)
    m = mysql(sql)
    l = lite.execute(sql).fetchone()[0]
    ok = str(m) == str(l)
    if not ok:
        bad += 1
    print(f"{name:<18}{m:>12}{l:>12}   {'OK' if ok else 'DIFF'}")

# 数值抽样：茅台当日 OHLC + 复权
q = ("SELECT close, adj_factor, close_adj, ma5 FROM stock_daily "
     f"WHERE symbol='sh600519' AND trade_date='{DATE}'")
m_row = mysql(q).split("\t")
l_row = lite.execute(q).fetchone()
print("\n茅台当日 MySQL:", m_row)
print("茅台当日 SQLite:", tuple(str(round(v, 6)) if isinstance(v, float) else v for v in l_row))

print("\n不一致项:", bad)
