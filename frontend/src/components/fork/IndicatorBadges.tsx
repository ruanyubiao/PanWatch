/**
 * 分析页「指标」列里的两颗徽章：**技术面结论在前，AI 建议在后**。
 *
 * 为什么要换顺序（用户口径，带截图）：
 *   技术面徽章的文案只有三种（买入 / 回避 / 观望），**永远两个字**，宽度固定；
 *   AI 建议的文案长短不一（持有 / 减仓 / 待复核 …）。原来 AI 在前，第一颗宽度
 *   一变，右边那颗的起始位置就跟着跳，一列行与行之间参差不齐；把固定宽度的那颗
 *   放到前面，左边对齐、右边自然错落，整列才整齐。
 *
 * 为什么不直接改 ``SuggestionBadge``：那是上游 ``@panwatch/biz-ui`` 的组件，
 * 自选页 / 持仓页 / 弹窗都在用。fork 的规矩是**不动上游内部逻辑**，所以这里用
 * 组合的方式重排：技术面徽章由本文件自己画，AI 徽章让 ``SuggestionBadge``
 * 只画自己那颗（``showTechnicalCompanion={false}``），顺序就由外层决定。
 *
 * 技术面徽章的点击行为保持不变：打开 K 线摘要弹窗（由调用方传入 ``onOpenKline``，
 * 分析页用的是自己那份 ``openMarketKline``，与本页 K 线图标同一个弹窗）。
 */
import { useTranslation } from 'react-i18next'
import {
  type KlineSummary,
  type SuggestionInfo,
} from '@panwatch/biz-ui/components/suggestion-badge'
import { ForkSuggestionBadge } from '@/components/fork/ForkSuggestionBadge'
import { Dsa2Badge } from '@/components/fork/Dsa2Badge'
import {
  TechnicalBadge,
  technicalToneFromSuggestionAction,
} from '@panwatch/biz-ui/components/technical-badge'
import { buildKlineSuggestion } from '@/lib/kline-scorer'

/** fork：深度分析2 徽章的原提示（悬停提示第二行；第一行是来源，与 AI 徽章同一写法）。 */
const DSA2_BADGE_TEXTS_ZH = {
  title: '点击查看深度分析2 的报告',
}

export interface IndicatorBadgesProps {
  suggestion: SuggestionInfo | null
  kline: KlineSummary | null
  stockName?: string
  stockSymbol?: string
  market?: string
  hasPosition?: boolean
  /** ``bizUi`` 命名空间下的 ``kline.*`` 取词函数（与表格筛选用的是同一个）。 */
  klineTr: (key: string, options?: Record<string, unknown>) => string
  /** 点技术面徽章：打开 K 线摘要弹窗。不传则不可点（与上游一致）。 */
  onOpenKline?: () => void
  /**
   * 原「来源」列那行文字（用户口径：不并排显示，只进悬停提示）。
   *
   * ``technicalHint`` → 技术面徽章（回避 / 买入 / 观望那颗）的 title。**只要有技术面
   *                    徽章就一定有**（2026-11-25 用户指出：有 AI 建议时它被漏掉了）——
   *                    那行字说的是「技术面数据是哪天的」，与有没有 AI 建议无关。
   * ``aiHint``        → AI 建议徽章的 title，只有存在 AI 建议时才有值。
   *
   * 两者都是「来源那行在前、原提示在后」。
   */
  technicalHint?: string | null
  aiHint?: string | null
  /**
   * 深度分析2 的结论（2026-11-28 用户口径）：有就画第三颗「观望 42」，
   * 位置在**所有徽章后面**，颜色与 AI 按钮同一张色表、同样带 AI 角标，
   * 点击与「深度分析2」按钮完全一样（新窗口打开 ``/dsa2/代码``）。
   * 没有做过深度分析2 的票传 null，就只画前两颗。
   */
  dsa2?: { advice: string; score?: number | null; expired?: boolean } | null
  /** 深度分析2 徽章的悬停提示（来源那行在前、原提示在后）。 */
  dsa2Hint?: string | null
  /** 点深度分析2 徽章 —— 与操作列那颗按钮同一个动作。 */
  onOpenDsa2?: () => void
}

export function IndicatorBadges({
  suggestion,
  kline,
  stockName,
  stockSymbol,
  market = 'CN',
  hasPosition = false,
  klineTr,
  onOpenKline,
  technicalHint,
  aiHint,
  dsa2,
  dsa2Hint,
  onOpenDsa2,
}: IndicatorBadgesProps) {
  const { t } = useTranslation('bizUi')
  const tr = (key: string) =>
    (t as unknown as (key: string) => string)(`suggestionBadge.${key}`)
  /** fork：来源那行接在原提示前面（换行分隔）；没有提示时就是原提示。 */
  const withHint = (base: string, hint?: string | null) =>
    hint ? `${hint}\n${base}` : base

  /**
   * 深度分析2 那颗徽章（有数据才画）。
   *
   * 外面那层 ``pl-2.5`` 与 AI 徽章同理：AI 角标是绝对定位 + 左移半颗（约 11px），
   * ``gap-1`` 只有 4px，不留白就会压到前一颗徽章的字上（用户 2026-11-25 报过的 UI 问题）。
   */
  const dsa2Node = dsa2 ? (
    <span className="inline-flex pl-2.5" data-fork-dsa2-badge-gap="">
      <Dsa2Badge
        advice={dsa2.advice}
        score={dsa2.score}
        expired={!!dsa2.expired}
        title={withHint(DSA2_BADGE_TEXTS_ZH.title, dsa2Hint)}
        onClick={
          onOpenDsa2
            ? () => {
                onOpenDsa2()
              }
            : undefined
        }
      />
    </span>
  ) : null

  // 上游的判定：技术面兜底建议本身就是「技术面徽章」，不会再配一颗技术面徽章。
  // 那种情况（以及完全没有 AI 建议、只有技术面数据）只需要一颗，不存在排序问题。
  const isTechnical =
    suggestion?.agent_name === 'technical_fallback' || suggestion?.agent_label === '技术指标'
  if (!suggestion || isTechnical) {
    // 只有一颗徽章的情况：仍然要给深度分析2 那颗留位置（有数据才画），
    // 顺序同样是「已有徽章在前、深度分析2 在后」。
    if (!dsa2Node) {
      return (
        <ForkSuggestionBadge
          suggestion={suggestion}
          stockName={stockName}
          stockSymbol={stockSymbol}
          kline={kline}
          market={market}
          hasPosition={hasPosition}
          hideSourceLine
          hideTechnicalPrefix
          titleHint={technicalHint ?? aiHint ?? undefined}
        />
      )
    }
    return (
      <div className="inline-flex items-center gap-1" data-fork-indicator-single="dsa2">
        <ForkSuggestionBadge
          suggestion={suggestion}
          stockName={stockName}
          stockSymbol={stockSymbol}
          kline={kline}
          market={market}
          hasPosition={hasPosition}
          hideSourceLine
          hideTechnicalPrefix
          titleHint={technicalHint ?? aiHint ?? undefined}
        />
        {dsa2Node}
      </div>
    )
  }

  const tech = kline ? buildKlineSuggestion(kline as never, hasPosition, klineTr) : null
  const technicalLabel = tech ? klineTr(`actions.${tech.action}`) : tr('technicalPending')

  return (
    <div className="inline-flex flex-col items-start gap-0.5" data-fork-indicator-order="technical-first">
      <div className="inline-flex items-center gap-1">
        <TechnicalBadge
          label={technicalLabel}
          tone={tech ? technicalToneFromSuggestionAction(tech.action, tech.action_label) : 'neutral'}
          size="md"
          title={withHint(tr('technicalTitle'), technicalHint)}
          onClick={
            onOpenKline
              ? event => {
                  event.stopPropagation()
                  onOpenKline()
                }
              : undefined
          }
        />
        {/* AI 角标是绝对定位 + ``-translate-x-1/2``，会往左溢出半颗（约 12px），
            gap-1 只留 4px，角标就压到前一颗技术面徽章的字上了。这里给 AI 徽章
            外面套一层留白（0.625rem），让那半颗角标落在空隙里 —— 上游 BadgeChip
            一行没动（用户 2026-11-25 报 UI 问题）。 */}
        <span className="inline-flex pl-2.5" data-fork-ai-badge-gap="">
          <ForkSuggestionBadge
            suggestion={suggestion}
            stockName={stockName}
            stockSymbol={stockSymbol}
            kline={kline}
            market={market}
            hasPosition={hasPosition}
            showTechnicalCompanion={false}
            hideSourceLine
            hideTechnicalPrefix
            titleHint={aiHint ?? undefined}
          />
        </span>
        {dsa2Node}
      </div>
    </div>
  )
}
