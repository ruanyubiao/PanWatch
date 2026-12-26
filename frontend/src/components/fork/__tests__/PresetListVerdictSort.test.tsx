/**
 * 条件列表：判定列独立 + 表头三态排序（用户 2026-12-10 第 1、2 条）。
 *
 * 钉住四件事：
 * - 「待观察」不再和分数挤在同一格，判定自成第七列、紧跟「来源」；
 * - 没评分的行判定列是「—」，不冒充任何一档；
 * - 表头三态：未排序 → 降序 → 升序 → 取消，取消后回到接口给的原始顺序；
 * - 空值（未评分）恒排最后 —— 升序时也不能跑到第一屏。
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ScreenStocksDialog } from '../ScreenStocksDialog'

vi.mock('@/lib/screen-presets', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-presets')>('@/lib/screen-presets')
  return {
    ...actual,
    scorePreset: vi.fn(),
    listScoreJobs: vi.fn(async () => ({})),
  }
})

// toast 必须是**同一个**函数：对话框的轮询 effect 依赖它，每次渲染新建一个
// 假函数会让 effect 无限重跑，vitest 直接挂死（这个坑踩过，见 ScreenDialogLayout）。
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
  market_cap: { min_yi: 0, max_yi: 0 },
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
    name: 'base',
    saved_at: '2026-12-01T10:00:00',
    request: REQUEST,
    score: 100,
    score_at: '2026-12-01T10:00:00',
    prob: 55,
    avg_win: 12,
    avg_loss: 8,
    expectancy: 2,
    signals: 500,
    keep: true,
    in_progress: false,
    source: 'search',
    edited_at: null,
    verdict: 'hold',
    tier: '小盘',
    rel_pp: 1.2,
    ...over,
  } as never
}

function renderDialog(presets: unknown[]) {
  return render(
    <ScreenStocksDialog
      open
      onOpenChange={() => {}}
      asof="2026-12-09"
      presets={presets as never}
      onResult={() => {}}
      onRefreshPresets={() => {}}
    />,
  )
}

async function openList() {
  const user = userEvent.setup()
  await user.click(screen.getByRole('tab', { name: /条件列表/ }))
  await screen.findByText('判定')
}

/** 当前表格里各行的名字，按 DOM 顺序。 */
function rowNames(): string[] {
  return Array.from(document.querySelectorAll('[data-fork-preset-row]')).map(
    node => node.getAttribute('data-fork-preset-row') ?? '',
  )
}

describe('条件列表：判定列独立', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('判定是独立的一列，排在「来源」之后、「胜率」之前', async () => {
    renderDialog([preset()])
    await openList()
    const headers = screen.getAllByRole('columnheader').map(node => node.textContent ?? '')
    const idx = (label: string) => headers.findIndex(text => text.includes(label))
    expect(idx('判定')).toBeGreaterThan(idx('来源'))
    expect(idx('判定')).toBeLessThan(idx('胜率'))
  })

  it('分数格只放数字，判定文字不再挤在里面', async () => {
    renderDialog([preset({ score: 197.3, verdict: 'hold' })])
    await openList()
    const scoreCell = document.querySelector('[data-fork-preset-score]') as HTMLElement
    expect(scoreCell.textContent).toBe('197.3')
    // 判定文字出现在它自己那一格
    const verdictCell = document.querySelector('[data-fork-preset-verdict]') as HTMLElement
    expect(verdictCell.textContent).toBe('待观察')
    expect(verdictCell.getAttribute('data-fork-preset-verdict')).toBe('hold')
  })

  it('三档各按 verdict 走：合格 / 待观察 / 不合格', async () => {
    renderDialog([
      preset({ name: 'a', verdict: 'admit', rel_pp: 5.1 }),
      preset({ name: 'b', verdict: 'hold', rel_pp: 1.2 }),
      preset({ name: 'c', verdict: 'drop', rel_pp: -1.5 }),
    ])
    await openList()
    expect(screen.getByText('合格')).toBeTruthy()
    expect(screen.getByText('待观察')).toBeTruthy()
    expect(screen.getByText('不合格')).toBeTruthy()
  })

  it('没评分的行判定列是「—」，不是任何一档', async () => {
    renderDialog([preset({ score: null, verdict: null, rel_pp: null })])
    await openList()
    const verdictCell = document.querySelector('[data-fork-preset-verdict]') as HTMLElement
    expect(verdictCell.getAttribute('data-fork-preset-verdict')).toBe('none')
    expect(screen.queryByText('待观察')).toBeNull()
    expect(screen.queryByText('合格')).toBeNull()
  })
})

describe('条件列表：表头三态排序', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('点分数表头：降序 → 升序 → 取消（回到接口原始顺序）', async () => {
    const user = userEvent.setup()
    renderDialog([
      preset({ name: 'low', score: 10 }),
      preset({ name: 'high', score: 90 }),
      preset({ name: 'mid', score: 50 }),
    ])
    await openList()
    // 未排序：接口顺序
    expect(rowNames()).toEqual(['low', 'high', 'mid'])

    const head = screen.getByRole('button', { name: '按分数 S排序' })

    await user.click(head)
    expect(rowNames()).toEqual(['high', 'mid', 'low'])

    await user.click(head)
    expect(rowNames()).toEqual(['low', 'mid', 'high'])

    await user.click(head)
    expect(rowNames()).toEqual(['low', 'high', 'mid'])
  })

  it('表头 aria-sort 跟着三态走', async () => {
    const user = userEvent.setup()
    renderDialog([preset({ name: 'a', score: 1 }), preset({ name: 'b', score: 2 })])
    await openList()
    const head = screen.getByRole('button', { name: '按分数 S排序' }).closest('th') as HTMLElement
    expect(head.getAttribute('aria-sort')).toBe('none')
    await user.click(head.querySelector('button') as HTMLElement)
    expect(head.getAttribute('aria-sort')).toBe('descending')
    await user.click(head.querySelector('button') as HTMLElement)
    expect(head.getAttribute('aria-sort')).toBe('ascending')
    await user.click(head.querySelector('button') as HTMLElement)
    expect(head.getAttribute('aria-sort')).toBe('none')
  })

  it('未评分的行（空值）升序时也排在最后', async () => {
    const user = userEvent.setup()
    renderDialog([
      preset({ name: 'noscore', score: null, verdict: null, rel_pp: null }),
      preset({ name: 'high', score: 90 }),
      preset({ name: 'low', score: 10 }),
    ])
    await openList()
    const head = screen.getByRole('button', { name: '按分数 S排序' })
    await user.click(head) // 降序
    expect(rowNames()).toEqual(['high', 'low', 'noscore'])
    await user.click(head) // 升序
    expect(rowNames()).toEqual(['low', 'high', 'noscore'])
  })

  it('判定列排序：合格 > 待观察 > 不合格，未评分最后', async () => {
    const user = userEvent.setup()
    renderDialog([
      preset({ name: 'hold', verdict: 'hold', score: 50 }),
      preset({ name: 'pass', verdict: 'admit', score: 80 }),
      preset({ name: 'fail', verdict: 'drop', score: 20 }),
      preset({ name: 'none', verdict: null, score: null, rel_pp: null }),
    ])
    await openList()
    const head = screen.getByRole('button', { name: '按判定排序' })
    await user.click(head) // 降序：合格在前
    expect(rowNames()).toEqual(['pass', 'hold', 'fail', 'none'])
    await user.click(head) // 升序：不合格在前，未评分仍最后
    expect(rowNames()).toEqual(['fail', 'hold', 'pass', 'none'])
  })

  it('换一列排序时，旧列回到未排序', async () => {
    const user = userEvent.setup()
    renderDialog([
      preset({ name: 'a', score: 10, prob: 70 }),
      preset({ name: 'b', score: 90, prob: 50 }),
    ])
    await openList()
    await user.click(screen.getByRole('button', { name: '按分数 S排序' }))
    expect(rowNames()).toEqual(['b', 'a'])
    await user.click(screen.getByRole('button', { name: '按胜率 P排序' }))
    // 换列后按胜率降序（70 在前），不是把分数排序和胜率排序叠起来
    expect(rowNames()).toEqual(['a', 'b'])
    const scoreTh = screen.getByRole('button', { name: '按分数 S排序' }).closest('th') as HTMLElement
    expect(scoreTh.getAttribute('aria-sort')).toBe('none')
  })
})
