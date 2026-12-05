import { LineChart } from 'lucide-react'
import { Button } from '@panwatch/base-ui/components/ui/button'
import { isBeijingCode } from '@/lib/dsa-api'
import { openAnalogWindow } from '@/lib/analog-api'

export interface AnalogButtonProps {
  symbol: string
  /** 悬停提示，默认「历史曲线对照」 */
  label?: string
}

/**
 * fork：「历史曲线对照」入口（把这只票最近的形态写成条件，去历史里找同类窗口）。
 *
 * 只负责开新窗口 —— 生成条件与回放都在 /analog/:symbol 那一页自己完成，所以
 * 点这颗按钮不发任何请求，也不会卡住当前页。地址口径收在
 * ``analogPath`` 一处，避免各处手拼 URL。
 *
 * 北交所不渲染（股票池排除 bj / 4xx / 8xx / 920xxx）：少一颗按钮，
 * 比让人点进去吃一个 400 好。
 */
export function AnalogButton({ symbol, label = '历史曲线对照' }: AnalogButtonProps) {
  if (isBeijingCode(symbol)) return null
  return (
    <Button
      variant="ghost"
      size="icon"
      className="h-7 w-7 hover:text-primary"
      title={label}
      aria-label={label}
      data-fork-analog-trigger="1"
      onClick={() => openAnalogWindow(symbol)}
    >
      <LineChart className="w-3.5 h-3.5" />
    </Button>
  )
}
