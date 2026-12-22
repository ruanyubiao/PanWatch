# PanWatch 自巡检（云服务器本机）

条件推理调度的兜底巡检，由 systemd timer 每 15 分钟在本机跑一次，不再依赖局域网侧的 Hermes cron。

## 文件
- `/opt/PanWatch/ops/panwatch-selfcheck.sh` —— 巡检脚本（本机直跑，无 SSH）
- `/etc/systemd/system/panwatch-selfcheck.service` —— oneshot，User=ubuntu
- `/etc/systemd/system/panwatch-selfcheck.timer` —— OnBootSec=3min，之后每 15 分钟

## 它做什么
1. `panwatch` 服务非 active → `sudo -n systemctl restart panwatch`，20 秒后复查
2. 服务 active 但 API(127.0.0.1:8000) 不通 → 告警（旧版没这条）
3. **搜索已停用**（`data/.infer_search_disabled` 存在）时只做 1/2/4，不驱动任何调度
4. 搜索启用时：tick cron 丢失→install-cron；线程活着但 40 分钟没动→`stop --start`；
   处于 paused→`resume`；没有任务在跑→`tick`（幂等）
5. 磁盘 < 4G → `prune`

告警走 `/opt/stock/bin/notify_error.py`（钉钉，云上已有通道），同类告警 6 小时内只推一次；
一切正常只写日志，不推送。

## 日志
- `/opt/PanWatch/logs/infer-selfcheck.log` —— 每次运行一行（含 `search-disabled, skip drive rules`）
- `/opt/PanWatch/logs/infer-selfcheck-notify.log` —— 钉钉返回码
- `data/.selfcheck_notify.tsv`（实际名 `.selfcheck-notify.tsv`）—— 冷却记录
- `data/.selfcheck_last` —— 最近一次成功时间戳（可用于外部死信检测）

## 手动
```
sudo systemctl start panwatch-selfcheck.service      # 立刻跑一次
systemctl list-timers panwatch-selfcheck.timer       # 下次触发时间
journalctl -u panwatch-selfcheck.service -n 30       # 运行记录
```
干跑（只写日志不动作、不推送）：`SELFCHECK_DRYRUN=1 /opt/PanWatch/ops/panwatch-selfcheck.sh`

## 恢复旧方式（回退）
```
sudo systemctl disable --now panwatch-selfcheck.timer
```
然后 Hermes 里 resume 作业 `9f7045adb3ea`（脚本 /opt/data/scripts/panwatch_infer_health.sh →
/opt/data/bin/panwatch-infer-health.sh，仍保留未删）。

## 盲区（已知）
整机宕机 / systemd 全挂时本机无法自报。若需要覆盖这一层，可在外网（例如 Hermes 侧）
只做一件事：读 `data/.selfcheck_last`，超过 30 分钟未更新就告警。
