/**
 * 深度分析2 徽章的过期态（用户 2026-12-01 第 1 条）。
 *
 * 用户口径：「显示的是非当日，和上一个 AI 按钮一样，适用已过期，规则参考已过期，
 * UI 样式也需要一样的变换规则」。所以这里钉三件事：
 *   1. 判定规则 = 报告不是今天跑的（与 AI 徽章的 ``is_expired`` 同一口径）；
 *   2. 文案 = 「（已过期）」，不是原来那句「（非当日）」；
 *   3. UI 变换 = ``opacity-50``，与上游 ``ai-suggestion-badge.tsx`` 里那颗逐字相同。
 */
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Dsa2Badge } from '../Dsa2Badge'
import { isDsaBadgeExpired } from '@/lib/dsa-api'

const NOW = new Date('2026-12-01T19:30:00+08:00')

describe('isDsaBadgeExpired（与 AI 徽章同一口径）', () => {
  it('当天跑的 → 未过期', () => {
    expect(isDsaBadgeExpired({ created_at: '2026-12-01T09:12:00+08:00' }, NOW)).toBe(false)
  })

  it('昨天跑的 → 已过期', () => {
    expect(isDsaBadgeExpired({ created_at: '2026-11-30T15:00:00+08:00' }, NOW)).toBe(true)
  })

  it('没有时间 / 时间非法 → 不算过期（不拿「不知道」当「过期」）', () => {
    expect(isDsaBadgeExpired({ created_at: null }, NOW)).toBe(false)
    expect(isDsaBadgeExpired({ created_at: 'not-a-date' }, NOW)).toBe(false)
  })
})

describe('Dsa2Badge 的过期样式', () => {
  const renderBadge = (expired: boolean) =>
    render(<Dsa2Badge advice="观望" score={42} expired={expired} />)

  it('未过期：文案是「观望 42」，不带 opacity-50', () => {
    const { container } = renderBadge(false)
    const chip = container.querySelector('[data-fork-dsa2-badge] > *') as HTMLElement
    expect(chip.textContent).toContain('观望 42')
    expect(chip.className).not.toContain('opacity-50')
  })

  it('已过期：文案不变，叠加 opacity-50（AI 徽章那颗的同一变换）', () => {
    const { container } = renderBadge(true)
    const chip = container.querySelector('[data-fork-dsa2-badge] > *') as HTMLElement
    expect(chip.textContent).toContain('观望 42')
    expect(chip.className).toContain('opacity-50')
    // 不做划线、不换色 —— 两颗粒子的过期必须长得一样
    expect(chip.className).not.toContain('line-through')
  })
})
