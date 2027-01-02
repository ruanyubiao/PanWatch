/**
 * 「条件探索」的文案 —— 现在被两处共用，所以从页面里抽出来：
 *
 * 1. `components/fork/ExploreSearchPanel.tsx`：条件选股弹窗的最后一个 tab
 *    （搜索设置 + 开始/停止 + 当前正在算的条件）；
 * 2. `pages/ForkExplore.tsx`：`/explore` 独立页，只剩历史条件列表。
 *
 * 为什么要抽：2026-12-02 之前两者在同一个页面里，文案写在页面文件里没问题；
 * 拆成两个组件后如果各留一份，表头（胜率 P / 分数 S …）迟早会不一致 —— 用户
 * 明确要求过「所有有这几个标题的地方统一格式」。
 *
 * 变量名以 `_ZH` 结尾是仓库 i18n 检查的约定（check:i18n 放行写死的中文）。
 */
import type { ScreenMarket } from './screen-rule'

/**
 * 搜索打分固定用的执行口径 —— 必须和后端 `explore.EVAL_*` 一致。
 *
 * 「条件预览」显示的是这几条，而不是界面上「搜索基础条件 / 起始时间」里填的东西：
 * 搜索实际执行用的是 30 个交易日 / 全部市场 / 不含 ST，界面那几个框只影响
 * 「从哪天开始搜」和「拿哪条当父条件」。
 */
export const EXPLORE_EVAL_TRADING_DAYS = 30
export const EXPLORE_EVAL_MARKETS: ScreenMarket[] = ['sh', 'sz', 'cyb', 'kcb']

export const EXPLORE_TEXTS_ZH = {
  /** `/explore` 独立页的标题：只剩历史条件了 */
  title: '历史条件',
  /** 弹窗里的 tab 名 */
  tabSearch: '条件搜索',
  /** 面板里打开历史条件页的按钮 */
  historyButton: '历史条件',
  historyHint:
    '判定规则：胜率 P ≥ 60%、样本 N ≥ 300、期望 E > 0，且分数 S 高于父条件 → 合格；否则无效。',
  /** 可排序表头的悬停文案（三态：未排 → 降序 → 升序 → 取消） */
  sortTitle: (label: string, dir: 'asc' | 'desc' | null) =>
    dir === 'desc' ? `${label}：当前降序，点击改升序` : dir === 'asc' ? `${label}：当前升序，点击取消排序` : `${label}：点击按降序排序`,

  // ---- 搜索设置（每个设置一行：标题 → 控件 → 说明）
  base: '条件',
  baseEmpty: '空条件（从零开始）',
  baseHint: '搜索会在这条条件上增删改；不选就是从空条件开始。',
  tier: '市值分档',
  tierAll: '不分档（全市场）',
  tierHint: '选一个档位 = 只在「小盘 <50亿 / 中盘 50–100亿 / 大盘 100–300亿 / 超大盘 >300亿」里搜，所有候选都带这条约束。',
  rangeStart: '起始时间',
  rangeEnd: '结束时间',
  rangeNow: '现在',
  startHint: '默认 2016-01-04（analysis_floor，统一数据起点）；窗口太长时按每 N 个交易日抽 1 天打分（控制内存）。',
  endHint: '永远是现在，不能手填。',

  // ---- 动作
  start: '开始搜索',
  starting: '正在启动…',
  stop: '停止搜索',
  stopping: '正在停止…',
  searched: (n: number) => `已搜索 ${n} 条`,
  kept: (n: number) => `保留 ${n} 条`,

  // ---- 当前状态（用户 2026-12-03 第 4 条：三行 —— 开始时间 / 正在计算 / 条件预览）
  current: '当前正在计算分数的条件',
  startedAt: '开始时间',
  computing: '正在计算',
  preview: '条件预览',
  // worker 自己写的一句话（「服务重启，已从断点继续（第 2 次续跑）」「面板就绪，评分日 …」）。
  // 用户 2026-12-03 第 3 条要「重启后接着跑」，光看数字变化看不出是续跑还是重来，
  // 所以把这句话直接显示出来。
  progress: '进度',
  idle: '现在没有在跑搜索。',
  loadingPanel: '正在载入行情面板（约 3~5 分钟），载入完就开始算第一条。',
  noCurrent: '正在准备下一条候选…',
  noPreview: '（这一条暂时拿不到规则预览）',
  gate: '保留门槛：胜率 ≥ 60%、样本 ≥ 300、期望 > 0，且分数高于父条件。',
  scoreNote: '分数 = 期望值 × 10（0 分 = 不赚不赔，负分照实显示）。',

  // ---- 历史条件表
  historyEmpty: '还没有搜索记录。开始一次搜索，这里就会出现每条候选的结果。',
  columns: {
    name: '条件',
    parent: '父条件',
    op: '变异',
    // 表头统一格式（用户 2026-12-01）：胜率 P / 平均盈利 W / 平均亏损 L / 期望 E / 分数 S / 样本 N
    prob: '胜率 P',
    win: '平均盈利 W',
    loss: '平均亏损 L',
    expect: '期望 E',
    score: '分数 S',
    samples: '样本 N',
    result: '结果',
    created: '时间',
    action: '操作',
  },
  // 结果是「合格 / 无效」两种（用户 2026-12-01：不再叫保留 / 淘汰）
  keptTag: '合格',
  rejectedTag: '无效',
  save: '保存',
  saving: '保存中…',
  saved: '已保存',
  saveFailed: (message: string) => `保存失败：${message}`,
  noValue: '—',
  pct: (v: number) => `${v.toFixed(1)}%`,
  pp: (v: number) => `${v > 0 ? '+' : ''}${v.toFixed(2)}%`,
  score: (v: number) => v.toFixed(1),
  loadFailed: (message: string) => `读取失败：${message}`,
  startFailed: (message: string) => `启动失败：${message}`,
  stopFailed: (message: string) => `停止失败：${message}`,
  // 「继续上一次搜索」：服务重启 / 进程被杀之后，从断点接着算（用户 2026-12-03 第 3 条）。
  resume: (searched: number) => `继续上次（已搜 ${searched} 条）`,
  resumeHint: '接着上一次的断点继续算，已经算过的候选不会重算',
  resumeFailed: (message: string) => `继续失败：${message}`,
  stateRunning: '搜索中',
  stateIdle: '空闲',
}

/** 起始时间默认值。改这里等于同时改前端默认与说明文案的口径。
 *
 *  2016-01-04 = 统一起点 analysis_floor（用户 2026-12-16）。后端
 *  ``fork_screen/floor.py`` 是同一份常量的唯一出处；更早的日期会被 clamp_start 抬上来。
 *  后端 2026-12-14 把评分基准从 2021-01-04 改成 floor，所以前端、后端、评分服务现在同一个数。 */
export const EXPLORE_DEFAULT_START = '2016-01-04'
