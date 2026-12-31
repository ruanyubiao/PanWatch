/**
 * 「回避股票」接口（`/api/stocks/avoid/*`）。
 *
 * 路径前缀注意：`fetchAPI` 内部已经拼了 `/api`，所以这里全部写 `/stocks/...`。
 */
import { fetchAPI } from '@panwatch/api'

export interface AvoidDateItem {
  avoid_date: string
  total: number
  avg_prob?: number | null
  avg_score?: number | null
}

export interface AvoidRun {
  id: number
  avoid_date: string
  status: 'running' | 'done' | 'failed'
  started_at?: string | null
  finished_at?: string | null
  candidates?: number | null
  picked?: number | null
  message?: string | null
}

export interface AvoidItem {
  symbol: string
  name?: string | null
  conditions?: string[] | null
  cond_count?: number | null
  fail_prob?: number | null
  fail_score?: number | null
  fail_samples?: number | null
  pred_rank?: number | null
  pred_percentile?: number | null
  entry_price?: number | null
  stop_price?: number | null
  resist_price?: number | null
  created_at?: string | null
}

export interface AvoidDay {
  avoid_date: string | null
  items: AvoidItem[]
  run: AvoidRun | null
  hit_counts?: Record<string, number> | null
}

export interface AvoidConditionItem {
  key: string
  label: string
  description?: string | null
  prob?: number | null
  fail_rate?: number | null
  expectancy?: number | null
  score?: number | null
  signals?: number | null
  hits?: number | null
  computed_at?: string | null
}

export interface AvoidConditions {
  avoid_date: string | null
  items: AvoidConditionItem[]
}

export async function getAvoidDates(limit = 120): Promise<{ items: AvoidDateItem[] }> {
  return fetchAPI(`/stocks/avoid/dates?limit=${limit}`)
}

export async function getAvoidDay(date?: string): Promise<AvoidDay> {
  const query = date ? `?date=${encodeURIComponent(date)}` : ''
  return fetchAPI(`/stocks/avoid/day${query}`)
}

export async function getAvoidConditions(date?: string): Promise<AvoidConditions> {
  const query = date ? `?date=${encodeURIComponent(date)}` : ''
  return fetchAPI(`/stocks/avoid/conditions${query}`)
}

export async function runAvoid(date?: string, window = 30): Promise<{
  date: string
  started: boolean
  pid?: number
  reason?: string
}> {
  return fetchAPI('/stocks/avoid/run', {
    method: 'POST',
    body: JSON.stringify({ date: date ?? null, window }),
  })
}
