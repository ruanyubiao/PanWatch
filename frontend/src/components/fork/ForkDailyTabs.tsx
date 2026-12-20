/**
 * 「股票推荐」(/pick)、「回踩买点」(/pullback)、「模型预测」(/predict) 三个选股页
 * 顶部的共用切换条。
 *
 * 样式与主站导航（首页 / 持仓 / 分析 / 助手 / 机会 / 模拟盘）同一套：图标 + 文字，
 * 当前项是带渐变底和描边的胶囊。
 *
 * 切换是**应用内跳转**（react-router 的 Link），不重新加载页面 —— 用户 2026-12-20：
 * 「导航页切换，不需要打开新页面」。不在 Router 里时（单测裸 render）退回普通 <a>。
 * 默认页是「股票推荐」(/pick)。当前页用 aria-current="page" 标出来。
 */
import { Link, useInRouterContext } from 'react-router-dom'
import { Sparkles, TrendingDown, TrendingUp } from 'lucide-react'
import { preloadRoute } from '@/router/page-loaders'

export const FORK_DAILY_TABS_ZH = {
  pick: '股票推荐',
  pullback: '回踩买点',
  predict: '模型预测',
}

export type ForkDailyTabKey = 'pick' | 'pullback' | 'predict'

const TABS: ReadonlyArray<{
  key: ForkDailyTabKey
  href: string
  label: string
  icon: typeof Sparkles
}> = [
  { key: 'pick', href: '/pick', label: FORK_DAILY_TABS_ZH.pick, icon: Sparkles },
  { key: 'pullback', href: '/pullback', label: FORK_DAILY_TABS_ZH.pullback, icon: TrendingDown },
  { key: 'predict', href: '/predict', label: FORK_DAILY_TABS_ZH.predict, icon: TrendingUp },
]

export function ForkDailyTabs({ active }: { active: ForkDailyTabKey }) {
  const inRouter = useInRouterContext()
  return (
    <nav className="flex items-center gap-1" data-fork-daily-tabs="1">
      {TABS.map(tab => {
        const isActive = tab.key === active
        const Icon = tab.icon
        const className = `relative flex items-center gap-1.5 rounded-xl px-2.5 py-2 text-[13px] font-medium transition-all ${
          isActive
            ? 'bg-[linear-gradient(135deg,rgba(34,211,238,0.16),rgba(34,211,238,0.05),rgba(52,211,153,0.07))] text-cyan-100 ring-1 ring-cyan-400/25 shadow-[0_8px_24px_-18px_rgba(34,211,238,0.55)]'
            : 'text-slate-400 hover:bg-white/5 hover:text-cyan-200'
        }`
        const content = (
          <>
            <Icon className={`h-4 w-4 ${isActive ? 'text-cyan-300' : ''}`} />
            <span>{tab.label}</span>
          </>
        )
        const common = {
          'data-fork-daily-tab': tab.key,
          'aria-current': isActive ? ('page' as const) : undefined,
          className,
          onMouseEnter: () => preloadRoute(tab.href),
          onFocus: () => preloadRoute(tab.href),
        }
        // 在 Router 里用 Link：只换路由和组件，不整页刷新（不「打开新页面」）
        return inRouter ? (
          <Link key={tab.key} to={tab.href} {...common}>
            {content}
          </Link>
        ) : (
          <a key={tab.key} href={tab.href} {...common}>
            {content}
          </a>
        )
      })}
    </nav>
  )
}
