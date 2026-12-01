/**
 * 「条件探索」页（`/explore`）—— 分析页「条件探索」按钮在新窗口打开。
 *
 * 和旧「条件分析」弹窗的区别（用户 2026-12-01 的九条要求）
 * ----------------------------------------------------
 * 1. 独立新窗口，没有导航、没有返回按钮（`fixed inset-0`，脱离上游布局流）；
 * 2. 改名「条件探索」，目的是**找出评分高的条件**；
 * 3. 去掉「任务」概念：总共只有一条任务，按钮只有「开始搜索 / 停止搜索」，
 *    没有「创建任务」按钮；
 * 4. 两个 tab：「条件搜索」/「历史条件」；
 * 5. 起始时间默认 2021-01-04（与已保存条件的评分基准一致，分数可直接对比），
 *    结束时间就是现在；
 * 6. 「创建条件分析任务」→「设置搜索条件」，「选股条件」→「搜索基础条件」；
 *    搜索设置整块铺满窗口，不再是一个居中的小卡片（用户 2026-12-01）；
 * 7. 去掉「条件推理」复选框与「推演次数」（默认就是搜索、不限次数）；
 * 8. 搜索中按钮变「停止搜索」，按钮下一行显示**当前正在计算分数的条件**；
 * 9. 搜过的条件全部落库，历史条件分页显示（分页条与分析页同一套组件）。
 *
 * 一个容易误读的状态：`running` 但还没 `current_name` = 进程在载入行情面板
 * （3-5 分钟）。页面写「正在载入行情面板」，不要显示成「正在计算」或卡死。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Play, RefreshCw, Search, Square, TrendingUp } from 'lucide-react'
import { cn } from '@panwatch/base-ui'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@panwatch/base-ui/components/ui/tabs'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@panwatch/base-ui/components/ui/select'
import { TablePagination } from '@/components/fork/TablePagination'
import {
  getExploreHistory,
  getExploreStatus,
  saveExploreHistory,
  startExplore,
  stopExplore,
  type ExploreHistoryItem,
  type ExploreStatus,
} from '@/lib/explore-api'
import { listPresets, type ScreenPreset } from '@/lib/screen-presets'

export const EXPLORE_TEXTS_ZH = {
  title: '条件探索',
  tabSearch: '条件搜索',
  tabHistory: '历史条件',
  settings: '设置搜索条件',
  base: '搜索基础条件',
  baseEmpty: '空条件（从零开始）',
  baseHint: '搜索会在这条条件上增删改，也可以什么都不选、直接从空条件开始。',
  rangeStart: '起始时间',
  rangeEnd: '结束时间',
  rangeNow: '现在',
  startHint: '默认从 2021-01-04 开始（与已保存条件的评分基准一致，分数才能直接对比）。',
  endHint: '结束时间永远是现在，不能手填。',
  start: '开始搜索',
  starting: '正在启动…',
  stop: '停止搜索',
  stopping: '正在停止…',
  searched: (n: number) => `已搜索 ${n} 条`,
  kept: (n: number) => `保留 ${n} 条`,
  current: '当前正在计算分数的条件',
  idle: '现在没有在跑搜索。',
  loadingPanel: '正在载入行情面板（约 3~5 分钟），载入完就开始算第一条。',
  noCurrent: '正在准备下一条候选…',
  gate: '保留门槛：胜率 ≥ 60%、样本 ≥ 300、期望 > 0，且分数高于父条件。',
  scoreNote: '分数 = 期望值 × 10（0 分 = 不赚不赔，负分照实显示）。',
  historyHint: '搜过的条件全部记在这里，包括被淘汰的。点列头可分辨留还是删。',
  historyEmpty: '还没有搜索记录。开始一次搜索，这里就会出现每条候选的结果。',
  columns: {
    name: '条件',
    parent: '父条件',
    op: '变异',
    // 表头统一格式（用户 2026-12-01）：胜率 P / 平均盈利 W / 平均亏损 L / 期望 E / 分数 S / 样本 N
    prob: '胜率 P',
    win: '平均盈利 W',
    loss: '平均亏损 L',
    expect: '期望 E',
    score: '分数 S',
    samples: '样本 N',
    result: '结果',
    created: '时间',
    action: '操作',
  },
  // 结果是「合格 / 无效」两种（用户 2026-12-01：不再叫保留 / 淘汰）
  keptTag: '合格',
  rejectedTag: '无效',
  save: '保存',
  saving: '保存中…',
  saved: '已保存',
  saveFailed: (message: string) => `保存失败：${message}`,
  noValue: '—',
  pct: (v: number) => `${v.toFixed(1)}%`,
  pp: (v: number) => `${v > 0 ? '+' : ''}${v.toFixed(2)}%`,
  score: (v: number) => v.toFixed(1),
  loadFailed: (message: string) => `读取失败：${message}`,
  startFailed: (message: string) => `启动失败：${message}`,
  stopFailed: (message: string) => `停止失败：${message}`,
  refresh: '刷新',
  stateRunning: '搜索中',
  stateIdle: '空闲',
}

type TabKey = 'search' | 'history'

const POLL_MS = 5000
const DEFAULT_START = '2021-01-04'

function formatScore(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return EXPLORE_TEXTS_ZH.noValue
  return EXPLORE_TEXTS_ZH.score(value)
}

export function ForkExplorePage() {
  const T = EXPLORE_TEXTS_ZH
  const [tab, setTab] = useState<TabKey>('search')
  const [status, setStatus] = useState<ExploreStatus | null>(null)
  const [statusError, setStatusError] = useState<string | null>(null)
  const [presets, setPresets] = useState<ScreenPreset[]>([])
  const [baseName, setBaseName] = useState<string>('')
  const [startDate, setStartDate] = useState<string>(DEFAULT_START)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  // 历史条件
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [items, setItems] = useState<ExploreHistoryItem[]>([])
  const [total, setTotal] = useState(0)
  const [historyError, setHistoryError] = useState<string | null>(null)
  // 保存按钮：同一时刻只允许一条在保存，保存过的不再重复点
  const [savingId, setSavingId] = useState<number | null>(null)
  const [savedIds, setSavedIds] = useState<number[]>([])
  const [saveError, setSaveError] = useState<string | null>(null)

  const timer = useRef<number | null>(null)

  const loadStatus = useCallback(async () => {
    try {
      const data = await getExploreStatus()
      setStatus(data)
      setStatusError(null)
      return data
    } catch (error) {
      setStatusError(error instanceof Error ? error.message : String(error))
      return null
    }
  }, [])

  const loadHistory = useCallback(async (nextPage: number, nextSize: number) => {
    try {
      const data = await getExploreHistory(nextPage, nextSize)
      setItems(data.items ?? [])
      setTotal(data.total ?? 0)
      setHistoryError(null)
    } catch (error) {
      setHistoryError(error instanceof Error ? error.message : String(error))
    }
  }, [])

  useEffect(() => {
    void loadStatus()
    listPresets()
      .then(rows => setPresets(rows))
      .catch(() => setPresets([]))
  }, [loadStatus])

  // 搜索在跑时每 5 秒刷一次状态：当前条件会一直变，人也需要看到进度在动
  useEffect(() => {
    if (timer.current) {
      window.clearInterval(timer.current)
      timer.current = null
    }
    if (!status?.running) return
    timer.current = window.setInterval(() => {
      void loadStatus()
    }, POLL_MS)
    return () => {
      if (timer.current) window.clearInterval(timer.current)
      timer.current = null
    }
  }, [status?.running, loadStatus])

  // 历史在跑到时也跟着刷（每搜完一条就多一行）；切到那个 tab 才拉
  useEffect(() => {
    if (tab !== 'history') return
    void loadHistory(page, pageSize)
  }, [tab, page, pageSize, loadHistory, status?.searched])

  const running = Boolean(status?.running)
  // Radix 的 Select 不允许 value=""（空串=未选），所以空条件用一个哨兵值，提交前映射回 None
  const EMPTY_BASE = '__empty__'
  const baseValue = baseName || EMPTY_BASE

  const onStart = async () => {
    setBusy(true)
    setActionError(null)
    try {
      await startExplore({
        base_name: baseName || null,
        start_date: startDate || DEFAULT_START,
        end_date: null,
      })
      await loadStatus()
    } catch (error) {
      setActionError(`${T.startFailed(error instanceof Error ? error.message : String(error))}`)
    } finally {
      setBusy(false)
    }
  }

  const onStop = async () => {
    setBusy(true)
    setActionError(null)
    try {
      await stopExplore()
      await loadStatus()
    } catch (error) {
      setActionError(T.stopFailed(error instanceof Error ? error.message : String(error)))
    } finally {
      setBusy(false)
    }
  }

  const onSave = async (item: ExploreHistoryItem) => {
    setSavingId(item.id)
    setSaveError(null)
    try {
      await saveExploreHistory(item.id)
      setSavedIds(prev => (prev.includes(item.id) ? prev : [...prev, item.id]))
      // 新条件进了条件库，搜索基础条件那个下拉要能立刻选到它
      listPresets().then(rows => setPresets(rows)).catch(() => undefined)
    } catch (error) {
      setSaveError(T.saveFailed(error instanceof Error ? error.message : String(error)))
    } finally {
      setSavingId(null)
    }
  }

  const currentLine = useMemo(() => {
    if (!running) return T.idle
    if (!status?.current_name) return T.loadingPanel
    const score = status.current_score
    return score === null || score === undefined
      ? `${status.current_name}`
      : `${status.current_name} · ${formatScore(score)} 分`
  }, [running, status?.current_name, status?.current_score, T])

  return (
    <div
      data-fork-explore-root="1"
      className="fixed inset-0 flex flex-col overflow-hidden bg-[#080c16] text-slate-200"
    >
      <header className="shrink-0 border-b border-slate-800/80 px-6 py-4">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <h1 className="flex items-center gap-2 text-xl font-semibold text-slate-100">
              <Search className="h-5 w-5 text-cyan-400" />
              {T.title}
            </h1>
          </div>
          <div className="flex shrink-0 items-center gap-3">
            <span className={cn(
              'inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px]',
              running ? 'bg-emerald-500/15 text-emerald-300' : 'bg-slate-700/40 text-slate-400',
            )}>
              <span className={cn('h-1.5 w-1.5 rounded-full', running ? 'bg-emerald-400' : 'bg-slate-500')} />
              {running ? T.stateRunning : T.stateIdle}
            </span>
            <Button variant="outline" size="sm" onClick={() => void loadStatus()}>
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
              {T.refresh}
            </Button>
          </div>
        </div>
      </header>

      <Tabs value={tab} onValueChange={value => setTab(value as TabKey)} className="flex min-h-0 flex-1 flex-col">
        <div className="shrink-0 px-6 pt-3">
          <TabsList>
            <TabsTrigger value="search" data-fork-explore-tab="search">{T.tabSearch}</TabsTrigger>
            <TabsTrigger value="history" data-fork-explore-tab="history">{T.tabHistory}</TabsTrigger>
          </TabsList>
        </div>

        {/* ------------------------------------------------ 条件搜索 */}
        <TabsContent value="search" className="min-h-0 flex-1 overflow-y-auto scrollbar px-6 py-4">
          {/* 用户 2026-12-01：不要中间那个小窗，整块铺满窗口（去掉 max-w 与卡片边框） */}
          <div className="w-full space-y-4" data-fork-explore-settings="1">
            <section className="w-full">
              <h2 className="text-sm font-medium text-slate-200">{T.settings}</h2>

              {/* 用户 2026-12-01：三个设置各占一行，顺序固定为「标题 → 输入控件 → 说明」 */}
              <div className="mt-3 w-full space-y-4" data-fork-explore-fields="1">
                <div className="block">
                  <span className="text-xs text-slate-300">{T.base}</span>
                  <Select
                    value={baseValue}
                    onValueChange={value => setBaseName(value === EMPTY_BASE ? '' : value)}
                    disabled={running}
                  >
                    <SelectTrigger
                      data-fork-explore-base="1"
                      aria-label={T.base}
                      className="mt-1 w-full text-[13px]"
                    >
                      <SelectValue placeholder={T.baseEmpty} />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="__empty__" className="text-[13px]">{T.baseEmpty}</SelectItem>
                      {presets.map(preset => (
                        <SelectItem key={preset.name} value={preset.name} className="text-[13px]">
                          {preset.name}
                          {preset.score === null || preset.score === undefined
                            ? ''
                            : `（${formatScore(preset.score)} 分）`}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <span className="mt-1 block text-[11px] text-slate-500">{T.baseHint}</span>
                </div>

                <div className="block">
                  <label className="text-xs text-slate-300" htmlFor="fork-explore-start">{T.rangeStart}</label>
                  <input
                    id="fork-explore-start"
                    type="date"
                    data-fork-explore-start="1"
                    className="mt-1 block w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-200"
                    value={startDate}
                    min="2010-01-01"
                    onChange={event => setStartDate(event.target.value)}
                    disabled={running}
                  />
                  <span className="mt-1 block text-[11px] text-slate-500">{T.startHint}</span>
                </div>

                <div className="block">
                  <span className="text-xs text-slate-300">{T.rangeEnd}</span>
                  <div
                    data-fork-explore-end="1"
                    className="mt-1 rounded-md border border-slate-800 bg-slate-950/60 px-3 py-2 text-sm text-slate-400"
                  >
                    {T.rangeNow}
                    {status?.end_date ? ` · ${status.end_date}` : ''}
                  </div>
                  <span className="mt-1 block text-[11px] text-slate-500">{T.endHint}</span>
                </div>
              </div>

              <div className="mt-4 flex flex-wrap items-center gap-3">
                {running ? (
                  <Button
                    data-fork-explore-action="stop"
                    variant="destructive"
                    onClick={() => void onStop()}
                    disabled={busy}
                  >
                    <Square className="mr-1.5 h-4 w-4" />
                    {busy ? T.stopping : T.stop}
                  </Button>
                ) : (
                  <Button
                    data-fork-explore-action="start"
                    onClick={() => void onStart()}
                    disabled={busy}
                  >
                    <Play className="mr-1.5 h-4 w-4" />
                    {busy ? T.starting : T.start}
                  </Button>
                )}
                <span className="text-xs text-slate-400">
                  {T.searched(status?.searched ?? 0)}
                  <span className="mx-1 text-slate-600">·</span>
                  {T.kept(status?.kept ?? 0)}
                </span>
              </div>

              {/* 用户第 8 条：按钮下一行必须显示当前正在计算分数的条件 */}
              <div
                data-fork-explore-current="1"
                className={cn(
                  'mt-3 rounded-lg border px-3 py-2 text-sm',
                  running
                    ? 'border-cyan-700/40 bg-cyan-500/5 text-cyan-200'
                    : 'border-slate-800 bg-slate-950/40 text-slate-400',
                )}
              >
                <div className="text-[11px] uppercase tracking-wide text-slate-500">{T.current}</div>
                <div className="mt-0.5 break-all">{currentLine}</div>
                {running && status?.message ? (
                  <div className="mt-1 text-[11px] text-slate-500">{status.message}</div>
                ) : null}
              </div>

              {actionError ? (
                <p className="mt-2 text-xs text-rose-400">{actionError}</p>
              ) : null}
              {statusError ? (
                <p className="mt-2 text-xs text-amber-400">{T.loadFailed(statusError)}</p>
              ) : null}
            </section>

            <p className="text-[11px] leading-relaxed text-slate-500">
              {T.gate}
              <br />
              {T.scoreNote}
            </p>
          </div>
        </TabsContent>

        {/* ------------------------------------------------ 历史条件 */}
        <TabsContent value="history" className="min-h-0 flex-1 overflow-y-auto scrollbar px-6 py-4">
          <div className="space-y-3">
            <p className="text-[11px] text-slate-500">{T.historyHint}</p>
            {saveError ? (
              <p className="text-xs text-rose-400" data-fork-explore-save-error="1">{saveError}</p>
            ) : null}
            {historyError ? (
              <p className="text-xs text-rose-400">{T.loadFailed(historyError)}</p>
            ) : items.length === 0 ? (
              <p className="rounded-lg border border-slate-800 bg-slate-900/40 px-4 py-8 text-center text-sm text-slate-500">
                {T.historyEmpty}
              </p>
            ) : (
              <div className="scrollbar overflow-x-auto rounded-lg border border-slate-800">
                <table className="w-full min-w-[990px] text-left text-xs">
                  <thead className="bg-slate-900/60 text-[11px] text-slate-400">
                    <tr>
                      <th className="whitespace-nowrap px-3 py-2 font-medium">{T.columns.name}</th>
                      <th className="whitespace-nowrap px-2 py-2 font-medium">{T.columns.op}</th>
                      <th className="whitespace-nowrap px-2 py-2 text-right font-medium">{T.columns.prob}</th>
                      <th className="whitespace-nowrap px-2 py-2 text-right font-medium">{T.columns.win}</th>
                      <th className="whitespace-nowrap px-2 py-2 text-right font-medium">{T.columns.loss}</th>
                      <th className="whitespace-nowrap px-2 py-2 text-right font-medium">{T.columns.expect}</th>
                      <th className="whitespace-nowrap px-2 py-2 text-right font-medium">{T.columns.score}</th>
                      <th className="whitespace-nowrap px-2 py-2 text-right font-medium">{T.columns.samples}</th>
                      <th className="whitespace-nowrap px-2 py-2 font-medium">{T.columns.result}</th>
                      <th className="whitespace-nowrap px-3 py-2 font-medium">{T.columns.created}</th>
                      <th className="whitespace-nowrap px-3 py-2 font-medium">{T.columns.action}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map(item => (
                      <tr key={item.id} data-fork-explore-row="1" className="border-t border-slate-800/70">
                        <td className="whitespace-nowrap px-3 py-1.5 text-slate-200">{item.name}</td>
                        <td className="max-w-[220px] truncate px-2 py-1.5 text-slate-500" title={item.op ?? ''}>
                          {item.op || T.noValue}
                        </td>
                        <td className="px-2 py-1.5 text-right tabular-nums text-slate-300">
                          {item.prob === null || item.prob === undefined ? T.noValue : T.pct(item.prob)}
                        </td>
                        <td className="px-2 py-1.5 text-right tabular-nums text-emerald-300">
                          {item.avg_win === null || item.avg_win === undefined ? T.noValue : T.pp(item.avg_win)}
                        </td>
                        <td className="px-2 py-1.5 text-right tabular-nums text-rose-300">
                          {item.avg_loss === null || item.avg_loss === undefined ? T.noValue : T.pp(-Math.abs(item.avg_loss))}
                        </td>
                        <td className={cn(
                          'px-2 py-1.5 text-right tabular-nums',
                          (item.expectancy ?? 0) > 0 ? 'text-cyan-300' : 'text-slate-400',
                        )}>
                          {item.expectancy === null || item.expectancy === undefined ? T.noValue : T.pp(item.expectancy)}
                        </td>
                        <td className="px-2 py-1.5 text-right tabular-nums text-slate-200">{formatScore(item.score)}</td>
                        <td className="px-2 py-1.5 text-right tabular-nums text-slate-400">
                          {item.n_signals === null || item.n_signals === undefined ? T.noValue : item.n_signals}
                        </td>
                        <td className="px-2 py-1.5">
                          <span className={cn(
                            'rounded px-1.5 py-0.5 text-[11px]',
                            item.kept ? 'bg-emerald-500/15 text-emerald-300' : 'bg-slate-700/40 text-slate-400',
                          )} title={item.reason ?? ''}>
                            {item.kept ? T.keptTag : T.rejectedTag}
                          </span>
                        </td>
                        <td className="whitespace-nowrap px-3 py-1.5 text-slate-500">{item.created_at || T.noValue}</td>
                        <td className="whitespace-nowrap px-3 py-1.5">
                          <Button
                            variant="outline"
                            size="sm"
                            className="h-6 px-2 text-[11px]"
                            data-fork-explore-save={item.id}
                            onClick={() => void onSave(item)}
                            disabled={savingId !== null || savedIds.includes(item.id)}
                          >
                            {savedIds.includes(item.id)
                              ? T.saved
                              : savingId === item.id
                                ? T.saving
                                : T.save}
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            <TablePagination
              total={total}
              page={page}
              pageSize={pageSize}
              onPageChange={setPage}
              onPageSizeChange={size => {
                setPageSize(size)
                setPage(1)
              }}
            />
          </div>
        </TabsContent>
      </Tabs>
    </div>
  )
}

export default ForkExplorePage

/** 图标导出给测试与别处复用，避免再引一次 lucide。 */
export const EXPLORE_ICONS = { Play, Square, Search, TrendingUp, RefreshCw }
