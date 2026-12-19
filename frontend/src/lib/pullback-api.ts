/**
 * 「回踩买点」接口（`/api/stocks/pullback/*`）。与股票推荐同一套形状（dates / day / run）。
 *
 * 路径前缀注意：`fetchAPI` 内部已经拼了 `/api`，所以这里全部写 `/stocks/...`。
 */
import { fetchAPI } from '@panwatch/api'
import type { GroupNode } from './screen-rule'

export interface PullbackDateItem {
  pb_date: string
  total: number
  avg_score?: number | null
}

export interface PullbackRun {
  id: number
  pb_date: string
  status: 'running' | 'done' | 'failed'
  started_at?: string | null
  finished_at?: string | null
  candidates?: number | null
  picked?: number | null
  message?: string | null
}

export interface PullbackItem {
  symbol: string
  name?: string | null
  start_date?: string | null
  start_open?: number | null
  pullback_low?: number | null
  pullback_days?: number | null
  vol_ratio?: number | null
  signal?: string | null
  entry_price?: number | null
  stop_price?: number | null
  resist_price?: number | null
  analog_score?: number | null
  analog_prob?: number | null
  analog_samples?: number | null
  analog_rule?: {
    trading_days: number
    markets: string[]
    include_st: boolean
    rule: GroupNode
  } | null
  created_at?: string | null
}

export interface PullbackDay {
  pb_date: string | null
  items: PullbackItem[]
  run: PullbackRun | null
}

export async function getPullbackDates(limit = 120): Promise<{ items: PullbackDateItem[] }> {
  return fetchAPI(`/stocks/pullback/dates?limit=${limit}`)
}

export async function getPullbackDay(date?: string): Promise<PullbackDay> {
  const query = date ? `?date=${encodeURIComponent(date)}` : ''
  return fetchAPI(`/stocks/pullback/day${query}`)
}

export async function runPullback(date?: string, window = 30): Promise<{
  date: string
  started: boolean
  pid?: number
  reason?: string
}> {
  return fetchAPI('/stocks/pullback/run', {
    method: 'POST',
    body: JSON.stringify({ date: date ?? null, window }),
  })
}

/** 打开 /pullback 新窗口（分析页那颗按钮用，只开窗不发请求）。 */
export function openPullbackWindow(): void {
  window.open('/pullback', '_blank', 'noopener,noreferrer')
}
