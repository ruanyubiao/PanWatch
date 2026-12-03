/**
 * 2026-12-03 这一轮的六条改动，每条一组断言：
 *
 * 1. 第 2 层条件组折叠后**必须留下可见的一行**（用户报「整棵树在 UI 上不显示了」）；
 * 2. 「正在编辑已保存条件「xxx」：改完点「开始选股」查看结果。」整行删掉；
 * 3. 统计窗口 / 市场搬进条件块、「基础筛选」「条件组合」两个标题都删掉（在
 *    ScreenDialogLayout.test.tsx 里钉）；这里补「说明也删了」；
 * 4. 条件搜索三行：开始时间 / 正在计算 / 条件预览（在 ExploreSearchPanel.test.tsx 里钉）；
 * 5. 规则预览统一成「统计窗口30个交易日 AND 全部·不含ST」；
 * 6. 倒数日期只有两种写法：NM（倒数第 N 日 + M 个交易日）与 NF（倒数第 N 日～第 F 日）。
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { ScreenStocksDialog } from '../ScreenStocksDialog'
import { ScreenConditionGroup } from '../ScreenConditionGroup'
import { CONDITION_DEFS_ZH, SCREEN_TEXTS_ZH, formatScopedRule, type GroupNode } from '@/lib/screen-rule'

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
vi.mock('@/lib/screen-presets', async () => {
  const actual = await vi.importActual<typeof import('@/lib/screen-presets')>('@/lib/screen-presets')
  return { ...actual, listPresets: async () => [], listScoreJobs: async () => ({}) }
})
const toastFn = vi.fn()
vi.mock('@panwatch/base-ui/components/ui/toast', () => ({ useToast: () => ({ toast: toastFn }) }))
vi.mock('@panwatch/base-ui/components/ui/confirm-dialog', () => ({ useConfirm: () => async () => true }))

const T = SCREEN_TEXTS_ZH

describe('折叠后的可见性（第 1 条）', () => {
  it('折叠第 2 层条件组后，树和「已折叠」那一行都还在', async () => {
    const group: GroupNode = {
      type: 'group',
      id: 'root',
      operator: 'AND',
      children: [
        {
          type: 'group',
          id: 'g2',
          operator: 'AND',
          collapsed: true,
          children: [
            {
              type: 'condition',
              id: 'c1',
              name: 'change_pct',
              params: { n: 1, min: 2, max: 9 },
            } as never,
          ],
        },
      ],
    }
    render(
      <ScreenConditionGroup
        node={group}
        depth={1}
        isRoot
        tradingDays={30}
        handlers={{
          addCondition: () => {},
          addGroup: () => {},
          setOperator: () => {},
          toggleCollapse: () => {},
          removeGroup: () => {},
          updateCondition: () => {},
          duplicateCondition: () => {},
          removeCondition: () => {},
        }}
        issues={[]}
        submitted={false}
      />,
    )
    // 根组还在
    expect(document.querySelectorAll('[data-fork-screen-group]')).toHaveLength(2)
    // 被折叠的那一层留下了「已折叠 · N 个条件」
    const summary = document.querySelector('[data-fork-screen-collapsed-summary="g2"]')
    expect(summary).toBeTruthy()
    expect(summary?.textContent).toBe(T.collapsedSummary(1))
    // 折叠层的条件本身不渲染（折叠的语义），但表头在
    expect(document.querySelector('[data-fork-screen-group="g2"]')?.textContent).toContain('第 2 层')
  })
})

describe('条件选股弹窗的文案（第 2、3 条）', () => {
  it('不再显示「正在编辑 … 改完点开始选股查看结果」，也没有「基础筛选」的说明', async () => {
    const user = userEvent.setup()
    render(
      <ScreenStocksDialog
        open
        onOpenChange={() => {}}
        asof="2026-12-03"
        presets={[]}
        onResult={() => {}}
        onRefreshPresets={() => {}}
      />,
    )
    await waitForReady(() => expect(document.querySelector('[data-fork-screen-asof]')).toBeTruthy())
    const text = document.body.textContent ?? ''
    expect(text).not.toContain('改完点「开始选股」查看结果')
    expect(text).not.toContain('先在数据库层过滤')
    expect(document.querySelector('[data-fork-screen-hint="build"]')).toBeNull()
    // 条件块里两个标题都不在了
    const ruleScroll = document.querySelector('[data-fork-screen-rule-scroll]') as HTMLElement
    expect(ruleScroll.parentElement?.textContent).not.toContain('条件组合')
    void user
    void screen
  })
})

describe('规则预览与倒数日期写法（第 5、6 条）', () => {
  const rule = {
    type: 'group',
    id: 'root',
    operator: 'AND',
    children: [
      { type: 'condition', id: 'c1', name: 'change_pct', params: { n: 1, min: 2.5, max: 9.9 } },
    ],
  } as unknown as GroupNode

  it('窗口与市场按统一格式拼，不带空格也不带「市场」二字', () => {
    const text = formatScopedRule(rule, 30, { markets: ['sh', 'sz', 'cyb', 'kcb'], include_st: false })
    expect(text.startsWith('统计窗口30个交易日 AND 全部·不含ST AND ')).toBe(true)
    const withSt = formatScopedRule(rule, 30, { markets: ['sh', 'sz', 'cyb', 'kcb'], include_st: true })
    expect(withSt).toContain('全部·含ST')
  })

  it('NF 区间写成「倒数第 F 日～第 N 日」，NM 连续写成「+ M 个交易日」', () => {
    const span = CONDITION_DEFS_ZH.volume_all.summary({ n: 2, m: 5, min: 1, max: 9 } as never, 30)
    expect(span).toContain('倒数第5日～第2日')
    const nm = CONDITION_DEFS_ZH.consecutive_rising.summary({ start: 4, days: 4 } as never, 30)
    expect(nm).toContain('倒数第7日～第4日')
    expect(nm).toContain('连续 4 个交易日')
  })
})
