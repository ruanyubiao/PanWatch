/**
 * 条件列表的「来源」列（用户 2026-12-05）。
 *
 * 用户问的是：保存时记一个来源，手动保存 / 自动搜索 / 自动搜索后又手动修改，
 * 这三种分别是什么。答案是**两个事实合成三种显示**：
 *
 * - 出身（``source``）只记从哪来，人工修改不改写它；
 * - 「人工改过」另记 ``edited_at``。
 *
 * 所以「搜索出来的、我又改过」显示成「搜索·改」，而不是「手动」——抹掉出身就
 * 再也看不出这条是不是搜索器刷出来的。这组用例钉住这个映射和三处口径。
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { ScreenStocksDialog } from '../ScreenStocksDialog'

vi.mock('@/lib/screen-presets', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-presets')>('@/lib/screen-presets')
  return {
    ...actual,
    scorePreset: vi.fn(),
    listScoreJobs: vi.fn(async () => ({})),
  }
})

const toast = vi.fn()

vi.mock('@panwatch/base-ui/components/ui/toast', () => ({
  useToast: () => ({ toast }),
}))

vi.mock('@panwatch/base-ui/components/ui/confirm-dialog', () => ({
  useConfirm: () => async () => true,
}))

const REQUEST = {
  trading_days: 30,
  markets: ['sh', 'sz'],
  include_st: false,
  rule: {
    type: 'group' as const,
    id: 'g',
    operator: 'AND' as const,
    children: [
      { type: 'condition' as const, id: 'c1', name: 'consecutive_bullish', params: { start: 1, days: 4 } },
    ],
  },
}

function preset(over: Record<string, unknown> = {}) {
  return {
    name: 'p11040240',
    saved_at: '2026-12-05T10:00:00',
    request: REQUEST,
    score: 285.3,
    prob: 88.5,
    avg_win: 33.31,
    avg_loss: 8.38,
    expectancy: 28.53,
    signals: 636,
    keep: true,
    source: 'manual',
    edited_at: null,
    ...over,
  } as never
}

function renderDialog(presets: unknown[]) {
  return render(
    <ScreenStocksDialog
      open
      onOpenChange={() => {}}
      asof="2026-12-04"
      presets={presets as never}
      onResult={() => {}}
      onRefreshPresets={() => {}}
    />,
  )
}

async function openList() {
  await userEvent.setup().click(screen.getByRole('tab', { name: /条件列表/ }))
  await screen.findByText('平均盈利 W')
}

describe('条件来源列', () => {
  it('表头有「来源」，且排在名字之后、胜率之前', async () => {
    renderDialog([preset()])
    await openList()
    const headers = screen.getAllByRole('columnheader').map(node => node.textContent ?? '')
    const idx = (label: string) => headers.findIndex(text => text.includes(label))
    expect(idx('来源')).toBeGreaterThan(idx('名字'))
    expect(idx('来源')).toBeLessThan(idx('胜率'))
  })

  it('手动保存的条件显示「手动」，没有 ·改 后缀', async () => {
    renderDialog([preset({ source: 'manual', edited_at: null })])
    await openList()
    const cell = document.querySelector('[data-fork-preset-source]') as HTMLElement
    expect(cell.textContent).toBe('手动')
    expect(cell.getAttribute('data-fork-preset-edited')).toBe('0')
  })

  it('搜索产出的条件显示「搜索」', async () => {
    renderDialog([preset({ source: 'search', edited_at: null })])
    await openList()
    const cell = document.querySelector('[data-fork-preset-source]') as HTMLElement
    expect(cell.textContent).toBe('搜索')
  })

  it('搜索产出后又被人工改过 → 显示「搜索·改」（用户问的第三种）', async () => {
    renderDialog([preset({ source: 'search', edited_at: '2026-12-05T11:00:00' })])
    await openList()
    const cell = document.querySelector('[data-fork-preset-source]') as HTMLElement
    expect(cell.textContent).toBe('搜索·改')
    expect(cell.getAttribute('data-fork-preset-edited')).toBe('1')
    // 悬停要说清出身和改过时间，两者都不是「手动」
    // 悬停里的「出身」必须是纯出身（搜索），不能是显示用的「搜索·改」，
    // 否则那句话会读成「出身：搜索·改」，等于把两种事实糊在一起。
    const tip = cell.getAttribute('title') ?? ''
    expect(tip).toContain('出身：搜索；')
    expect(tip).toContain('人工修改')
  })

  it('历史曲线对照生成的条件显示「对照」', async () => {
    renderDialog([preset({ source: 'analog', edited_at: null })])
    await openList()
    expect((document.querySelector('[data-fork-preset-source]') as HTMLElement).textContent).toBe('对照')
  })

  it('没有 source 字段时按「手动」显示，不冒充搜索产出', async () => {
    renderDialog([preset({ source: undefined, edited_at: null })])
    await openList()
    expect((document.querySelector('[data-fork-preset-source]') as HTMLElement).textContent).toBe('手动')
  })
})
