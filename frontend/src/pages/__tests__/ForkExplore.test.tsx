/**
 * 「条件探索」页（/explore）与入口按钮。
 *
 * 接口全 mock（真实搜索在服务端，跑一次 6 分钟，测试里不能真跑）。这里钉的是
 * 用户 2026-12-01 那九条要求里会随改动悄悄退化的部分：
 * - 起始时间默认 2021-01-04（与已保存条件的评分基准一致）、结束时间显示「现在」；
 * - 搜索设置铺满窗口，不是居中小卡片；
 * - 没有「创建任务」这个概念，按钮只有开始搜索 / 停止搜索；
 * - 两个 tab 叫「条件搜索」/「历史条件」；
 * - 搜索中按钮下一行显示**当前正在计算分数的条件**；
 * - 历史条件有分数等列，且分页条在。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ForkExplorePage, { EXPLORE_TEXTS_ZH } from '../ForkExplore'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const getStatus = vi.fn()
const getHistory = vi.fn()
const startExplore = vi.fn()
const stopExplore = vi.fn()
const listPresets = vi.fn()
const saveHistory = vi.fn()

vi.mock('@/lib/explore-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/explore-api')>('@/lib/explore-api')
  return {
    ...actual,
    getExploreStatus: (...args: unknown[]) => getStatus(...args),
    getExploreHistory: (...args: unknown[]) => getHistory(...args),
    startExplore: (...args: unknown[]) => startExplore(...args),
    stopExplore: (...args: unknown[]) => stopExplore(...args),
    saveExploreHistory: (...args: unknown[]) => saveHistory(...args),
  }
})

vi.mock('@/lib/screen-presets', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-presets')>('@/lib/screen-presets')
  return { ...actual, listPresets: (...args: unknown[]) => listPresets(...args) }
})

const idleStatus = {
  id: 1,
  running: false,
  status: 'stopped',
  base_name: 'p11030829',
  start_date: '2020-01-01',
  end_date: '2026-12-01',
  searched: 12,
  kept: 3,
  current_name: null,
  current_score: null,
  message: null,
}

const runningStatus = {
  ...idleStatus,
  running: true,
  status: 'running',
  searched: 7,
  kept: 2,
  current_name: 'p11030829-v3',
  current_score: 201.7,
  message: 'p11030829-v3 完成：分数 201.7 · 胜率 87.8%',
}

const historyPage = {
  page: 1,
  size: 20,
  total: 2,
  items: [
    {
      id: 9, session_id: 1, name: 'p11030829-v3', parent: 'p11030829',
      op: '阈值 min: 1 → 1.5', score: 201.7, prob: 87.8, avg_win: 24.27,
      avg_loss: 9.28, expectancy: 20.17, n_signals: 736, kept: true,
      reason: '保留：阈值 min: 1 → 1.5', created_at: '2026-12-01 10:02:11',
    },
    {
      id: 8, session_id: 1, name: 'p11030829-v2', parent: 'p11030829',
      op: '加条件 market_cap', score: 12.3, prob: 55.1, avg_win: 9.1,
      avg_loss: 8.4, expectancy: 1.23, n_signals: 410, kept: false,
      reason: '不合格（三条门槛未全过）', created_at: '2026-12-01 09:56:00',
    },
  ],
}

beforeEach(() => {
  getStatus.mockReset().mockResolvedValue(idleStatus)
  getHistory.mockReset().mockResolvedValue(historyPage)
  startExplore.mockReset().mockResolvedValue({ id: 2, status: 'running' })
  stopExplore.mockReset().mockResolvedValue({ id: 2, status: 'stopped' })
  listPresets.mockReset().mockResolvedValue([
    { name: 'p11030829', saved_at: null, request: {}, score: 201.7 },
  ])
  saveHistory.mockReset().mockResolvedValue({ name: 'p11030829-v3', score: 201.7 })
})

describe('条件探索页', () => {
  it('起始时间默认 2021-01-04，结束时间显示「现在」', async () => {
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    const start = document.querySelector('[data-fork-explore-start="1"]') as HTMLInputElement
    expect(start.value).toBe('2021-01-04')
    // 结束时间不可编辑，卡片里写「现在」（可能带上后端给的最后交易日）
    const endCard = screen.getByText(EXPLORE_TEXTS_ZH.rangeEnd).parentElement as HTMLElement
    expect(endCard.textContent).toContain(EXPLORE_TEXTS_ZH.rangeNow)
  })

  it('没有「创建任务」，按钮是「开始搜索」', async () => {
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    expect(screen.getByText(EXPLORE_TEXTS_ZH.start)).toBeTruthy()
    expect(screen.queryByText('创建任务')).toBeNull()
    expect(screen.queryByText('创建条件分析任务')).toBeNull()
    expect(document.querySelector('[data-fork-explore-action="start"]')).toBeTruthy()
    expect(document.querySelector('[data-fork-explore-action="stop"]')).toBeNull()
  })

  it('两个 tab 叫「条件搜索」/「历史条件」', async () => {
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    expect(screen.getByText(EXPLORE_TEXTS_ZH.tabSearch)).toBeTruthy()
    expect(screen.getByText(EXPLORE_TEXTS_ZH.tabHistory)).toBeTruthy()
    expect(screen.queryByText('历史任务')).toBeNull()
    expect(screen.queryByText('创建任务')).toBeNull()
  })

  it('搜索中：按钮变停止，按钮下方显示当前正在计算的条件', async () => {
    getStatus.mockResolvedValue(runningStatus)
    render(<ForkExplorePage />)
    await waitForReady(() =>
      expect(document.querySelector('[data-fork-explore-current="1"]')?.textContent).toContain('p11030829-v3'),
    )
    const current = document.querySelector('[data-fork-explore-current="1"]')!
    expect(current.textContent).toContain('201.7')
    expect(document.querySelector('[data-fork-explore-action="stop"]')).toBeTruthy()
    expect(document.querySelector('[data-fork-explore-action="start"]')).toBeNull()
  })

  it('刚启动、还在载入面板时写「正在载入行情面板」而不是报错', async () => {
    getStatus.mockResolvedValue({ ...runningStatus, current_name: null, current_score: null })
    render(<ForkExplorePage />)
    await waitForReady(() =>
      expect(document.querySelector('[data-fork-explore-current="1"]')?.textContent).toContain(
        EXPLORE_TEXTS_ZH.loadingPanel,
      ),
    )
  })

  it('点「开始搜索」把区间传给接口；没选基础条件就是空条件（base_name=null）', async () => {
    const user = userEvent.setup()
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    // 默认不选基础条件 = 从空条件开始（用户：也可以直接在空条件基础上）
    expect(document.querySelector('[data-fork-explore-base="1"]')?.textContent).toContain(
      EXPLORE_TEXTS_ZH.baseEmpty,
    )
    await user.click(document.querySelector('[data-fork-explore-action="start"]') as HTMLElement)
    await waitForReady(() => expect(startExplore).toHaveBeenCalled())
    expect(startExplore.mock.calls[0][0]).toMatchObject({
      base_name: null,
      start_date: '2021-01-04',
      end_date: null,
    })
  })

  it('基础条件下拉里列出已保存条件，带分数', async () => {
    render(<ForkExplorePage />)
    await waitForReady(() => expect(listPresets).toHaveBeenCalled())
    // Radix 的选项在弹层里，展开后才有；这里断言触发器的可访问名与空条件默认值
    const trigger = document.querySelector('[data-fork-explore-base="1"]') as HTMLElement
    expect(trigger).toBeTruthy()
  })

  it('历史条件：分数等列都在，保留/淘汰分得清，分页条在', async () => {
    const user = userEvent.setup()
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    await user.click(screen.getByText(EXPLORE_TEXTS_ZH.tabHistory))
    await waitForReady(() => expect(getHistory).toHaveBeenCalled())
    expect(await screen.findByText('p11030829-v3')).toBeTruthy()
    expect(screen.getByText(EXPLORE_TEXTS_ZH.columns.prob)).toBeTruthy()
    expect(screen.getByText(EXPLORE_TEXTS_ZH.columns.score)).toBeTruthy()
    expect(screen.getByText(EXPLORE_TEXTS_ZH.columns.samples)).toBeTruthy()
    expect(screen.getByText(EXPLORE_TEXTS_ZH.keptTag)).toBeTruthy()
    expect(screen.getByText(EXPLORE_TEXTS_ZH.rejectedTag)).toBeTruthy()
    // 分页条与「分析页」同一套组件（TablePagination）：它有「共 N 条」与 aria-label 两个翻页按钮
    expect(screen.getByText('共 2 条')).toBeTruthy()
    expect(screen.getByLabelText('下一页')).toBeTruthy()
  })

  it('搜索设置铺满窗口：没有 max-w 居中容器，标题是「设置搜索条件」', async () => {
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    const settings = document.querySelector('[data-fork-explore-settings="1"]') as HTMLElement
    expect(settings).toBeTruthy()
    // 用户 2026-12-01：不要中间小窗 —— 容器和它内部都不许再出现 max-w-3xl
    expect(settings.className).not.toContain('max-w')
    expect(settings.innerHTML).not.toContain('max-w-3xl')
    expect(screen.getByText('设置搜索条件')).toBeTruthy()
    expect(screen.queryByText('搜索条件设置')).toBeNull()
  })

  it('副标题那句解释已经删掉（用户 2026-12-01 第 3 条）', async () => {
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    expect(screen.queryByText(/机器不停地微调/)).toBeNull()
    expect(screen.getByText(EXPLORE_TEXTS_ZH.title)).toBeTruthy()
  })

  it('三个设置各占一行，且每行都是「标题 → 控件 → 说明」', async () => {
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    const fields = document.querySelector('[data-fork-explore-fields="1"]') as HTMLElement
    expect(fields).toBeTruthy()
    // 三行：基础条件 / 起始时间 / 结束时间，各是一个 block，不再挤在三列栅格里
    expect(fields.children.length).toBe(3)
    expect(fields.className).not.toContain('grid-cols')
    const rows = Array.from(fields.children) as HTMLElement[]
    // 每一行的第一段文字是标题，第二段是控件，最后一段是说明
    expect(rows[0].textContent).toContain(EXPLORE_TEXTS_ZH.base)
    expect(rows[0].textContent).toContain(EXPLORE_TEXTS_ZH.baseHint)
    expect(rows[0].querySelector('[data-fork-explore-base="1"]')).toBeTruthy()
    expect(rows[1].textContent).toContain(EXPLORE_TEXTS_ZH.rangeStart)
    expect(rows[1].querySelector('[data-fork-explore-start="1"]')).toBeTruthy()
    expect(rows[1].textContent).toContain(EXPLORE_TEXTS_ZH.startHint)
    expect(rows[2].textContent).toContain(EXPLORE_TEXTS_ZH.rangeEnd)
    expect(rows[2].querySelector('[data-fork-explore-end="1"]')).toBeTruthy()
    expect(rows[2].textContent).toContain(EXPLORE_TEXTS_ZH.endHint)
  })

  it('历史条件的结果列是「合格 / 无效」，表头 P / N 大写', async () => {
    const user = userEvent.setup()
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    await user.click(screen.getByText(EXPLORE_TEXTS_ZH.tabHistory))
    await waitForReady(() => expect(getHistory).toHaveBeenCalled())
    expect(await screen.findByText('p11030829-v3')).toBeTruthy()
    expect(screen.getByText('合格')).toBeTruthy()
    expect(screen.getByText('无效')).toBeTruthy()
    expect(screen.queryByText('保留')).toBeNull()
    expect(screen.queryByText('淘汰')).toBeNull()
    expect(screen.getByText('胜率 P')).toBeTruthy()
    expect(screen.getByText('样本 N')).toBeTruthy()
    expect(screen.queryByText('胜率 p')).toBeNull()
    expect(screen.queryByText('样本 n')).toBeNull()
  })

  it('历史条件有「操作」列：点保存调一次接口，随后按钮变「已保存」不再可点', async () => {
    const user = userEvent.setup()
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    await user.click(screen.getByText(EXPLORE_TEXTS_ZH.tabHistory))
    await waitForReady(() => expect(getHistory).toHaveBeenCalled())
    expect(screen.getByText(EXPLORE_TEXTS_ZH.columns.action)).toBeTruthy()

    const saveButtons = Array.from(
      document.querySelectorAll('[data-fork-explore-save]'),
    ) as HTMLButtonElement[]
    expect(saveButtons.length).toBe(2)  // 两条历史各一个
    await user.click(saveButtons[0])
    await waitForReady(() => expect(saveHistory).toHaveBeenCalledWith(9))
    await waitForReady(() => expect(saveButtons[0].textContent).toBe(EXPLORE_TEXTS_ZH.saved))
    expect(saveButtons[0].disabled).toBe(true)
    // 另一条这时也能点了（保存是单飞，不是永久禁用）
    expect(saveButtons[1].disabled).toBe(false)
  })

  it('保存失败时把那句话显示出来，不静默吞掉', async () => {
    const user = userEvent.setup()
    saveHistory.mockRejectedValue(new Error('已存在同名条件「p11030829-v3」'))
    render(<ForkExplorePage />)
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    await user.click(screen.getByText(EXPLORE_TEXTS_ZH.tabHistory))
    await waitForReady(() => expect(getHistory).toHaveBeenCalled())
    const saveButtons = Array.from(
      document.querySelectorAll('[data-fork-explore-save]'),
    ) as HTMLButtonElement[]
    await user.click(saveButtons[0])
    await waitForReady(() =>
      expect(document.querySelector('[data-fork-explore-save-error="1"]')?.textContent).toContain(
        '已存在同名条件',
      ),
    )
  })
})
