/**
 * 「股票推荐」独立页（/pick）—— 分析页「股票推荐」按钮新窗口打开。
 *
 * 左栏：每个交易日一条（有清单才列），点一条切右边。
 * 右栏：那一天的推荐股票表 + 操作列（复用分析页那几颗入口：深度分析2 / 历史曲线对照）。
 *
 * 清单怎么来的（写在这里，避免以后把这页当成手工选股）
 * ------------------------------------------------
 * 每天盘后定时作业跑：合格条件选股 ∩ 模型预测前 10% → 交集 → 逐只回放打分 → 存
 * MySQL。所以这里显示的每一行都是**当天算完的结果**，不是实时查询。
 *
 * 两条必须写清的口径
 * ----------------
 * 1. 分数 = 期望值 × 10（0 分 = 不赚不赔），与条件列表同口径，可以直接比。
 * 2. 分数只说明「这种形态历史上出现过几次、后来 20 天怎么走」，不是买入建议。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { bareCode } from '@/lib/symbol-code'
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
import {
  getPickDates,
  getPickDay,
  runPick,
  type PickDateItem,
  type PickDay,
  type PickItem,
} from '@/lib/pick-api'

export const PICK_TEXTS_ZH = {
  title: '股票推荐',
  subtitle:
    '每天盘后自动算一次：合格条件选出的票 ∩ 模型预测前 10%，再逐只回放历史打一个分。',
  empty: '还没有任何推荐清单。等到当晚定时作业跑完，或者点右上角「立即生成」。',
  emptyDay: '这一天的清单是空的（条件与模型的交集为空，或者还没跑完）。',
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
    pred: '模型名次',
    cond: '命中条件',
    actions: '操作',
  },
  entryHint: '当天收盘价（清单是盘后生成的，次日能拿到的最近参考价）',
  stopHint: '近 20 个交易日最低价 × (1 − 2.5%)；跌破它说明形态走坏',
  resistHint: '近 20 个交易日最高价；收盘站上去才算右侧确认，站不上去就是反弹的天花板',
  condHint: (names: string[]) => (names.length ? names.join('\n') : '（无）'),
  datesTitle: (n: number) => `有清单的交易日（${n}）`,
  countUnit: (n: number) => `${n} 只`,
  condUnit: (n: number) => `${n} 条`,
  scoreHint: '期望值 × 10（0 分 = 不赚不赔）。只说明这种形态历史上怎么走，不是买入建议。',
  caveat:
    '分数是样本内的历史结果：条件是从这只票自己的形态写出来的，命中里有一部分是「形态常见」而不是「形态有效」。当多条参考之一。',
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

function num(value?: number | null, digits = 1) {
  return value == null || !Number.isFinite(value) ? '—' : value.toFixed(digits)
}

export default function ForkPickPage() {
  return (
    <ForkStockActionsProvider>
      <ForkPickContent />
    </ForkStockActionsProvider>
  )
}

function ForkPickContent() {
  const { toast } = useToast()
  const actions = useForkStockActions()
  const [dates, setDates] = useState<PickDateItem[]>([])
  const [active, setActive] = useState<string | null>(null)
  const [day, setDay] = useState<PickDay | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const loadDates = useCallback(async () => {
    try {
      const response = await getPickDates(120)
      setDates(response.items || [])
      setActive(prev => prev ?? response.items?.[0]?.pick_date ?? null)
    } catch (exc) {
      setError(PICK_TEXTS_ZH.loadFailed((exc as Error).message))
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
    void getPickDay(active)
      .then(response => {
        if (!cancelled) setDay(response)
      })
      .catch((exc: Error) => {
        if (!cancelled) setError(PICK_TEXTS_ZH.loadFailed(exc.message))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [active])

  const running = day?.run?.status === 'running'
  const items = useMemo<PickItem[]>(() => day?.items ?? [], [day])

  /** 点代码 → 复制「代码 名称」（与分析页同一口径） */
  const onCopyCode = useCallback(
    (item: PickItem) => {
      const text = [bareCode(item.symbol) || item.symbol, item.name || ''].filter(Boolean).join(' ')
      void copyStockLabel(item.symbol, item.name).then(outcome => {
        if (outcome === 'copied') toast(PICK_TEXTS_ZH.copied(text), 'success')
        else toast(outcome === 'blocked' ? PICK_TEXTS_ZH.copyBlocked : PICK_TEXTS_ZH.copyFailed, 'error')
      })
    },
    [toast],
  )

  /** 点名称 → 详情弹窗（分析页「详情」那颗的 StockInsightModal） */
  const onOpenDetail = useCallback(
    (item: PickItem) => {
      actions?.open('insight', { symbol: bareCode(item.symbol) || item.symbol, name: item.name || '', market: 'CN' })
    },
    [actions],
  )

  // 生成中每 15 秒刷新一次左栏（跑完新一天就自己出现）
  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(() => {
      void loadDates()
      if (active) void getPickDay(active).then(setDay).catch(() => {})
    }, 15000)
    return () => window.clearInterval(timer)
  }, [running, loadDates, active])

  const onGenerate = async () => {
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      const response = await runPick(active ?? undefined)
      if (!response.started) {
        setError(PICK_TEXTS_ZH.generate + '：' + (response.reason || '已经在跑'))
      }
      await loadDates()
    } catch (exc) {
      setError(PICK_TEXTS_ZH.runFailed((exc as Error).message))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 flex flex-col overflow-hidden bg-[#080c16] text-slate-200">
      <div className="mx-auto flex min-h-0 w-full max-w-[1500px] flex-1 flex-col px-4 pt-4">
        <header className="flex shrink-0 flex-col gap-2.5">
          {/* 顶部切换条：居中、单独一行；与「回踩买点」「模型预测」页共用（应用内切换） */}
          <ForkDailyTabs active="pick" />
          {/* 第二行：说明文字在左、立即生成在右，左右边界与下面的内容列对齐 */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-slate-400">{PICK_TEXTS_ZH.subtitle}</span>
            <div className="flex shrink-0 items-center gap-2">
              {running && (
                <span className="flex items-center gap-1 text-xs text-amber-300">
                  <Loader2 className="h-3 w-3 animate-spin" />
                  {PICK_TEXTS_ZH.running}
                </span>
              )}
              <Button size="sm" variant="outline" onClick={() => void onGenerate()} disabled={busy}>
                <RefreshCw className={`mr-1 h-3.5 w-3.5 ${busy ? 'animate-spin' : ''}`} />
                {busy ? PICK_TEXTS_ZH.generating : PICK_TEXTS_ZH.generate}
              </Button>
            </div>
          </div>
        </header>

        <div className="flex min-h-0 flex-1 gap-4 pt-3">
        <aside className="flex min-h-0 w-[236px] shrink-0 flex-col">
          <div className="pb-2 text-xs text-slate-400">{PICK_TEXTS_ZH.datesTitle(dates.length)}</div>
          <div className="min-h-0 flex-1 space-y-1 overflow-y-auto scrollbar pr-1" data-fork-pick-dates="1">
            {dates.map(item => (
              <button
                key={item.pick_date}
                type="button"
                data-fork-pick-date={item.pick_date}
                onClick={() => setActive(item.pick_date)}
                className={`flex w-full items-center justify-between rounded-lg border px-2 py-1.5 text-left text-xs transition ${
                  active === item.pick_date
                    ? 'border-cyan-400/60 bg-cyan-400/10 text-cyan-200'
                    : 'border-white/5 bg-[#0b1220]/60 text-slate-300 hover:border-cyan-400/30'
                }`}
              >
                <span className="font-mono">{item.pick_date}</span>
                <span className="flex items-center gap-2 text-[11px] text-slate-400">
                  <span>{PICK_TEXTS_ZH.countUnit(item.total)}</span>
                  {item.avg_score != null && <span className="text-cyan-300">{item.avg_score.toFixed(0)}</span>}
                </span>
              </button>
            ))}
            {!dates.length && !loading && (
              <p className="p-2 text-xs text-slate-500">{PICK_TEXTS_ZH.empty}</p>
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
          {!active && <p className="p-3 text-sm text-slate-500">{PICK_TEXTS_ZH.noDate}</p>}
          {active && !items.length && !loading && (
            <p className="p-3 text-sm text-slate-500">{PICK_TEXTS_ZH.emptyDay}</p>
          )}
          {items.length > 0 && (
            <div className={`${CARD} overflow-x-auto scrollbar`}>
              <table className="w-full min-w-[1000px] text-xs">
                <thead className="bg-white/5 text-[11px] text-slate-400">
                  <tr>
                    <th className="px-2 py-2 text-left">{PICK_TEXTS_ZH.columns.symbol}</th>
                    <th className="px-2 py-2 text-left">{PICK_TEXTS_ZH.columns.name}</th>
                    <th className="px-2 py-2 text-right" title={PICK_TEXTS_ZH.entryHint}>
                      {PICK_TEXTS_ZH.columns.entry}
                    </th>
                    <th className="px-2 py-2 text-right" title={PICK_TEXTS_ZH.stopHint}>
                      {PICK_TEXTS_ZH.columns.stop}
                    </th>
                    <th className="px-2 py-2 text-right" title={PICK_TEXTS_ZH.resistHint}>
                      {PICK_TEXTS_ZH.columns.resist}
                    </th>
                    <th className="px-2 py-2 text-right" title={PICK_TEXTS_ZH.scoreHint}>
                      {PICK_TEXTS_ZH.columns.score}
                    </th>
                    <th className="px-2 py-2 text-right">{PICK_TEXTS_ZH.columns.prob}</th>
                    <th className="px-2 py-2 text-right">{PICK_TEXTS_ZH.columns.samples}</th>
                    <th className="px-2 py-2 text-right">{PICK_TEXTS_ZH.columns.pred}</th>
                    <th className="px-2 py-2 text-left">{PICK_TEXTS_ZH.columns.cond}</th>
                    <th className="px-2 py-2 text-right">{PICK_TEXTS_ZH.columns.actions}</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map(item => (
                    <tr key={item.symbol} className="border-t border-white/5 hover:bg-white/5">
                      <td className="px-2 py-1.5" data-fork-pick-cell="code">
                        <button
                          type="button"
                          title={PICK_TEXTS_ZH.copyHint}
                          data-fork-copy-code={bareCode(item.symbol) || item.symbol}
                          onClick={() => onCopyCode(item)}
                          className="font-mono text-cyan-300 hover:underline"
                        >
                          {bareCode(item.symbol) || item.symbol}
                        </button>
                      </td>
                      <td className="px-2 py-1.5 text-slate-200" data-fork-pick-cell="name">
                        <button
                          type="button"
                          title={PICK_TEXTS_ZH.detailHint}
                          data-fork-open-detail={bareCode(item.symbol) || item.symbol}
                          onClick={() => onOpenDetail(item)}
                          className="hover:text-cyan-300 hover:underline"
                        >
                          {item.name || '—'}
                        </button>
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono text-amber-200">
                        {item.entry_price != null ? item.entry_price.toFixed(2) : '—'}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono text-rose-300">
                        {item.stop_price != null ? item.stop_price.toFixed(2) : '—'}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono text-emerald-200">
                        {item.resist_price != null && item.resist_price > 0
                          ? item.resist_price.toFixed(2)
                          : '—'}
                      </td>
                      <td className="px-2 py-1.5 text-right font-mono text-cyan-200">
                        {num(item.analog_score)}
                      </td>
                      <td className="px-2 py-1.5 text-right">{pct(item.analog_prob)}</td>
                      <td className="px-2 py-1.5 text-right text-slate-400">{item.analog_samples ?? '—'}</td>
                      <td className="px-2 py-1.5 text-right text-slate-400">
                        {item.pred_rank != null ? `#${item.pred_rank}` : '—'}
                        {item.pred_percentile != null && (
                          <span className="ml-1 text-[10px] text-slate-500">
                            {item.pred_percentile.toFixed(1)}
                          </span>
                        )}
                      </td>
                      <td
                        className="max-w-[260px] truncate px-2 py-1.5 text-slate-400"
                        title={PICK_TEXTS_ZH.condHint(item.conditions || [])}
                        data-fork-pick-cond="1"
                      >
                        {PICK_TEXTS_ZH.condUnit(item.cond_count ?? 0)}
                        {(item.conditions || []).length > 0 && (
                          <span className="ml-1 text-[10px] text-slate-500">
                            {(item.conditions || [])[0]}
                          </span>
                        )}
                      </td>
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
            <p className="mt-2 text-[11px] leading-relaxed text-slate-500">{PICK_TEXTS_ZH.caveat}</p>
          )}
          </main>
        </div>
      </div>
    </div>
  )
}
