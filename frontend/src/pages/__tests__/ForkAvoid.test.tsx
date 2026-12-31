/**
 * 「回避股票」页（/avoid）—— 用户 2026-12-31 新增的第四个选股 tab。
 *
 * 钉住的几件事：
 * - 页面版式与「股票推荐」一致：左栏日期、右栏清单表 + 操作列；
 * - 顶部切换条有第四项「回避股票」（排在模型预测后面），当前页带 aria-current；
 * - 「失败条件列表」按钮在「立即生成」前面，点开弹窗列出失败条件；
 * - 点代码复制「代码 名称」，点名称弹详情。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ForkAvoidPage, { AVOID_TEXTS_ZH as T } from '../ForkAvoid'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const dates = vi.fn()
const day = vi.fn()
const conditions = vi.fn()
const run = vi.fn()

vi.mock('@/lib/avoid-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/avoid-api')>('@/lib/avoid-api')
  return {
    ...actual,
    getAvoidDates: (...a: unknown[]) => dates(...a),
    getAvoidDay: (...a: unknown[]) => day(...a),
    getAvoidConditions: (...a: unknown[]) => conditions(...a),
    runAvoid: (...a: unknown[]) => run(...a),
  }
})

vi.mock('@panwatch/api', async () => {
  const actual = await vi.importActual<typeof import('@panwatch/api')>('@panwatch/api')
  return {
    ...actual,
    stocksApi: { ...actual.stocksApi, list: vi.fn().mockResolvedValue({ items: [] }) },
  }
})

// 详情弹窗只验证「开了」
vi.mock('@panwatch/biz-ui/components/stock-insight-modal', () => ({
  default: (props: { open: boolean; symbol: string }) =>
    props.open ? <div data-fork-insight-stub={props.symbol} /> : null,
}))

const writeText = vi.fn()

const ITEM = {
  symbol: '600519',
  name: '贵州茅台',
  conditions: ['均线空头排列', '放量大跌'],
  cond_count: 2,
  fail_prob: 31.5,
  fail_score: -18.4,
  fail_samples: 4200,
  pred_rank: 4800,
  pred_percentile: 4.2,
  entry_price: 1500.2,
  stop_price: 1401.5,
  resist_price: 1620.0,
}

const CONDITION = {
  key: 'ma_bearish_5_10_20',
  label: '均线空头排列',
  description: 'MA5 < MA10 < MA20：趋势已经走坏',
  prob: 32.5,
  fail_rate: 67.5,
  expectancy: -1.24,
  score: -12.4,
  signals: 4200,
  hits: 318,
  computed_at: '2026-12-31T19:00:00',
}

describe('ForkAvoidPage', () => {
  beforeEach(() => {
    dates.mockReset()
    day.mockReset()
    conditions.mockReset()
    run.mockReset()
    writeText.mockReset()
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    writeText.mockResolvedValue(undefined)
    dates.mockResolvedValue({ items: [{ avoid_date: '2026-12-31', total: 2, avg_prob: 33.3 }] })
    day.mockResolvedValue({
      avoid_date: '2026-12-31',
      items: [ITEM],
      run: { id: 1, avoid_date: '2026-12-31', status: 'done' },
    })
    conditions.mockResolvedValue({ avoid_date: '2026-12-31', items: [CONDITION] })
    run.mockResolvedValue({ date: '2026-12-31', started: true, pid: 123 })
    localStorage.clear()
  })

  it('左栏列日期、右栏列回避股票，顶部切换条有第四项「回避股票」', async () => {
    render(<ForkAvoidPage />)

    await waitForReady(() => expect(document.querySelector('[data-fork-avoid-date="2026-12-31"]')).toBeTruthy())
    await waitForReady(() => expect(screen.getByText('贵州茅台')).toBeTruthy())

    // 切换条：四项、顺序与 href，当前页是 avoid
    const tabs = Array.from(document.querySelectorAll('a[data-fork-daily-tab]'))
    expect(tabs.map(el => el.getAttribute('data-fork-daily-tab'))).toEqual([
      'pick',
      'pullback',
      'predict',
      'avoid',
    ])
    expect(document.querySelector('a[data-fork-daily-tab="avoid"]')?.getAttribute('href')).toBe('/avoid')
    expect(document.querySelector('a[data-fork-daily-tab="avoid"]')?.getAttribute('aria-current')).toBe('page')
    expect(document.querySelector('a[data-fork-daily-tab="predict"]')?.getAttribute('aria-current')).toBeNull()

    // 分数 S / 胜率 P / 样本 N / 命中条件数
    expect(screen.getByText('-18.4')).toBeTruthy()
    expect(screen.getByText('31.5%')).toBeTruthy()
    expect(screen.getByText('4200')).toBeTruthy()
    expect(screen.getByText(/2 条/)).toBeTruthy()
    // 操作列
    const bar = document.querySelector('[data-fork-stock-actions]') as HTMLElement
    expect(bar).toBeTruthy()
    expect(bar.querySelectorAll('button').length).toBeGreaterThanOrEqual(9)
  })

  it('「失败条件列表」在「立即生成」前面；点开弹窗展示失败条件与失败概率', async () => {
    render(<ForkAvoidPage />)
    await waitForReady(() => expect(screen.getByText('贵州茅台')).toBeTruthy())

    const condBtn = document.querySelector('[data-fork-avoid-conditions-button]') as HTMLButtonElement
    expect(condBtn).toBeTruthy()
    expect(condBtn.textContent).toContain(T.conditionsButton)
    const all = Array.from(document.querySelectorAll('button'))
    const condIndex = all.indexOf(condBtn)
    const genIndex = all.findIndex(b => (b.textContent || '').includes(T.generate))
    expect(condIndex).toBeGreaterThanOrEqual(0)
    expect(genIndex).toBeGreaterThan(condIndex)

    fireEvent.click(condBtn)
    await waitForReady(() => expect(conditions).toHaveBeenCalled())
    await waitForReady(() => expect(document.querySelector('[data-fork-avoid-condition="ma_bearish_5_10_20"]')).toBeTruthy())
    const row = document.querySelector('[data-fork-avoid-condition="ma_bearish_5_10_20"]') as HTMLElement
    expect(row.textContent).toContain('67.5%')
    expect(row.textContent).toContain('32.5%')
    expect(row.textContent).toContain('318')
  })

  it('点代码复制「代码 名称」，点名称弹详情窗', async () => {
    render(<ForkAvoidPage />)
    await waitForReady(() => expect(screen.getByText('贵州茅台')).toBeTruthy())

    fireEvent.click(document.querySelector('[data-fork-copy-code="600519"]') as HTMLElement)
    await waitForReady(() => expect(writeText).toHaveBeenCalledWith('600519 贵州茅台'))

    fireEvent.click(document.querySelector('[data-fork-open-detail="600519"]') as HTMLElement)
    await waitForReady(() => expect(document.querySelector('[data-fork-insight-stub="600519"]')).toBeTruthy())
  })

  it('「立即生成」只排一次（重复点不并发）', async () => {
    render(<ForkAvoidPage />)
    await waitForReady(() => expect(screen.getByText(T.title)).toBeTruthy())

    const user = userEvent.setup()
    const button = screen.getByRole('button', { name: new RegExp(T.generate) })
    await user.click(button)
    await waitForReady(() => expect(run).toHaveBeenCalledTimes(1))
    await waitForReady(() => expect(run).toHaveBeenCalledWith('2026-12-31'))
  })

  it('这一天清单为空时给出说明，不白屏', async () => {
    day.mockResolvedValue({
      avoid_date: '2026-12-31',
      items: [],
      run: { id: 1, avoid_date: '2026-12-31', status: 'done' },
    })
    render(<ForkAvoidPage />)
    await waitForReady(() => expect(screen.getByText(T.emptyDay)).toBeTruthy())
  })
})
