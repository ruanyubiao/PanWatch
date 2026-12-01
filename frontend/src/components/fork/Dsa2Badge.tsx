/**
 * 分析页「指标」列里那颗「观望 42」徽章 —— 深度分析2 的结论，挂在所有徽章后面。
 *
 * 用户口径（2026-11-28，带截图）
 * ------------------------------
 *   - 只要这只票**有深度分析2 的结果**，就在指标列所有按钮后面再加一颗；
 *   - 文案是 **操作建议 + 空格 + 分数**（例：``观望 42``）；
 *   - 背景「和 AI 按钮同理」，也要带 AI 角标；
 *   - 点击效果与「深度分析2」按钮完全一样（新窗口打开 ``/dsa2/代码``）；
 *   - 悬停提示「参 AI 分析按钮」：先一行来源（``深度分析2 · 11-25 16:39``），
 *     再接一句原提示。
 *
 * 为什么单独一个文件、而不复用 ``AiSuggestionBadge``：那颗徽章的颜色、文案、
 * 过期态全由「AI 建议」的数据结构决定（``action`` / ``action_label`` / ``is_expired``），
 * 深度分析2 的报告是另一套字段（``operation_advice`` / ``sentiment_score``）。
 * 硬塞进去要么改上游组件、要么在调用处伪造一份建议 —— 前者动上游、后者会写错语义。
 * 这里只借用它的两样东西：``BadgeChip``（形状 + AI 角标）和
 * ``resolveSuggestionColorClass``（观望 → 灰蓝、回避 → 红 …，与 AI 按钮同一张色表），
 * 所以两边颜色**逐字相同**，不是「看起来差不多」。
 */
import { BadgeChip } from '@panwatch/biz-ui/components/badge-chip'
import { resolveSuggestionColorClass } from '@panwatch/biz-ui/components/suggestion-action'
import { cn } from '@panwatch/base-ui'
import { dsaBadgeLabel } from '@/lib/dsa-api'

export interface Dsa2BadgeProps {
  /** 报告里的操作建议（观望 / 持有 / 减仓 …） */
  advice: string
  /** 报告里的分数（``sentiment_score``，0-100 整数；缺失时只写建议） */
  score?: number | null
  /** 悬停提示：来源那行在前、原提示在后（与 AI 徽章同一写法） */
  title?: string
  /**
   * 已过期（报告不是今天跑的）。UI 变换规则与 AI 徽章**逐字相同**：
   * ``className`` 上叠一个 ``opacity-50``（见上游 ``ai-suggestion-badge.tsx``），
   * 不做划线、不换颜色 —— 两颗粒子的「过期」必须长得一样，否则一列里两种淡法。
   */
  expired?: boolean
  onClick?: () => void
}

export function Dsa2Badge({ advice, score, title, expired = false, onClick }: Dsa2BadgeProps) {
  const label = dsaBadgeLabel({ advice, score })
  if (!label) return null
  return (
    <span className="inline-flex" data-fork-dsa2-badge={advice}>
      <BadgeChip
        label={label}
        aiTag
        size="md"
        title={title}
        onClick={onClick}
        className={cn(resolveSuggestionColorClass(undefined, advice), expired && 'opacity-50')}
      />
    </span>
  )
}
