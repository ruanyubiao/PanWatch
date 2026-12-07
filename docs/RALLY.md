# 大涨数据（rally_event）

全库扫出「≥50% 的一波上涨」，记录起涨点、峰值、涨幅、市值档，然后用**历史曲线对照同一套
方法**给每一条生成条件并打分。

页面：`/rally`（分析页「大涨数据」按钮，新窗口，无导航）。
接口：`/api/stocks/rally`、`/api/stocks/rally/stats`、`/api/stocks/rally/{id}`。
表：`panwatch.rally_event`（MySQL，utf8mb4_unicode_ci）。

## 口径（唯一出处：`scripts/rally_scan.py` 头部注释）

| 项 | 取值 | 为什么 |
|---|---|---|
| 价格 | 后复权收盘 `COALESCE(close_adj, close*adj_factor)` | 不复权时除权日的价格断层会被当成暴涨 |
| 交易日 | 只取 `traded=1` | 停牌日收盘是沿用的，长停会造出「横盘后暴涨」的假事件 |
| 谷底 | 左右各 `k=10` 根内最低，右侧必须够 10 根确认 | 不确认的谷底会随新数据后移，事件不可复现 |
| 一波 | 谷底起 120 个交易日内后复权涨幅 ≥ 50%，取窗口内最高收盘为峰值 | 一波只记一条，记完从峰值之后继续找 |
| 涨 50% 用 | `days_to_50`：谷底起**首次**达到 +50% 的交易日数 | `days` 是到峰值的天数，两者常被混读，必须分列 |
| 可买 | `buyable`：谷底次日 `high > low`（非一字板） | 复牌连拉一字板的事件买不进，学它的形态没有意义 |
| 起涨前回撤 | `pre_dd_pct`：谷底相对前 60 根最高收盘的跌幅 | 区分「先跌 40% 再涨」和「横盘直接涨」 |
| 半路回撤 | `max_dd_pct`：谷底到峰值之间的最大回撤 | 衡量半路拿不拿得住 |
| 北交所 | 排除（`bj` 前缀、4/8/87/88/92 开头） | 全局规则 |
| 条件窗口 | 起涨点**当天收盘**往前 30 个交易日 | 收盘后可知，不算穿越未来 |

## 实测（2026-12-07）

- 扫描：5499 只 × 621 秒，**61,816 条**事件，最早 1991-02-26。
- 分档：小盘 22,459 / 中盘 20,509 / 大盘 7,862 / 超大盘 6,910 / 市值缺失 4,076。
- 按年起涨：2025 年 5,331 条、2024 年 6,478 条为高峰；2020 年以后 25,855 条。

## 评分是增量做的，不是一次全量

一条回放要跑四个市场、约 15~20 秒（面板载入摊到整批上）。

```
61,816 条 × 17 秒 ≈ 12 天不间断
```

这台机是 4C4G（mysqld 常驻 1.8G），不可能腾出十几天。所以：

- **定时**：`fork_rally_score`，工作日 22:00，每晚 `NIGHTLY_LIMIT=400` 条，按涨幅降序。
- **未评分的事件在页面上显示「未评分」**，不猜、不填默认值。
- 想加速就手工加跑：`scripts/rally_score.py --limit 2000 --batch 25`（约 9 小时）。

## 必须知道的偏差

条件是**事后**从起涨点前夜生成的，天然带选择性：它描述的是「涨之前的形态」，而这段
形态是从已知会涨的样本里挑出来的。所以：

1. 分数普遍偏高，不能横向和条件探索那批（从随机种子搜出来的）直接比。
2. 跨时段是否成立，必须另做样本外验证（例如用 2023 前的事件生成、在 2024 后检验）。
3. 页面底部写了「不是买入建议」，这不是免责话术 —— 它确实是描述而非预测。

## 运维命令

```bash
cd /opt/PanWatch/app && set -a && . /opt/stock/.env && set +a
export PYTHONPATH=/opt/PanWatch/app

# 重扫（幂等，symbol+start_date 唯一）
/opt/PanWatch/venv/bin/python scripts/rally_scan.py

# 冒烟：只跑 3 条、不写库
/opt/PanWatch/venv/bin/python scripts/rally_score.py --limit 3 --batch 3 --dry

# 补跑
/opt/PanWatch/venv/bin/python scripts/rally_score.py --limit 400 --batch 25
```

日志：`/opt/PanWatch/data/rally/scan.log`、`/opt/PanWatch/data/logs/rally-score-<date>.log`。

## 踩过的坑

1. **一条 `ORDER BY symbol, trade_date` 扫全表会读超时**（2013 Lost connection）：
   1800 万行要几十秒才吐第一行。改成逐只查 `uk_symbol_date`，一只几十毫秒。
2. **`market_cap_single` 是开区间**，档位是「下界含」。直接传 50 会把正好 50 亿的票
   漏掉（既不在小盘 <50，也不在中盘 >50）。下界要减 1e-6。
3. **`scoring` 回的 `avg_win/avg_loss` 是小数比率**（0.1212 = 12.12%），不是百分数。
   合并时乘 100 才对，漏乘会让分数差 100 倍。
