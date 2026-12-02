/**
 * 规则预览文本 —— 给「条件列表」和「历史条件」的名字列当 tooltip 用
 * （用户 2026-12-03：名字列移上去就是规则预览）。
 *
 * 为什么单独抽一个文件而不是两处各写一遍：
 * 两个表格拿到的数据形状不同（条件列表是完整的 `ScreenRequest`，历史条件是后端
 * 回传的 `rule` + 三个执行口径），但**拼出的话必须一模一样**——同一个条件从搜索
 * 历史存成正式条件之后，两边看到的中文描述不一致，人就会怀疑规则被改了。
 *
 * 为什么不写 `title={JSON.stringify(rule)}`：那不是给人看的。规则预览用的是
 * `formatScopedRule`，和弹窗里「规则预览」块同一个函数，连括号和 AND/OR 的写法
 * 都一致。
 */
import {
  formatScopedRule,
  SCREEN_MARKETS,
  type GroupNode,
  type ScreenMarket,
} from './screen-rule'

/** 各数据源能提供的字段，取交集。 */
export interface RulePreviewInput {
  /** 条件树；后端解析失败时是 null */
  rule?: GroupNode | null
  /** 统计窗口（交易日数）；缺省时按 formatScopedRule 的空值处理 */
  trading_days?: number | null
  /** 市场；缺省或非法时按「全部市场」显示 */
  markets?: string[] | null
  include_st?: boolean | null
}

/**
 * 把规则拼成一句话；数据不完整或拼不出来时返回 `fallback`（一般是条件名）。
 *
 * 这里必须 try/catch：条件树来自数据库，可能被更早版本的算子写成别的形状。
 * 一条历史记录拼不出来，只该让那一格退回名字，不该让整张表白屏。
 */
export function rulePreviewText(
  input: RulePreviewInput | null | undefined,
  fallback = '',
): string {
  const rule = input?.rule
  if (!rule || typeof rule !== 'object' || !Array.isArray(rule.children)) return fallback
  const markets = normalizeMarkets(input?.markets)
  const days = input?.trading_days
  try {
    return formatScopedRule(rule, typeof days === 'number' && days > 0 ? days : 0, {
      markets,
      include_st: Boolean(input?.include_st),
    })
  } catch {
    return fallback
  }
}

/** 只认已知的四个市场；空数组或不认识的值一律回退「全部」。 */
function normalizeMarkets(raw: string[] | null | undefined): ScreenMarket[] {
  if (!Array.isArray(raw)) return SCREEN_MARKETS
  const picked = raw.filter((item): item is ScreenMarket =>
    (SCREEN_MARKETS as string[]).includes(item),
  )
  return picked.length > 0 ? picked : SCREEN_MARKETS
}
