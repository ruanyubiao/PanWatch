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
import {
  getAnalogStatus,
  saveAnalog,
  startAnalog,
  stopAnalog,
  type AnalogRun,
} from '@/lib/analog-api'

export const ANALOG_TEXTS_ZH = {
  title: '历史曲线对照',
  subtitle: '把这只票最近 N 个交易日的形态写成一条条件，再去历史上找同类窗口看结果',
  window: '统计窗口',
  windowUnit: '个交易日',
  start: '开始搜索',
  stop: '停止搜索',
  starting: '正在生成条件…',
  ruleTitle: '生成的条件',
  ruleHint: '这条条件完全由最近 N 个交易日的量价特征写成，不含任何未来数据。',
  scoreTitle: '历史同类窗口的结果',
  scoreHint: '信号 = 历史上命中这条条件的次数；分数 = 期望值 × 10（0 分 = 不赚不赔）。',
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
  const [run, setRun] = useState<AnalogRun | null>(null)
  const [values, setValues] = useState<Record<string, number> | null>(null)
  const [skipped, setSkipped] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [savedName, setSavedName] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const timer = useRef<number | null>(null)

  const running = run?.status === 'queued' || run?.status === 'running'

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
      }
    } catch (exc) {
      setError(ANALOG_TEXTS_ZH.loadFailed((exc as Error).message))
    }
  }, [])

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
      const { item } = await startAnalog(symbol, windowDays)
      setRun(item as AnalogRun)
      setValues(item.values ?? null)
      setSkipped(item.skipped ?? [])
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
      <div className="flex h-full flex-col gap-4 overflow-y-auto scrollbar p-4 md:p-6">
        <header className={`${CARD} p-4`}>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-lg font-semibold text-cyan-300">{ANALOG_TEXTS_ZH.title}</h1>
            <span className="text-sm text-slate-400">{run?.name || ''}</span>
            <span className="rounded-full border border-cyan-500/30 px-2 py-0.5 text-xs text-cyan-300">
              {symbol}
            </span>
            <div className="ml-auto flex items-center gap-2">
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
                <span>{ANALOG_TEXTS_ZH.windowActual(run.window)}</span>
                {run.asof ? <span>{ANALOG_TEXTS_ZH.asof(run.asof)}</span> : null}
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
      </div>
    </div>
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
