/**
 * 「大涨数据」独立页（/rally）—— 分析页「大涨数据」按钮新窗口打开。
 *
 * 一张大表：每行 = 一只票历史上一波 ≥100% 的大涨（起涨点、涨幅、条件、条件评分）。
 * 点一行看那条条件的完整预览与评分明细。
 *
 * 口径（页面上也要写清，否则三个月后没人分得清）
 * ------------------------------------------
 * 1. 涨幅用**后复权**收盘算：不复权的话除权日的价格断层会被当成暴涨。
 * 2. 条件是用**起涨点当天为止**的窗口生成的（收盘后可知，不算穿越未来）。
 * 3. 评分 = 期望值 × 10（0 分 = 不赚不赔），与条件列表同口径。
 * 4. 分数说明「这种形态历史上出现过几次、后来 20 天平均怎么走」，不是买入建议。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertTriangle, ArrowDown, ArrowUp, Loader2, RefreshCw, X } from 'lucide-react'
import { Button } from '@panwatch/base-ui/components/ui/button'
import {
  getRally,
  listRally,
  rallyStats,
  scoreRally,
  type RallyDetail,
  type RallyItem,
  type RallyList,
  type RallyStats,
} from '@/lib/rally-api'
import { formatRule, type GroupNode } from '@/lib/screen-rule'

const TIERS = ['小盘', '中盘', '大盘', '超大盘'] as const

/**
 * 起涨前回撤分档。阈值与后端 `fork_rally/store.py` 的 DD_DEEP_MAX / DD_MID_MAX 同源
 * （-30% / -15%），后端负责判定并回传 key，这里只做显示，不重算。
 * 默认深跌反弹优先 —— 2026-12-08 那轮对照里，只有这一组的形态可被 30 日窗口刻画。
 */
const DD_BUCKETS = [
  { key: 'deep', label: '深跌反弹', hint: '起涨前回撤 ≤ -30%', cls: 'text-emerald-300 border-emerald-500/40' },
  { key: 'mid', label: '中跌启动', hint: '-30% < 回撤 ≤ -15%', cls: 'text-cyan-300 border-cyan-500/40' },
  { key: 'shallow', label: '浅跌启动', hint: '回撤 > -15%', cls: 'text-amber-300 border-amber-500/40' },
  { key: 'unknown', label: '无回撤数据', hint: '历史市值/价格缺失', cls: 'text-slate-400 border-slate-600/50' },
] as const

function ddLabel(bucket: RallyItem['dd_bucket']): string {
  return DD_BUCKETS.find((item) => item.key === bucket)?.label ?? '—'
}

function ddClass(bucket: RallyItem['dd_bucket']): string {
  return DD_BUCKETS.find((item) => item.key === bucket)?.cls ?? 'text-slate-600 border-slate-700'
}

/** 「涨 100% 用几个交易日」这一列的分档：≤20 快、21~60 中、>60 慢。 */
function speedClass(days: number | null): string {
  if (days === null) return 'text-slate-600'
  if (days <= 20) return 'text-emerald-300'
  if (days <= 60) return 'text-slate-300'
  return 'text-amber-300'
}

function tierClass(tier: string | null): string {
  switch (tier) {
    case '小盘':
      return 'text-emerald-300 border-emerald-500/40'
    case '中盘':
      return 'text-cyan-300 border-cyan-500/40'
    case '大盘':
      return 'text-amber-300 border-amber-500/40'
    case '超大盘':
      return 'text-fuchsia-300 border-fuchsia-500/40'
    default:
      return 'text-slate-400 border-slate-600/50'
  }
}

function statusBadge(item: RallyItem) {
  if (item.status === 'done' && item.score !== null) {
    const tone = item.score >= 20 ? 'text-emerald-300' : item.score > 0 ? 'text-amber-300' : 'text-rose-300'
    return <span className={`tabular-nums ${tone}`}>{item.score.toFixed(1)}</span>
  }
  if (item.status === 'failed') return <span className="text-slate-500">失败</span>
  return <span className="text-slate-500">未评分</span>
}

export default function ForkRally() {
  const [list, setList] = useState<RallyList | null>(null)
  const [stats, setStats] = useState<RallyStats | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [page, setPage] = useState(1)
  const [sort, setSort] = useState('dd_bucket')
  const [order, setOrder] = useState<'asc' | 'desc'>('asc')
  const [tier, setTier] = useState<string | null>(null)
  const [dd, setDd] = useState<'deep' | 'mid' | 'shallow' | 'unknown' | null>(null)
  const [minGain, setMinGain] = useState<number | null>(100)
  const [fastOnly, setFastOnly] = useState(true)
  const [buyableOnly, setBuyableOnly] = useState(false)
  const [onlyScored, setOnlyScored] = useState(false)
  const [detail, setDetail] = useState<RallyDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [scoring, setScoring] = useState(false)
  const [scoreHint, setScoreHint] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [rows, counters] = await Promise.all([
        listRally({
          page,
          size: 50,
          sort,
          order,
          tier,
          min_gain: minGain,
          status: onlyScored ? 'scored' : null,
          max_d50: fastOnly ? 60 : null,
          buyable: buyableOnly,
          dd,
        }),
        rallyStats(),
      ])
      setList(rows)
      setStats(counters)
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '读取失败')
    } finally {
      setLoading(false)
    }
  }, [page, sort, order, tier, minGain, onlyScored, fastOnly, buyableOnly, dd])

  useEffect(() => {
    void load()
  }, [load])

  const toggleSort = (key: string) => {
    if (sort === key) {
      setOrder((prev) => (prev === 'desc' ? 'asc' : 'desc'))
    } else {
      setSort(key)
      setOrder('desc')
    }
    setPage(1)
  }

  const openRow = async (item: RallyItem) => {
    setDetailLoading(true)
    try {
      setDetail(await getRally(item.id))
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : '读取详情失败')
    } finally {
      setDetailLoading(false)
    }
  }

  const pages = list?.pages ?? 1
  const total = list?.total ?? 0
  const conditionText = useMemo(() => {
    // cond_json 是个信封 {trading_days, markets, include_st, rule}（见 fork_rally/store.py），
    // 直接当 GroupNode 喂给 formatRule 会抛错 → 返回 null → 弹窗说「还没有生成条件」，
    // 而列表里明明写着「已生成」（用户 2026-12-17 第 4 条）。两种形状都兼容。
    const raw = (detail?.condition ?? null) as unknown
    if (!raw) return null
    const envelope =
      typeof raw === 'object' && raw !== null && 'rule' in (raw as Record<string, unknown>)
        ? ((raw as { rule: GroupNode | null }).rule ?? null)
        : (raw as GroupNode)
    if (!envelope) return null
    try {
      return formatRule(envelope)
    } catch {
      return null
    }
  }, [detail])

  const sortTh = (key: string, label: string) => (
    <th key={key} className="border-b border-slate-800 py-2 pr-2 font-normal">
      <button type="button" onClick={() => toggleSort(key)} className="inline-flex items-center gap-1 hover:text-slate-200">
        {label}
        {sort === key ? (order === 'desc' ? <ArrowDown className="h-3 w-3" /> : <ArrowUp className="h-3 w-3" />) : null}
      </button>
    </th>
  )

  return (
    <div className="fixed inset-0 flex flex-col bg-[#0b1220] text-slate-200">
      <header className="flex flex-wrap items-center gap-3 border-b border-slate-800 px-5 py-3">
        <div className="flex-1">
          <h1 className="text-lg font-semibold text-white">大涨数据</h1>
          <p className="mt-0.5 text-[11px] text-slate-400">
            全库扫出的 ≥{minGain ?? 100}% 大涨（谷底起 120 个交易日内达到，默认只看 60 日内涨够；已剔除上市不足 250 个交易日的新股）。
            「涨100%用了几天」= 首次涨够 100% 的交易日数；「起涨前回撤」= 谷底相对前 60 根最高收盘的跌幅。
          </p>
        </div>
        <div className="flex items-center gap-2 text-[11px] text-slate-400">
          {stats ? (
            <>
              <span data-fork-rally-total>全表 {stats.total} 条</span>
              <span className="text-slate-600">·</span>
              <span data-fork-rally-scored>已评分 {stats.scored}</span>
              {stats.failed > 0 && <span className="text-rose-300">失败 {stats.failed}</span>}
            </>
          ) : null}
          <Button size="sm" variant="ghost" onClick={() => void load()} data-fork-rally-refresh>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            刷新
          </Button>
        </div>
      </header>

      <div className="flex flex-wrap items-center gap-2 border-b border-slate-800 px-5 py-2 text-xs" data-fork-rally-ddfilter>
        <span className="text-slate-500">起涨前回撤</span>
        <button
          type="button"
          onClick={() => { setDd(null); setPage(1) }}
          className={`rounded border px-2 py-1 ${dd === null ? 'border-cyan-500 text-cyan-300' : 'border-slate-700 text-slate-400'}`}
        >
          全部
        </button>
        {DD_BUCKETS.map((bucket) => {
          const count = stats?.buckets?.find((row) => row.bucket === bucket.key)?.count
          return (
            <button
              key={bucket.key}
              type="button"
              data-fork-rally-dd={bucket.key}
              title={`${bucket.hint}${count === undefined ? '' : ` · 全表 ${count} 条（不随下方筛选变化）`}`}
              onClick={() => { setDd(bucket.key); setPage(1) }}
              className={`rounded border px-2 py-1 ${dd === bucket.key ? bucket.cls : 'border-slate-700 text-slate-400'}`}
            >
              {bucket.label}
              {count === undefined ? '' : ` ${count}`}
            </button>
          )
        })}
        <span className="ml-auto text-[11px] text-slate-500">
          默认按回撤分档排序，深跌反弹在前（同档内按涨幅降序）
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-2 border-b border-slate-800 px-5 py-2 text-xs">
        <span className="text-slate-500">市值档</span>
        <button
          type="button"
          onClick={() => { setTier(null); setPage(1) }}
          className={`rounded border px-2 py-1 ${tier === null ? 'border-cyan-500 text-cyan-300' : 'border-slate-700 text-slate-400'}`}
        >
          全部档
        </button>
        {TIERS.map((label) => (
          <button
            key={label}
            type="button"
            data-fork-rally-tier={label}
            onClick={() => { setTier(label); setPage(1) }}
            className={`rounded border px-2 py-1 ${tier === label ? tierClass(label) : 'border-slate-700 text-slate-400'}`}
          >
            {label}
          </button>
        ))}
        <span className="mx-1 text-slate-700">|</span>
        <label className="flex items-center gap-1 text-slate-400">
          涨幅 ≥
          <input
            type="number"
            value={minGain ?? ''}
            onChange={(event) => { setMinGain(event.target.value === '' ? null : Number(event.target.value)); setPage(1) }}
            className="w-16 rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-slate-200"
          />
          %
        </label>
        <label className="flex items-center gap-1 text-slate-400">
          <input type="checkbox" checked={onlyScored} onChange={(event) => { setOnlyScored(event.target.checked); setPage(1) }} />
          只看已评分
        </label>
        <label className="flex items-center gap-1 text-cyan-300">
          <input
            type="checkbox"
            data-fork-rally-fast
            checked={fastOnly}
            onChange={(event) => { setFastOnly(event.target.checked); setPage(1) }}
          />
          只看快速起涨（60 日内涨够）
        </label>
        <label className="flex items-center gap-1 text-cyan-300">
          <input
            type="checkbox"
            data-fork-rally-buyable
            checked={buyableOnly}
            onChange={(event) => { setBuyableOnly(event.target.checked); setPage(1) }}
          />
          只看买得进（次日非一字板）
        </label>
        <span className="ml-auto text-[11px] text-slate-500">
          点一行看那条条件的完整预览与评分明细
        </span>
      </div>

      {error && (
        <div className="mx-5 mt-2 flex items-center gap-2 rounded border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          <AlertTriangle className="h-3.5 w-3.5" />
          {error}
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-auto scrollbar px-5 py-3">
        <table className="w-full min-w-[1350px] border-separate border-spacing-0 text-xs">
          <thead className="sticky top-0 z-10 bg-[#0b1220]">
            <tr className="text-left text-slate-400">
              <th className="w-14 border-b border-slate-800 py-2 pr-2 font-normal">序号</th>
              <th className="border-b border-slate-800 py-2 pr-2 font-normal">股票</th>
              {sortTh('start_date', '起涨日期')}
              {sortTh('gain_pct', '峰值涨幅')}
              {sortTh('max_gain_pct', '最高涨幅')}
              {sortTh('days_to_50', '涨100%用了几天')}
              {sortTh('pre_dd_pct', '起涨前回撤')}
              {sortTh('dd_bucket', '回撤分组')}
              <th className="border-b border-slate-800 py-2 pr-2 font-normal">可买性</th>
              <th className="border-b border-slate-800 py-2 pr-2 font-normal">市值档</th>
              {sortTh('score', '条件评分')}
              <th className="border-b border-slate-800 py-2 pr-2 font-normal">胜率 P</th>
              <th className="border-b border-slate-800 py-2 pr-2 font-normal">样本 N</th>
              <th className="border-b border-slate-800 py-2 font-normal">条件</th>
            </tr>
          </thead>
          <tbody>
            {(list?.items ?? []).map((item, index) => (
              <tr
                key={item.id}
                data-fork-rally-row={item.id}
                onClick={() => void openRow(item)}
                className="cursor-pointer text-slate-300 hover:bg-slate-800/40"
              >
                <td className="border-b border-slate-800/60 py-1.5 pr-2 tabular-nums text-slate-500">
                  {(page - 1) * 50 + index + 1}
                </td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2">
                  <span className="text-slate-100">{item.name || item.code}</span>
                  <span className="ml-1.5 font-mono text-[11px] text-slate-500">{item.code}</span>
                </td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2 tabular-nums">{item.start_date}</td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2 tabular-nums text-rose-300">
                  {item.gain_pct == null ? '—' : `+${item.gain_pct.toFixed(1)}%`}
                </td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2 tabular-nums text-rose-400/80">
                  {/* ``== null`` 而不是 ``=== null``：老行 / 老接口没有 max_gain_pct，
                      写死 ``=== null`` 会对着 undefined 调 toFixed，整页白屏。 */}
                  {item.max_gain_pct == null ? '—' : `+${item.max_gain_pct.toFixed(1)}%`}
                </td>
                <td className={`border-b border-slate-800/60 py-1.5 pr-2 tabular-nums ${speedClass(item.days_to_50)}`}>
                  {item.days_to_50 === null ? '—' : `${item.days_to_50} 日`}
                </td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2 tabular-nums text-slate-500">
                  {item.pre_dd_pct === null ? '—' : `${item.pre_dd_pct.toFixed(1)}%`}
                </td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2" data-fork-rally-ddcell>
                  {item.dd_bucket === null ? (
                    <span className="text-slate-600">—</span>
                  ) : (
                    <span className={`rounded border px-1.5 py-0.5 text-[11px] ${ddClass(item.dd_bucket)}`}>
                      {ddLabel(item.dd_bucket)}
                    </span>
                  )}
                </td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2" data-fork-rally-buycell>
                  {item.halt_days !== null && item.halt_days > 0 ? (
                    <span className="text-amber-300" title={`起涨到涨够 100% 这段里停牌 ${item.halt_days} 个交易日`}>
                      含停牌 {item.halt_days} 日
                    </span>
                  ) : item.buyable === null ? (
                    <span className="text-slate-600">—</span>
                  ) : item.buyable ? (
                    <span className="text-emerald-300" title="起涨次日有振幅（不是一字板），这段也没停牌">
                      可买
                    </span>
                  ) : (
                    <span className="text-rose-300" title="起涨次日一字板（high = low），买不进去">一字板</span>
                  )}
                </td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2">
                  {item.tier ? (
                    <span className={`rounded border px-1.5 py-0.5 text-[11px] ${tierClass(item.tier)}`}>{item.tier}</span>
                  ) : (
                    <span className="text-slate-600">—</span>
                  )}
                </td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2">{statusBadge(item)}</td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2 tabular-nums text-slate-400">
                  {item.prob === null ? '—' : `${item.prob.toFixed(2)}%`}
                </td>
                <td className="border-b border-slate-800/60 py-1.5 pr-2 tabular-nums text-slate-500">{item.samples ?? '—'}</td>
                <td className="border-b border-slate-800/60 py-1.5 text-slate-500">
                  {item.status === 'done' ? '已生成' : item.status === 'failed' ? (item.message || '失败') : '待生成'}
                </td>
              </tr>
            ))}
            {!loading && (list?.items ?? []).length === 0 && (
              <tr>
                <td colSpan={12} className="py-10 text-center text-slate-500">
                  没有符合条件的数据。扫描还没跑完时这里会是空的。
                </td>
              </tr>
            )}
          </tbody>
        </table>
        {loading && (
          <div className="flex items-center gap-2 py-6 text-xs text-slate-500">
            <Loader2 className="h-3.5 w-3.5 animate-spin" /> 读取中…
          </div>
        )}
      </div>

      <footer className="flex items-center gap-3 border-t border-slate-800 px-5 py-2 text-xs text-slate-400">
        <span>共 {total} 条 · 第 {page}/{pages} 页</span>
        <div className="ml-auto flex items-center gap-2">
          <Button size="sm" variant="ghost" disabled={page <= 1} onClick={() => setPage((prev) => Math.max(1, prev - 1))}>
            上一页
          </Button>
          <Button size="sm" variant="ghost" disabled={page >= pages} onClick={() => setPage((prev) => Math.min(pages, prev + 1))}>
            下一页
          </Button>
        </div>
      </footer>

      {detail && (
        <div className="absolute inset-0 z-20 flex justify-end bg-black/50" onClick={() => setDetail(null)}>
          <aside
            className="flex h-full w-[560px] max-w-full flex-col overflow-y-auto scrollbar border-l border-slate-700 bg-[#0f1729] p-5"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="flex items-start justify-between">
              <div>
                <h2 className="text-base font-semibold text-white">
                  {detail.name || detail.code}
                  <span className="ml-2 font-mono text-xs text-slate-500">{detail.code}</span>
                </h2>
                <p className="mt-1 text-[11px] text-slate-400">
                  {detail.start_date} 起涨 → {detail.peak_date}，到峰值 {detail.days} 个交易日，
                  {detail.gain_pct === null ? '—' : ` +${detail.gain_pct.toFixed(1)}%`}
                  {detail.days_to_50 === null ? '' : `；涨 100% 用了 ${detail.days_to_50} 日`}
                  {detail.buyable === false ? '；起涨次日一字板，买不进' : ''}
                  {detail.halt_days !== null && detail.halt_days > 0
                    ? `；这段里停牌 ${detail.halt_days} 个交易日`
                    : ''}
                </p>
              </div>
              <button type="button" onClick={() => setDetail(null)} className="text-slate-400 hover:text-white">
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="mt-4 grid grid-cols-3 gap-3 text-xs">
              {[
                ['条件评分', detail.score === null ? '—' : detail.score.toFixed(1)],
                ['胜率 P', detail.prob === null ? '—' : `${detail.prob.toFixed(2)}%`],
                ['样本 N', detail.samples === null ? '—' : String(detail.samples)],
                ['平均盈利 W', detail.avg_win === null ? '—' : `${detail.avg_win.toFixed(2)}%`],
                ['平均亏损 L', detail.avg_loss === null ? '—' : `${detail.avg_loss.toFixed(2)}%`],
                ['期望 E', detail.expectancy === null ? '—' : `${detail.expectancy.toFixed(2)}%`],
                ['涨 100% 用', detail.days_to_50 === null ? '—' : `${detail.days_to_50} 日`],
                ['起涨前回撤', detail.pre_dd_pct === null ? '—' : `${detail.pre_dd_pct.toFixed(1)}%`],
                ['半路最大回撤', detail.max_dd_pct === null ? '—' : `${detail.max_dd_pct.toFixed(1)}%`],
                ['停牌天数', detail.halt_days === null ? '—' : `${detail.halt_days} 日`],
              ].map(([label, value]) => (
                <div key={label} className="rounded border border-slate-700/60 bg-slate-900/50 px-2 py-1.5">
                  <div className="text-[10px] text-slate-500">{label}</div>
                  <div className="mt-0.5 tabular-nums text-slate-100">{value}</div>
                </div>
              ))}
            </div>

            <div className="mt-4">
              <div className="text-[11px] text-slate-400">条件（窗口 {detail.window_days ?? '—'} 个交易日）</div>
              <div className="mt-1 rounded border border-slate-700/60 bg-slate-900/60 p-2.5 text-[11px] leading-relaxed text-slate-300">
                {conditionText ?? '这条事件还没有生成条件（待评分）。'}
              </div>
            </div>

            {detail.status !== 'done' && (
              <div className="mt-4 flex items-center gap-2">
                <Button
                  size="sm"
                  data-fork-rally-score={detail.id}
                  disabled={scoring}
                  onClick={async () => {
                    setScoring(true)
                    try {
                      await scoreRally(detail.id)
                      setScoreHint('已提交，约 1 分钟后点「刷新」看结果')
                    } catch (exc) {
                      setError(exc instanceof Error ? exc.message : '提交失败')
                    } finally {
                      setScoring(false)
                    }
                  }}
                >
                  {scoring ? <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" /> : null}
                  立即评分
                </Button>
                {scoreHint && <span className="text-[11px] text-emerald-300">{scoreHint}</span>}
                {!scoreHint && <span className="text-[11px] text-slate-500">约 1 分钟，只算这一条</span>}
              </div>
            )}

            <p className="mt-4 text-[10px] leading-relaxed text-slate-500">
              分数 = 期望值 × 10，0 分 = 不赚不赔。它说明「这种形态历史上出现过几次、之后 20 天平均怎么走」，
              不是买入建议。条件是事后从起涨点前夜生成的，天然带选择性，跨时段是否成立要另做样本外验证。
            </p>
          </aside>
        </div>
      )}

      {detailLoading && (
        <div className="absolute bottom-4 left-1/2 z-30 -translate-x-1/2 rounded bg-slate-800 px-3 py-1.5 text-xs text-slate-300">
          读取详情…
        </div>
      )}
    </div>
  )
}
