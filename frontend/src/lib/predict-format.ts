/**
 * 「模型预测」页的展示格式器（列表页与详情弹窗共用）。
 *
 * 抽成独立模块是为了避免详情弹窗反过来 import 列表页组件（会形成循环依赖）。
 */

/** 20 日中位成交额 → 「1.7 亿」/「32 万」。 */
export function formatAmount(yuan?: number | null) {
  if (yuan == null || !Number.isFinite(yuan)) return '—'
  if (yuan >= 1e8) return `${(yuan / 1e8).toFixed(2)} 亿`
  if (yuan >= 1e4) return `${(yuan / 1e4).toFixed(0)} 万`
  return String(Math.round(yuan))
}
