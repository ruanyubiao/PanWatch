/**
 * 「历史条件」页（`/explore`）—— 条件选股弹窗里的「历史条件」按钮在新窗口打开。
 *
 * 2026-12-02 的结构变化（用户第 1、2 条）
 * ----------------------------------
 * - 这一页**只剩历史条件**：原来的「条件搜索」tab 已经搬进条件选股弹窗的最后一个
 *   tab，所以这里不再有 tab 切换、不再有开始/停止、也不再有状态刷新按钮；
 * - 页面标题就是「历史条件」，进来直接是表格。
 *
 * 保留的行为
 * ----------
 * - 搜索过的条件全部列出（含判定无效的），分页条与分析页同一套组件；
 * - 「结果」一列是「合格 / 无效」，合格绿色；
 * - 每行一个「保存」按钮，把候选存成正式选股条件（同名后端回 409，不覆盖）。
 *
 * 为什么还留着 15 秒轮询：搜索可以在另一个窗口一直跑，这一页可能被单独开着看结果；
 * 每搜完一条就多一行，没有轮询就得手动刷 —— 而用户明确说过不要刷新按钮。
 */
import { useCallback, useEffect, useState } from 'react'
import { History } from 'lucide-react'
import { cn } from '@panwatch/base-ui'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { TablePagination } from '@/components/fork/TablePagination'
import {
  getExploreHistory,
  saveExploreHistory,
  type ExploreHistoryItem,
} from '@/lib/explore-api'
import { EXPLORE_TEXTS_ZH as T } from '@/lib/explore-texts'
import { listPresets } from '@/lib/screen-presets'

export { EXPLORE_TEXTS_ZH } from '@/lib/explore-texts'

/** 列表轮询间隔：搜索在别的窗口跑，这一页要自己长出新行。 */
const LIST_POLL_MS = 15000

function formatScore(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return T.noValue
  return T.score(value)
}

export function ForkExplorePage() {
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [items, setItems] = useState<ExploreHistoryItem[]>([])
  const [total, setTotal] = useState(0)
  const [historyError, setHistoryError] = useState<string | null>(null)
  // 保存按钮：同一时刻只允许一条在保存，保存过的不再重复点
  const [savingId, setSavingId] = useState<number | null>(null)
  const [savedIds, setSavedIds] = useState<number[]>([])
  const [saveError, setSaveError] = useState<string | null>(null)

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
    void loadHistory(page, pageSize)
  }, [page, pageSize, loadHistory])

  useEffect(() => {
    const timer = window.setInterval(() => {
      void loadHistory(page, pageSize)
    }, LIST_POLL_MS)
    return () => window.clearInterval(timer)
  }, [page, pageSize, loadHistory])

  const onSave = async (item: ExploreHistoryItem) => {
    setSavingId(item.id)
    setSaveError(null)
    try {
      await saveExploreHistory(item.id)
      setSavedIds(prev => (prev.includes(item.id) ? prev : [...prev, item.id]))
      // 新条件进了条件库，条件选股弹窗里的下拉要能立刻选到它
      listPresets().catch(() => undefined)
    } catch (error) {
      setSaveError(T.saveFailed(error instanceof Error ? error.message : String(error)))
    } finally {
      setSavingId(null)
    }
  }

  return (
    <div
      data-fork-explore-root="1"
      className="fixed inset-0 flex flex-col overflow-hidden bg-[#080c16] text-slate-200"
    >
      <header className="shrink-0 border-b border-slate-800/80 px-6 py-4">
        <h1 className="flex items-center gap-2 text-xl font-semibold text-slate-100">
          <History className="h-5 w-5 text-cyan-400" />
          {T.title}
        </h1>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto scrollbar px-6 py-4">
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
              <table className="w-full min-w-[990px] text-left text-xs" data-fork-explore-table="1">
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
      </div>
    </div>
  )
}

export default ForkExplorePage
