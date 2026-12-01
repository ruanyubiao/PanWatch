/**
 * 「关注」开关的默认值与交互（用户 2026-12-01：默认选中 = 进页面先看自选）。
 *
 * 钉住三件事：
 * - 默认值常量是 true，且页面确实用它初始化（页面只渲染这一个开关，
 *   所以「进页面就是开的」等价于「常量为 true 时 switch 是 checked」）；
 * - 开关的可访问状态跟着 ``followedOnly`` 走（true → aria-checked=true）；
 * - 点一下把值反过来交给回调，组件本身不存状态。
 *
 * 不渲染整页 ForkAnalysis（它要拉全市场 5000 行 + 十来个接口），
 * 所以这里只覆盖筛选栏这一段；页面里 ``useState(FOLLOWED_ON_BY_DEFAULT)``
 * 由 tsc 保证类型、由这条常量的语义保证取值。
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { FOLLOWED_ON_BY_DEFAULT, StockFilterBar } from '../StockFilterBar'
import { EMPTY_MARKET_FILTERS } from '@/lib/market-filters'

function renderBar(followedOnly: boolean, onChange = vi.fn()) {
  render(
    <StockFilterBar
      board="all"
      onBoardChange={vi.fn()}
      counts={{}}
      filters={EMPTY_MARKET_FILTERS}
      onFiltersChange={vi.fn()}
      followedOnly={followedOnly}
      onFollowedOnlyChange={onChange}
      indicatorOptions={[]}
    />,
  )
  return onChange
}

describe('分析页「关注」开关', () => {
  it('默认值是选中（用户 2026-12-01）', () => {
    expect(FOLLOWED_ON_BY_DEFAULT).toBe(true)
  })

  it('选中时开关是开着的', () => {
    renderBar(true)
    const toggle = screen.getByLabelText('关注')
    expect(toggle.getAttribute('aria-checked')).toBe('true')
  })

  it('关掉时开关是关着的', () => {
    renderBar(false)
    const toggle = screen.getByLabelText('关注')
    expect(toggle.getAttribute('aria-checked')).toBe('false')
  })

  it('点一下把反值交给回调（组件不自己存状态）', () => {
    const onChange = renderBar(true)
    fireEvent.click(screen.getByLabelText('关注'))
    expect(onChange).toHaveBeenCalledWith(false)
  })
})
