/**
 * 指标列第三颗徽章：深度分析2 的「观望 42」（用户 2026-11-28 口径）。
 *
 * 钉住四件事：
 *   1. **有数据才画** —— 没做过深度分析2 的票，指标列还是原来那两颗，不多一颗空壳；
 *   2. **位置在所有按钮后面** —— 技术面 → AI → 深度分析2；
 *   3. **文案是「操作建议 + 空格 + 分数」**，分数缺失时只写建议（不能写成「观望 0」）；
 *   4. **点击与「深度分析2」按钮同一个动作**（新窗口打开 /dsa2/代码），
 *      悬停提示沿用 AI 徽章的写法：来源那行在前、原提示在后。
 */
import { fireEvent, render } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { IndicatorBadges } from '@/components/fork/IndicatorBadges'
import { dsaBadgeLabel } from '@/lib/dsa-api'
import type { KlineSummary, SuggestionInfo } from '@panwatch/biz-ui/components/suggestion-badge'

const klineTr = (key: string) =>
  ({
    'actions.buy': '买入',
    'actions.avoid': '回避',
    'actions.watch': '观望',
    'actions.reduce': '减仓',
  })[key] ?? key

const bearishKline = {
  trend: '空头排列',
  macd_status: '死叉',
  recent_5_up: 0,
  change_5d: -3.2,
  change_20d: -5.1,
  ma5: 10.2,
  ma10: 10.8,
  ma20: 11.4,
  support: 9.8,
  resistance: 11.9,
} as unknown as KlineSummary

const suggestion = {
  action: 'reduce',
  action_label: '减仓',
  signal: '放量下跌',
  reason: '跌破 MA20',
  should_alert: true,
  agent_name: 'intraday_monitor',
  agent_label: '盘中监测',
} as unknown as SuggestionInfo

describe('指标列：深度分析2 徽章', () => {
  it('有结果时画第三颗，文案是「操作建议 + 空格 + 分数」', () => {
    const { container } = render(
      <IndicatorBadges
        suggestion={suggestion}
        kline={bearishKline}
        klineTr={klineTr}
        dsa2={{ advice: '观望', score: 42 }}
      />,
    )
    const badge = container.querySelector('[data-fork-dsa2-badge]')
    expect(badge).toBeTruthy()
    expect(badge!.textContent).toContain('观望 42')
  })

  it('没有结果时不多画一颗（不占位、不写「—」）', () => {
    const { container } = render(
      <IndicatorBadges suggestion={suggestion} kline={bearishKline} klineTr={klineTr} />,
    )
    expect(container.querySelector('[data-fork-dsa2-badge]')).toBeNull()
  })

  it('排在所有按钮后面：技术面 → AI → 深度分析2', () => {
    const { container } = render(
      <IndicatorBadges
        suggestion={suggestion}
        kline={bearishKline}
        klineTr={klineTr}
        dsa2={{ advice: '观望', score: 42 }}
      />,
    )
    const row = container.querySelector('[data-fork-indicator-order="technical-first"] > div')
    expect(row).toBeTruthy()
    const text = row!.textContent || ''
    expect(text.indexOf('回避')).toBeLessThan(text.indexOf('减仓'))
    expect(text.indexOf('减仓')).toBeLessThan(text.indexOf('观望 42'))
  })

  it('只有技术面数据、没有 AI 建议时，深度分析2 也跟在后面', () => {
    const { container } = render(
      <IndicatorBadges
        suggestion={null}
        kline={bearishKline}
        klineTr={klineTr}
        dsa2={{ advice: '持有', score: 61 }}
      />,
    )
    const text = container.textContent || ''
    expect(text).toContain('回避')
    expect(text).toContain('持有 61')
    expect(text.indexOf('回避')).toBeLessThan(text.indexOf('持有 61'))
  })

  it('点击与「深度分析2」按钮同一个动作（只调 onOpenDsa2，不误触其他）', () => {
    const onOpenDsa2 = vi.fn()
    const onOpenKline = vi.fn()
    const { container } = render(
      <IndicatorBadges
        suggestion={suggestion}
        kline={bearishKline}
        klineTr={klineTr}
        dsa2={{ advice: '观望', score: 42 }}
        onOpenDsa2={onOpenDsa2}
        onOpenKline={onOpenKline}
      />,
    )
    const button = container.querySelector('[data-fork-dsa2-badge] button')
    expect(button).toBeTruthy()
    fireEvent.click(button!)
    expect(onOpenDsa2).toHaveBeenCalledTimes(1)
    expect(onOpenKline).not.toHaveBeenCalled()
  })

  it('悬停提示：来源那行在前、原提示在后（与 AI 徽章同一写法）', () => {
    const { container } = render(
      <IndicatorBadges
        suggestion={suggestion}
        kline={bearishKline}
        klineTr={klineTr}
        dsa2={{ advice: '观望', score: 42 }}
        dsa2Hint="深度分析2 · 11-25 16:39"
      />,
    )
    const title =
      container.querySelector('[data-fork-dsa2-badge] [title]')?.getAttribute('title') || ''
    expect(title.split('\n')[0]).toBe('深度分析2 · 11-25 16:39')
    expect(title).toContain('深度分析2')
  })

  it('AI 角标前留出空隙（与 AI 徽章同一个理由：角标左溢半颗，会压到前一颗）', () => {
    const { container } = render(
      <IndicatorBadges
        suggestion={suggestion}
        kline={bearishKline}
        klineTr={klineTr}
        dsa2={{ advice: '观望', score: 42 }}
      />,
    )
    const gap = container.querySelector('[data-fork-dsa2-badge-gap]')
    expect(gap).toBeTruthy()
    expect(gap!.className).toContain('pl-2.5')
  })
})

describe('dsaBadgeLabel', () => {
  it('建议 + 空格 + 分数', () => {
    expect(dsaBadgeLabel({ advice: '观望', score: 42 })).toBe('观望 42')
  })

  it('分数缺失时只写建议（不写「观望 0」、不留尾空格）', () => {
    expect(dsaBadgeLabel({ advice: '观望', score: null })).toBe('观望')
    expect(dsaBadgeLabel({ advice: '观望' })).toBe('观望')
  })

  it('小数四舍五入到整数（分数是 0-100 的整数分，不显示 42.4）', () => {
    expect(dsaBadgeLabel({ advice: '持有', score: 42.4 })).toBe('持有 42')
    expect(dsaBadgeLabel({ advice: '持有', score: 42.6 })).toBe('持有 43')
  })
})
