/**
 * 「大涨数据」接口（`/api/stocks/rally/*`）。
 *
 * 路径前缀注意：`fetchAPI` 内部已经拼了 `/api`，所以这里全部写 `/stocks/...`。
 * （写成 `/api/stocks/...` 会让 GET 被 SPA 回退成 index.html，页面报
 * 「读取失败: HTTP 200」—— 条件探索踩过这个坑，见 lib/pick-api.ts 的注释。）
 */
import { fetchAPI } from '@panwatch/api'

export interface RallyItem {
  id: number
  symbol: string
  code: string
  name: string
  start_date: string
  peak_date: string
  days: number
  days_to_50: number | null
  pre_dd_pct: number | null
  dd_bucket: 'deep' | 'mid' | 'shallow' | null
  max_dd_pct: number | null
  buyable: boolean | null
  halt_days: number | null
  gain_pct: number | null
  max_gain_pct: number | null
  tier: string | null
  cap_yi: number | null
  status: 'pending' | 'done' | 'failed'
  score: number | null
  prob: number | null
  avg_win: number | null
  avg_loss: number | null
  expectancy: number | null
  samples: number | null
  message: string | null
  scored_at: string | null
}

export interface RallyDetail extends RallyItem {
  condition: unknown | null
  window_days: number | null
}

export interface RallyList {
  items: RallyItem[]
  total: number
  page: number
  size: number
  pages: number
}

export interface RallyStats {
  total: number
  scored: number
  failed: number
  tiers: { tier: string | null; count: number }[]
  buckets?: { bucket: 'deep' | 'mid' | 'shallow' | 'unknown'; count: number }[]
}

export interface RallyQuery {
  page?: number
  size?: number
  sort?: string
  order?: 'asc' | 'desc'
  tier?: string | null
  min_gain?: number | null
  max_gain?: number | null
  date_from?: string | null
  date_to?: string | null
  status?: 'scored' | 'pending' | null
  max_d50?: number | null
  buyable?: boolean
  dd?: 'deep' | 'mid' | 'shallow' | 'unknown' | null
}

function query(params: Record<string, unknown>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === '') continue
    search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export function listRally(options: RallyQuery = {}): Promise<RallyList> {
  return fetchAPI(`/stocks/rally${query({ size: 50, ...options })}`) as Promise<RallyList>
}

export function getRally(id: number): Promise<RallyDetail> {
  return fetchAPI(`/stocks/rally/${id}`) as Promise<RallyDetail>
}

export function scoreRally(id: number): Promise<{ id: number; pid: number; started: boolean }> {
  return fetchAPI(`/stocks/rally/${id}/score`, { method: 'POST' }) as Promise<{
    id: number
    pid: number
    started: boolean
  }>
}

export function rallyStats(): Promise<RallyStats> {
  return fetchAPI('/stocks/rally/stats') as Promise<RallyStats>
}

export const openRallyWindow = (): void => {
  window.open('/rally', '_blank', 'noopener,noreferrer')
}
