/**
 * 「大涨数据」页（/rally）的回撤分组 —— 用户 2026-12-08。
 *
 * 钉住三件容易「写了但没接上」的事：
 * 1. 默认请求就是按分档排序（sort=dd_bucket / order=asc），不是老的按起涨日期；
 * 2. 表格里每一行都有「回撤分组」这一格，且是后端回传的 key 映射出来的中文；
 * 3. 点分档按钮真的把 dd 传给接口（只在本地过滤等于没做）。
 */
import { render, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ForkRallyPage from '../ForkRally'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const list = vi.fn()
const counters = vi.fn()
const detail = vi.fn()
const score = vi.fn()

vi.mock('@/lib/rally-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/rally-api')>('@/lib/rally-api')
  return {
    ...actual,
    listRally: (...args: unknown[]) => list(...args),
    rallyStats: (...args: unknown[]) => counters(...args),
    getRally: (...args: unknown[]) => detail(...args),
    scoreRally: (...args: unknown[]) => score(...args),
  }
})

const ITEM = {
  id: 7,
  symbol: 'sz000631',
  code: '000631',
  name: '顺发恒业',
  start_date: '2024-09-18',
  peak_date: '2024-10-08',
  days: 12,
  days_to_50: 6,
  pre_dd_pct: -41.5,
  dd_bucket: 'deep' as const,
  max_dd_pct: -8.2,
  buyable: true,
  halt_days: 0,
  gain_pct: 95.4,
  max_gain_pct: 182.6,
  tier: '小盘',
  cap_yi: 42.1,
  status: 'done' as const,
  score: 84.6,
  prob: 76.7,
  avg_win: 13.4,
  avg_loss: 7.7,
  expectancy: 8.46,
  samples: 1569,
  message: null,
  scored_at: '2026-12-01',
}

describe('ForkRallyPage 回撤分组', () => {
  beforeEach(() => {
    list.mockReset()
    counters.mockReset()
    detail.mockReset()
    score.mockReset()
    list.mockResolvedValue({ items: [ITEM], total: 1, page: 1, size: 50, pages: 1 })
    counters.mockResolvedValue({
      total: 61828,
      scored: 11,
      failed: 1,
      tiers: [{ tier: '小盘', count: 22461 }],
      buckets: [
        { bucket: 'deep', count: 14105 },
        { bucket: 'mid', count: 7961 },
        { bucket: 'shallow', count: 2356 },
        { bucket: 'unknown', count: 4076 },
      ],
    })
    detail.mockResolvedValue(ITEM)
    score.mockResolvedValue({ id: 7, pid: 1, started: true })
  })

  it('默认按分档排序，不是按起涨日期', async () => {
    render(<ForkRallyPage />)

    await waitForReady(() => expect(list).toHaveBeenCalled())
    const args = list.mock.calls[0][0] as Record<string, unknown>
    expect(args.sort).toBe('dd_bucket')
    expect(args.order).toBe('asc')
    expect(args.dd).toBeNull()
  })

  it('每一行都有回撤分组那一格，显示中文标签', async () => {
    render(<ForkRallyPage />)

    await waitForReady(() =>
      expect(document.querySelector('[data-fork-rally-ddcell]')).toBeTruthy(),
    )
    const cell = document.querySelector('[data-fork-rally-ddcell]') as HTMLElement
    expect(cell.textContent).toContain('深跌反弹')
  })

  it('点分档按钮真的把 dd 传给接口（不是只在前端过滤）', async () => {
    render(<ForkRallyPage />)

    await waitForReady(() =>
      expect(document.querySelector('[data-fork-rally-dd="shallow"]')).toBeTruthy(),
    )
    await userEvent.click(document.querySelector('[data-fork-rally-dd="shallow"]') as HTMLElement)

    await waitForReady(() => {
      const last = list.mock.calls[list.mock.calls.length - 1][0] as Record<string, unknown>
      expect(last.dd).toBe('shallow')
    })
    // 切分档必须回第一页，否则停在第三页会看到空表
    const last = list.mock.calls[list.mock.calls.length - 1][0] as Record<string, unknown>
    expect(last.page).toBe(1)
  })

  it('分档计数来自接口，不是写死的', async () => {
    render(<ForkRallyPage />)

    await waitForReady(() =>
      expect(document.querySelector('[data-fork-rally-dd="deep"]')).toBeTruthy(),
    )
    const deep = document.querySelector('[data-fork-rally-dd="deep"]') as HTMLElement
    expect(deep.textContent).toContain('14105')
  })

  it('详情里的条件信封（{rule}）要渲染出来，不能显示「还没有生成条件」', async () => {
    detail.mockResolvedValue({
      ...ITEM,
      window_days: 30,
      condition: {
        trading_days: 30,
        markets: ['sh', 'sz'],
        include_st: false,
        rule: {
          type: 'group',
          operator: 'AND',
          children: [{ type: 'condition', name: 'amount_single', params: { n: 1, min: 1, max: 10 } }],
        },
      },
    })
    render(<ForkRallyPage />)
    await waitForReady(() => expect(document.querySelector('[data-fork-rally-row="7"]')).toBeTruthy())
    await userEvent.click(document.querySelector('[data-fork-rally-row="7"]') as HTMLElement)
    await waitForReady(() => expect(document.body.textContent).toContain('成交额'))
    expect(document.body.textContent).not.toContain('还没有生成条件')
  })
})
