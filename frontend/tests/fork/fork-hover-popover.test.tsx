import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ForkHoverPopover } from '@/components/fork/ForkHoverPopover'

/**
 * 悬停帮助浮层（fork 私有副本）。
 *
 * 上游 HoverPopover 的悬停打开会踩到 Radix 非模态 Popover 的自动聚焦：
 * 打开 → 焦点进入浮层 → 触发器 blur 触发关闭 → Radix 关闭又把焦点还给触发器
 * （tabIndex=0）→ onFocus 再打开 … 于是鼠标移开后提示窗一直在「显示/隐藏」闪烁，
 * 直到在页面上点一下才停。这两条断言分别钉住「不抢焦点」和「关闭不还焦点」。
 */

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('ForkHoverPopover', () => {
  const setup = () =>
    render(
      <div>
        <button type="button">别的按钮</button>
        <ForkHoverPopover
          openOnFocus
          trigger={<span data-tip-trigger>?</span>}
          title="口径说明"
          content={<p>说明正文</p>}
        />
      </div>,
    )

  it('悬停打开不抢焦点', () => {
    setup()
    const trigger = document.querySelector('[data-tip-trigger]')!.parentElement as HTMLElement
    fireEvent.mouseEnter(trigger)
    expect(screen.getByText('说明正文')).toBeTruthy()
    expect(trigger.contains(document.activeElement)).toBe(false)
    const content = screen.getByText('说明正文')
    expect(content.contains(document.activeElement)).toBe(false)
  })

  it('移开后 80ms 关闭，且焦点不回到触发器（否则会开/关无限闪烁）', () => {
    vi.useFakeTimers()
    setup()
    const trigger = document.querySelector('[data-tip-trigger]')!.parentElement as HTMLElement
    fireEvent.mouseEnter(trigger)
    expect(screen.getByText('说明正文')).toBeTruthy()

    fireEvent.mouseLeave(trigger)
    act(() => {
      vi.advanceTimersByTime(200)
    })
    expect(screen.queryByText('说明正文')).toBeNull()
    expect(document.activeElement).not.toBe(trigger)

    // 再等一会儿也不会自己重新弹出来（闪烁循环已经断掉）
    act(() => {
      vi.advanceTimersByTime(1000)
    })
    expect(screen.queryByText('说明正文')).toBeNull()
  })
})
