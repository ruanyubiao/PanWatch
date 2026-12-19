/**
 * 显示用股票代号：去掉 sh / sz / bj 前缀（用户 2026-12-18 第 1 条：只需要纯数字）。
 *
 * 库里两种写法都有——股票推荐清单存的是裸代码（000926），行情库 / 历史曲线对照
 * 存的是 sz000926。页面上统一用这一个函数，别各写各的正则。
 */
export function bareCode(symbol?: string | null): string {
  const raw = (symbol || '').trim()
  if (!raw) return ''
  return raw.replace(/^(sh|sz|bj)/i, '').replace(/\.(sh|sz|bj)$/i, '')
}
