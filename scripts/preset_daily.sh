#!/usr/bin/env bash
# 每日条件维护（用户 2026-11-30 第 5 条）：19:10 重打分 + 在现有条件上变异找更高分。
#
# 为什么合成一条：两件事共用一个面板载入（几分钟、几百 MB），分成两个 cron 就要
# 载入两次，4C4G 上等于把夜里的时间都花在重复读数据上。
#
# 幂等与兜底：
#  - 每步都独立起进程，前一步失败不影响后一步（重打分失败也要试着变异）。
#  - 全量日志在 data/preset_daily.log，日志里带每步退出码。
#  - 变异预算用 MUTATE_LIMIT 控制，默认 12 个变体（一个变体约 6 分钟）。
set -u

PY=/opt/PanWatch/venv/bin/python
# 脚本目录跟着自己走：10-publish 只铺 app/，若写死 /opt/PanWatch/scripts，
# 从 app/scripts 启动时会悄悄用上旧版 score_presets/mutate_presets（曾因此静默失效）。
SCRIPTS=$(cd "$(dirname "$0")" && pwd)
DATA=/opt/PanWatch/data
LOG=$DATA/preset_daily.log
LIMIT=${MUTATE_LIMIT:-12}

exec >>"$LOG" 2>&1
echo "===== $(date '+%F %T') 条件维护开始 ====="

# 1) 重打分：全历史、不建基准（用户 2026-11-30：不要随机对比）
nice -n 19 "$PY" "$SCRIPTS/score_presets.py" --all --write --baseline skip \
    --out "$DATA/preset_scores.jsonl"
rc_score=$?
echo "----- $(date '+%F %T') 重打分退出码 $rc_score -----"

# 2) 变异搜索：只保留比父条件分数高、且过三条门槛的新条件；不合格的旧条件删前导出
nice -n 19 "$PY" "$SCRIPTS/mutate_presets.py" --limit "$LIMIT" --write
rc_mutate=$?
echo "----- $(date '+%F %T') 变异退出码 $rc_mutate -----"

echo "===== $(date '+%F %T') 条件维护结束（$rc_score / $rc_mutate）====="
exit $(( rc_score != 0 || rc_mutate != 0 ))
