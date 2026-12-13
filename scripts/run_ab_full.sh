#!/bin/bash
# 全量 A/B：向量化内核 vs 标量。只读、低优先级、断点续跑。
#
# keeper 循环：被 OOM、被信号杀掉、机器重启后自动重启，直到 DONE 写出来。
# 脚本本身按 jsonl 续跑，重启不会重算已比过的条目。
#
# 手动停：bash /opt/PanWatch/scripts/stop_ab_full.sh
# 看进度：tail -f /opt/PanWatch/logs/rally_ab_full.log

cd /opt/PanWatch/app || exit 1
set -a
. /opt/stock/.env
set +a

OUT=/opt/PanWatch/data/ab_full
mkdir -p "$OUT"

while [ ! -f "$OUT/DONE" ] && [ ! -f "$OUT/STOP" ]; do
  /opt/PanWatch/venv/bin/python scripts/rally_ab_full.py \
    --sample 3000 --chunk 25 --out "$OUT"
  rc=$?
  [ -f "$OUT/DONE" ] && break
  [ -f "$OUT/STOP" ] && break
  echo "[keeper] $(date '+%F %T') 退出 rc=$rc，10 秒后重启"
  sleep 10
done

if [ -f "$OUT/DONE" ]; then
  echo "[keeper] $(date '+%F %T') 全部完成"
else
  echo "[keeper] $(date '+%F %T') 已按 STOP 标记停止"
fi
