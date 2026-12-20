/**
 * 「回踩买点」独立页（/pullback）—— 分析页「回踩买点」按钮新窗口打开。
 *
 * 左栏：每个交易日一条（有清单才列），点一条切右边。
 * 右栏：那一天的清单表 + 操作列（深度分析2 / 历史曲线对照）。
 *
 * 清单怎么来的
 * -----------
 * 与股票推荐同一个每日定时链（先推荐、后回踩买点，串行）：按「启动阳线 → 缩量回踩
 * 不破 → 止跌 K 线」五条规则筛出候选，再逐只回放历史打分，结果按天落库。
 *
 * 两条口径
 * --------
 * 1. **买入点** = 止跌 K 线当日收盘价；**止损点** = 回踩低点下方 2.5%（跌破就走）。
 * 2. 分数 = 期望值 × 10（0 分 = 不赚不赔），与条件列表同口径；它不是买入建议。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertTriangle, Loader2, RefreshCw } from 'lucide-react'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { ForkDailyTabs } from '@/components/fork/ForkDailyTabs'
import {
  COPY_CODE_TEXTS_ZH,
  ForkStockActions,
  ForkStockActionsProvider,
  copyStockLabel,
  useForkStockActions,
} from '@/components/fork/ForkStockActions'
import { useToast } from '@panwatch/base-ui/components/ui/toast'
import { bareCode } from '@/lib/symbol-code'
import {
  getPullbackDates,
  getPullbackDay,
  runPullback,
  type PullbackDateItem,
  type PullbackDay,
  type PullbackItem,
} from '@/lib/pullback-api'

export const PULLBACK_TEXTS_ZH = {
  title: '回踩买点',
  subtitle:
    '每天盘后：启动阳线之后的缩量回踩、不破启动开盘价、出现止跌 K 线 → 逐只回放历史打分。',
  empty: '还没有任何回踩买点清单。等到当晚定时作业跑完，或者点右上角「立即生成」。',
  emptyDay: '这一天的清单是空的（没有符合条件的回踩形态，或者还没跑完）。',
  noDate: '选择左边任意一天查看那一份清单。',
  running: '正在生成，通常 5–15 分钟…',
  generate: '立即生成',
  generating: '已开始…',
  loadFailed: (m: string) => `读取失败：${m}`,
  runFailed: (m: string) => `生成失败：${m}`,
  columns: {
    symbol: '代码',
    name: '名称',
    entry: '买入点',
    stop: '止损点',
    resist: '压力位',
    score: '分数 S',
    prob: '胜率 P',
    samples: '样本 N',
    start: '启动日',
    days: '回踩天数',
    vol: '缩量比',
    signal: '止跌形态',
    actions: '操作',
  },
  entryHint: '止跌 K 线当日收盘价（第一批试仓参考价）',
  stopHint: '回踩低点下方 2.5%；跌破就走，不等收盘',
  resistHint: '回踩前的高点（启动阳线到回踩前一段的最高价）；放量站上去才算右侧确认',
  scoreHint: '期望值 × 10（0 分 = 不赚不赔）。只说明这种形态历史怎么走，不是买入建议。',
  datesTitle: (n: number) => `有清单的交易日（${n}）`,
  countUnit: (n: number) => `${n} 只`,
  caveat:
    '回踩买点只有「回踩低点下方 2.5%」这一条止损纪律：买错一半是常态，收益来自盈亏比（约 3:1），不是判断有多准。',
  copyHint: '点代码复制「代码 名称」',
  detailHint: '点名称看详情（弹窗）',
  copyBlocked: COPY_CODE_TEXTS_ZH.blocked,
  copyFailed: COPY_CODE_TEXTS_ZH.failed,
  copied: COPY_CODE_TEXTS_ZH.done,
}

const CARD = 'rounded-xl border border-cyan-500/20 bg-[#0b1220]/80'

function pct(value?: number | null) {
  return value == null || !Number.isFinite(value) ? '—' : `${value.toFixed(1)}%`
}

function num(value?: number | null, digits = 2) {
  return value == null || !Number.isFinite(value) ? '—' : value.toFixed(digits)
}

export default function ForkPullbackPage() {
  return (
    <ForkStockActionsProvider>
      <ForkPullbackContent />
    </ForkStockActionsProvider>
  )
}

function ForkPullbackContent() {
  const { toast } = useToast()
  const actions = useForkStockActions()
  const [dates, setDates] = useState<PullbackDateItem[]>([])
  const [active, setActive] = useState<string | null>(null)
  const [day, setDay] = useState<PullbackDay | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const loadDates = useCallback(async () => {
    try {
      const response = await getPullbackDates(120)
      setDates(response.items || [])
      setActive(prev => prev ?? response.items?.[0]?.pb_date ?? null)
    } catch (exc) {
      setError(PULLBACK_TEXTS_ZH.loadFailed((exc as Error).message))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadDates()
  }, [loadDates])

  useEffect(() => {
    if (!active) {
      setDay(null)
      return
    }
    let cancelled = false
    setLoading(true)
    void getPullbackDay(active)
      .then(response => {
        if (!cancelled) setDay(response)
      })
      .catch((exc: Error) => {
        if (!cancelled) setError(PULLBACK_TEXTS_ZH.loadFailed(exc.message))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [active])

  const running = day?.run?.status === 'running'
  const items = useMemo<PullbackItem[]>(() => day?.items ?? [], [day])

  /** 点代码 → 复制「代码 名称」（与分析页同一口径） */
  const onCopyCode = useCallback(
    (item: PullbackItem) => {
      const text = [bareCode(item.symbol) || item.symbol, item.name || ''].filter(Boolean).join(' ')
      void copyStockLabel(item.symbol, item.name).then(outcome => {
        if (outcome === 'copied') toast(PULLBACK_TEXTS_ZH.copied(text), 'success')
        else toast(outcome === 'blocked' ? PULLBACK_TEXTS_ZH.copyBlocked : PULLBACK_TEXTS_ZH.copyFailed, 'error')
      })
    },
    [toast],
  )

  /** 点名称 → 详情弹窗（分析页「详情」那颗的 StockInsightModal） */
  const onOpenDetail = useCallback(
    (item: PullbackItem) => {
      actions?.open('insight', { symbol: bareCode(item.symbol) || item.symbol, name: item.name || '', market: 'CN' })
    },
    [actions],
  )

  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(() => {
      void loadDates()
      if (active) void getPullbackDay(active).then(setDay).catch(() => {})
    }, 15000)
    return () => window.clearInterval(timer)
  }, [running, loadDates, active])

  const onGenerate = async () => {
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      const response = await runPullback(active ?? undefined)
      if (!response.started) {
        setError(PULLBACK_TEXTS_ZH.generate + '：' + (response.reason || '已经在跑'))
      }
      await loadDates()
    } catch (exc) {
      setError(PULLBACK_TEXTS_ZH.runFailed((exc as Error).message))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 flex flex-col overflow-hidden bg-[#080c16] text-slate-200">
      <div className="mx-auto flex min-h-0 w-full max-w-[1500px] flex-1 flex-col px-4 pt-4">
        <header className="flex shrink-0 flex-col gap-2.5">
          {/* 顶部切换条：居中、单独一行；与「股票推荐」「模型预测」页共用（应用内切换） */}
          <ForkDailyTabs active="pullback" />
          {/* 第二行：说明文字在左、立即生成在右，左右边界与下面的内容列对齐 */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-slate-400">{PULLBACK_TEXTS_ZH.subtitle}</span>
            <div className="flex shrink-0 items-center gap-2">
              {running && (
                <span className="flex items-center gap-1 text-xs text-amber-300">
                  <Loader2 className="h-3 w-3 animate-spin" />
                  {PULLBACK_TEXTS_ZH.running}
                </span>
              )}
              <Button size="sm" variant="outline" onClick={() => void onGenerate()} disabled={busy}>
                <RefreshCw className={`mr-1 h-3.5 w-3.5 ${busy ? 'animate-spin' : ''}`} />
                {busy ? PULLBACK_TEXTS_ZH.generating : PULLBACK_TEXTS_ZH.generate}
              </Button>
            </div>
          </div>
        </header>

        <div className="flex min-h-0 flex-1 gap-4 pt-3">
        <aside className="flex min-h-0 w-[236px] shrink-0 flex-col">
          <div className="pb-2 text-xs text-slate-400">
            {PULLBACK_TEXTS_ZH.datesTitle(dates.length)}
          </div>
          <div className="min-h-0 flex-1 space-y-1 overflow-y-auto scrollbar pr-1" data-fork-pullback-dates="1">
            {dates.map(item => (
              <button
                key={item.pb_date}
                type="button"
                data-fork-pullback-date={item.pb_date}
                onClick={() => setActive(item.pb_date)}
                className={`flex w-full items-center justify-between rounded-lg border px-2 py-1.5 text-left text-xs transition ${
                  active === item.pb_date
                    ? 'border-cyan-400/60 bg-cyan-400/10 text-cyan-200'
                    : 'border-white/5 bg-[#0b1220]/60 text-slate-300 hover:border-cyan-400/30'
                }`}
              >
                <span className="font-mono">{item.pb_date}</span>
                <span className="flex items-center gap-2 text-[11px] text-slate-400">
                  <span>{PULLBACK_TEXTS_ZH.countUnit(item.total)}</span>
                  {item.avg_score != null && (
                    <span className="text-cyan-300">{item.avg_score.toFixed(0)}</span>
                  )}
                </span>
              </button>
            ))}
            {!dates.length && !loading && (
              <p className="p-2 text-xs text-slate-500">{PULLBACK_TEXTS_ZH.empty}</p>
            )}
          </div>
        </aside>

        <main className="min-h-0 min-w-0 flex-1 overflow-y-auto scrollbar pr-1">
          {error && (
            <div className="mb-3 flex items-center gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 p-2 text-xs text-rose-300">
              <AlertTriangle className="h-3.5 w-3.5" />
              {error}
            </div>
          )}
          {!active && <p className="p-3 text-sm text-slate-500">{PULLBACK_TEXTS_ZH.noDate}</p>}
          {active && !items.length && !loading && (
            <p className="p-3 text-sm text-slate-500">{PULLBACK_TEXTS_ZH.emptyDay}</p>
          )}
          {items.length > 0 && (
            <div className={`${CARD} overflow-x-auto scrollbar`}>
              <table className="w-full min-w-[1100px] text-xs">
                <thead className="bg-white/5 text-[11px] text-slate-400">
                  <tr>
                    <th className="px-2 py-2 text-left">{PULLBACK_TEXTS_ZH.columns.symbol}</th>
                    <th className="px-2 py-2 text-left">{PULLBACK_TEXTS_ZH.columns.name}</th>
                    <th className="px-2 py-2 text-right" title={PULLBACK_TEXTS_ZH.entryHint}>
                      {PULLBACK_TEXTS_ZH.columns.entry}
                    </th>
                    <th className="px-2 py-2 text-right" title={PULLBACK_TEXTS_ZH.stopHint}>
                      {PULLBACK_TEXTS_ZH.columns.stop}
                    </th>
                    <th className="px-2 py-2 text-right" title={PULLBACK_TEXTS_ZH.resistHint}>
                      {PULLBACK_TEXTS_ZH.columns.resist}
                    </th>
                    <th className="px-2 py-2 text-right" title={PULLBACK_TEXTS_ZH.scoreHint}>
                      {PULLBACK_TEXTS_ZH.columns.score}
                    </th>
                    <th className="px-2 py-2 text-right">{PULLBACK_TEXTS_ZH.columns.prob}</th>
                    <th className="px-2 py-2 text-right">{PULLBACK_TEXTS_ZH.columns.samples}</th>
                    <th className="px-2 py-2 text-left">{PULLBACK_TEXTS_ZH.columns.start}</th>
                    <th className="px-2 py-2 text-right">{PULLBACK_TEXTS_ZH.columns.days}</th>
                    <th className="px-2 py-2 text-right">{PULLBACK_TEXTS_ZH.columns.vol}</th>
                    <th className="px-2 py-2 text-left">{PULLBACK_TEXTS_ZH.columns.signal}</th>
                    <th className="px-2 py-2 text-right">{PULLBACK_TEXTS_ZH.columns.actions}</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map(item => (
                    <tr key={item.symbol} className="border-t border-white/5 hover:bg-white/5">
                      <td className="px-2 py-1.5" data-fork-pullback-cell="code">
                        <button
                          type="button"
                          title={PULLBACK_TEXTS_ZH.copyHint}
                          data-fork-copy-code={bareCode(item.symbol) || '—'}
                          onClick={() => onCopyCode(item)}
                          className="font-mono text-cyan-300 hover:underline"
                        >
                          {bareCode(item.symbol) || '—'}
                        </button>
                      </td>
                      <td className="px-2 py-1.5 text-slate-200" data-fork-pullback-cell="name">
                        <button
                          type="button"
                          title={PULLBACK_TEXTS_ZH.detailHint}
                          data-fork-open-detail={bareCode(item.symbol) || '—'}
                          onClick={() => onOpenDetail(item)}
                          className="hover:text-cyan-300 hover:underline"
                        >
                          {item.name || '—'}
                        </button>
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono text-amber-200">
                        {num(item.entry_price)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono text-rose-300">
                        {num(item.stop_price)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono text-emerald-200">
                        {num(item.resist_price)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono text-cyan-200">
                        {num(item.analog_score, 1)}
                      </td>
                      <td className="px-2 py-1.5 text-right">{pct(item.analog_prob)}</td>
                      <td className="px-2 py-1.5 text-right text-slate-400">
                        {item.analog_samples ?? '—'}
                      </td>
                      <td className="px-2 py-1.5 font-mono text-slate-400">{item.start_date || '—'}</td>
                      <td className="px-2 py-1.5 text-right text-slate-400">
                        {item.pullback_days ?? '—'}
                      </td>
                      <td className="px-2 py-1.5 text-right text-slate-400">
                        {item.vol_ratio != null ? item.vol_ratio.toFixed(2) : '—'}
                      </td>
                      <td className="px-2 py-1.5 text-slate-300">{item.signal || '—'}</td>
                      <td className="px-2 py-1.5">
                        <ForkStockActions symbol={item.symbol} name={item.name} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {items.length > 0 && (
            <p className="mt-2 text-[11px] leading-relaxed text-slate-500">
              {PULLBACK_TEXTS_ZH.caveat}
            </p>
          )}
          </main>
        </div>
      </div>
    </div>
  )
}
