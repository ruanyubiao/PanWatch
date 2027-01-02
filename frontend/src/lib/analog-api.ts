/**
 * 「历史曲线对照」接口（`/api/stocks/analog/*`）。
 *
 * 路径前缀注意：`fetchAPI` 内部已经拼了 `/api`，所以这里全部写 `/stocks/...`。
 * 2026-12-01 条件探索就栽在这一条上：写成 `/api/stocks/...` 之后 GET 被 SPA
 * 回退成 index.html（200 但不是 JSON → 页面报「读取失败: HTTP 200」）、
 * POST 落到 nginx 静态文件返回 405。同一个坑不要再踩第二次。
 */
import { fetchAPI } from '@panwatch/api'
import type { GroupNode } from './screen-rule'
import { bareCode } from './symbol-code'

/** 与后端 `store.STATUS_*` 一致 */
export type AnalogStatus = 'queued' | 'running' | 'done' | 'failed' | 'stopped'

export interface AnalogSnapshots {
  score?: number | null
  win_rate?: number | null
  avg_win?: number | null
  avg_loss?: number | null
  expectancy?: number | null
  signals?: number | null
}

export interface AnalogRun extends AnalogSnapshots {
  id: number
  symbol: string
  code: string
  name?: string | null
  window: number
  asof?: string | null
  status: AnalogStatus
  message?: string | null
  /** 生成的条件（整份 ScreenRequest，页面用 formatRule 渲染） */
  request?: {
    trading_days: number
    markets: string[]
    include_st: boolean
    rule: GroupNode
  } | null
  saved_name?: string | null
  trade_days?: number | null
  eval_days?: number | null
  start_date?: string | null
  end_date?: string | null
  created_at?: string | null
  finished_at?: string | null
  result?: Record<string, unknown> | null
}

export interface AnalogItem extends AnalogRun {
  /** 生成时各维度的实测值（页面用来解释阈值，不参与计算） */
  values?: Record<string, number>
  skipped?: string[]
}

/** 相似 K 线的一条命中（形状相似的历史窗口，用户 2026-12-16 第 2 条） */
export interface AnalogSimilarItem {
  symbol: string
  code: string
  name?: string | null
  /** 命中窗口的最后一个交易日 */
  date: string
  sim: number
  corr_p?: number
  corr_v?: number
  /** 形态相关：实体 / 上影线 / 下影线三份相关的平均（用户 2026-12-18 第 3 条） */
  corr_s?: number
  /** 10 日曲线（画图用）：价格是相对首日的百分比，量是相对首日的倍数，
   *  形态三份是占振幅的比例 0~1（和 = 1） */
  price: number[]
  volume: number[]
  body: number[]
  upper: number[]
  lower: number[]
}

/** 目标票自己的 10 日曲线（列表上方画图用） */
export interface AnalogTargetCurve {
  date: string
  start: string
  price: number[]
  volume: number[]
  body: number[]
  upper: number[]
  lower: number[]
}

/** 生成条件并排一次回放。已有一条在跑时后端回 429。 */
export async function startAnalog(
  symbol: string,
  window: number,
  asof?: string | null,
): Promise<{ item: AnalogItem }> {
  const body: Record<string, unknown> = { symbol, window }
  if (asof) body.asof = asof
  return fetchAPI('/stocks/analog/start', {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

/** 轮询状态。`runId` 优先；只给代码时取这只票最近一次。 */
export async function getAnalogStatus(
  params: { runId?: number | null; symbol?: string | null },
): Promise<{ run: AnalogRun | null }> {
  const query = new URLSearchParams()
  if (params.runId) query.set('run_id', String(params.runId))
  else if (params.symbol) query.set('symbol', params.symbol)
  return fetchAPI<{ run: AnalogRun | null }>(`/stocks/analog/status?${query.toString()}`)
}

/** 这只票跑过的所有对照（新→旧）。页面左栏列表用。 */
export interface AnalogRunBrief {
  id: number
  name?: string | null
  asof?: string | null
  window: number
  window_start?: string | null
  status: AnalogStatus
  score?: number | null
  win_rate?: number | null
  signals?: number | null
  saved_name?: string | null
  created_at?: string | null
}

export async function getAnalogRuns(
  symbol: string,
  limit = 60,
): Promise<{ symbol: string; items: AnalogRunBrief[] }> {
  const query = new URLSearchParams({ symbol, limit: String(limit) })
  return fetchAPI<{ symbol: string; items: AnalogRunBrief[] }>(
    `/stocks/analog/runs?${query.toString()}`,
  )
}

/** 停止。已经跑完的不报错，原样返回那一行。 */
export async function stopAnalog(runId: number): Promise<{ run: AnalogRun }> {
  return fetchAPI('/stocks/analog/stop', {
    method: 'POST',
    body: JSON.stringify({ run_id: runId }),
  })
}

/** 存成正式条件，名字 = 代码_交易日（后端拼，前端不猜）。 */
export async function saveAnalog(runId: number): Promise<{ name: string }> {
  return fetchAPI('/stocks/analog/save', {
    method: 'POST',
    body: JSON.stringify({ run_id: runId }),
  })
}

/** 独立页地址：只带代码（名称由页面自己取）。地址里用纯数字（用户 2026-12-18 第 1 条）。 */
export function analogPath(symbol: string): string {
  return `/analog/${encodeURIComponent(bareCode(symbol) || symbol)}`
}

/** 新窗口打开（无导航、无返回按钮）。 */
export function openAnalogWindow(symbol: string): void {
  window.open(analogPath(symbol), '_blank', 'noopener,noreferrer')
}
