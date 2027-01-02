/**
 * 载入条件树时要补齐节点 id（用户 2026-12-03 第 1 条的根因之一）。
 *
 * 库里存的树根节点常常没有 id：id 是前端 `newNodeId()` 生成的，早期版本没把根 id
 * 落库。缺 id 时 `updateNode(rule, undefined)` 的严格相等比较时灵时不灵（折叠点了没反应），
 * `data-fork-screen-*` 属性也会渲染成空 —— 折叠箭头在 DOM 里选不中。
 */
import { describe, expect, it } from 'vitest'

import { ensureIds } from '../screen-rule'

describe('ensureIds', () => {
  it('给没有 id 的根组和子节点都补上字符串 id', () => {
    const tree = {
      type: 'group' as const,
      operator: 'AND' as const,
      children: [
        { type: 'condition' as const, name: 'change_pct', params: { n: 1, min: -9.9, max: 9.9 } },
        {
          type: 'group' as const,
          operator: 'OR' as const,
          children: [
            { type: 'condition' as const, name: 'change_pct', params: { n: 1, min: 1, max: 5 } },
          ],
        },
      ],
    }

    const out = ensureIds(tree as never)

    expect(typeof out.id).toBe('string')
    expect(out.id).toBeTruthy()
    expect(typeof out.children[0].id).toBe('string')
    const nested = out.children[1]
    expect(nested.type).toBe('group')
    if (nested.type === 'group') {
      expect(typeof nested.id).toBe('string')
      expect(typeof nested.children[0].id).toBe('string')
    }
  })

  it('已经有 id 的节点保持原样（不重新生成，避免每次渲染都变）', () => {
    const tree = {
      type: 'group' as const,
      id: 'root-1',
      operator: 'AND' as const,
      children: [{ type: 'condition' as const, id: 'c1', name: 'change_pct', params: { n: 1, min: 0, max: 5 } }],
    }
    const out = ensureIds(tree as never)
    expect(out.id).toBe('root-1')
    expect(out.children[0].id).toBe('c1')
  })
})
