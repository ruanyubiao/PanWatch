/**
 * 「条件搜索」面板 —— 条件选股弹窗的最后一个 tab（用户 2026-12-02 第 2、4 条）。
 *
 * 钉住会随改动悄悄退化的部分：
 * - 没有「设置搜索条件」这个大标题；
 * - 三个设置各占**一行**，行内顺序是「标题 → 控件 → 说明」，控件固定 160px（w-40）；
 * - 状态标记「空闲 / 搜索中」在，原来的「刷新」按钮不在；
 * - 点「历史条件」只调一次 onOpenHistory（由弹窗注入，新窗口打开 /explore）；
 * - 搜索中按钮变「停止搜索」，下面显示当前正在计算的条件。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ExploreSearchPanel } from '../ExploreSearchPanel'
import { EXPLORE_TEXTS_ZH as T } from '@/lib/explore-texts'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const getStatus = vi.fn()
const startExplore = vi.fn()
const stopExplore = vi.fn()
const resumeExplore = vi.fn()
const listPresets = vi.fn()

vi.mock('@/lib/explore-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/explore-api')>('@/lib/explore-api')
  return {
    ...actual,
    getExploreStatus: (...args: unknown[]) => getStatus(...args),
    startExplore: (...args: unknown[]) => startExplore(...args),
    stopExplore: (...args: unknown[]) => stopExplore(...args),
    resumeExplore: (...args: unknown[]) => resumeExplore(...args),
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
  start_date: '2021-01-04',
  end_date: '2026-12-02',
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
  message: 'p11030829-v3 完成：分数 201.7',
}

beforeEach(() => {
  getStatus.mockReset().mockResolvedValue(idleStatus)
  startExplore.mockReset().mockResolvedValue({ id: 2, status: 'running' })
  stopExplore.mockReset().mockResolvedValue({ id: 2, status: "stopped" })
  resumeExplore.mockReset().mockResolvedValue({ id: 1, status: "running" })
  listPresets.mockReset().mockResolvedValue([
    { name: 'p11030829', saved_at: null, request: {}, score: 201.7 },
  ])
})

async function renderPanel(onOpenHistory = vi.fn()) {
  const view = render(<ExploreSearchPanel onOpenHistory={onOpenHistory} />)
  await waitForReady(() => expect(getStatus).toHaveBeenCalled())
  return { view, onOpenHistory }
}

describe('条件搜索面板', () => {
  it('没有「设置搜索条件」大标题', async () => {
    await renderPanel()
    expect(screen.queryByText('设置搜索条件')).toBeNull()
  })

  it('三个设置各占一行，行内顺序是 标题 → 控件 → 说明', async () => {
    await renderPanel()
    const rows = ['base', 'start', 'end'].map(
      key => document.querySelector(`[data-fork-explore-field="${key}"]`) as HTMLElement,
    )
    expect(rows.every(Boolean)).toBe(true)

    const texts = [T.base, T.rangeStart, T.rangeEnd]
    const hints = [T.baseHint, T.startHint, T.endHint]
    rows.forEach((row, index) => {
      const content = row.textContent ?? ''
      // 顺序必须是 标题 → 说明（控件夹在中间）
      expect(content.indexOf(texts[index])).toBeGreaterThanOrEqual(0)
      expect(content.indexOf(hints[index])).toBeGreaterThan(content.indexOf(texts[index]))
    })

    // 三行都是「一行」：flex 横排，不是竖排的 block
    rows.forEach(row => expect(row.className).toContain('flex'))
  })

  it('输入控件固定 240px（w-60），不随弹窗宽度拉伸', async () => {
    await renderPanel()
    const row = document.querySelector('[data-fork-explore-field="start"]') as HTMLElement
    const holder = row.children[1] as HTMLElement
    expect(holder.className).toContain('w-60') // Tailwind w-60 = 15rem = 240px（用户 2026-12-01 第 2 条）
    expect(holder.className).toContain('shrink-0')
    expect(holder.className).not.toContain('flex-1')
  })

  it('状态标记在（空闲），「刷新」按钮已经去掉', async () => {
    await renderPanel()
    expect(screen.getByText(T.stateIdle)).toBeTruthy()
    expect(screen.queryByText('刷新')).toBeNull()
    expect(document.querySelector('[data-fork-explore-state="1"]')).toBeTruthy()
  })

  it('起始时间默认 2016-01-04（analysis_floor），结束时间显示「现在」', async () => {
    await renderPanel()
    const start = document.querySelector('[data-fork-explore-start]') as HTMLInputElement
    expect(start.value).toBe('2016-01-04')
    const end = document.querySelector('[data-fork-explore-end="1"]') as HTMLElement
    expect(end.textContent).toContain(T.rangeNow)
  })

  it('点「历史条件」只调一次 onOpenHistory', async () => {
    const user = userEvent.setup()
    const { onOpenHistory } = await renderPanel()
    await user.click(screen.getByText(T.historyButton))
    expect(onOpenHistory).toHaveBeenCalledTimes(1)
  })

  it('搜索中：按钮变停止，下面显示当前正在计算的条件', async () => {
    getStatus.mockResolvedValue(runningStatus)
    await renderPanel()
    await waitForReady(() => expect(screen.getByText(T.stop)).toBeTruthy())
    expect(screen.getByText(T.stateRunning)).toBeTruthy()
    const box = document.querySelector('[data-fork-explore-current="1"]') as HTMLElement
    expect(box.textContent).toContain('p11030829-v3')
    // 三行结构（用户 2026-12-03 第 4 条）：开始时间 / 正在计算 / 条件预览
    expect(box.querySelector('[data-fork-explore-started="1"]')?.textContent).toBeTruthy()
    expect(box.querySelector('[data-fork-explore-computing="1"]')?.textContent).toContain('p11030829-v3')
    const preview = box.querySelector('[data-fork-explore-preview="1"]')?.textContent ?? ''
    expect(preview).toContain(T.preview)
  })

  it('开始时间来自会话的 started_at，刷新不会变成「现在」', async () => {
    getStatus.mockResolvedValue({
      ...runningStatus,
      started_at: '2020-10-11 12:10:10',
      current_op: '阈值 vol_ratio_single.window: 4 → 3',
      current_rule: {
        type: 'group',
        id: 'root',
        operator: 'AND',
        children: [{ type: 'condition', id: 'c1', name: 'change_pct', params: { n: 1, min: 2.5, max: 9.9 } }],
      },
    })
    await renderPanel()
    await waitForReady(() => expect(document.querySelector('[data-fork-explore-started="1"]')).toBeTruthy())
    const started = document.querySelector('[data-fork-explore-started="1"]') as HTMLElement
    expect(started.textContent).toContain('2020-10-11 12:10:10')
    const computing = document.querySelector('[data-fork-explore-computing="1"]') as HTMLElement
    expect(computing.textContent).toContain('vol_ratio_single.window')
    const preview = document.querySelector('[data-fork-explore-preview="1"]') as HTMLElement
    expect(preview.textContent).toContain('统计窗口30个交易日')
  })

  it('点「开始搜索」把默认区间传给接口，没选基础条件就是空条件', async () => {
    const user = userEvent.setup()
    await renderPanel()
    await user.click(screen.getByText(T.start))
    await waitForReady(() => expect(startExplore).toHaveBeenCalledTimes(1))
    expect(startExplore.mock.calls[0][0]).toMatchObject({
      base_name: null,
      start_date: '2016-01-04',
      end_date: null,
    })
  })

  it('空闲且上一次搜过东西时，出现「继续上次」并调 resume（用户 2026-12-03 第 3 条）', async () => {
    const user = userEvent.setup()
    await renderPanel()
    const button = await screen.findByText(T.resume(idleStatus.searched))
    await user.click(button)
    await waitForReady(() => expect(resumeExplore).toHaveBeenCalledTimes(1))
    // 带上会话 id：不新建会话，从断点接着算
    expect(resumeExplore.mock.calls[0][0]).toBe(idleStatus.id)
  })

  it('没搜过东西（searched=0）时不显示「继续上次」', async () => {
    getStatus.mockResolvedValue({ ...idleStatus, searched: 0 })
    await renderPanel()
    await waitForReady(() => expect(document.querySelector('[data-fork-explore-state="1"]')).toBeTruthy())
    expect(screen.queryByText(T.resume(0))).toBeNull()
  })

  it('「进度」那行已删掉（用户 2026-12-03：与「正在计算」重复）', async () => {
    getStatus.mockResolvedValue({
      ...runningStatus,
      message: '正在计算 p11031735-v119（换因子 volume_single -> more_bullish_candles）',
    })
    await renderPanel()
    await waitForReady(() => expect(document.querySelector('[data-fork-explore-state="1"]')).toBeTruthy())
    expect(document.querySelector('[data-fork-explore-progress="1"]')).toBeNull()
    // 那句话整段不再渲染（信息与「正在计算」重复），页面上只剩「正在计算」一行
    expect(document.body.textContent).not.toContain('换因子')
    const computing = document.querySelector('[data-fork-explore-computing="1"]') as HTMLElement
    expect(computing.textContent?.length).toBeGreaterThan(0)
  })

  it('「历史条件」按钮紧跟「已搜索 · 保留」计数，不再顶到最右侧', async () => {
    await renderPanel()
    await waitForReady(() => expect(document.querySelector('[data-fork-explore-history="1"]')).toBeTruthy())
    const history = document.querySelector('[data-fork-explore-history="1"]') as HTMLElement
    const counts = history.previousElementSibling as HTMLElement
    expect(counts.textContent).toContain('已搜索')
    // 原来是 ml-auto 顶到最右；现在必须跟着计数，不加 ml-auto
    expect(history.className).not.toContain('ml-auto')
  })
})
