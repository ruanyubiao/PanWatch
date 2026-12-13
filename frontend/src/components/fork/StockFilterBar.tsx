import { BOARD_OPTIONS, type BoardKey } from '@/lib/board-classify'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@panwatch/base-ui/components/ui/select'
import { MultiSelectFilter } from '@/components/fork/MultiSelectFilter'
import {
  CAP_FILTER_OPTIONS_ZH,
  CHANGE_FILTER_OPTIONS_ZH,
  EMPTY_MARKET_FILTERS,
  TRADE_STATUS_FILTER_OPTIONS_ZH,
  TURNOVER_FILTER_OPTIONS_ZH,
  hasAnyFilterActive,
  type CapFilter,
  type ChangeFilter,
  type MarketTableFilters,
  type TradeStatusFilter,
  type TurnoverFilter,
} from '@/lib/market-filters'

/**
 * fork：分析页的筛选行（六组）。
 *
 *   组1 市场   全部 | 上证 | 深证 | 创业 | 科创 | ST    单选下拉（带计数）
 *   组2 指标   全部指标 | 买入 | 回避 | 观望            多选下拉（技术面结论）
 *   组3 涨跌   全部涨跌 | 上涨 | 下跌                    单选下拉
 *   组4 市值   全部市值 | 50亿 | 100亿 | … | 其他        多选下拉
 *   组5 换手率 全部换手率 | 2% | 5% | 10% | 20% | 其他   多选下拉（排在市值后面）
 *   组6 状态   全部状态 | 正常 | 停牌 | ST | *ST | …     多选下拉（交易日状态）
 *
 * 组7「关注」**不在这一行**了（用户 2026-12-02 第 4 条）：它改的是列表范围（自选 /
 * 全市场），已经搬到工具条第一行、条件选股左边，见 components/fork/FollowedSwitch.tsx。
 * 「清空筛选」也不再复位它 —— 两件事互不影响。
 *
 * 宽度（2026-12-02 第 5 条，六组各减 10px；2026-12-03 第 7 条换手率再减 10px）：
 * 市场 128 / 指标 94 / 涨跌 94 / 市值 94 / 换手率 100 / 状态 94。换手率与涨跌两组
 * 内边距收到 px-2 —— 「全部换手率」是 5 个字、「全部涨跌」4 个字，默认 px-3 装不下。
 *
 * 2026-10-20 第四批反馈的改动：
 *   - 第 4 条：组2 从「状态」改名「指标」（表格里那一列的标题同步改成「指标」），
 *     腾出「状态」这个词给第 5 条新增的**交易日状态**（停牌 / 正常 / …）；
 *   - 第 6 条：新增组5「全部状态」，位置按用户要求放在「全部市值」后面；
 *   - 第 3 条：组1 触发器的宽度减 70px（208 → 138）—— 用户觉得市场那个下拉太宽。
 *     面板宽度跟着触发器走（Radix 的 SelectContent 取 min-w = 触发器宽度），
 *     选项文案不会因此被截断。
 *
 * 上一批（第五轮）留下的两点仍然有效：组1 的文案是「全部市场 (5574)」（触发器与
 * 选项同文案）；「清空筛选」紧跟在下拉后面，连**市场**一起复位。
 *
 * 组件是**受控**的：状态由页面持有，筛选结果与分页都在 StockMarketTable 里算
 * （数据是全市场一次取回的，所以这里不需要发任何请求）。
 *
 * 行尾的「代码版本 / 提交时间 / 数据同步时间」原先是这里的 ``trailing`` 槽位，
 * 2026-10-20 第 1 条要求把它挪到工具条**第一行靠右**（见 TablePagination 的
 * ``meta``），所以这里不再提供 trailing。
 */

const FILTER_BAR_TEXTS_ZH = {
  /** 组1 的「不限市场」文案。第五轮从「全部」改成「全部市场」（更明确这是市场维度）。 */
  all: '全部市场',
  marketAll: '全部市场',
  indicatorAll: '全部指标',
  changeAll: '全部涨跌',
  capAll: '全部市值',
  turnoverAll: '全部换手率',
  tradeStatusAll: '全部状态',
  clear: '清空筛选',
  /**
   * 「清空筛选」的悬停说明。
   *
   * 2026-12-02 第 4 条之后它**不再**复位「关注」开关 —— 那个开关已搬到工具条上，
   * 管的是列表范围（自选 / 全市场），不是这里的细分筛选。
   */
  clearHint: '市场、指标、涨跌、市值、换手率、状态一起复位（不影响「关注」）',
  indicatorHint: (label: string) => `技术面：${label}`,
}

export interface StockFilterBarProps {
  board: BoardKey
  onBoardChange: (board: BoardKey) => void
  /** 各板块计数（由 StockMarketTable 从全量数据里数出来回传） */
  counts: Partial<Record<BoardKey, number>>
  filters: MarketTableFilters
  onFiltersChange: (filters: MarketTableFilters) => void
  /** 组2 的候选动作文案（页面从 bizUi 的 kline.actions.* 取，与徽章同一套叫法） */
  indicatorOptions: { key: string; label: string }[]
  className?: string
}

/** 组1 下拉里每一行的文案：「全部市场 (5574)」「上证 (1632)」（计数与 pill 时代的写法一致）。 */
function marketOptionLabel(label: string, count: number | undefined): string {
  return `${label} (${count ?? (label === FILTER_BAR_TEXTS_ZH.all ? '—' : 0)})`
}

/**
 * 组1 触发器的宽度。第五轮按 104px **翻倍**到 208；2026-10-20 第 3 条要求再减 70px →
 * 138。其余几组仍是 104。
 */
const MARKET_TRIGGER_WIDTH = 'w-[128px]'

/**
 * 「关注」开关进入页面时的默认值（用户 2026-12-01：默认选中 = 先看自选）。
 *
 * 开关本体 2026-12-02 已搬到工具条（``components/fork/FollowedSwitch.tsx``），默认值
 * 也跟着搬过去，定义只有那一处。这里保留转出，是为了让「从筛选栏取这个常量」的旧
 * 引用（含测试）不用一起改路径 —— 不是第二份定义。
 */
export { FOLLOWED_ON_BY_DEFAULT } from '@/components/fork/FollowedSwitch'

export function StockFilterBar({
  board,
  onBoardChange,
  counts,
  filters,
  onFiltersChange,
  indicatorOptions,
  className,
}: StockFilterBarProps) {
  /** 「清空筛选」= 市场 + 其余五组回到「不限」（用户要求连市场一起复位）。
      不含「关注」：那个开关 2026-12-02 已搬到工具条，和这里互不影响。 */
  const clearAll = () => {
    onBoardChange('all')
    onFiltersChange(EMPTY_MARKET_FILTERS)
  }

  return (
    <div className={`flex flex-wrap items-center gap-2 ${className || ''}`}>
      {/* 组1 市场：单选下拉（选项 = 全部 / 上证 / 深证 / 创业 / 科创 / ST，各带计数） */}
      <Select value={board} onValueChange={value => onBoardChange(value as BoardKey)}>
        <SelectTrigger
          aria-label={FILTER_BAR_TEXTS_ZH.marketAll}
          className={`h-8 ${MARKET_TRIGGER_WIDTH} px-2 text-[12px]`}
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="all" className="text-[12px]">
            {marketOptionLabel(FILTER_BAR_TEXTS_ZH.all, counts.all)}
          </SelectItem>
          {BOARD_OPTIONS.map(option => (
            <SelectItem key={option.key} value={option.key} className="text-[12px]">
              {marketOptionLabel(option.label, counts[option.key])}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>

      {/* 组2 指标：多选下拉（买入 / 回避 / 观望） */}
      <MultiSelectFilter
        label={FILTER_BAR_TEXTS_ZH.indicatorAll}
        allLabel={FILTER_BAR_TEXTS_ZH.indicatorAll}
        options={indicatorOptions.map(option => ({
          key: option.key,
          label: option.label,
          hint: FILTER_BAR_TEXTS_ZH.indicatorHint(option.label),
        }))}
        value={filters.indicator}
        onChange={next => onFiltersChange({ ...filters, indicator: next })}
        className="w-[94px]"
      />

      {/* 组3 涨跌：单选下拉。
          px-2（不是上游默认的 px-4）：4 个汉字 + 箭头在 94px 里，px-4 会挤成「全部…」
          —— 用户 2026-12-02 第 5 条把宽度减了 10px，这里同步把内边距收窄补回来。 */}
      <Select value={filters.change} onValueChange={value => onFiltersChange({ ...filters, change: value as ChangeFilter })}>
        <SelectTrigger aria-label={FILTER_BAR_TEXTS_ZH.changeAll} className="h-8 w-[94px] px-2 text-[12px]">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {CHANGE_FILTER_OPTIONS_ZH.map(option => (
            <SelectItem key={option.key} value={option.key} className="text-[12px]">
              {option.key === 'all' ? FILTER_BAR_TEXTS_ZH.changeAll : option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>

      {/* 组4 市值：多选下拉 */}
      <MultiSelectFilter
        label={FILTER_BAR_TEXTS_ZH.capAll}
        allLabel={FILTER_BAR_TEXTS_ZH.capAll}
        options={CAP_FILTER_OPTIONS_ZH.map(option => ({
          key: option.key,
          label: option.label,
          hint: option.hint,
        }))}
        value={filters.cap}
        onChange={next => onFiltersChange({ ...filters, cap: next as CapFilter[] })}
        className="w-[94px]"
        menuClassName="w-[288px]"
      />

      {/* 组5 换手率：多选下拉（排在「全部市值」后面，与市值同一种「标签 = 本档上界」的写法） */}
      <MultiSelectFilter
        label={FILTER_BAR_TEXTS_ZH.turnoverAll}
        allLabel={FILTER_BAR_TEXTS_ZH.turnoverAll}
        options={TURNOVER_FILTER_OPTIONS_ZH.map(option => ({
          key: option.key,
          label: option.label,
          hint: option.hint,
        }))}
        value={filters.turnover}
        onChange={next => onFiltersChange({ ...filters, turnover: next as TurnoverFilter[] })}
        // 「全部换手率」是 5 个字：100px（用户 2026-12-03 第 7 条再减 10px）里
        // 12px 字 + 箭头 + 内边距装不下，所以这一组的内边距收到 px-2 补回来。
        className="w-[100px] px-2"
        menuClassName="w-[248px]"
      />

      {/* 组6 状态：多选下拉（用户要求放在「全部市值」后面）—— 交易日状态，不是技术面结论 */}
      <MultiSelectFilter
        label={FILTER_BAR_TEXTS_ZH.tradeStatusAll}
        allLabel={FILTER_BAR_TEXTS_ZH.tradeStatusAll}
        options={TRADE_STATUS_FILTER_OPTIONS_ZH.map(option => ({
          key: option.key,
          label: option.label,
          hint: option.hint,
        }))}
        value={filters.tradeStatus}
        onChange={next => onFiltersChange({ ...filters, tradeStatus: next as TradeStatusFilter[] })}
        className="w-[94px]"
        menuClassName="w-[236px]"
      />

      {/* 组7「关注」已搬走（用户 2026-12-02 第 4 条）：它现在在工具条第一行、
          「条件选股」左边，见 components/fork/FollowedSwitch.tsx。
          放在这里的问题是「清空筛选」会连它一起复位 —— 清掉市场/指标筛选等于顺手把
          「只看自选」也关掉，两件事本来无关。 */}

      {/* 清空筛选（含市场）——紧跟在下拉菜单后面，只在真有筛选生效时出现。
          注意它**不再**看「关注」开关：那个开关改了列表范围，不归这一行管。 */}
      {hasAnyFilterActive(board, filters) ? (
        <button
          type="button"
          onClick={clearAll}
          title={FILTER_BAR_TEXTS_ZH.clearHint}
          className="text-[12px] text-muted-foreground underline-offset-2 transition-colors hover:text-primary hover:underline"
        >
          {FILTER_BAR_TEXTS_ZH.clear}
        </button>
      ) : null}
    </div>
  )
}

export default StockFilterBar
