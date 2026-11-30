# 选股条件的存储规则（2026-11-29 定稿）

用户 2026-11-29 的原话：「以后存储到数据库里去，不要在本地保留文件。存储可以直接
存储一个完整的 json，你可以把条件内容作为一个字段。」这份文档就是那条规则的落地
说明；改这块代码前先读它。

## 一、唯一权威：MySQL 一行一条

表：`panwatch.screen_preset`（库名、表名可用 `PRESET_DB_*` 覆盖）

| 列 | 含义 |
| --- | --- |
| `name` | 条件名（唯一），**不含分数** |
| `request` | 完整选股请求 JSON —— 统计窗口 / 市场 / ST / 条件树 / 截止日，一条就是一份 |
| `note` | 调度器写的中文备注（人工建的条件为 NULL） |
| `score` | **单分数**；`NULL` = 还没评分（不是 0 分） |
| `score_at` | 这个分数算出来的时间 |
| `saved_at` / `updated_at` | 保存 / 最后覆盖时间 |

没有第二个地方放条件：不写 `data/screen_presets/*.json`，没有「文件是真源、库是副本」
的双写，也没有本地缓存文件。

## 二、分数只有一个，且不进名字

- 旧机制的两段分（训练段 / 验证段 + 名字后缀 `_882_220`）已废弃。名字只回答「人怎么
  认它」，分数只回答「这条条件有多强」。
- 分数落在 `score` 列，由 `presets.set_score()` 写；`presets.rename()` **不动分数**。
- 覆盖保存（`overwrite=True`）且不带分数时，旧分被清成 `NULL`：规则换了，旧分就不属于
  这条条件了。要保留分数就必须显式传 `score=`。
- `NULL` 在页面上显示「—」，既不当作合格，也不当作不合格。

分数口径（2026-11-30 末定稿，以 `fork_screen/scoring.py` 的 docstring 为准）：

- 收益口径：**持有到期**——次日开盘入场、第 20 个交易日收盘卖出、不扣成本。
  旧的「20 日内最高价」口径已废弃：那个口径下全池 97% 的样本都是正的，绝对分人人
  100 分上下，既筛不动也分不清「赢的时候赢多大」和「多久赢一次」。
- 四个数一起看，不拼综合权重：`p` 胜率、`W` 平均盈利、`L` 平均亏损（取正数）、
  `E = p×W − (1−p)×L`（每笔平均能拿到多少，等于全部命中到期收益的算术平均）。
- 分数 = `E × 1000`，每 0.1% 记 1 分。**0 分 = 不赚不赔，负分 = 做多会亏，照实显示**。
- 保存门槛由用户定，当前是「`p ≥ 60%` 且 样本 `n ≥ 300` 且 `E > 0`」三条全过。
  `score` 只负责排序，不负责及格。


## 三、读写路径

| 场景 | 入口 |
| --- | --- |
| 界面保存 / 覆盖 | `POST /api/stocks/screen/presets` → `presets.save()` |
| 列表 / 详情 | `GET /api/stocks/screen/presets` → `presets.list_all()` |
| 推理轮跑完写分 | `scripts/infer_scheduler.py::rename_preset_with_scores()` → `presets.set_score()` |
| 批量导入 / 灾备恢复 | `scripts/preset_import.py dump.json --apply` |
| 重新打分（E×10 口径） | `scripts/score_presets.py --all --every 1 --baseline skip` |
| 按门槛筛选 / 删 / 改名 / 写分 | `scripts/apply_expectancy.py scores.jsonl [--apply]` |

`scripts/infer_scheduler.py` 里那个函数名是历史包袱（以前它负责改名），行为已经改成
「只写分」；保留名字是为了不动状态文件与调用点。

## 四、导入 / 恢复

```bash
python3 scripts/preset_import.py presets.json          # 只看计划
python3 scripts/preset_import.py presets.json --apply  # 真写库（同名覆盖）
```

导出格式（数组或 `{"items": [...]}` 都认）：

```json
[{"name": "e11191720", "request": {"trading_days": 30, "rule": {}}, "score": 32.8,
  "saved_at": "2026-11-19T17:20:19"}]
```

`score` 可省略（= NULL）；`saved_at` 可省略（= 导入时间）。

## 五、老表迁移

`MysqlPresetStore.ensure_schema()` 每次进程起来跑一次，幂等：

1. 建表（`CREATE TABLE IF NOT EXISTS`）；
2. 缺 `score` / `score_at` 就 `ALTER TABLE ADD COLUMN`（MySQL 8 不支持
   `ADD COLUMN IF NOT EXISTS`，所以先查 `information_schema`）；
3. `score1` / `score2` 存在就 `DROP COLUMN` —— 两段分**不迁移**到新列：口径完全不同，
   搬过去等于拿旧尺子量新身高。

## 六、为什么这么定（免得以后又被改回去）

- 文件方案的真问题是「改名要原子替换、列表要扫目录、排序要读全量」；分数写进名字则
  让每次重算都必须改名，历史引用（分析目录名、运行记录里的 preset 字段）全断。
- 名字与分数解耦之后，「重新评分」变成一次 `UPDATE`，不动任何引用。
