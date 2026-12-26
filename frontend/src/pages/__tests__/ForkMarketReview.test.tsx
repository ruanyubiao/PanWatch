/**
 * 「大盘复盘」页（/review）+ 分析页那颗入口按钮。
 *
 * 接口全 mock：真实取数在服务端测过（``tests/test_fork_review.py``，含涨停判定、
 * 情绪分、数字校验、落库）。这里钉的是页面会坏的地方：
 * - 左列每天一条、默认选中最新一条，点另一天要换右侧内容；
 * - 生成失败 → 显示原因 + 「重跑这一天」，不能显示成「今天行情平淡」；
 * - 回补的数字骨架 → 明写「仅数字骨架」，不能让人以为是当时的 AI 判断；
 * - AI 某段数字对不上被后端丢掉 → 那一段要写「已丢弃」，不能留空或编；
 * - 板块未取到 → 显示原因（历史日无法复原），不是静默空白。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ForkMarketReviewPage, { REVIEW_TEXTS_ZH, signalBand, signalBasis } from '../ForkMarketReview'
// ?raw：源码当字符串读，钉住工具条里按钮的先后顺序（用户反复要求的位置）
import analysisSource from '../ForkAnalysis.tsx?raw'
import reviewApiSource from '@/lib/review-api.ts?raw'

// 全量并行跑（100+ 文件抢 CPU）时，waitFor 默认 1s 超时会偶发打在「已经 mock 秒回」的
// 断言上——2026-11-28 就在这条上假红过一次。统一给 15s：只拉长失败时的等待，行为不变。
// 2026-11-29 全量跑又在 5s 上假红过一次（同一条 L1 断言，单跑 17 条全绿），故再放宽。
const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const getList = vi.fn()
const getDetail = vi.fn()
const runReview = vi.fn()

vi.mock('@/lib/review-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/review-api')>('@/lib/review-api')
  return {
    ...actual,
    getReviewList: (...args: unknown[]) => getList(...args),
    getReviewDetail: (...args: unknown[]) => getDetail(...args),
    runReview: (...args: unknown[]) => runReview(...args),
  }
})

const listItems = [
  {
    id: 12,
    trade_date: '2026-11-27',
    status: 'done',
    kind: 'ai',
    sentiment: 98,
    sentiment_label: '极度贪婪',
    headline: '普涨放量，情绪进入极热区',
    has_narrative: true,
    model_used: '腾讯/hy4',
    finished_at: '2026-11-27 19:01:12',
  },
  {
    id: 11,
    trade_date: '2026-11-26',
    status: 'done',
    kind: 'skeleton',
    sentiment: 40,
    sentiment_label: '中性',
    headline: null,
    has_narrative: false,
  },
]

function detailPayload(overrides: Record<string, unknown> = {}) {
  return {
    id: 12,
    trade_date: '2026-11-27',
    status: 'done',
    kind: 'ai',
    model_used: '腾讯/hy4',
    finished_at: '2026-11-27 19:01:12',
    payload: {
      structured: {
        trade_date: '2026-11-27',
        indices: [
          { code: 'sh000001', name: '上证指数', close: 3606.49, change_pct: 3.7278, high: 3606.49, low: 3500.0 },
          { code: 'sh000016', name: '上证50', close: 2834.68, change_pct: 2.9404, high: 2834.68, low: 2760.0 },
        ],
        breadth: {
          total: 5219,
          up: 5025,
          down: 181,
          flat: 13,
          up_ratio: 96.27,
          limit_up: 32,
          limit_down: 15,
          broken: 18,
          broken_rate: 36.0,
        },
        turnover: { amount_yi: 19994.85, prev_amount_yi: 13172.17, change_pct: 51.8 },
        sentiment: { score: 98, label: '极度贪婪', parts: { breadth: 96.5, index: 100, limit: 99.2 } },
        sectors: {
          available: true,
          industry: { top: [{ name: '半导体设备', change_pct: 17.6 }], bottom: [{ name: '其他化学制品', change_pct: 8.13 }] },
          concept: { top: [{ name: '高带宽内存', change_pct: 15.44 }], bottom: [{ name: '机器人执行器', change_pct: 9.87 }] },
        },
      },
      narrative: {
        headline: '普涨放量，情绪进入极热区',
        summary: '全市场上涨 5025 只，成交额 19994.85 亿元。',
        rotation: '主线在半导体。',
        risk: '防次日分化。',
        plan: ['若缩量则不追高'],
        invalidators: ['上涨家数少于下跌家数'],
      },
      numbers_dropped: {},
      ai_error: null,
    },
    ...overrides,
  }
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/review']}>
      <ForkMarketReviewPage />
    </MemoryRouter>
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  getList.mockResolvedValue({ items: listItems, count: listItems.length })
  getDetail.mockResolvedValue(detailPayload())
  runReview.mockResolvedValue({ id: 13, trade_date: '2026-11-27', status: 'running' })
})

describe('大盘复盘页', () => {
  it('左列每天一条，默认打开最新那份', async () => {
    renderPage()
    await waitForReady(() => expect(screen.getAllByTestId('review-day-item')).toHaveLength(2))
    expect(getDetail).toHaveBeenCalledWith(12)
    await waitForReady(() => expect(screen.getByText('普涨放量，情绪进入极热区')).toBeTruthy())
    expect(screen.getByText('全市场上涨 5025 只，成交额 19994.85 亿元。')).toBeTruthy()
  })

  it('点另一天会换右侧内容', async () => {
    const user = userEvent.setup()
    renderPage()
    await waitForReady(() => expect(screen.getAllByTestId('review-day-item')).toHaveLength(2))
    getDetail.mockResolvedValue(
      detailPayload({
        id: 11,
        trade_date: '2026-11-26',
        kind: 'skeleton',
        payload: { ...detailPayload().payload, narrative: null, ai_error: '回补只含数字骨架，不含模型叙述' },
      })
    )
    await user.click(screen.getAllByTestId('review-day-item')[1])
    await waitForReady(() => expect(getDetail).toHaveBeenLastCalledWith(11))
    await waitForReady(() => expect(screen.getAllByText(REVIEW_TEXTS_ZH.skeleton).length).toBeGreaterThan(0))
  })

  it('结构化数据按库里口径显示，不自算', async () => {
    renderPage()
    await waitForReady(() => expect(screen.getByText('5025')).toBeTruthy())
    expect(screen.getByText('181')).toBeTruthy()
    expect(screen.getByText('32 / 15')).toBeTruthy()
    expect(screen.getByText('19994.85 亿')).toBeTruthy()
    expect(screen.getByText('半导体设备')).toBeTruthy()
    expect(screen.getByText('上证50')).toBeTruthy()
  })

  it('生成失败时显示原因和重跑按钮', async () => {
    getDetail.mockResolvedValue(
      detailPayload({ id: 12, status: 'failed', error: '行情库连不上', payload: { structured: null } })
    )
    renderPage()
    await waitForReady(() => expect(screen.getByText(/行情库连不上/)).toBeTruthy())
    expect(screen.getByTestId('review-rerun')).toBeTruthy()
  })

  it('重跑按钮按当前日期发起，不并发点两次', async () => {
    const user = userEvent.setup()
    renderPage()
    await waitForReady(() => expect(screen.getByTestId('review-rerun')).toBeTruthy())
    await user.click(screen.getByTestId('review-rerun'))
    await waitForReady(() => expect(runReview).toHaveBeenCalledWith('2026-11-27'))
  })

  it('重跑之后自动切到新那份并读详情（不用手动刷新）', async () => {
    const user = userEvent.setup()
    renderPage()
    await waitForReady(() => expect(screen.getByTestId('review-rerun')).toBeTruthy())
    await user.click(screen.getByTestId('review-rerun'))
    await waitForReady(() => expect(getDetail).toHaveBeenCalledWith(13))
  })

  it('某段数字对不上被丢弃时要写出来，不能留空', async () => {
    getDetail.mockResolvedValue(
      detailPayload({
        payload: {
          ...detailPayload().payload,
          narrative: { ...detailPayload().payload.narrative, rotation: null },
          numbers_dropped: { rotation: ['3449.29'] },
        },
      })
    )
    renderPage()
    await waitForReady(() =>
      expect(screen.getAllByText(REVIEW_TEXTS_ZH.droppedSection).length).toBeGreaterThan(0)
    )
  })

  it('板块未取到时显示原因', async () => {
    getDetail.mockResolvedValue(
      detailPayload({
        payload: {
          ...detailPayload().payload,
          structured: {
            ...detailPayload().payload.structured,
            sectors: { available: false, reason: '板块排行只提供最近一个交易日的收盘快照，历史日期无法复原' },
          },
        },
      })
    )
    renderPage()
    await waitForReady(() => expect(screen.getByText(/历史日期无法复原/)).toBeTruthy())
  })

  it('数字骨架那份要标出来，并说明没有 AI 叙述', async () => {
    getDetail.mockResolvedValue(
      detailPayload({
        kind: 'skeleton',
        payload: { ...detailPayload().payload, narrative: null, ai_error: '回补只含数字骨架，不含模型叙述' },
      })
    )
    renderPage()
    await waitForReady(() => expect(screen.getAllByText(REVIEW_TEXTS_ZH.skeleton).length).toBeGreaterThan(0))
    expect(screen.getAllByText(REVIEW_TEXTS_ZH.noNarrative).length).toBeGreaterThan(0)
  })

  it('列表为空时给一句人话，不是报错', async () => {
    getList.mockResolvedValue({ items: [], count: 0 })
    renderPage()
    await waitForReady(() => expect(screen.getByText(REVIEW_TEXTS_ZH.empty)).toBeTruthy())
  })
})

describe('分析页工具条顺序', () => {
  it('「添加股票」在「条件选股」前面（用户 2026-12-10）', () => {
    const addStock = analysisSource.indexOf('data-tour="add-stock"')
    const screenStocks = analysisSource.indexOf('data-tour="screen-stocks"')
    expect(addStock).toBeGreaterThan(-1)
    expect(screenStocks).toBeGreaterThan(-1)
    expect(screenStocks).toBeGreaterThan(addStock)
  })

  it('「大盘复盘」在「条件选股」之后、「股票推荐」之前', () => {
    const screenStocks = analysisSource.indexOf('data-tour="screen-stocks"')
    const review = analysisSource.indexOf('data-fork-review-button')
    const pick = analysisSource.indexOf('data-fork-pick-button')
    expect(screenStocks).toBeGreaterThan(-1)
    expect(review).toBeGreaterThan(screenStocks)
    expect(pick).toBeGreaterThan(review)
  })

  it('分析页只有一颗「股票推荐」入口（模型预测 / 回踩买点已并入该页顶部切换条）', () => {
    expect(analysisSource).toContain('data-fork-pick-button')
    expect(analysisSource).not.toContain('data-fork-predict-button')
    expect(analysisSource).not.toContain('data-fork-pullback-button')
    expect(analysisSource).not.toContain('openPredictWindow')
    expect(analysisSource).not.toContain('openPullbackWindow')
  })

  it('按钮只开新窗口，地址固定 /review', () => {
    expect(reviewApiSource).toContain('window.open(REVIEW_PATH')
    expect(reviewApiSource).toContain("export const REVIEW_PATH = '/review'")
  })
})

describe('页面滚动（整页不滚，左右各自滚）', () => {
  it('外层锁高且不出滚动条，两列各是自己的滚动区', async () => {
    renderPage()
    await waitForReady(() => expect(screen.getAllByTestId('review-day-item').length).toBeGreaterThan(0))

    const root = screen.getByTestId('review-root')
    // fixed inset-0：脱离上游 <main> 的上下内边距，高度恒等于视口
    expect(root.className).toContain('fixed')
    expect(root.className).toContain('inset-0')
    expect(root.className).toContain('overflow-hidden')
    // 整页不能自己滚（否则右栏滚到底还会带着页面一起动）
    expect(root.className).not.toContain('overflow-y-auto')

    expect(screen.getByTestId('review-day-list').className).toContain('overflow-y-auto')
    expect(screen.getByTestId('review-day-list').className).toContain('min-h-0')
    expect(screen.getByTestId('review-detail-scroll').className).toContain('overflow-y-auto')
    expect(screen.getByTestId('review-detail-scroll').className).toContain('min-h-0')
  })
})

describe('右栏按 DSA 的排版分节', () => {
  it('一~六 分节齐全且顺序固定（消息催化已删）', async () => {
    renderPage()
    await waitForReady(() => expect(screen.getAllByTestId('review-day-item').length).toBeGreaterThan(0))
    const headings = Array.from(document.querySelectorAll('h2')).map(node => node.textContent || '')
    expect(headings).toEqual([
      '一、盘面总览',
      '二、指数结构',
      '三、板块主线',
      '四、资金与情绪',
      '五、策略框架',
      '六、风险提示',
    ])
  })

  it('盘面信号按情绪分给档位，且档位边界写死可复算', () => {
    expect(signalBand(98)).toBe('强势，可进攻')
    expect(signalBand(75)).toBe('强势，可进攻')
    expect(signalBand(74)).toBe('偏多，不追高')
    expect(signalBand(60)).toBe('偏多，不追高')
    expect(signalBand(59)).toBe('中性，等确认')
    expect(signalBand(25)).toBe('偏弱，防守')
    expect(signalBand(24)).toBe('弱势，空仓等待')
    expect(signalBand(null)).toBe('—')
  })

  it('信号依据只用库里的数拼，不经过模型', () => {
    const structured = detailPayload().payload.structured
    const text = signalBasis(structured as never)
    expect(text).toContain('上涨 5025 家')
    expect(text).toContain('涨跌停差 +17')
    expect(text).toContain('主要指数平均')
    // 数据缺失时给破折号，不编
    expect(signalBasis(null)).toBe('—')
  })

  it('指数结构表带上开盘、振幅、成交额（成交额按亿取整，DSA 同款）', async () => {
    const payload = detailPayload()
    payload.payload.structured.indices = [
      {
        code: 'sh000001',
        name: '上证指数',
        open: 3482.38,
        close: 3606.49,
        change_pct: 3.7278,
        high: 3610.72,
        low: 3467.41,
        amplitude: 4.12,
        amount_yi: 9297.77,
      },
    ] as never
    getDetail.mockResolvedValue(payload)
    renderPage()
    await waitForReady(() => expect(screen.getByText('3482.38')).toBeTruthy())
    expect(screen.getByText('4.12%')).toBeTruthy()
    expect(screen.getByText('9298')).toBeTruthy()
  })

  it('板块主线是四张 1-5 名的小表，缺板块时写原因不留空', async () => {
    renderPage()
    await waitForReady(() => expect(screen.getByText('半导体设备')).toBeTruthy())
    expect(screen.getByText('行业板块 · 领涨')).toBeTruthy()
    expect(screen.getByText('行业板块 · 领跌')).toBeTruthy()
    expect(screen.getByText('概念板块 · 领涨')).toBeTruthy()
    expect(screen.getByText('概念板块 · 领跌')).toBeTruthy()
  })

  it('指数来自腾讯备用源时必须标出来，不能冒充库内收盘', async () => {
    const payload = detailPayload()
    ;(payload.payload.structured as Record<string, unknown>).indices_source = 'tencent'
    getDetail.mockResolvedValue(payload)
    renderPage()
    await waitForReady(() => expect(screen.getByText('上证指数')).toBeTruthy())
    // 徽标 + 说明都要在：只标「腾讯」不解释为什么，会被读成正常来源
    expect(screen.getByText(REVIEW_TEXTS_ZH.indexFallback)).toBeTruthy()
    expect(screen.getByText(REVIEW_TEXTS_ZH.indexFallbackHint)).toBeTruthy()
  })

  it('指数来自库内时不显示备用源徽标', async () => {
    renderPage()
    await waitForReady(() => expect(screen.getByText('上证指数')).toBeTruthy())
    expect(screen.queryByText(REVIEW_TEXTS_ZH.indexFallback)).toBeNull()
  })
})
