/**
 * 新版单分数卡（用户 2026-12-01）：一个分数 + 四数并列，不再分推理段 / 测试段。
 *
 * 钉住两件事：分数照实显示（含负分），以及没有 perf 的老任务仍走原来的两段分显示。
 */
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { AnalysisScoreCard } from '@/components/fork/analysis/AnalysisScoreCard'
import type { Perf20 } from '@/lib/analysis-api'

const perf: Perf20 = {
  horizon: 20,
  n: 736,
  wins: 502,
  p: 68.2,
  avg_win: 9.4,
  avg_loss: 6.1,
  expectancy: 1.23,
  score: 12.3,
}

describe('AnalysisScoreCard 新版单分数', () => {
  it('给了 perf 就只画一张「分数」卡，不出现推理评分 / 验证评分', () => {
    const { container } = render(<AnalysisScoreCard perf={perf} train={66.2} test={61.8} />)
    const text = container.textContent ?? ''
    expect(text).toContain('分数')
    expect(text).toContain('12.3')
    expect(text).toContain('68.2% 胜率')
    expect(text).toContain('736 笔')
    expect(text).not.toContain('推理评分')
    expect(text).not.toContain('验证评分')
  })

  it('负分照实显示，不做截断', () => {
    const { container } = render(
      <AnalysisScoreCard perf={{ ...perf, expectancy: -2.5, score: -25.0, p: 41.0 }} />,
    )
    expect(container.textContent).toContain('-25')
    expect(container.textContent).toContain('-2.50%')
  })

  it('没有 perf 的老任务仍显示两段分', () => {
    const { container } = render(<AnalysisScoreCard train={66.2} test={61.8} />)
    expect(container.textContent).toContain('推理评分')
    expect(container.textContent).toContain('验证评分')
  })
})
