/**
 * 2026-12-31：统计窗口加说明。
 *
 * 用户要求：「在『交易日』这个 label 之后，需要加入间隔，加入提示 icon，
 * 然后加入说明文字」——顺序钉死为：
 *   个交易日 → 间隔(ml-3) → 提示图标（悬停展开详细口径）→ 一行说明文字。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { ScreenStocksDialog } from '../ScreenStocksDialog'
import { SCREEN_TEXTS_ZH } from '@/lib/screen-rule'

const T = SCREEN_TEXTS_ZH

vi.mock('@/lib/explore-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/explore-api')>('@/lib/explore-api')
  return {
    ...actual,
    getExploreStatus: async () => ({
      id: null, running: false, status: 'idle', searched: 0, kept: 0,
      current_name: null, current_score: null, end_date: '2026-12-31',
    }),
  }
})
vi.mock('@/lib/screen-presets', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-presets')>('@/lib/screen-presets')
  return { ...actual, listPresets: async () => [], listScoreJobs: async () => ({}) }
})
const toastFn = vi.fn()
vi.mock('@panwatch/base-ui/components/ui/toast', () => ({ useToast: () => ({ toast: toastFn }) }))
vi.mock('@panwatch/base-ui/components/ui/confirm-dialog', () => ({ useConfirm: () => async () => true }))

function renderDialog() {
  return render(
    <ScreenStocksDialog
      open
      onOpenChange={() => {}}
      asof="2026-12-31"
      presets={[]}
      onResult={() => {}}
      onRefreshPresets={() => {}}
    />,
  )
}

describe('统计窗口的说明（2026-12-31）', () => {
  it('顺序：个交易日 → 间隔 → 提示图标 → 说明文字', () => {
    renderDialog()
    const row = document.querySelector('[data-fork-screen-window-row]') as HTMLElement
    expect(row).toBeTruthy()
    const hint = row.querySelector('[data-fork-screen-window-hint]') as HTMLElement
    expect(hint).toBeTruthy()

    // 紧跟在「个交易日」后面
    const suffix = Array.from(row.children).find(el => el.textContent?.trim() === T.tradingDaysSuffix)
    expect(suffix).toBeTruthy()
    expect(suffix!.nextElementSibling).toBe(hint)

    // 间隔：自己带左边距，不靠前面的 gap
    expect(hint.className).toContain('ml-3')

    // 提示图标在前、说明文字在后
    const icon = hint.querySelector('svg[aria-label]') as SVGElement
    expect(icon).toBeTruthy()
    expect(icon.getAttribute('aria-label')).toBe(T.tradingDaysHelpTitle)
    const textEl = Array.from(hint.children).find(el => el.tagName === 'SPAN' && el.textContent === T.tradingDaysHint)
    expect(textEl).toBeTruthy()
    expect(icon.compareDocumentPosition(textEl!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('悬停提示图标展开详细口径（含 30 天 = 6 周、倒数第 1 日 = 截止日）', async () => {
    const user = userEvent.setup()
    renderDialog()
    const icon = screen.getByLabelText(T.tradingDaysHelpTitle)
    await user.hover(icon)
    await waitFor(() => {
      expect(document.body.textContent).toContain('30 个交易日 ≈ 6 周')
    })
    expect(document.body.textContent).toContain('倒数第 1 日 = 截止日当天')
  })
})
