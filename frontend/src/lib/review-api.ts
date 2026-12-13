/**
 * 「大盘复盘」接口（``/api/stocks/review/*``）。
 *
 * 每天 19:00（交易日）由后端生成一份，**冻结快照**：之后再打开看到的永远是那天的数，
 * 重跑会新增一份、不覆盖。页面左侧是每日列表，右侧是选中那天的详情。
 *
 * 三种「没有数据」的状态要分开处理，不能混成一句「加载失败」：
 * - ``status = 'failed'``：这天生成失败，页面显示原因 + 「重跑这一天」；
 * - ``kind = 'skeleton'``：回补的历史日只有数字骨架，没有 AI 叙述；
 * - 列表里根本没有这天：19:00 还没跑到，或那天不是交易日。
 */
import { fetchAPI } from '@panwatch/api'

export interface ReviewSentiment {
  score?: number | null
  label?: string | null
  parts?: Record<string, number | null>
}

export interface ReviewBreadth {
  total?: number | null
  up?: number | null
  down?: number | null
  flat?: number | null
  up_ratio?: number | null
  limit_up?: number | null
  limit_down?: number | null
  broken?: number | null
  broken_rate?: number | null
  st_count?: number | null
}

export interface ReviewIndex {
  code: string
  name: string
  open?: number | null
  close?: number | null
  change_pct?: number | null
  high?: number | null
  low?: number | null
  /** 振幅 =（最高-最低）/ 昨收，后端算好（「二、指数结构」表用） */
  amplitude?: number | null
  /** 该指数当日成交额，单位亿元（index_daily.amount 是元，后端除以 1e8） */
  amount_yi?: number | null
  /** library = 库内收盘；tencent = 库里当日缺失时的腾讯备用源 */
  source?: 'library' | 'tencent' | string | null
}

export interface ReviewSectorItem {
  code?: string | null
  name: string
  change_pct: number
}

export interface ReviewSectorBlock {
  total?: number
  top?: ReviewSectorItem[]
  bottom?: ReviewSectorItem[]
}

export interface ReviewSectors {
  available?: boolean
  reason?: string | null
  asof?: string | null
  industry?: ReviewSectorBlock | null
  concept?: ReviewSectorBlock | null
}

export interface ReviewStructured {
  trade_date?: string
  indices?: ReviewIndex[]
  /**
   * 指数来源：library（库内收盘）/ tencent（库里当日指数还没入库时的备用源）。
   * 页面必须标出来 —— 备用源是行情快照，和「收盘价入库」不是同一件事。
   */
  indices_source?: 'library' | 'tencent' | string | null
  breadth?: ReviewBreadth
  turnover?: { amount_yi?: number | null; prev_amount_yi?: number | null; change_pct?: number | null }
  sentiment?: ReviewSentiment
  sectors?: ReviewSectors
  ladder?: { max_streak?: number; buckets?: Array<{ streak: number; count: number }> }
}

export interface ReviewNarrative {
  headline?: string | null
  summary?: string | null
  rotation?: string | null
  risk?: string | null
  plan?: string[]
  invalidators?: string[]
}

export interface ReviewSummaryItem {
  id: number
  trade_date: string
  status: 'running' | 'done' | 'failed'
  kind?: 'ai' | 'skeleton'
  created_at?: string | null
  finished_at?: string | null
  model_used?: string | null
  error?: string | null
  sentiment?: number | null
  sentiment_label?: string | null
  headline?: string | null
  has_narrative?: boolean
  breadth?: ReviewBreadth | null
  index_main?: number | null
  ai_error?: string | null
}

export interface ReviewDetail extends ReviewSummaryItem {
  payload?: {
    trade_date?: string
    structured?: ReviewStructured
    narrative?: ReviewNarrative | null
    numbers_dropped?: Record<string, string[]>
    ai_error?: string | null
    kind?: string
  } | null
  summary?: ReviewSummaryItem
}

export interface ReviewListResponse {
  items: ReviewSummaryItem[]
  count: number
}

export async function getReviewList(limit = 90): Promise<ReviewListResponse> {
  return fetchAPI<ReviewListResponse>(`/stocks/review/list?limit=${limit}`)
}

export async function getReviewDetail(id: number): Promise<ReviewDetail> {
  return fetchAPI<ReviewDetail>(`/stocks/review/${id}`)
}

export async function getReviewLatest(): Promise<ReviewDetail> {
  return fetchAPI<ReviewDetail>('/stocks/review/latest')
}

export async function runReview(date?: string): Promise<{ id: number; trade_date: string; status: string }> {
  return fetchAPI('/stocks/review/run', {
    method: 'POST',
    body: JSON.stringify(date ? { date } : {}),
  })
}

export const REVIEW_PATH = '/review'

/** 新窗口打开大盘复盘（无返回导航）。 */
export function openReviewWindow() {
  window.open(REVIEW_PATH, '_blank', 'noopener,noreferrer')
}
