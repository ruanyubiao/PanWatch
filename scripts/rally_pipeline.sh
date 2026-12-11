#!/bin/bash
# 大涨事件 → 选股条件 → 评分：常驻流水线。
#
# 为什么要有这个：大涨评分不是「跑一次」的作业，是 61,792 条事件的长期队列。
# 之前靠夜间 cron 每晚 150 条，跑两天停两天，机器性能空转。这里做成常驻循环：
# 队列见底就休眠，有新事件自动接上，被 OOM / 发版 / 重启打断后 systemd 拉起来继续。
#
# 内存：4C4G 机器上 mysqld 常驻 1.8G。四市场同时开会把可用内存压到 128MB 以下
# （实测过，会调内核 OOM）。所以固定「两两并发」，峰值约 500MB。
#
# 口径：条件里含 market_cap_single，四档固定区间（小盘<50 / 中盘50-100 /
# 大盘100-300 / 超大盘>=300），市值档由 fork_screen/tiers.py 唯一定义。
#
# 用法：
#   RALLY_LIMIT=200 bash scripts/rally_pipeline.sh      # 每市场取 200 条
#   停止：systemctl stop panwatch-rally-scan

set -uo pipefail

ROOT=${PANWATCH_ROOT:-/opt/PanWatch}
PY=$ROOT/venv/bin/python
APP=$ROOT/app
PARTS=$ROOT/data/rally_parts
LOG=$ROOT/logs
mkdir -p "$PARTS" "$LOG"

# 单实例：flock 挂在 fd 9 上；子进程用 9>&- 关掉继承，否则主进程死了锁还占着。
exec 9>"$LOG/rally_pipeline.lock"
if ! flock -n 9; then
    echo "[$(date '+%F %T')] 已有实例在跑，退出"
    exit 0
fi

set -a
# shellcheck disable=SC1091
[ -f /opt/stock/.env ] && . /opt/stock/.env
set +a

LIMIT=${RALLY_LIMIT:-200}
IDLE=${RALLY_IDLE:-1800}
cd "$APP" || exit 1

count_pending() {
    "$PY" - <<'PY'
import os
import sys

# 必须先 import src：它在 src/__init__.py 里把 sqlite_compat 注册进 sys.modules，
# 之后的 `import pymysql` 才是兼容层。少了这一行，这里会去裸连 MySQL 3306，
# 迁移后每天只会在日志里刷「取积压失败（DB 或环境）」——2026-12-12 实测就是这样空转整晚。
sys.path.insert(0, "/opt/PanWatch/app")
import src  # noqa: F401
import pymysql
conn = pymysql.connect(
    host=os.environ["PRESET_DB_HOST"],
    port=int(os.environ.get("PRESET_DB_PORT", 3306)),
    user=os.environ["PRESET_DB_USER"],
    password=os.environ["PRESET_DB_PASSWORD"],
    database=os.environ["PRESET_DB_NAME"],
    charset="utf8mb4",
)
with conn.cursor() as cur:
    cur.execute("SELECT COUNT(*) FROM rally_event WHERE cond_status='pending'")
    print(cur.fetchone()[0])
conn.close()
PY
}

echo "[$(date '+%F %T')] 流水线启动 pid=$$ limit=$LIMIT idle=$IDLE"

# 让位给股票推荐：pick_worker 要再载一套全市场面板，两个同时开会把 mysqld 挤出物理内存。
# 轮询而不是标记文件 —— 标记文件在 pick 被 OOM / 重启打断时会一直挂着，把流水线永久钉死。
# 判活交给 rally_busy.py（读 /proc/<pid>/cmdline 看 argv[1]），不用 pgrep -f：
# pgrep 会把「命令行里含这个字符串」的 shell / grep / 编辑器算进去，实测会让本函数永久阻塞。
wait_for_pick() {
    local warned=0
    while "$PY" "$APP/scripts/rally_busy.py" >/dev/null 2>&1; do
        if [ "$warned" -eq 0 ]; then
            echo "[$(date '+%F %T')] 股票推荐在跑，评分让出内存，等它跑完自动继续"
            warned=1
        fi
        sleep 60
    done
    if [ "$warned" -eq 1 ]; then
        echo "[$(date '+%F %T')] 股票推荐已结束，评分继续"
    fi
}

while true; do
    wait_for_pick
    left=$(count_pending 2>/dev/null)
    case "$left" in
        '' | *[!0-9]*)
            echo "[$(date '+%F %T')] 取积压失败（DB 或环境），60 秒后重试"
            sleep 60
            continue
            ;;
    esac
    if [ "$left" -le 0 ]; then
        echo "[$(date '+%F %T')] 队列已清空，休眠 ${IDLE}s"
        sleep "$IDLE"
        continue
    fi

    ts=$(date +%Y%m%d-%H%M%S)
    batch="$PARTS/batch-$ts"
    mkdir -p "$batch"
    echo "[$(date '+%F %T')] 批次 $ts 起跑：积压 $left 条，每市场取 $LIMIT 条"

    # 四市场并发（2026-12-12 起）：MySQL 已卸载，可用内存从 300MB 涨到 2.9G，
    # 四个 worker 各约 300MB（面板 1633 只 × 490 日），同时开得下。
    # 以前是「两两并发」——sh+sz 一组、cyb+kcb 一组串行跑，一批要两轮；
    # 四路并发把批次时间砍掉一半，而分数口径一个字没改。
    wait_for_pick
    for mkt in sh sz cyb kcb; do
        "$PY" scripts/rally_score_market.py --market "$mkt" --limit "$LIMIT" --out "$batch" \
            >>"$LOG/rally_$mkt.log" 2>&1 9>&- &
    done
    wait

    "$PY" scripts/rally_score_merge.py --out "$batch" >>"$LOG/rally_merge.log" 2>&1 9>&-
    echo "[$(date '+%F %T')] 批次 $ts 落库完成，剩余积压 $(count_pending 2>/dev/null)"

    # 只留最近 3 个批次目录（每个几十 MB，留着便于复查，但不能无限涨）
    ls -dt "$PARTS"/batch-* 2>/dev/null | tail -n +4 | xargs -r rm -rf
    sleep 20
done
