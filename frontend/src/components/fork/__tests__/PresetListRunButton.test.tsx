/**
 * 条件列表操作列：「选股」按钮（用户 2026-12-17 第 5 条）。
 *
 * 钉住三件事：
 * - 操作列左对齐（原来 text-right，编辑按钮贴在最右侧）；
 * - 打分前多了一颗「选股」；
 * - 点它是真的用这条已保存条件跑一次选股、把结果交回页面，不是只改草稿。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ScreenStocksDialog } from '../ScreenStocksDialog'

const screenStocks = vi.fn()

vi.mock('@/lib/screen-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-api')>('@/lib/screen-api')
  return { ...actual, screenStocks: (...args: unknown[]) => screenStocks(...args) }
})

vi.mock('@/lib/screen-presets', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-presets')>('@/lib/screen-presets')
  return { ...actual, scorePreset: vi.fn(), listScoreJobs: vi.fn(async () => ({})) }
})

const toast = vi.fn()
vi.mock('@panwatch/base-ui/components/ui/toast', () => ({ useToast: () => ({ toast }) }))
vi.mock('@panwatch/base-ui/components/ui/confirm-dialog', () => ({ useConfirm: () => async () => true }))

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

const PRESET = {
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
}

function renderDialog(onResult: (resp: unknown, req: unknown) => void) {
  return render(
    <ScreenStocksDialog
      open
      onOpenChange={() => {}}
      asof="2026-12-17"
      presets={[PRESET] as never}
      onResult={onResult as never}
      onRefreshPresets={() => {}}
    />,
  )
}

async function openList() {
  const user = userEvent.setup()
  await user.click(screen.getByRole('tab', { name: /条件列表/ }))
  await waitFor(() => expect(document.querySelector('[data-fork-preset-run="base"]')).toBeTruthy())
  return user
}

describe('条件列表 · 选股按钮', () => {
  beforeEach(() => {
    screenStocks.mockReset()
    toast.mockReset()
    screenStocks.mockResolvedValue({
      asof: '2026-12-17',
      total: 3,
      items: [],
      candidates: 10,
      evaluated: 10,
      insufficient: 0,
      elapsed_ms: 1,
      elapsed: '0.1',
    })
  })

  it('操作列左对齐，且「选股」排在「打分」前面', async () => {
    renderDialog(() => {})
    await openList()

    const run = document.querySelector('[data-fork-preset-run="base"]') as HTMLElement
    const score = document.querySelector('[data-fork-preset-score-button="base"]') as HTMLElement
    expect(run.textContent).toBe('选股')
    // compareDocumentPosition: FOLLOWING(4) 说明 score 在 run 之后
    expect(run.compareDocumentPosition(score) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // 操作列的表头左对齐
    const cell = run.closest('td') as HTMLElement
    expect(cell.className).toContain('text-left')
  })

  it('点「选股」直接用这条条件跑，并把结果交给页面', async () => {
    const onResult = vi.fn()
    renderDialog(onResult)
    const user = await openList()

    await user.click(document.querySelector('[data-fork-preset-run="base"]') as HTMLElement)

    await waitFor(() => expect(screenStocks).toHaveBeenCalled())
    const payload = screenStocks.mock.calls[0][0] as Record<string, unknown>
    expect(payload.trading_days).toBe(30)
    await waitFor(() => expect(onResult).toHaveBeenCalled())
    expect(onResult.mock.calls[0][0]).toMatchObject({ total: 3 })
  })
})
