import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Filter, HelpCircle, Loader2, Save, Trash2, X, ArrowUpDown, ArrowDown, ArrowUp } from 'lucide-react'
import { ForkHoverPopover } from '@/components/fork/ForkHoverPopover'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { Switch } from '@panwatch/base-ui/components/ui/switch'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@panwatch/base-ui/components/ui/select'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@panwatch/base-ui/components/ui/dialog'
import { useConfirm } from '@panwatch/base-ui/components/ui/confirm-dialog'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@panwatch/base-ui/components/ui/tabs'
import { useToast } from '@panwatch/base-ui/components/ui/toast'
import { ExploreSearchPanel } from '@/components/fork/ExploreSearchPanel'
import { explorePath } from '@/lib/explore-api'
import {
  MAX_TRADING_DAYS,
  MIN_TRADING_DAYS,
  SCREEN_MARKETS,
  SCREEN_TEXTS_ZH,
  addChild,
  countConditions,
  countConditionsIn,
  createCondition,
  createGroup,
  duplicateNode,
  ensureIds,
  findConflictGroup,
  findNode,
  fillDefaultParams,
  formatScopedRule,
  migrateLegacyMarketCap,
  removeNode,
  requiredBarsOf,
  toApiRequest,
  treeDepth,
  updateNode,
  validateScreenRequest,
  type GroupNode,
  type LogicOperator,
  type RuleNode,
  type ScreenRequest,
  type ScreenResponse,
  type ScreenMarket,
  type ValidationIssue,
} from '@/lib/screen-rule'
import { cleanNumeric } from '@/components/fork/ScreenNumberField'
import { rulePreviewText } from '@/lib/rule-preview'
import {
  ScreenStepButtons,
  STEP_INPUT_CLASSES,
  stepValue,
  type StepDirection,
} from '@/components/fork/ScreenStepButtons'
import { ScreenConditionGroup, type ScreenTreeHandlers } from '@/components/fork/ScreenConditionGroup'
import { screenStocks } from '@/lib/screen-api'
import {
  SCREEN_PRESET_TEXTS_ZH,
  listScoreJobs,
  scorePreset,
  type ScoreJob,
  type ScreenPreset,
} from '@/lib/screen-presets'

/**
 * fork 专用：条件选股弹窗（需求规格 §5.2 / §5.3 / §5.4 / §6）。
 *
 * 状态全部在**草稿**里：`initialRequest` 只在打开时读一次（「修改条件」用它恢复
 * 上次的设置），编辑过程中不碰页面上的选股结果 —— 只有点「开始选股」成功，
 * 才通过 `onResult(resp, req)` 把结果交给页面。所以「取消 / 请求失败」都不会
 * 让分析页的表格发生任何变化。
 *
 * 数字输入用字符串保存在草稿里（`daysText` 等）：受控 number input 一旦把
 * 空串转成 0，「清空重输」就会卡成 `0`。提交前统一 `Number()`。
 *
 * 基础筛选的三个字段都是「标题 + 控件同一行」（用户反馈），且控件自身限死取值
 * 范围（`BaseNumberInput`：越界当场夹回边界，非法字符敲不进去）。
 *
 * 宽度：`max-w-[968px]`，比上游默认的 768px 宽 200px（用户反馈，条件树 + 参数浮层
 * 在 768px 里太挤）。
 *
 * 高度：**固定 680px**（用户 2026-12-02 第 1 条：切 tab 不要改变窗口大小）。三个 tab
 * 的内容各自在内部滚动，条件树超过 220px 也只滚那一块 —— 所以「条件组合变多」不会
 * 把弹窗撑大，也不会有第二根页面滚动条。
 */

const T = SCREEN_TEXTS_ZH

/**
 * 弹窗的三个 tab（用户 2026-11-06 第 1 条 + 2026-12-02 第 2 条）。
 *
 * 原来拆成「条件选股 / 新建条件」两页，实际操作要在两页之间来回跳，所以又合并回
 * 一页 —— `build` 就是原来整页的用途（选时间 + 选/建条件 + 执行搜索 + 保存）。
 *
 * `list` 是新增的「条件列表」：表格列出全部已保存条件，操作列可编辑 / 复制 / 删除。
 *
 * `search` 是 2026-12-02 从 `/explore` 独立页搬进来的「条件搜索」：给一条基础条件、
 * 机器不停微调 → 打分，分数高的留下。它排**最后**，因为它是在已有条件之上做的
 * 下一步动作，不是入口。历史条件仍然在 `/explore` 那个独立页里看。
 */
type ScreenDialogTab = 'build' | 'list' | 'search'

/**
 * 统计窗口默认值（交易日）。
 *
 * 用户要求恢复成 30，但**不要让它看起来像「已选中」**：值照填，焦点不给它
 * （见渲染处 `onOpenAutoFocus`），否则输入框一带上焦点描边，视觉上就是「选中的控件」。
 */
const DEFAULT_TRADING_DAYS = 30

interface DraftForm {
  daysText: string
  markets: ScreenMarket[]
  /**
   * 「全部市场」是否处于选中态（用户 2026-10-23 第 1 条）。
   *
   * 以前「全部」就是「四个市场都在 markets 里」，于是勾了「全部」之后四个市场的
   * 复选框**一起显示成选中** —— 用户看到的是「所有复选框都选中了」，而他要的是
   * 「全部和其他几个组成 radio 组」：勾全部 → 其他取消；点其他 → 全部取消。
   *
   * 所以把「全部」提成独立状态：``marketAll = true`` 时 markets 仍是四个市场
   * （提交给后端的形式不变），但四个复选框一律渲染成**未选中**。
   */
  marketAll: boolean
  includeSt: boolean
  rule: GroupNode
  /** 窗口结束日（`YYYY-MM-DD`）；空 = 库里最新交易日 */
  asofText: string
  /**
   * 是否启用「窗口截止日」。
   *
   * 用户 2026-10-21 第 2 条：日期输入框后面加一个复选框 —— 不勾 = 不指定日期
   * （沿用「库里最新交易日」的规则），勾上才把填的日期交给后端推导交易日。
   * 不勾时输入框禁用、值清空（不参与校验、也不会提交）。
   */
  asofEnabled: boolean
}

/**
 * 打开时的草稿。
 *
 * `request === null` 表示「第一次打开」：统计窗口预填 30（默认值），但弹窗打开时
 * **不把焦点交给它**（见渲染处的 `onOpenAutoFocus`），所以它只是一格填好的数字，
 * 不会带着焦点描边出现。其余保持可用状态（四个市场全选、不含 ST、空根组）。
 * 「修改条件」传回上次的请求时按请求原样回填。
 */
function toDraft(request: ScreenRequest | null): DraftForm {
  if (!request) {
    return {
      daysText: String(DEFAULT_TRADING_DAYS),
      markets: [...SCREEN_MARKETS],
      marketAll: true,
      includeSt: false,
      rule: createGroup('AND'),
      asofText: '',
      asofEnabled: false,
    }
  }
  return {
    daysText: String(request.trading_days),
    // 市场至少留一个（老请求里如果空着，退回「全部」）
    markets: request.markets.length ? [...request.markets] : [...SCREEN_MARKETS],
    // 四个市场都在 = 「全部」（老请求没有这个区分，按等价语义还原）
    marketAll: !request.markets.length || request.markets.length === SCREEN_MARKETS.length,
    includeSt: request.include_st,
    // 老条件文件里的基础市值区间 → 两条市值条件（见 migrateLegacyMarketCap）
    // 再把缺 id 的节点补上 id：根节点常常没有 id，缺了它折叠/属性都会失灵
    rule: ensureIds(migrateLegacyMarketCap({ ...request, rule: stripCollapsed(request.rule) })),
    asofText: request.asof ?? '',
    // 老请求带日期 = 用户当时指定过 → 勾上
    asofEnabled: Boolean(request.asof),
  }
}

/**
 * 载入条件时剥掉 `collapsed`（纯 UI 状态，保存时也会剥掉，见 screen-rule.ts 的提交转换）。
 *
 * 原来的实现里 `...node` 把每层的 `collapsed` 原样带了过来 —— 名字叫 strip、实际什么
 * 都没剥。于是只要库里某条条件存过 `collapsed: true`，一打开就是折叠态；而根组当时
 * 不渲染箭头，那棵树就再也展不开了（用户 2026-12-03 第 1 条）。
 */
function stripCollapsed(node: GroupNode): GroupNode {
  const { collapsed: _collapsed, ...rest } = node as GroupNode & { collapsed?: boolean }
  return {
    ...rest,
    children: node.children.map(child =>
      child.type === 'group' ? stripCollapsed(child) : child,
    ),
  }
}

/** 窗口留空 → NaN：校验报「统计窗口需为 1–250 的整数」，不会被悄悄当成 0。 */
function daysOf(form: DraftForm): number {
  const text = form.daysText.trim()
  return text === '' ? Number.NaN : Number(text)
}

function toRequest(form: DraftForm): ScreenRequest {
  return {
    trading_days: daysOf(form),
    markets: [...form.markets],
    include_st: form.includeSt,
    // 总市值是条件列表里的一条条件，不再是基础筛选参数
    rule: form.rule,
    asof: form.asofEnabled && form.asofText.trim() !== '' ? form.asofText.trim() : null,
  }
}

/**
 * 基础筛选里的数字框（草稿里存的是**字符串**，所以不走 `ScreenNumberField`）。
 *
 * 只吃数字（整数场不吃小数点、负数只在 min < 0 时吃一个开头的负号），越界
 * 立刻夹回边界 —— 「由条件的限制，最好控件直接有限制，不让输入」。
 * 右侧带一对加减按钮（用户反馈：参照原生 number 的上下箭头），点一次 ±1，
 * 走的是同一条夹取逻辑；↑/↓ 键等价。
 */
function BaseNumberInput({
  text,
  min,
  max,
  integer = true,
  allowEmpty = false,
  screenField,
  ariaLabel,
  className = '',
  onText,
}: {
  text: string
  min: number
  max: number
  integer?: boolean
  allowEmpty?: boolean
  screenField: string
  ariaLabel: string
  className?: string
  onText: (text: string) => void
}) {
  const parsed = text.trim() === '' ? Number.NaN : Number(text)
  const stepBase = Number.isFinite(parsed) ? parsed : min

  const applyStep = (direction: StepDirection) => {
    onText(String(stepValue(parsed, direction, min, max, integer)))
  }

  return (
    <span className={`relative flex items-stretch ${className}`}>
      <input
        type="text"
        inputMode={integer ? 'numeric' : 'decimal'}
        role="spinbutton"
        aria-label={ariaLabel}
        aria-valuemin={min}
        aria-valuemax={max}
        data-screen-field={screenField}
        value={text}
        onChange={event => {
          const cleaned = cleanNumeric(event.target.value, integer, min < 0)
          // 空串 / 孤立负号：先留着（allowEmpty 时提交会被校验拦住）
          if (cleaned === '' || cleaned === '-' || cleaned === '.') {
            onText(cleaned)
            return
          }
          const parsedValue = Number(cleaned)
          if (!Number.isFinite(parsedValue)) {
            onText(cleaned)
            return
          }
          if (parsedValue < min) {
            onText(String(min))
            return
          }
          if (parsedValue > max) {
            onText(String(max))
            return
          }
          onText(cleaned)
        }}
        onBlur={() => {
          if (allowEmpty) return
          if (text.trim() === '' || text === '-' || text === '.') onText(String(min))
        }}
        onKeyDown={event => {
          if (event.key === 'ArrowUp' && stepBase < max) {
            event.preventDefault()
            applyStep(1)
          } else if (event.key === 'ArrowDown' && stepBase > min) {
            event.preventDefault()
            applyStep(-1)
          }
        }}
        className={STEP_INPUT_CLASSES}
      />
      <ScreenStepButtons
        onStep={applyStep}
        canStepUp={stepBase < max}
        canStepDown={stepBase > min}
        label={ariaLabel}
      />
    </span>
  )
}

/** 条件列表里「分数」那一列：单分数（null = 还没评分）。 */
function scoreText(score?: number | null): string {
  if (score === null || score === undefined) return SCREEN_PRESET_TEXTS_ZH.scoreNone
  return score.toFixed(1)
}

/** 胜率：百分数一位小数；没评过就是「—」（不是 0%）。 */
function probText(prob?: number | null): string {
  if (prob === null || prob === undefined) return SCREEN_PRESET_TEXTS_ZH.scoreNone
  return `${prob.toFixed(1)}%`
}

/** 平均盈利 / 平均亏损 / 期望：百分数两位小数（存储就是百分数，不再乘 100）。 */
function pctText(value?: number | null): string {
  if (value === null || value === undefined) return SCREEN_PRESET_TEXTS_ZH.scoreNone
  return `${value.toFixed(2)}%`
}

/** `2026-11-06T10:00:05` → `2026-11-06 10:00`；认不出来就原样显示。 */
function savedAtText(raw?: string | null): string {
  if (!raw) return SCREEN_PRESET_TEXTS_ZH.scoreNone
  const text = raw.replace('T', ' ')
  return text.length >= 16 ? text.slice(0, 16) : text
}

/**
 * 条件来源那一列的文案：「手动 / 搜索 / 搜索·改 / 对照 / 导入」。
 *
 * 出身（``source``）与「人工改过」（``edited_at``）是两个事实，显示时合成一个：
 * 机器产出的被人工改过就加「·改」后缀 —— 这正是用户问的第三种情况，
 * 它既不是「手动」（出身仍是搜索），也不该和纯搜索产物混在一起。
 */
function sourceBase(preset: ScreenPreset): string {
  const source = preset.source || 'manual'
  return source === 'search'
    ? SCREEN_TEXTS_ZH.sourceSearch
    : source === 'analog'
      ? SCREEN_TEXTS_ZH.sourceAnalog
      : source === 'import'
        ? SCREEN_TEXTS_ZH.sourceImport
        : SCREEN_TEXTS_ZH.sourceManual
}

function sourceLabel(preset: ScreenPreset): string {
  const base = sourceBase(preset)
  const source = preset.source || 'manual'
  const edited = Boolean(preset.edited_at) && source !== 'manual'
  return edited ? `${base}${SCREEN_TEXTS_ZH.sourceEditedSuffix}` : base
}

/** 来源文案的颜色：搜索=主色，搜索·改=琥珀（提醒「这条已经和人有关了」）。 */
function sourceClass(preset: ScreenPreset): string {
  const source = preset.source || 'manual'
  if (source === 'search' || source === 'analog') {
    return preset.edited_at ? 'text-amber-500' : 'text-primary'
  }
  return 'text-muted-foreground'
}

// ---------------------------------------------------------------- 表头排序
//
// 2026-12-10（用户第 2 条）：条件列表的表头加排序，三态循环与分析页那张表一致
// ——未排序 → 降序 → 升序 → 取消。``firstDir`` 统一 ``'desc'``：数值列「大的在前」
// 是唯一直觉；名字 / 来源 / 时间也照分析页的做法走同一条，别为几列单独开例外，
// 否则「点第一下是升还是降」要靠记忆。

type PresetSortKey =
  | 'name'
  | 'source'
  | 'verdict'
  | 'prob'
  | 'win'
  | 'loss'
  | 'expect'
  | 'score'
  | 'signals'
  | 'saved'

interface PresetSort {
  key: PresetSortKey
  dir: 'asc' | 'desc'
}

/** 判定排序用的名次：合格 > 待观察 > 不合格（未评分不参与，恒排最后）。 */
const VERDICT_RANK: Record<string, number> = { admit: 2, hold: 1, drop: 0 }

/** 取排序值。``null`` = 这一行没有可比的值（未评分、没有来源…），恒排最后。 */
function presetSortValue(preset: ScreenPreset, key: PresetSortKey): number | string | null {
  switch (key) {
    case 'name':
      return preset.name
    case 'source':
      return preset.source || 'manual'
    case 'verdict':
      return preset.verdict ? (VERDICT_RANK[preset.verdict] ?? null) : null
    case 'prob':
      return preset.prob ?? null
    case 'win':
      return preset.avg_win ?? null
    case 'loss':
      return preset.avg_loss ?? null
    case 'expect':
      return preset.expectancy ?? null
    case 'score':
      return preset.score ?? null
    case 'signals':
      return preset.signals ?? null
    case 'saved':
      return preset.saved_at ?? null
    default:
      return null
  }
}

/** 三态：未排序 → 第一档（默认降序）→ 第二档 → 回到接口原始顺序。 */
function nextPresetSort(current: PresetSort | null, key: PresetSortKey): PresetSort | null {
  if (!current || current.key !== key) return { key, dir: 'desc' }
  if (current.dir === 'desc') return { key, dir: 'asc' }
  return null
}

function presetSortIcon(sort: PresetSort | null, key: PresetSortKey): 'none' | 'asc' | 'desc' {
  if (!sort || sort.key !== key) return 'none'
  return sort.dir
}

/** 表头悬停：说的是「下一次点击会发生什么」。 */
function presetSortHint(sort: PresetSort | null, key: PresetSortKey): string {
  const state = presetSortIcon(sort, key)
  if (state === 'none') return T.sortToDesc
  if (state === 'desc') return T.sortToAsc
  return T.sortCancel
}

/** 排好的副本：空值恒排最后，同值时按名字定序（翻页/轮询刷新不会跳来跳去）。 */
function sortPresets(list: ScreenPreset[], sort: PresetSort | null): ScreenPreset[] {
  if (!sort) return list
  const rows = [...list]
  rows.sort((a, b) => {
    const av = presetSortValue(a, sort.key)
    const bv = presetSortValue(b, sort.key)
    if (av === null && bv === null) return a.name.localeCompare(b.name)
    if (av === null) return 1
    if (bv === null) return -1
    const diff =
      typeof av === 'string' || typeof bv === 'string'
        ? String(av).localeCompare(String(bv), 'zh-Hans-CN')
        : av - bv
    if (diff === 0) return a.name.localeCompare(b.name)
    return sort.dir === 'asc' ? diff : -diff
  })
  return rows
}

/** 可排序表头（三态）。与分析页表格同一套交互：点表头循环、图标跟着状态走。 */
function SortTh({
  label,
  sortKey,
  sort,
  onSort,
  className,
  title,
  width,
}: {
  label: string
  sortKey: PresetSortKey
  sort: PresetSort | null
  onSort: (key: PresetSortKey) => void
  className?: string
  title?: string
  width?: string
}) {
  const state = presetSortIcon(sort, sortKey)
  return (
    <th
      className={`${width ?? ''} px-2 py-1.5 font-normal ${className ?? 'text-left'}`}
      title={title}
      aria-sort={state === 'asc' ? 'ascending' : state === 'desc' ? 'descending' : 'none'}
    >
      <button
        type="button"
        aria-label={T.sortBy(label)}
        title={presetSortHint(sort, sortKey)}
        onClick={() => onSort(sortKey)}
        data-fork-preset-sort={sortKey}
        className={`inline-flex items-center gap-1 transition-colors hover:text-primary ${
          state === 'none' ? '' : 'text-primary'
        }`}
      >
        {label}
        {state === 'none' && <ArrowUpDown className="h-3 w-3 text-muted-foreground/40" />}
        {state === 'desc' && <ArrowDown className="h-3 w-3" />}
        {state === 'asc' && <ArrowUp className="h-3 w-3" />}
      </button>
    </th>
  )
}

/** 判定那一格：合格 / 待观察 / 不合格；没评过分就是「—」。 */
function verdictOf(preset: ScreenPreset): { label: string; className: string; keep: string; hint: string } | null {
  if (preset.score === null || preset.score === undefined) return null
  const rel = preset.rel_pp
  const hasRel = rel !== null && rel !== undefined && Boolean(preset.tier)
  if (preset.verdict === 'drop') {
    return {
      label: T.keepFail,
      className: 'text-destructive',
      keep: 'fail',
      hint: hasRel ? T.hintKeepFail(preset.tier as string, rel as number) : T.hintKeepTierUnknown,
    }
  }
  if (preset.verdict === 'admit') {
    return {
      label: T.keepPass,
      className: 'text-emerald-500',
      keep: 'pass',
      hint: hasRel ? T.hintKeepPass(preset.tier as string, rel as number) : T.hintKeepTierUnknown,
    }
  }
  return {
    label: T.keepHold,
    className: 'text-amber-500',
    keep: 'hold',
    hint: hasRel ? T.hintKeepHold(preset.tier as string, rel as number) : T.hintKeepTierUnknown,
  }
}

export function ScreenStocksDialog({
  open,
  onOpenChange,
  initialRequest,
  asof,
  onResult,
  presetName = null,
  presets = [],
  onSelectPreset,
  onDeletePreset,
  onSavePreset,
  onRefreshPresets,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  initialRequest?: ScreenRequest | null
  asof?: string | null
  onResult: (response: ScreenResponse, request: ScreenRequest) => void
  /** 打开时正在编辑哪条已保存条件（传了：保存会覆盖它、删除可用）。 */
  presetName?: string | null
  /** 「条件列表」里要展示的全部条件。 */
  presets?: ScreenPreset[]
  /** 编辑对象变了（选中 / 清空 / 复制）时通知页面，页面据此记住「正在改哪一条」。 */
  onSelectPreset?: (name: string | null) => void
  /**
   * 删除条件。返回值决定弹窗要不要把条件树一起清空：
   * 返回 ``false``（用户取消确认 / 删除失败）= 保留；``true`` 或不返回 = 已删除、清空。
   */
  onDeletePreset?: (name: string) => void | boolean | Promise<void | boolean>
  /**
   * 底部「保存」：把**当前草稿**交出去。
   *
   * ``name`` 有值 = 覆盖这个已保存条件；``null`` = 还没保存过 → 页面弹「输入名字」。
   */
  onSavePreset?: (request: ScreenRequest, name: string | null) => void
  /** 后台打分算完之后，页面据此重新拉一次条件列表（分数变了）。 */
  onRefreshPresets?: () => void
}) {
  const { toast } = useToast()
  const askConfirm = useConfirm()
  const [form, setForm] = useState<DraftForm>(() => toDraft(initialRequest ?? null))
  /**
   * 正在编辑的已保存条件（用户 2026-11-06 第 1 条：两个 tab 合并成一个）。
   *
   * 合并后只有一份草稿，所以「正在改哪一条」也只剩一个 —— 选中即编辑，清空即新建，
   * 复制则把内容装进草稿但**不算已保存**（editingName = null）。
   */
  const [editingName, setEditingName] = useState<string | null>(presetName ?? null)
  /**
   * 默认落在「新建条件」：合并后这里是唯一能干活的页面（选时间 → 选/建条件 → 搜），
   * 「条件列表」是管理入口。
   */
  const [tab, setTab] = useState<ScreenDialogTab>('build')
  const [issues, setIssues] = useState<ValidationIssue[]>([])
  const [submitted, setSubmitted] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const contentRef = useRef<HTMLDivElement | null>(null)
  /** 后台打分任务的本地快照（轮询 listScoreJobs）：用来显示「计算中」和防重复点击。 */
  const [jobs, setJobs] = useState<Record<string, ScoreJob>>({})
  /** 「条件列表」里正在跑选股的那条（防止连点两次同时跑两条）。 */
  const [runningPreset, setRunningPreset] = useState<string | null>(null)
  /** 条件列表表头排序（2026-12-10 用户第 2 条）：三态循环，只影响这一屏的顺序。 */
  const [presetSort, setPresetSort] = useState<PresetSort | null>(null)
  /** 排好序的副本。未排序时原样返回接口顺序（不复制，避免每帧新建数组）。 */
  const listedPresets = useMemo(() => sortPresets(presets, presetSort), [presets, presetSort])
  /** 已经提示过「算完了」的名字，避免每次轮询都弹一遍 toast。 */
  const doneNotified = useRef<Set<string>>(new Set())
  /**
   * 草稿里的规则是从哪条已保存条件装进来的（applyPreset 时记下，清空时抹掉）。
   *
   * 为什么不能只看 `editingName`：它是跟着页面的 `presetName` 走的，两边一旦有一帧
   * 不同步（先装内容、父组件回传名字还没落到 state），删除那一步就会判断成「删的不是
   * 正在改的那条」，于是下拉框清空了、下面条件树却还挂着它的规则 —— 用户看到的就是
   * 「删了但没删干净」。用 ref 记「内容出处」，删除时按它比一次，就不依赖时序。
   */
  const loadedPresetRef = useRef<string | null>(null)

  // 每次打开都按最新的 initialRequest 重置草稿（「修改条件」要把上次的请求原样带回）
  useEffect(() => {
    if (open) {
      setForm(toDraft(initialRequest ?? null))
      // 「内容出处」跟着这次打开的目标走：编辑某条 → 就是它；新建 → 没有
      loadedPresetRef.current = presetName ?? null
      setIssues([])
      setSubmitted(false)
      setSubmitting(false)
      setError(null)
    }
    // presetName 故意不进依赖：它每次变化都重跑的话，会把用户正在改的草稿冲掉
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialRequest])

  /**
   * 「正在改哪一条」只跟着页面的 presetName 走，**不重置草稿**。
   *
   * 合并成一个 tab 之后，选中条件 → 弹窗自己装内容 → 通知页面 → 页面回传名字。
   * 如果这件写进上面那个 effect，回传一次就把刚装好的草稿又冲掉了。
   */
  useEffect(() => {
    setEditingName(presetName ?? null)
  }, [presetName])

  /** 每次打开都回到「新建条件」tab（列表只是管理入口，不该记住上次停在哪）。 */
  useEffect(() => {
    if (open) setTab('build')
  }, [open])

  /**
   * 「条件列表」里的打分任务轮询（用户 2026-11-30 第 3 条）。
   *
   * 打分是后台进程（一条全历史约 6 分钟），页面只负责：显示「计算中…」、
   * 算完自动刷新列表、失败给一句原因。轮询只在列表 tab 打开时跑，关掉就停。
   */
  useEffect(() => {
    if (!open || tab !== 'list') return
    let alive = true
    const tick = async () => {
      try {
        const next = await listScoreJobs()
        if (!alive) return
        setJobs(next)
        const finished = Object.keys(next).filter(
          name => next[name]?.state === 'done' && !doneNotified.current.has(name),
        )
        if (finished.length > 0) {
          for (const name of finished) doneNotified.current.add(name)
          toast(T.scoreDone, 'success')
          onRefreshPresets?.()
        }
      } catch {
        // 轮询失败不打扰用户：下一轮再试（任务本身在后台跑，不受页面影响）
      }
    }
    void tick()
    const timer = window.setInterval(() => void tick(), 4000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [open, tab, toast, onRefreshPresets])

  /** 点「打分」：只排任务，不等结果。已经在算 / 有别的在算都会给一句人话。 */
  const handleScore = useCallback(
    async (name: string) => {
      try {
        const job = await scorePreset(name)
        setJobs(current => ({ ...current, [name]: job }))
        doneNotified.current.delete(name)
        if (job.state === 'started') {
          toast(T.scoreStarted(name), 'success')
        } else if (job.state === 'running') {
          toast(T.scoreRunning, 'info')
        } else if (job.state === 'busy') {
          toast(T.scoreBusy(String(job.name ?? '')), 'info')
        } else if (job.state === 'failed') {
          toast(T.scoreFailed(job.message ?? ''), 'error')
        }
      } catch (exc) {
        const message = exc instanceof Error ? exc.message : String(exc)
        toast(T.scoreFailed(message), 'error')
      }
    },
    [toast],
  )

  /**
   * 「条件列表」里那颗「选股」：直接用这条已保存条件跑一次选股，不依赖弹窗里的草稿。
   * 成功后把结果交给页面（与「开始选股」同一条路径：onResult），并关掉弹窗。
   */
  const handleRunPreset = useCallback(
    async (preset: ScreenPreset) => {
      if (runningPreset) return
      const payload = toApiRequest(preset.request)
      setRunningPreset(preset.name)
      setError(null)
      try {
        const response = await screenStocks(payload)
        toast(T.success(response.total), 'success')
        onResult(response, payload)
        onOpenChange(false)
      } catch (exc) {
        const message = exc instanceof Error ? exc.message : String(exc)
        toast(T.failed(message), 'error')
      } finally {
        setRunningPreset(null)
      }
    },
    [runningPreset, toast, onResult, onOpenChange],
  )

  const request = useMemo(() => toRequest(form), [form])
  const liveIssues = useMemo(() => validateScreenRequest(request), [request])
  // 预览要把统计窗口一起传进去：阴阳线计数的「窗口最后一天」是哨兵（m=0），
  // 不知道窗口长度就只能显示成「阳线多于阴线」，看不出范围（用户第 3 条）。
  // 统计窗口与市场也作为条件拼在树前面（用户 2026-11-04 第 2 条）—— 只是显示，
  // 执行仍走 request.trading_days / request.markets。
  const preview = useMemo(
    () => formatScopedRule(form.rule, request.trading_days, request),
    [form.rule, request],
  )
  const shownIssues = submitted ? liveIssues : issues

  /**
   * 把某条已保存条件装进草稿。
   *
   * ``mode='edit'``  = 接着改它（保存覆盖原条件、删除可用）；
   * ``mode='copy'``  = 复制成新条件（内容一样但**没保存过**，保存时问新名字）。
   */
  const applyPreset = useCallback(
    (name: string, mode: 'edit' | 'copy') => {
      const preset = presets.find(item => item.name === name)
      if (!preset) return
      setForm(toDraft({ ...preset.request, rule: fillDefaultParams(preset.request.rule) }))
      setIssues([])
      setSubmitted(false)
      setError(null)
      const nextName = mode === 'edit' ? name : null
      // 复制出来的是「新条件」，内容出处就不再是那条已保存条件了
      loadedPresetRef.current = nextName
      setEditingName(nextName)
      onSelectPreset?.(nextName)
      setTab('build')
      if (mode === 'copy') toast(SCREEN_PRESET_TEXTS_ZH.copied(name), 'success')
    },
    [onSelectPreset, presets, toast],
  )

  /** 清空选择 = 回到「新增条件」（内容也清掉，不留下上一条的残渣）。 */
  const clearPreset = useCallback(() => {
    loadedPresetRef.current = null
    setForm(toDraft(null))
    setEditingName(null)
    setIssues([])
    setSubmitted(false)
    setError(null)
    onSelectPreset?.(null)
  }, [onSelectPreset])

  /**
   * 删除已保存条件（用户 2026-12-03 第 1 条）。
   *
   * 删掉的**正是**当前正在编辑的那条时，条件树要一起清空：否则下拉框已经指向一条
   * 不存在的条件，下面却还挂着它的规则，用户会以为「删了但没删干净」。
   *
   * 只在**真的删成功**之后才清空 —— 父组件会先弹确认框、再发 DELETE，取消或失败时
   * 返回 false，这时条件树必须原样留着（否则点「取消」也把手上正在改的东西弄没了）。
   */
  const handleDeletePreset = useCallback(
    (name: string) => {
      const result = onDeletePreset?.(name)
      const done = (ok: boolean) => {
        // 删掉的是「草稿里现在装着的那条」就清空 —— 同时看 editingName 和内容出处，
        // 任一命中都清，避免两边不同步时留下「下拉空了、树还挂着」的状态。
        if (ok && (name === editingName || name === loadedPresetRef.current)) clearPreset()
      }
      if (result && typeof (result as Promise<unknown>).then === 'function') {
        void (result as Promise<boolean | void>).then(value => done(value !== false))
        return
      }
      done(result !== false)
    },
    [clearPreset, editingName, onDeletePreset],
  )

  const conflict = useMemo(() => findConflictGroup(form.rule), [form.rule])
  const bars = useMemo(() => requiredBarsOf(request), [request])
  const conditions = countConditions(form.rule)
  const depth = treeDepth(form.rule)
  /**
   * 条件参数校验用的窗口：窗口留空时按上限 250 算。
   *
   * 否则「连续 N 日阳线」这类跟窗口联动的参数会在窗口还空着的时候被卡到 1，
   * 用户填完窗口再回头看，条件参数已经被改小了 —— 真正拦提交的是统计窗口
   * 自己那条校验。
   */
  const effectiveDays = Number.isFinite(request.trading_days)
    ? Math.min(Math.max(MIN_TRADING_DAYS, Math.trunc(request.trading_days)), MAX_TRADING_DAYS)
    : MAX_TRADING_DAYS
  /**
   * 「窗口截止日」说明里的天数：取统计窗口输入框的当前值（留空/非数字时为 null，
   * 文案退回「统计窗口填的交易日数」）。之前这里写死 30，改了窗口还显示 30。
   */
  const daysForAsofHint =
    form.daysText.trim() !== '' && Number.isFinite(request.trading_days)
      ? Math.max(1, Math.trunc(request.trading_days))
      : null

  const setRule = useCallback((rule: GroupNode) => setForm(current => ({ ...current, rule })), [])

  const handlers: ScreenTreeHandlers = useMemo(
    () => ({
      addCondition: (groupId, name, params) => {
        const node = createCondition(name)
        setRule(addChild(form.rule, groupId, { ...node, params } as RuleNode))
      },
      addGroup: groupId => setRule(addChild(form.rule, groupId, createGroup('AND'))),
      setOperator: (groupId, operator: LogicOperator) =>
        setRule(updateNode(form.rule, groupId, node => (node.type === 'group' ? { ...node, operator } : node))),
      toggleCollapse: groupId =>
        setRule(
          updateNode(form.rule, groupId, node =>
            node.type === 'group' ? { ...node, collapsed: !node.collapsed } : node,
          ),
        ),
      removeGroup: groupId => {
        const node = findNode(form.rule, groupId)
        if (!node) return
        const count = countConditionsIn(node)
        if (count === 0) {
          setRule(removeNode(form.rule, groupId))
          return
        }
        void askConfirm(T.deleteGroupConfirm(count), { destructive: true, title: T.deleteGroupTitle }).then(ok => {
          if (ok) setRule(removeNode(form.rule, groupId))
        })
      },
      updateCondition: (conditionId, params) =>
        setRule(
          updateNode(form.rule, conditionId, node =>
            node.type === 'condition' ? ({ ...node, params } as RuleNode) : node,
          ),
        ),
      duplicateCondition: conditionId => setRule(duplicateNode(form.rule, conditionId)),
      removeCondition: conditionId => setRule(removeNode(form.rule, conditionId)),
    }),
    [askConfirm, form.rule, setRule],
  )

  /**
   * 市场是「全部 / 其他」组成的 **radio 组**（用户 2026-10-23 第 1 条）：
   *
   * - 点「全部」→ 全部选中、其他四个**取消选中**（再点「全部」不会取消，只能选不能取消）；
   * - 全部状态下点某个市场 → 全部取消、只留这一个；
   * - 其他状态下点某个市场 → 该市场加入 / 退出，可以多选；
   * - **不允许一个都不选**（最后一个市场不能被取消）。
   */
  const toggleMarket = (market: ScreenMarket) => {
    setForm(current => {
      // 「全部」状态下点某个市场 → 只保留它（全部被取消选中）
      if (current.marketAll) {
        return { ...current, marketAll: false, markets: [market] }
      }
      const selected = current.markets.includes(market)
      if (selected && current.markets.length === 1) return current
      const next = selected
        ? current.markets.filter(item => item !== market)
        : [...current.markets, market]
      // 保持 SCREEN_MARKETS 的顺序（请求里顺序无所谓，但 UI 与预览要稳定）
      const ordered = SCREEN_MARKETS.filter(item => next.includes(item))
      return {
        ...current,
        markets: ordered,
        // 手动凑齐四个市场 = 又回到「全部」态：否则四个复选框全亮、和「全部」重复
        marketAll: ordered.length === SCREEN_MARKETS.length,
      }
    })
  }

  const allSelected = form.marketAll
  const noneSelected = form.markets.length === 0

  const handleSubmit = async () => {
    setSubmitted(true)
    setIssues(liveIssues)
    if (liveIssues.length > 0) {
      // 焦点移到第一处错误：字段用 data-screen-field 标记，节点用 data-node-id
      const first = liveIssues[0]
      const selector = first.nodeId ? `[data-node-id="${first.nodeId}"]` : `[data-screen-field="${first.path}"]`
      window.setTimeout(() => {
        document.querySelector<HTMLElement>(selector)?.focus?.()
      }, 0)
      return
    }
    const payload = toApiRequest(request)
    const controller = new AbortController()
    abortRef.current = controller
    const timer = window.setTimeout(() => controller.abort(), 60000)
    setSubmitting(true)
    setError(null)
    try {
      const response = await screenStocks(payload, controller.signal)
      toast(T.success(response.total), 'success')
      onResult(response, payload)
      onOpenChange(false)
    } catch (exc) {
      const message = exc instanceof Error ? exc.message : String(exc)
      // 弹窗不关、表格不变：用户可以直接再点一次「开始选股」
      setError(T.failed(message))
    } finally {
      window.clearTimeout(timer)
      abortRef.current = null
      setSubmitting(false)
    }
  }

  const handleCancel = () => {
    if (submitting && abortRef.current) abortRef.current.abort()
    onOpenChange(false)
  }

  /**
   * 底部「保存」：保存的是**当前草稿**，不要求先跑一次选股。
   *
   * 草稿不合法时**不落盘**（同一套校验、同样标红字段），否则会存下一个跑不通的
   * 条件；合法就交给页面 —— 有名字（正在编辑已保存条件）直接覆盖，没名字弹输入框。
   */
  const handleSave = () => {
    setSubmitted(true)
    setIssues(liveIssues)
    if (liveIssues.length > 0) {
      const first = liveIssues[0]
      const selector = first.nodeId ? `[data-node-id="${first.nodeId}"]` : `[data-screen-field="${first.path}"]`
      window.setTimeout(() => {
        document.querySelector<HTMLElement>(selector)?.focus?.()
      }, 0)
      return
    }
    onSavePreset?.(toApiRequest(request), editingName)
  }

  const formDisabled = submitting

  /** 规则预览块。 */
  const previewBlock = (
    <div className="space-y-1">
      <div className="text-[11px] text-muted-foreground">{T.previewTitle}</div>
      <div
        className="whitespace-pre-wrap break-words rounded-md border border-dashed border-border px-2 py-1.5 font-mono text-[11px] text-foreground"
        data-fork-screen-preview
      >
        {preview}
      </div>
    </div>
  )

  /**
   * 「选择条件」下拉（合并后只剩这一份）。
   *
   * × 与下拉箭头完全重合，鼠标移上去箭头变 ×（用户 2026-11-04 的效果）：
   * 不透明底色盖住箭头；onPointerDown 拦住 Radix 的展开；tabIndex=-1 不给键盘
   * 用户留隐藏的 Tab 停靠点。
   */
  const presetPicker = (
    <div className="flex flex-wrap items-center gap-2" data-fork-screen-preset-picker="build">
      <span className="w-24 shrink-0 text-[12px] font-medium text-foreground">{T.buildConditionTitle}</span>
      <div className="group/preset relative w-[240px]">
        <Select
          // 换选中项就重挂一次：Radix 的 value 从 undefined 变字符串时会被判成
          // 「受控/非受控切换」，同一实例上会打警告。
          key={editingName ?? 'none'}
          value={editingName ?? undefined}
          disabled={presets.length === 0}
          onValueChange={next => applyPreset(next, 'edit')}
        >
          <SelectTrigger
            className="h-7 w-[240px] text-[12px]"
            data-fork-preset-select="build"
            aria-label={SCREEN_PRESET_TEXTS_ZH.pickerLabel}
            title={
              presets.length === 0
                ? SCREEN_PRESET_TEXTS_ZH.menuEmpty
                : SCREEN_PRESET_TEXTS_ZH.pickerLabel
            }
          >
            <SelectValue
              placeholder={
                presets.length === 0
                  ? SCREEN_PRESET_TEXTS_ZH.menuEmpty
                  : SCREEN_PRESET_TEXTS_ZH.pickerPlaceholder
              }
            />
          </SelectTrigger>
          <SelectContent className="min-w-[260px]">
            {presets.map(preset => (
              <SelectItem
                key={preset.name}
                value={preset.name}
                className="text-[12px]"
                // 悬停看完整规则，免得同名前缀的两个条件分不清。
                // 走 rulePreviewText 而不是直接 formatRule：一是口径与「条件列表 /
                // 历史条件」的名字列 tooltip 一致（含「统计窗口 / 市场」前缀），二是
                // 条件树来自数据库，形状不对时它回退成名字，不会让下拉整块渲染失败。
                title={rulePreviewText(preset.request, preset.name)}
              >
                {preset.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {editingName && (
          <button
            type="button"
            data-fork-preset-clear
            tabIndex={-1}
            aria-label={SCREEN_PRESET_TEXTS_ZH.pickerClear}
            title={SCREEN_PRESET_TEXTS_ZH.pickerClear}
            className="pointer-events-none absolute right-4 top-1/2 flex h-4 w-4 -translate-y-1/2 items-center justify-center rounded bg-card text-muted-foreground opacity-0 transition-opacity hover:text-foreground group-hover/preset:pointer-events-auto group-hover/preset:opacity-100"
            onPointerDown={event => {
              event.preventDefault()
              event.stopPropagation()
            }}
            onClick={event => {
              event.stopPropagation()
              clearPreset()
            }}
          >
            <X className="h-3.5 w-3.5" />
          </button>
        )}
      </div>
      <div className="text-[11px] text-muted-foreground">{T.buildConditionHint}</div>
    </div>
  )

  return (
    <Dialog open={open} onOpenChange={next => (next ? onOpenChange(true) : handleCancel())}>
      <DialogContent
        ref={contentRef}
        className="flex h-[780px] max-h-[92vh] max-w-[1168px] flex-col"
        data-fork-screen-dialog
        tabIndex={-1}
        /**
         * 打开时不把焦点交给第一个输入框。
         *
         * 统计窗口带默认值 30，而 Radix 的默认行为是聚焦第一个可聚焦元素 ——
         * 正好是那个数字框，于是它一打开就带着焦点描边和光标，看起来像「已选中」。
         * 这里把焦点留在弹窗容器自身：仍在对话框内部（可访问性），但没有输入框
         * 呈现选中态。
         */
        onOpenAutoFocus={event => {
          event.preventDefault()
          contentRef.current?.focus()
        }}
      >
        <DialogHeader>
          <DialogTitle>{T.title}</DialogTitle>
          <DialogDescription className="sr-only">{T.description}</DialogDescription>
        </DialogHeader>

        <Tabs
          value={tab}
          onValueChange={value => setTab(value === 'list' ? 'list' : value === 'search' ? 'search' : 'build')}
          className="flex min-h-0 flex-1 flex-col"
        >
          <TabsList className="mb-1 shrink-0" data-fork-screen-tabs>
            <TabsTrigger value="build" data-fork-screen-tab="build">
              {T.tabBuild}
            </TabsTrigger>
            <TabsTrigger value="list" data-fork-screen-tab="list">
              {T.tabList}
            </TabsTrigger>
            <TabsTrigger value="search" data-fork-screen-tab="search">
              {T.tabSearch}
            </TabsTrigger>
          </TabsList>

          {/* 新建条件：选时间 → 选/建条件 → 预览 → 保存 / 开始选股（合并后的单页） */}
          {/*
            三个 TabsContent 都必须带 data-[state=inactive]:hidden（用户 2026-12-03 第 1 条）。
            原因：Radix 用 `hidden` 属性隐藏非活动面板，而 `hidden` 只是 UA 样式表的
            `display:none`；本面板为了撑满高度写了 `flex`（作者样式），会把 `display:none`
            顶掉 —— 于是「条件列表」在别的 tab 打开时依然可见，和「新建条件」一起瓜分
            弹窗高度（各占一半），看起来就是「切了 tab 但下面还挂着另一页、内容被挤出去」。
            `data-[state=inactive]:hidden` 是带属性选择器的变体，特异性高于单个 `flex`，
            稳定胜出，不依赖样式表顺序。
          */}
          <TabsContent
            value="build"
            className="mt-2 flex min-h-0 flex-1 flex-col overflow-hidden pr-1 data-[state=inactive]:hidden"
          >
            {/* 整个 tab 只有**一个**滚动条（用户 2026-12-03 第 2 条）。
                原来三层：tab 自己滚一层、条件树 max-h-[220px] 滚一层、规则预览再滚一层，
                滚轮常常滚在错误的层上，看起来像「页面卡住」。现在由外层统一滚，
                条件树和预览都只是普通内容，不再各自开滚动区。 */}
            <div
              className="min-h-0 flex-1 overflow-y-auto scrollbar pr-1"
              data-fork-screen-build-scroll
            >
            {/* 「正在编辑已保存条件「xxx」：改完点「开始选股」查看结果。」整行已删
                （用户 2026-12-03 第 3 条）。编辑中这个名字在下拉框里已经选着，
                不必再用一行文字重复一遍。 */}

            <fieldset disabled={formDisabled} className="space-y-2 disabled:opacity-60">
              {/* 选择时间 / 选择已有条件 / 基础筛选三块合并成一个框（用户 2026-12-02 第 1 条：
                  减少区域之间的间隔），框内每一行都是「标题 → 控件 → 说明」，不再上下叠三层。 */}
              <div className="space-y-2 rounded-lg border border-border/60 p-3" data-fork-screen-merged>
                {/* 窗口截止日：不勾「启用」= 库里最新交易日；勾上后从这天往前数「统计窗口」
                    个交易日。非交易日由后端落到 ≤ 它的最大交易日，所以这里不拦。 */}
                <div className="flex flex-wrap items-center gap-2" data-fork-screen-asof>
                  <span className="w-24 shrink-0 text-[12px] font-medium text-foreground">{T.useTimeTitle}</span>
                  <input
                    type="date"
                    aria-label={T.asofLabel}
                    data-screen-field="asof"
                    value={form.asofText}
                    disabled={!form.asofEnabled}
                    onChange={event =>
                      setForm(current => ({ ...current, asofText: event.target.value }))
                    }
                    className="h-7 rounded-md border border-input bg-background px-2 text-[12px] text-foreground disabled:cursor-not-allowed disabled:opacity-50"
                  />
                  <label className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground">
                    <input
                      type="checkbox"
                      className="h-3.5 w-3.5 accent-primary"
                      checked={form.asofEnabled}
                      aria-label={T.asofEnable}
                      data-screen-field="asof_enabled"
                      onChange={event => {
                        const enabled = event.target.checked
                        // 勾上时给一个能直接改的起点：优先当前数据日期，其次今天
                        const fallback = asof ?? new Date().toISOString().slice(0, 10)
                        setForm(current => ({
                          ...current,
                          asofEnabled: enabled,
                          asofText: enabled ? current.asofText || fallback : '',
                        }))
                      }}
                    />
                    {T.asofEnable}
                  </label>
                  {/* 说明与前面的控件之间留出更大间距（用户 2026-12-01 第 3 条）：
                      勾选框和说明挤在一起时，读起来像是勾选框的注脚而不是这一行的解释。
                      2026-12-31：说明前加提示图标（同统计窗口那行），天数跟着统计窗口输入值走。 */}
                  <span
                    className="ml-3 inline-flex items-center gap-1"
                    data-fork-screen-asof-hint
                  >
                    <ForkHoverPopover
                      side="bottom"
                      align="start"
                      openOnFocus
                      trigger={
                        <HelpCircle
                          className="h-3.5 w-3.5 shrink-0 cursor-help text-muted-foreground/60 hover:text-foreground"
                          aria-label={T.asofHelpTitle}
                        />
                      }
                      title={T.asofHelpTitle}
                      content={
                        <ul className="space-y-1">
                          {T.asofHelp.map(line => (
                            <li key={line}>{line}</li>
                          ))}
                        </ul>
                      }
                    />
                    <span className="text-[11px] text-muted-foreground" data-fork-screen-asof-hint-text>
                      {T.asofHint(daysForAsofHint)}
                    </span>
                  </span>
                </div>

                {presetPicker}
              </div>

              {/* 统计窗口 / 市场 + 条件树（用户 2026-12-03 第 3、4 条）：
                  - 「基础筛选」这个标题和它的说明删掉；
                  - 「条件组合」这个大标题也删掉；
                  - 统计窗口、市场搬进这一块，样式与「根条件组」那一行一致
                    （text-[11px] + py-1 的普通行，不再有自己的小框）。
                  它们本来就是这套判定每天都要用的执行口径，和根条件组同一层，
                  单独摆一个标题框会让人以为「另外一个设置」。 */}
              <div className="rounded-lg border border-border/60 p-3">
                <div className="flex flex-wrap items-center gap-2 py-1" data-fork-screen-window-row>
                  <span className="w-24 shrink-0 text-[11px] text-muted-foreground">{T.tradingDays}</span>
                    <BaseNumberInput
                      screenField="trading_days"
                      ariaLabel={T.tradingDays}
                      text={form.daysText}
                      min={MIN_TRADING_DAYS}
                      max={MAX_TRADING_DAYS}
                      allowEmpty
                      className="w-20"
                      onText={next => setForm(current => ({ ...current, daysText: next }))}
                    />
                  <span className="text-[11px] text-muted-foreground">{T.tradingDaysSuffix}</span>
                  {/* 统计窗口说明（用户 2026-12-31）：紧跟「个交易日」之后 → 先留间隔 → 提示图标
                      （悬停/聚焦展开详细口径）→ 一行小字说明。 */}
                  <span className="ml-3 inline-flex items-center gap-1" data-fork-screen-window-hint>
                    <ForkHoverPopover
                      side="bottom"
                      align="start"
                      openOnFocus
                      trigger={
                        <HelpCircle
                          className="h-3.5 w-3.5 shrink-0 cursor-help text-muted-foreground/60 hover:text-foreground"
                          aria-label={T.tradingDaysHelpTitle}
                        />
                      }
                      title={T.tradingDaysHelpTitle}
                      content={
                        <ul className="space-y-1">
                          {T.tradingDaysHelp.map(line => (
                            <li key={line}>{line}</li>
                          ))}
                        </ul>
                      }
                    />
                    <span className="text-[11px] text-muted-foreground">{T.tradingDaysHint}</span>
                  </span>
                </div>

                <div className="flex flex-wrap items-center gap-2 py-1" data-fork-screen-market-row>
                  <span className="w-24 shrink-0 text-[11px] text-muted-foreground">{T.market}</span>
                  <div className="flex flex-wrap items-center gap-1" role="group" aria-label={T.market}>
                    <button
                      type="button"
                      aria-pressed={allSelected ? true : noneSelected ? false : 'mixed'}
                      aria-label={T.marketAll}
                      data-fork-screen-market-all
                      onClick={() =>
                        setForm(current => ({
                          ...current,
                          // 「全部」只能选中，不能取消（要取消就逐个点掉其他市场）
                          marketAll: true,
                          markets: [...SCREEN_MARKETS],
                        }))
                      }
                      className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] transition-colors ${
                        allSelected
                          ? 'border-primary/60 bg-primary/10 text-primary'
                          : 'border-border text-muted-foreground hover:text-foreground'
                      }`}
                    >
                      <span
                        className="flex h-2.5 w-2.5 items-center justify-center rounded-[2px] border border-current/60 text-[8px] leading-none"
                        aria-hidden
                      >
                        {allSelected ? '✓' : noneSelected ? '' : '–'}
                      </span>
                      {T.marketAll}
                    </button>
                    {SCREEN_MARKETS.map(market => {
                      const label = {
                        sh: '上证',
                        sz: '深证',
                        cyb: '创业',
                        kcb: '科创',
                      }[market]
                      // 「全部」选中时，其他四个一律显示为未选中（radio 组语义）
                      const selected = !form.marketAll && form.markets.includes(market)
                      return (
                        <button
                          key={market}
                          type="button"
                          aria-pressed={selected}
                          data-fork-screen-market={market}
                          onClick={() => toggleMarket(market)}
                          className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] transition-colors ${
                            selected
                              ? 'border-primary/60 bg-primary/10 text-primary'
                              : 'border-border text-muted-foreground hover:text-foreground'
                          }`}
                        >
                          <span
                            className="flex h-2.5 w-2.5 items-center justify-center rounded-[2px] border border-current/60 text-[8px] leading-none"
                            aria-hidden
                          >
                            {selected ? '✓' : ''}
                          </span>
                          {label}
                        </button>
                      )
                    })}
                  </div>
                  {/* ST / *ST 跟在市场按钮后面，留一点间隔；不再单独占一行、也没有自己的标题 */}
                  <div className="ml-3 flex items-center gap-1.5">
                    <Switch
                      checked={form.includeSt}
                      aria-label={T.includeSt}
                      data-screen-field="include_st"
                      onCheckedChange={checked => setForm(current => ({ ...current, includeSt: checked }))}
                    />
                    <span className="text-[11px] text-muted-foreground">{T.includeSt}</span>
                  </div>
                </div>

                <div
                  className="mt-1 border-t border-border/40 pt-1"
                  data-fork-screen-rule-scroll
                >
                  <ScreenConditionGroup
                    node={form.rule}
                    depth={1}
                    isRoot
                    tradingDays={effectiveDays}
                    handlers={handlers}
                    issues={shownIssues}
                    submitted={submitted}
                  />
                </div>
              </div>

              {previewBlock}
              {conflict ? <div className="text-[11px] text-muted-foreground">{T.conflictHint}</div> : null}
            </fieldset>
            </div>
          </TabsContent>

          {/* 条件列表：全部已保存条件（名字 / 分数 / 创建时间 / 操作） */}
          {/* 条件列表：整块高度跟着弹窗走（用户 2026-12-03 第 3 条）。
              原来表格外层写死 max-h-[46vh]，视口一高就只占半截、下面空一大块，
              视口一矮又超出弹窗。现在这一 tab 是 flex 列、表格外层 flex-1 + min-h-0，
              剩余高度全给它，超出的行由表格自己滚（表头 sticky 不动）。 */}
          <TabsContent
            value="list"
            className="mt-2 flex min-h-0 flex-1 flex-col overflow-hidden pr-1 data-[state=inactive]:hidden"
          >
            <div className="mt-2 flex shrink-0 items-center justify-between">
              <span className="text-[11px] text-muted-foreground" data-fork-preset-count>
                {T.listCount(presets.length)}
              </span>
            </div>
            <div className="mt-2 min-h-0 flex-1 overflow-auto scrollbar rounded-md border border-border/60">
              <table className="w-full min-w-[960px] border-collapse text-[12px]" data-fork-preset-table>
                <thead className="sticky top-0 z-10 bg-card text-[11px] text-muted-foreground">
                  <tr>
                    <SortTh
                      label={T.listColName}
                      sortKey="name"
                      sort={presetSort}
                      onSort={key => setPresetSort(cur => nextPresetSort(cur, key))}
                    />
                    <SortTh
                      label={T.listColSource}
                      sortKey="source"
                      sort={presetSort}
                      onSort={key => setPresetSort(cur => nextPresetSort(cur, key))}
                      title={T.hintSourceCol}
                      width="w-20"
                    />
                    {/* 判定独立成列、紧跟来源后面（用户 2026-12-10 第 1 条）：
                        原来它和分数挤在同一格，看着像「197.3 待观察」是一个数。 */}
                    <SortTh
                      label={T.listColKeep}
                      sortKey="verdict"
                      sort={presetSort}
                      onSort={key => setPresetSort(cur => nextPresetSort(cur, key))}
                      title={T.hintVerdictCol}
                      width="w-16"
                    />
                    <SortTh
                      label={T.listColProb}
                      sortKey="prob"
                      sort={presetSort}
                      onSort={key => setPresetSort(cur => nextPresetSort(cur, key))}
                      title={T.hintProb}
                      className="text-right"
                      width="w-24"
                    />
                    <SortTh
                      label={T.listColWin}
                      sortKey="win"
                      sort={presetSort}
                      onSort={key => setPresetSort(cur => nextPresetSort(cur, key))}
                      title={T.hintWin}
                      className="text-right"
                      width="w-28"
                    />
                    <SortTh
                      label={T.listColLoss}
                      sortKey="loss"
                      sort={presetSort}
                      onSort={key => setPresetSort(cur => nextPresetSort(cur, key))}
                      title={T.hintLoss}
                      className="text-right"
                      width="w-28"
                    />
                    <SortTh
                      label={T.listColExpect}
                      sortKey="expect"
                      sort={presetSort}
                      onSort={key => setPresetSort(cur => nextPresetSort(cur, key))}
                      title={T.hintExpect}
                      className="text-right"
                      width="w-24"
                    />
                    <SortTh
                      label={T.listColScore}
                      sortKey="score"
                      sort={presetSort}
                      onSort={key => setPresetSort(cur => nextPresetSort(cur, key))}
                      title={T.hintScore}
                      className="text-right"
                      width="w-24"
                    />
                    <SortTh
                      label={T.listColSignals}
                      sortKey="signals"
                      sort={presetSort}
                      onSort={key => setPresetSort(cur => nextPresetSort(cur, key))}
                      title={T.hintSignals}
                      className="text-right"
                      width="w-24"
                    />
                    <SortTh
                      label={T.listColSavedAt}
                      sortKey="saved"
                      sort={presetSort}
                      onSort={key => setPresetSort(cur => nextPresetSort(cur, key))}
                      width="w-36"
                    />
                    <th className="w-40 px-2 py-1.5 text-left font-normal">{T.listColActions}</th>
                  </tr>
                </thead>
                <tbody>
                  {listedPresets.map(preset => {
                    const job = jobs[preset.name]
                    // 'started' 是「刚排上」，'running' 是「正在算」，两个都要禁用按钮
                    const running =
                      job?.state === 'running' ||
                      job?.state === 'started' ||
                      Boolean(preset.in_progress)
                    return (
                    <tr
                      key={preset.name}
                      data-fork-preset-row={preset.name}
                      className="border-t border-border/40 hover:bg-accent/20"
                    >
                      <td
                        className="max-w-[140px] truncate whitespace-nowrap px-2 py-1.5 text-foreground"
                        title={rulePreviewText(preset.request, preset.name)}
                        data-fork-preset-name={preset.name}
                      >
                        {preset.name}
                      </td>
                      <td
                        className={`whitespace-nowrap px-2 py-1.5 ${sourceClass(preset)}`}
                        data-fork-preset-source={preset.source || 'manual'}
                        data-fork-preset-edited={preset.edited_at ? '1' : '0'}
                        title={T.hintSource(
                          sourceBase(preset),
                          preset.edited_at ? savedAtText(preset.edited_at) : null,
                        )}
                      >
                        {sourceLabel(preset)}
                      </td>
                      {/* 判定列：合格 / 待观察 / 不合格。没评过分显示「—」，不冒充任何一档。 */}
                      <td
                        className="whitespace-nowrap px-2 py-1.5"
                        data-fork-preset-verdict={verdictOf(preset)?.keep ?? 'none'}
                        title={verdictOf(preset)?.hint ?? T.hintVerdictCol}
                      >
                        {verdictOf(preset) ? (
                          <span className={`text-[11px] ${verdictOf(preset)!.className}`}>
                            {verdictOf(preset)!.label}
                          </span>
                        ) : (
                          <span className="text-muted-foreground">{SCREEN_PRESET_TEXTS_ZH.scoreNone}</span>
                        )}
                      </td>
                      <td className="px-2 py-1.5 text-right text-muted-foreground" data-fork-preset-prob>
                        {probText(preset.prob)}
                      </td>
                      <td className="px-2 py-1.5 text-right text-muted-foreground" data-fork-preset-win>
                        {pctText(preset.avg_win)}
                      </td>
                      <td className="px-2 py-1.5 text-right text-muted-foreground" data-fork-preset-loss>
                        {pctText(preset.avg_loss)}
                      </td>
                      <td className="px-2 py-1.5 text-right text-muted-foreground" data-fork-preset-expect>
                        {pctText(preset.expectancy)}
                      </td>
                      <td className="whitespace-nowrap px-2 py-1.5 text-right text-muted-foreground" data-fork-preset-score>
                        {/* 只放数字（用户 2026-12-10 第 1 条）：判定已经独立成一列，
                            这里再带一句「待观察」会被读成「197.3 待观察」是一个值。 */}
                        <span className={preset.keep ? 'text-foreground' : ''}>
                          {scoreText(preset.score)}
                        </span>
                      </td>
                      <td className="px-2 py-1.5 text-right text-muted-foreground" data-fork-preset-n>
                        {preset.signals ?? SCREEN_PRESET_TEXTS_ZH.scoreNone}
                      </td>
                      <td className="px-2 py-1.5 text-muted-foreground" data-fork-preset-savedat>
                        {savedAtText(preset.saved_at)}
                      </td>
                      <td className="whitespace-nowrap px-2 py-1.5 text-left">
                        <button
                          type="button"
                          className="px-1 text-[11px] text-primary hover:underline disabled:opacity-40 disabled:no-underline"
                          data-fork-preset-run={preset.name}
                          disabled={runningPreset !== null}
                          title={T.listRunHint}
                          onClick={() => void handleRunPreset(preset)}
                        >
                          {runningPreset === preset.name ? T.listRunRunning : T.listRun}
                        </button>
                        <button
                          type="button"
                          className="px-1 text-[11px] text-primary hover:underline disabled:opacity-40 disabled:no-underline"
                          data-fork-preset-score-button={preset.name}
                          disabled={running}
                          title={running ? T.scoreRunning : T.hintScoreButton}
                          onClick={() => void handleScore(preset.name)}
                        >
                          {running ? T.scoring : T.scoreButton}
                        </button>
                        <button
                          type="button"
                          className="px-1 text-[11px] text-primary hover:underline"
                          data-fork-preset-edit={preset.name}
                          onClick={() => applyPreset(preset.name, 'edit')}
                        >
                          {T.listEdit}
                        </button>
                        <button
                          type="button"
                          className="px-1 text-[11px] text-primary hover:underline"
                          data-fork-preset-copy={preset.name}
                          onClick={() => applyPreset(preset.name, 'copy')}
                        >
                          {T.listCopy}
                        </button>
                        <button
                          type="button"
                          className="px-1 text-[11px] text-destructive hover:underline disabled:opacity-40"
                          data-fork-preset-delete={preset.name}
                          disabled={!onDeletePreset}
                          onClick={() => handleDeletePreset(preset.name)}
                        >
                          {T.listDelete}
                        </button>
                      </td>
                    </tr>
                    )
                  })}
                </tbody>
              </table>
              {presets.length === 0 ? (
                <div className="px-2 py-6 text-center text-[11px] text-muted-foreground">
                  {T.listEmpty}
                </div>
              ) : null}
            </div>
          </TabsContent>

          {/* 条件搜索：从 /explore 搬进来的（用户 2026-12-02 第 2 条），排在最后。
              历史条件不在弹窗里看，按钮在新窗口打开 /explore。 */}
          <TabsContent
            value="search"
            className="mt-2 min-h-0 flex-1 overflow-y-auto scrollbar pr-1 data-[state=inactive]:hidden"
          >
            <ExploreSearchPanel
              onOpenHistory={() => window.open(explorePath(), '_blank', 'noopener,noreferrer')}
            />
          </TabsContent>
        </Tabs>

        {tab === 'build' && shownIssues.length > 0 ? (
          <div className="rounded-md border border-destructive/50 bg-destructive/10 px-2 py-1.5 text-[11px] text-destructive" data-fork-screen-issues>
            {T.issueSummary(shownIssues.length)}
            {shownIssues.map(issue => (issue.nodeId ? `（${issue.nodeId}）` : '') + issue.message).join('；')}
          </div>
        ) : null}

        {tab === 'build' && error ? (
          <div className="rounded-md border border-destructive/50 bg-destructive/10 px-2 py-1.5 text-[11px] text-destructive" data-fork-screen-error>
            {error}
          </div>
        ) : null}

        {/* 最后一行按钮与上面的预览/报错之间留出间距并加分隔线。
            合并后三个动作同屏：删除（没保存过就禁用）/ 保存 / 开始选股。 */}
        {tab === 'build' ? (
          <div className="mt-4 flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-3">
            <div className="text-[10px] text-muted-foreground" data-fork-screen-meta>
              {asof
                ? T.footerMeta(asof, bars, conditions, depth)
                : T.footerMetaNoAsOf(bars, conditions, depth)}
            </div>
            <div className="flex items-center gap-1.5">
              <Button
                type="button"
                variant="destructive"
                size="sm"
                className="h-7 px-2 text-[12px] disabled:opacity-40"
                disabled={!editingName || submitting || !onDeletePreset}
                title={editingName ? undefined : SCREEN_PRESET_TEXTS_ZH.deleteDisabled}
                onClick={() => {
                  if (editingName && onDeletePreset) handleDeletePreset(editingName)
                }}
                data-fork-screen-delete-preset
              >
                <Trash2 className="h-3.5 w-3.5" />
                {SCREEN_PRESET_TEXTS_ZH.delete}
              </Button>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                className="h-7 px-2 text-[12px]"
                disabled={submitting || !onSavePreset}
                onClick={() => void handleSave()}
                data-fork-screen-save-preset
              >
                <Save className="h-3.5 w-3.5" />
                {SCREEN_PRESET_TEXTS_ZH.dialogSave}
              </Button>
              <Button
                type="button"
                size="sm"
                className="h-7 px-2 text-[12px]"
                disabled={submitting || (submitted && shownIssues.length > 0)}
                onClick={() => void handleSubmit()}
                data-fork-screen-submit
              >
                {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Filter className="h-3.5 w-3.5" />}
                {submitting ? T.submitting : T.submit}
              </Button>
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  )
}
