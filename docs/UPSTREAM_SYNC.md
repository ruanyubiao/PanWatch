# 上游同步与合并规则（UPSTREAM_SYNC）

这份文档是**执行手册**：当用户说「合并上游」「同步原作者」时，按这里从头做到尾，
不做中途请示、不顺手扩大范围，最后必须交付「云服务器平台正常运行」的证据。

一句话原则：**`main` 是上游的镜子，一行自己的提交都不许有；所有功能改动只活在
`analysis-YYYYMMDD-HHMM` 定型线上。**

---

## 0. 远端分工

| remote | 地址 | 用途 | 能推吗 |
|---|---|---|---|
| `upstream` | `https://github.com/TNT-Likely/PanWatch.git` | 原作者仓库，**只 fetch** | 永不推 |
| `origin` | `ssh://git@192.168.2.1:2201/stockcloud/panwatch.git`（Gitea） | 内网主库；`main` = 上游同步线 | 推 `analysis-*`，不推 main |
| `fork` | `git@github.com:ruanyubiao/PanWatch.git` | GitHub 备份/对外 | 推 `analysis-*`，不推 main |

`origin` 配了**双 pushurl**（内网在前、GitHub 在后），所以 `git push origin <branch>`
会同时落两个远端：

```bash
git config --get-all remote.origin.pushurl
# ssh://git@192.168.2.1:2201/stockcloud/panwatch.git
# git@github.com:ruanyubiao/PanWatch.git
```

注意 `pre-push` 钩子对**每个 pushurl 各跑一次**，真实推送的测试耗时翻倍（每次约
145 秒），不要以为卡住了。

### GitHub 通路是 IPv4-only

这台机器到 github.com 的 IPv6 在 `send-pack` 阶段必断（认证已过、包发不出去，
报错像 `Connection reset`；用空包探针能成功、换真包就断）。解法在
`/opt/data/bin/ssh-key-route.sh` 的 github 分支里强制 `-4`，已挂到 git 的
`core.sshCommand`。**不要**用 `GIT_SSH_COMMAND` 临时覆盖——那会把选钥脚本也覆盖掉，
报 `Permission denied (publickey)`，看着像密钥坏了，其实是自己盖掉了路由。

### 分支模型

- `main`：只同步上游，**零提交**。判据不是「我没推 main」，而是：
  ```bash
  git rev-list --count upstream/main..origin/main   # 上游比 main 多几个 = 0 才对
  git rev-list --count origin/main..upstream/main   # main 比上游多几个 = 0 才对
  ```
- `analysis-YYYYMMDD-HHMM`：**唯一**的开发线。功能提交直接落在当前这条上，不要为了
  「干净」另开 `work/`、`dev/` 旁支——线上部署的提交会和定型线分离，下次谁都找不到代码在哪。
- **周同步作业**（Hermes cron，周六 09:00，脚本 `/opt/data/bin/panwatch-weekly-sync.sh`）：
  1. 上游 main 快进到内网 Gitea（`panwatch-sync-main.sh`）；
  2. 从 `origin/main` 新建 `analysis-YYYYMMDD-HHMM`；
  3. 把**当前使用的线** merge 进新分支（不用 rebase：rebase 要重放几百个提交、每天同一个
     冲突重来一遍）；当前线取自状态文件 `/opt/data/cache/panwatch-current-branch.txt`，
     没有就退回落最新的 `analysis-*`，成功后回写该文件（历史在 `…-branch.history`）；
  4. 后端 pytest + 前端 tsc/build → `git push origin HEAD`（双 pushurl）→ 回写状态。
- 冲突时脚本**不回滚、不 abort**，保留 merge 现场并以 exit 3 退出，由 cron 里的 agent 按
  第 3 节三条硬规矩解完，再跑 `panwatch-weekly-sync.sh --continue` 接着测试+推送。
- 上游没前进但当前线在远端不存在（本地线被 rebase/改写、远端停在旧 sha）→ 不 no-op，
  照常新建分支发布出去，绝不 force push 覆盖旧 ref。
- **同步用 `merge`，不用 `rebase`**：rebase 必须 force push，无人值守会话的审批层会拦掉。

开分支前先模拟自动化会挑中哪条，确认不是你的新分支：

```bash
git for-each-ref --sort=-committerdate --format='%(refname:short)' refs/heads/ \
  | grep -E '^analysis-[0-9]{8}(-[0-9]{4,6})?$' | head -1
```

---

## 1. 合并前检查（缺一项就停）

```bash
cd /opt/data/panwatch

# 1) 工作区必须干净（有未提交改动就先提交，别把半成品 merge 进去）
git status --porcelain

# 2) 三处同哈希：本地 HEAD = Gitea = GitHub
git rev-parse --short=10 HEAD
git ls-remote origin refs/heads/$(git branch --show-current) | cut -c1-10
timeout 30 git ls-remote fork refs/heads/$(git branch --show-current) | cut -c1-10

# 3) 当前在哪条线（必须是 analysis-*，不能是 main）
git branch --show-current

# 4) 有没有长任务在跑（合并会重启服务，别打断评分/搜索/推荐）
ps -eo pid,etime,args | grep -E 'rally_score|rally_ab|explore_worker|pick_worker' | grep -v grep
systemctl is-active panwatch-rally-scan

# 5) 服务器落后多少（决定这次发布要带什么）
cat /opt/PanWatch/app/BUILD_INFO.json 2>/dev/null   # 在云上读
```

有长任务在跑就**先停**（`systemctl stop panwatch-rally-scan`；条件探索在页面上点
「停止搜索」），记下断点位置。它们都是按 jsonl / DB 断点续跑的，停下不丢进度。

## 2. 取上游最新

```bash
timeout 120 git fetch upstream --prune
git log -1 --format='%h %ai %s' upstream/main
git rev-list --count HEAD..upstream/main      # 落后几个提交
```

GitHub 拉不动时（这台机器常见），用 `origin/main` 顶替——它由每日同步作业从上游拉取
并推送，是同一份内容：

```bash
git log -1 --format='%h %ai %s' origin/main
git log --oneline upstream/main..origin/main | head   # 应全是上游的 PR 提交
```

若 `origin/main` 里出现**你自己**的提交，说明同步线被污染了，停下来查，不要继续合并。

## 3. 合并

周作业自动做的就是这个（从 `origin/main` 建新分支，再把当前线 merge 进来）；手工合并时
也照这个方向做，**不要**切到 main 去合并再把 main 推上去：

```bash
git fetch origin --prune
NEW="analysis-$(date '+%Y%m%d-%H%M')"
git switch -c "$NEW" origin/main                 # 新基线
git merge --no-ff "$(cat /opt/data/cache/panwatch-current-branch.txt)" \
  -m "chore(sync): 新分析线 $NEW，并入当前线（$(date +%F)）"
```

冲突处理的三条硬规矩：

1. **上游文件冲突，按上游的写法解决**，然后把 fork 的定制重新挂在 fork 私有文件上。
   不要为了「少冲突」去改上游实现。
2. **fork 私有文件（`Fork*`、`fork_*`、`deploy/1x-*`）冲突，保留 fork 版本**。
3. **注册点冲突（`App.tsx` / `page-loaders.ts` / `application.py`）**：两边都要，
   fork 只加不删——上游改了上下文就把 fork 那几行挪到新上下文里。

冲突多的典型来源：上游改了 API 响应结构、迁移脚本、依赖版本。遇到依赖/schema 一起
跳的，走第 5 节的「大版本跳跃」流程。

### 上游零改动的自证

用户会反复问「你对原作者代码改了多少」，用 git 给数，不要凭记忆：

```bash
BASE=$(git merge-base HEAD upstream/main)   # 或本功能起点
git diff --name-status $BASE..HEAD | grep -v '^A'     # 非新增 = 碰了上游的面
git diff --numstat $BASE..HEAD -- frontend/src/App.tsx \
    frontend/src/router/page-loaders.ts src/bootstrap/application.py
```

许可的上游改动只有**纯注册**：`App.tsx` 一条路由、`page-loaders.ts` 三行懒加载、
`application.py` 挂 router —— 十几到二十行加法，不碰逻辑。超了就说明改多了。

## 4. 合并后：测试

```bash
# 后端全量（pre-push 钩子也会跑一遍，这里先自己跑，别把红推上去）
cd /opt/data/panwatch && .venv/bin/python -m pytest -q

# 前端（Node 24 必须在 PATH 最前，容器自带的 Node 26 会让测试与构建集体挂）
export PATH=/opt/data/tools/node24/bin:$PATH
cd frontend && corepack pnpm exec tsc -p tsconfig.json --noEmit
corepack pnpm run build        # 含 check-ui-primitives + check-timezones + tsc + vite
```

判据：后端 0 failed；tsc 干净；build 成功。
**不许用 `--no-verify` 绕钩子**，钩子红了就修根因。

## 5. 提交与推送

```bash
git add <逐个文件>            # 不用 git add -A：并行会话会把别人的半成品一起提交
git commit -m "chore(sync): ..."
git push origin HEAD          # 双 pushurl：Gitea + GitHub 一次推
```

推完必须核三处同哈希（缺哪边补哪边）：

```bash
git rev-parse --short=10 HEAD
git ls-remote origin refs/heads/$BR | cut -c1-10
timeout 30 git ls-remote fork refs/heads/$BR | cut -c1-10
```

## 6. 部署（本机执行，不能在云端跑脚本）

`deploy/10-publish.sh` 头部写死了本机路径（`LOCAL=/opt/data/panwatch`、
`KEY=/opt/data/home/.ssh/…`）。写成 `ssh <host> 'bash deploy/10-publish.sh'` 会在第一步
报 `Identity file not accessible` + `Permission denied (publickey)`，看着像密钥失效，
其实是在错误的机器上跑。

```bash
# 本机
bash deploy/10-publish.sh                    # PUBLISH_OK 才算过
# 云端
ssh <host> "bash /opt/PanWatch/app/deploy/15-restart.sh"
ssh <host> "bash /opt/PanWatch/app/deploy/17-guard-auth.sh --check"   # 必须 AUTH_OK
# 脚本只有一份：/opt/PanWatch/app/scripts（publish 铺过来）。
# 2026-12-22 起旧的 /opt/PanWatch/scripts 已归档删除，单元/调度全部指向 app/scripts，
# 不再需要手工 cp。
```

发布脚本会**自动停推理单元、发完续跑**（`16-infer-hold.sh` hold/release），失败会
trap 里 release。不需要手工查有没有在跑的单元。

## 7. 验证（四拍 + 巡检）

```bash
# 云端：健康、鉴权、目标路由、错误日志
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/api/health        # 200
ssh <host> "bash /opt/PanWatch/app/deploy/17-guard-auth.sh --check"             # AUTH_OK
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/dsa2/600519      # 200
ssh <host> "grep -c ' ERROR ' /opt/PanWatch/logs/*.log 2>/dev/null"             # 0

# 巡检（47 项全绿、0 异常 0 提醒是最强的整体等价证据）
ssh <host> "cd /opt/stock && venv/bin/python bin/health_check.py -v"

# BUILD_INFO 必须等于本地 HEAD 前 10 位
ssh <host> "cat /opt/PanWatch/app/BUILD_INFO.json"
```

页面必须用真浏览器核一次（带 nginx basic + 应用 token，口令从
`notes/accounts.txt` 取，读进变量、不回显）：关键页面能打开、新功能可见、控制台无报错。
只跑接口不点页面不算验证完。

## 8. 恢复长任务

```bash
ssh <host> "sudo systemctl start panwatch-rally-scan"
ssh <host> "systemctl status panwatch-rally-scan --no-pager | head -5"
# 条件探索：页面上点「继续上次」或 POST /api/stocks/screen/explore/resume
```

确认断点续跑真的接上了：日志里有「断点续跑：已搜 N 条、保留 M 条」，或者
`data/rally_*/*.jsonl` 行数在增长。

## 9. 大版本跳跃（上游换了依赖或 schema）

每一步单独可回滚：

1. 备份库：`bash deploy/48-pre-upgrade-backup.sh`（SQLite 在线 backup + integrity_check）。
2. 刷 vendor：内部到不了 github，本机 `git clone --depth 1 --branch <tag>` → tar 到
   `/opt/PanWatch/vendor/<pkg>-<ver>` → `mv` 换目录（用 mv 不用 rm，旧版留着能回退）。
3. `bash deploy/10-publish.sh`
4. 云端 `bash app/deploy/01-install-deps.sh`
5. 云端 `bash app/deploy/15-restart.sh`（迁移在启动时自动跑，不用单独执行）
6. 云端 `bash app/deploy/49-verify-deploy.sh`（systemd / BUILD_INFO / 依赖 / 迁移 / 行数 / 接口 / 产物 hash / 日志）
7. 若 `auth/status` 冒出 `initialized:true` → `bash app/deploy/50-disable-login.sh`

## 10. 回滚

```bash
# 代码：回到上一个已发布提交，重新发布
git revert -m 1 <merge-commit>        # 或 git reset --hard <last-good>（未推送时才允许）
bash deploy/10-publish.sh
ssh <host> "bash /opt/PanWatch/app/deploy/15-restart.sh"

# 数据：发布只清 app/，data/ 不动；真要退库就用 backups/ 下的副本
ls -lt /opt/PanWatch/data/backups/ | head
```

`deploy/10-publish.sh` 只清 `/opt/PanWatch/app`，**不碰 `data/`**。发布前后核对
`data/` 下关键表的行数，对不上说明发布越界，先停下查，别发第二次。

---

## 常见坑（都踩过）

| 现象 | 真实原因 | 处理 |
|---|---|---|
| `Identity file not accessible` | 在云端跑了发布脚本 | 本机跑 `10-publish.sh` |
| `Permission denied (publickey)` 推 GitHub | 用 `GIT_SSH_COMMAND` 覆盖了选钥脚本 | 删掉这个变量，靠 `core.sshCommand` |
| 推完 GitHub 有、Gitea 没有 | 裸 `git push` 只走一个远端 | 显式 `git push origin HEAD` |
| 钩子里 `pydantic_core` 导入失败 | shell 的 `PYTHONPATH` 污染了钩子 venv | `env -u PYTHONPATH git push` |
| 发布后登录 400 `auth_not_configured` | `app_settings` auth 三行丢了 | `deploy/17-guard-auth.sh` 自动回补 |
| 改了 `scripts/*.py` 但线上行为没变 | 线上曾存在手工副本 `/opt/PanWatch/scripts/`，与 app/scripts 分叉 | 已删副本，统一走 `/opt/PanWatch/app/scripts`；确认单元 ExecStart 指 app/scripts |
| 页面「共 0 条」 | 冷启动一次拉 20000 行要 10 秒 | 等页面自己刷，别急着重启 |
| 巡检报备份异常 | 备份脚本换了文件名格式，断言没跟着改 | 同步改 `health_check.py` 的正则 |

## 一次合并的完成判据

- [ ] 工作区干净，HEAD = Gitea = GitHub（三处同哈希）
- [ ] `main` 与上游无差异（两个 `rev-list --count` 都是 0）
- [ ] 后端全量 0 failed、tsc 干净、build 成功
- [ ] `10-publish.sh` 输出 PUBLISH_OK
- [ ] `/api/health` 200、`AUTH_OK`、目标路由 200、错误日志 0
- [ ] 巡检 47 项全绿（0 异常 0 提醒）
- [ ] `BUILD_INFO.sha` = 本地 HEAD 前 10 位
- [ ] 真浏览器点过关键页面，无控制台报错
- [ ] 长任务已恢复，日志显示断点续跑
- [ ] 上游改动量用 `git diff --name-status` 出过数，只有注册点加法
