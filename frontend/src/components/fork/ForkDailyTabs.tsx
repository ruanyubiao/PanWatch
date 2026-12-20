/**
 * 「股票推荐」(/pick) 与「回踩买点」(/pullback) 两个每日清单页顶部的切换条。
 *
 * 两个页面共用这一条，点哪个就整页跳到哪个地址 —— 不另写路由，也不用 Router 上下文
 * （两个页面的单测是裸 render，没有 Router）。当前页用 aria-current="page" 标出来。
 */
export const FORK_DAILY_TABS_ZH = {
  pick: '股票推荐',
  pullback: '回踩买点',
}

export type ForkDailyTabKey = 'pick' | 'pullback'

const TABS: ReadonlyArray<{ key: ForkDailyTabKey; href: string; label: string }> = [
  { key: 'pick', href: '/pick', label: FORK_DAILY_TABS_ZH.pick },
  { key: 'pullback', href: '/pullback', label: FORK_DAILY_TABS_ZH.pullback },
]

export function ForkDailyTabs({ active }: { active: ForkDailyTabKey }) {
  return (
    <nav className="flex items-center gap-1" data-fork-daily-tabs="1">
      {TABS.map(tab => {
        const isActive = tab.key === active
        return (
          <a
            key={tab.key}
            href={tab.href}
            data-fork-daily-tab={tab.key}
            aria-current={isActive ? 'page' : undefined}
            className={`rounded-lg border px-3 py-1 text-sm font-semibold transition ${
              isActive
                ? 'border-cyan-400/50 bg-cyan-400/15 text-cyan-200'
                : 'border-transparent text-slate-400 hover:border-cyan-400/30 hover:text-cyan-200'
            }`}
          >
            {tab.label}
          </a>
        )
      })}
    </nav>
  )
}
