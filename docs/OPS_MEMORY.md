# 云主机内存治理（4C4G）

机器 3.7G 物理内存，mysqld 常驻 1.4G。2026-12-11 治理前实测：已用 2.8G、可用 905MB、
**swap 已用 1.9G（其中 mysqld 有 768MB 被换出）**。CPU 不是瓶颈（load 2.7 / 4 核）。

## 占用排名（治理前）

| 进程 | 内存 | 说明 |
|---|---|---|
| mysqld | 1442 MB | 其中 768MB 在 swap 里；buffer pool 1536MB，对 15GB 的库是合理配置 |
| pick_worker.py | 497 MB | 股票推荐，18:30 一次 |
| rally_score_market.py | 278 MB | 大涨评分流水线 |
| uvicorn (PanWatch) | 81 MB | |
| YDService | 47 MB | 腾讯云镜，别停 |
| systemd-journald | 43 MB | |
| dockerd + containerd + portainer | 83 MB | portainer 空了 4 周 |

## 做了三件事

1. **停 docker / portainer**（省 ~83MB）。容器里只有 portainer 本身，已空置 4 周。
   ```
   sudo docker stop portainer; sudo systemctl disable --now docker docker.socket
   ```
   恢复：`sudo systemctl enable --now docker` 再 `sudo docker start portainer`。

2. **大涨评分给股票推荐让路**（削峰 ~278MB）。`rally_pipeline.sh` 加了 `wait_for_pick()`：
   在每批开始前、以及两组市场之间各检查一次，pick_worker 在跑就 60 秒轮询等它结束。
   判活走 `scripts/rally_busy.py`（读 `/proc/<pid>/cmdline`，只认 argv[1] 结尾是
   `scripts/pick_worker.py` 且 argv[0] 是 python）。

   **不要退回到 `pgrep -f pick_worker.py`**：检查者自己的命令行里含这串字，会匹配到自己，
   让位函数永久阻塞、流水线再也不动（实测踩过，`bash -c "pgrep -f 'scripts/pick_worker.py'"`
   命中 3 个 pid，其中 2 个是它自己）。`[p]ython` 括号技巧也不够——整段脚本作为一条命令
   传给远端 shell 时，那条 `bash -c` 的命令行本身就含 "python ... pick_worker.py"。

3. **journald 限到 200MB**（377M → 192M）。drop-in 而不是改主配置，撤销只需删文件：
   ```
   /etc/systemd/journald.conf.d/99-panwatch.conf:
     [Journal]
     SystemMaxUse=200M
     SystemKeepFree=1G
   ```
   撤销：`sudo rm` 该文件后 `sudo systemctl restart systemd-journald`。

## 明确不动的

- **mysqld buffer pool 1536MB**：对 15GB 的库是合理的。被换出 768MB 不是配置错，
  是同时跑的重活太多；降到 1024MB 能腾 512MB 物理内存，但缓存命中率会掉、所有查询变慢。
- **YDService / barad_agent**（腾讯云镜、云监控）：停掉会丢安全告警，也可能被自动拉起。
- **swappiness=10** 已是对的；SwapCached 高说明大部分是冷页，解法是削峰而不是加 swap。

## 结果

可用内存 905MB → 937MB，swap 1865MB（稳定）。真正省下来的是峰值：两个重活不再同时在场。

## 吞吐（实测，别用早期估算）

一批 = 200 个事件 × 4 个市场（同一批 200 条事件在四个市场各回放一次，所以积压只减 200）。
`batch-20261211-054218` 05:42:18 起跑、09:10:15 落库，**3h28m / 200 条 ≈ 57 秒/条**，
日产能约 1370 条。积压 60,992 条 → 约 44 天跑完。

早期我按起跑 8 分钟的样本估过「3000 条/日」，那是错的：头几条恰好是信号少的事件，
样本不能代表均值。以后报吞吐一律用「整批落库时刻差 / 条数」。
