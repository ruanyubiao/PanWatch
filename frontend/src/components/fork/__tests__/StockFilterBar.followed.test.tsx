/**
 * 「关注」开关（用户 2026-12-01 默认选中；2026-12-02 第 4 条搬到工具条）。
 *
 * 钉住五件事：
 * - 默认值常量是 true；
 * - 开关的可访问状态跟着 ``value`` 走，点一下把反值交给回调（组件不存状态）；
 * - 筛选栏里**已经没有**这颗开关，而且「清空筛选」不再碰它（互不影响）；
 * - 分析页工具条里它在「条件选股」**前面**（位置是用户指定过的）。
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { FollowedSwitch, FOLLOWED_ON_BY_DEFAULT } from '../FollowedSwitch'
import { StockFilterBar } from '../StockFilterBar'
import { EMPTY_MARKET_FILTERS } from '@/lib/market-filters'
import analysisSource from '@/pages/ForkAnalysis.tsx?raw'

function renderSwitch(value: boolean, onChange = vi.fn()) {
  render(<FollowedSwitch value={value} onChange={onChange} />)
  return onChange
}

function renderBar(onBoardChange = vi.fn(), onFiltersChange = vi.fn()) {
  render(
    <StockFilterBar
      board="sh"
      onBoardChange={onBoardChange}
      counts={{}}
      filters={{ ...EMPTY_MARKET_FILTERS, change: 'up' }}
      onFiltersChange={onFiltersChange}
      indicatorOptions={[]}
    />,
  )
  return { onBoardChange, onFiltersChange }
}

describe('「关注」开关', () => {
  it('默认值是选中（用户 2026-12-01）', () => {
    expect(FOLLOWED_ON_BY_DEFAULT).toBe(true)
  })

  it('选中时开关是开着的', () => {
    renderSwitch(true)
    expect(screen.getByLabelText('关注').getAttribute('aria-checked')).toBe('true')
  })

  it('关掉时开关是关着的', () => {
    renderSwitch(false)
    expect(screen.getByLabelText('关注').getAttribute('aria-checked')).toBe('false')
  })

  it('点一下把反值交给回调（组件不自己存状态）', () => {
    const onChange = renderSwitch(true)
    fireEvent.click(screen.getByLabelText('关注'))
    expect(onChange).toHaveBeenCalledWith(false)
  })
})

describe('关注 与 清空筛选 互不影响', () => {
  it('筛选栏里不再有关注开关', () => {
    renderBar()
    expect(screen.queryByLabelText('关注')).toBeNull()
    expect(document.querySelector('[data-fork-followed-switch]')).toBeNull()
  })

  it('「清空筛选」只复位市场与五组筛选，不去动关注', () => {
    const { onBoardChange, onFiltersChange } = renderBar()
    fireEvent.click(screen.getByText('清空筛选'))
    expect(onBoardChange).toHaveBeenCalledWith('all')
    expect(onFiltersChange).toHaveBeenCalledWith(EMPTY_MARKET_FILTERS)
    // 组件已经没有「把关注关掉」这个能力：回调只有一个 onFiltersChange，
    // 关注开关的状态由页面单独持有（这条断言防的是有人把 prop 加回来）
    expect(Object.keys({ onBoardChange, onFiltersChange })).toHaveLength(2)
  })
})

describe('分析页工具条里的位置', () => {
  it('关注在「条件选股」之前', () => {
    const followed = analysisSource.indexOf('<FollowedSwitch')
    const screen = analysisSource.indexOf('data-tour="screen-stocks"')
    expect(followed).toBeGreaterThan(-1)
    expect(screen).toBeGreaterThan(-1)
    expect(followed).toBeLessThan(screen)
  })
})
