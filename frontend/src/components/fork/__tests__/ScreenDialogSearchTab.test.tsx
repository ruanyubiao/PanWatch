/**
 * 条件选股弹窗的第三个 tab「条件搜索」（用户 2026-12-02 第 2 条）。
 *
 * 钉住：
 * - tab 顺序是 新建条件 → 条件列表 → 条件搜索，搜索必须排**最后**；
 * - 点进去渲染的是 ExploreSearchPanel（不是旧的整页搜索设置）；
 * - 面板里的「历史条件」按钮在新窗口打开 /explore（window.open 一次，参数是 /explore）。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ScreenStocksDialog } from '../ScreenStocksDialog'
import { EXPLORE_TEXTS_ZH as EXPLORE } from '@/lib/explore-texts'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

const getStatus = vi.fn()
const listPresets = vi.fn(async () => [])

vi.mock('@/lib/explore-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/explore-api')>('@/lib/explore-api')
  return {
    ...actual,
    getExploreStatus: (...args: unknown[]) => getStatus(...args),
  }
})

vi.mock('@/lib/screen-presets', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-presets')>('@/lib/screen-presets')
  return {
    ...actual,
    listPresets: (...args: unknown[]) => listPresets(...(args as [])),
    listScoreJobs: async () => ({}),
  }
})

vi.mock('@panwatch/base-ui/components/ui/toast', () => ({
  useToast: () => ({ toast: vi.fn() }),
}))

vi.mock('@panwatch/base-ui/components/ui/confirm-dialog', () => ({
  useConfirm: () => async () => true,
}))

beforeEach(() => {
  getStatus.mockReset().mockResolvedValue({
    id: null, running: false, status: 'idle', searched: 0, kept: 0,
    current_name: null, current_score: null, end_date: '2026-12-02',
  })
  listPresets.mockClear()
})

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

describe('条件选股弹窗的「条件搜索」tab', () => {
  it('三个 tab，条件搜索排在最后', async () => {
    renderDialog()
    const tabs = screen.getAllByRole('tab').map(node => node.textContent)
    expect(tabs).toEqual(['新建条件', '条件列表', '条件搜索'])
  })

  it('点进去渲染搜索面板：四行设置（条件/市值分档/起始/结束）+ 历史条件按钮，没有「设置搜索条件」标题', async () => {
    const user = userEvent.setup()
    renderDialog()
    await user.click(screen.getByRole('tab', { name: '条件搜索' }))
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    expect(document.querySelector('[data-fork-explore-panel="1"]')).toBeTruthy()
    // 4 = 搜索基础条件 / 市值分档 / 起始时间 / 结束时间
    expect(document.querySelectorAll('[data-fork-explore-field]')).toHaveLength(4)
    expect(screen.getByText(EXPLORE.historyButton)).toBeTruthy()
    expect(screen.queryByText('设置搜索条件')).toBeNull()
  })

  it('点「历史条件」在新窗口打开 /explore', async () => {
    const user = userEvent.setup()
    const open = vi.spyOn(window, 'open').mockImplementation(() => null)
    renderDialog()
    await user.click(screen.getByRole('tab', { name: '条件搜索' }))
    await waitForReady(() => expect(getStatus).toHaveBeenCalled())
    await user.click(screen.getByText(EXPLORE.historyButton))
    expect(open).toHaveBeenCalledTimes(1)
    expect(open.mock.calls[0][0]).toBe('/explore')
    expect(open.mock.calls[0][1]).toBe('_blank')
    open.mockRestore()
  })
})
