/**
 * 「回踩买点」页（/pullback）+ 两张清单表的「买入点 / 止损点」两列（用户 2026-12-17 第 4 条）。
 */
import { render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ForkPullbackPage, { PULLBACK_TEXTS_ZH as T } from '../ForkPullback'
import ForkPickPage, { PICK_TEXTS_ZH as PT } from '../ForkPick'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const dates = vi.fn()
const day = vi.fn()
const run = vi.fn()
const pickDates = vi.fn()
const pickDay = vi.fn()
const pickRun = vi.fn()

vi.mock('@/lib/pullback-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/pullback-api')>('@/lib/pullback-api')
  return {
    ...actual,
    getPullbackDates: (...args: unknown[]) => dates(...args),
    getPullbackDay: (...args: unknown[]) => day(...args),
    runPullback: (...args: unknown[]) => run(...args),
  }
})

vi.mock('@/lib/pick-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/pick-api')>('@/lib/pick-api')
  return {
    ...actual,
    getPickDates: (...args: unknown[]) => pickDates(...args),
    getPickDay: (...args: unknown[]) => pickDay(...args),
    runPick: (...args: unknown[]) => pickRun(...args),
  }
})

const PB_ITEM = {
  symbol: 'sh600519',
  name: '贵州茅台',
  start_date: '2026-12-10',
  start_open: 1500,
  pullback_low: 1520.5,
  pullback_days: 5,
  vol_ratio: 0.42,
  signal: '带下影小阳线',
  entry_price: 1542,
  stop_price: 1482.49,
  resist_price: 1600,
  analog_score: 21.5,
  analog_prob: 55.2,
  analog_samples: 300,
}

describe('ForkPullbackPage', () => {
  beforeEach(() => {
    dates.mockReset()
    day.mockReset()
    run.mockReset()
    dates.mockResolvedValue({ items: [{ pb_date: '2026-12-17', total: 2, avg_score: 18.3 }] })
    day.mockResolvedValue({ pb_date: '2026-12-17', items: [PB_ITEM], run: { id: 1, pb_date: '2026-12-17', status: 'done' } })
    run.mockResolvedValue({ date: '2026-12-17', started: true, pid: 1 })
  })

  it('左栏列日期，右栏列清单，并带买入点 / 止损点 / 止跌形态 / 回踩天数', async () => {
    render(<ForkPullbackPage />)
    await waitForReady(() => expect(screen.getByText(T.title)).toBeTruthy())
    // 顶部切换条：当前是回踩买点，股票推荐 / 模型预测那两项也都在
    expect(document.querySelector('a[data-fork-daily-tab="pick"]')?.getAttribute('href')).toBe('/pick')
    expect(document.querySelector('a[data-fork-daily-tab="pullback"]')?.getAttribute('href')).toBe('/pullback')
    expect(document.querySelector('a[data-fork-daily-tab="predict"]')?.getAttribute('href')).toBe('/predict')
    expect(document.querySelector('a[data-fork-daily-tab="pullback"]')?.getAttribute('aria-current')).toBe('page')
    expect(document.querySelector('a[data-fork-daily-tab="pick"]')?.getAttribute('aria-current')).toBeNull()
    expect(document.querySelector('a[data-fork-daily-tab="predict"]')?.getAttribute('aria-current')).toBeNull()
    await waitForReady(() => expect(document.querySelector('[data-fork-pullback-date="2026-12-17"]')).toBeTruthy())
    await waitForReady(() => expect(screen.getByText('贵州茅台')).toBeTruthy())
    expect(screen.getByText(T.columns.entry)).toBeTruthy()
    expect(screen.getByText(T.columns.stop)).toBeTruthy()
    expect(screen.getByText(T.columns.resist)).toBeTruthy()
    expect(screen.getByText('1542.00')).toBeTruthy()
    expect(screen.getByText('1482.49')).toBeTruthy()
    expect(screen.getByText('1600.00')).toBeTruthy()
    expect(screen.getByText('带下影小阳线')).toBeTruthy()
  })

  it('代号列只显示数字，不带 sh/sz 前缀（用户 2026-12-17 第 3 条）', async () => {
    render(<ForkPullbackPage />)
    await waitForReady(() => expect(screen.getByText('贵州茅台')).toBeTruthy())
    // sh600519 显示成 600519：表格里不能出现带前缀的写法
    expect(screen.queryByText('sh600519')).toBeNull()
    expect(screen.getByText('600519')).toBeTruthy()
  })

  it('空清单说清「这一天的清单是空的」', async () => {
    day.mockResolvedValue({ pb_date: '2026-12-17', items: [], run: { id: 1, pb_date: '2026-12-17', status: 'done' } })
    render(<ForkPullbackPage />)
    await waitForReady(() => expect(screen.getByText(T.emptyDay)).toBeTruthy())
  })
})

describe('股票推荐表也加了买入点 / 止损点', () => {
  beforeEach(() => {
    pickDates.mockReset()
    pickDay.mockReset()
    pickRun.mockReset()
    pickDates.mockResolvedValue({ items: [{ pick_date: '2026-12-17', total: 1, avg_score: 30 }] })
    pickDay.mockResolvedValue({
      pick_date: '2026-12-17',
      items: [{ symbol: '000001', name: '平安银行', conditions: ['c1'], cond_count: 1,
        analog_score: 12.3, analog_prob: 55.5, analog_samples: 100,
        entry_price: 11.23, stop_price: 10.24 }],
      run: { id: 1, pick_date: '2026-12-17', status: 'done' },
    })
  })

  it('表头与数值都在', async () => {
    render(<ForkPickPage />)
    await waitForReady(() => expect(screen.getByText(PT.columns.entry)).toBeTruthy())
    expect(screen.getByText(PT.columns.stop)).toBeTruthy()
    expect(screen.getByText(PT.columns.resist)).toBeTruthy()
    await waitForReady(() => expect(screen.getByText('11.23')).toBeTruthy())
    expect(screen.getByText('10.24')).toBeTruthy()
  })
})
