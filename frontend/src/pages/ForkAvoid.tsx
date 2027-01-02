/**
 * 「回避股票」独立页（/avoid）—— 选股四页切换条的第四项（放在「模型预测」后面）。
 *
 * 与「股票推荐」同一个版式：左栏每个交易日一条（有清单才列），右栏是那一天的
 * 回避清单表 + 操作列；顶部多一颗「失败条件列表」按钮（在「立即生成」前面），
 * 点开弹窗列出这些失败条件的历史胜率 / 期望 / 样本与当日命中数。
 *
 * 清单怎么来的
 * -----------
 * 每天盘后定时链「股票推荐 → 回踩买点 → 回避股票」的最后一步：把历史回放里
 * 胜率很低（失败概率 ≥ 60%）、期望为负的条件（见 stock_avoid_condition 表）各跑
 * 一遍条件选股，取并集，再补上模型名次与现价三列，写进 stock_avoid_daily。
 *
 * 口径（与股票推荐同口径，别混）
 * ----------------------------
 * 1. 「胜率 P」「分数 S」「样本 N」是**命中的失败条件**的平均胜率 / 平均期望分
 *    （E × 1000）/ 合计样本 —— 胜率越低、分数越负，越该回避。
 * 2. 买入点 / 止损点 / 压力位与股票推荐完全同一口径（当日收盘 / 近 20 日最低 ×
 *    0.975 / 近 20 日最高），这里只是照旧给出参考价位，**不是买入建议**。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { bareCode } from '@/lib/symbol-code'
import { AlertTriangle, Loader2, RefreshCw, ShieldAlert } from 'lucide-react'
import { Button } from '@panwatch/base-ui/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@panwatch/base-ui/components/ui/dialog'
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
  getAvoidConditions,
  getAvoidDates,
  getAvoidDay,
  runAvoid,
  type AvoidConditionItem,
  type AvoidDateItem,
  type AvoidDay,
  type AvoidItem,
} from '@/lib/avoid-api'

export const AVOID_TEXTS_ZH = {
  title: '回避股票',
  subtitle:
    '每天盘后自动算一次：把失败概率高的条件（高换手、追高这类）各跑一遍选股，取并集 —— 这些票历史上这种形态多数是亏的。',
  empty: '还没有任何回避清单。等到当晚定时作业跑完，或者点右上角「立即生成」。',
  emptyDay: '这一天的清单是空的（没有票命中失败条件，或者还没跑完）。',
  noDate: '选择左边任意一天查看那一份清单。',
  running: '正在生成，通常 1–3 分钟…',
  generate: '立即生成',
  generating: '已开始…',
  conditionsButton: '失败条件列表',
  conditionsTitle: '失败条件列表',
  conditionsDesc:
    '每条条件都用条件库同一套口径回放历史（次日开盘买入、持有 20 个交易日收盘、不扣成本）：失败概率 = 100 − 胜率。只有失败概率 ≥ 60%、样本 ≥ 300 且期望 < 0 的条件才会留在这张表里。',
  conditionsEmpty: '还没有失败条件目录：先跑一次打分脚本（scripts/score_avoid_conditions.py）。',
  conditionsLoading: '正在加载…',
  conditionsFailed: (m: string) => `读取失败条件失败：${m}`,
  conditionsCols: {
    label: '失败条件',
    description: '说明',
    failRate: '失败概率',
    prob: '胜率 P',
    expectancy: '期望 E',
    signals: '样本 N',
    hits: '今日命中',
  },
  conditionsHitsHint: (day: string | null) => (day ? `按 ${day} 的清单统计（一条票可同时命中多条）` : ''),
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
  stopHint: '近 20 个交易日最低价 × (1 − 2.5%)；跌破它说明形态已经走坏',
  resistHint: '近 20 个交易日最高价（反弹的天花板）',
  condHint: (names: string[]) => (names.length ? names.join('\n') : '（无）'),
  datesTitle: (n: number) => `有清单的交易日（${n}）`,
  countUnit: (n: number) => `${n} 只`,
  condUnit: (n: number) => `${n} 条`,
  scoreHint: '命中的失败条件的平均期望分（0 分 = 不赚不赔，负数 = 做多会亏）。越负越该回避。',
  probHint: '命中的失败条件的平均胜率（持有 20 日收盘为正的占比）。越低越该回避。',
  caveat:
    '这是「历史上这种形态多数是亏的」的统计提醒，不是下跌预测：失败条件是从历史回放里挑出来的，行情结构变化后可能失效。',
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

export default function ForkAvoidPage() {
  return (
    <ForkStockActionsProvider>
      <ForkAvoidContent />
    </ForkStockActionsProvider>
  )
}

function ForkAvoidContent() {
  const { toast } = useToast()
  const actions = useForkStockActions()
  const [dates, setDates] = useState<AvoidDateItem[]>([])
  const [active, setActive] = useState<string | null>(null)
  const [day, setDay] = useState<AvoidDay | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // 失败条件列表弹窗
  const [condOpen, setCondOpen] = useState(false)
  const [condItems, setCondItems] = useState<AvoidConditionItem[]>([])
  const [condDay, setCondDay] = useState<string | null>(null)
  const [condLoading, setCondLoading] = useState(false)
  const [condError, setCondError] = useState<string | null>(null)

  const loadDates = useCallback(async () => {
    try {
      const response = await getAvoidDates(120)
      setDates(response.items || [])
      setActive(prev => prev ?? response.items?.[0]?.avoid_date ?? null)
    } catch (exc) {
      setError(AVOID_TEXTS_ZH.loadFailed((exc as Error).message))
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
    void getAvoidDay(active)
      .then(response => {
        if (!cancelled) setDay(response)
      })
      .catch((exc: Error) => {
        if (!cancelled) setError(AVOID_TEXTS_ZH.loadFailed(exc.message))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [active])

  const loadConditions = useCallback(async () => {
    setCondLoading(true)
    setCondError(null)
    try {
      const response = await getAvoidConditions()
      setCondItems(response.items || [])
      setCondDay(response.avoid_date ?? null)
    } catch (exc) {
      setCondError(AVOID_TEXTS_ZH.conditionsFailed((exc as Error).message))
    } finally {
      setCondLoading(false)
    }
  }, [])

  const openConditions = useCallback(() => {
    setCondOpen(true)
    void loadConditions()
  }, [loadConditions])

  const running = day?.run?.status === 'running'
  const items = useMemo<AvoidItem[]>(() => day?.items ?? [], [day])

  /** 点代码 → 复制「代码 名称」（与股票推荐同一口径） */
  const onCopyCode = useCallback(
    (item: AvoidItem) => {
      const text = [bareCode(item.symbol) || item.symbol, item.name || ''].filter(Boolean).join(' ')
      void copyStockLabel(item.symbol, item.name).then(outcome => {
        if (outcome === 'copied') toast(AVOID_TEXTS_ZH.copied(text), 'success')
        else toast(outcome === 'blocked' ? AVOID_TEXTS_ZH.copyBlocked : AVOID_TEXTS_ZH.copyFailed, 'error')
      })
    },
    [toast],
  )

  /** 点名称 → 详情弹窗（与股票推荐一致） */
  const onOpenDetail = useCallback(
    (item: AvoidItem) => {
      actions?.open('insight', { symbol: bareCode(item.symbol) || item.symbol, name: item.name || '', market: 'CN' })
    },
    [actions],
  )

  // 生成中每 15 秒刷新一次左栏（跑完新一天就自己出现）
  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(() => {
      void loadDates()
      if (active) void getAvoidDay(active).then(setDay).catch(() => {})
    }, 15000)
    return () => window.clearInterval(timer)
  }, [running, loadDates, active])

  const onGenerate = async () => {
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      const response = await runAvoid(active ?? undefined)
      if (!response.started) {
        setError(AVOID_TEXTS_ZH.generate + '：' + (response.reason || '已经在跑'))
      }
      await loadDates()
    } catch (exc) {
      setError(AVOID_TEXTS_ZH.runFailed((exc as Error).message))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 flex flex-col overflow-hidden bg-[#080c16] text-slate-200">
      <div className="mx-auto flex min-h-0 w-full max-w-[1500px] flex-1 flex-col px-4 pt-4">
        <header className="flex shrink-0 flex-col gap-2.5">
          {/* 顶部切换条：股票推荐 / 回踩买点 / 模型预测 / 回避股票 */}
          <ForkDailyTabs active="avoid" />
          {/* 第二行：说明文字在左、「失败条件列表」+「立即生成」在右 */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-slate-400">{AVOID_TEXTS_ZH.subtitle}</span>
            <div className="flex shrink-0 items-center gap-2">
              {running && (
                <span className="flex items-center gap-1 text-xs text-amber-300">
                  <Loader2 className="h-3 w-3 animate-spin" />
                  {AVOID_TEXTS_ZH.running}
                </span>
              )}
              <Button
                size="sm"
                variant="outline"
                onClick={openConditions}
                data-fork-avoid-conditions-button="1"
              >
                <ShieldAlert className="mr-1 h-3.5 w-3.5" />
                {AVOID_TEXTS_ZH.conditionsButton}
              </Button>
              <Button size="sm" variant="outline" onClick={() => void onGenerate()} disabled={busy}>
                <RefreshCw className={`mr-1 h-3.5 w-3.5 ${busy ? 'animate-spin' : ''}`} />
                {busy ? AVOID_TEXTS_ZH.generating : AVOID_TEXTS_ZH.generate}
              </Button>
            </div>
          </div>
        </header>

        <div className="flex min-h-0 flex-1 gap-4 pt-3">
          <aside className="flex min-h-0 w-[236px] shrink-0 flex-col">
            <div className="pb-2 text-xs text-slate-400">
              {AVOID_TEXTS_ZH.datesTitle(dates.length)}
            </div>
            <div className="min-h-0 flex-1 space-y-1 overflow-y-auto scrollbar pr-1" data-fork-avoid-dates="1">
              {dates.map(item => (
                <button
                  key={item.avoid_date}
                  type="button"
                  data-fork-avoid-date={item.avoid_date}
                  onClick={() => setActive(item.avoid_date)}
                  className={`flex w-full items-center justify-between rounded-lg border px-2 py-1.5 text-left text-xs transition ${
                    active === item.avoid_date
                      ? 'border-cyan-400/60 bg-cyan-400/10 text-cyan-200'
                      : 'border-white/5 bg-[#0b1220]/60 text-slate-300 hover:border-cyan-400/30'
                  }`}
                >
                  <span className="font-mono">{item.avoid_date}</span>
                  <span className="flex items-center gap-2 text-[11px] text-slate-400">
                    <span>{AVOID_TEXTS_ZH.countUnit(item.total)}</span>
                    {item.avg_prob != null && <span className="text-rose-300">{item.avg_prob.toFixed(1)}%</span>}
                  </span>
                </button>
              ))}
              {!dates.length && !loading && (
                <p className="p-2 text-xs text-slate-500">{AVOID_TEXTS_ZH.empty}</p>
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
            {!active && <p className="p-3 text-sm text-slate-500">{AVOID_TEXTS_ZH.noDate}</p>}
            {active && !items.length && !loading && (
              <p className="p-3 text-sm text-slate-500">{AVOID_TEXTS_ZH.emptyDay}</p>
            )}
            {items.length > 0 && (
              <div className={`${CARD} overflow-x-auto scrollbar`}>
                <table className="w-full min-w-[1000px] text-xs">
                  <thead className="bg-white/5 text-[11px] text-slate-400">
                    <tr>
                      <th className="px-2 py-2 text-left">{AVOID_TEXTS_ZH.columns.symbol}</th>
                      <th className="px-2 py-2 text-left">{AVOID_TEXTS_ZH.columns.name}</th>
                      <th className="px-2 py-2 text-right" title={AVOID_TEXTS_ZH.entryHint}>
                        {AVOID_TEXTS_ZH.columns.entry}
                      </th>
                      <th className="px-2 py-2 text-right" title={AVOID_TEXTS_ZH.stopHint}>
                        {AVOID_TEXTS_ZH.columns.stop}
                      </th>
                      <th className="px-2 py-2 text-right" title={AVOID_TEXTS_ZH.resistHint}>
                        {AVOID_TEXTS_ZH.columns.resist}
                      </th>
                      <th className="px-2 py-2 text-right" title={AVOID_TEXTS_ZH.scoreHint}>
                        {AVOID_TEXTS_ZH.columns.score}
                      </th>
                      <th className="px-2 py-2 text-right" title={AVOID_TEXTS_ZH.probHint}>
                        {AVOID_TEXTS_ZH.columns.prob}
                      </th>
                      <th className="px-2 py-2 text-right">{AVOID_TEXTS_ZH.columns.samples}</th>
                      <th className="px-2 py-2 text-right">{AVOID_TEXTS_ZH.columns.pred}</th>
                      <th className="px-2 py-2 text-left">{AVOID_TEXTS_ZH.columns.cond}</th>
                      <th className="px-2 py-2 text-right">{AVOID_TEXTS_ZH.columns.actions}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map(item => (
                      <tr key={item.symbol} className="border-t border-white/5 hover:bg-white/5">
                        <td className="px-2 py-1.5" data-fork-avoid-cell="code">
                          <button
                            type="button"
                            title={AVOID_TEXTS_ZH.copyHint}
                            data-fork-copy-code={bareCode(item.symbol) || item.symbol}
                            onClick={() => onCopyCode(item)}
                            className="font-mono text-cyan-300 hover:underline"
                          >
                            {bareCode(item.symbol) || item.symbol}
                          </button>
                        </td>
                        <td className="px-2 py-1.5 text-slate-200" data-fork-avoid-cell="name">
                          <button
                            type="button"
                            title={AVOID_TEXTS_ZH.detailHint}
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
                          {item.resist_price != null && item.resist_price > 0 ? item.resist_price.toFixed(2) : '—'}
                        </td>
                        <td className="px-2 py-1.5 text-right font-mono text-rose-200">
                          {num(item.fail_score)}
                        </td>
                        <td className="px-2 py-1.5 text-right">{pct(item.fail_prob)}</td>
                        <td className="px-2 py-1.5 text-right text-slate-400">{item.fail_samples ?? '—'}</td>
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
                          title={AVOID_TEXTS_ZH.condHint(item.conditions || [])}
                          data-fork-avoid-cond="1"
                        >
                          {AVOID_TEXTS_ZH.condUnit(item.cond_count ?? 0)}
                          {(item.conditions || []).length > 0 && (
                            <span className="ml-1 text-[10px] text-slate-500">{item.conditions?.[0]}</span>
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
              <p className="mt-2 text-[11px] leading-relaxed text-slate-500">{AVOID_TEXTS_ZH.caveat}</p>
            )}
          </main>
        </div>
      </div>

      <Dialog open={condOpen} onOpenChange={setCondOpen}>
        <DialogContent
          className="w-[calc(100vw-2rem)] max-w-[1040px] border border-cyan-500/20 bg-[#080c16] p-4 text-slate-200 md:p-5"
          data-fork-avoid-conditions-dialog="1"
        >
          <DialogHeader>
            <DialogTitle className="text-sm text-slate-100">{AVOID_TEXTS_ZH.conditionsTitle}</DialogTitle>
            <DialogDescription className="text-[11px] leading-relaxed text-slate-400">
              {AVOID_TEXTS_ZH.conditionsDesc}
            </DialogDescription>
          </DialogHeader>
          {condError && (
            <div className="my-3 flex items-center gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 p-2 text-xs text-rose-300">
              <AlertTriangle className="h-3.5 w-3.5" />
              {condError}
            </div>
          )}
          {condLoading && (
            <p className="flex items-center gap-2 py-4 text-xs text-slate-400">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              {AVOID_TEXTS_ZH.conditionsLoading}
            </p>
          )}
          {!condLoading && !condError && !condItems.length && (
            <p className="py-4 text-xs text-slate-500">{AVOID_TEXTS_ZH.conditionsEmpty}</p>
          )}
          {!condLoading && condItems.length > 0 && (
            <div className="mt-3 max-h-[60vh] overflow-y-auto scrollbar">
              <table className="w-full min-w-[860px] text-xs">
                <thead className="bg-white/5 text-[11px] text-slate-400">
                  <tr>
                    <th className="px-2 py-2 text-left">{AVOID_TEXTS_ZH.conditionsCols.label}</th>
                    <th className="px-2 py-2 text-left">{AVOID_TEXTS_ZH.conditionsCols.description}</th>
                    <th className="px-2 py-2 text-right">{AVOID_TEXTS_ZH.conditionsCols.failRate}</th>
                    <th className="px-2 py-2 text-right">{AVOID_TEXTS_ZH.conditionsCols.prob}</th>
                    <th className="px-2 py-2 text-right">{AVOID_TEXTS_ZH.conditionsCols.expectancy}</th>
                    <th className="px-2 py-2 text-right">{AVOID_TEXTS_ZH.conditionsCols.signals}</th>
                    <th
                      className="px-2 py-2 text-right"
                      title={AVOID_TEXTS_ZH.conditionsHitsHint(condDay)}
                    >
                      {AVOID_TEXTS_ZH.conditionsCols.hits}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {condItems.map(item => (
                    <tr
                      key={item.key}
                      className="border-t border-white/5 hover:bg-white/5"
                      data-fork-avoid-condition={item.key}
                    >
                      <td className="px-2 py-1.5 text-rose-200">{item.label}</td>
                      <td className="max-w-[420px] px-2 py-1.5 text-slate-400">{item.description || '—'}</td>
                      <td className="px-2 py-1.5 text-right font-mono text-rose-300">{pct(item.fail_rate)}</td>
                      <td className="px-2 py-1.5 text-right font-mono">{pct(item.prob)}</td>
                      <td className="px-2 py-1.5 text-right font-mono text-amber-200">
                        {item.expectancy == null ? '—' : `${item.expectancy.toFixed(2)}%`}
                      </td>
                      <td className="px-2 py-1.5 text-right text-slate-400">{item.signals ?? '—'}</td>
                      <td className="px-2 py-1.5 text-right text-slate-300">{item.hits ?? 0}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  )
}
