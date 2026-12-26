/**
 * 「历史曲线对照」页（/analog/:symbol）—— 用户 2026-12-05 的那条需求。
 *
 * 钉住的都是「页面说了但可能没做到」的事：
 * - 打开页面**不发**任何请求（搜索是由人点的，不是一进来就跑）；
 * - 点「开始搜索」只调一次接口，并把生成的条件渲染出来（条件先于分数出现）；
 * - 回放中按钮变成「停止搜索」，出结果才出现分数与「保存」；
 * - 保存按钮只在 done 时可点，点完变「已保存」。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import ForkAnalogPage, { ANALOG_TEXTS_ZH as T } from '../ForkAnalog'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const start = vi.fn()
const status = vi.fn()
const stop = vi.fn()
const save = vi.fn()
const runs = vi.fn()

vi.mock('@/lib/analog-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/analog-api')>('@/lib/analog-api')
  return {
    ...actual,
    startAnalog: (...args: unknown[]) => start(...args),
    getAnalogStatus: (...args: unknown[]) => status(...args),
    stopAnalog: (...args: unknown[]) => stop(...args),
    saveAnalog: (...args: unknown[]) => save(...args),
    getAnalogRuns: (...args: unknown[]) => runs(...args),
  }
})

const RULE = {
  trading_days: 30,
  markets: ['sh', 'sz', 'cyb', 'kcb'],
  include_st: false,
  rule: {
    type: 'group' as const,
    operator: 'AND' as const,
    children: [
      { type: 'condition' as const, name: 'change_pct_span', params: { n: 1, m: 30, min: -4, max: 8 } },
      { type: 'condition' as const, name: 'market_cap_single', params: { n: 1, min: 40, max: 90 } },
    ],
  },
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/analog/000975']}>
      <Routes>
        <Route path="/analog/:symbol" element={<ForkAnalogPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('ForkAnalogPage', () => {
  beforeEach(() => {
    start.mockReset()
    status.mockReset()
    stop.mockReset()
    save.mockReset()
    runs.mockReset()
    runs.mockResolvedValue({ symbol: 'sz000975', items: [] })
    status.mockResolvedValue({ run: null })
  })

  it('打开页面只读最新一份，不会自己重跑', async () => {
    renderPage()
    await waitForReady(() => expect(screen.getByText(T.title)).toBeTruthy())
    // 绝不自己起一次回放（那是人点的）
    expect(start).not.toHaveBeenCalled()
    // 但要读一次「最新一份」和左栏列表（用户 2026-12-05：点着看，不是每次重跑）
    await waitForReady(() => expect(runs).toHaveBeenCalled())
    expect(status).toHaveBeenCalledWith({ symbol: '000975' })
  })

  it('左栏列出已分析日期，点一条切过去', async () => {
    runs.mockResolvedValue({
      symbol: 'sz000975',
      items: [
        { id: 21, name: '山金国际', asof: '2026-12-04', window: 30, window_start: '2026-11-21', status: 'done', score: 24.1, win_rate: 52.5, signals: 219 },
        { id: 3, name: '山金国际', asof: '2026-11-10', window: 30, window_start: '2026-10-29', status: 'done', score: 12.0, win_rate: 51.0, signals: 150 },
      ],
    })
    status.mockResolvedValue({
      run: {
        id: 21, symbol: 'sz000975', code: '000975', name: '山金国际', window: 30,
        asof: '2026-12-04', status: 'done', request: RULE, score: 24.1, win_rate: 52.5, signals: 219,
      },
    })

    renderPage()
    await waitForReady(() => expect(document.querySelectorAll('[data-fork-analog-run]').length).toBe(2))
    // 左栏两条、当前那条高亮
    expect(document.querySelector('[data-fork-analog-history]')).toBeTruthy()
    // 名称在代码前面
    const nameNode = document.querySelector('[data-fork-analog-name]')
    expect(nameNode?.textContent).toContain('山金国际')
    // 窗口区间要显示起点和终点，不能只说「最近 30 个交易日」
    await waitForReady(() =>
      expect(document.querySelector('[data-fork-analog-window]')?.textContent).toContain('2026-11-21'),
    )
  })

  it('日期选择在统计窗口下拉之前，默认今天', async () => {
    status.mockResolvedValue({ run: null })
    renderPage()
    const date = document.querySelector('[data-fork-analog-asof]') as HTMLInputElement
    expect(date).toBeTruthy()
    expect(date.type).toBe('date')
    expect(date.value).toBe(new Date().toISOString().slice(0, 10))
    // 位置：在「统计窗口」那颗 Select 之前
    const select = document.querySelector('[aria-label="' + T.window + '"]') as HTMLElement
    expect(select).toBeTruthy()
    expect(date.compareDocumentPosition(select) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('done 结果带相似K线时渲染列表与曲线', async () => {
    const similarItem = {
      symbol: 'sh600001',
      code: '600001',
      name: '某股',
      date: '2025-04-18',
      sim: 0.97,
      price: [0, 1, 2, 1.5, 3, 4, 5, 4.5, 6, 7],
      volume: [1, 1.2, 1.4, 1.3, 1.8, 2, 2.1, 2, 2.4, 2.6],
      body: [0.4, -0.3, 0.2, 0.05, 0.5, -0.2, 0.3, 0.1, -0.4, 0.25],
      upper: [0.3, 0.4, 0.5, 0.7, 0.2, 0.3, 0.4, 0.5, 0.4, 0.3],
      lower: [0.3, 0.3, 0.3, 0.25, 0.3, 0.5, 0.3, 0.4, 0.2, 0.45],
    }
    status.mockResolvedValue({
      run: {
        id: 9,
        symbol: 'sz000975',
        code: '000975',
        name: '山金国际',
        window: 30,
        asof: '2026-12-04',
        status: 'done',
        request: RULE,
        score: 24.1,
        win_rate: 0.52,
        signals: 219,
        result: {
          similar: [similarItem],
          similar_curve: {
            date: '2026-12-04',
            start: '2026-11-21',
            price: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
            volume: [1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
            body: [0.3, 0.2, -0.1, 0.05, 0.4, 0.2, 0.3, 0.1, -0.2, 0.25],
            upper: [0.4, 0.3, 0.4, 0.6, 0.3, 0.4, 0.3, 0.5, 0.4, 0.35],
            lower: [0.3, 0.5, 0.5, 0.35, 0.3, 0.4, 0.4, 0.4, 0.4, 0.4],
          },
        },
      },
    })
    renderPage()
    await waitForReady(() => expect(document.querySelector('[data-fork-analog-similar]')).toBeTruthy())
    const rows = document.querySelectorAll('[data-fork-analog-similar-row]')
    expect(rows.length).toBe(1)
    expect(rows[0].textContent).toContain('600001')
    expect(rows[0].textContent).toContain('0.970')
    // 每行三条曲线各一个小图
    expect(rows[0].querySelectorAll('svg').length).toBe(3)
  })

  it('done 但没有相似K线时显示空提示（不是空白）', async () => {
    status.mockResolvedValue({
      run: {
        id: 10,
        symbol: 'sz000975',
        code: '000975',
        name: '山金国际',
        window: 30,
        asof: '2026-12-04',
        status: 'done',
        request: RULE,
        score: 1,
        result: { similar: [] },
      },
    })
    renderPage()
    await waitForReady(() => expect(screen.getByText(T.similarEmpty)).toBeTruthy())
  })

  it('点开始搜索：调用接口并显示生成的条件', async () => {
    start.mockResolvedValue({
      item: {
        id: 7,
        symbol: 'sz000975',
        code: '000975',
        name: '山金国际',
        window: 30,
        asof: '2026-12-04',
        status: 'running',
        request: RULE,
        values: { pct_span: 2.1 },
        skipped: [],
      },
    })
    status.mockResolvedValue({ run: null })

    renderPage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: T.start }))

    await waitForReady(() => expect(start).toHaveBeenCalledTimes(1))
    // 第三个参数是「数据截至」，默认今天（用户 2026-12-16 第 3 条）
    expect(start).toHaveBeenCalledWith('000975', 30, new Date().toISOString().slice(0, 10))
    // 条件先出来（不等奖分）
    await waitForReady(() => expect(screen.getByText(/统计窗口/)).toBeTruthy())
    expect(document.querySelector('[data-fork-analog-rule]')).toBeTruthy()
  })

  it('回放中显示停止按钮，且有结果才出现分数与保存', async () => {
    start.mockResolvedValue({
      item: {
        id: 8,
        symbol: 'sz000975',
        code: '000975',
        name: '山金国际',
        window: 30,
        asof: '2026-12-04',
        status: 'running',
        request: RULE,
      },
    })
    status.mockResolvedValue({ run: null })
    stop.mockResolvedValue({
      run: {
        id: 8,
        symbol: 'sz000975',
        code: '000975',
        window: 30,
        status: 'stopped',
        request: RULE,
      },
    })

    renderPage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: T.start }))

    const stopButton = await screen.findByRole('button', { name: T.stop })
    expect(document.querySelector('[data-fork-analog-stop]')).toBeTruthy()
    // 还没算完：保存不可点
    const saveButton = screen.getByRole('button', { name: T.save }) as HTMLButtonElement
    expect(saveButton.disabled).toBe(true)

    await user.click(stopButton)
    await waitForReady(() => expect(stop).toHaveBeenCalledWith(8))
  })

  it('算完后显示六个数，保存只在 done 后可用', async () => {
    start.mockResolvedValue({
      item: {
        id: 9,
        symbol: 'sz000975',
        code: '000975',
        window: 30,
        status: 'done',
        request: RULE,
        score: 32.5,
        win_rate: 0.62,
        avg_win: 0.11,
        avg_loss: 0.08,
        expectancy: 0.0325,
        signals: 812,
      },
    })
    save.mockResolvedValue({ name: '000975_20261204' })

    renderPage()
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: T.start }))

    await waitForReady(() => expect(screen.getByText('32.5')).toBeTruthy())
    expect(screen.getByText('62.0%')).toBeTruthy()
    expect(screen.getByText('812')).toBeTruthy()

    const saveButton = screen.getByRole('button', { name: T.save }) as HTMLButtonElement
    expect(saveButton.disabled).toBe(false)
    await user.click(saveButton)
    await waitForReady(() => expect(save).toHaveBeenCalledWith(9))
    await waitForReady(() => expect(screen.getByText(T.saved('000975_20261204'))).toBeTruthy())
  })

  it('代号只显示纯数字：sz301439 显示成 301439（用户 2026-12-18 第 1 条）', async () => {
    status.mockResolvedValue({
      run: {
        id: 12,
        symbol: 'sz301439',
        code: '301439',
        name: '泓淋电力',
        window: 30,
        asof: '2026-12-17',
        status: 'done',
        request: RULE,
      },
    })
    renderPage()
    await waitForReady(() => expect(document.querySelector('[data-fork-analog-code]')).toBeTruthy())
    const pill = document.querySelector('[data-fork-analog-code]') as HTMLElement
    expect(pill.textContent?.trim()).toBe('301439')
    expect(pill.textContent).not.toMatch(/sz/i)
  })

  it('相似K线用 K 线形态（实体/上影/下影）代替换手，不是换手列（用户 2026-12-18 第 3 条）', async () => {
    expect(T.similarHint).toContain('形态')
    expect(T.similarHint).not.toContain('换手')
    expect(T.similarShape).toBe('K线形态')

    status.mockResolvedValue({
      run: {
        id: 13,
        symbol: 'sz301439',
        code: '301439',
        name: '泓淋电力',
        window: 30,
        asof: '2026-12-17',
        status: 'done',
        request: RULE,
        result: {
          similar: [
            {
              symbol: 'sh600001',
              code: '600001',
              name: '某股',
              date: '2025-04-18',
              sim: 0.97,
              price: [0, 1, 2, 1.5, 3, 4, 5, 4.5, 6, 7],
              volume: [1, 1.2, 1.4, 1.3, 1.8, 2, 2.1, 2, 2.4, 2.6],
              body: [0.4, -0.3, 0.2, 0.05, 0.5, -0.2, 0.3, 0.1, -0.4, 0.25],
              upper: [0.3, 0.4, 0.5, 0.7, 0.2, 0.3, 0.4, 0.5, 0.4, 0.3],
              lower: [0.3, 0.3, 0.3, 0.25, 0.3, 0.5, 0.3, 0.4, 0.2, 0.45],
            },
          ],
          similar_curve: {
            date: '2026-12-17',
            start: '2026-12-04',
            price: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
            volume: [1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
            body: [0.3, 0.2, -0.1, 0.05, 0.4, 0.2, 0.3, 0.1, -0.2, 0.25],
            upper: [0.4, 0.3, 0.4, 0.6, 0.3, 0.4, 0.3, 0.5, 0.4, 0.35],
            lower: [0.3, 0.5, 0.5, 0.35, 0.3, 0.4, 0.4, 0.4, 0.4, 0.4],
          },
        },
      },
    })
    renderPage()
    await waitForReady(() => expect(document.querySelector('[data-fork-analog-similar]')).toBeTruthy())
    // 表头写 K线形态，不再是换手
    expect(document.querySelector('[data-fork-analog-similar]')?.textContent).toContain(T.similarShape)
    // 蜡烛图（带 title 提示十字星数）存在
    const glyph = document.querySelector('[data-fork-analog-candles]')
    expect(glyph).toBeTruthy()
    expect(glyph?.querySelector('title')?.textContent).toContain('十字星')
    // 每行仍是三张小图：价格、量、形态（蜡烛）
    const row = document.querySelector('[data-fork-analog-similar-row]') as HTMLElement
    expect(row.querySelectorAll('svg').length).toBe(3)
  })

  it('「样本 N」的说明不再把它叫成「信号」（用户 2026-12-18 第 2 条）', async () => {
    expect(T.scoreHint).toContain(T.signals)
    expect(T.scoreHint).not.toContain('信号 =')
  })
})
