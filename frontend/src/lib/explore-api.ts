/**
 * 「条件探索」接口（`/api/stocks/screen/explore/*`）。
 *
 * 和旧「条件分析」最大的区别：**没有任务 id**。总共只有一条任务 —— 开始搜索 /
 * 停止搜索，`status` 永远返回最近一条会话，历史是「搜过的条件」而不是「跑过的任务」。
 *
 * 一个必须区分的状态：`running = true` 但 `current_name` 为空，表示进程刚起、还在载入
 * 行情面板（约 3-5 分钟）。这不是卡死，页面要写「正在载入面板」而不是「计算中」。
 *
 * 路径前缀注意：`fetchAPI` 内部已经拼了 `/api`，所以这里全部写 `/stocks/...`。
 * 2026-12-01 这里四个函数都误写成 `/api/stocks/...`，实际请求变成 `/api/api/...`：
 * GET 会被 SPA 回退成 index.html（200 但不是 JSON → 页面报「读取失败: HTTP 200」），
 * POST 落到 nginx 的静态文件上返回 405（页面报「启动失败: Method Not Allowed」）。
 */
import { fetchAPI } from '@panwatch/api'
import type { GroupNode } from './screen-rule'

export interface ExploreStatus {
  id: number | null
  running: boolean
  status?: string
  base_name?: string | null
  start_date?: string | null
  end_date?: string | null
  searched?: number
  kept?: number
  /** 当前正在计算分数的那条条件（用户明确要求显示在按钮下方） */
  current_name?: string | null
  current_score?: number | null
  /** 正在算的那条条件的规则（用于「条件预览」，用户 2026-12-03 第 4 条） */
  current_rule?: GroupNode | null
  /** 这次变异的说明，例如「阈值 vol_ratio_single.window: 4 → 3」 */
  current_op?: string | null
  message?: string | null
  started_at?: string | null
  updated_at?: string | null
  stopped_at?: string | null
}

export interface ExploreHistoryItem {
  id: number
  session_id: number
  name: string
  parent?: string | null
  op?: string | null
  /**
   * 条件树 + 三个执行口径（用户 2026-12-03：名字列 tooltip = 规则预览）。
   *
   * 后端不拼文案：条件的中文描述只有一处（前端的 `formatRule`），后端再写一份
   * 必然分叉。口径值（30 / 四个市场 / 是否含 ST）由后端给，前端不许自己写死。
   */
  rule?: GroupNode | null
  trading_days?: number | null
  markets?: string[] | null
  include_st?: boolean | null
  score?: number | null
  /** 胜率百分数（60 = 60%） */
  prob?: number | null
  avg_win?: number | null
  avg_loss?: number | null
  expectancy?: number | null
  n_signals?: number | null
  kept: boolean
  reason?: string | null
  created_at?: string | null
}

export interface ExploreHistoryPage {
  page: number
  size: number
  total: number
  items: ExploreHistoryItem[]
}

export async function getExploreStatus(): Promise<ExploreStatus> {
  return fetchAPI<ExploreStatus>('/stocks/screen/explore/status')
}

export async function startExplore(payload: {
  base_name?: string | null
  start_date: string
  tier?: string | null
  end_date?: string | null
}): Promise<{ id: number; status: string }> {
  return fetchAPI('/stocks/screen/explore/start', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function stopExplore(): Promise<{ id: number; status: string }> {
  return fetchAPI('/stocks/screen/explore/stop', { method: 'POST' })
}

/**
 * 继续上一次被中断的搜索（服务重启 / 进程被杀之后）。
 *
 * 与「开始搜索」的区别：不新建会话，**从断点接着算** —— 已经算过的候选不会重算
 * （断点来自 screen_explore_log）。用户 2026-12-03 第 3 条。
 */
export async function resumeExplore(
  sessionId?: number | null,
): Promise<{ id: number; status: string; searched?: number; kept?: number }> {
  const query = sessionId ? `?session_id=${sessionId}` : ''
  return fetchAPI(`/stocks/screen/explore/resume${query}`, { method: 'POST' })
}

export async function getExploreHistory(
  page: number,
  size: number,
  sort?: string | null,
  order: 'asc' | 'desc' = 'desc',
): Promise<ExploreHistoryPage> {
  const params = new URLSearchParams({ page: String(page), size: String(size) })
  // 不带 sort = 后端默认（新的在上）。带上才追加，避免默认请求里出现无意义的空参数。
  if (sort) {
    params.set('sort', sort)
    params.set('order', order)
  }
  return fetchAPI<ExploreHistoryPage>(`/stocks/screen/explore/history?${params.toString()}`)
}

/**
 * 把历史条件里的一条保存成正式选股条件（页面「保存」按钮）。
 * 分数与四个描述量照搬后端那行，不重算；同名已存在时后端回 409。
 */
export async function saveExploreHistory(logId: number): Promise<{ name: string; score?: number | null }> {
  return fetchAPI(`/stocks/screen/explore/history/${logId}/save`, { method: 'POST' })
}

/** 条件探索独立页的地址（新窗口打开，不带任何参数）。 */
export function explorePath(): string {
  return '/explore'
}

/** 新窗口打开条件探索页（无导航、无返回按钮）。 */
export function openExploreWindow(): void {
  window.open(explorePath(), '_blank', 'noopener,noreferrer')
}
