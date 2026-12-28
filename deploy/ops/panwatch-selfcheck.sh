#!/usr/bin/env bash
# 云服务器本机自巡检：PanWatch 服务 / 条件推理调度 / 磁盘。
#
# 由 panwatch-selfcheck.timer 每 15 分钟拉起（systemd）。不依赖 crontab、不依赖外部主机 SSH。
# 与 infer_scheduler.py 的分工：
#   * infer_scheduler.py tick（cron */5）  —— 正常路径：没任务就开一个。
#   * 本脚本                             —— 兜底：服务死了重启、cron 丢了补装、
#                                           线程卡住停掉重开、暂停的恢复、磁盘满了清理。
#
# 静默契约：一切正常 → 只写日志；做了动作或发现异常 → 推一条钉钉（同类告警 6 小时内只推一次）。
set -uo pipefail

ROOT=/opt/PanWatch
PY="$ROOT/venv/bin/python"
# 2026-12-23 起脚本只有一份：仓库 scripts/ → 发布到 app/scripts/（旧的 $ROOT/scripts 手工副本已删）。
SCHED="$ROOT/app/scripts/infer_scheduler.py"
[ -f "$SCHED" ] || SCHED="$ROOT/scripts/infer_scheduler.py"
LOG="$ROOT/logs/infer-selfcheck.log"
NOTIFY_LOG="$ROOT/logs/infer-selfcheck-notify.log"
STATE="$ROOT/data/.selfcheck-notify.tsv"
STAMP="$ROOT/data/.selfcheck_last"
DISABLE_FLAG="${SELFCHECK_DISABLE_FLAG:-$ROOT/data/.infer_search_disabled}"
STALL_SEC="${SELFCHECK_STALL_SEC:-2400}"       # 40 分钟没进展 = 卡住
LOW_DISK_GB="${SELFCHECK_LOW_DISK_GB:-4}"
COOLDOWN="${SELFCHECK_COOLDOWN:-21600}"        # 同类推送冷却 6 小时
DRYRUN="${SELFCHECK_DRYRUN:-0}"
NOTIFY_PY=/opt/stock/venv/bin/python
NOTIFY=/opt/stock/bin/notify_error.py

mkdir -p "$ROOT/logs"
log() { printf '%s %s\n' "$(date -Is)" "$*" >>"$LOG"; }
stamp() { date +%s >"$STAMP" 2>/dev/null || true; }

push_once() {  # push_once <key> <level> <message>
  local key=$1 lvl=$2 msg=$3 now last
  now=$(date +%s)
  last=$(awk -F'\t' -v k="$key" '$1==k{print $2}' "$STATE" 2>/dev/null | tail -1)
  if [ -n "${last:-}" ] && [ $((now - last)) -lt "$COOLDOWN" ]; then
    log "MUTED[$key] $msg"
    return 0
  fi
  log "PUSH[$key][$lvl] $msg"
  if [ "$DRYRUN" = 1 ]; then return 0; fi
  "$NOTIFY_PY" "$NOTIFY" --message "$msg" --level "$lvl" \
      --title "PanWatch 自巡检" --dedupe-key "$key" >>"$NOTIFY_LOG" 2>&1 \
    || log "notify failed [$key]"
  printf '%s\t%s\t%s\n' "$key" "$now" "$msg" >>"$STATE"
  # 状态文件只留最近 200 行
  if [ "$(wc -l <"$STATE" 2>/dev/null || echo 0)" -gt 400 ]; then
    tail -200 "$STATE" >"$STATE.tmp" && mv "$STATE.tmp" "$STATE"
  fi
}

# ---------- 状态快照 ----------
if [ -n "${SELFCHECK_DOCTOR_SRC:-}" ]; then
  out=$(cat "$SELFCHECK_DOCTOR_SRC")
else
  out=$(timeout 60 "$PY" "$SCHED" doctor --shell 2>>"$LOG")
fi
if [ -z "${out:-}" ]; then
  log "doctor-empty"
  push_once doctor-empty error "[条件推理自巡检] 取状态失败：infer_scheduler.py doctor 无输出，调度器可能已损坏"
  stamp
  exit 0
fi

declare -A V=()
while IFS='=' read -r k v; do
  [ -n "${k:-}" ] && V["$k"]="$v"
done <<<"$out"

service=${V[SERVICE]:-unknown}
api=${V[API]:-down}
cron_raw=${V[CRON]:-0}
# doctor 的 CRON 用的是子串匹配，注释掉的 tick 行也会算「有」——
# 实测云端那条现在是 "#PRUNE-HOLD */5 * * * * ... infer_scheduler.py tick"。
# 所以这里自己看一遍：只有未注释的 tick 行才算数。
if crontab -l 2>/dev/null | grep -v '^[[:space:]]*#' | grep -q 'infer_scheduler.py tick'; then
  cron=1
else
  cron=0
fi
free=${V[FREE_GB]:-0}
alive=${V[RUN_ALIVE]:-0}
idle=${V[RUN_IDLE]:-0}
status=${V[RUN_STATUS]:-}
rid=${V[RUN_ID]:-}
free_int=${free%%.*}
svc0=$service

disabled=0
[ -e "$DISABLE_FLAG" ] && disabled=1

remote() {  # 与旧版同名，便于对照：本地执行调度器命令
  if [ "$DRYRUN" = 1 ]; then log "DRYRUN: $*"; echo "(dryrun)"; return 0; fi
  timeout 300 "$@" 2>&1
}

# ---------- 1) 服务 ----------
if [ "$service" != active ]; then
  log "service=$service -> restart"
  if [ "$DRYRUN" = 1 ]; then
    log "DRYRUN: sudo -n systemctl restart panwatch"
  else
    sudo -n systemctl restart panwatch >/dev/null 2>&1
    sleep "${SELFCHECK_RESTART_WAIT:-20}"
  fi
  st=$(systemctl is-active panwatch 2>/dev/null || echo unknown)
  log "restart panwatch -> $st"
  if [ "$st" = active ]; then
    push_once svc-restart warn "[条件推理自巡检] panwatch 服务原为 ${service}，已自动重启 → ${st}"
  else
    push_once svc-dead error "[条件推理自巡检] panwatch 服务原为 ${service}，重启后仍为 ${st}，需要人工介入"
  fi
fi

# ---------- 2) API 不通（服务在跑但应用没应答） ----------
if [ "$svc0" = active ] && [ "$api" != up ]; then
  push_once api-down error "[条件推理自巡检] panwatch 服务 active，但 API（127.0.0.1:8000）不通，分析页/调度都会失败"
fi

# ---------- 3) 搜索已停用：不做任何驱动，只看健康 ----------
if [ "$disabled" = 1 ]; then
  log "search-disabled, skip drive rules（service=$svc0 api=$api free=${free}G）"
else
  # 3.1 云端 tick cron 丢了（换机器 / crontab 被清）
  if [ "$cron" != 1 ]; then
    r=$(remote "$PY" "$SCHED" install-cron)
    log "install-cron (doctor.cron=$cron_raw, effective=0): ${r:-no-output}"
    push_once cron-lost warn "[条件推理自巡检] 云端 tick cron 缺失或已被注释，已重装（${r:-no-output}）"
  fi

  # 3.2 卡住：线程活着但 40 分钟没动 → 停掉再开新的
  if [ "$alive" = 1 ] && [ "${idle:-0}" -gt "$STALL_SEC" ]; then
    mins=$(( idle / 60 ))
    r=$(remote "$PY" "$SCHED" stop --start)
    log "stalled $rid ${mins}min -> ${r:-?}"
    push_once stall warn "[条件推理自巡检] 任务 ${rid} 卡住 ${mins} 分钟，已停止并开新轮（${r:-no-output}）"
  # 3.3 被暂停 → 自动恢复（「不让机器闲着」优先）
  elif [ "$status" = paused ]; then
    r=$(remote "$PY" "$SCHED" resume)
    log "resume $rid -> ${r:-?}"
    push_once paused warn "[条件推理自巡检] 任务 ${rid} 处于暂停，已恢复（${r:-no-output}）"
  # 3.4 没有任务在跑 → 让调度器起一个（幂等：有任务时什么也不做）
  elif [ "$alive" != 1 ] && [ "$api" = up ]; then
    r=$(remote "$PY" "$SCHED" tick)
    case "$r" in
      *started*|*已创建*) log "idle-start $r"; push_once idle-start warn "[条件推理自巡检] 没有任务在跑，已开新轮：$r" ;;
      *) log "tick-noop $r" ;;
    esac
  fi
fi

# ---------- 4) 磁盘快满 → 清旧轮次 ----------
if [ "${free_int:-99}" -lt "$LOW_DISK_GB" ] 2>/dev/null; then
  r=$(remote "$PY" "$SCHED" prune)
  log "prune free=${free}G -> ${r:-?}"
  push_once lowdisk warn "[条件推理自巡检] 磁盘只剩 ${free}G，已清理旧轮次（${r:-no-output}）"
fi

stamp
exit 0
