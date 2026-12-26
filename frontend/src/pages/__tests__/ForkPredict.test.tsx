/**
 * 「模型预测」两个入口（/predict 列表页 + /predict/:code 详情页）。
 *
 * 接口全部 mock —— 真实取数在服务端测过（``tests/test_fork_predict.py``，
 * 包括表不存在、北交所、名次顺序、曲线正序）。这里钉的是页面会坏的地方：
 * - 列表按名次渲染；顶部切换条与「股票推荐」「回踩买点」同一个（三 tab，当前页 aria-current）；
 * - 左栏「有清单的交易日」，点一条切右边；
 * - 点代码/名称是**弹窗**（不再是 target=_blank 的新窗口链接）；
 * - 没有预测时是「尚未生成」而不是一个红色报错；
 * - 详情把「名次 / 全市场只数 / 分位」写清楚，逐日表**最新在上**（曲线是最旧在左）；
 * - 诚实提示必须出现（这是「参考之一」不是建议）。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ForkPredictPage, { PREDICT_TEXTS_ZH as T, formatAmount } from '../ForkPredict'
import ForkPredictDetailPage from '../ForkPredictDetail'

const getDates = vi.fn()
const getDaily = vi.fn()
const getStock = vi.fn()
const run = vi.fn()

vi.mock('@/lib/predict-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/predict-api')>('@/lib/predict-api')
  return {
    ...actual,
    getPredictDates: (...args: unknown[]) => getDates(...args),
    getPredictDaily: (...args: unknown[]) => getDaily(...args),
    getPredictStock: (...args: unknown[]) => getStock(...args),
    runPredict: (...args: unknown[]) => run(...args),
  }
})

// 点名称打开的是统一详情窗（StockInsightModal），内容块会拉一堆接口，换成带标记的桩
vi.mock('@panwatch/biz-ui/components/stock-insight-modal', () => ({
  default: (props: { open: boolean; symbol: string }) =>
    props.open ? <div data-fork-insight-stub={props.symbol} /> : null,
}))

const dailyRows = {
  available: true,
  trade_date: '2026-11-24',
  total: 4991,
  model_version: 'pred_head_20261124-1458',
  scored_at: '2026-11-24 15:42:32',
  items: [
    { rank_no: 1, code: '688630', name: '芯碁微装', pct: 100, amt_med20: 1.689508170e9 },
    { rank_no: 2, code: '688519', name: '南亚新材', pct: 99.98, amt_med20: 1.5e9 },
  ],
}

const detail = {
  code: '688630',
  name: '芯碁微装',
  trade_date: '2026-11-24',
  rank_no: 1,
  universe: 4991,
  pct: 100,
  amt_med20: 1.68950817e9,
  model_version: 'pred_head_20261124-1458',
  scored_at: '2026-11-24 15:42:32',
  history: [
    { trade_date: '2026-11-21', rank_no: 1200, pct: 75 },
    { trade_date: '2026-11-24', rank_no: 1, pct: 100 },
  ],
  model: { version: 'v', n_features: 73 },
}

function renderList() {
  return render(
    <MemoryRouter initialEntries={['/predict']}>
      <Routes>
        <Route path="/predict" element={<ForkPredictPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

function renderDetail(code = '688630') {
  return render(
    <MemoryRouter initialEntries={[`/predict/${code}`]}>
      <Routes>
        <Route path="/predict/:code" element={<ForkPredictDetailPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

describe('模型预测列表页', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getDates.mockResolvedValue({
      available: true,
      dates: [{ trade_date: '2026-11-24', count: 4991, model_version: 'v' }],
      latest: '2026-11-24',
      model: { version: 'pred_head_20261124-1458', n_features: 73 },
    })
    getDaily.mockResolvedValue(dailyRows)
    getStock.mockResolvedValue(detail)
    run.mockResolvedValue({ date: '2026-11-24', started: true, pid: 123 })
  })

  it('顶部切换条与「股票推荐」「回踩买点」同一个：三个 tab，当前页 aria-current', async () => {
    renderList()
    await waitForReady(() => expect(document.querySelector('[data-predict-row]')).toBeTruthy())
    expect(document.querySelector('a[data-fork-daily-tab="pick"]')?.getAttribute('href')).toBe('/pick')
    expect(document.querySelector('a[data-fork-daily-tab="pullback"]')?.getAttribute('href')).toBe('/pullback')
    expect(document.querySelector('a[data-fork-daily-tab="predict"]')?.getAttribute('href')).toBe('/predict')
    expect(document.querySelector('a[data-fork-daily-tab="predict"]')?.getAttribute('aria-current')).toBe('page')
    expect(document.querySelector('a[data-fork-daily-tab="pick"]')?.getAttribute('aria-current')).toBeNull()
  })

  it('左栏列有清单的交易日，点一条切右边那天的表', async () => {
    getDates.mockResolvedValue({
      available: true,
      dates: [
        { trade_date: '2026-11-24', count: 4991 },
        { trade_date: '2026-11-21', count: 4900 },
      ],
      latest: '2026-11-24',
      model: { version: 'v', n_features: 73 },
    })
    renderList()
    await waitForReady(() => expect(screen.getByText(T.datesTitle(2))).toBeTruthy())
    expect(document.querySelector('[data-predict-date="2026-11-24"]')).toBeTruthy()
    expect(document.querySelector('[data-predict-date="2026-11-21"]')).toBeTruthy()

    await userEvent.click(document.querySelector('[data-predict-date="2026-11-21"]') as HTMLElement)
    await waitForReady(() => expect(getDaily).toHaveBeenCalledWith('2026-11-21', 500, 0))
  })

  it('「立即生成」触发一次推理（调用 runPredict），按钮文案不是「刷新」', async () => {
    renderList()
    await waitForReady(() => expect(document.querySelector('[data-predict-row]')).toBeTruthy())
    const button = document.querySelector('[data-predict-generate-button]') as HTMLElement
    expect(button.textContent).toContain(T.generate)
    await userEvent.click(button)
    await waitForReady(() => expect(run).toHaveBeenCalledWith('2026-11-24'))
  })

  it('按名次渲染；点名称开统一详情窗，点分位开预测详情窗（都不是新窗口链接）', async () => {
    renderList()
    await waitForReady(() => expect(screen.getByText('芯碁微装')).toBeTruthy())
    // 不再有指向 /predict/688630 的链接
    expect(document.querySelector('a[href="/predict/688630"]')).toBeNull()
    // 名次在第一行、分位照原值
    expect(screen.getByText('99.98')).toBeTruthy()
    expect(screen.getByText('16.90 亿')).toBeTruthy()

    // 点名称 → 统一详情窗（StockInsightModal），不弹预测详情窗
    await userEvent.click(document.querySelector('[data-predict-open="688630"]') as HTMLElement)
    await waitForReady(() => expect(document.querySelector('[data-fork-insight-stub="688630"]')).toBeTruthy())
    expect(document.querySelector('[data-predict-dialog="1"]')).toBeNull()

    // 点分位 → 预测详情窗（共用内容块：分位曲线 + 逐日表）
    await userEvent.click(document.querySelector('[data-predict-pct-open="688630"]') as HTMLElement)
    await waitForReady(() => expect(getStock).toHaveBeenCalledWith('688630'))
    await waitForReady(() => expect(document.querySelector('[data-predict-dialog="1"]')).toBeTruthy())
    await waitForReady(() => expect(document.querySelector('[data-predict-curve="1"]')).toBeTruthy())
  })

  it('诚实提示与总数一定在页面上', async () => {
    renderList()
    await waitForReady(() => expect(screen.getByText('芯碁微装')).toBeTruthy())
    // 总数可能出现在两处（统计行 + 「只列前 N 名」提示），只要都在就通过
    expect(screen.getAllByText(/共 4991 只/).length).toBeGreaterThan(0)
    expect(screen.getByText(/整体排序不成立/)).toBeTruthy()
  })

  it('没有预测时写「尚未生成」，不是报错', async () => {
    getDates.mockResolvedValue({ available: false, dates: [], latest: null, model: null })
    getDaily.mockResolvedValue({ available: false, trade_date: null, total: 0, items: [] })
    renderList()
    await waitForReady(() => expect(screen.getAllByText(/预测尚未生成/).length).toBeGreaterThan(0))
    expect(screen.queryByText(/读取预测失败/)).toBeNull()
  })

  it('成交额格式化：亿 / 万', () => {
    expect(formatAmount(1.68950817e9)).toBe('16.90 亿')
    expect(formatAmount(3.2e5)).toBe('32 万')
    expect(formatAmount(null)).toBe('—')
  })
})

describe('模型预测详情页', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getStock.mockResolvedValue(detail)
  })

  it('名次 / 全市场只数 / 分位都写清楚', async () => {
    renderDetail()
    await waitFor(() => expect(screen.getByText('芯碁微装')).toBeTruthy())
    expect(screen.getByText(/全市场 4991 只/)).toBeTruthy()
    expect(document.querySelector('[data-predict-pct="1"]')?.textContent).toBe('100.00')
    expect(screen.getAllByText('16.90 亿').length).toBeGreaterThan(0)
  })

  it('曲线有数据点，逐日表最新在上', async () => {
    renderDetail()
    await waitFor(() => expect(screen.getByText('芯碁微装')).toBeTruthy())
    expect(document.querySelector('[data-predict-curve="1"]')).toBeTruthy()
    const dates = Array.from(document.querySelectorAll('tbody tr td:first-child')).map(
      cell => cell.textContent,
    )
    expect(dates).toEqual(['2026-11-24', '2026-11-21'])
  })

  it('没有记录时给一句人话，不是空白', async () => {
    getStock.mockRejectedValue(new Error('predict_not_found'))
    renderDetail('600519')
    await waitFor(() => expect(screen.getByText(/读取预测失败/)).toBeTruthy())
  })

  it('北交所标的：一句话说明不在股票池，且一个请求都不发', async () => {
    renderDetail('920992')
    await waitFor(() =>
      expect(screen.getByText(/北交所标的不在股票池内/)).toBeTruthy(),
    )
    expect(document.querySelector('[data-predict-excluded="1"]')).toBeTruthy()
    expect(getStock).not.toHaveBeenCalled()
  })
})
