import * as React from 'react'
import { cn } from '@panwatch/base-ui'
import { Popover, PopoverContent, PopoverTrigger } from '@panwatch/base-ui/components/ui/popover'

/**
 * 悬停/聚焦展开的浮层（fork 私有副本，复制自 `@panwatch/base-ui` 的 HoverPopover）。
 *
 * 为什么不直接用上游那份（上游文件零改动原则）：上游的 HoverPopover 没有关掉 Radix
 * Popover 的自动聚焦，悬停打开时会踩到一个「开/关无限循环」：
 *
 * 1. 鼠标移到图标 → `onMouseEnter` → `open=true`；
 * 2. Radix 非模态 Popover 打开时 `FocusScope` 会把焦点移到浮层内容上 → 触发器
 *    `onBlur`（本组件 `openOnFocus` 注册的）在 80ms 后把浮层关掉；
 * 3. Radix 关闭时 `onCloseAutoFocus` 又把焦点还给触发器（`tabIndex=0`）→ 触发
 *    `onFocus` → 再次打开 → 回到第 2 步。
 *
 * 表现就是用户报的「鼠标移开后提示窗自己闪烁，点一下页面才停」——点击让焦点
 * 落到别处，循环才断掉。
 *
 * 修法：悬停态的浮层**不抢焦点、关掉时也不还焦点**（两个 autoFocus 都
 * `preventDefault()`）。键盘路径仍然成立：Tab 聚焦触发器即可打开，Esc / 失焦关闭，
 * 因为内容从未拿走焦点，关掉时也没有焦点需要「恢复」。
 */
interface ForkHoverPopoverProps {
  trigger: React.ReactNode
  title?: React.ReactNode
  content: React.ReactNode
  side?: 'top' | 'bottom'
  align?: 'start' | 'center' | 'end'
  className?: string
  popoverClassName?: string
  openOnFocus?: boolean
}

export function ForkHoverPopover({
  trigger,
  title,
  content,
  side = 'top',
  align = 'center',
  className,
  popoverClassName,
  openOnFocus = false,
}: ForkHoverPopoverProps) {
  const [open, setOpen] = React.useState(false)
  const closeTimer = React.useRef<number | null>(null)

  const clearCloseTimer = React.useCallback(() => {
    if (closeTimer.current != null) {
      window.clearTimeout(closeTimer.current)
      closeTimer.current = null
    }
  }, [])

  const openPopover = React.useCallback(() => {
    clearCloseTimer()
    setOpen(true)
  }, [clearCloseTimer])

  const closePopover = React.useCallback(() => {
    clearCloseTimer()
    closeTimer.current = window.setTimeout(() => setOpen(false), 80)
  }, [clearCloseTimer])

  React.useEffect(() => {
    return () => clearCloseTimer()
  }, [clearCloseTimer])

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <span
          className={cn('inline-flex', className)}
          tabIndex={openOnFocus ? 0 : undefined}
          onMouseEnter={openPopover}
          onMouseLeave={closePopover}
          onFocus={openOnFocus ? openPopover : undefined}
          onBlur={openOnFocus ? closePopover : undefined}
        >
          {trigger}
        </span>
      </PopoverTrigger>
      <PopoverContent
        side={side}
        align={align}
        sideOffset={8}
        onMouseEnter={openPopover}
        onMouseLeave={closePopover}
        // 见文件头注释：不抢焦点、不还焦点，否则悬停移开后会开/关无限闪烁
        onOpenAutoFocus={event => event.preventDefault()}
        onCloseAutoFocus={event => event.preventDefault()}
        className={cn(
          'w-[22rem] max-w-[90vw] rounded-xl border border-border bg-card p-3 shadow-[0_16px_60px_rgba(0,0,0,0.18)]',
          popoverClassName,
        )}
      >
        {title && (
          <div className="text-[12px] font-semibold text-foreground mb-1">{title}</div>
        )}
        <div className="text-[11px] leading-relaxed text-muted-foreground max-h-72 overflow-y-auto pr-1 scrollbar">
          {content}
        </div>
      </PopoverContent>
    </Popover>
  )
}
