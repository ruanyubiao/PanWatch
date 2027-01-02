#!/usr/bin/env python3
"""把三个 fork 分析产物库合并进 screen.db，再改名成 fork.db。

合并对象（``<DATA_DIR>`` 下）
-----------------------------
    dsa_reports.db      深度分析2 的报告 ＋ 队列       表 dsa_reports
    market_reviews.db   大盘复盘                       表 market_reviews
    analog_runs.db      历史曲线对照                   表 analog_run
    screen.db           条件 / 搜索 / 大涨 / 推荐       6 张表（合并目标）

目标名定为 ``fork.db``：合完之后它装的不再只是「screen 的条件」，而是 fork 全部业务
产物（条件 ＋ 三类分析），叫 screen 已经名不副实。

为什么不自动改代码和 .env
-------------------------
改名后有三处必须同步（``sqlite_compat`` 的默认路径、三个 ``store._db_path()``、
``/opt/stock/.env`` 的 ``PRESET_DB_SQLITE``）。脚本只做数据搬运 ＋ 改名，代码改动
跟发布一起做——这样「数据已换、代码没换」的窗口里，服务是停着的，不会出现
「连到新建的空 fork.db、页面显示 0 条但一切正常」这种最坏情况。

用法
----
    python3 scripts/merge_aux_dbs.py                 # 干跑：只说会做什么
    python3 scripts/merge_aux_dbs.py --apply         # 真做
    python3 scripts/merge_aux_dbs.py --apply --keep-screen   # 合并但不改名

安全线
------
* 干跑是默认；--apply 才动手。
* 有评分流水线 / A-B 比对 / 条件搜索 worker 在跑时直接拒绝——它们正写 screen.db。
* 合并前把四个库都备份到 ``data/backups/dbmerge-<ts>/`` 并逐个 integrity_check。
* 表名撞了就中止，不覆盖。
* 复制后用 ``COUNT(*)`` 逐表对数，对不上就整体中止（此时还没改名，可原地重来）。
* 源库不删，改名成 ``<name>.merged`` 留在原地，确认无误后自己清。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

#: 合并目标（改名的最终形态）。想改名只改这里。
TARGET_FINAL = "fork.db"

#: 合并源：文件名 → 说明
SOURCES = {
    "dsa_reports.db": "深度分析2 报告",
    "market_reviews.db": "大盘复盘",
    "analog_runs.db": "历史曲线对照",
}

#: 这些进程在跑就拒绝（它们会写 screen.db）
BLOCKING_PROCS = (
    "rally_score_market.py",   # 大涨评分（写 rally_event 的 scored_* 列）
    "rally_ab_full.py",        # A/B 比对（只读，但会把面板锁在旧文件上）
    "explore_worker.py",       # 条件搜索 worker
    "pick_worker.py",          # 股票推荐
)


def data_dir() -> Path:
    raw = os.environ.get("DATA_DIR")
    if raw:
        return Path(raw)
    return Path("/opt/PanWatch/data")


def log(msg: str) -> None:
    print(msg, flush=True)


def running_procs() -> list[str]:
    """列出正在跑的重活进程。

    用 ``/proc/<pid>/cmdline`` 读，不用 ``pgrep -f``——后者会把本脚本自己的
    命令行（含这些文件名）也算进去，导致永远「有进程在跑」。
    """
    hits: list[str] = []
    me = os.getpid()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == me:
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode(
                "utf-8", "replace"
            )
        except OSError:
            continue
        for needle in BLOCKING_PROCS:
            if needle in cmdline:
                hits.append(f"pid={pid} {needle}")
    return hits


def table_names(conn: sqlite3.Connection, schema: str = "main") -> list[str]:
    # schema 必须拼进 SQL：``sqlite_master`` 不带前缀永远指主库，ATTACH 进来的
    # 源库表会被漏掉（症状是 DDL 取到 None）。
    rows = conn.execute(
        f"SELECT name FROM {schema}.sqlite_master WHERE type='table' "
        f"AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'sqlite_stat%' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


def object_sql(conn: sqlite3.Connection, name: str, kind: str) -> str | None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type=? AND name=?", (kind, name)
    ).fetchone()
    return row[0] if row else None


def index_sqls(conn: sqlite3.Connection, schema: str) -> list[str]:
    """源库里的索引 DDL（跳过 SQLite 自动建的、以及 sql IS NULL 的自动索引）。"""
    rows = conn.execute(
        f"SELECT sql FROM {schema}.sqlite_master WHERE type='index' "
        f"AND sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return [r[0] for r in rows]


def count_rows(conn: sqlite3.Connection, schema: str, table: str) -> int:
    return int(conn.execute(f'SELECT COUNT(*) FROM "{schema}"."{table}"').fetchone()[0])


def integrity(path: Path) -> str:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return str(conn.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="合并三个分析产物库进 screen.db 并改名 fork.db")
    ap.add_argument("--apply", action="store_true", help="真做（默认干跑）")
    ap.add_argument("--keep-screen", action="store_true", help="合并但保留 screen.db 原名")
    ap.add_argument(
        "--data-dir", default=None, help="数据目录（默认 DATA_DIR 或 /opt/PanWatch/data）"
    )
    args = ap.parse_args()

    root = Path(args.data_dir) if args.data_dir else data_dir()
    target_src = root / "screen.db"
    target_final = root / TARGET_FINAL

    log(f"数据目录: {root}")
    log(f"合并目标: {target_src.name} → {target_final.name}")
    log("")

    # ---------- 前置检查 ----------
    if not root.is_dir():
        log(f"!! 数据目录不存在: {root}")
        return 2
    if not target_src.exists():
        if target_final.exists():
            log(f"!! 已经是 {target_final.name}，无需合并")
            return 0
        log(f"!! 找不到 {target_src}")
        return 2

    missing = [n for n in SOURCES if not (root / n).exists()]
    if missing:
        log(f"!! 源库不存在: {', '.join(missing)}")
        return 2

    blockers = running_procs()
    if blockers:
        log("!! 有重活在跑，拒绝合并（它们正写 screen.db）:")
        for b in blockers:
            log(f"     {b}")
        log("   先停：systemctl stop panwatch-rally-scan；条件搜索在页面上点停止。")
        return 3

    # 表名撞车检查
    conn = sqlite3.connect(f"file:{target_src}?mode=ro", uri=True)
    try:
        existing = set(table_names(conn))
        incoming: dict[str, str] = {}
        for name in SOURCES:
            src = sqlite3.connect(f"file:{root / name}?mode=ro", uri=True)
            try:
                for t in table_names(src):
                    incoming[t] = name
            finally:
                src.close()
    finally:
        conn.close()

    clash = sorted(set(incoming) & existing)
    if clash:
        log(f"!! 表名撞车，中止: {clash}")
        return 4

    log(f"目标现有表 {len(existing)} 张: {sorted(existing)}")
    for name in SOURCES:
        src = sqlite3.connect(f"file:{root / name}?mode=ro", uri=True)
        try:
            ts = table_names(src)
            log(f"  {name:20s} {SOURCES[name]:14s} → {ts}")
        finally:
            src.close()
    log("")

    if not args.apply:
        log("干跑结束。加 --apply 执行。")
        return 0

    # ---------- 备份 ----------
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = root / "backups" / f"dbmerge-{stamp}"
    backup.mkdir(parents=True, exist_ok=True)
    for name in ["screen.db", *SOURCES]:
        src = root / name
        shutil.copy2(src, backup / name)
        # 连 -wal 一起备（有未 checkpoint 的页就得靠它）
        for suffix in ("-wal", "-shm"):
            side = Path(str(src) + suffix)
            if side.exists():
                shutil.copy2(side, backup / (name + suffix))
        ok = integrity(backup / name)
        log(f"备份 {name:20s} → {backup.name}/  integrity={ok}")
        if ok != "ok":
            log(f"!! 备份校验失败: {name}")
            return 5
    log("")

    # ---------- 合并 ----------
    conn = sqlite3.connect(target_src, timeout=30)
    conn.isolation_level = None
    expected: dict[str, int] = {}
    try:
        for name in SOURCES:
            src_path = root / name
            # 先把源库的 WAL 收干净，否则 ATTACH 看到的是旧页
            s = sqlite3.connect(src_path, timeout=30)
            s.isolation_level = None
            try:
                s.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                s.close()

            conn.execute(f"ATTACH DATABASE ? AS src", (str(src_path),))
            try:
                tables = table_names(conn, "src")
                conn.execute("BEGIN")
                for t in tables:
                    ddl = conn.execute(
                        "SELECT sql FROM src.sqlite_master WHERE type='table' AND name=?",
                        (t,),
                    ).fetchone()[0]
                    conn.execute(ddl)
                    conn.execute(f'INSERT INTO main."{t}" SELECT * FROM src."{t}"')
                    n = count_rows(conn, "src", t)
                    expected[t] = n
                    log(f"  合并 {t:20s} {n:>7d} 行 ← {name}")
                # 索引要跟着建：只复制数据不带索引，查询会退化成全表扫。
                for isql in index_sqls(conn, "src"):
                    try:
                        conn.execute(isql)
                    except sqlite3.OperationalError as exc:
                        # 同名索引已存在（名字撞车）不致命，记下来继续
                        log(f"  索引跳过（{exc}）: {isql[:70]}")
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.execute("DETACH DATABASE src")
    except Exception as exc:  # noqa: BLE001
        conn.close()
        log(f"!! 合并失败（未改名，可原地重来）: {exc}")
        return 6
    finally:
        try:
            conn.close()
        except Exception:
            pass

    # ---------- 校验 ----------
    log("")
    bad = 0
    conn = sqlite3.connect(f"file:{target_src}?mode=ro", uri=True)
    try:
        for t, want in expected.items():
            got = count_rows(conn, "main", t)
            flag = "ok" if got == want else "!! 不一致"
            if got != want:
                bad += 1
            log(f"  校验 {t:20s} 目标 {got:>7d} / 源 {want:>7d}  {flag}")
        total = len(table_names(conn))
        log(f"  目标共 {total} 张表")
    finally:
        conn.close()
    if bad:
        log(f"!! {bad} 张表行数不一致，不改名，先查")
        return 7

    ok = integrity(target_src)
    log(f"  合并后 integrity_check = {ok}")
    if ok != "ok":
        return 8

    # ---------- 改名 ----------
    if args.keep_screen:
        log("")
        log("--keep-screen：保留 screen.db 原名，不改名。")
        return 0

    conn = sqlite3.connect(target_src, timeout=30)
    conn.isolation_level = None
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")  # 改名时不带 -wal 最稳
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        side = Path(str(target_src) + suffix)
        if side.exists():
            side.unlink()

    if target_final.exists():
        log(f"!! {target_final.name} 已存在，中止改名")
        return 9
    os.replace(target_src, target_final)
    for name in SOURCES:
        os.replace(root / name, root / (name + ".merged"))
    log("")
    log(f"已改名: screen.db → {target_final.name}（{target_final.stat().st_size/1e6:.1f} MB）")
    for name in SOURCES:
        log(f"  源库留在原地: {name}.merged")
    log("")
    log("!! 数据库已换名，但代码和 .env 还指向 screen.db —— 现在服务是停的，别急着起。")
    log("   下一步（顺序不能换）:")
    log("     1. sqlite_compat.py 的默认路径 screen.db → fork.db（两个仓库各一份）")
    log("     2. fork_dsa / fork_review / fork_analog 的 store._db_path() 改成 fork.db")
    log("     3. /opt/stock/.env 的 PRESET_DB_SQLITE 改成 fork.db")
    log("     4. bin/backup_sqlite.py 的库清单：四个并一个 fork.db")
    log("     5. 提交 → 发布 → 重启 → 巡检 → 起评分流水线")
    return 0


if __name__ == "__main__":
    sys.exit(main())
