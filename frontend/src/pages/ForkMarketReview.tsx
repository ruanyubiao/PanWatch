/**
 * 「大盘复盘」页（/review）—— 分析页工具条「大盘复盘」按钮在新窗口打开。
 *
 * 布局（用户 2026-11-28 第二次调整）
 * --------------------------------
 * 1. **整页不出滚动条**：外层 h-screen + overflow-hidden，左列表和右侧正文各自在
 *    自己的区域内滚（左列 `overflow-y-auto`，右栏 `overflow-y-auto`）；
 * 2. **右栏按 DSA 的排版分节**（用户给了 DSA 的一份复盘原文作为口径）：
 *    四张概览卡 → 结构化大盘数据 → 一、盘面总览 / 二、指数结构 / 三、板块主线 /
 *    四、资金与情绪 / 五、策略框架 / 六、风险提示。（消息催化已删除：本页没有新闻源）
 *    其中「盘面信号 / 信号依据 / 指标表 / 指数结构 / 板块主线」全部由代码按库里的数
 *    算出来，AI 只填叙述段（综述、轮动、风险）与明日动作——这条和 Q8 一致。
 *
 * 界面上必须能一眼分清三种情况（别把「没生成」显示成「今天行情平淡」）：
 * 1. 这天生成失败 → 显示后端给的原因 + 「重跑这一天」；
 * 2. 这天只有数字骨架（回补的历史日）→ 顶部标出来，叙述区写「无 AI 叙述」；
 * 3. AI 叙述里某段数字对不上 → 那段会被后端丢弃，页面显示「本段因数字对不上已丢弃」。
 *
 * 每一段文字只出现在一处（同一句在多个区块重复，既难读、也会让 getByText 撞车）。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  BarChart3,
  Gauge,
  Layers,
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
  type ReviewIndex,
  type ReviewSectorItem,
  type ReviewStructured,
  type ReviewSummaryItem,
} from '@/lib/review-api'

export const REVIEW_TEXTS_ZH = {
  title: '大盘复盘',
  marketReview: 'MARKET REVIEW',
  onMarket: 'MARKET',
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
  open: '开盘',
  high: '最高',
  low: '最低',
  amplitude: '振幅',
  indexAmount: '成交额(亿)',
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
  // —— DSA 分节口径 ——
  sectionOverview: '盘面总览',
  sectionIndex: '指数结构',
  // 库里当日指数还没入库时，指数表来自腾讯行情快照 —— 必须标出来，
  // 它是「行情快照」而不是「收盘后入库的收盘价」，口径不同。
  indexFallback: '腾讯备用源',
  indexFallbackHint: '库里当日指数还没入库（同步失败或还没跑），这张表取自腾讯行情快照',
  sectionSectors: '板块主线',
  sectionFunds: '资金与情绪',
  sectionStrategy: '策略框架',
  sectionRisk: '风险提示',
  signal: '盘面信号',
  signalBasis: '信号依据',
  advice: '操作建议',
  overviewText: '盘面综述',
  metrics: '指标',
  metricValue: '数值',
  observe: '观察',
  metricBreadth: '上涨 / 下跌 / 平盘',
  metricLimitDiff: '涨跌停差',
  metricAmount: '两市成交额(亿)',
  breadthNote: (ratio: number | null | undefined) =>
    ratio === null || ratio === undefined ? '上涨占比 —' : `上涨占比 ${ratio}%（不含平盘）`,
  limitNote: (broken: number | null | undefined, rate: number | null | undefined) =>
    `炸板 ${broken ?? '—'} 家（炸板率 ${rate ?? '—'}%）`,
  turnoverNote: (pct: number | null | undefined) =>
    pct === null || pct === undefined ? '环比 —' : `环比 ${pct > 0 ? '+' : ''}${pct}%`,
  ladder: '连板梯队',
  ladderText: (max: number, buckets: Array<{ streak: number; count: number }>) =>
    `最高 ${max} 板；${buckets.map(b => `${b.streak}板 ${b.count} 只`).join('、')}`,
  ladderNone: '今日无涨停，无梯队',
  topSector: (name: string, pct: number) => `领涨 ${name} ${pct}%`,
  brokenRate: (rate: number | null | undefined) => `炸板率 ${rate ?? '—'}%`,
  disclaimer: '数字来自本机行情库，AI 只做解释。不构成投资建议。',
  basisBreadth: (up: number, down: number, ratio: number | null | undefined) =>
    `上涨 ${up} 家、下跌 ${down} 家，上涨占比 ${ratio ?? '—'}%`,
  basisIndex: (avg: number) => `主要指数平均 ${avg > 0 ? '+' : ''}${avg.toFixed(2)}%`,
  basisLimit: (diff: number) => `涨跌停差 ${diff > 0 ? '+' : ''}${diff}`,
}

const CN_NUM = ['一', '二', '三', '四', '五', '六', '七']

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

/**
 * 盘面信号档位：由情绪分按固定档位翻译成人话（规则，不是模型）。
 * 和 DSA 那句「98/100（强势，可进攻）」同性质，但档位边界写死在这里，可复算。
 */
export function signalBand(score?: number | null): string {
  if (score === null || score === undefined) return '—'
  if (score >= 75) return '强势，可进攻'
  if (score >= 60) return '偏多，不追高'
  if (score >= 40) return '中性，等确认'
  if (score >= 25) return '偏弱，防守'
  return '弱势，空仓等待'
}

/** 信号依据：只用库里的数拼一句话，模型不参与。 */
export function signalBasis(structured?: ReviewStructured | null): string {
  const breadth = structured?.breadth
  const parts: string[] = []
  if (breadth?.up !== null && breadth?.up !== undefined && breadth?.down !== null && breadth?.down !== undefined) {
    parts.push(REVIEW_TEXTS_ZH.basisBreadth(breadth.up, breadth.down, breadth.up_ratio))
  }
  const changes = (structured?.indices || [])
    .map(item => item.change_pct)
    .filter((value): value is number => typeof value === 'number')
  if (changes.length) {
    const avg = changes.reduce((sum, value) => sum + value, 0) / changes.length
    parts.push(REVIEW_TEXTS_ZH.basisIndex(avg))
  }
  const limitUp = breadth?.limit_up
  const limitDown = breadth?.limit_down
  if (limitUp !== null && limitUp !== undefined && limitDown !== null && limitDown !== undefined) {
    parts.push(REVIEW_TEXTS_ZH.basisLimit(limitUp - limitDown))
  }
  return parts.join('；') || REVIEW_TEXTS_ZH.dash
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
      const res = await runReview(target)
      await loadList()
      // 重跑会新建一份（新 id），页面此前仍停在旧那份上，所以重跑完必须切过去并读它；
      // 否则要手动刷新才看到（用户 2026-12-17 第 2 条）。
      const nextId = res?.id ?? activeId
      if (nextId != null) {
        setActiveId(nextId)
        await loadDetail(nextId)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }, [detail?.trade_date, items, activeId, loadList, loadDetail])

  const structured = detail?.payload?.structured
  const narrative = detail?.payload?.narrative
  const dropped = detail?.payload?.numbers_dropped || {}
  const isRunning = detail?.status === 'running'
  const isFailed = detail?.status === 'failed'

  // 正在生成时每 3 秒自动拉一次详情（重跑之后不用手动刷新就能看到结果）
  useEffect(() => {
    if (!isRunning || activeId == null) return
    const timer = window.setInterval(() => {
      void loadDetail(activeId)
      void loadList()
    }, 3000)
    return () => window.clearInterval(timer)
  }, [isRunning, activeId, loadDetail, loadList])

  const narrativeMissing = useMemo(
    () => !narrative || !(narrative.summary || narrative.rotation || narrative.risk),
    [narrative]
  )

  const sectors = structured?.sectors
  const topIndustry: ReviewSectorItem | undefined = sectors?.industry?.top?.[0]
  const ladder = structured?.ladder

  return (
    // 整页不滚：外层锁高，滚动条只出现在左右两列内部。
    // 用 fixed inset-0 而不是 h-screen：复盘页挂在上游 <main class="pt-6 pb-6 …"> 里，
    // 那层上下内边距会把「100vh 的子元素」撑出 48px，整页就又能滚了（实测 848 > 800）。
    // fixed 让本页脱离上游布局流，高度恒等于视口，且不用改上游那一行。
    <div
      className="fixed inset-0 flex flex-col overflow-hidden bg-[#080c16] text-slate-200"
      data-testid="review-root"
    >
      <div className="mx-auto flex min-h-0 w-full max-w-[1500px] flex-1 gap-4 p-4">
        {/* 左：每日列表（自己的滚动区） */}
        <aside className="flex min-h-0 w-[236px] shrink-0 flex-col">
          <div className="mb-2 flex shrink-0 items-center justify-between">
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
          <div
            className="min-h-0 flex-1 space-y-1 overflow-y-auto scrollbar pr-1"
            data-testid="review-day-list"
          >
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

        {/* 右：详情（自己的滚动区） */}
        <main
          className="min-h-0 min-w-0 flex-1 space-y-3 overflow-y-auto scrollbar pr-1"
          data-testid="review-detail-scroll"
        >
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
              <header className="flex flex-wrap items-start justify-between gap-2 rounded-xl border border-cyan-500/20 bg-[#0b1220] px-4 py-3">
                <div>
                  <div className="text-[10px] font-semibold tracking-[0.2em] text-cyan-500/70">
                    {REVIEW_TEXTS_ZH.marketReview}
                  </div>
                  <div className="mt-0.5 flex items-baseline gap-3">
                    <h1 className="text-xl font-bold text-white">{REVIEW_TEXTS_ZH.title}</h1>
                    <span className="rounded border border-cyan-500/30 bg-cyan-500/10 px-1.5 py-0.5 text-[10px] tracking-wider text-cyan-300">
                      {REVIEW_TEXTS_ZH.onMarket}
                    </span>
                    {detail.kind === 'skeleton' && (
                      <span className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[11px] text-amber-300">
                        {REVIEW_TEXTS_ZH.skeleton}
                      </span>
                    )}
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                    <span className="font-mono text-slate-300">{detail.trade_date}</span>
                    {structured?.sentiment && (
                      <span className={cn('font-semibold', scoreColor(structured.sentiment.score))}>
                        {REVIEW_TEXTS_ZH.headSentiment(
                          structured.sentiment.score,
                          structured.sentiment.label
                        )}
                      </span>
                    )}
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
                  </div>
                </div>
                <button
                  type="button"
                  data-testid="review-rerun"
                  onClick={() => void rerun()}
                  disabled={busy}
                  className="flex items-center gap-1 rounded border border-cyan-500/40 px-2 py-1 text-xs text-cyan-300 hover:bg-cyan-500/10 disabled:opacity-50"
                >
                  <RefreshCw className={cn('h-3.5 w-3.5', busy && 'animate-spin')} />
                  {busy ? REVIEW_TEXTS_ZH.rerunning : REVIEW_TEXTS_ZH.rerun}
                </button>
              </header>

              {isRunning && (
                <div className="flex items-center gap-2 rounded-lg border border-cyan-500/30 bg-cyan-500/5 px-3 py-2 text-xs text-cyan-300">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" /> {REVIEW_TEXTS_ZH.runningHint}
                </div>
              )}

              {isFailed && (
                <div className="flex items-start gap-2 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <div>{REVIEW_TEXTS_ZH.failedHint(detail.error || REVIEW_TEXTS_ZH.unknownReason)}</div>
                </div>
              )}

              {detail.payload?.ai_error && detail.kind !== 'skeleton' && (
                <div className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <div>{detail.payload.ai_error}</div>
                </div>
              )}

              {/* 四张概览卡（DSA 同款一排四张，只放一眼可判的数，叙述留给下面分节） */}
              <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                <Card icon={<ScrollText className="h-3.5 w-3.5" />} title={REVIEW_TEXTS_ZH.summary}>
                  <div className="line-clamp-2 text-sm font-semibold text-white">
                    {narrative?.headline || REVIEW_TEXTS_ZH.dash}
                  </div>
                  <div className="mt-1 text-[11px] text-slate-500">{detail.trade_date}</div>
                </Card>

                <Card icon={<Gauge className="h-3.5 w-3.5" />} title={REVIEW_TEXTS_ZH.sentiment}>
                  <div className="flex items-end gap-2">
                    <span className={cn('text-2xl font-bold', scoreColor(structured?.sentiment?.score))}>
                      {structured?.sentiment?.score ?? '—'}
                    </span>
                    <span className="mb-1 text-[11px] text-slate-400">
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
                  <div className="text-sm font-semibold text-white">
                    {topIndustry
                      ? REVIEW_TEXTS_ZH.topSector(topIndustry.name, topIndustry.change_pct)
                      : REVIEW_TEXTS_ZH.dash}
                  </div>
                  <div className="mt-1 text-[11px] text-slate-500">{detail.trade_date}</div>
                </Card>

                <Card icon={<ShieldAlert className="h-3.5 w-3.5" />} title={REVIEW_TEXTS_ZH.risk}>
                  <div className="text-sm font-semibold text-white">
                    {REVIEW_TEXTS_ZH.brokenRate(structured?.breadth?.broken_rate)}
                  </div>
                  <div className="mt-1 text-[11px] text-slate-500">{detail.trade_date}</div>
                </Card>
              </div>

              {/* 结构化大盘数据：只放四个总量数 + 连板梯队，表格挪到下面的「二、三」 */}
              <section className="rounded-xl border border-white/10 bg-[#0b1220] p-4">
                <div className="mb-3 flex items-center gap-1.5 text-xs font-semibold text-cyan-300">
                  <Layers className="h-3.5 w-3.5" />
                  {REVIEW_TEXTS_ZH.structured}
                </div>
                <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                  <Stat label={REVIEW_TEXTS_ZH.up} value={structured?.breadth?.up ?? '—'} tone="up" />
                  <Stat label={REVIEW_TEXTS_ZH.down} value={structured?.breadth?.down ?? '—'} tone="down" />
                  <Stat
                    label={REVIEW_TEXTS_ZH.limitUpDown}
                    value={`${structured?.breadth?.limit_up ?? '—'} / ${structured?.breadth?.limit_down ?? '—'}`}
                  />
                  <Stat
                    label={REVIEW_TEXTS_ZH.amount}
                    value={
                      structured?.turnover?.amount_yi ? `${structured.turnover.amount_yi} 亿` : '—'
                    }
                    hint={
                      structured?.turnover?.change_pct !== null &&
                      structured?.turnover?.change_pct !== undefined
                        ? REVIEW_TEXTS_ZH.turnoverNote(structured.turnover.change_pct)
                        : undefined
                    }
                  />
                </div>
                {ladder && (
                  <div className="mt-3 text-[11px] text-slate-500">
                    {REVIEW_TEXTS_ZH.ladder}：
                    {ladder.buckets?.length
                      ? REVIEW_TEXTS_ZH.ladderText(ladder.max_streak ?? 0, ladder.buckets)
                      : REVIEW_TEXTS_ZH.ladderNone}
                  </div>
                )}
              </section>

              {/* 一、盘面总览 */}
              <Block no={CN_NUM[0]} title={REVIEW_TEXTS_ZH.sectionOverview}>
                <div className="grid gap-3 md:grid-cols-2">
                  <div className="rounded-lg border border-white/5 bg-white/[0.02] px-3 py-2">
                    <div className="text-[11px] text-slate-500">{REVIEW_TEXTS_ZH.signal}</div>
                    <div className="mt-0.5 flex items-baseline gap-2">
                      <span className={cn('text-lg font-bold', scoreColor(structured?.sentiment?.score))}>
                        {structured?.sentiment?.score ?? '—'}
                        <span className="text-xs font-normal text-slate-500">
                          {' '}
                          {REVIEW_TEXTS_ZH.perHundred}
                        </span>
                      </span>
                      <span className="text-xs text-slate-300">{signalBand(structured?.sentiment?.score)}</span>
                    </div>
                  </div>
                  <div className="rounded-lg border border-white/5 bg-white/[0.02] px-3 py-2">
                    <div className="text-[11px] text-slate-500">{REVIEW_TEXTS_ZH.signalBasis}</div>
                    <div className="mt-0.5 text-xs leading-5 text-slate-300">{signalBasis(structured)}</div>
                  </div>
                </div>

                <div className="mt-3">
                  <div className="mb-1 text-[11px] text-slate-500">{REVIEW_TEXTS_ZH.overviewText}</div>
                  <Section text={narrative?.summary} dropped={dropped.summary} missing={narrativeMissing} />
                </div>

                <div className="mt-3 overflow-x-auto scrollbar">
                  <table className="w-full text-xs">
                    <thead className="text-slate-500">
                      <tr>
                        <th className="py-1 text-left font-normal">{REVIEW_TEXTS_ZH.metrics}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.metricValue}</th>
                        <th className="py-1 pl-4 text-left font-normal">{REVIEW_TEXTS_ZH.observe}</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr className="border-t border-white/5">
                        <td className="py-1.5 text-slate-300">{REVIEW_TEXTS_ZH.metricBreadth}</td>
                        <td className="py-1.5 text-right font-mono text-slate-200">
                          {`${structured?.breadth?.up ?? '—'} / ${structured?.breadth?.down ?? '—'} / ${structured?.breadth?.flat ?? '—'}`}
                        </td>
                        <td className="py-1.5 pl-4 text-slate-500">
                          {REVIEW_TEXTS_ZH.breadthNote(structured?.breadth?.up_ratio)}
                        </td>
                      </tr>
                      <tr className="border-t border-white/5">
                        <td className="py-1.5 text-slate-300">{REVIEW_TEXTS_ZH.metricLimitDiff}</td>
                        <td className="py-1.5 text-right font-mono text-slate-200">
                          {structured?.breadth?.limit_up !== undefined &&
                          structured?.breadth?.limit_down !== undefined
                            ? `${(structured.breadth.limit_up ?? 0) - (structured.breadth.limit_down ?? 0) > 0 ? '+' : ''}${(structured.breadth.limit_up ?? 0) - (structured.breadth.limit_down ?? 0)}`
                            : '—'}
                        </td>
                        <td className="py-1.5 pl-4 text-slate-500">
                          {REVIEW_TEXTS_ZH.limitNote(structured?.breadth?.broken, structured?.breadth?.broken_rate)}
                        </td>
                      </tr>
                      <tr className="border-t border-white/5">
                        <td className="py-1.5 text-slate-300">{REVIEW_TEXTS_ZH.metricAmount}</td>
                        <td className="py-1.5 text-right font-mono text-slate-200">
                          {structured?.turnover?.amount_yi ?? '—'}
                        </td>
                        <td className="py-1.5 pl-4 text-slate-500">
                          {REVIEW_TEXTS_ZH.turnoverNote(structured?.turnover?.change_pct)}
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </Block>

              {/* 二、指数结构 */}
              <Block no={CN_NUM[1]} title={REVIEW_TEXTS_ZH.sectionIndex}>
                {structured?.indices_source === 'tencent' ? (
                  <div
                    className="mb-2 flex items-center gap-1.5 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-[11px] text-amber-300"
                    data-fork-review-index-source="tencent"
                    title={REVIEW_TEXTS_ZH.indexFallbackHint}
                  >
                    <span className="rounded bg-amber-500/20 px-1">{REVIEW_TEXTS_ZH.indexFallback}</span>
                    <span className="text-amber-200/80">{REVIEW_TEXTS_ZH.indexFallbackHint}</span>
                  </div>
                ) : null}
                <div className="overflow-x-auto scrollbar">
                  <table className="w-full text-xs">
                    <thead className="text-slate-500">
                      <tr>
                        <th className="py-1 text-left font-normal">{REVIEW_TEXTS_ZH.index}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.latest}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.changePct}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.open}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.high}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.low}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.amplitude}</th>
                        <th className="py-1 text-right font-normal">{REVIEW_TEXTS_ZH.indexAmount}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(structured?.indices || []).map((item: ReviewIndex) => (
                        <tr key={item.code} className="border-t border-white/5">
                          <td className="py-1.5 text-slate-300">{item.name}</td>
                          <td className="py-1.5 text-right font-mono text-slate-200">{fmt(item.close)}</td>
                          <td className={cn('py-1.5 text-right font-mono', pctClass(item.change_pct))}>
                            {fmt(item.change_pct)}%
                          </td>
                          <td className="py-1.5 text-right font-mono text-slate-400">{fmt(item.open)}</td>
                          <td className="py-1.5 text-right font-mono text-slate-400">{fmt(item.high)}</td>
                          <td className="py-1.5 text-right font-mono text-slate-400">{fmt(item.low)}</td>
                          <td className="py-1.5 text-right font-mono text-slate-400">{fmt(item.amplitude)}%</td>
                          <td className="py-1.5 text-right font-mono text-slate-400">{fmt(item.amount_yi, 0)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Block>

              {/* 三、板块主线 */}
              <Block no={CN_NUM[2]} title={REVIEW_TEXTS_ZH.sectionSectors}>
                {sectors?.available ? (
                  <div className="grid gap-3 md:grid-cols-2">
                    <SectorRank
                      title={`${REVIEW_TEXTS_ZH.industry} · ${REVIEW_TEXTS_ZH.leading}`}
                      items={sectors.industry?.top}
                      tone="up"
                    />
                    <SectorRank
                      title={`${REVIEW_TEXTS_ZH.industry} · ${REVIEW_TEXTS_ZH.lagging}`}
                      items={sectors.industry?.bottom}
                      tone="down"
                    />
                    <SectorRank
                      title={`${REVIEW_TEXTS_ZH.concept} · ${REVIEW_TEXTS_ZH.leading}`}
                      items={sectors.concept?.top}
                      tone="up"
                    />
                    <SectorRank
                      title={`${REVIEW_TEXTS_ZH.concept} · ${REVIEW_TEXTS_ZH.lagging}`}
                      items={sectors.concept?.bottom}
                      tone="down"
                    />
                  </div>
                ) : (
                  <div className="rounded border border-white/5 bg-white/[0.02] px-3 py-2 text-[11px] text-slate-500">
                    {REVIEW_TEXTS_ZH.sectorsMissingWith(
                      detail.kind === 'skeleton'
                        ? REVIEW_TEXTS_ZH.skeletonSectorReason
                        : sectors?.reason || REVIEW_TEXTS_ZH.sectorsMissing
                    )}
                  </div>
                )}
              </Block>

              {/* 四、资金与情绪 */}
              <Block no={CN_NUM[3]} title={REVIEW_TEXTS_ZH.sectionFunds}>
                <Section text={narrative?.rotation} dropped={dropped.rotation} missing={narrativeMissing} />
              </Block>

              {/* 五、策略框架（消息催化已删除：本页没有新闻源，不留空节、也不编造催化） */}
              <Block no={CN_NUM[4]} title={REVIEW_TEXTS_ZH.sectionStrategy}>
                <div className="grid gap-3 md:grid-cols-2">
                  <div>
                    <div className="mb-1 flex items-center gap-1 text-[11px] text-cyan-300">
                      <BarChart3 className="h-3 w-3" /> {REVIEW_TEXTS_ZH.plan}
                    </div>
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
                  </div>
                  <div>
                    <div className="mb-1 flex items-center gap-1 text-[11px] text-amber-300">
                      <ShieldAlert className="h-3 w-3" /> {REVIEW_TEXTS_ZH.invalidators}
                    </div>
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
                  </div>
                </div>
              </Block>

              {/* 六、风险提示 */}
              <Block no={CN_NUM[5]} title={REVIEW_TEXTS_ZH.sectionRisk}>
                <Section text={narrative?.risk} dropped={dropped.risk} missing={narrativeMissing} />
                <p className="mt-2 text-[11px] text-slate-600">{REVIEW_TEXTS_ZH.disclaimer}</p>
              </Block>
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
      <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold text-cyan-300">
        {icon}
        {title}
      </div>
      {children}
    </div>
  )
}

/** DSA 那种带编号的分节块：标题行「一、盘面总览」+ 分隔线 + 内容。 */
function Block({
  no,
  title,
  children,
}: {
  no: string
  title: string
  children: React.ReactNode
}) {
  return (
    <section className="rounded-xl border border-white/10 bg-[#0b1220]">
      <div className="border-b border-white/5 px-4 py-2">
        <h2 className="text-sm font-semibold text-white">
          <span className="text-cyan-400">
            {no}、{title}
          </span>
        </h2>
      </div>
      <div className="px-4 py-3">{children}</div>
    </section>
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

/** 板块排行（带名次），DSA 的「板块主线」是四张 1-5 名的小表。 */
function SectorRank({
  title,
  items,
  tone,
}: {
  title: string
  items?: ReviewSectorItem[] | null
  tone: 'up' | 'down'
}) {
  const list = items || []
  return (
    <div className="rounded-lg border border-white/5 bg-white/[0.02] p-2">
      <div
        className={cn(
          'mb-1 flex items-center gap-1 text-[11px] font-semibold',
          tone === 'up' ? 'text-market-up' : 'text-market-down'
        )}
      >
        {tone === 'up' ? <TrendingUp className="h-3 w-3" /> : <TrendingDown className="h-3 w-3" />}
        {title}
      </div>
      {list.length === 0 && <div className="text-[11px] text-slate-600">{REVIEW_TEXTS_ZH.dash}</div>}
      <table className="w-full text-[11px]">
        <tbody>
          {list.map((item, index) => (
            <tr key={`${item.name}-${index}`} className="border-t border-white/[0.04] first:border-t-0">
              <td className="w-4 py-0.5 text-slate-600">{index + 1}</td>
              <td className="py-0.5 text-slate-300">{item.name}</td>
              <td className={cn('py-0.5 text-right font-mono', pctClass(item.change_pct))}>
                {item.change_pct > 0 ? '+' : ''}
                {item.change_pct}%
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export default ForkMarketReviewPage
