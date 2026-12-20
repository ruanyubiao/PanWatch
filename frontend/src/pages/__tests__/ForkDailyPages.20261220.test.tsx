/**
 * 三个选股页（/pick、/pullback、/predict）2026-12-20 的统一点击口径与操作列：
 *
 * 1. 点代码 → 复制「代码 名称」；点名称 → 弹详情窗；
 * 2. 模型预测额外：点分位列也弹同一个详情窗；
 * 3. 操作列与分析页同一套（9 颗按钮全部在，北交所那两颗新窗口入口不渲染）；
 * 4. 顶部切换条居中、单独一行（wrap 一直撑满）。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ForkPickPage from '../ForkPick'
import ForkPullbackPage from '../ForkPullback'
import ForkPredictPage from '../ForkPredict'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const pickDates = vi.fn()
const pickDay = vi.fn()
const pickRun = vi.fn()
const pbDates = vi.fn()
const pbDay = vi.fn()
const pbRun = vi.fn()
const predictDates = vi.fn()
const predictDaily = vi.fn()
const predictStock = vi.fn()
const predictRun = vi.fn()
const stocksList = vi.fn()

vi.mock('@/lib/pick-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/pick-api')>('@/lib/pick-api')
  return {
    ...actual,
    getPickDates: (...a: unknown[]) => pickDates(...a),
    getPickDay: (...a: unknown[]) => pickDay(...a),
    runPick: (...a: unknown[]) => pickRun(...a),
  }
})

vi.mock('@/lib/pullback-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/pullback-api')>('@/lib/pullback-api')
  return {
    ...actual,
    getPullbackDates: (...a: unknown[]) => pbDates(...a),
    getPullbackDay: (...a: unknown[]) => pbDay(...a),
    runPullback: (...a: unknown[]) => pbRun(...a),
  }
})

vi.mock('@/lib/predict-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/predict-api')>('@/lib/predict-api')
  return {
    ...actual,
    getPredictDates: (...a: unknown[]) => predictDates(...a),
    getPredictDaily: (...a: unknown[]) => predictDaily(...a),
    getPredictStock: (...a: unknown[]) => predictStock(...a),
    runPredict: (...a: unknown[]) => predictRun(...a),
  }
})

vi.mock('@panwatch/api', async () => {
  const actual = await vi.importActual<typeof import('@panwatch/api')>('@panwatch/api')
  return {
    ...actual,
    stocksApi: { ...actual.stocksApi, list: (...a: unknown[]) => stocksList(...a) },
  }
})

// 详情弹窗只验证「开了」——内容块自己会拉一堆接口，这里换成一个带标记的桩
vi.mock('@panwatch/biz-ui/components/stock-insight-modal', () => ({
  default: (props: { open: boolean; symbol: string }) =>
    props.open ? <div data-fork-insight-stub={props.symbol} /> : null,
}))

const writeText = vi.fn()

const PICK_ITEM = {
  symbol: '600519',
  name: '贵州茅台',
  conditions: ['c1'],
  cond_count: 1,
  analog_score: 84.6,
  analog_prob: 76.7,
  analog_samples: 1569,
}

const PB_ITEM = {
  symbol: 'sh600519',
  name: '贵州茅台',
  start_date: '2026-12-10',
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

const PREDICT_ROW = {
  rank_no: 1,
  code: '688630',
  name: '芯碁微装',
  pct: 100,
  amt_med20: 1.68950817e9,
}

const PREDICT_DETAIL = {
  code: '688630',
  name: '芯碁微装',
  trade_date: '2026-11-24',
  rank_no: 1,
  universe: 4991,
  pct: 100,
  amt_med20: 1.68950817e9,
  model_version: 'v',
  scored_at: '2026-11-24 15:42:32',
  history: [],
}

function renderPredict() {
  return render(
    <MemoryRouter initialEntries={['/predict']}>
      <Routes>
        <Route path="/predict" element={<ForkPredictPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('选股三页：统一点击口径 + 完整操作列', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })
    writeText.mockResolvedValue(undefined)
    stocksList.mockResolvedValue([{ id: 1, symbol: '600519', name: '贵州茅台', market: 'CN', agents: [] }])

    pickDates.mockResolvedValue({ items: [{ pick_date: '2026-12-04', total: 1, avg_score: 61.2 }] })
    pickDay.mockResolvedValue({
      pick_date: '2026-12-04',
      items: [PICK_ITEM],
      run: { id: 1, pick_date: '2026-12-04', status: 'done' },
    })
    pickRun.mockResolvedValue({ date: '2026-12-04', started: true })

    pbDates.mockResolvedValue({ items: [{ pb_date: '2026-12-17', total: 1, avg_score: 18.3 }] })
    pbDay.mockResolvedValue({
      pb_date: '2026-12-17',
      items: [PB_ITEM],
      run: { id: 1, pb_date: '2026-12-17', status: 'done' },
    })
    pbRun.mockResolvedValue({ date: '2026-12-17', started: true })

    predictDates.mockResolvedValue({
      available: true,
      dates: [{ trade_date: '2026-11-24', count: 4991 }],
      latest: '2026-11-24',
      model: { version: 'v', n_features: 73 },
    })
    predictDaily.mockResolvedValue({
      available: true,
      trade_date: '2026-11-24',
      total: 4991,
      items: [PREDICT_ROW],
    })
    predictStock.mockResolvedValue(PREDICT_DETAIL)
    predictRun.mockResolvedValue({ date: '2026-11-24', started: true })
  })

  it('股票推荐：点代码复制「代码 名称」，点名称弹详情，操作列 9 颗都在', async () => {
    render(<ForkPickPage />)
    await waitForReady(() => expect(screen.getByText('贵州茅台')).toBeTruthy())

    // 用 fireEvent：userEvent.setup() 会替换掉 navigator.clipboard，把这里的写剪贴板桩盖住
    fireEvent.click(document.querySelector('[data-fork-copy-code="600519"]') as HTMLElement)
    await waitForReady(() => expect(writeText).toHaveBeenCalledWith('600519 贵州茅台'))

    fireEvent.click(document.querySelector('[data-fork-open-detail="600519"]') as HTMLElement)
    await waitForReady(() => expect(document.querySelector('[data-fork-insight-stub="600519"]')).toBeTruthy())

    const bar = document.querySelector('[data-fork-stock-actions]') as HTMLElement
    expect(bar).toBeTruthy()
    // 新窗口两颗粒子 + 其余入口
    expect(bar.querySelector('[data-fork-dsa2-trigger]')).toBeTruthy()
    expect(bar.querySelector('[data-fork-analog-trigger]')).toBeTruthy()
    expect(bar.querySelectorAll('button').length).toBeGreaterThanOrEqual(9)
    expect(bar.innerHTML).toContain('K线指标')
    expect(bar.innerHTML).toContain('相关资讯')
    expect(bar.innerHTML).toContain('深度分析')
    expect(bar.innerHTML).toContain('详情')
    expect(bar.innerHTML).toContain('配置监控 Agent')
  })

  it('回踩买点：点代码复制「代码 名称」，点名称弹详情，操作列完整', async () => {
    render(<ForkPullbackPage />)
    await waitForReady(() => expect(screen.getByText('贵州茅台')).toBeTruthy())

    // 用 fireEvent：userEvent.setup() 会替换掉 navigator.clipboard，把这里的写剪贴板桩盖住
    fireEvent.click(document.querySelector('[data-fork-copy-code="600519"]') as HTMLElement)
    await waitForReady(() => expect(writeText).toHaveBeenCalledWith('600519 贵州茅台'))

    fireEvent.click(document.querySelector('[data-fork-open-detail="600519"]') as HTMLElement)
    await waitForReady(() => expect(document.querySelector('[data-fork-insight-stub="600519"]')).toBeTruthy())

    const bar = document.querySelector('[data-fork-stock-actions]') as HTMLElement
    expect(bar.querySelector('[data-fork-dsa2-trigger]')).toBeTruthy()
    expect(bar.querySelector('[data-fork-analog-trigger]')).toBeTruthy()
    expect(bar.querySelectorAll('button').length).toBeGreaterThanOrEqual(9)
  })

  it('模型预测：点代码复制，点名称与点分位都弹同一个详情窗，表格有操作列', async () => {
    renderPredict()
    await waitForReady(() => expect(screen.getByText('芯碁微装')).toBeTruthy())
    expect(screen.getByText('操作')).toBeTruthy()

    fireEvent.click(document.querySelector('[data-fork-copy-code="688630"]') as HTMLElement)
    await waitForReady(() => expect(writeText).toHaveBeenCalledWith('688630 芯碁微装'))

    // 点名称弹详情
    fireEvent.click(document.querySelector('[data-predict-open="688630"]') as HTMLElement)
    await waitForReady(() => expect(document.querySelector('[data-predict-dialog="1"]')).toBeTruthy())
    expect(predictStock).toHaveBeenCalledWith('688630')

    // 关掉再点分位，弹的还是同一个详情窗
    fireEvent.keyDown(document.activeElement || document.body, { key: 'Escape' })
    await waitForReady(() => expect(document.querySelector('[data-predict-dialog="1"]')).toBeNull())
    fireEvent.click(document.querySelector('[data-predict-pct-open="688630"]') as HTMLElement)
    await waitForReady(() => expect(document.querySelector('[data-predict-dialog="1"]')).toBeTruthy())

    const bar = document.querySelector('[data-fork-stock-actions]') as HTMLElement
    expect(bar).toBeTruthy()
    expect(bar.querySelector('[data-fork-dsa2-trigger]')).toBeTruthy()
    expect(bar.querySelector('[data-fork-analog-trigger]')).toBeTruthy()
    expect(bar.querySelectorAll('button').length).toBeGreaterThanOrEqual(9)
  })

  it('切换条居中、单独一行（外面有撑满宽度的 wrap）', async () => {
    render(<ForkPickPage />)
    await waitForReady(() => expect(screen.getByText('贵州茅台')).toBeTruthy())
    const wrap = document.querySelector('[data-fork-daily-tabs-wrap]') as HTMLElement
    expect(wrap).toBeTruthy()
    expect(wrap.className).toContain('justify-center')
    expect(wrap.className).toContain('w-full')
  })
})
