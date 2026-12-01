/**
 * 「条件探索」接口路径的回归测试。
 *
 * 2026-12-01 线上事故：explore-api.ts 的四个函数都写成 `/api/stocks/...`，而 `fetchAPI`
 * 内部还会再拼一次 `/api`，实际请求变成 `/api/api/stocks/...`：
 * - GET 被 SPA 的 index.html 兜底（HTTP 200、不是 JSON）→ 页面报「读取失败: HTTP 200」；
 * - POST 落到 nginx 的静态文件上 → 405「启动失败: Method Not Allowed」。
 *
 * 这条测试直接钉住「交给 fetchAPI 的 path 只能以 /stocks 开头」，因为这类错误在界面上
 * 表现为两个互不相关的报错，很容易被当成两个 bug 分头修。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

const calls: string[] = []

vi.mock('@panwatch/api', () => ({
  fetchAPI: (path: string) => {
    calls.push(path)
    return Promise.resolve({})
  },
}))

import { getExploreHistory, getExploreStatus, saveExploreHistory, startExplore, stopExplore } from '../explore-api'

describe('explore-api 路径前缀', () => {
  beforeEach(() => {
    calls.length = 0
  })

  it('五个端点都只写 /stocks/... ，不重复拼 /api', async () => {
    await getExploreStatus()
    await startExplore({ base_name: null, start_date: '2021-01-04' })
    await stopExplore()
    await getExploreHistory(1, 20)
    await saveExploreHistory(9)
    expect(calls).toEqual([
      '/stocks/screen/explore/status',
      '/stocks/screen/explore/start',
      '/stocks/screen/explore/stop',
      '/stocks/screen/explore/history?page=1&size=20',
      '/stocks/screen/explore/history/9/save',
    ])
    expect(calls.some(path => path.startsWith('/api/'))).toBe(false)
  })
})
