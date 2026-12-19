/**
 * 条件选股弹窗的版式（用户 2026-12-02 第 1 条 / 2026-12-03 第 2 条）。
 *
 * 钉住五件事（都是「切了 tab 就变样」这类回归）：
 * - 弹窗尺寸固定（h-[780px] / max-w-[1168px] + flex-col），切 tab 不改窗口大小；
 * - 三个 tab 的内容各自在内部滚动（min-h-0 flex-1 overflow-y-auto）；
 * - 「选择时间」「选择已有条件」「基础筛选」合并成**一个**框，且每行是「标题 → 控件 → 说明」
 *   同一行（标题是行内 span，不再是控件上面单独一行）；
 * - 新建条件 tab 只有**一个**滚动条（条件树不再自己滚一层）；
 * - 根条件组也有折叠箭头。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { ScreenStocksDialog } from '../ScreenStocksDialog'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

vi.mock('@/lib/explore-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/explore-api')>('@/lib/explore-api')
  return {
    ...actual,
    getExploreStatus: async () => ({
      id: null, running: false, status: 'idle', searched: 0, kept: 0,
      current_name: null, current_score: null, end_date: '2026-12-02',
    }),
  }
})

vi.mock('@/lib/screen-presets', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-presets')>('@/lib/screen-presets')
  return { ...actual, listPresets: async () => [], listScoreJobs: async () => ({}) }
})

// toast 的 mock 必须返回**稳定的**函数：弹窗「条件列表」那个 4 秒轮询的 effect 把
// toast 放进依赖数组，每次 render 都给新函数 → effect 重跑 → setJobs → 再 render，
// 变成无限循环，测试会挂死（不是失败，是不结束）。
const toastFn = vi.fn()
vi.mock('@panwatch/base-ui/components/ui/toast', () => ({ useToast: () => ({ toast: toastFn }) }))
vi.mock('@panwatch/base-ui/components/ui/confirm-dialog', () => ({ useConfirm: () => async () => true }))

function renderDialog() {
  return render(
    <ScreenStocksDialog
      open
      onOpenChange={() => {}}
      asof="2026-12-02"
      presets={[]}
      onResult={() => {}}
      onRefreshPresets={() => {}}
    />,
  )
}

const dialogRoot = () => document.querySelector('[data-fork-screen-dialog]') as HTMLElement

describe('条件选股弹窗版式', () => {
  it('高度固定、纵向排布，切 tab 不变', async () => {
    const user = userEvent.setup()
    renderDialog()
    const before = dialogRoot().className
    expect(before).toContain('h-[780px]')
    expect(before).toContain('max-w-[1168px]')
    expect(before).toContain('flex-col')

    await user.click(screen.getByRole('tab', { name: '条件列表' }))
    expect(dialogRoot().className).toBe(before)

    await user.click(screen.getByRole('tab', { name: '条件搜索' }))
    await waitForReady(() => expect(document.querySelector('[data-fork-explore-panel="1"]')).toBeTruthy())
    expect(dialogRoot().className).toBe(before)
  })

  it('三个 tab 的内容各自内部滚动', () => {
    renderDialog()
    const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'))
    expect(panels.length).toBeGreaterThan(0)
    for (const panel of panels) {
      expect(panel.className).toContain('min-h-0')
      // 「新建条件」「条件搜索」整块滚；「条件列表」是 flex 列、由里面的表格自己滚
      // （用户 2026-12-03 第 3 条：表格高度要跟着弹窗走，不能写死 max-h）
      const scrollsItself = panel.className.includes('overflow-y-auto')
      const scrollsChild = panel.className.includes('flex-col') && panel.className.includes('overflow-hidden')
      expect(scrollsItself || scrollsChild).toBe(true)
    }
  })

  it('选择时间 / 选择已有条件在一个框里，统计窗口与市场搬进条件块（2026-12-03 第 3、4 条）', () => {
    renderDialog()
    expect(document.querySelectorAll('[data-fork-screen-merged]')).toHaveLength(1)
    const merged = document.querySelector('[data-fork-screen-merged]') as HTMLElement
    expect(merged.querySelector('[data-fork-screen-asof]')).toBeTruthy()
    expect(merged.querySelector('[data-fork-screen-preset-picker]')).toBeTruthy()
    // 「基础筛选」这个标题块已经删掉
    expect(merged.querySelector('[data-fork-screen-base]')).toBeNull()
    expect(document.body.textContent).not.toContain('先在数据库层过滤')
    // 统计窗口 / 市场搬进了条件树那块（和根条件组同一个框、同一套小字样式）
    const ruleScroll = document.querySelector('[data-fork-screen-rule-scroll]') as HTMLElement
    const box = ruleScroll.parentElement as HTMLElement
    const win = document.querySelector('[data-fork-screen-window-row]') as HTMLElement
    const mkt = document.querySelector('[data-fork-screen-market-row]') as HTMLElement
    expect(win.parentElement).toBe(box)
    expect(mkt.parentElement).toBe(box)
    for (const row of [win, mkt]) {
      expect(row.className).toContain('py-1')
      expect(row.className).not.toContain('border')
    }
    // 「条件组合」这个标题也删掉了
    expect(box.textContent).not.toContain('条件组合')
  })

  it('「选择时间」标题和控件在同一行', () => {
    renderDialog()
    const asof = document.querySelector('[data-fork-screen-asof]') as HTMLElement
    expect(asof.className).toContain('flex')
    // 第一个孩子是标题的 span（不是「标题自己占一行」的 div）
    const first = asof.firstElementChild as HTMLElement
    expect(first.tagName).toBe('SPAN')
    expect(first.textContent).toContain('选择')
  })

  it('「选择已有条件」的标题、控件、说明在同一行', () => {
    renderDialog()
    const picker = document.querySelector('[data-fork-screen-preset-picker]') as HTMLElement
    expect(picker.className).toContain('flex')
    // 标题、下拉、说明都是这个 flex 行的直接子元素
    const texts = Array.from(picker.children).map(child => child.className)
    expect(texts.some(name => name.includes('w-24'))).toBe(true)
    expect(picker.querySelector('[data-fork-preset-select]')).toBeTruthy()
  })

  it('非活动面板必须真隐藏（display 工具类会顶掉 hidden 属性）', () => {
    // 用户 2026-12-03 第 1 条：切 tab 后另一页还挂在下面、把内容挤出弹窗。
    // 根因：Radix 用 `hidden` 属性隐藏非活动面板，而 `hidden` 只是 UA 的 display:none，
    // 被作者样式的 `flex` 顶掉。三个面板都得带 data-[state=inactive]:hidden 才稳。
    renderDialog()
    const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'))
    expect(panels.length).toBe(3)
    for (const panel of panels) {
      expect(panel.className).toContain('data-[state=inactive]:hidden')
    }
  })

  it('条件列表不再有那句「全部已保存条件…」的说明', async () => {
    const user = userEvent.setup()
    renderDialog()
    await user.click(screen.getByRole('tab', { name: '条件列表' }))
    expect(document.body.textContent).not.toContain('复制会带着内容另存为新条件')
  })

  it('新建条件 tab 只有一个滚动条：外层滚，条件树自己不再滚', () => {
    renderDialog()
    const panel = document.querySelector('[role="tabpanel"][data-state="active"]') as HTMLElement
    const outer = panel.querySelector('[data-fork-screen-build-scroll]') as HTMLElement
    expect(outer).toBeTruthy()
    expect(outer.className).toContain('overflow-y-auto')
    // 条件树那层只是普通内容：再有 overflow 就是第二层滚动条（用户 2026-12-03 第 2 条）
    const tree = panel.querySelector('[data-fork-screen-rule-scroll]') as HTMLElement
    expect(tree.className).not.toContain('overflow-y-auto')
    expect(tree.className).not.toContain('max-h-')
    // 整个 build 面板里 overflow-y-auto 只出现一次
    const scrollers = Array.from(panel.querySelectorAll('*')).filter((node) =>
      (node as HTMLElement).className?.toString?.().includes('overflow-y-auto'),
    )
    expect(scrollers).toHaveLength(1)
  })

  it('根条件组也有折叠箭头，点一下能展开回来', async () => {
    const user = userEvent.setup()
    renderDialog()
    const rootGroup = document.querySelector('[data-fork-screen-group]') as HTMLElement
    const toggle = rootGroup.querySelector('[data-fork-screen-toggle]') as HTMLElement
    expect(toggle).toBeTruthy()
    // 默认是展开态
    expect(rootGroup.textContent).not.toContain('已折叠')
    await user.click(toggle)
    // 折叠后留下可见的一行，箭头还在（用户 2026-12-03 第 1 条：不能点了就再也展不开）
    expect(rootGroup.textContent).toContain('已折叠')
    const toggleAgain = rootGroup.querySelector('[data-fork-screen-toggle]') as HTMLElement
    expect(toggleAgain).toBeTruthy()
    await user.click(toggleAgain)
    expect(rootGroup.textContent).not.toContain('已折叠')
  })
})
