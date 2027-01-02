/**
 * 「股票推荐」页（/pick）—— 用户 2026-12-05 第 3 条。
 *
 * 钉住的都是「页面说了但可能没做到」的事：
 * - 左栏只列有清单的日期，点一条切右边；
 * - 右栏每一行都带操作列（深度分析2 / 历史曲线对照），且北交所那两颗粒子不渲染；
 * - 空清单要说清「这一天是空的」，不能白屏；
 * - 「立即生成」只排一次，重复点不该并发排两个。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ForkPickPage, { PICK_TEXTS_ZH as T } from '../ForkPick'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const dates = vi.fn()
const day = vi.fn()
const run = vi.fn()

vi.mock('@/lib/pick-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/pick-api')>('@/lib/pick-api')
  return {
    ...actual,
    getPickDates: (...args: unknown[]) => dates(...args),
    getPickDay: (...args: unknown[]) => day(...args),
    runPick: (...args: unknown[]) => run(...args),
  }
})

const ITEM = {
  symbol: '600519',
  name: '贵州茅台',
  conditions: ['p11030829', 'e11191720'],
  cond_count: 2,
  pred_rank: 12,
  pred_percentile: 99.7,
  analog_score: 84.6,
  analog_prob: 76.7,
  analog_samples: 1569,
}

describe('ForkPickPage', () => {
  beforeEach(() => {
    dates.mockReset()
    day.mockReset()
    run.mockReset()
    dates.mockResolvedValue({ items: [{ pick_date: '2026-12-04', total: 3, avg_score: 61.2 }] })
    day.mockResolvedValue({ pick_date: '2026-12-04', items: [ITEM], run: { id: 1, pick_date: '2026-12-04', status: 'done' } })
    run.mockResolvedValue({ date: '2026-12-04', started: true, pid: 123 })
  })

  it('左栏列日期、右栏列推荐股票，操作列有那两颗入口', async () => {
    render(<ForkPickPage />)

    await waitForReady(() => expect(screen.getByText(T.title)).toBeTruthy())
    await waitForReady(() =>
      expect(document.querySelector('[data-fork-pick-date="2026-12-04"]')).toBeTruthy(),
    )
    // 顶部切换条：股票推荐 / 回踩买点 / 模型预测，三个地址都能点过去，当前页带 aria-current
    expect(document.querySelector('a[data-fork-daily-tab="pick"]')?.getAttribute('href')).toBe('/pick')
    expect(document.querySelector('a[data-fork-daily-tab="pullback"]')?.getAttribute('href')).toBe('/pullback')
    expect(document.querySelector('a[data-fork-daily-tab="predict"]')?.getAttribute('href')).toBe('/predict')
    expect(document.querySelector('a[data-fork-daily-tab="pick"]')?.getAttribute('aria-current')).toBe('page')
    expect(document.querySelector('a[data-fork-daily-tab="pullback"]')?.getAttribute('aria-current')).toBeNull()
    expect(document.querySelector('a[data-fork-daily-tab="predict"]')?.getAttribute('aria-current')).toBeNull()
    await waitForReady(() => expect(screen.getByText('贵州茅台')).toBeTruthy())

    // 分数、胜率、样本都要显示
    expect(screen.getByText('84.6')).toBeTruthy()
    expect(screen.getByText('76.7%')).toBeTruthy()
    expect(screen.getByText('1569')).toBeTruthy()
    // 操作列：深度分析2 + 历史曲线对照
    expect(document.querySelector('[data-fork-dsa2-trigger]')).toBeTruthy()
    expect(document.querySelector('[data-fork-analog-trigger]')).toBeTruthy()
  })

  it('北交所标的不渲染那两颗入口（股票池排除）', async () => {
    day.mockResolvedValue({
      pick_date: '2026-12-04',
      items: [{ ...ITEM, symbol: 'bj430047', name: '诺思兰德' }],
      run: { id: 1, pick_date: '2026-12-04', status: 'done' },
    })
    render(<ForkPickPage />)

    await waitForReady(() => expect(screen.getByText('诺思兰德')).toBeTruthy())
    expect(document.querySelector('[data-fork-dsa2-trigger]')).toBeNull()
    expect(document.querySelector('[data-fork-analog-trigger]')).toBeNull()
  })

  it('这一天清单为空时给出说明，不白屏', async () => {
    day.mockResolvedValue({
      pick_date: '2026-12-04',
      items: [],
      run: { id: 1, pick_date: '2026-12-04', status: 'done' },
    })
    render(<ForkPickPage />)
    await waitForReady(() => expect(screen.getByText(T.emptyDay)).toBeTruthy())
  })

  it('「立即生成」只排一次（重复点不并发）', async () => {
    render(<ForkPickPage />)
    await waitForReady(() => expect(screen.getByText(T.title)).toBeTruthy())

    const user = userEvent.setup()
    const button = screen.getByRole('button', { name: new RegExp(T.generate) })
    await user.click(button)
    await waitForReady(() => expect(run).toHaveBeenCalledTimes(1))
    await waitForReady(() => expect(run).toHaveBeenCalledWith('2026-12-04'))
  })
})
