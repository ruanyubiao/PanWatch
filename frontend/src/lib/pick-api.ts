/**
 * 「股票推荐」接口（`/api/stocks/pick/*`）。
 *
 * 路径前缀注意：`fetchAPI` 内部已经拼了 `/api`，所以这里全部写 `/stocks/...`。
 * 2026-12-01 条件探索就栽在这一条上（写成 `/api/stocks/...` → GET 被 SPA 回退成
 * index.html，页面报「读取失败: HTTP 200」；POST 落到 nginx 静态文件返回 405）。
 */
import { fetchAPI } from '@panwatch/api'
import type { GroupNode } from './screen-rule'

export interface PickDateItem {
  pick_date: string
  total: number
  avg_score?: number | null
}

export interface PickRun {
  id: number
  pick_date: string
  status: 'running' | 'done' | 'failed'
  started_at?: string | null
  finished_at?: string | null
  candidates?: number | null
  picked?: number | null
  message?: string | null
}

export interface PickItem {
  symbol: string
  name?: string | null
  conditions?: string[] | null
  cond_count?: number | null
  pred_rank?: number | null
  pred_percentile?: number | null
  analog_score?: number | null
  analog_prob?: number | null
  analog_samples?: number | null
  entry_price?: number | null
  stop_price?: number | null
  resist_price?: number | null
  analog_rule?: {
    trading_days: number
    markets: string[]
    include_st: boolean
    rule: GroupNode
  } | null
  created_at?: string | null
}

export interface PickDay {
  pick_date: string | null
  items: PickItem[]
  run: PickRun | null
}

export async function getPickDates(limit = 120): Promise<{ items: PickDateItem[] }> {
  return fetchAPI(`/stocks/pick/dates?limit=${limit}`)
}

export async function getPickDay(date?: string): Promise<PickDay> {
  const query = date ? `?date=${encodeURIComponent(date)}` : ''
  return fetchAPI(`/stocks/pick/day${query}`)
}

export async function runPick(date?: string, window = 30): Promise<{
  date: string
  started: boolean
  pid?: number
  reason?: string
}> {
  return fetchAPI('/stocks/pick/run', {
    method: 'POST',
    body: JSON.stringify({ date: date ?? null, window }),
  })
}

/** 打开 /pick 新窗口（分析页那颗按钮用，只开窗不发请求）。 */
export function openPickWindow(): void {
  window.open('/pick', '_blank', 'noopener,noreferrer')
}
