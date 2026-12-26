/**
 * 「历史条件」页（/explore）—— 只剩历史条件（用户 2026-12-02 第 1 条）。
 *
 * 结构变化：原来的「条件搜索」tab 已经搬进条件选股弹窗的最后一个 tab，所以这一页
 * 不再有 tab 切换、不再有开始/停止搜索、也没有状态刷新按钮。这里钉住的是：
 * - 标题就是「历史条件」，页面上没有任何 tab；
 * - 表头统一格式（胜率 P / 平均盈利 W / 平均亏损 L / 期望 E / 分数 S / 样本 N）；
 * - 结果列是「合格 / 无效」，合格绿色；
 * - 每行一个「保存」按钮，只调一次接口，随后变「已保存」且禁用；
 * - 保存失败把原因显示出来，不静默吞掉；
 * - 分页条与分析页同一套组件。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ForkExplorePage, { EXPLORE_TEXTS_ZH as T } from '../ForkExplore'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const getHistory = vi.fn()
const saveHistory = vi.fn()
const listPresets = vi.fn()

vi.mock('@/lib/explore-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/explore-api')>('@/lib/explore-api')
  return {
    ...actual,
    getExploreHistory: (...args: unknown[]) => getHistory(...args),
    saveExploreHistory: (...args: unknown[]) => saveHistory(...args),
  }
})

vi.mock('@/lib/screen-presets', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-presets')>('@/lib/screen-presets')
  return { ...actual, listPresets: (...args: unknown[]) => listPresets(...args) }
})

const historyPage = {
  page: 1,
  size: 20,
  total: 2,
  items: [
    {
      id: 9, session_id: 1, name: 'p11030829-v3', parent: 'p11030829',
      op: '阈值 min: 1 → 1.5', score: 201.7, prob: 87.8, avg_win: 24.27,
      avg_loss: 9.28, expectancy: 20.17, n_signals: 736, kept: true,
      reason: '合格：三条门槛全过', created_at: '2026-12-01 10:02:11',
      // 规则 JSON + 执行口径：名字列 tooltip = 规则预览（用户 2026-12-03）
      rule: {
        type: 'group', id: 'g', operator: 'AND',
        children: [
          { type: 'condition', id: 'c1', name: 'consecutive_bullish', params: { start: 1, days: 4 } },
        ],
      },
      trading_days: 30, markets: ['sh', 'sz', 'cyb', 'kcb'], include_st: false,
    },
    {
      id: 8, session_id: 1, name: 'p11030829-v2', parent: 'p11030829',
      op: '加条件 market_cap', score: 12.3, prob: 55.1, avg_win: 9.1,
      avg_loss: 8.4, expectancy: 1.23, n_signals: 410, kept: false,
      reason: '无效（三条门槛未全过）', created_at: '2026-12-01 09:56:00',
    },
  ],
}

beforeEach(() => {
  getHistory.mockReset().mockResolvedValue(historyPage)
  saveHistory.mockReset().mockResolvedValue({ name: 'p11030829-v3', score: 201.7 })
  listPresets.mockReset().mockResolvedValue([])
})

async function renderPage() {
  const view = render(<ForkExplorePage />)
  await waitForReady(() => expect(getHistory).toHaveBeenCalled())
  return view
}

describe('历史条件页', () => {
  it('标题是「历史条件」，没有 tab、没有开始搜索、没有刷新', async () => {
    await renderPage()
    expect(screen.getByText(T.title)).toBeTruthy()
    expect(screen.queryByRole('tab')).toBeNull()
    expect(screen.queryByText(T.start)).toBeNull()
    expect(screen.queryByText(T.tabSearch)).toBeNull()
    expect(screen.queryByText('刷新')).toBeNull()
  })

  it('表头统一：胜率 P / 平均盈利 W / 平均亏损 L / 期望 E / 分数 S / 样本 N', async () => {
    await renderPage()
    for (const key of ['prob', 'win', 'loss', 'expect', 'score', 'samples'] as const) {
      expect(screen.getByText(T.columns[key])).toBeTruthy()
    }
    expect(screen.getByText('胜率 P')).toBeTruthy()
    expect(screen.getByText('平均盈利 W')).toBeTruthy()
    expect(screen.getByText('平均亏损 L')).toBeTruthy()
    expect(screen.getByText('期望 E')).toBeTruthy()
    expect(screen.getByText('分数 S')).toBeTruthy()
    expect(screen.getByText('样本 N')).toBeTruthy()
  })

  it('结果列是「合格 / 无效」，不再出现「保留 / 淘汰」', async () => {
    await renderPage()
    expect(await screen.findByText('p11030829-v3')).toBeTruthy()
    expect(screen.getByText(T.keptTag)).toBeTruthy()
    expect(screen.getByText(T.rejectedTag)).toBeTruthy()
    expect(screen.queryByText('淘汰')).toBeNull()
  })

  it('「操作」列在：点保存只调一次接口，随后按钮变「已保存」并禁用', async () => {
    const user = userEvent.setup()
    await renderPage()
    expect(screen.getByText(T.columns.action)).toBeTruthy()
    const buttons = Array.from(
      document.querySelectorAll('[data-fork-explore-save]'),
    ) as HTMLButtonElement[]
    expect(buttons).toHaveLength(2)
    await user.click(buttons[0])
    await waitForReady(() => expect(saveHistory).toHaveBeenCalledWith(9))
    await waitForReady(() => expect(buttons[0].textContent).toBe(T.saved))
    expect(buttons[0].disabled).toBe(true)
    // 另一条这时还能点（单飞，不是永久禁用）
    expect(buttons[1].disabled).toBe(false)
  })

  it('保存失败时显示原因，不静默吞掉', async () => {
    const user = userEvent.setup()
    saveHistory.mockRejectedValue(new Error('已存在同名条件「p11030829-v3」'))
    await renderPage()
    const button = document.querySelector('[data-fork-explore-save]') as HTMLButtonElement
    await user.click(button)
    await waitForReady(() =>
      expect(
        document.querySelector('[data-fork-explore-save-error="1"]')?.textContent,
      ).toContain('已存在同名条件'),
    )
  })

  it('分页条在（共 N 条 + 翻页按钮）', async () => {
    await renderPage()
    expect(screen.getByText(/共 2 条/)).toBeTruthy()
  })

  it('表头可排序：点「分数 S」先按降序请求，再点升序，第三下取消（回默认）', async () => {
    const user = userEvent.setup()
    await renderPage()
    expect(getHistory).toHaveBeenLastCalledWith(1, 20, null, 'desc')

    const scoreHeader = document.querySelector('[data-fork-explore-sort="score"]') as HTMLButtonElement
    expect(scoreHeader).toBeTruthy()

    await user.click(scoreHeader)
    await waitForReady(() => expect(getHistory).toHaveBeenLastCalledWith(1, 20, 'score', 'desc'))

    await user.click(scoreHeader)
    await waitForReady(() => expect(getHistory).toHaveBeenLastCalledWith(1, 20, 'score', 'asc'))

    await user.click(scoreHeader)
    await waitForReady(() => expect(getHistory).toHaveBeenLastCalledWith(1, 20, null, 'desc'))
  })

  it('换列排序回到第 1 页，并且同一时刻只排一列', async () => {
    const user = userEvent.setup()
    await renderPage()
    const score = document.querySelector('[data-fork-explore-sort="score"]') as HTMLButtonElement
    const prob = document.querySelector('[data-fork-explore-sort="prob"]') as HTMLButtonElement
    await user.click(score)
    await waitForReady(() => expect(getHistory).toHaveBeenLastCalledWith(1, 20, 'score', 'desc'))
    await user.click(prob)
    await waitForReady(() => expect(getHistory).toHaveBeenLastCalledWith(1, 20, 'prob', 'desc'))
    // 只有概率那一列表头是激活态
    expect(prob.closest('th')?.getAttribute('aria-sort')).toBe('descending')
    expect(score.closest('th')?.getAttribute('aria-sort')).toBe('none')
  })

  it('说明那一行写的是判定规则（不再是「怎么用这一页」）', async () => {
    await renderPage()
    expect(screen.getByText(T.historyHint)).toBeTruthy()
    expect(T.historyHint).toContain('判定规则')
    expect(T.historyHint).toContain('60%')
    expect(T.historyHint).toContain('300')
  })

  it('名字列的 tooltip 是规则预览；没带规则的老记录退回名字（用户 2026-12-03）', async () => {
    await renderPage()
    const withRule = document.querySelector('[data-fork-explore-name="9"]') as HTMLElement
    expect(withRule).toBeTruthy()
    const tip = withRule.getAttribute('title') ?? ''
    expect(tip).toContain('统计窗口30个交易日')
    expect(tip).toContain('·不含ST')
    expect(tip).not.toBe('p11030829-v3')
    // 名字照常显示在格子里，tooltip 只是附加信息
    expect(withRule.textContent).toBe('p11030829-v3')

    const noRule = document.querySelector('[data-fork-explore-name="8"]') as HTMLElement
    expect(noRule.getAttribute('title')).toBe('p11030829-v2')
  })
})
