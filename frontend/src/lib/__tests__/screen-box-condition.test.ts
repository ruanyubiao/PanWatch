/**
 * 箱体（箱体 → 突破 → 回踩）条件的界面口径（2026-12-03 定稿）。
 *
 * 钉住四件事：
 * - 注册表里的默认值就是后端 BoxParams 的默认值（两处不一致会让「保存能用、重开报错」）；
 * - 表单校验与后端同一套中文文案；
 * - 摘要把四段的关键阈值说清楚（箱体天数按分档、突破幅度与量能、回踩窗口）；
 * - 取数根数要覆盖「最大档」，否则大盘股会被静默判 false。
 */
import { describe, expect, it } from 'vitest'

import { CONDITION_DEFS_ZH, formatRule, type BoxParams } from '../screen-rule'

const def = CONDITION_DEFS_ZH.box
const defaults = def.defaults as BoxParams

describe('箱体突破回踩条件定义', () => {
  it('默认值与后端一致', () => {
    expect(defaults).toEqual({
      cap_mid_yi: 150,
      cap_large_yi: 300,
      box_days_small: 60,
      box_days_large: 120,
      pre_days_small: 120,
      pre_days_large: 250,
      pre_drop_pct: 15,
      amp_min: 5,
      amp_max: 35,
      max_disp: 20,
      amt_min_wan: 3000,
      amt_vs_pre_pct: 50,
      pre_amt_days: 60,
      brk_pct: 2,
      brk_chg_pct: 2.5,
      brk_amt_x: 1.8,
      brk_amt_cap_x: 6,
      retest_days: 15,
      retest_tol_pct: 5,
      retest_hold_pct: 2,
      retest_valid_days: 3,
      require_retest: true,
      tol_zone: 15,
      swing: 3,
      min_touch: 2,
      mid_ratio: 50,
      max_slope: 10,
      spike_pct: 2,
    })
  })

  it('默认参数在统计窗口 30 天时也能通过校验', () => {
    // requiredBars 会自己多取（前置+箱体+回踩），所以 W=30 不该卡住 120 日箱体
    expect(def.validate(defaults, 30)).toEqual([])
  })

  it('非法参数给中文错误', () => {
    expect(def.validate({ ...defaults, box_days_small: 10 }, 250)[0]).toContain('中小盘箱体长度')
    expect(def.validate({ ...defaults, amp_min: 40 }, 250)[0]).toContain('振幅下限')
    expect(def.validate({ ...defaults, retest_days: 0 }, 250)[0]).toContain('回踩窗口')
    expect(def.validate({ ...defaults, brk_amt_x: 0 }, 250)).toContain('突破量能倍数需为 0.1 至 50 倍')
    expect(
      def.validate({ ...defaults, cap_mid_yi: 400, cap_large_yi: 300 }, 250)[0],
    ).toContain('市值分档')
  })

  it('摘要写明分档长度、突破幅度与量能、回踩窗口', () => {
    const text = def.summary(defaults)
    expect(text).toContain('箱体 60/120 日')
    expect(text).toContain('突破 +2%')
    expect(text).toContain('量 1.8–6×')
    expect(text).toContain('回踩 ≤15 日')
    expect(def.summary({ ...defaults, require_retest: false })).toContain('不要回踩')
  })

  it('取数根数覆盖最大档（前置 250 + 箱体 120 + 回踩 15）', () => {
    expect(def.requiredBars(defaults)).toBeGreaterThanOrEqual(250 + 120 + 15)
    // 把回踩关掉也仍然够：不能因为 require_retest=false 就少取历史
    expect(def.requiredBars({ ...defaults, require_retest: false })).toBeGreaterThanOrEqual(385)
  })

  it('能在规则树里序列化并回显成一句中文', () => {
    const tree = {
      type: 'group' as const,
      id: 'g1',
      operator: 'AND' as const,
      children: [{ type: 'condition' as const, id: 'c1', name: 'box' as const, params: defaults }],
    }
    const text = formatRule(tree, 30)
    expect(text).toContain('箱体 60/120 日')
  })
})
