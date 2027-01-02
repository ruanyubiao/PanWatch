import { lazy } from 'react'

export const pageLoaders = {
  login: () => import('@/pages/Login'),
  // fork：分析页 —— A 股全市场行情表（读本机 MySQL），挂在 /analysis
  forkAnalysis: () => import('@/pages/ForkAnalysis'),
  // fork：条件分析完整报告（/analysis/report/:runId，弹窗里「查看完整报告」开在新标签页）
  forkAnalysisReport: () => import('@/pages/ForkAnalysisReport'),
  // fork：任务详情独立页（/analysis/task/:kind/:runId，历史任务点一行开在新窗口）
  forkAnalysisTask: () => import('@/pages/ForkAnalysisTask'),
  // fork：深度分析2（/dsa2/:symbol，DSA 风格决策报告，新窗口打开）
  forkDsa2: () => import('@/pages/ForkDsa2'),
  // fork：模型预测（/predict 列表 + /predict/:code 详情，都是新窗口的独立页）
  forkPredict: () => import('@/pages/ForkPredict'),
  forkPredictDetail: () => import('@/pages/ForkPredictDetail'),
  // fork：大盘复盘（/review，左列每日列表 + 右侧详情，新窗口打开）
  forkReview: () => import('@/pages/ForkMarketReview'),
  // fork：条件探索（/explore，一条任务：开始/停止搜索 + 历史条件分页）
  forkExplore: () => import('@/pages/ForkExplore'),
  // fork：历史曲线对照（/analog/:symbol，把一只票的形态写成条件再回放历史）
  forkAnalog: () => import('@/pages/ForkAnalog'),
  // fork：股票推荐（/pick，左列日期 + 右侧清单，新窗口打开）
  forkPick: () => import('@/pages/ForkPick'),
  // fork：回踩买点（/pullback，左列日期 + 右侧清单，新窗口打开）
  forkPullback: () => import('@/pages/ForkPullback'),
  // fork：回避股票（/avoid，左列日期 + 右侧回避清单，多一颗「失败条件列表」）
  forkAvoid: () => import('@/pages/ForkAvoid'),
  forkRally: () => import('@/pages/ForkRally'),
  dashboard: () => import('@/pages/Dashboard'),
  gettingStarted: () => import('@/pages/GettingStarted'),
  stocks: () => import('@/pages/Stocks'),
  opportunities: () => import('@/pages/Opportunities'),
  paperTrading: () => import('@/pages/PaperTrading'),
  assistant: () => import('@/pages/Assistant'),
  alerts: () => import('@/pages/PriceAlerts'),
  agents: () => import('@/pages/Agents'),
  evaluations: () => import('@/pages/Evaluations'),
  history: () => import('@/pages/History'),
  dataSources: () => import('@/pages/DataSources'),
  mcpAccess: () => import('@/pages/McpAccess'),
  settings: () => import('@/pages/Settings'),
  analysisDetail: () => import('@/pages/AnalysisDetail'),
} as const

export type RouteKey = keyof typeof pageLoaders

export const routePages = {
  LoginPage: lazy(pageLoaders.login),
  // fork：分析页
  ForkAnalysisPage: lazy(pageLoaders.forkAnalysis),
  ForkAnalysisReportPage: lazy(pageLoaders.forkAnalysisReport),
  ForkAnalysisTaskPage: lazy(pageLoaders.forkAnalysisTask),
  // fork：深度分析2
  ForkDsa2Page: lazy(pageLoaders.forkDsa2),
  // fork：模型预测（列表 / 详情）
  ForkPredictPage: lazy(pageLoaders.forkPredict),
  ForkPredictDetailPage: lazy(pageLoaders.forkPredictDetail),
  // fork：大盘复盘
  ForkReviewPage: lazy(pageLoaders.forkReview),
  // fork：条件探索
  ForkExplorePage: lazy(pageLoaders.forkExplore),
  // fork：历史曲线对照
  ForkAnalogPage: lazy(pageLoaders.forkAnalog),
  // fork：股票推荐
  ForkPickPage: lazy(pageLoaders.forkPick),
  ForkPullbackPage: lazy(pageLoaders.forkPullback),
  ForkAvoidPage: lazy(pageLoaders.forkAvoid),
  ForkRallyPage: lazy(pageLoaders.forkRally),
  DashboardPage: lazy(pageLoaders.dashboard),
  GettingStartedPage: lazy(pageLoaders.gettingStarted),
  StocksPage: lazy(pageLoaders.stocks),
  OpportunitiesPage: lazy(pageLoaders.opportunities),
  PaperTradingPage: lazy(pageLoaders.paperTrading),
  AssistantPage: lazy(pageLoaders.assistant),
  PriceAlertsPage: lazy(pageLoaders.alerts),
  AgentsPage: lazy(pageLoaders.agents),
  EvaluationsPage: lazy(pageLoaders.evaluations),
  HistoryPage: lazy(pageLoaders.history),
  DataSourcesPage: lazy(pageLoaders.dataSources),
  McpAccessPage: lazy(pageLoaders.mcpAccess),
  SettingsPage: lazy(pageLoaders.settings),
  AnalysisDetailPage: lazy(pageLoaders.analysisDetail),
} as const

const routeMatchers: Array<{ key: RouteKey; matches: (pathname: string) => boolean }> = [
  { key: 'login', matches: pathname => pathname === '/login' },
  { key: 'dashboard', matches: pathname => pathname === '/' },
  { key: 'gettingStarted', matches: pathname => pathname === '/getting-started' },
  { key: 'stocks', matches: pathname => pathname === '/portfolio' },
  // fork: /analysis 预加载的是分析页（不是上游 Stocks）
  { key: 'forkAnalysis', matches: pathname => pathname === '/analysis' },
  { key: 'opportunities', matches: pathname => pathname === '/opportunities' },
  { key: 'paperTrading', matches: pathname => pathname === '/paper-trading' },
  { key: 'assistant', matches: pathname => pathname === '/assistant' || pathname.startsWith('/assistant/') },
  { key: 'alerts', matches: pathname => pathname === '/alerts' },
  { key: 'agents', matches: pathname => pathname === '/agents' },
  { key: 'evaluations', matches: pathname => pathname === '/evaluations' },
  { key: 'history', matches: pathname => pathname === '/history' },
  { key: 'dataSources', matches: pathname => pathname === '/datasources' },
  { key: 'mcpAccess', matches: pathname => pathname === '/mcp-access' },
  { key: 'settings', matches: pathname => pathname === '/settings' },
  // fork：报告页必须排在 analysisDetail 前面 —— 后者吃所有 /analysis/ 前缀
  { key: 'forkAnalysisReport', matches: pathname => pathname.startsWith('/analysis/report/') },
  { key: 'forkAnalysisTask', matches: pathname => pathname.startsWith('/analysis/task/') },
  // fork：深度分析2（新窗口的独立页，不吃主布局）
  { key: 'forkDsa2', matches: pathname => pathname.startsWith('/dsa2/') },
  // fork：模型预测（先详情后列表 —— /predict/000975 也满足 /predict）
  { key: 'forkPredictDetail', matches: pathname => pathname.startsWith('/predict/') },
  { key: 'forkPredict', matches: pathname => pathname === '/predict' || pathname === '/predict/' },
  // fork：大盘复盘（新窗口的独立页，不吃主布局）
  { key: 'forkReview', matches: pathname => pathname === '/review' || pathname === '/review/' },
  { key: 'forkExplore', matches: pathname => pathname === '/explore' || pathname === '/explore/' },
  // fork：历史曲线对照（新窗口的独立页，无导航、无返回）
  { key: 'forkAnalog', matches: pathname => pathname.startsWith('/analog/') },
  // fork：股票推荐（新窗口的独立页，无导航）
  { key: 'forkPick', matches: pathname => pathname === '/pick' || pathname === '/pick/' },
  { key: 'forkRally', matches: pathname => pathname === '/rally' || pathname === '/rally/' },
  { key: 'forkPullback', matches: pathname => pathname === '/pullback' || pathname === '/pullback/' },
  { key: 'analysisDetail', matches: pathname => pathname.startsWith('/analysis/') },
]

export function resolveRouteKey(pathname: string): RouteKey | null {
  return routeMatchers.find(({ matches }) => matches(pathname))?.key || null
}

export function preloadRoute(pathname: string): void {
  const key = resolveRouteKey(pathname)
  if (!key) return
  void pageLoaders[key]().catch(() => {})
}
