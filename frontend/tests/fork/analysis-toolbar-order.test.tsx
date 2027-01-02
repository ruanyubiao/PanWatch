import { describe, expect, it } from 'vitest'

/**
 * 分析页工具条里的按钮顺序。
 *
 * 历史：2026-11-11 用户要求「添加股票」从第二行挪到「条件选股」后面；
 * 2026-12-01 又要求**挪到「条件选股」前面**（第 2 条）。以后者为准 ——
 * 两条要求方向相反，这里只钉当前口径，别再按旧的那条改回去。
 *
 * 用源码位置断言而不是渲染断言：这一页 3000+ 行、依赖十几条接口，渲染成本高，
 * 而这里要钉的只是**顺序**这一件事（与 analysis-dialog.test.tsx 里钉「数据分析
 * 排在条件选股前面」同一套做法）。
 */
describe('fork: 分析页工具条按钮顺序', () => {
  const readSource = async () => {
    const { readFileSync } = await import('node:fs')
    return readFileSync(`${process.cwd()}/src/pages/ForkAnalysis.tsx`, 'utf-8')
  }

  it('「添加股票」紧挨在「条件选股」之前（2026-12-01 口径）', async () => {
    const source = await readSource()
    const actionsStart = source.indexOf('const tableToolbarActions')
    const actionsEnd = source.indexOf('const tableToolbarMeta')
    expect(actionsStart).toBeGreaterThan(-1)
    const toolbar = source.slice(actionsStart, actionsEnd)

    const screenIndex = toolbar.indexOf('data-tour="screen-stocks"')
    const addIndex = toolbar.indexOf('data-tour="add-stock"')
    expect(screenIndex).toBeGreaterThan(-1)
    expect(addIndex).toBeGreaterThan(-1)
    expect(addIndex).toBeLessThan(screenIndex)
  })

  it('第二行只剩搜索框：既没有「添加股票」，也没有「刷新」（2026-12-03 第 5、6 条）', async () => {
    const source = await readSource()
    const leadingStart = source.indexOf('const tableToolbarLeading')
    const leadingEnd = source.indexOf('return (', leadingStart)
    const leading = source.slice(leadingStart, leadingEnd)
    // 刷新已搬到第一行、关注前面 —— 第二行行首顶格
    expect(leading).not.toContain('data-tour="refresh-quotes"')
    expect(leading).not.toContain('data-tour="add-stock"')
    expect(leading).toContain('StockSearchBox')
  })

  it('「股票推荐」是模型预测 / 回踩买点 / 股票推荐 三页的唯一入口，且只开新窗口（2026-12-20）', async () => {
    const source = await readSource()
    const actionsStart = source.indexOf('const tableToolbarActions')
    const actionsEnd = source.indexOf('const tableToolbarMeta')
    const toolbar = source.slice(actionsStart, actionsEnd)

    // 三颗按钮已合并成一颗：只剩 /pick 的入口，另两个直接开 /predict、/pullback 的按钮已删
    expect(toolbar).toContain('data-fork-pick-button')
    expect(toolbar).toContain('openPickWindow()')
    expect(toolbar).not.toContain('data-fork-predict-button')
    expect(toolbar).not.toContain('data-fork-pullback-button')
    expect(toolbar).not.toContain('openPredictWindow')
    expect(toolbar).not.toContain('openPullbackWindow')
    // 只开新窗口，页面自己不请求预测接口（列表页/详情页自己读）
    expect(toolbar).not.toContain('getPredictDaily')
  })

  it('「模型预测」列（原「来源」）：值是预测名次，点它新窗口进详情，旧信息进徽章悬停提示', async () => {
    const source = await readSource()
    const start = source.indexOf('const renderMarketSource')
    const end = source.indexOf('/** 操作列', start)
    const cell = source.slice(start, end)
    expect(start).toBeGreaterThan(-1)
    // 数值与链接口径
    expect(cell).toContain('predictStockPath(row.code)')
    expect(cell).toContain('predictScores?.scores?.[row.code]')
    expect(cell).toContain('target="_blank"')
    // 这一格只说预测：原来那行来源文字不并排、也不塞进这一格的 title
    expect(cell).toContain('predictHint(predict.rank_no')
    expect(cell).not.toContain('legacyLine')
    // 没有预测时给「—」，不是 0
    expect(cell).toContain('predictNone')

    // 来源那行改挂到「指标」列徽章的悬停提示（2026-11-25 起：两条同时给，不再二选一）
    const hintStart = source.indexOf('const rowSourceHints')
    const indicatorStart = source.indexOf('const renderMarketIndicator')
    expect(hintStart).toBeGreaterThan(-1)
    const hintBody = source.slice(hintStart, indicatorStart)
    expect(hintBody).toContain('techText')
    expect(hintBody).toContain('aiText')
    expect(hintBody).not.toContain("kind: 'ai'")
    const indicator = source.slice(indicatorStart, source.indexOf('const renderMarketTradeStatus'))
    // 技术面那行**永远**传（有 AI 建议时也不能漏 —— 用户 2026-11-25 指出过）
    expect(indicator).toContain('technicalHint={hint.techText}')
    expect(indicator).toContain('aiHint={hint.aiText}')
  })

  it('「模型预测」列按名次排序：表格拿到 predictRanks，页面不再自己排序', async () => {
    const source = await readSource()
    expect(source).toContain('predictRanks={predictRankMap}')
    // 排序值由页面把预测接口的 map 转一次，表格组件不认识预测接口
    const mapStart = source.indexOf('const predictRankMap')
    expect(mapStart).toBeGreaterThan(-1)
    expect(source.slice(mapStart, mapStart + 400)).toContain('item.rank_no')
  })
})
