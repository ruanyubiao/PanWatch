/**
 * 分析页工具条与筛选行（用户 2026-12-03 第 5、6、7 条）。
 *
 * - 第 5 条：「刷新」搬到第一行、关注前面（第二行不再有它）；
 * - 第 6 条：第二行行首顶格 —— 原来搜索框前面那颗按钮和 50px 间隙都要撤掉；
 * - 第 7 条：「全部换手率」下拉再减 10px（110 → 100），内边距收到 px-2 防截断。
 */
import { render } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { StockFilterBar } from '../StockFilterBar'
import { EMPTY_MARKET_FILTERS } from '@/lib/market-filters'
import analysisSource from '@/pages/ForkAnalysis.tsx?raw'

describe('第 5 条：刷新搬到关注前', () => {
  it('「刷新」在「关注」之前，而且只剩这一颗', () => {
    const refresh = analysisSource.indexOf('data-tour="refresh-quotes"')
    const followed = analysisSource.indexOf('<FollowedSwitch')
    const screen = analysisSource.indexOf('data-tour="screen-stocks"')
    expect(refresh).toBeGreaterThan(-1)
    expect(followed).toBeGreaterThan(-1)
    expect(refresh).toBeLessThan(followed)
    expect(followed).toBeLessThan(screen) // 关注仍在条件选股前面（上一轮的要求没被破坏）
    // 第二行那颗副本必须已经删掉：全文件只允许出现一次
    expect(analysisSource.split('data-tour="refresh-quotes"').length - 1).toBe(1)
  })
})

describe('第 6 条：第二行行首顶格', () => {
  it('第二行左端只剩搜索框，没有按钮和 50px 间隙', () => {
    const start = analysisSource.indexOf('const tableToolbarLeading')
    expect(start).toBeGreaterThan(-1)
    const block = analysisSource.slice(start, start + 600)
    expect(block).not.toContain('RefreshCw')
    expect(block).not.toContain('TOOLBAR_GAP_PX')
    expect(block).toContain('StockSearchBox')
  })

  it('分析页已经不再 import TOOLBAR_GAP_PX（没有别处再用它）', () => {
    expect(analysisSource).not.toContain("import { TOOLBAR_GAP_PX }")
  })
})

describe('第 7 条：全部换手率再减 10px', () => {
  it('宽度 100px，内边距 px-2（否则「全部换手率」被截断）', () => {
    render(
      <StockFilterBar
        board="sh"
        onBoardChange={vi.fn()}
        counts={{}}
        filters={EMPTY_MARKET_FILTERS}
        onFiltersChange={vi.fn()}
        indicatorOptions={[]}
      />,
    )
    const turnover = document.querySelector('[aria-label="全部换手率"]') as HTMLElement
    expect(turnover).toBeTruthy()
    expect(turnover.className).toContain('w-[100px]')
    expect(turnover.className).toContain('px-2')
    expect(turnover.className).not.toContain('w-[110px]')
    // 其余五组宽度不变
    expect((document.querySelector('[aria-label="全部市场"]') as HTMLElement).className).toContain('w-[128px]')
    expect((document.querySelector('[aria-label="全部指标"]') as HTMLElement).className).toContain('w-[94px]')
    expect((document.querySelector('[aria-label="全部状态"]') as HTMLElement).className).toContain('w-[94px]')
  })
})
