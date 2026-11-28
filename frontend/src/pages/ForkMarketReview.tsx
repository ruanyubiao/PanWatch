/**
 * 「大盘复盘」页（/review）—— 分析页工具条「大盘复盘」按钮在新窗口打开。
 *
 * 布局（用户 2026-11-28）
 * ----------------------
 * - 左：每日一份的复盘列表（点一行切换右侧）；
 * - 右：选中那天的完整复盘；默认最新一份；
 * - 新窗口、**没有返回导航**（与 /dsa2、/predict 一致）。
 *
 * 界面上必须能一眼分清三种情况（别把「没生成」显示成「今天行情平淡」）：
 * 1. 这天生成失败 → 显示后端给的原因 + 「重跑这一天」；
 * 2. 这天只有数字骨架（回补的历史日）→ 顶部标出来，叙述区写「无 AI 叙述」；
 * 3. AI 叙述里某段数字对不上 → 那段会被后端丢弃，页面显示「本段因数字对不上已丢弃」。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  BarChart3,
  Gauge,
  Loader2,
  RefreshCw,
  ScrollText,
  ShieldAlert,
  TrendingDown,
  TrendingUp,
} from 'lucide-react'
import { cn } from '@panwatch/base-ui'
import {
  getReviewDetail,
  getReviewList,
  runReview,
  type ReviewDetail,
  type ReviewSummaryItem,
} from '@/lib/review-api'

export const REVIEW_TEXTS_ZH = {
  title: '大盘复盘',
  subtitle: '每交易日 19:00 生成 · 数字来自本机行情库',
  empty: '还没有任何复盘。交易日 19:00 会自动生成一份。',
  emptyThisDay: '这一天还没有复盘。',
  rerun: '重跑这一天',
  rerunning: '正在生成…',
  refresh: '刷新',
  sentiment: '市场情绪',
  summary: '复盘摘要',
  rotation: '轮动与资金',
  risk: '风险与观察',
  plan: '明日计划',
  invalidators: '失效条件',
  structured: '结构化大盘数据',
  up: '上涨家数',
  down: '下跌家数',
  limitUpDown: '涨停 / 跌停',
  broken: '炸板',
  amount: '成交额',
  index: '指数',
  latest: '最新',
  changePct: '涨跌幅',
  highLow: '高 / 低',
  industry: '行业板块',
  concept: '概念板块',
  leading: '领涨',
  lagging: '领跌',
  failed: '生成失败',
  skeleton: '仅数字骨架',
  noNarrative: '这一份只有结构化数字（回补的历史日不调用模型），没有 AI 叙述。',
  droppedSection: '本段因数字对不上数据表已丢弃',
  sectorsMissing: '板块数据未取到',
  model: '模型',
  generatedAt: '生成时间',
  notFound: '没有找到这一天',
  loading: '加载中…',
  readFailed: (message: string) => `读取失败：${message}`,
  runningHint: '正在生成，通常 30～90 秒。稍后刷新即可。',
  unknownReason: '未记录原因',
  failedHint: (reason: string) => `生成失败：${reason}。可点右上「重跑这一天」。`,
  perHundred: '/ 100',
  sentimentParts: (breadth: string, index: string, limit: string) =>
    `宽度 ${breadth} · 指数 ${index} · 涨跌停 ${limit}（权重 45 / 35 / 20）`,
  sectorsMissingWith: (reason: string) => `板块数据未取到：${reason}`,
  sectorNotFetched: (name: string) => `${name}：未取到`,
  skeletonSectorReason: '回补的历史日只算数字骨架，不取板块（东财只提供最近一个交易日的快照）',
  dash: '—',
  headSentiment: (score: number | null | undefined, label: string | null | undefined) =>
    `情绪 ${score ?? '—'} · ${label ?? ''}`,
}

function scoreColor(score?: number | null): string {
  if (score === null || score === undefined) return 'text-slate-400'
  if (score >= 75) return 'text-market-up'
  if (score >= 60) return 'text-orange-300'
  if (score >= 40) return 'text-slate-200'
  if (score >= 25) return 'text-sky-300'
  return 'text-sky-400'
}

function pctClass(value?: number | null): string {
  if (value === null || value === undefined) return 'text-slate-400'
  return value > 0 ? 'text-market-up' : value < 0 ? 'text-market-down' : 'text-slate-300'
}

function fmt(value?: number | null, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return value.toFixed(digits)
}

export function ForkMarketReviewPage() {
  const [items, setItems] = useState<ReviewSummaryItem[]>([])
  const [activeId, setActiveId] = useState<number | null>(null)
  const [detail, setDetail] = useState<ReviewDetail | null>(null)
  const [loadingList, setLoadingList] = useState(true)
  const [loadingDetail, setLoadingDetail] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const loadList = useCallback(async () => {
    setLoadingList(true)
    setError(null)
    try {
      const data = await getReviewList(120)
      setItems(data.items || [])
      setActiveId(prev => {
        if (prev && (data.items || []).some(item => item.id === prev)) return prev
        return data.items?.[0]?.id ?? null
      })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoadingList(false)
    }
  }, [])

  const loadDetail = useCallback(async (id: number | null) => {
    if (!id) {
      setDetail(null)
      return
    }
    setLoadingDetail(true)
    try {
      setDetail(await getReviewDetail(id))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setDetail(null)
    } finally {
      setLoadingDetail(false)
    }
  }, [])

  useEffect(() => {
    void loadList()
  }, [loadList])

  useEffect(() => {
    void loadDetail(activeId)
  }, [activeId, loadDetail])

  const rerun = useCallback(async () => {
    const target = detail?.trade_date || items[0]?.trade_date
    if (!target) return
    setBusy(true)
    setError(null)
    try {
      await runReview(target)
      await loadList()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }, [detail?.trade_date, items, loadList])

  const structured = detail?.payload?.structured
  const narrative = detail?.payload?.narrative
  const dropped = detail?.payload?.numbers_dropped || {}
  const isRunning = detail?.status === 'running'
  const isFailed = detail?.status === 'failed'

  const narrativeMissing = useMemo(
    () => !narrative || !(narrative.summary || narrative.rotation || narrative.risk),
    [narrative]
  )

  return (
    <div className="min-h-screen bg-[#080c16] text-slate-200">
      <div className="mx-auto flex max-w-[1500px] gap-4 p-4">
        {/* 左：每日列表 */}
        <aside className="w-[236px] shrink-0">
          <div className="mb-2 flex items-center justify-between">
            <div>
              <div className="text-sm font-semibold text-cyan-300">{REVIEW_TEXTS_ZH.title}</div>
              <div className="text-[11px] text-slate-500">{REVIEW_TEXTS_ZH.subtitle}</div>
            </div>
            <button
              type="button"
              onClick={() => void loadList()}
              className="rounded p-1 text-slate-400 hover:bg-white/5 hover:text-cyan-300"
              title={REVIEW_TEXTS_ZH.refresh}
            >
              <RefreshCw className="h-4 w-4" />
            </button>
          </div>
          <div className="max-h-[calc(100vh-140px)] space-y-1 overflow-y-auto scrollbar pr-1" data-testid="review-day-list">
            {loadingList && (
              <div className="flex items-center gap-2 px-2 py-3 text-xs text-slate-400">
                <Loader2 className="h-3 w-3 animate-spin" /> {REVIEW_TEXTS_ZH.loading}
              </div>
            )}
            {!loadingList && items.length === 0 && (
              <div className="px-2 py-3 text-xs text-slate-500">{REVIEW_TEXTS_ZH.empty}</div>
            )}
            {items.map(item => (
              <button
                type="button"
                key={item.id}
                onClick={() => setActiveId(item.id)}
                data-testid="review-day-item"
                className={cn(
                  'w-full rounded-md border px-2.5 py-2 text-left transition',
                  item.id === activeId
                    ? 'border-cyan-500/60 bg-cyan-500/10'
                    : 'border-white/5 bg-white/[0.02] hover:border-cyan-500/30'
                )}
              >
                <div className="flex items-center justify-between">
                  <span className="font-mono text-xs text-slate-300">{item.trade_date}</span>
                  <span className={cn('text-xs font-semibold', scoreColor(item.sentiment))}>
                    {item.sentiment ?? '—'}
                  </span>
                </div>
                <div className="mt-0.5 truncate text-[11px] text-slate-400">
                  {item.status === 'failed'
                    ? REVIEW_TEXTS_ZH.failed
                    : item.headline || (item.kind === 'skeleton' ? REVIEW_TEXTS_ZH.skeleton : '—')}
                </div>
              </button>
            ))}
          </div>
        </aside>

        {/* 右：详情 */}
        <main className="min-w-0 flex-1 space-y-3">
          {error && (
            <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
              {REVIEW_TEXTS_ZH.readFailed(error)}
            </div>
          )}

          {!detail && !loadingDetail && (
            <div className="rounded-xl border border-white/10 bg-white/[0.02] p-6 text-sm text-slate-400">
              {REVIEW_TEXTS_ZH.emptyThisDay}
            </div>
          )}

          {loadingDetail && (
            <div className="flex items-center gap-2 rounded-xl border border-white/10 bg-white/[0.02] p-6 text-sm text-slate-400">
              <Loader2 className="h-4 w-4 animate-spin" /> {REVIEW_TEXTS_ZH.loading}
            </div>
          )}

          {detail && (
            <>
              <header className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-cyan-500/20 bg-[#0b1220] px-4 py-3">
                <div className="flex items-baseline gap-3">
                  <h1 className="text-xl font-bold text-white">{REVIEW_TEXTS_ZH.title}</h1>
                  <span className="font-mono text-sm text-slate-300">{detail.trade_date}</span>
                  {structured?.sentiment && (
                    <span className={cn('text-sm font-semibold', scoreColor(structured.sentiment.score))}>
                      {REVIEW_TEXTS_ZH.headSentiment(structured.sentiment.score, structured.sentiment.label)}
                    </span>
                  )}
                  {detail.kind === 'skeleton' && (
                    <span className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[11px] text-amber-300">
                      {REVIEW_TEXTS_ZH.skeleton}
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-3 text-[11px] text-slate-500">
                  {detail.model_used && (
                    <span>
                      {REVIEW_TEXTS_ZH.model}：{detail.model_used}
                    </span>
                  )}
                  {detail.finished_at && (
                    <span>
                      {REVIEW_TEXTS_ZH.generatedAt}：{detail.finished_at}
                    </span>
                  )}
                  <button
                    type="button"
                    data-testid="review-rerun"
                    onClick={() => void rerun()}
                    disabled={busy}
                    className="flex items-center gap-1 rounded border border-cyan-500/40 px-2 py-1 text-cyan-300 hover:bg-cyan-500/10 disabled:opacity-50"
                  >
                    <RefreshCw className={cn('h-3.5 w-3.5', busy && 'animate-spin')} />
                    {busy ? REVIEW_TEXTS_ZH.rerunning : REVIEW_TEXTS_ZH.rerun}
                  </button>
                </div>
              </header>

              {isRunning && (
                <div className="flex items-center gap-2 rounded-lg border border-cyan-500/30 bg-cyan-500/5 px-3 py-2 text-xs text-cyan-300">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" /> {REVIEW_TEXTS_ZH.runningHint}
                </div>
              )}

              {isFailed && (
                <div className="flex items-start gap-2 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <div>
                    {REVIEW_TEXTS_ZH.failedHint(detail.error || REVIEW_TEXTS_ZH.unknownReason)}
                  </div>
                </div>
              )}

              {detail.payload?.ai_error && detail.kind !== 'skeleton' && (
                <div className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <div>{detail.payload.ai_error}</div>
                </div>
              )}

              {/* 四张卡：复盘摘要 / 市场情绪 / 轮动与资金 / 风险与观察 */}
              <div className="grid gap-3 lg:grid-cols-2">
                <Card icon={<ScrollText className="h-3.5 w-3.5" />} title={REVIEW_TEXTS_ZH.summary}>
                  {narrative?.headline && (
                    <div className="mb-1 text-sm font-semibold text-white">{narrative.headline}</div>
                  )}
                  <Section text={narrative?.summary} dropped={dropped.summary} missing={narrativeMissing} />
                </Card>

                <Card icon={<Gauge className="h-3.5 w-3.5" />} title={REVIEW_TEXTS_ZH.sentiment}>
                  <div className="flex items-end gap-3">
                    <span className={cn('text-3xl font-bold', scoreColor(structured?.sentiment?.score))}>
                      {structured?.sentiment?.score ?? '—'}
                    </span>
                    <span className="mb-1 text-xs text-slate-400">
                      {structured?.sentiment?.label || ''} {REVIEW_TEXTS_ZH.perHundred}
                    </span>
                  </div>
                  <div className="mt-1 text-[11px] text-slate-500">
                    {REVIEW_TEXTS_ZH.sentimentParts(
                      fmt(structured?.sentiment?.parts?.breadth, 1),
                      fmt(structured?.sentiment?.parts?.index, 1),
                      fmt(structured?.sentiment?.parts?.limit, 1)
                    )}
                  </div>
                </Card>

                <Card icon={<TrendingUp className="h-3.5 w-3.5" />} title={REVIEW_TEXTS_ZH.rotation}>
                  <Section text={narrative?.rotation} dropped={dropped.rotation} missing={narrativeMissing} />
                </Card>

                <Card icon={<ShieldAlert className="h-3.5 w-3.5" />} title={REVIEW_TEXTS_ZH.risk}>
                  <Section text={narrative?.risk} dropped={dropped.risk} missing={narrativeMissing} />
                </Card>
              </div>

              {/* 明日计划 + 失效条件 */}
              {(narrative?.plan?.length || narrative?.invalidators?.length || isRunning) && (
                <div className="grid gap-3 lg:grid-cols-2">
                  <Card icon={<BarChart3 className="h-3.5 w-3.5" />} title={REVIEW_TEXTS_ZH.plan}>
                    <ul className="space-y-1 text-xs leading-5 text-slate-300">
                      {(narrative?.plan || []).map((line, index) => (
                        <li key={index} className="flex gap-1.5">
                          <span className="text-cyan-400">{index + 1}.</span>
                          <span>{line}</span>
                        </li>
                      ))}
                      {(narrative?.plan || []).length === 0 && (
                        <li className="text-slate-500">
                      {dropped.plan ? REVIEW_TEXTS_ZH.droppedSection : REVIEW_TEXTS_ZH.dash}
                    </li>
                      )}
                    </ul>
                  </Card>
                  <Card icon={<ShieldAlert className="h-3.5 w-3.5" />} title={REVIEW_TEXTS_ZH.invalidators}>
                    <ul className="space-y-1 text-xs leading-5 text-slate-300">
                      {(narrative?.invalidators || []).map((line, index) => (
                        <li key={index} className="flex gap-1.5">
                          <span className="text-amber-400">·</span>
                          <span>{line}</span>
                        </li>
                      ))}
                      {(narrative?.invalidators || []).length === 0 && (
                        <li className="text-slate-500">
                          {dropped.invalidators ? REVIEW_TEXTS_ZH.droppedSection : REVIEW_TEXTS_ZH.dash}
                        </li>
                      )}
                    </ul>
                  </Card>
                </div>
              )}

              {/* 结构化大盘数据 */}
              <section className="rounded-xl border border-white/10 bg-[#0b1220] p-4">
                <div className="mb-3 text-xs font-semibold text-cyan-300">{REVIEW_TEXTS_ZH.structured}</div>
                <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                  <Stat label={REVIEW_TEXTS_ZH.up} value={structured?.breadth?.up ?? '—'} tone="up" />
                  <Stat label={REVIEW_TEXTS_ZH.down} value={structured?.breadth?.down ?? '—'} tone="down" />
                  <Stat
                    label={REVIEW_TEXTS_ZH.limitUpDown}
                    value={`${structured?.breadth?.limit_up ?? '—'} / ${structured?.breadth?.limit_down ?? '—'}`}
                  />
                  <Stat
                    label={REVIEW_TEXTS_ZH.amount}
                    value={structured?.turnover?.amount_yi ? `${structured.turnover.amount_yi} 亿` : '—'}
                    hint={
                      structured?.turnover?.change_pct !== null &&
                      structured?.turnover?.change_pct !== undefined
                        ? `环比 ${structured.turnover.change_pct}%`
                        : undefined
                    }
                  />
                </div>

                <div className="mt-4 overflow-x-auto scrollbar">
                  <table className="w-full text-xs">
                    <thead className="text-slate-500">
                      <tr>
                        <th className="py-1 text-left font-normal">{REVIEW_TEXTS_ZH.index}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.latest}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.changePct}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.highLow}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(structured?.indices || []).map(item => (
                        <tr key={item.code} className="border-t border-white/5">
                          <td className="py-1.5 text-slate-300">{item.name}</td>
                          <td className="py-1.5 text-right font-mono text-slate-200">{fmt(item.close)}</td>
                          <td className={cn('py-1.5 text-right font-mono', pctClass(item.change_pct))}>
                            {fmt(item.change_pct)}%
                          </td>
                          <td className="py-1.5 text-right font-mono text-slate-500">
                            {fmt(item.high)} / {fmt(item.low)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {/* 板块 */}
                {structured?.sectors?.available ? (
                  <div className="mt-4 grid gap-3 md:grid-cols-2">
                    <SectorTable title={REVIEW_TEXTS_ZH.industry} block={structured.sectors.industry} />
                    <SectorTable title={REVIEW_TEXTS_ZH.concept} block={structured.sectors.concept} />
                  </div>
                ) : (
                  <div className="mt-3 rounded border border-white/5 bg-white/[0.02] px-3 py-2 text-[11px] text-slate-500">
                    {detail.kind === 'skeleton'
                      ? REVIEW_TEXTS_ZH.sectorsMissingWith(REVIEW_TEXTS_ZH.skeletonSectorReason)
                      : structured?.sectors?.reason
                        ? REVIEW_TEXTS_ZH.sectorsMissingWith(structured.sectors.reason)
                        : REVIEW_TEXTS_ZH.sectorsMissing}
                  </div>
                )}
              </section>
            </>
          )}
        </main>
      </div>
    </div>
  )
}

function Card({
  icon,
  title,
  children,
}: {
  icon: React.ReactNode
  title: string
  children: React.ReactNode
}) {
  return (
    <div className="rounded-xl border border-white/10 bg-[#0b1220] p-3">
      <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-cyan-300">
        {icon}
        {title}
      </div>
      {children}
    </div>
  )
}

function Section({
  text,
  dropped,
  missing,
}: {
  text?: string | null
  dropped?: string[]
  missing?: boolean
}) {
  if (text) {
    return <p className="text-xs leading-6 text-slate-300">{text}</p>
  }
  if (dropped) {
    return <p className="text-xs text-amber-400">{REVIEW_TEXTS_ZH.droppedSection}</p>
  }
  if (missing) {
    return <p className="text-xs text-slate-500">{REVIEW_TEXTS_ZH.noNarrative}</p>
  }
  return <p className="text-xs text-slate-500">{REVIEW_TEXTS_ZH.dash}</p>
}

function Stat({
  label,
  value,
  hint,
  tone,
}: {
  label: string
  value: string | number
  hint?: string
  tone?: 'up' | 'down'
}) {
  return (
    <div className="rounded-lg border border-white/5 bg-white/[0.02] px-3 py-2">
      <div className="text-[11px] text-slate-500">{label}</div>
      <div
        className={cn(
          'mt-0.5 text-lg font-semibold',
          tone === 'up' ? 'text-market-up' : tone === 'down' ? 'text-market-down' : 'text-slate-200'
        )}
      >
        {value}
      </div>
      {hint && <div className="text-[10px] text-slate-500">{hint}</div>}
    </div>
  )
}

function SectorTable({
  title,
  block,
}: {
  title: string
  block?: { top?: Array<{ name: string; change_pct: number }>; bottom?: Array<{ name: string; change_pct: number }> } | null
}) {
  if (!block) {
    return <div className="text-[11px] text-slate-600">{REVIEW_TEXTS_ZH.sectorNotFetched(title)}</div>
  }
  return (
    <div className="rounded-lg border border-white/5 bg-white/[0.02] p-2">
      <div className="mb-1 text-[11px] font-semibold text-slate-400">{title}</div>
      <div className="grid grid-cols-2 gap-2">
        <div>
          <div className="mb-1 flex items-center gap-1 text-[10px] text-market-up">
            <TrendingUp className="h-3 w-3" /> {REVIEW_TEXTS_ZH.leading}
          </div>
          {(block.top || []).map(item => (
            <div key={item.name} className="flex justify-between text-[11px] text-slate-300">
              <span className="truncate">{item.name}</span>
              <span className="font-mono text-market-up">{item.change_pct}%</span>
            </div>
          ))}
        </div>
        <div>
          <div className="mb-1 flex items-center gap-1 text-[10px] text-market-down">
            <TrendingDown className="h-3 w-3" /> {REVIEW_TEXTS_ZH.lagging}
          </div>
          {(block.bottom || []).map(item => (
            <div key={item.name} className="flex justify-between text-[11px] text-slate-300">
              <span className="truncate">{item.name}</span>
              <span className="font-mono text-market-down">{item.change_pct}%</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

export default ForkMarketReviewPage
