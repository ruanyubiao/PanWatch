/**
 * 「历史曲线对照」独立页（/analog/:symbol）—— 分析页操作列那颗按钮新窗口打开。
 *
 * 它回答的问题
 * ------------
 * 「这只票现在这个样子，历史上出现过几次、后来 20 天怎么走的？」
 *
 * 流程（用户 2026-12-05 的第 3 条）
 * ------------------------------
 * 点「开始搜索」→ 把最近 N 个交易日的形态写成一条条件（毫秒级，立刻显示）→
 * 后台拿这条条件回放全历史（2–4 分钟，打分）→ 分数出来后可以「保存」，存成
 * 正式条件，名字 = 代码_交易日。
 *
 * 页面必须说清的三件事
 * ------------------
 * 1. 条件**只刻画形态**，不含任何未来数据；分数是历史同类窗口的真实结果。
 * 2. 窗口默认 30 个交易日、可调 20–60（换窗口就是换一条条件）。
 * 3. 「停止」不是立刻停：回放是一次整段调用，会在这一轮跑完后退出，结果不保存。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { AlertTriangle, Loader2, Play, Save, Square } from 'lucide-react'
import { Button } from '@panwatch/base-ui/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@panwatch/base-ui/components/ui/select'
import { formatRule } from '@/lib/screen-rule'
import { bareCode } from '@/lib/symbol-code'
import {
  getAnalogRuns,
  getAnalogStatus,
  saveAnalog,
  startAnalog,
  stopAnalog,
  type AnalogRun,
  type AnalogRunBrief,
  type AnalogSimilarItem,
  type AnalogTargetCurve,
} from '@/lib/analog-api'

export const ANALOG_TEXTS_ZH = {
  title: '历史曲线对照',
  subtitle: '把这只票最近 N 个交易日的形态写成一条条件，再去历史上找同类窗口看结果',
  asofLabel: '数据截至',
  asofHint: '默认今天（周末/节假日自动落到最近交易日），也可以选历史某一天。',
  window: '统计窗口',
  windowUnit: '个交易日',
  start: '开始搜索',
  stop: '停止搜索',
  starting: '正在生成条件…',
  ruleTitle: '生成的条件',
  ruleHint: '这条条件完全由最近 N 个交易日的量价特征写成，不含任何未来数据。',
  scoreTitle: '历史同类窗口的结果',
  scoreHint:
    '样本 N = 历史上命中这条条件的次数；胜率与期望只统计其中已有 20 日结果的。分数 = 期望值 × 10（0 分 = 不赚不赔）。',
  noSignals: '历史上没有窗口命中这条条件。放宽容差的方式是换一个更长的统计窗口，或者换一只形态更常见的票。',
  running: '正在回放历史（全市场 × 三年），通常 2–4 分钟…',
  queued: '已排队，等待回放进程启动…',
  stopping: '停止中：这一轮回放跑完就退出，结果不会保存。',
  stopped: '已停止。',
  failed: '回放失败',
  save: '保存成条件',
  saving: '保存中…',
  saved: (name: string) => `已保存为「${name}」，可以在条件列表里看到。`,
  score: '分数 S',
  winRate: '胜率 P',
  avgWin: '平均盈利 W',
  avgLoss: '平均亏损 L',
  expectancy: '期望 E',
  signals: '样本 N',
  windowActual: (days: number) => `实际窗口 ${days} 个交易日`,
  asof: (day: string) => `数据截至 ${day}`,
  /** 窗口区间：起点 ~ 终点（交易日数）。只看「最近 30 个交易日」看不出起点。 */
  windowRange: (start: string, end: string, days: number) =>
    `窗口 ${start} ~ ${end}（${days} 个交易日）`,
  similarTitle: '相似K线',
  similarHint:
    '近 10 个交易日的价格、成交量、K线形态（实体 / 上影线 / 下影线）三条曲线形状相似（允许上下平移）的历史窗口，按综合相似度排序。',
  similarEmpty: '没有找到相似度 ≥ 0.85 的历史窗口。',
  similarThisStock: '这只票（目标）',
  similarDate: '窗口末',
  similarSim: '相似度',
  similarPrice: '价格',
  similarVolume: '量',
  similarShape: 'K线形态',
  similarShapeTitle: (doji: number) => `10 根 K 线形态（红涨绿跌，含实体 / 上影 / 下影）· 十字星 ${doji} 根`,
  historyTitle: '已分析日期',
  historyEmpty: '这只票还没有跑过对照。',
  historyCurrent: '当前',
  daysShort: (days: number) => `${days} 日`,
  evalDays: (days: number) => `评估 ${days} 个交易日`,
  skipped: (items: string) => `这些维度数据不全，没有写进条件：${items}`,
  caveat:
    '样本内结果：条件是从这只票自己的形态写出来的，历史命中里有一部分是「形态常见」而不是「形态有效」。当多条参考之一，不当买入建议。',
  loadFailed: (message: string) => `读取失败：${message}`,
  startFailed: (message: string) => `启动失败：${message}`,
  saveFailed: (message: string) => `保存失败：${message}`,
}

const CARD =
  'rounded-2xl border border-cyan-500/20 bg-[#0b1220]/80 shadow-[0_0_0_1px_rgba(34,211,238,0.06)]'

function pct(value?: number | null) {
  return value == null || !Number.isFinite(value) ? '—' : `${(value * 100).toFixed(1)}%`
}

function num(value?: number | null, digits = 1) {
  return value == null || !Number.isFinite(value) ? '—' : value.toFixed(digits)
}

export default function ForkAnalogPage() {
  const { symbol = '' } = useParams()
  const [windowDays, setWindowDays] = useState(30)
  // 「数据截至」：默认今天（用户 2026-12-16 第 3 条），可以选历史某天
  const [asofDay, setAsofDay] = useState(() => new Date().toISOString().slice(0, 10))
  const [run, setRun] = useState<AnalogRun | null>(null)
  const [runs, setRuns] = useState<AnalogRunBrief[]>([])
  const [values, setValues] = useState<Record<string, number> | null>(null)
  const [skipped, setSkipped] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [savedName, setSavedName] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const timer = useRef<number | null>(null)

  const running = run?.status === 'queued' || run?.status === 'running'

  /** 左栏：这只票跑过的所有对照（新→旧）。失败不影响主体，只是列表空着。 */
  const loadRuns = useCallback(async () => {
    try {
      const response = await getAnalogRuns(symbol, 60)
      setRuns(response.items || [])
    } catch {
      setRuns([])
    }
  }, [symbol])

  useEffect(() => {
    void loadRuns()
  }, [loadRuns])

  /** 初次打开自动显示最新一份（用户 2026-12-05 第 2 条：左边点着看，不是每次都要重跑）。 */
  const initialLoaded = useRef(false)
  useEffect(() => {
    if (initialLoaded.current) return
    initialLoaded.current = true
    void getAnalogStatus({ symbol })
      .then(response => {
        if (response.run) setRun(response.run)
      })
      .catch(() => {
        /* 没有历史就是空白页，不是错误 */
      })
  }, [symbol])

  /** 点左栏某一条：把那一份读回来显示（只读，不会重跑）。 */
  const openRun = useCallback(async (runId: number) => {
    if (running) return
    try {
      const response = await getAnalogStatus({ runId })
      if (response.run) {
        setRun(response.run)
        setValues(null)
        setSkipped([])
        setSavedName(null)
        setError(null)
      }
    } catch (exc) {
      setError(ANALOG_TEXTS_ZH.loadFailed((exc as Error).message))
    }
  }, [running])

  /** 轮询：只在 queued / running 时进行，出结果就停，不让页面空转。 */
  const poll = useCallback(async (runId: number) => {
    try {
      const response = await getAnalogStatus({ runId })
      if (response.run) setRun(response.run)
      if (response.run?.status !== 'queued' && response.run?.status !== 'running') {
        if (timer.current) {
          window.clearInterval(timer.current)
          timer.current = null
        }
        // 跑完了刷新左栏，新一份才会出现在「已分析日期」里
        void loadRuns()
      }
    } catch (exc) {
      setError(ANALOG_TEXTS_ZH.loadFailed((exc as Error).message))
    }
  }, [loadRuns])

  useEffect(() => {
    if (!running || !run) return
    if (timer.current) return
    timer.current = window.setInterval(() => void poll(run.id), 3000)
    return () => {
      if (timer.current) {
        window.clearInterval(timer.current)
        timer.current = null
      }
    }
  }, [running, run, poll])

  const onStart = async () => {
    if (busy || running) return
    setBusy(true)
    setError(null)
    setSavedName(null)
    try {
      const { item } = await startAnalog(symbol, windowDays, asofDay || null)
      setRun(item as AnalogRun)
      setValues(item.values ?? null)
      setSkipped(item.skipped ?? [])
      void loadRuns()
    } catch (exc) {
      setError(ANALOG_TEXTS_ZH.startFailed((exc as Error).message))
    } finally {
      setBusy(false)
    }
  }

  const onStop = async () => {
    if (!run) return
    try {
      const response = await stopAnalog(run.id)
      setRun(response.run)
    } catch (exc) {
      setError(ANALOG_TEXTS_ZH.loadFailed((exc as Error).message))
    }
  }

  const onSave = async () => {
    if (!run || saving) return
    setSaving(true)
    setError(null)
    try {
      const response = await saveAnalog(run.id)
      setSavedName(response.name)
      setRun(prev => (prev ? { ...prev, saved_name: response.name } : prev))
    } catch (exc) {
      setError(ANALOG_TEXTS_ZH.saveFailed((exc as Error).message))
    } finally {
      setSaving(false)
    }
  }

  /** 当前这份的窗口起点（asof 往前 window 个交易日）。左栏列表里查，不额外打接口。 */
  const windowStart = useMemo(
    () => runs.find(item => item.id === run?.id)?.window_start ?? null,
    [runs, run],
  )

  const ruleText = useMemo(() => {
    const request = run?.request
    if (!request) return ''
    return formatRule(request.rule, request.trading_days)
  }, [run])

  const statusLine = (() => {
    if (!run) return ''
    if (run.status === 'queued') return ANALOG_TEXTS_ZH.queued
    if (run.status === 'running') return ANALOG_TEXTS_ZH.running
    if (run.status === 'stopped') return ANALOG_TEXTS_ZH.stopped
    if (run.status === 'failed') return `${ANALOG_TEXTS_ZH.failed}：${run.message || ''}`
    return ''
  })()

  return (
    <div className="fixed inset-0 overflow-hidden bg-[#060a12] text-slate-200">
      <div className="flex h-full gap-4 p-4 md:p-6">
        {/* 左栏：这只票已分析过的日期（用户 2026-12-05 第 2 条）。
            点一条就把右边切到那一份 —— 只读，不会重跑。 */}
        <aside className="flex min-h-0 w-[200px] shrink-0 flex-col" data-fork-analog-history="1">
          <div className="pb-2 text-xs text-slate-400">
            {ANALOG_TEXTS_ZH.historyTitle}（{runs.length}）
          </div>
          <div className="min-h-0 flex-1 space-y-1 overflow-y-auto scrollbar pr-1">
            {runs.map(item => {
              const current = run?.id === item.id
              return (
                <button
                  key={item.id}
                  type="button"
                  data-fork-analog-run={item.id}
                  onClick={() => void openRun(item.id)}
                  className={`w-full rounded-lg border px-2 py-1.5 text-left text-[11px] transition ${
                    current
                      ? 'border-cyan-400/60 bg-cyan-400/10 text-cyan-200'
                      : 'border-white/5 bg-[#0b1220]/60 text-slate-300 hover:border-cyan-400/30'
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="font-mono">{item.asof || '—'}</span>
                    <span className="text-[10px] text-slate-500">
                      {ANALOG_TEXTS_ZH.daysShort(item.window)}
                    </span>
                  </div>
                  <div className="mt-0.5 flex items-center justify-between gap-1 text-[10px] text-slate-500">
                    <span>
                      {item.score == null ? '—' : `${item.score.toFixed(1)} 分`}
                      {item.win_rate != null ? ` · ${item.win_rate.toFixed(0)}%` : ''}
                    </span>
                    {current ? (
                      <span className="text-cyan-300">{ANALOG_TEXTS_ZH.historyCurrent}</span>
                    ) : null}
                  </div>
                </button>
              )
            })}
            {!runs.length ? (
              <p className="p-2 text-[11px] text-slate-500">{ANALOG_TEXTS_ZH.historyEmpty}</p>
            ) : null}
          </div>
        </aside>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-4 overflow-y-auto scrollbar pr-1">
        <header className={`${CARD} p-4`}>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-lg font-semibold text-cyan-300">{ANALOG_TEXTS_ZH.title}</h1>
            {/* 名称在代码前面（用户 2026-12-05 第 2 条）：先看是哪只票，再看代码 */}
            <span className="text-base font-medium text-slate-100" data-fork-analog-name="1">
              {run?.name || runs[0]?.name || ''}
            </span>
            <span className="rounded-full border border-cyan-500/30 px-2 py-0.5 font-mono text-xs text-cyan-300" data-fork-analog-code="1">
              {bareCode(run?.symbol || symbol) || symbol}
            </span>
            <div className="ml-auto flex items-center gap-2">
              <span className="text-xs text-slate-400">{ANALOG_TEXTS_ZH.asofLabel}</span>
              <input
                type="date"
                value={asofDay}
                max={new Date().toISOString().slice(0, 10)}
                onChange={event => setAsofDay(event.target.value)}
                disabled={running || busy}
                aria-label={ANALOG_TEXTS_ZH.asofLabel}
                title={ANALOG_TEXTS_ZH.asofHint}
                data-fork-analog-asof="1"
                className="h-8 rounded-md border border-white/10 bg-[#0b1220] px-2 text-xs text-slate-200 disabled:opacity-50"
              />
              <span className="text-xs text-slate-400">{ANALOG_TEXTS_ZH.window}</span>
              <Select
                value={String(windowDays)}
                onValueChange={value => setWindowDays(Number(value))}
                disabled={running || busy}
              >
                <SelectTrigger className="h-8 w-[92px]" aria-label={ANALOG_TEXTS_ZH.window}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {[20, 30, 40, 50, 60].map(value => (
                    <SelectItem key={value} value={String(value)}>
                      {value}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <span className="text-xs text-slate-400">{ANALOG_TEXTS_ZH.windowUnit}</span>
              {running ? (
                <Button
                  size="sm"
                  variant="outline"
                  className="border-rose-500/50 text-rose-300"
                  onClick={() => void onStop()}
                  data-fork-analog-stop="1"
                >
                  <Square className="mr-1 h-3.5 w-3.5" />
                  {ANALOG_TEXTS_ZH.stop}
                </Button>
              ) : (
                <Button
                  size="sm"
                  onClick={() => void onStart()}
                  disabled={busy}
                  data-fork-analog-start="1"
                >
                  {busy ? (
                    <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Play className="mr-1 h-3.5 w-3.5" />
                  )}
                  {busy ? ANALOG_TEXTS_ZH.starting : ANALOG_TEXTS_ZH.start}
                </Button>
              )}
            </div>
          </div>
          <p className="mt-2 text-xs text-slate-500">{ANALOG_TEXTS_ZH.subtitle}</p>
          {statusLine ? (
            <p
              className="mt-2 flex items-center gap-2 text-xs text-amber-300"
              data-fork-analog-status={run?.status}
            >
              {running ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
              {statusLine}
            </p>
          ) : null}
          {error ? (
            <p className="mt-2 flex items-center gap-2 text-xs text-rose-400">
              <AlertTriangle className="h-3.5 w-3.5" />
              {error}
            </p>
          ) : null}
        </header>

        {run ? (
          <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_380px]">
            <section className={`${CARD} min-w-0 p-4`} data-fork-analog-rule="1">
              <h2 className="text-sm font-semibold text-slate-200">{ANALOG_TEXTS_ZH.ruleTitle}</h2>
              <p className="mt-1 text-xs text-slate-500">{ANALOG_TEXTS_ZH.ruleHint}</p>
              <pre className="mt-3 whitespace-pre-wrap break-words rounded-xl bg-black/40 p-3 text-[12px] leading-6 text-slate-300">
                {ruleText}
              </pre>
              <div className="mt-2 flex flex-wrap gap-3 text-[11px] text-slate-500">
                <span data-fork-analog-window="1">
                  {run.asof && windowStart
                    ? ANALOG_TEXTS_ZH.windowRange(windowStart, run.asof, run.window)
                    : ANALOG_TEXTS_ZH.windowActual(run.window)}
                </span>
                {run.eval_days ? <span>{ANALOG_TEXTS_ZH.evalDays(run.eval_days)}</span> : null}
              </div>
              {skipped.length ? (
                <p className="mt-2 text-[11px] text-amber-400/80">
                  {ANALOG_TEXTS_ZH.skipped(skipped.join('、'))}
                </p>
              ) : null}
              {values ? (
                <div className="mt-3 grid grid-cols-2 gap-2 text-[11px] text-slate-500 md:grid-cols-3">
                  {Object.entries(values).map(([key, value]) => (
                    <span key={key} className="truncate">
                      {key} <span className="text-slate-300">{num(value, 2)}</span>
                    </span>
                  ))}
                </div>
              ) : null}
            </section>

            <section className={`${CARD} min-w-0 p-4`} data-fork-analog-score="1">
              <h2 className="text-sm font-semibold text-slate-200">{ANALOG_TEXTS_ZH.scoreTitle}</h2>
              <p className="mt-1 text-xs text-slate-500">{ANALOG_TEXTS_ZH.scoreHint}</p>

              {run.status === 'done' ? (
                <div className="mt-3 grid grid-cols-2 gap-3">
                  <Metric label={ANALOG_TEXTS_ZH.score} value={num(run.score)} accent />
                  <Metric label={ANALOG_TEXTS_ZH.winRate} value={pct(run.win_rate)} />
                  <Metric label={ANALOG_TEXTS_ZH.avgWin} value={pct(run.avg_win)} />
                  <Metric label={ANALOG_TEXTS_ZH.avgLoss} value={pct(run.avg_loss)} />
                  <Metric label={ANALOG_TEXTS_ZH.expectancy} value={pct(run.expectancy)} />
                  <Metric label={ANALOG_TEXTS_ZH.signals} value={num(run.signals, 0)} />
                </div>
              ) : running ? (
                <p className="mt-3 flex items-center gap-2 text-xs text-amber-300">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  {ANALOG_TEXTS_ZH.running}
                </p>
              ) : null}

              {run.status === 'done' && !run.signals ? (
                <p className="mt-3 rounded-xl bg-amber-500/10 p-3 text-[11px] leading-5 text-amber-300">
                  {ANALOG_TEXTS_ZH.noSignals}
                </p>
              ) : null}

              <div className="mt-4 flex items-center gap-2">
                <Button
                  size="sm"
                  variant="outline"
                  disabled={run.status !== 'done' || saving || Boolean(run.saved_name)}
                  onClick={() => void onSave()}
                  data-fork-analog-save="1"
                >
                  {saving ? (
                    <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Save className="mr-1 h-3.5 w-3.5" />
                  )}
                  {saving ? ANALOG_TEXTS_ZH.saving : ANALOG_TEXTS_ZH.save}
                </Button>
                {savedName || run.saved_name ? (
                  <span className="text-[11px] text-emerald-400">
                    {ANALOG_TEXTS_ZH.saved(savedName || run.saved_name || '')}
                  </span>
                ) : null}
              </div>
              <p className="mt-3 text-[11px] leading-5 text-slate-500">{ANALOG_TEXTS_ZH.caveat}</p>
            </section>
          </div>
        ) : null}

        {run ? <SimilarSection run={run} /> : null}
        </div>
      </div>
    </div>
  )
}

/** 10 日曲线小图：一条折线，归一化到 viewBox（画图用，不参与计算）。 */
function Sparkline({ values, width = 76, height = 22 }: { values: number[]; width?: number; height?: number }) {
  if (!values || values.length < 2) return null
  const min = Math.min(...values)
  const max = Math.max(...values)
  const span = max - min || 1
  const points = values
    .map((value, index) => {
      const x = (index / (values.length - 1)) * width
      const y = height - ((value - min) / span) * height
      return `${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} className="overflow-visible text-cyan-300">
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth="1.2" />
    </svg>
  )
}

/** 10 根 K 线的形态小图：实体 / 上影线 / 下影线（占振幅的比例，和 = 1），红涨绿跌。
 *  十字星＝实体接近 0（画成一条细横线）；一字板（全 0）画灰横线，不参与形态相似度。 */
function CandleGlyph({
  body,
  upper,
  lower,
  width = 76,
  height = 22,
}: {
  body?: number[]
  upper?: number[]
  lower?: number[]
  width?: number
  height?: number
}) {
  if (!body || !upper || !lower || !body.length) {
    return <span className="text-slate-600">—</span>
  }
  const n = body.length
  const step = width / n
  const doji = body.filter(b => Math.abs(b) <= 0.1).length
  return (
    <svg
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      className="overflow-visible"
      data-fork-analog-candles="1"
    >
      <title>{ANALOG_TEXTS_ZH.similarShapeTitle(doji)}</title>
      {body.map((b, i) => {
        const up = Math.max(0, upper[i] ?? 0)
        const dn = Math.max(0, lower[i] ?? 0)
        const h = Math.abs(b)
        const total = up + h + dn
        const x = i * step + step / 2
        if (total <= 0) {
          return (
            <line
              key={i}
              x1={x - step * 0.3}
              x2={x + step * 0.3}
              y1={height / 2}
              y2={height / 2}
              stroke="#64748b"
              strokeWidth={0.8}
            />
          )
        }
        const color = b >= 0 ? '#fb7185' : '#34d399'
        const top = (up / total) * height
        const bottom = ((up + h) / total) * height
        return (
          <g key={i}>
            <line x1={x} x2={x} y1={0} y2={height} stroke={color} strokeWidth={0.7} />
            <rect
              x={x - step * 0.3}
              y={top}
              width={step * 0.6}
              height={Math.max(1, bottom - top)}
              fill={color}
              rx={0.5}
            />
          </g>
        )
      })}
    </svg>
  )
}

/** 相似 K 线列表（用户 2026-12-16 第 2 条）：只在跑完之后有（worker 把结果写进 result.similar）。 */
function SimilarSection({ run }: { run: AnalogRun }) {
  const result = (run.result || {}) as {
    similar?: AnalogSimilarItem[]
    similar_curve?: AnalogTargetCurve
  }
  const items = Array.isArray(result.similar) ? result.similar : []
  const target = result.similar_curve
  if (run.status !== 'done') return null
  return (
    <section className={`${CARD} min-w-0 p-4`} data-fork-analog-similar="1">
      <h2 className="text-sm font-semibold text-slate-200">{ANALOG_TEXTS_ZH.similarTitle}</h2>
      <p className="mt-1 text-xs text-slate-500">{ANALOG_TEXTS_ZH.similarHint}</p>

      {target ? (
        <div className="mt-3 flex flex-wrap items-center gap-3 rounded-xl bg-black/30 p-3 text-[11px] text-slate-400">
          <span className="text-slate-300">{ANALOG_TEXTS_ZH.similarThisStock}</span>
          <span className="font-mono">{target.start} ~ {target.date}</span>
          <span>{ANALOG_TEXTS_ZH.similarPrice}</span>
          <Sparkline values={target.price} width={110} height={26} />
          <span>{ANALOG_TEXTS_ZH.similarVolume}</span>
          <Sparkline values={target.volume} width={80} height={26} />
          <span>{ANALOG_TEXTS_ZH.similarShape}</span>
          <CandleGlyph body={target.body} upper={target.upper} lower={target.lower} width={96} height={26} />
        </div>
      ) : null}

      {!items.length ? (
        <p className="mt-3 text-[11px] text-slate-500">{ANALOG_TEXTS_ZH.similarEmpty}</p>
      ) : (
        <div className="mt-3 overflow-x-auto scrollbar">
          <table className="w-full text-left text-[11px]">
            <thead className="text-slate-500">
              <tr>
                <th className="py-1 pr-2 font-normal">#</th>
                <th className="py-1 pr-2 font-normal">股票</th>
                <th className="py-1 pr-2 font-normal">{ANALOG_TEXTS_ZH.similarDate}</th>
                <th className="py-1 pr-2 font-normal">{ANALOG_TEXTS_ZH.similarSim}</th>
                <th className="py-1 pr-2 font-normal">{ANALOG_TEXTS_ZH.similarPrice}</th>
                <th className="py-1 pr-2 font-normal">{ANALOG_TEXTS_ZH.similarVolume}</th>
                <th className="py-1 font-normal">{ANALOG_TEXTS_ZH.similarShape}</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item, index) => (
                <tr key={`${item.symbol}-${item.date}`} className="border-t border-white/5" data-fork-analog-similar-row="1">
                  <td className="py-1 pr-2 text-slate-500">{index + 1}</td>
                  <td className="py-1 pr-2 text-slate-200">
                    {item.name || ''} <span className="font-mono text-slate-500">{item.code}</span>
                  </td>
                  <td className="py-1 pr-2 font-mono text-slate-400">{item.date}</td>
                  <td className="py-1 pr-2 text-cyan-300">{item.sim.toFixed(3)}</td>
                  <td className="py-1 pr-2"><Sparkline values={item.price} /></td>
                  <td className="py-1 pr-2"><Sparkline values={item.volume} /></td>
                  <td className="py-1">
                    <CandleGlyph body={item.body} upper={item.upper} lower={item.lower} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

function Metric({ label, value, accent }: { label: string; value: string; accent?: boolean }) {
  return (
    <div className="rounded-xl bg-black/30 p-3">
      <div className="text-[11px] text-slate-500">{label}</div>
      <div className={`mt-1 text-lg font-semibold ${accent ? 'text-cyan-300' : 'text-slate-200'}`}>
        {value}
      </div>
    </div>
  )
}
