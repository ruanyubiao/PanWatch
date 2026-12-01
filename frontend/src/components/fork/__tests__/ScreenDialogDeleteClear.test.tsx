/**
 * 条件选股弹窗（用户 2026-12-03 第 1、2、3 条）。
 *
 * 钉住三件事：
 * - 删除**正在编辑**的那条已保存条件后，条件树一起清空（不留「选中了但删不掉」的残影）；
 * - 「在这个页面选时间、建/改条件，可以直接开始选股。」这句说明已删；
 * - 「条件列表」tab 的高度跟着弹窗走（不再写死 max-h-[46vh]）。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { ScreenStocksDialog } from '../ScreenStocksDialog'
import type { ScreenPreset } from '@/lib/screen-presets'

const waitForReady = (callback: () => unknown) => waitFor(callback, { timeout: 15000 })

vi.mock('@/lib/explore-api', async () => {
  const actual = await vi.importActual<typeof import('@/lib/explore-api')>('@/lib/explore-api')
  return {
    ...actual,
    getExploreStatus: async () => ({
      id: null, running: false, status: 'idle', searched: 0, kept: 0,
      current_name: null, current_score: null, end_date: '2026-12-03',
    }),
  }
})

const toastFn = vi.fn()
vi.mock('@panwatch/base-ui/components/ui/toast', () => ({ useToast: () => ({ toast: toastFn }) }))
vi.mock('@panwatch/base-ui/components/ui/confirm-dialog', () => ({ useConfirm: () => async () => true }))

/** 一条带技术条件（连续两日阳线）的已保存条件。 */
const PRESET: ScreenPreset = {
  name: 'p11030829',
  saved_at: '2026-11-30T01:00:00',
  score: 201.7,
  request: {
    trading_days: 30,
    markets: ['sh', 'sz'],
    include_st: false,
    rule: {
      id: 'g1',
      type: 'group',
      operator: 'AND',
      children: [
        {
          id: 'c1',
          type: 'condition',
          name: 'consecutive_rising',
          params: { start: 1, days: 2 },
        },
      ],
    },
  },
} as ScreenPreset

function renderDialog(onDeletePreset = vi.fn()) {
  return render(
    <ScreenStocksDialog
      open
      onOpenChange={() => {}}
      asof="2026-12-03"
      presets={[PRESET]}
      onResult={() => {}}
      onRefreshPresets={() => {}}
      onDeletePreset={onDeletePreset}
    />,
  )
}

describe('删除正在编辑的条件 → 条件树清空', () => {
  it('在条件列表里编辑后再删除，回到空条件', async () => {
    const user = userEvent.setup()
    const onDeletePreset = vi.fn()
    renderDialog(onDeletePreset)

    // 条件列表 tab（用 data 属性定位，避免与其它「条件列表」文案混淆）
    const listTab = document.querySelector('[data-fork-screen-tab="list"]') as HTMLElement
    await user.click(listTab)

    // 编辑 → 把规则装进草稿（选中即编辑）
    const edit = document.querySelector('[data-fork-preset-edit="p11030829"]') as HTMLElement
    await waitForReady(() => expect(edit).toBeTruthy())
    await user.click(edit)
    await waitForReady(() => {
      const del = document.querySelector('[data-fork-screen-delete-preset]') as HTMLButtonElement
      expect(del.disabled).toBe(false)
    })

    // 列表 tab 里删掉它 → 树应当一起清空
    await user.click(listTab)
    const delRow = document.querySelector('[data-fork-preset-delete="p11030829"]') as HTMLElement
    await user.click(delRow)
    expect(onDeletePreset).toHaveBeenCalledWith('p11030829')

    await user.click(document.querySelector('[data-fork-screen-tab="build"]') as HTMLElement)
    await waitForReady(() =>
      expect(
        (document.querySelector('[data-fork-screen-preview]') as HTMLElement).textContent,
      ).toContain('（无技术条件'),   // 树已清空（带 scope 时是「… AND（无技术条件）」）
    )
    const delBtn = document.querySelector('[data-fork-screen-delete-preset]') as HTMLButtonElement
    expect(delBtn.disabled).toBe(true)
  }, 20000)
})

describe('第 2、3 条', () => {
  it('「可以直接开始选股」那句说明已删除', async () => {
    renderDialog()
    await waitForReady(() => expect(document.querySelector('[data-fork-screen-dialog]')).toBeTruthy())
    expect(document.body.textContent).not.toContain('可以直接开始选股')
    // 未编辑时连提示块都不渲染
    expect(document.querySelector('[data-fork-screen-hint="build"]')).toBeNull()
  })

  it('条件列表 tab 不再写死 max-h-[46vh]，改成撑满剩余高度', async () => {
    const user = userEvent.setup()
    renderDialog()
    await user.click(await screen.findByText('条件列表'))
    const table = document.querySelector('[data-fork-preset-table]') as HTMLElement
    const wrapper = table.parentElement as HTMLElement
    expect(wrapper.className).not.toContain('max-h-[46vh]')
    expect(wrapper.className).toContain('flex-1')
    expect(wrapper.className).toContain('min-h-0')
  })
})

describe('取消删除 → 条件树保留', () => {
  it('onDeletePreset 返回 false 时不清空（用户点了「取消」）', async () => {
    const user = userEvent.setup()
    const onDeletePreset = vi.fn(async () => false)
    renderDialog(onDeletePreset)

    const listTab = document.querySelector('[data-fork-screen-tab="list"]') as HTMLElement
    await user.click(listTab)
    await user.click(document.querySelector('[data-fork-preset-edit="p11030829"]') as HTMLElement)
    await waitForReady(() => expect((document.querySelector('[data-fork-screen-delete-preset]') as HTMLButtonElement).disabled).toBe(false))

    await user.click(listTab)
    await user.click(document.querySelector('[data-fork-preset-delete="p11030829"]') as HTMLElement)
    await waitForReady(() => expect(onDeletePreset).toHaveBeenCalled())

    await user.click(document.querySelector('[data-fork-screen-tab="build"]') as HTMLElement)
    // 规则还在：预览里仍是那条条件，删除按钮仍可点
    await waitForReady(() =>
      expect(
        (document.querySelector('[data-fork-screen-preview]') as HTMLElement).textContent,
      ).not.toContain('（无技术条件）'),
    )
    expect((document.querySelector('[data-fork-screen-delete-preset]') as HTMLButtonElement).disabled).toBe(false)
  }, 20000)
})

describe('两边不同步时也要清空（用户 2026-12-03 第 3 条）', () => {
  /**
   * 真实场景：先「编辑」某条 → 内容装进草稿 → 父组件那边的 presetName 被清掉
   * （保存/删除/刷新任何一步都可能让它先变 null），这时 `editingName` 已经是 null，
   * 但条件树里还挂着那条规则的副本。旧实现只比 editingName，于是下拉空了、树还在。
   * 现在删除时同时比「内容出处」，任一命中都清空。
   */
  it('presetName 被清掉后从列表删除该条，条件树仍然清空', async () => {
    const user = userEvent.setup()
    const onDeletePreset = vi.fn(async () => true)
    const view = render(
      <ScreenStocksDialog
        open
        onOpenChange={() => {}}
        asof="2026-12-03"
        initialRequest={PRESET.request}
        presetName={PRESET.name}
        presets={[PRESET]}
        onResult={() => {}}
        onRefreshPresets={() => {}}
        onDeletePreset={onDeletePreset}
      />,
    )
    // 内容已装进草稿
    await waitForReady(() =>
      expect((document.querySelector('[data-fork-screen-preview]') as HTMLElement).textContent).not.toContain('（无技术条件）'),
    )
    // 父组件把 presetName 清掉（两边不同步）
    view.rerender(
      <ScreenStocksDialog
        open
        onOpenChange={() => {}}
        asof="2026-12-03"
        initialRequest={PRESET.request}
        presetName={null}
        presets={[PRESET]}
        onResult={() => {}}
        onRefreshPresets={() => {}}
        onDeletePreset={onDeletePreset}
      />,
    )
    // 从「条件列表」删掉那条（这条路径不看 editingName）
    await user.click(document.querySelector('[data-fork-screen-tab="list"]') as HTMLElement)
    await user.click(document.querySelector('[data-fork-preset-delete="p11030829"]') as HTMLElement)
    await waitForReady(() => expect(onDeletePreset).toHaveBeenCalledWith('p11030829'))

    await user.click(document.querySelector('[data-fork-screen-tab="build"]') as HTMLElement)
    await waitForReady(() =>
      expect((document.querySelector('[data-fork-screen-preview]') as HTMLElement).textContent).toContain('（无技术条件）'),
    )
  }, 20000)
})
