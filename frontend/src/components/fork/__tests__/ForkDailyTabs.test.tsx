/**
 * 选股页顶部切换条 —— 用户 2026-12-20：三个页面都要有导航页，切换是应用内跳转，
 * 不打开新页面（不整页刷新）。2026-12-31 在「模型预测」后面加了第四项「回避股票」。
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { ForkDailyTabs } from '../ForkDailyTabs'

function Page({ name }: { name: string }) {
  const location = useLocation()
  return (
    <div>
      <span data-testid="page-name">{name}</span>
      <span data-testid="path">{location.pathname}</span>
    </div>
  )
}

describe('ForkDailyTabs', () => {
  it('在 Router 里点 tab 是应用内切换：换路由不整页刷新，aria-current 跟着走', async () => {
    render(
      <MemoryRouter initialEntries={['/pick']}>
        <ForkDailyTabs active="pick" />
        <Routes>
          <Route path="/pick" element={<Page name="pick" />} />
          <Route path="/predict" element={<Page name="predict" />} />
        </Routes>
      </MemoryRouter>,
    )
    expect(screen.getByTestId('page-name').textContent).toBe('pick')
    const predictTab = document.querySelector('a[data-fork-daily-tab="predict"]') as HTMLAnchorElement
    expect(predictTab.getAttribute('href')).toBe('/predict')
    await userEvent.click(predictTab)
    expect(screen.getByTestId('page-name').textContent).toBe('predict')
    expect(screen.getByTestId('path').textContent).toBe('/predict')
  })

  it('不在 Router 里（裸 render）仍渲染四项，退回普通链接', async () => {
    render(<ForkDailyTabs active="pullback" />)
    expect(document.querySelectorAll('a[data-fork-daily-tab]').length).toBe(4)
    expect(document.querySelector('a[data-fork-daily-tab="pullback"]')?.getAttribute('aria-current')).toBe('page')
    expect(document.querySelector('a[data-fork-daily-tab="avoid"]')?.getAttribute('href')).toBe('/avoid')
    expect(screen.getByText('股票推荐')).toBeTruthy()
    expect(screen.getByText('回踩买点')).toBeTruthy()
    expect(screen.getByText('模型预测')).toBeTruthy()
    expect(screen.getByText('回避股票')).toBeTruthy()
  })

  it('「回避股票」排在「模型预测」后面（用户 2026-12-31）', () => {
    render(<ForkDailyTabs active="avoid" />)
    const keys = Array.from(document.querySelectorAll('a[data-fork-daily-tab]')).map(el =>
      el.getAttribute('data-fork-daily-tab'),
    )
    expect(keys).toEqual(['pick', 'pullback', 'predict', 'avoid'])
    expect(document.querySelector('a[data-fork-daily-tab="avoid"]')?.getAttribute('aria-current')).toBe('page')
  })
})
