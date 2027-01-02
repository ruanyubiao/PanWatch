/**
 * 「模型预测」列表页（/predict）—— 与「股票推荐」「回踩买点」同一条顶部切换条里的第三页。
 *
 * 每天 17:00 行情同步完成后，A 股管道跑一次横截面推理，把全市场名次写进
 * ``stock_predict_daily``；本页只读它（接口 ``/api/stocks/predict/*``）。
 *
 * 界面口径（用户 2026-12-20）
 * --------------------------
 * - 与 /pick、/pullback 同一个全屏布局：顶部切换条 + 左栏「有清单的交易日」+ 右侧表格；
 * - 点代码复制「代码 名称」；点名称弹**统一详情窗**（与股票推荐 / 回踩买点同款），
 *   点分位列弹**模型预测详情**（``PredictStockDialog``）；不再开新窗口；
 * - 「立即生成」手动触发一次推理（后端跑 /opt/stock/bin/predict_daily.py），轮询到新结果；
 * - 列表只放「名次 / 代码 / 名称 / 分位 / 20 日中位成交额」。
 *
 * 诚实说明（必须显示，别让人把它当成买入建议）
 * --------------------------------------------
 * 这只模型只在**最头部几十只**有一点信息（测试段 2026 全年 head AUC 0.62、
 * 头部命中率 0.18 / 基础率 0.10，但整体秩 IC 为负），所以页面写的是「多条参考
 * 之一」，不给仓位、不给目标价。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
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
import { PredictStockDialog } from '@/components/fork/PredictStockDialog'
import { bareCode } from '@/lib/symbol-code'
import { useToast } from '@panwatch/base-ui/components/ui/toast'
import { formatAmount } from '@/lib/predict-format'
import {
  getPredictDaily,
  getPredictDates,
  runPredict,
  type PredictDailyResponse,
  type PredictDateItem,
  type PredictDatesResponse,
  type PredictRow,
} from '@/lib/predict-api'

export { formatAmount }

export const PREDICT_TEXTS_ZH = {
  title: '模型预测',
  subtitle: '个股预测模型 · 每日横截面名次（1 = 最看好）',
  noData: '预测尚未生成。每天 17:00 行情同步完成后跑一次推理，跑完这里就会有数据。',
  emptyDay: '这一天的预测还没有内容（推理还没跑完，或者当天没有通过门槛的股票）。',
  noDate: '选择左边任意一天查看那一份预测。',
  loadFailed: (message: string) => `读取预测失败：${message}`,
  runFailed: (message: string) => `生成失败：${message}`,
  alreadyRunning: '已经在跑',
  generating: '正在生成，通常 1–3 分钟…',
  generateFailed: '生成失败',
  date: '交易日',
  generate: '立即生成',
  starting: '已开始…',
  rank: '名次',
  code: '代码',
  name: '名称',
  pct: '分位',
  amount: '20 日中位成交额',
  total: (n: number) => `共 ${n} 只`,
  /** 列表一次只取前 500 名（接口上限）；总量更多时说清楚，别让人以为只有这些 */
  truncated: (shown: number, total: number) => `按名次只列前 ${shown} 名（共 ${total} 只）`,
  scoredAt: (at: string) => `计算于 ${at}`,
  datesTitle: (n: number) => `有清单的交易日（${n}）`,
  countUnit: (n: number) => `${n} 只`,
  caveat:
    '这个模型只在最头部的几十只有一点信息，整体排序不成立。当参考之一，不是买入建议，也不代表涨跌概率。',
  modelLine: (version: string, features: number | null | undefined) =>
    `模型 ${version}${features ? ` · ${features} 个特征` : ''}`,
  openHint: '点代码复制「代码 名称」；点名称看详情（弹窗）；点分位看预测详情（弹窗）',
  actions: '操作',
  copyHint: '点代码复制「代码 名称」',
  detailHint: '点名称看详情（弹窗）',
  pctHint: '点分位看预测详情（弹窗）',
  copyBlocked: COPY_CODE_TEXTS_ZH.blocked,
  copyFailed: COPY_CODE_TEXTS_ZH.failed,
  copied: COPY_CODE_TEXTS_ZH.done,
}

const CARD = 'rounded-xl border border-cyan-500/20 bg-[#0b1220]/80'

/** 分位 → 颜色：最头部 5% 用青色，其余灰（不做好坏暗示，只做分层）。 */
function pctClass(pct?: number | null) {
  if (pct == null) return 'text-slate-500'
  if (pct >= 95) return 'text-cyan-300'
  if (pct >= 80) return 'text-slate-300'
  return 'text-slate-500'
}

export default function ForkPredictPage() {
  return (
    <ForkStockActionsProvider>
      <ForkPredictContent />
    </ForkStockActionsProvider>
  )
}

function ForkPredictContent() {
  const { toast } = useToast()
  const actions = useForkStockActions()
  const [dates, setDates] = useState<PredictDateItem[]>([])
  const [modelInfo, setModelInfo] = useState<PredictDatesResponse['model']>(null)
  const [date, setDate] = useState<string | null>(null)
  const [daily, setDaily] = useState<PredictDailyResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [error, setError] = useState<string | null>(null)
  /* 交易日列表读完（哪怕一条都没有）才去拉列表：否则「没有任何预测」时
     请求永远不会发，页面会一直停在转圈上。 */
  const [dateReady, setDateReady] = useState(false)
  const [detailCode, setDetailCode] = useState<string | null>(null)
  /** 点「立即生成」那一刻的 scored_at：轮询看到它变了才知道新结果已经落库 */
  const scoredBaseline = useRef<string | null>(null)

  // 初始：交易日列表（默认最新一天，或地址里的 ?date=）
  const loadDates = useCallback(async () => {
    try {
      const res = await getPredictDates(120)
      setDates(res.dates || [])
      setModelInfo(res.model ?? null)
      const fromUrl = new URLSearchParams(window.location.search).get('date')
      setDate(prev => prev ?? fromUrl ?? res.latest ?? null)
      setDateReady(true)
    } catch (err) {
      setError(PREDICT_TEXTS_ZH.loadFailed((err as Error).message))
      setDateReady(true)
    }
  }, [])

  useEffect(() => {
    void loadDates()
  }, [loadDates])

  useEffect(() => {
    if (!dateReady) return
    let alive = true
    setLoading(true)
    getPredictDaily(date, 500, 0)
      .then(res => {
        if (!alive) return
        setDaily(res)
        setError(null)
      })
      .catch((err: Error) => alive && setError(PREDICT_TEXTS_ZH.loadFailed(err.message)))
      .finally(() => alive && setLoading(false))
    return () => {
      alive = false
    }
  }, [date, dateReady])

  // 生成中每 10 秒回读一次（新结果落库 scored_at 会变），最多等 5 分钟
  useEffect(() => {
    if (!generating) return
    const startedAt = Date.now()
    const timer = window.setInterval(() => {
      if (Date.now() - startedAt > 5 * 60 * 1000) {
        setGenerating(false)
        return
      }
      void getPredictDaily(date, 500, 0)
        .then(res => {
          if (!res.trade_date) return
          setDaily(res)
          if (res.scored_at && res.scored_at !== scoredBaseline.current) setGenerating(false)
        })
        .catch(() => {})
      void loadDates()
    }, 10000)
    return () => window.clearInterval(timer)
  }, [generating, date, loadDates])

  const rows = daily?.items ?? []
  const modelLabel = useMemo(() => {
    if (!modelInfo?.version) return null
    return PREDICT_TEXTS_ZH.modelLine(modelInfo.version, modelInfo.n_features)
  }, [modelInfo])

  /** 点代码 → 复制「代码 名称」（与分析页、另两页同一口径） */
  const onCopyCode = useCallback(
    (row: PredictRow) => {
      const code = bareCode(row.code) || row.code
      const text = [code, row.name || ''].filter(Boolean).join(' ')
      void copyStockLabel(row.code, row.name).then(outcome => {
        if (outcome === 'copied') toast(PREDICT_TEXTS_ZH.copied(text), 'success')
        else toast(outcome === 'blocked' ? PREDICT_TEXTS_ZH.copyBlocked : PREDICT_TEXTS_ZH.copyFailed, 'error')
      })
    },
    [toast],
  )

  /** 点名称 → 详情弹窗（与股票推荐 / 回踩买点同一套 StockInsightModal） */
  const onOpenDetail = useCallback(
    (row: PredictRow) => {
      actions?.open('insight', {
        symbol: bareCode(row.code) || row.code,
        name: row.name || '',
        market: 'CN',
      })
    },
    [actions],
  )

  const onGenerate = async () => {
    if (busy || generating) return
    setBusy(true)
    setError(null)
    try {
      const res = await runPredict(date)
      scoredBaseline.current = daily?.scored_at ?? null
      if (!res.started) {
        setError(PREDICT_TEXTS_ZH.generateFailed + '：' + (res.reason || PREDICT_TEXTS_ZH.alreadyRunning))
      }
      setGenerating(true)
    } catch (exc) {
      setError(PREDICT_TEXTS_ZH.runFailed((exc as Error).message))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 flex flex-col overflow-hidden bg-[#080c16] text-slate-200" data-predict-page="list">
      <div className="mx-auto flex min-h-0 w-full max-w-[1500px] flex-1 flex-col px-4 pt-4">
        <header className="flex shrink-0 flex-col gap-2.5">
          {/* 顶部切换条：居中、单独一行；与「股票推荐」「回踩买点」共用（应用内切换） */}
          <ForkDailyTabs active="predict" />
          {/* 第二行：说明文字在左、立即生成在右，左右边界与下面的内容列对齐 */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-slate-400">{PREDICT_TEXTS_ZH.subtitle}</span>
            <div className="flex shrink-0 items-center gap-2">
              {generating && (
                <span className="flex items-center gap-1 text-xs text-amber-300" data-predict-generating="1">
                  <Loader2 className="h-3 w-3 animate-spin" />
                  {PREDICT_TEXTS_ZH.generating}
                </span>
              )}
              <Button
                size="sm"
                variant="outline"
                onClick={() => void onGenerate()}
                disabled={busy || generating}
                data-predict-generate-button="1"
              >
                <RefreshCw className={`mr-1 h-3.5 w-3.5 ${busy || generating ? 'animate-spin' : ''}`} />
                {busy ? PREDICT_TEXTS_ZH.starting : PREDICT_TEXTS_ZH.generate}
              </Button>
            </div>
          </div>
        </header>

        <div className="flex min-h-0 flex-1 gap-4 pt-3">
        <aside className="flex min-h-0 w-[236px] shrink-0 flex-col">
          <div className="pb-2 text-xs text-slate-400">
            {PREDICT_TEXTS_ZH.datesTitle(dates.length)}
          </div>
          <div className="min-h-0 flex-1 space-y-1 overflow-y-auto scrollbar pr-1" data-predict-dates="1">
            {dates.map(item => (
              <button
                key={item.trade_date}
                type="button"
                data-predict-date={item.trade_date}
                onClick={() => setDate(item.trade_date)}
                className={`flex w-full items-center justify-between rounded-lg border px-2 py-1.5 text-left text-xs transition ${
                  date === item.trade_date
                    ? 'border-cyan-400/60 bg-cyan-400/10 text-cyan-200'
                    : 'border-white/5 bg-[#0b1220]/60 text-slate-300 hover:border-cyan-400/30'
                }`}
              >
                <span className="font-mono">{item.trade_date}</span>
                <span className="flex items-center gap-2 text-[11px] text-slate-400">
                  <span>{PREDICT_TEXTS_ZH.countUnit(item.count)}</span>
                </span>
              </button>
            ))}
            {!dates.length && !loading && (
              <p className="p-2 text-xs text-slate-500">{PREDICT_TEXTS_ZH.noData}</p>
            )}
          </div>
        </aside>

        <main className="min-h-0 min-w-0 flex-1 overflow-y-auto scrollbar pr-1">
          {error && (
            <div className="mb-3 flex items-center gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 p-2 text-xs text-rose-300">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
              {error}
            </div>
          )}
          {!date && !error && <p className="p-3 text-sm text-slate-500">{PREDICT_TEXTS_ZH.noDate}</p>}
          {date && loading && !rows.length && (
            <div className={`${CARD} flex items-center justify-center px-5 py-10 text-xs text-slate-400`}>
              <Loader2 className="h-4 w-4 animate-spin text-cyan-400" />
            </div>
          )}
          {date && !loading && !rows.length && !error && (
            <p className="p-3 text-sm text-slate-500" data-predict-empty="1">
              {daily?.available ? PREDICT_TEXTS_ZH.emptyDay : PREDICT_TEXTS_ZH.noData}
            </p>
          )}
          {rows.length > 0 && (
            <>
              <div className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-500">
                {daily?.trade_date && <span>{PREDICT_TEXTS_ZH.total(daily.total)}</span>}
                {daily?.total != null && daily.total > rows.length && (
                  <span data-predict-truncated="1">
                    {PREDICT_TEXTS_ZH.truncated(rows.length, daily.total)}
                  </span>
                )}
                {daily?.scored_at && <span>{PREDICT_TEXTS_ZH.scoredAt(daily.scored_at)}</span>}
                {modelLabel && <span>{modelLabel}</span>}
                <span>{PREDICT_TEXTS_ZH.openHint}</span>
              </div>
              <div className={`${CARD} overflow-x-auto scrollbar`}>
                <table className="w-full min-w-[820px] text-xs">
                  <thead className="bg-white/5 text-[11px] text-slate-400">
                    <tr>
                      <th className="px-2 py-2 text-left">{PREDICT_TEXTS_ZH.rank}</th>
                      <th className="px-2 py-2 text-left">{PREDICT_TEXTS_ZH.code}</th>
                      <th className="px-2 py-2 text-left">{PREDICT_TEXTS_ZH.name}</th>
                      <th className="px-2 py-2 text-right">{PREDICT_TEXTS_ZH.pct}</th>
                      <th className="px-2 py-2 text-right">{PREDICT_TEXTS_ZH.amount}</th>
                      <th className="px-2 py-2 text-right">{PREDICT_TEXTS_ZH.actions}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((row: PredictRow) => (
                      <tr
                        key={row.code}
                        className="border-t border-white/5 hover:bg-white/5"
                        data-predict-row={row.code}
                      >
                        <td className="px-2 py-1.5 font-mono text-slate-400">{row.rank_no}</td>
                        <td className="px-2 py-1.5" data-predict-cell="code">
                          <button
                            type="button"
                            title={PREDICT_TEXTS_ZH.copyHint}
                            data-fork-copy-code={bareCode(row.code) || row.code}
                            onClick={() => onCopyCode(row)}
                            className="font-mono text-cyan-300 hover:underline"
                          >
                            {bareCode(row.code) || row.code}
                          </button>
                        </td>
                        <td className="truncate px-2 py-1.5 text-slate-200" data-predict-cell="name">
                          <button
                            type="button"
                            title={PREDICT_TEXTS_ZH.detailHint}
                            data-predict-open={row.code}
                            onClick={() => onOpenDetail(row)}
                            className="hover:text-cyan-300 hover:underline"
                          >
                            {row.name || '—'}
                          </button>
                        </td>
                        <td className={`px-2 py-1.5 text-right font-mono ${pctClass(row.pct)}`}>
                          <button
                            type="button"
                            title={PREDICT_TEXTS_ZH.pctHint}
                            data-predict-pct-open={row.code}
                            onClick={() => setDetailCode(row.code)}
                            className="hover:underline"
                          >
                            {row.pct == null ? '—' : row.pct.toFixed(2)}
                          </button>
                        </td>
                        <td className="px-2 py-1.5 text-right font-mono text-slate-400">
                          {formatAmount(row.amt_med20)}
                        </td>
                        <td className="px-2 py-1.5">
                          <ForkStockActions symbol={row.code} name={row.name} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="mt-2 text-[11px] leading-relaxed text-slate-500" data-predict-caveat="1">
                {PREDICT_TEXTS_ZH.caveat}
              </p>
            </>
          )}
          </main>
        </div>
      </div>

      <PredictStockDialog
        code={detailCode}
        open={detailCode !== null}
        onOpenChange={open => {
          if (!open) setDetailCode(null)
        }}
      />
    </div>
  )
}
