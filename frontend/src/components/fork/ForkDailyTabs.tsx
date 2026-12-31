/**
 * 「股票推荐」(/pick)、「回踩买点」(/pullback)、「模型预测」(/predict)、「回避股票」(/avoid)
 * 四个选股页顶部的共用切换条。
 *
 * 布局（用户 2026-12-20 第 1 条）：按钮**居中、单独一行**（`w-full justify-center`），
 * 说明文字与「立即生成」另起一行。
 *
 * 样式照首页导航栏（App.tsx 的 desktop nav）那套结构：外层 `relative` 负责定位，
 * 里面两层 `span` —— 一层绝对定位的渐变底 + 描边 + 阴影（当前项才有），一层
 * `relative` 的图标 + 文字（当前项 text 亮、图标着色；非当前项 hover 才有底色）。
 * 首页用的是 hsl(var(--primary)) 主题色，这两个页面是固定深色底（#080c16），
 * 所以色值换成同一套的青色 / 翠色，避免浅色主题下 token 变深看不清。
 *
 * 切换是**应用内跳转**（react-router 的 Link），不重新加载页面 —— 用户 2026-12-20：
 * 「导航页切换，不需要打开新页面」。不在 Router 里时（单测裸 render）退回普通 <a>。
 * 默认页是「股票推荐」(/pick)。当前页用 aria-current="page" 标出来。
 */
import { Link, useInRouterContext } from 'react-router-dom'
import { ShieldAlert, Sparkles, TrendingDown, TrendingUp } from 'lucide-react'
import { preloadRoute } from '@/router/page-loaders'

export const FORK_DAILY_TABS_ZH = {
  pick: '股票推荐',
  pullback: '回踩买点',
  predict: '模型预测',
  avoid: '回避股票',
}

export type ForkDailyTabKey = 'pick' | 'pullback' | 'predict' | 'avoid'

const TABS: ReadonlyArray<{
  key: ForkDailyTabKey
  href: string
  label: string
  icon: typeof Sparkles
}> = [
  { key: 'pick', href: '/pick', label: FORK_DAILY_TABS_ZH.pick, icon: Sparkles },
  { key: 'pullback', href: '/pullback', label: FORK_DAILY_TABS_ZH.pullback, icon: TrendingDown },
  { key: 'predict', href: '/predict', label: FORK_DAILY_TABS_ZH.predict, icon: TrendingUp },
  { key: 'avoid', href: '/avoid', label: FORK_DAILY_TABS_ZH.avoid, icon: ShieldAlert },
]

export function ForkDailyTabs({ active }: { active: ForkDailyTabKey }) {
  const inRouter = useInRouterContext()
  return (
    <div className="flex w-full justify-center" data-fork-daily-tabs-wrap="1">
      <nav className="flex items-center gap-1" data-fork-daily-tabs="1">
        {TABS.map(tab => {
          const isActive = tab.key === active
          const Icon = tab.icon
          const common = {
            'data-fork-daily-tab': tab.key,
            'aria-current': isActive ? ('page' as const) : undefined,
            className: 'relative',
            onMouseEnter: () => preloadRoute(tab.href),
            onFocus: () => preloadRoute(tab.href),
          }
          const content = (
            <>
              {/* 第一层：当前项的渐变底 + 描边 + 阴影（与首页导航同一个写法） */}
              <span
                aria-hidden
                className={`absolute inset-0 rounded-xl transition-all ${
                  isActive
                    ? 'bg-[linear-gradient(135deg,rgba(34,211,238,0.16),rgba(34,211,238,0.04),rgba(52,211,153,0.07))] ring-1 ring-cyan-400/25 shadow-[0_8px_24px_-18px_rgba(34,211,238,0.55)]'
                    : 'bg-transparent'
                }`}
              />
              {/* 第二层：图标 + 文字 */}
              <span
                className={`relative flex items-center gap-1.5 rounded-xl px-3 py-2 text-[13px] font-medium transition-all ${
                  isActive
                    ? 'text-cyan-50'
                    : 'text-slate-400 hover:bg-white/5 hover:text-cyan-100'
                }`}
              >
                <Icon className={`h-4 w-4 ${isActive ? 'text-cyan-300' : ''}`} />
                <span>{tab.label}</span>
              </span>
            </>
          )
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
    </div>
  )
}
