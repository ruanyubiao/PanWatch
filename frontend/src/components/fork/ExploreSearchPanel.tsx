/**
 * 「条件搜索」面板 —— 条件选股弹窗的**最后一个 tab**（用户 2026-12-02 第 2 条）。
 *
 * 为什么搬进弹窗
 * ------------
 * 原来它是 `/explore` 独立页里的第一个 tab，和「历史条件」并列。用户的实际动作是
 * 「先有一条条件、再想看能不能搜出更好的」—— 起点在条件选股弹窗里，所以搜索设置
 * 跟着条件走，历史条件单独留一个页面（那个页面反而更常单独开着看结果）。
 *
 * 布局（用户第 2 条，逐字实现）
 * -------------------------
 * - 没有「设置搜索条件」这个大标题；
 * - 三个设置各占**一行**，一行里依次是「标题 → 输入控件 → 说明」；
 * - 输入控件固定 240px（`w-60`），不随弹窗宽度拉伸 —— 否则三行控件的右边缘
 *   参差不齐，说明文字也跟着飘。
 *
 * 状态（用户第 4 条）
 * ---------------
 * - 「搜索中 / 空闲」这个状态标记保留，并搬到这里；
 * - 原来的「刷新」按钮去掉（状态本来就在轮询，按它只是心里安慰）。
 *
 * 一个容易误读的状态：`running` 但还没有 `current_name` = worker 在载入行情面板
 * （3~5 分钟）。这里写「正在载入行情面板」，不要显示成「正在计算」或当成卡死。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { History, Play, RotateCw, Square } from 'lucide-react'
import { cn } from '@panwatch/base-ui'
import { Button } from '@panwatch/base-ui/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@panwatch/base-ui/components/ui/select'
import { getExploreStatus, resumeExplore, startExplore, stopExplore, type ExploreStatus } from '@/lib/explore-api'
import {
  EXPLORE_DEFAULT_START,
  EXPLORE_EVAL_MARKETS,
  EXPLORE_EVAL_TRADING_DAYS,
  EXPLORE_TEXTS_ZH as T,
} from '@/lib/explore-texts'
import { rulePreviewText } from '@/lib/rule-preview'
import { listPresets, type ScreenPreset } from '@/lib/screen-presets'

const POLL_MS = 5000
// Radix 的 Select 不允许 value=""（空串=未选），所以空条件用一个哨兵值，提交前映射回 null
const EMPTY_BASE = '__empty__'

export const TIER_ALL = '__all__'

/** 四档市值（亿元，下界含、上界不含），与后端 fork_screen/tiers.py 同一口径。 */
export const TIER_OPTIONS = [
  { value: '小盘', label: '小盘（< 50 亿）' },
  { value: '中盘', label: '中盘（50–100 亿）' },
  { value: '大盘', label: '大盘（100–300 亿）' },
  { value: '超大盘', label: '超大盘（> 300 亿）' },
] as const
/** 输入控件固定宽度：w-60 = 240px（用户 2026-12-01 第 2 条，原来 160） */
const CONTROL_WIDTH = 'w-60'

export interface ExploreSearchPanelProps {
  /** 打开历史条件页（由弹窗注入：新窗口打开 /explore，不带导航） */
  onOpenHistory?: () => void
}

function formatScore(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return T.noValue
  return T.score(value)
}

/** 一行设置：标题 → 控件 → 说明（用户第 2 条要求的结构，三行都套这一个壳） */
function FieldRow({
  label,
  hint,
  htmlFor,
  field,
  children,
}: {
  label: string
  hint: string
  htmlFor?: string
  field: string
  children: React.ReactNode
}) {
  return (
    <div className="flex items-center gap-3" data-fork-explore-field={field}>
      {htmlFor ? (
        <label htmlFor={htmlFor} className="w-20 shrink-0 text-[11px] text-muted-foreground">
          {label}
        </label>
      ) : (
        <span className="w-20 shrink-0 text-[11px] text-muted-foreground">{label}</span>
      )}
      <div className={cn(CONTROL_WIDTH, 'shrink-0')}>{children}</div>
      <span
        className="min-w-0 flex-1 truncate text-[11px] text-muted-foreground/80"
        title={hint}
      >
        {hint}
      </span>
    </div>
  )
}

export function ExploreSearchPanel({ onOpenHistory }: ExploreSearchPanelProps) {
  const [status, setStatus] = useState<ExploreStatus | null>(null)
  const [statusError, setStatusError] = useState<string | null>(null)
  const [presets, setPresets] = useState<ScreenPreset[]>([])
  const [baseName, setBaseName] = useState<string>('')
  // 市值分档（用户 2026-12-06）：空 = 不分档。档位边界与后端 tiers.py 一一对应。
  const [tier, setTier] = useState<string>('')
  const [startDate, setStartDate] = useState<string>(EXPLORE_DEFAULT_START)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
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

  useEffect(() => {
    void loadStatus()
    listPresets()
      .then(rows => setPresets(rows))
      .catch(() => setPresets([]))
  }, [loadStatus])

  // 搜索在跑时每 5 秒刷一次状态：当前条件会一直变，人要看到进度在动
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

  const running = Boolean(status?.running)
  const baseValue = baseName || EMPTY_BASE

  const onStart = async () => {
    setBusy(true)
    setActionError(null)
    try {
      await startExplore({
        base_name: baseName || null,
        start_date: startDate || EXPLORE_DEFAULT_START,
        end_date: null,
        tier: tier || null,
      })
      await loadStatus()
    } catch (error) {
      setActionError(T.startFailed(error instanceof Error ? error.message : String(error)))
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

  /**
   * 继续上一次搜索（用户 2026-12-03 第 3 条：「被中断重启，可以重新开始计算」）。
   *
   * 只在「空闲 + 上一次确实搜过东西」时出现 —— 空会话续跑没有意义。
   */
  const canResume = !running && (status?.searched ?? 0) > 0 && Boolean(status?.id)
  const onResume = async () => {
    setBusy(true)
    setActionError(null)
    try {
      await resumeExplore(status?.id ?? null)
      await loadStatus()
    } catch (error) {
      setActionError(T.resumeFailed(error instanceof Error ? error.message : String(error)))
    } finally {
      setBusy(false)
    }
  }

  /**
   * 两行内容（用户 2026-12-03：删掉重复的「进度」行）：
   *
   *   开始时间: 2020-10-11 12:10:10
   *   正在计算: p11031735-v114 （阈值 vol_ratio_single.window: 4 → 3）
   *   条件预览: 统计窗口30个交易日 AND 全部·不含ST AND ( … )
   *
   * 时间取会话的 `started_at`，不是「现在」—— 刷新页面不能把它算成新的开始时间。
   * 预览用和后端同样的执行口径（30 个交易日 / 全部市场 / 不含 ST），所以这里写死
   * 这三个常量而不是读界面上的设置：搜索用的就是这一套，跟界面填的不一定一样。
   */
  const startedLine = useMemo(() => {
    if (!status?.started_at) return '—'
    return status.started_at
  }, [status?.started_at])

  const computingLine = useMemo(() => {
    if (!running) return T.idle
    if (!status?.current_name) return T.loadingPanel
    const op = status.current_op ? `（${status.current_op}）` : ''
    return `${status.current_name}${op}`
  }, [running, status?.current_name, status?.current_op])

  const previewLine = useMemo(() => {
    const rule = status?.current_rule
    if (!rule || typeof rule !== 'object') return running ? T.noPreview : '—'
    return rulePreviewText(
      { rule, trading_days: EXPLORE_EVAL_TRADING_DAYS, markets: EXPLORE_EVAL_MARKETS, include_st: false },
      T.noPreview,
    )
  }, [running, status?.current_rule])

  return (
    <div className="space-y-2.5" data-fork-explore-panel="1">
      {/* 状态 + 计数 + 历史条件入口（刷新按钮按用户第 4 条去掉） */}
      <div className="flex flex-wrap items-center gap-2">
        <span
          data-fork-explore-state="1"
          className={cn(
            'inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px]',
            running ? 'bg-emerald-500/15 text-emerald-600' : 'bg-muted text-muted-foreground',
          )}
        >
          <span className={cn('h-1.5 w-1.5 rounded-full', running ? 'bg-emerald-500' : 'bg-muted-foreground/50')} />
          {running ? T.stateRunning : T.stateIdle}
        </span>
        <span className="text-[11px] text-muted-foreground">
          {T.searched(status?.searched ?? 0)}
          <span className="mx-1 opacity-50">·</span>
          {T.kept(status?.kept ?? 0)}
        </span>
        {/* 历史条件紧跟计数（用户 2026-12-03：不要挪到最右侧） */}
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="h-7 px-2 text-[12px]"
          onClick={() => onOpenHistory?.()}
          data-fork-explore-history="1"
        >
          <History className="mr-1 h-3.5 w-3.5" />
          {T.historyButton}
        </Button>
      </div>

      <div className="space-y-2" data-fork-explore-fields="1">
        <FieldRow label={T.base} hint={T.baseHint} field="base">
          <Select
            value={baseValue}
            onValueChange={value => setBaseName(value === EMPTY_BASE ? '' : value)}
            disabled={running}
          >
            <SelectTrigger data-fork-explore-base="1" aria-label={T.base} className="h-7 w-full text-[12px]">
              <SelectValue placeholder={T.baseEmpty} />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={EMPTY_BASE} className="text-[12px]">{T.baseEmpty}</SelectItem>
              {presets.map(preset => (
                <SelectItem key={preset.name} value={preset.name} className="text-[12px]">
                  {preset.name}
                  {preset.score === null || preset.score === undefined
                    ? ''
                    : `（${formatScore(preset.score)} 分）`}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </FieldRow>

        <FieldRow label={T.tier} hint={T.tierHint} field="tier">
          <Select
            value={tier || TIER_ALL}
            onValueChange={value => setTier(value === TIER_ALL ? '' : value)}
            disabled={running}
          >
            <SelectTrigger data-fork-explore-tier="1" aria-label={T.tier} className="h-7 w-full text-[12px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={TIER_ALL} className="text-[12px]">{T.tierAll}</SelectItem>
              {TIER_OPTIONS.map(option => (
                <SelectItem key={option.value} value={option.value} className="text-[12px]">
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </FieldRow>

        <FieldRow label={T.rangeStart} hint={T.startHint} htmlFor="fork-explore-start" field="start">
          <input
            id="fork-explore-start"
            type="date"
            data-fork-explore-start="1"
            className="h-7 w-full rounded-md border border-input bg-background px-2 text-[12px] text-foreground"
            value={startDate}
            min="2010-01-01"
            onChange={event => setStartDate(event.target.value)}
            disabled={running}
          />
        </FieldRow>

        <FieldRow label={T.rangeEnd} hint={T.endHint} field="end">
          <div
            data-fork-explore-end="1"
            className="flex h-7 w-full items-center rounded-md border border-border bg-muted/40 px-2 text-[12px] text-muted-foreground"
          >
            {T.rangeNow}
            {status?.end_date ? ` · ${status.end_date}` : ''}
          </div>
        </FieldRow>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {running ? (
          <Button
            data-fork-explore-action="stop"
            variant="destructive"
            size="sm"
            className="h-7 px-2 text-[12px]"
            onClick={() => void onStop()}
            disabled={busy}
          >
            <Square className="mr-1.5 h-3.5 w-3.5" />
            {busy ? T.stopping : T.stop}
          </Button>
        ) : (
          <Button
            data-fork-explore-action="start"
            size="sm"
            className="h-7 px-2 text-[12px]"
            onClick={() => void onStart()}
            disabled={busy}
          >
            <Play className="mr-1.5 h-3.5 w-3.5" />
            {busy ? T.starting : T.start}
          </Button>
        )}
        <span className="text-[11px] text-muted-foreground">{T.gate}</span>
        {canResume ? (
          <Button
            data-fork-explore-action="resume"
            variant="outline"
            size="sm"
            className="h-7 px-2 text-[12px]"
            onClick={() => void onResume()}
            disabled={busy}
            title={T.resumeHint}
          >
            <RotateCw className="mr-1.5 h-3.5 w-3.5" />
            {T.resume(status?.searched ?? 0)}
          </Button>
        ) : null}
      </div>

      <div
        data-fork-explore-current="1"
        className={cn(
          'space-y-0.5 rounded-md border px-2.5 py-1.5 text-[12px]',
          running
            ? 'border-cyan-700/40 bg-cyan-500/5 text-cyan-700 dark:text-cyan-200'
            : 'border-border bg-muted/30 text-muted-foreground',
        )}
      >
        <div className="flex gap-2" data-fork-explore-started="1">
          <span className="shrink-0 text-[11px] text-muted-foreground">{T.startedAt}:</span>
          <span className="min-w-0 break-all tabular-nums">{startedLine}</span>
        </div>
        <div className="flex gap-2" data-fork-explore-computing="1">
          <span className="shrink-0 text-[11px] text-muted-foreground">{T.computing}:</span>
          <span className="min-w-0 break-all">{computingLine}</span>
        </div>
        <div className="flex gap-2" data-fork-explore-preview="1">
          <span className="shrink-0 text-[11px] text-muted-foreground">{T.preview}:</span>
          <span className="min-w-0 break-all text-[11px] leading-relaxed">{previewLine}</span>
        </div>
      </div>

      {actionError ? <p className="text-[11px] text-rose-500">{actionError}</p> : null}
      {statusError ? <p className="text-[11px] text-amber-500">{T.loadFailed(statusError)}</p> : null}
      <p className="text-[10px] leading-relaxed text-muted-foreground/80">{T.scoreNote}</p>
    </div>
  )
}

export default ExploreSearchPanel
