/**
 * fork：「股票推荐」「回踩买点」「模型预测」三个选股页共用的**操作列**（按钮集合与
 * 分析页一致，用户 2026-12-20 第 3 条）。
 *
 * 分析页那一列是 9 颗（顺序不变）：
 *   1. K线指标（BarChart3）
 *   2. 价格提醒（StockPriceAlertPanel 的 icon 模式）
 *   3. 相关资讯（Newspaper）
 *   4. 深度分析（Brain，TradingAgents 弹窗）
 *   5. 深度分析2（Dsa2Button，新窗口）
 *   6. 历史曲线对照（AnalogButton，新窗口）
 *   7. 详情（ExternalLink，StockInsightModal）
 *   8. 监控 Agent（A 字形，Agent 配置弹窗）
 *   9. 关注 / 取消关注（+ / X）
 *
 * 为什么用「Provider + 行内只有按钮」：
 * --------------------------------
 * 「模型预测」一次最多列 500 行，如果每一行都挂 5 个弹窗（Radix Dialog + 表单），
 * 一进页面就是几千个组件实例。所以弹窗、自选列表、Agent 配置都收在
 * ``ForkStockActionsProvider`` 里各留一份，行里的 ``ForkStockActions`` 只画按钮，
 * 点击时把「要处理哪只票」写进 Provider。
 *
 * 自选列表（有没有关注 / 自选 id）在 Provider 里取一次 ``GET /stocks``：
 * 关注 = POST /stocks，取消关注 = DELETE /stocks/{id}（后端会拒绝仍有持仓的标的，
 * 这里把后端的报错原样 toast 出来，不自己再猜一遍）。
 *
 * 北交所：深度分析2 / 历史曲线对照两颗粒子自己会返回 null（与按钮同源），
 * 其余按钮照画（它们是通用入口）。
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import {
  BarChart3,
  Bell,
  Brain,
  Clock,
  Cpu,
  ExternalLink,
  Loader2,
  Newspaper,
  Play,
  Plus,
  RefreshCw,
  X,
  AlertTriangle,
} from 'lucide-react'
import { fetchAPI, stocksApi, type AIService, type NotifyChannel, type StockItem } from '@panwatch/api'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Badge } from '@panwatch/base-ui/components/ui/badge'
import { Switch } from '@panwatch/base-ui/components/ui/switch'
import { Select, SelectTrigger, SelectValue, SelectContent, SelectGroup, SelectLabel, SelectItem } from '@panwatch/base-ui/components/ui/select'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@panwatch/base-ui/components/ui/dialog'
import { useToast } from '@panwatch/base-ui/components/ui/toast'
import { browserTimezone } from '@panwatch/base-ui'
import { useTranslation } from 'react-i18next'
import StockInsightModal from '@panwatch/biz-ui/components/stock-insight-modal'
import { DeepAnalysisModal } from '@panwatch/biz-ui/components/deep-analysis-modal'
import StockPriceAlertPanel from '@panwatch/biz-ui/components/stock-price-alert-panel'
import { KlineSummaryDialog } from '@panwatch/biz-ui/components/kline-summary-dialog'
import { Dsa2Button } from '@/components/fork/Dsa2Button'
import { AnalogButton } from '@/components/fork/AnalogButton'
import { localizeAgentDescription, localizeAgentName } from '@/i18n/agent-labels'
import { formatDateTime } from '@/lib/utils'
import { bareCode } from '@/lib/symbol-code'

export const FORK_ACTIONS_TEXTS_ZH = {
  klineIndicator: 'K线指标',
  relatedNews: '相关资讯',
  deepAnalysis: '深度分析(TradingAgents)',
  dsa: '深度分析2',
  analog: '历史曲线对照',
  detail: '详情',
  follow: '关注',
  unfollow: '取消关注',
  followed: (name: string) => `已关注 ${name}`,
  followFailed: (message: string) => `关注失败：${message}`,
  unfollowed: (name: string) => `已取消关注 ${name}`,
  unfollowFailed: (message: string) => `取消关注失败：${message}`,
  unfollowTitle: '取消关注',
  unfollowDesc: '取消后该股票将从关注列表移除，关联的价格提醒也会一并清理。',
  confirm: '确定',
  cancel: '取消',
  newsTitle: '相关资讯',
  newsTitleFor: (name: string) => `${name} 的相关新闻和公告`,
  newsEmpty: '这只票近 7 天没有相关新闻或公告。',
  newsFailed: (message: string) => `读取新闻失败：${message}`,
  newsCount: (n: number) => `${n} 条`,
  announcement: '公告',
  viewOriginal: '查看原文',
  refresh: '刷新',
  agentTitle: '配置监控 Agent',
  noAgents: '暂无可用 Agent',
  batch: '批量',
  single: '逐只',
  agentHint: '调度、AI模型、通知渠道请在 Agent 配置 页面统一设置',
  executionInterval: '执行间隔',
  followGlobal: '跟随全局',
  everyMinutes: (n: number) => `每 ${n} 分钟`,
  tradingHours: '交易时段',
  nextRunPreview: '未来触发时间预览',
  followGlobalShort: '跟随全局',
  systemDefault: '系统默认',
  runNow: '深度分析',
  agentRunning: (name: string) => `执行中 · ${name}`,
  agentCount: (n: number) => `${n} 个 Agent`,
  notConfigured: '未配置 Agent',
  notExecuted: '执行未通过',
  nonTradingSkipped: '当前非交易时段，已跳过执行',
  suggested: 'AI 建议关注',
  noNeedAttention: 'AI 判断无需关注',
  triggerFailed: '触发失败',
  agentFailed: (message: string) => `更新 Agent 绑定失败：${message}`,
}

/** 复制口径：与分析页一致 —— 点代码复制「代码 名称」。 */
export const COPY_CODE_TEXTS_ZH = {
  done: (text: string) => `已复制 ${text}`,
  blocked: '当前浏览器不允许剪贴板写入（请用 https 或手动选择文本）',
  failed: '复制失败，请手动选择文本',
}

export type CopyOutcome = 'copied' | 'blocked' | 'failed'

/**
 * 复制「代号 + 名称」到剪贴板。
 *
 * 不 reject：调用方只要按三种结果 toast 就行（浏览器不给剪贴板权限和写入失败是
 * 两件事，文案也不同 —— 与分析页同一口径）。
 */
export function copyStockLabel(code: string, name?: string | null): Promise<CopyOutcome> {
  const text = [bareCode(code) || code, name || ''].filter(Boolean).join(' ')
  const write = typeof navigator !== 'undefined' ? navigator.clipboard?.writeText(text) : null
  if (!write) return Promise.resolve('blocked')
  return write.then(
    () => 'copied' as const,
    () => 'failed' as const,
  )
}

interface ActionTarget {
  symbol: string
  name: string
  market: string
}

type DialogKind = 'kline' | 'news' | 'deep' | 'insight' | 'agent'

interface ForkStockActionsContextValue {
  stocks: StockItem[]
  find: (symbol: string, market?: string) => StockItem | undefined
  open: (kind: DialogKind, target: ActionTarget) => void
  follow: (target: ActionTarget) => void
  askUnfollow: (stock: StockItem) => void
  busy: Record<string, boolean>
}

const ForkStockActionsContext = createContext<ForkStockActionsContextValue | null>(null)

/** 页面自己也要开弹窗时（点「名称」弹详情）用这个；必须在 Provider 里面调用。 */
export function useForkStockActions() {
  return useContext(ForkStockActionsContext)
}

interface AgentConfig {
  name: string
  display_name?: string
  description?: string
  enabled: boolean
  schedule: string
  execution_mode: string
}

interface SchedulePreview {
  schedule: string
  timezone: string
  next_runs: string[]
}

interface NewsItem {
  source: string
  source_label: string
  external_id: string
  title: string
  publish_time: string
  symbols: string[]
  importance: number
  url: string
}

function sameCode(a: string, b: string) {
  return bareCode(a).toLowerCase() === bareCode(b).toLowerCase()
}

function AgentGlyph({ className = '' }: { className?: string }) {
  return (
    <span
      aria-hidden
      className={`inline-flex h-3 w-3 items-center justify-center text-[12px] font-bold leading-none ${className}`}
    >
      A
    </span>
  )
}

/* ------------------------------------------------------------------ *
 * 相关资讯弹窗（GET /news?hours=168&limit=50&symbols=代码）
 * ------------------------------------------------------------------ */
function StockNewsDialog({ name, symbol, onClose }: { name: string; symbol: string; onClose: () => void }) {
  const [items, setItems] = useState<NewsItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      // 用代码过滤，不要用 names：names 只认「自选里已有的名字」，不在自选池的票
      // 会被换成空 symbol 列表直接返回 []（后端 news.py 的 names 分支）。
      const params = new URLSearchParams({ hours: '168', limit: '50' })
      if (symbol) params.set('symbols', bareCode(symbol) || symbol)
      const data = await fetchAPI<NewsItem[]>(`/news?${params}`)
      setItems(Array.isArray(data) ? data : [])
    } catch (exc) {
      setError(FORK_ACTIONS_TEXTS_ZH.newsFailed((exc as Error).message))
    } finally {
      setLoading(false)
    }
  }, [symbol])

  useEffect(() => {
    void load()
  }, [load])

  return (
    <Dialog open onOpenChange={open => !open && onClose()}>
      <DialogContent className="flex max-h-[85vh] max-w-2xl flex-col" data-fork-news-dialog="1">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Newspaper className="h-5 w-5 text-blue-500" />
            {FORK_ACTIONS_TEXTS_ZH.newsTitle}
          </DialogTitle>
          <DialogDescription>{FORK_ACTIONS_TEXTS_ZH.newsTitleFor(name)}</DialogDescription>
        </DialogHeader>
        <div className="min-h-0 flex-1 space-y-2 overflow-y-auto scrollbar py-2">
          {loading ? (
            <div className="flex items-center justify-center py-10 text-xs text-muted-foreground">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              …
            </div>
          ) : error ? (
            <div className="flex items-center gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 p-2 text-xs text-rose-300">
              <AlertTriangle className="h-3.5 w-3.5" />
              {error}
            </div>
          ) : !items.length ? (
            <div className="py-10 text-center text-[13px] text-muted-foreground">
              {FORK_ACTIONS_TEXTS_ZH.newsEmpty}
            </div>
          ) : (
            items.map((item, idx) => (
              <div key={`${item.source}-${item.external_id}-${idx}`} className="rounded-lg bg-accent/30 p-3">
                <div className="mb-1.5 flex items-center gap-2">
                  <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] text-primary">
                    {item.source_label}
                  </span>
                  {item.importance >= 2 && (
                    <span className="rounded bg-rose-500/10 px-1.5 py-0.5 text-[10px] text-rose-500">
                      {FORK_ACTIONS_TEXTS_ZH.announcement}
                    </span>
                  )}
                  <span className="text-[10px] text-muted-foreground">
                    {formatDateTime(item.publish_time)}
                  </span>
                </div>
                <a
                  href={item.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="block text-[13px] font-medium text-foreground hover:text-primary"
                >
                  {item.title}
                </a>
              </div>
            ))
          )}
        </div>
        <div className="flex items-center justify-between border-t pt-2">
          <span className="text-[11px] text-muted-foreground">
            {FORK_ACTIONS_TEXTS_ZH.newsCount(items.length)}
          </span>
          <Button variant="secondary" size="sm" onClick={() => void load()} disabled={loading}>
            <RefreshCw className={`mr-1 h-3 w-3 ${loading ? 'animate-spin' : ''}`} />
            {FORK_ACTIONS_TEXTS_ZH.refresh}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}

/* ------------------------------------------------------------------ *
 * 监控 Agent 配置弹窗（与分析页同一套：/agents + /providers/services + /channels，
 * 绑定写在 /stocks/{id}/agents）
 * ------------------------------------------------------------------ */
function StockAgentDialog({
  stock,
  onClose,
  onStockChange,
}: {
  stock: StockItem
  onClose: () => void
  onStockChange: (next: StockItem) => void
}) {
  const { toast } = useToast()
  const { t } = useTranslation('configuration')
  const stockT = t as unknown as (key: string, options?: Record<string, unknown>) => string
  const tr = FORK_ACTIONS_TEXTS_ZH
  const agentName = (name: string, fallback?: string) => localizeAgentName(name, fallback, stockT)

  const [agents, setAgents] = useState<AgentConfig[]>([])
  const [services, setServices] = useState<AIService[]>([])
  const [channels, setChannels] = useState<NotifyChannel[]>([])
  const [triggering, setTriggering] = useState<string | null>(null)
  const [previewCache, setPreviewCache] = useState<Record<string, SchedulePreview | { error: string }>>({})
  const [previewLoading, setPreviewLoading] = useState<Record<string, boolean>>({})

  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const [agentData, serviceData, channelData] = await Promise.all([
          fetchAPI<AgentConfig[]>('/agents'),
          fetchAPI<AIService[]>('/providers/services'),
          fetchAPI<NotifyChannel[]>('/channels'),
        ])
        if (!alive) return
        setAgents(Array.isArray(agentData) ? agentData : [])
        setServices(Array.isArray(serviceData) ? serviceData : [])
        setChannels(Array.isArray(channelData) ? channelData : [])
      } catch {
        /* 配置读不到时弹窗里显示「暂无可用 Agent」，不挡住关闭 */
      }
    })()
    return () => {
      alive = false
    }
  }, [])

  const effectiveSchedule = (agent: AgentConfig, stockAgent?: { schedule?: string } | null) => {
    const local = (stockAgent?.schedule || '').trim()
    if (local) return local
    return (agent.schedule || '').trim()
  }

  // 未来触发时间预览（与自检工作日语义同一份接口）
  useEffect(() => {
    if (!agents.length) return
    const map = new Map<string, { schedule: string; agent: string }>()
    for (const agent of agents) {
      if (agent.execution_mode === 'batch') continue
      const sa = (stock.agents || []).find(a => a.agent_name === agent.name)
      if (!sa) continue
      const eff = effectiveSchedule(agent, sa)
      if (eff) map.set(`${agent.name}|${stock.market}|${eff}`, { schedule: eff, agent: agent.name })
    }
    const todo = Array.from(map.keys()).filter(key => !previewCache[key] && !previewLoading[key])
    if (!todo.length) return
    let cancelled = false
    setPreviewLoading(prev => {
      const next = { ...prev }
      for (const key of todo) next[key] = true
      return next
    })
    ;(async () => {
      try {
        const pairs = await Promise.all(
          todo.map(async key => {
            const plan = map.get(key)!
            try {
              const res = await fetchAPI<SchedulePreview>(
                `/agents/schedule/preview?schedule=${encodeURIComponent(plan.schedule)}&agent_name=${encodeURIComponent(plan.agent)}&market=${encodeURIComponent(stock.market)}&count=5`,
              )
              return [key, res] as const
            } catch (exc) {
              return [key, { error: (exc as Error).message }] as const
            }
          }),
        )
        if (cancelled) return
        setPreviewCache(prev => ({ ...prev, ...Object.fromEntries(pairs) }))
      } finally {
        if (!cancelled) {
          setPreviewLoading(prev => {
            const next = { ...prev }
            for (const key of todo) next[key] = false
            return next
          })
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [agents, stock, previewCache, previewLoading])

  const saveAgents = useCallback(
    async (next: NonNullable<StockItem['agents']>) => {
      try {
        await stocksApi.updateAgents(stock.id, { agents: next })
        onStockChange({ ...stock, agents: next })
      } catch (exc) {
        toast(tr.agentFailed((exc as Error).message), 'error')
      }
    },
    [stock, onStockChange, toast],
  )

  const toggleAgent = (agentNameValue: string) => {
    const current = stock.agents || []
    const isAssigned = current.some(a => a.agent_name === agentNameValue)
    const next = isAssigned
      ? current.filter(a => a.agent_name !== agentNameValue)
      : [...current, { agent_name: agentNameValue, schedule: '', ai_model_id: null, notify_channel_ids: [] }]
    void saveAgents(next)
  }

  const updateSchedule = (agentNameValue: string, schedule: string) => {
    const next = (stock.agents || []).map(a => (a.agent_name === agentNameValue ? { ...a, schedule } : a))
    void saveAgents(next)
  }

  const updateModel = (agentNameValue: string, modelId: number | null) => {
    const next = (stock.agents || []).map(a =>
      a.agent_name === agentNameValue ? { ...a, ai_model_id: modelId } : a,
    )
    void saveAgents(next)
  }

  const toggleChannel = (agentNameValue: string, channelId: number) => {
    const next = (stock.agents || []).map(a => {
      if (a.agent_name !== agentNameValue) return a
      const ids = a.notify_channel_ids || []
      return {
        ...a,
        notify_channel_ids: ids.includes(channelId) ? ids.filter(id => id !== channelId) : [...ids, channelId],
      }
    })
    void saveAgents(next)
  }

  const trigger = async (agentNameValue: string) => {
    setTriggering(agentNameValue)
    try {
      const resp = await fetchAPI<{ result?: Record<string, unknown> }>(
        `/stocks/${stock.id}/agents/${encodeURIComponent(agentNameValue)}/trigger?bypass_throttle=true`,
        { method: 'POST' },
      )
      const result = resp?.result as
        | { success?: boolean; message?: string; content?: string; skipped?: boolean; should_alert?: boolean }
        | undefined
      if (result) {
        if (result.success === false) {
          toast(result.message || result.content || tr.notExecuted, 'info')
          return
        }
        const isSkipped = !!result.skipped || /已跳过执行|非交易时段/.test(result.content || '')
        if (isSkipped) {
          toast(result.content || tr.nonTradingSkipped, 'info')
        } else {
          toast(result.should_alert ? tr.suggested : tr.noNeedAttention, result.should_alert ? 'success' : 'info')
        }
      }
      onClose()
    } catch (exc) {
      const message = (exc as Error).message
      if (/非交易时段|跳过执行/.test(message)) toast(message, 'info')
      else toast(message || tr.triggerFailed, 'error')
    } finally {
      setTriggering(null)
    }
  }

  const formatPreviewTime = (iso: string) => {
    try {
      const d = new Date(iso)
      if (Number.isNaN(d.getTime())) return iso
      return d.toLocaleString('zh-CN', {
        timeZone: browserTimezone(),
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      })
    } catch {
      return iso
    }
  }

  return (
    <Dialog open onOpenChange={open => !open && onClose()}>
      <DialogContent className="max-h-[85vh] overflow-y-auto scrollbar" data-fork-agent-dialog="1">
        <DialogHeader>
          <DialogTitle>{tr.agentTitle}</DialogTitle>
          <DialogDescription>
            {stock.name} ({stock.symbol})
          </DialogDescription>
        </DialogHeader>
        <div className="mt-2 space-y-3">
          {!agents.length ? (
            <p className="py-4 text-center text-[13px] text-muted-foreground">{tr.noAgents}</p>
          ) : (
            agents.map(agent => {
              const stockAgent = (stock.agents || []).find(a => a.agent_name === agent.name)
              const isAssigned = !!stockAgent
              const isBatch = agent.execution_mode === 'batch'
              return (
                <div key={agent.name} className="overflow-hidden rounded-xl bg-accent/30">
                  <div className="flex items-center justify-between p-3.5">
                    <div className="flex items-center gap-3">
                      <div className={`h-2 w-2 rounded-full ${agent.enabled ? 'bg-emerald-500' : 'bg-border'}`} />
                      <div>
                        <div className="flex items-center gap-2">
                          <span className="text-[13px] font-medium text-foreground">
                            {agentName(agent.name, agent.display_name)}
                          </span>
                          <Badge variant="secondary" className="text-[9px]">
                            {isBatch ? tr.batch : tr.single}
                          </Badge>
                        </div>
                        <p className="mt-0.5 text-[11px] text-muted-foreground">
                          {localizeAgentDescription(agent.name, agent.description || '', stockT)}
                        </p>
                      </div>
                    </div>
                    <Switch
                      checked={isAssigned}
                      onCheckedChange={() => toggleAgent(agent.name)}
                      disabled={!agent.enabled}
                    />
                  </div>
                  {isAssigned && isBatch && (
                    <div className="px-3.5 pb-3.5">
                      <p className="text-[11px] text-muted-foreground">
                        {tr.agentHint}
                        <a href="/agents" className="text-primary hover:underline">
                          {tr.agentTitle}
                        </a>
                      </p>
                    </div>
                  )}
                  {isAssigned && !isBatch && (
                    <div className="space-y-2.5 px-3.5 pb-3.5">
                      <div className="flex items-center gap-2">
                        <Clock className="h-3.5 w-3.5 flex-shrink-0 text-muted-foreground" />
                        <Select
                          value={stockAgent?.schedule || '__default__'}
                          onValueChange={val => updateSchedule(agent.name, val === '__default__' ? '' : val)}
                        >
                          <SelectTrigger className="h-7 w-auto min-w-[140px] border-border/50 bg-accent/50 px-2.5 text-[11px]">
                            <SelectValue placeholder={tr.executionInterval} />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="__default__">{tr.followGlobal}</SelectItem>
                            {[1, 3, 5, 10, 15, 30].map(minutes => (
                              <SelectItem key={minutes} value={`*/${minutes} 9-15 * * 1-5`}>
                                {tr.everyMinutes(minutes)}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                        <span className="text-[10px] text-muted-foreground">{tr.tradingHours}</span>
                      </div>

                      {(() => {
                        const eff = effectiveSchedule(agent, stockAgent)
                        if (!eff) return null
                        const isFollowingGlobal = !(stockAgent?.schedule || '').trim() && !!(agent.schedule || '').trim()
                        const key = `${agent.name}|${stock.market}|${eff}`
                        const preview = previewCache[key]
                        const isLoading = !!previewLoading[key]
                        return (
                          <div className="ml-[22px] rounded-lg border border-border/40 bg-background/30 px-2.5 py-2">
                            <div className="flex items-center justify-between">
                              <div className="text-[11px] text-muted-foreground">
                                {tr.nextRunPreview}
                                {isFollowingGlobal ? (
                                  <span className="ml-1 opacity-70">({tr.followGlobalShort})</span>
                                ) : null}
                              </div>
                              {isLoading && (
                                <span className="h-3 w-3 animate-spin rounded-full border-2 border-primary/30 border-t-primary" />
                              )}
                            </div>
                            {'error' in (preview || {}) ? (
                              <div className="mt-1 text-[11px] text-muted-foreground">
                                {(preview as { error: string }).error}
                              </div>
                            ) : (preview as SchedulePreview | undefined)?.next_runs?.length ? (
                              <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                                {(preview as SchedulePreview).next_runs.map((time, i) => (
                                  <span
                                    key={i}
                                    className="rounded border border-border/60 bg-accent/20 px-1.5 py-0.5 font-mono"
                                    title={time}
                                  >
                                    {formatPreviewTime(time)}
                                  </span>
                                ))}
                              </div>
                            ) : (
                              <div className="mt-1 text-[11px] text-muted-foreground">—</div>
                            )}
                            <div className="mt-1 font-mono text-[10px] text-muted-foreground/70">
                              schedule: {eff}
                            </div>
                          </div>
                        )
                      })()}

                      <div className="flex items-center gap-2">
                        <Cpu className="h-3.5 w-3.5 flex-shrink-0 text-muted-foreground" />
                        <Select
                          value={stockAgent?.ai_model_id?.toString() ?? '__default__'}
                          onValueChange={val => updateModel(agent.name, val === '__default__' ? null : parseInt(val, 10))}
                        >
                          <SelectTrigger className="h-7 w-auto min-w-[140px] border-border/50 bg-accent/50 px-2.5 text-[11px]">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="__default__">{tr.systemDefault}</SelectItem>
                            {services.map(svc => (
                              <SelectGroup key={svc.id}>
                                <SelectLabel>{svc.name}</SelectLabel>
                                {(svc.models || []).map(model => (
                                  <SelectItem key={model.id} value={model.id.toString()}>
                                    {model.name}
                                    {model.name !== model.model ? ` (${model.model})` : ''}
                                  </SelectItem>
                                ))}
                              </SelectGroup>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>

                      {channels.length > 0 && (
                        <div className="flex flex-wrap items-center gap-2">
                          <Bell className="h-3.5 w-3.5 flex-shrink-0 text-muted-foreground" />
                          {channels.map(ch => {
                            const selected = (stockAgent?.notify_channel_ids || []).includes(ch.id)
                            return (
                              <button
                                key={ch.id}
                                type="button"
                                onClick={() => toggleChannel(agent.name, ch.id)}
                                className={`rounded-md border px-2 py-0.5 text-[10px] transition-colors ${
                                  selected
                                    ? 'border-primary/30 bg-primary/10 font-medium text-primary'
                                    : 'border-border/50 bg-accent/30 text-muted-foreground hover:border-primary/30'
                                }`}
                              >
                                {ch.name}
                              </button>
                            )
                          })}
                          {(stockAgent?.notify_channel_ids || []).length === 0 && (
                            <span className="text-[10px] text-muted-foreground">{tr.systemDefault}</span>
                          )}
                        </div>
                      )}

                      <div className="flex items-center gap-2 pt-1">
                        <Button
                          variant="secondary"
                          size="sm"
                          className="h-7 px-2.5 text-[11px]"
                          disabled={triggering === agent.name}
                          onClick={() => void trigger(agent.name)}
                        >
                          {triggering === agent.name ? (
                            <span className="h-3 w-3 animate-spin rounded-full border-2 border-current/30 border-t-current" />
                          ) : (
                            <Play className="h-3 w-3" />
                          )}
                          <span className="ml-1">{tr.runNow}</span>
                        </Button>
                      </div>
                    </div>
                  )}
                </div>
              )
            })
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}

/* ------------------------------------------------------------------ *
 * Provider：自选列表 + 每类弹窗各一份
 * ------------------------------------------------------------------ */
export function ForkStockActionsProvider({ children }: { children: ReactNode }) {
  const { toast } = useToast()
  const [stocks, setStocks] = useState<StockItem[]>([])
  const [target, setTarget] = useState<{ kind: DialogKind; target: ActionTarget } | null>(null)
  const [agentStock, setAgentStock] = useState<StockItem | null>(null)
  const [pendingUnfollow, setPendingUnfollow] = useState<StockItem | null>(null)
  const [busy, setBusy] = useState<Record<string, boolean>>({})
  const loadedRef = useRef(false)

  const refresh = useCallback(async () => {
    try {
      const list = await stocksApi.list()
      setStocks(Array.isArray(list) ? list : [])
      loadedRef.current = true
    } catch {
      /* 自选列表读不到时不画关注状态（按钮仍是「+」），不弹报错 */
    }
  }, [])

  useEffect(() => {
    if (loadedRef.current) return
    loadedRef.current = true
    void refresh()
  }, [refresh])

  const find = useCallback(
    (symbol: string, market = 'CN') =>
      stocks.find(s => sameCode(s.symbol, symbol) && (s.market || 'CN').toUpperCase() === market.toUpperCase()),
    [stocks],
  )

  /**
   * 打开某类弹窗。Agent 配置要自选记录 id（绑定走 /stocks/{id}/agents），点的那只票
   * 还没关注时与分析页同一口径：先加进自选（并 toast 说明），再开配置弹窗。
   */
  const open = useCallback(
    (kind: DialogKind, next: ActionTarget) => {
      if (kind !== 'agent') {
        setTarget({ kind, target: next })
        return
      }
      const found = stocks.find(
        s =>
          sameCode(s.symbol, next.symbol) &&
          (s.market || 'CN').toUpperCase() === (next.market || 'CN').toUpperCase(),
      )
      if (found) {
        setAgentStock(found)
        return
      }
      void (async () => {
        try {
          const created = await stocksApi.create({
            symbol: bareCode(next.symbol) || next.symbol,
            name: next.name || next.symbol,
            market: next.market || 'CN',
            asset_type: 'stock',
          })
          toast(FORK_ACTIONS_TEXTS_ZH.followed(created.name || created.symbol), 'success')
          setStocks(prev => (prev.some(s => s.id === created.id) ? prev : [...prev, created]))
          setAgentStock({ ...created, agents: created.agents ?? [] })
        } catch (exc) {
          toast(FORK_ACTIONS_TEXTS_ZH.followFailed((exc as Error).message), 'error')
        }
      })()
    },
    [stocks, toast],
  )

  const follow = useCallback(
    async (next: ActionTarget) => {
      const key = `${next.market}:${bareCode(next.symbol)}`
      setBusy(prev => ({ ...prev, [key]: true }))
      try {
        await stocksApi.create({
          symbol: bareCode(next.symbol) || next.symbol,
          name: next.name || bareCode(next.symbol) || next.symbol,
          market: next.market || 'CN',
          asset_type: 'stock',
        })
        toast(FORK_ACTIONS_TEXTS_ZH.followed(next.name || next.symbol), 'success')
        await refresh()
      } catch (exc) {
        toast(FORK_ACTIONS_TEXTS_ZH.followFailed((exc as Error).message), 'error')
      } finally {
        setBusy(prev => ({ ...prev, [key]: false }))
      }
    },
    [refresh, toast],
  )

  const doUnfollow = useCallback(
    async (stock: StockItem) => {
      try {
        await stocksApi.remove(stock.id)
        toast(FORK_ACTIONS_TEXTS_ZH.unfollowed(stock.name), 'success')
        await refresh()
      } catch (exc) {
        toast(FORK_ACTIONS_TEXTS_ZH.unfollowFailed((exc as Error).message), 'error')
      } finally {
        setPendingUnfollow(null)
      }
    },
    [refresh, toast],
  )

  const value = useMemo<ForkStockActionsContextValue>(
    () => ({
      stocks,
      find,
      open,
      follow: next => void follow(next),
      askUnfollow: stock => setPendingUnfollow(stock),
      busy,
    }),
    [stocks, find, open, follow, busy],
  )

  const detailTarget = target?.target

  return (
    <ForkStockActionsContext.Provider value={value}>
      {children}

      {target?.kind === 'kline' && detailTarget && (
        <KlineSummaryDialog
          open
          onOpenChange={isOpen => !isOpen && setTarget(null)}
          symbol={detailTarget.symbol}
          market={detailTarget.market}
          stockName={detailTarget.name}
        />
      )}
      {target?.kind === 'news' && detailTarget && (
        <StockNewsDialog name={detailTarget.name} symbol={detailTarget.symbol} onClose={() => setTarget(null)} />
      )}
      {target?.kind === 'deep' && detailTarget && (
        <DeepAnalysisModal
          open
          onOpenChange={isOpen => !isOpen && setTarget(null)}
          stockId={find(detailTarget.symbol, detailTarget.market)?.id ?? 0}
          stockSymbol={detailTarget.symbol}
          stockName={detailTarget.name}
          stockMarket={detailTarget.market}
        />
      )}
      {target?.kind === 'insight' && detailTarget && (
        <StockInsightModal
          open
          onOpenChange={isOpen => !isOpen && setTarget(null)}
          symbol={detailTarget.symbol}
          market={detailTarget.market}
          stockName={detailTarget.name}
        />
      )}
      {agentStock && (
        <StockAgentDialog
          stock={agentStock}
          onClose={() => setAgentStock(null)}
          onStockChange={next => {
            setAgentStock(next)
            setStocks(prev => prev.map(s => (s.id === next.id ? next : s)))
          }}
        />
      )}

      <Dialog open={!!pendingUnfollow} onOpenChange={isOpen => !isOpen && setPendingUnfollow(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>{FORK_ACTIONS_TEXTS_ZH.unfollowTitle}</DialogTitle>
            <DialogDescription>{FORK_ACTIONS_TEXTS_ZH.unfollowDesc}</DialogDescription>
          </DialogHeader>
          {pendingUnfollow && (
            <p className="text-[13px] font-medium text-foreground">
              {pendingUnfollow.name}
              <span className="ml-2 font-mono text-[12px] text-muted-foreground">{pendingUnfollow.symbol}</span>
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setPendingUnfollow(null)}>
              {FORK_ACTIONS_TEXTS_ZH.cancel}
            </Button>
            <Button
              variant="destructive"
              onClick={() => pendingUnfollow && void doUnfollow(pendingUnfollow)}
            >
              {FORK_ACTIONS_TEXTS_ZH.confirm}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </ForkStockActionsContext.Provider>
  )
}

/* ------------------------------------------------------------------ *
 * 行内按钮：与分析页操作列同样的 9 颗
 * ------------------------------------------------------------------ */
export function ForkStockActions({
  symbol,
  name,
  market = 'CN',
}: {
  symbol: string
  name?: string | null
  market?: string
}) {
  const ctx = useContext(ForkStockActionsContext)
  const target: ActionTarget = { symbol, name: name || '', market }
  const found = ctx?.find(symbol, market)
  const busyKey = `${market}:${bareCode(symbol)}`
  const isBusy = !!ctx?.busy[busyKey]

  if (!ctx) {
    // 没套 Provider 时（理论上不会发生）至少把两颗新窗口入口画出来，不炸页面
    return (
      <div className="flex items-center justify-end gap-1" data-fork-stock-actions="1">
        <Dsa2Button symbol={symbol} label={FORK_ACTIONS_TEXTS_ZH.dsa} />
        <AnalogButton symbol={symbol} label={FORK_ACTIONS_TEXTS_ZH.analog} />
      </div>
    )
  }

  const agentCount = found?.agents?.length ?? 0

  return (
    <div className="flex items-center justify-end gap-0" data-fork-stock-actions="1">
      <Button
        variant="ghost"
        size="icon"
        className="h-6 w-6"
        title={FORK_ACTIONS_TEXTS_ZH.klineIndicator}
        aria-label={FORK_ACTIONS_TEXTS_ZH.klineIndicator}
        onClick={() => ctx.open('kline', target)}
      >
        <BarChart3 className="h-3 w-3" />
      </Button>
      <StockPriceAlertPanel
        mode="icon"
        stockId={found?.id}
        symbol={bareCode(symbol) || symbol}
        market={market}
        stockName={name || undefined}
      />
      <Button
        variant="ghost"
        size="icon"
        className="h-6 w-6"
        title={FORK_ACTIONS_TEXTS_ZH.relatedNews}
        aria-label={FORK_ACTIONS_TEXTS_ZH.relatedNews}
        onClick={() => ctx.open('news', target)}
      >
        <Newspaper className="h-3 w-3" />
      </Button>
      <Button
        variant="ghost"
        size="icon"
        className="h-6 w-6 hover:text-primary"
        title={FORK_ACTIONS_TEXTS_ZH.deepAnalysis}
        aria-label={FORK_ACTIONS_TEXTS_ZH.deepAnalysis}
        onClick={() => ctx.open('deep', target)}
      >
        <Brain className="h-3 w-3" />
      </Button>
      <Dsa2Button symbol={symbol} label={FORK_ACTIONS_TEXTS_ZH.dsa} />
      <AnalogButton symbol={symbol} label={FORK_ACTIONS_TEXTS_ZH.analog} />
      <Button
        variant="ghost"
        size="icon"
        className="h-6 w-6"
        title={FORK_ACTIONS_TEXTS_ZH.detail}
        aria-label={FORK_ACTIONS_TEXTS_ZH.detail}
        onClick={() => ctx.open('insight', target)}
      >
        <ExternalLink className="h-3 w-3" />
      </Button>
      <Button
        variant="ghost"
        size="icon"
        className={`h-6 w-6 ${agentCount > 0 ? 'text-primary' : 'text-muted-foreground/40 hover:text-foreground'}`}
        title={agentCount > 0 ? FORK_ACTIONS_TEXTS_ZH.agentCount(agentCount) : FORK_ACTIONS_TEXTS_ZH.notConfigured}
        aria-label={FORK_ACTIONS_TEXTS_ZH.agentTitle}
        onClick={() => ctx.open('agent', target)}
      >
        <AgentGlyph />
      </Button>
      {found ? (
        <Button
          variant="ghost"
          size="icon"
          className="h-6 w-6 hover:text-destructive"
          title={FORK_ACTIONS_TEXTS_ZH.unfollow}
          aria-label={FORK_ACTIONS_TEXTS_ZH.unfollow}
          onClick={() => ctx.askUnfollow(found)}
        >
          <X className="h-3 w-3" />
        </Button>
      ) : (
        <Button
          variant="ghost"
          size="icon"
          className="h-6 w-6 hover:text-primary"
          title={FORK_ACTIONS_TEXTS_ZH.follow}
          aria-label={FORK_ACTIONS_TEXTS_ZH.follow}
          disabled={isBusy}
          onClick={() => ctx.follow(target)}
        >
          {isBusy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Plus className="h-3 w-3" />}
        </Button>
      )}
    </div>
  )
}
