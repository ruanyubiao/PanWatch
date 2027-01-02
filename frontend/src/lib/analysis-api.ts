/**
 * 条件分析接口（条件在历史上的准确率）。
 *
 * 后端：``/api/stocks/analysis/*``（``src/modules/market/api/fork_analysis.py``）。
 * 一个任务 = 一个已保存条件 × 一段日期，逐日跑条件选股，再算 d0 之后 30 个交易日
 * 的涨幅，最后给「这个条件有没有用」的统计。
 */
import { fetchAPI, getToken } from '@panwatch/api'
import type { ScreenMarket } from '@/lib/screen-rule'

export const ANALYSIS_POLL_MS = 2000

export type AnalysisStatus = 'pending' | 'running' | 'interrupted' | 'done' | 'stopped' | 'failed'

/**
 * 新版单分数（用户 2026-12-01 定稿，口径见后端 ``fork_analysis/newscore.py``）。
 *
 * - ``p`` 胜率、``avg_win`` 平均盈利、``avg_loss`` 平均亏损、``expectancy`` 期望值，
 *   单位都是百分点（2.85 = +2.85%）；
 * - ``score`` = ``expectancy × 10``：0 分 = 不赚不赔，负分照实显示，不做截断；
 * - ``n`` 是有效样本数，只进「证据够不够」，不进分数。
 */
export interface Perf20 {
  horizon: number
  n: number
  wins: number
  p: number
  avg_win: number | null
  avg_loss: number | null
  expectancy: number
  score: number
}

export interface AnalysisRunMeta {
  run_id: string
  preset: string
  created_at: string
  status: AnalysisStatus
  /** 任务类型：analysis = 条件评估，infer = 条件推理（历史记录里混排） */
  kind?: 'analysis' | 'infer'
  /** 推理段评分（0–100，跑完才有） */
  score_train?: number | null
  /** 测试段评分（0–100，跑完才有） */
  score_test?: number | null
  /**
   * 新版单分数（用户 2026-12-01）：20 日到期收益口径的 p / W / L / E。
   * 只有跑完的任务、且验证天数覆盖 20 日才有数；否则为 null，界面显示「—」。
   */
  perf20?: Perf20 | null
  score_grade?: string | null
  score_verdict?: { verdict?: string; score?: number | null; text?: string }
  /** 有效范围（只有条件推理任务有）：通用 / 个股 / 通用+个股 */
  scope_label?: string
  /** 个股最高分（≥80 说明这条条件对某几只股票特别有效） */
  stock_best_score?: number | null
  /** 两段时间（推理段 / 测试段） */
  segments?: { kind: string; label: string; start: string; end: string; end_display?: string }[]
  test_start_date?: string | null
  test_end_date?: string | null
  /** 条件推理任务沿用同一套字段名（历史记录混排时取这两段） */
  train_start?: string
  train_end?: string
  valid_start?: string
  valid_end?: string
  train_days?: number | null
  test_days?: number | null
  iterations?: number
  done_iterations?: number
  successes?: number
  exhausted?: boolean
  /** 统计分析方法（老任务是 stat_v1） */
  method?: string
  method_name?: string
  start_date: string
  end_date: string
  /** 结束日上限：再往后就没有足够的验证行情（后端算好的最后一个可验证交易日） */
  max_end_date?: string | null
  /** 验证天数（向前看几个交易日） */
  validate_days?: number
  /** 统计周期（验证天数决定，12 → 5、10） */
  horizons?: number[]
  markets: ScreenMarket[]
  include_st: boolean
  sample_size: number
  trading_days: number
  days_total: number
  /** 条件推理任务没有「天」的概念，接口给 null，界面必须当 0 处理 */
  days_done: number | null
  hits: number
  control: number
  failures: number
  error?: string | null
  finished_at?: string | null
  elapsed_s?: number
  running?: boolean
  excel_ready?: boolean
  counts?: { signals: number; hits: number; control: number; days: number }
  recent_days?: { d0: string; hits: number; control: number; elapsed_ms: number }[]
  progress?: {
    days_total: number
    days_done: number
    hits: number
    control: number
    avg_ms: number
    elapsed_s: number
    eta_s: number | null
    current_d0: string | null
    recent_days?: { d0: string; hits: number; control: number; elapsed_ms: number }[]
  }
}

export interface AnalysisHorizonMetrics {
  horizon: number
  n: number
  wins: number
  win_rate: number | null
  ci_low: number | null
  ci_high: number | null
  touch_rate: number | null
  avg_return: number | null
  avg_win: number | null
  avg_loss: number | null
  payoff: number | null
}

export interface AnalysisSummaryRow {
  horizon: number
  signal: AnalysisHorizonMetrics
  control: AnalysisHorizonMetrics
  excess_pp: number | null
  z: number
}

export interface AnalysisVerdict {
  usable: boolean
  reason: 'usable' | 'not_significant' | 'no_edge' | 'worse' | 'insufficient'
  best_horizon: number | null
  best_excess_pp: number | null
  best_win_rate?: number | null
  baseline_win_rate?: number | null
  best_avg_return?: number | null
  best_payoff?: number | null
  sample?: number
  z?: number
  significant?: boolean
  /** 按日聚合的诚实结论（比合并 z 保守） */
  honest?: AnalysisHonestVerdict
  honest_verdict?: string
  /** reason='worse' 时给出「显著跑输」的那个周期 */
  worst_horizon?: number
  worst_excess_pp?: number | null
  worst_win_rate?: number | null
  worst_baseline?: number | null
}

export interface AnalysisStockRow {
  code: string
  name: string
  board: string
  n: number
  win: Record<string, number | null>
  avg: Record<string, number | null>
  excess: Record<string, number | null>
  sufficient: boolean
}

export interface AnalysisBreakdownRow {
  key: string
  signal: Record<string, AnalysisHorizonMetrics> | null
  control: Record<string, AnalysisHorizonMetrics> | null
  excess: Record<string, number | null>
}

export interface AnalysisGroupCell {
  n: number
  win_rate: number | null
  ci_low: number | null
  ci_high: number | null
  avg_return: number | null
  edge_pp: number | null
}

export interface AnalysisGroupItem {
  key: string
  n: number
  sample_total: number
  win_rate: number | null
  edge_pp: number | null
  /** 相对同期随机买入的超额（负值 = 这一类也跑输随机） */
  excess_vs_random_pp?: number | null
  avg_return: number | null
  q: number
  z: number
  significant: boolean
  verdict: 'edge' | 'no_edge' | 'insufficient'
  horizons: Record<string, AnalysisGroupCell>
}

export interface AnalysisGroupBlock {
  dim: string
  label: string
  hint: string
  focus_horizon: number
  items: AnalysisGroupItem[]
}

export interface AnalysisArrival {
  buckets: { day: number; n: number }[]
  never_positive: number
  median_days: number | null
  total: number
  within: Record<string, number | null>
}

export interface AnalysisSignificanceRow {
  horizon: number
  caliber: 'exec' | 'close'
  period?: string
  mean_excess_pp: number | null
  ci_low_pp: number | null
  ci_high_pp: number | null
  t: number | null
  nw_t: number | null
  days: number
  n_eff: number
  pooled_excess_pp: number | null
  significant_up: boolean
  significant_down: boolean
  mean_return_excess_pp: number | null
  return_ci_low_pp: number | null
  return_ci_high_pp: number | null
}

export interface AnalysisHonestVerdict {
  verdict: 'usable' | 'worse' | 'mixed' | 'no_edge' | 'insufficient'
  primary_horizon: number
  primary_excess_pp: number | null
  primary_ci_low_pp?: number | null
  primary_ci_high_pp?: number | null
  up_count: number
  down_count: number
  days?: number | null
  n_eff?: number | null
}

export interface AnalysisQuality {
  days: number
  coverage_median: number | null
  coverage_threshold: number | null
  suspect_days: { d0: string; coverage: number; hits: number }[]
  suspect_days_count: number
  rows: number
  unverifiable: number
  unfillable: number
  stale_over_5d: number
  adj_missing_rows: number
  max_stale_days: number
  usable_rate: number | null
  caliber: string
  /** 数据体检（异常涨跌幅 / 停牌跳空 / 有价无量 / 日历缺口 + 健康分） */
  health?: AnalysisHealth
}

export interface AnalysisStability {
  split: string
  design: AnalysisSignificanceRow[]
  validate: AnalysisSignificanceRow[]
  design_excess_pp: Record<string, number | null>
  validate_excess_pp: Record<string, number | null>
  decay_pp: Record<string, number | null>
}

export interface AnalysisDataVersion {
  max_trade_date?: string | null
  symbols?: number
  recent_rows?: { d: string; n: number }[]
}

export interface AnalysisHealth {
  score: number
  level: 'good' | 'warn' | 'bad'
  polluted: boolean
  total_rows: number
  extreme_rows: number
  extreme_rate: number
  resume_jump_rows: number
  zero_amount_rows: number
  adj_missing_rows: number
  unverifiable: number
  unfillable: number
  suspect_days: number
  gaps: { from: string; to: string; days: number }[]
  gap_count: number
  samples: { d0: string; code: string; r1: number; stale_days: number; adj_missing: number }[]
  thresholds: { extreme_return: number; resume_stale_days: number; max_calendar_gap: number }
}

/** 「随机挑一笔交易」口径：按当天命中数加权 + 日聚类标准误 */
export interface AnalysisSignalWeightedRow {
  horizon: number
  caliber: 'exec' | 'close'
  mean_excess_pp: number | null
  mean_return_excess_pp: number | null
  se_pp: number | null
  ci_low_pp: number | null
  ci_high_pp: number | null
  t: number | null
  days: number
  n_signals: number
  significant_up: boolean
  significant_down: boolean
}

export interface AnalysisCostLevel {
  key: string
  label: string
  cost: number | null
  horizons: Record<string, number | null>
}

export interface AnalysisCostSensitivity {
  available: boolean
  levels: AnalysisCostLevel[]
  note?: string | null
}

export interface AnalysisEntryRow {
  base: string
  label: string
  executable: boolean
  available: boolean
  n?: number
  win_rate?: number | null
  excess_pp: number | null
  ci_low_pp?: number | null
  ci_high_pp?: number | null
  days?: number
}

export interface AnalysisPortfolioSide {
  equity: { d0: string; value: number }[]
  metrics: {
    days?: number
    total_return_pct?: number
    annualised_pct?: number | null
    max_drawdown_pct?: number
    sharpe?: number | null
    daily_win_rate?: number | null
    avg_positions?: number
    idle_days?: number
    capital_use_pct?: number
    final_value?: number
  }
}

export interface AnalysisPortfolio {
  config?: { top_k: number; hold_days: number; caliber: string; cost: number | string }
  signal?: AnalysisPortfolioSide
  control?: AnalysisPortfolioSide
  annualised_excess_pp?: number | null
  traded?: number
  skipped?: number
}

export interface AnalysisAttribution {
  horizon?: number
  n?: number
  signals?: number
  controls?: number
  base_win_rate?: number
  hit_win_rate?: number
  raw_excess_pp?: number | null
  adjusted_excess_pp?: number | null
  explained_pct?: number | null
  signal_coef?: number | null
  signal_or?: number | null
  signal_z?: number | null
  signal_p?: number | null
  features?: { name: string; coef: number; or: number; pp: number; z: number | null; p: number | null }[]
  years?: { year: string; pp: number; z: number | null }[]
  note?: string | null
}

export interface AnalysisHeterogeneity {
  horizon: number
  rows: {
    year: string
    effect_pp: number
    se_pp: number
    days: number
    significant_up: boolean
    significant_down: boolean
  }[]
  q?: number | null
  df?: number
  p?: number | null
  i2?: number | null
  pooled_pp?: number | null
  consistent?: boolean | null
  years?: number
}

export interface AnalysisAblationVariant {
  key: string
  label: string
  kind: 'base' | 'drop' | 'param'
  n: number
  days: number
  win_rate: number | null
  excess_pp: number | null
  ci_low_pp: number | null
  ci_high_pp: number | null
  delta_pp: number | null
  delta_ci_low_pp: number | null
  delta_ci_high_pp: number | null
  advice?: 'baseline' | 'drop' | 'keep' | 'neutral' | 'unknown'
}

export interface AnalysisAblation {
  status: 'absent' | 'running' | 'done' | 'failed' | 'interrupted'
  progress?: { done: number; total: number; current: string | null }
  variants: AnalysisAblationVariant[]
  config?: { sample_days: number; horizon: number; caliber?: string }
  error?: string | null
  running?: boolean
  baseline_win_rate?: number | null
}

export interface AnalysisLeaderboardItem {
  rank: number
  run_id: string
  preset: string
  start_date?: string
  end_date?: string
  days: number
  hits: number
  horizon: number
  caliber: 'exec' | 'close'
  excess_pp: number | null
  ci_low_pp: number | null
  ci_high_pp: number | null
  weighted_excess_pp: number | null
  nw_t: number | null
  n_eff: number | null
  significant_up: boolean
  significant_down: boolean
  unverifiable_rate: number | null
  status: string
}

export interface AnalysisLeaderboard {
  items: AnalysisLeaderboardItem[]
  count: number
  expected_max_pp: number | null
  note: string | null
  calibers: string[]
  /** 列表里混了收盘口径（老任务）：不能直接比大小 */
  mixed?: boolean
}

export interface AnalysisReport {
  run: AnalysisRunMeta
  counts: { signals: number; hits: number; control: number; days: number }
  summary: AnalysisSummaryRow[]
  verdict: AnalysisVerdict
  /** 诚实显著性（按日聚合 + 重叠修正），2026-10-23 起 */
  significance?: AnalysisSignificanceRow[]
  /** 按笔交易加权口径（同一天命中越多权重越大） */
  signal_weighted?: AnalysisSignalWeightedRow[]
  /** 成本敏感性（0.2% / 逐行真实 / 0.4% / 0.8%） */
  cost_sensitivity?: AnalysisCostSensitivity
  /** 入场假设敏感性（信号日收盘 / 次日开盘 / 次日收盘 / 次日典型价） */
  entry?: AnalysisEntryRow[]
  /** 组合容量模拟（每日前 K 只、等权、持有 H 天） */
  portfolio?: AnalysisPortfolio
  /** 因子归因（控制市值/行业/年份后还剩多少） */
  attribution?: AnalysisAttribution
  /** 逐年超额 + Cochran's Q */
  heterogeneity?: AnalysisHeterogeneity
  /** 功效：这个样本能检出多大的超额 */
  power?: { mde_pp: number | null; n_eff?: number; days_for_2pp: number | null; effect_pp?: number }
  /** 主周期（成本/入场/组合/归因都用它） */
  primary_horizon?: number
  /** 主要结论（诚实口径） */
  conclusion?: {
    verdict: string
    best_horizon: number | null
    best_excess_pp: number | null
    worst_horizon?: number | null
    worst_excess_pp?: number | null
    up_horizons?: number[]
    down_horizons?: number[]
  }
  /** 'exec' = 次日开盘买入（默认）；'close' = 老任务/无开盘价 */
  caliber?: 'exec' | 'close'
  cost?: number
  stability?: AnalysisStability
  quality?: AnalysisQuality
  data_version?: AnalysisDataVersion
  groups: AnalysisGroupBlock[]
  arrival: AnalysisArrival
  by_board: AnalysisBreakdownRow[]
  by_year: AnalysisBreakdownRow[]
  histograms: {
    edges: number[]
    series: { horizon: number; counts: number[]; below: number; above: number }[]
  }
  density: { d0: string; hits: number }[]
  horizons: number[]
  validate_days: number
  control_hidden: boolean
}

export interface AnalysisDetail {
  run: AnalysisRunMeta
  condition: { name: string; saved_at?: string | null; request?: unknown; missing?: string }
  verdict: AnalysisVerdict | null
  horizons: number[]
}

export interface AnalysisPreview {
  days: number
  first_day: string
  last_day: string
  latest_trade_date: string
  /** 显示口径的结束日上限（可以填到最新交易日） */
  max_end_date: string
  /** 实际分析的末日（结束日往前推验证天数） */
  effective_end_date?: string
  train_days?: number
  test_days?: number
  test_first_day?: string | null
  test_last_day?: string | null
  test_effective_end_date?: string | null
  max_test_end_date?: string | null
  segments?: { kind: string; label: string; start: string; end: string; end_display?: string }[]
  /** 条件推理的切分点（后端按交易日 7:3 给出；区间太短时为 null） */
  infer_split?: { train_end: string; valid_start: string } | null
  validate_days: number
  /** 方法需要多少个交易日的前瞻行情（方法 1 = 30，方法 2 = 35） */
  forward_days?: number
  method?: string
  method_name?: string
  windows?: number[]
  horizons: number[]
  trading_days: number
  markets: ScreenMarket[]
  include_st: boolean
  sample_size: number
}

export interface AnalysisCreateBody {
  preset: string
  /** 统计分析方法 id（只有 stat_v3，保留字段是为了兼容） */
  method?: string
  start_date: string
  end_date?: string | null
  /** 测试段（可选）：只做验算，不参与任何挑选 */
  test_start_date?: string | null
  test_end_date?: string | null
  /** 条件推理任务沿用同一套字段名（历史记录混排时取这两段） */
  train_start?: string
  train_end?: string
  valid_start?: string
  valid_end?: string
  validate_days?: number
  markets?: ScreenMarket[]
  include_st?: boolean
  sample_size?: number
}

/** 一个统计分析方法的说明（后端 /analysis/methods） */
export interface AnalysisMethodSpec {
  id: string
  name: string
  version: string
  summary: string
  forward_days: number
  windows: number[]
  targets: number[]
  params: { key: string; label: string; kind: string; default: unknown; hint: string;
    min: number | null; max: number | null; choices: string[] }[]
  outputs: string[]
  caliber: string
  entry: string
  default?: boolean
}

/** 统一输出信封里的一列 */
export interface AnalysisTableColumn {
  key: string
  label: string
  kind: 'text' | 'int' | 'number' | 'percent' | 'pp' | 'money' | 'bool'
  hint?: string
  width?: number | null
}

export interface AnalysisTable {
  key: string
  title: string
  hint: string
  columns: AnalysisTableColumn[]
  rows: Record<string, unknown>[]
  total_rows: number
  sort: { key: string | null; order: string } | null
}

export interface AnalysisHeadline {
  verdict: 'usable' | 'worse' | 'mixed' | 'no_edge' | 'insufficient' | 'unrated'
  title: string
  detail: string
  metrics: { key: string; label: string; value: unknown; unit: string; hint: string }[]
}

export interface AnalysisArtifact {
  name: string
  kind: 'csv' | 'md' | 'xlsx' | 'zip'
  size: number
  label: string
  url: string
}

/** 所有统计方法共用的报告信封（2026-10-23 起） */
export interface AnalysisStandardReport {
  schema_version: string
  method: AnalysisMethodSpec
  parameters: Record<string, unknown>
  headline: AnalysisHeadline
  tables: AnalysisTable[]
  artifacts: AnalysisArtifact[]
  data_quality: Record<string, unknown> & { rows?: unknown; notes?: string[] }
  notes: string[]
  generated_at: string
}

export interface AnalysisResultEnvelope {
  run: AnalysisRunMeta
  counts: { signals: number; hits: number; control: number; days: number }
  result: AnalysisStandardReport
}

export function getAnalysisMethods(): Promise<AnalysisMethodSpec[]> {
  return fetchAPI<{ items: AnalysisMethodSpec[]; default: string }>(
    '/stocks/analysis/methods',
    { timeoutMs: 15000 },
  ).then(data => data?.items ?? [])
}

/** 统一结果（方法 1 与 2 同构），方法 2 的唯一读法 */
export function getAnalysisResult(runId: string): Promise<AnalysisResultEnvelope> {
  return fetchAPI<AnalysisResultEnvelope>(`/stocks/analysis/runs/${runId}/result`, {
    timeoutMs: 180000,
  })
}

/** 下载任意产物（CSV / report.md / xlsx）：不能用 fetchAPI（它按 JSON 解析） */
export async function downloadAnalysisArtifact(runId: string, name: string): Promise<void> {
  const token = getToken()
  const response = await fetch(
    `/api/stocks/analysis/runs/${runId}/artifacts/${encodeURIComponent(name)}`,
    { headers: token ? { Authorization: `Bearer ${token}` } : undefined },
  )
  if (!response.ok) {
    throw new Error(`下载失败（HTTP ${response.status}）`)
  }
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = name
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

export function previewAnalysis(body: AnalysisCreateBody): Promise<AnalysisPreview> {
  return fetchAPI<AnalysisPreview>('/stocks/analysis/preview', {
    method: 'POST',
    body: JSON.stringify(body),
    timeoutMs: 20000,
  })
}

export async function createAnalysis(body: AnalysisCreateBody): Promise<AnalysisRunMeta> {
  const data = await fetchAPI<{ item: AnalysisRunMeta }>('/stocks/analysis/runs', {
    method: 'POST',
    body: JSON.stringify(body),
    timeoutMs: 30000,
  })
  return data.item
}

/** 历史记录：分析与条件推理混排，带两个评分 */
export async function listAnalysisHistory(limit = 100): Promise<AnalysisRunMeta[]> {
  const data = await fetchAPI<{ items: AnalysisRunMeta[] }>(
    `/stocks/analysis/history?limit=${limit}`,
    { timeoutMs: 20000 },
  )
  return data?.items ?? []
}

export async function listAnalysisRuns(preset?: string): Promise<AnalysisRunMeta[]> {
  const query = preset ? `?preset=${encodeURIComponent(preset)}` : ''
  const data = await fetchAPI<{ items: AnalysisRunMeta[] }>(`/stocks/analysis/runs${query}`)
  return data?.items ?? []
}

export async function getAnalysisRun(runId: string): Promise<AnalysisRunMeta> {
  const data = await fetchAPI<{ item: AnalysisRunMeta }>(`/stocks/analysis/runs/${runId}`)
  return data.item
}

export async function stopAnalysisRun(runId: string): Promise<AnalysisRunMeta> {
  const data = await fetchAPI<{ item: AnalysisRunMeta }>(`/stocks/analysis/runs/${runId}/stop`, {
    method: 'POST',
  })
  return data.item
}

export async function resumeAnalysisRun(runId: string): Promise<AnalysisRunMeta> {
  const data = await fetchAPI<{ item: AnalysisRunMeta }>(`/stocks/analysis/runs/${runId}/resume`, {
    method: 'POST',
  })
  return data.item
}

export function getAnalysisReport(runId: string): Promise<AnalysisReport> {
  // 首次读报告要把成本敏感性/入场/组合/归因/体检全算一遍（大任务约 60 秒），
  // 之后走 signals.db 里的 report_cache，0.2 秒返回。超时给足，否则第一次必红。
  return fetchAPI<AnalysisReport>(`/stocks/analysis/runs/${runId}/report`, { timeoutMs: 180000 })
}

export function getAnalysisDetail(runId: string): Promise<AnalysisDetail> {
  return fetchAPI<AnalysisDetail>(`/stocks/analysis/runs/${runId}/detail`, { timeoutMs: 20000 })
}

export async function deleteAnalysisRun(runId: string): Promise<void> {
  await fetchAPI(`/stocks/analysis/runs/${runId}`, { method: 'DELETE' })
}

export async function recomputeAnalysisRun(runId: string): Promise<AnalysisRunMeta> {
  const data = await fetchAPI<{ run: AnalysisRunMeta }>(`/stocks/analysis/runs/${runId}/recompute`, {
    method: 'POST',
    timeoutMs: 120000,
  })
  return data.run
}

export interface StockQuery {
  offset?: number
  limit?: number
  sort?: string
  order?: 'asc' | 'desc'
  board?: string
  minSamples?: number
  q?: string
  sufficientOnly?: boolean
}

export async function getAnalysisStocks(
  runId: string,
  query: StockQuery = {},
): Promise<{ total: number; items: AnalysisStockRow[] }> {
  const params = new URLSearchParams()
  params.set('offset', String(query.offset ?? 0))
  params.set('limit', String(query.limit ?? 50))
  params.set('sort', query.sort ?? 'win10')
  params.set('order', query.order ?? 'desc')
  if (query.board) params.set('board', query.board)
  if (query.minSamples) params.set('min_samples', String(query.minSamples))
  if (query.q) params.set('q', query.q)
  if (query.sufficientOnly) params.set('sufficient_only', 'true')
  const data = await fetchAPI<{ total: number; items: AnalysisStockRow[] }>(
    `/stocks/analysis/runs/${runId}/stocks?${params.toString()}`,
  )
  return { total: data.total ?? 0, items: data.items ?? [] }
}

export interface AnalysisSignalRow {
  d0: string
  d0_close: number | null
  avail: number
  returns: (number | null)[]
}

export function getAnalysisSignals(runId: string, code: string): Promise<AnalysisSignalRow[]> {
  return fetchAPI<{ items: AnalysisSignalRow[] }>(
    `/stocks/analysis/runs/${runId}/signals?code=${encodeURIComponent(code)}`,
  ).then(data => data.items ?? [])
}

/**
 * 下载 Excel。不能用 ``fetchAPI``（它按 JSON 解析），所以自己带 Bearer 取 blob。
 * 鉴权走应用登录的 token，不靠 cookie。
 */
export async function downloadAnalysisExcel(runId: string, filename: string): Promise<void> {
  const token = getToken()
  const response = await fetch(`/api/stocks/analysis/runs/${runId}/excel`, {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  })
  if (!response.ok) {
    throw new Error(`下载失败（HTTP ${response.status}）`)
  }
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return '—'
  const total = Math.max(0, Math.round(seconds))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const rest = total % 60
  if (hours > 0) return `${hours} 小时 ${minutes} 分`
  if (minutes > 0) return `${minutes} 分 ${rest} 秒`
  return `${rest} 秒`
}

/** 消融 / 参数扰动（后台跑，前端轮询） */
export function getAnalysisAblation(runId: string): Promise<AnalysisAblation> {
  return fetchAPI<AnalysisAblation>(`/stocks/analysis/runs/${runId}/ablation`, { timeoutMs: 15000 })
}

export function startAnalysisAblation(
  runId: string,
  options?: { sampleDays?: number; horizon?: number },
): Promise<AnalysisAblation> {
  const params = new URLSearchParams()
  if (options?.sampleDays) params.set('sample_days', String(options.sampleDays))
  if (options?.horizon) params.set('horizon', String(options.horizon))
  const query = params.size > 0 ? `?${params.toString()}` : ''
  return fetchAPI<AnalysisAblation>(`/stocks/analysis/runs/${runId}/ablation${query}`, {
    method: 'POST',
    timeoutMs: 20000,
  })
}

/** 跨条件排行榜（同一口径，含选择偏差提示） */
export function getAnalysisLeaderboard(limit = 40): Promise<AnalysisLeaderboard> {
  return fetchAPI<AnalysisLeaderboard>(`/stocks/analysis/leaderboard?limit=${limit}`, { timeoutMs: 30000 })
}
