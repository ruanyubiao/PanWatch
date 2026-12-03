/**
 * 箱体条件的界面口径（2026-12-03）。
 *
 * 钉住三件事：
 * - 注册表里的默认值就是后端 BoxParams 的默认值（两处不一致会让「保存能用、重开报错」）；
 * - 表单校验与后端同一套中文文案（窗口 20–250、振幅下限 < 上限、容差 1–50%）；
 * - 摘要把「终点偏移」和确认方式说清楚，不让人以为 f 是「倒数第几天」那种 N。
 */
import { describe, expect, it } from 'vitest'

import { CONDITION_DEFS_ZH, formatRule, type BoxParams } from '../screen-rule'

const def = CONDITION_DEFS_ZH.box
const defaults = def.defaults as BoxParams

describe('箱体条件定义', () => {
  it('默认值与后端一致', () => {
    expect(defaults).toEqual({
      n: 60,
      f: 0,
      amp_min: 3,
      amp_max: 35,
      tol_zone: 15,
      swing: 3,
      min_touch: 2,
      mid_ratio: 50,
      max_disp: 20,
      max_slope: 10,
      spike_pct: 0.5,
      mode: 'strict',
    })
  })

  it('默认参数在统计窗口 30 天时也能通过校验', () => {
    // 后端 required_bars 会自己多取到 n+f+1，所以 W=30 不该卡住 60 日箱体
    expect(def.validate(defaults, 30)).toEqual([])
  })

  it('非法参数给中文错误', () => {
    expect(def.validate({ ...defaults, n: 10 }, 250)[0]).toContain('箱体窗口')
    expect(def.validate({ ...defaults, amp_min: 40 }, 250)[0]).toContain('振幅下限')
    expect(def.validate({ ...defaults, tol_zone: 60 }, 250)[0]).toContain('触碰容差')
    expect(def.validate({ ...defaults, swing: 0 }, 250)[0]).toContain('摆动窗口')
  })

  it('摘要写明窗口、振幅、容差与确认方式', () => {
    expect(def.summary(defaults)).toBe('箱体 60 日 · 振幅 3–35% · 容差 15% 箱高 · 摆动点 3 根')
    expect(def.summary({ ...defaults, f: 1, mode: 'base' })).toContain('截至倒数第 1 日')
    expect(def.summary({ ...defaults, f: 1, mode: 'base' })).toContain('只看触碰')
  })

  it('需要的根数 = n + f + 1', () => {
    expect(def.requiredBars(defaults)).toBe(61)
    expect(def.requiredBars({ ...defaults, n: 120, f: 2 })).toBe(123)
  })

  it('能在规则树里序列化并回显成一句中文', () => {
    const tree = {
      type: 'group' as const,
      id: 'g1',
      operator: 'AND' as const,
      children: [{ type: 'condition' as const, id: 'c1', name: 'box' as const, params: defaults }],
    }
    const text = formatRule(tree, 30)
    expect(text).toContain('箱体 60 日')
  })
})
