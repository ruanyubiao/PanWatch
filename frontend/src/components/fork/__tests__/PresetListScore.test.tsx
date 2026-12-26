/**
 * 条件列表：p / W / L / E / 分数 / n 六列，以及「打分」按钮（用户 2026-11-30 第 3 条）。
 *
 * 钉住三件事：
 * - 六列表头是中文，顺序是 p → W → L → E → 分数 → n；
 * - 点「打分」只排一次任务，按钮变成「计算中…」并禁用 —— 再点也不会重复计算；
 * - 已经在算的条件（后端 ``in_progress``）打开就是禁用态，不用先点一次才知道。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ScreenStocksDialog } from '../ScreenStocksDialog'

const scorePreset = vi.fn()
const listScoreJobs = vi.fn(async () => ({}))
const toast = vi.fn()

vi.mock('@/lib/screen-presets', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-presets')>('@/lib/screen-presets')
  return {
    ...actual,
    scorePreset: (...args: unknown[]) => scorePreset(...args),
    listScoreJobs: () => listScoreJobs(),
  }
})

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
    name: 'p11040240',
    saved_at: '2026-11-30T12:00:00',
    request: REQUEST,
    score: 285.3,
    score_at: '2026-11-30T12:00:00',
    prob: 88.5,
    avg_win: 33.31,
    avg_loss: 8.38,
    expectancy: 28.53,
    signals: 636,
    keep: true,
    in_progress: false,
    ...over,
  } as never
}

function renderDialog(presets: unknown[], onRefreshPresets = vi.fn()) {
  return render(
    <ScreenStocksDialog
      open
      onOpenChange={() => {}}
      asof="2026-11-28"
      presets={presets as never}
      onResult={() => {}}
      onRefreshPresets={onRefreshPresets}
    />,
  )
}

async function openList() {
  const user = userEvent.setup()
  await user.click(screen.getByRole('tab', { name: /条件列表/ }))
  await screen.findByText('平均盈利 W')
}

describe('条件列表的打分列与打勾按钮', () => {
  beforeEach(() => {
    scorePreset.mockReset()
    toast.mockReset()
    listScoreJobs.mockResolvedValue({})
  })

  it('六列表头是中文且按 p → W → L → E → 分数 → n 排列', async () => {
    renderDialog([preset()])
    await openList()
    const headers = screen.getAllByRole('columnheader').map(node => node.textContent)
    const wanted = ['胜率', '平均盈利 W', '平均亏损 L', '期望 E', '分数', '样本 N']
    for (const label of wanted) {
      expect(headers.some(text => (text ?? '').includes(label))).toBe(true)
    }
    const indexOf = (label: string) =>
      headers.findIndex(text => (text ?? '').includes(label))
    expect(indexOf('胜率')).toBeLessThan(indexOf('平均盈利 W'))
    expect(indexOf('平均盈利 W')).toBeLessThan(indexOf('平均亏损 L'))
    expect(indexOf('平均亏损 L')).toBeLessThan(indexOf('期望 E'))
    expect(indexOf('期望 E')).toBeLessThan(indexOf('分数'))
    expect(indexOf('分数')).toBeLessThan(indexOf('样本 N'))
  })

  it('四个描述量的数值都显示成百分数', async () => {
    renderDialog([preset()])
    await openList()
    expect(screen.getByText('88.5%')).toBeTruthy()
    expect(screen.getByText('33.31%')).toBeTruthy()
    expect(screen.getByText('8.38%')).toBeTruthy()
    expect(screen.getByText('28.53%')).toBeTruthy()
    expect(screen.getByText('636')).toBeTruthy()
  })

  it('三态徽章：合格 / 待观察 / 不合格，各按 verdict 走', async () => {
    // 分档口径（2026-12-09）：只有 drop 才显示「不合格」；hold 是迟滞带，显示「待观察」。
    renderDialog([
      preset({ name: 'a-exam', verdict: 'admit', rel_pp: 5.1, tier: '小盘' }),
      preset({ name: 'b-exam', verdict: 'hold', rel_pp: 1.2, tier: '小盘' }),
      preset({ name: 'c-exam', verdict: 'drop', rel_pp: -1.5, tier: '小盘' }),
    ])
    await openList()
    expect(screen.getByText('合格')).toBeTruthy()
    expect(screen.getByText('待观察')).toBeTruthy()
    expect(screen.getByText('不合格')).toBeTruthy()
  })

  it('待观察不会被读成不合格（12-09 误删的教训）', async () => {
    renderDialog([preset({ keep: false, verdict: 'hold', rel_pp: 1.6, tier: '小盘' })])
    await openList()
    expect(screen.queryByText('不合格')).toBeNull()
    expect(screen.getByText('待观察')).toBeTruthy()
  })

  it('点一次打分只排一个任务，随后按钮禁用（不再重复计算）', async () => {
    scorePreset.mockResolvedValue({ state: 'started', name: 'p11040240', message: '已开始' })
    renderDialog([preset()])
    await openList()

    const button = screen.getByRole('button', { name: '打分' })
    await userEvent.setup().click(button)
    await waitFor(() => expect(scorePreset).toHaveBeenCalledTimes(1))

    await waitFor(() => {
      const running = screen.getByRole('button', { name: '计算中…' })
      expect((running as HTMLButtonElement).disabled).toBe(true)
    })
    await userEvent.setup().click(screen.getByRole('button', { name: '计算中…' }))
    expect(scorePreset).toHaveBeenCalledTimes(1)
  })

  it('后端说这条正在算时，打开就是禁用态', async () => {
    renderDialog([preset({ in_progress: true })])
    await openList()
    const button = screen.getByRole('button', { name: '计算中…' })
    expect((button as HTMLButtonElement).disabled).toBe(true)
    expect(scorePreset).not.toHaveBeenCalled()
  })

  it('后端说已有别的条件在算时，给出那句人话提示', async () => {
    scorePreset.mockResolvedValue({ state: 'busy', name: 'p11022320', message: '在算' })
    renderDialog([preset()])
    await openList()
    await userEvent.setup().click(screen.getByRole('button', { name: '打分' }))
    await waitFor(() =>
      expect(toast).toHaveBeenCalledWith(expect.stringContaining('同时只跑一条'), 'info'),
    )
  })

  it('名字列的 tooltip 是规则预览，不是名字本身（用户 2026-12-03）', async () => {
    renderDialog([preset()])
    await openList()
    const cell = document.querySelector('[data-fork-preset-name="p11040240"]') as HTMLElement
    expect(cell).toBeTruthy()
    const tip = cell.getAttribute('title') ?? ''
    // 规则预览的固定开头（统计窗口当条件显示）+ 条件本身的描述
    // 2026-12-03 统一格式：窗口不带空格、「市场」二字去掉、· 两侧不留空格
    expect(tip).toContain('统计窗口30个交易日')
    expect(tip).toContain('·不含ST')
    expect(tip).not.toBe('p11040240')
    // 名字仍要照常显示，tooltip 只多不少
    expect(cell.textContent).toBe('p11040240')
  })

  it('规则拼不出来时 tooltip 退回名字，不让整格空掉', async () => {
    renderDialog([preset({ request: { ...REQUEST, rule: { type: 'group', operator: 'AND', children: null } } })])
    await openList()
    const cell = document.querySelector('[data-fork-preset-name="p11040240"]') as HTMLElement
    expect(cell.getAttribute('title')).toBe('p11040240')
  })
})
