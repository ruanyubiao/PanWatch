"""PanWatch 的 ASGI 应用装配根。

这里是进程启动时唯一创建 :class:`fastapi.FastAPI` 实例的位置。它只连接
HTTP 中间件、认证依赖和各模块 router；具体业务规则仍由 ``modules`` 与
``platform`` 承担，避免把应用入口演变成新的通用业务层。
"""

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

import warnings as _warnings  # fork: 屏蔽 on_event 的 DeprecationWarning（见下方队列启动注册）

from src.modules.administration.api import (
    auth,
    channels,
    datasources,
    health,
    logs,
    mcp,
    onboarding,
    pats,
    providers,
    settings,
)
from src.modules.administration.api.auth import get_current_user
from src.modules.administration.api.settings import get_app_version
from src.modules.notifications import api as notifications_api
from src.modules.assistant import api as assistant_api
from src.modules.assistant.task_runner import assistant_task_runner
from src.modules.assistant.export_jobs import context_export_runner
from src.modules.automation.api import agents, suggestions, templates
from src.modules.market.api import (
    discovery,
    fork_analysis,
    fork_analog,
    fork_avoid,
    fork_dsa,
    fork_explore,
    fork_infer,
    fork_market,
    fork_pick,
    fork_predict,
    fork_pullback,
    fork_rally,
    fork_review,
    fork_screen,
    klines,
    market,
    markets,
    news,
    price_alerts,
    quotes,
    stocks,
)
from src.modules.mobile import api as mobile_api
from src.modules.paper_trading.api import paper_trading
from src.modules.portfolio.api import accounts, dashboard, history, source_imports
from src.modules.research.api import (
    context,
    evaluations,
    insights,
    recommendations,
)
from src.modules.strategy.api import factors
from src.platform.markets.scope import MarketScopeError
from src.web.errors import api_error
from src.web.response import ResponseWrapperMiddleware

# fork: 股票清单里剔掉东财仍返回的「已迁移」旧代码（北交所 43x/83x/87x 换 92xxxx 之后
# 那批死标的）。上游 stock_list.py 零改动，过滤器只在本进程启动时套一层 —— 见
# src/modules/market/fork_catalog.py。必须在任何清单读取之前执行。
from src.modules.market import fork_catalog  # noqa: E402

fork_catalog.install()

app = FastAPI(
    title="PanWatch API",
    version="0.1.0",
    redirect_slashes=False,  # 避免重定向丢失 Authorization header
)

app.add_middleware(ResponseWrapperMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 认证路由（无需登录）
app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(
    mobile_api.create_router(
        get_current_user=get_current_user,
        get_password_hash=auth.get_password_hash,
        get_stored_username=auth.get_stored_username,
        verify_login_credentials=auth.verify_login_credentials,
        get_app_version=get_app_version,
        get_avatar_data_url=settings.avatar_data_url,
        get_portfolio_summary=lambda db: accounts.get_portfolio_summary(db=db),
        get_base_portfolio_summary=lambda db: accounts.get_portfolio_summary(db=db, valuation="base"),
        load_positions_without_quotes=lambda db, account_id: accounts.get_portfolio_summary(
            account_id=account_id, include_quotes=False, db=db,
        ),
        read_agent_health=lambda db: agents.agents_health(include_internal=False, db=db),
        aggregate_klines=klines._aggregate_klines,
    ),
    prefix="/api/mobile/v1",
    tags=["mobile"],
)
# 市场指数（公共数据，无需登录）
app.include_router(market.router, prefix="/api/market", tags=["market"])

# 需要登录的路由
protected = [Depends(get_current_user)]


def require_management_session(user=Depends(get_current_user)) -> None:
    if user is None:
        raise api_error(401, "auth_required", "请先初始化密码并登录")


@app.exception_handler(MarketScopeError)
async def market_scope_error(_request: Request, exc: MarketScopeError):
    return JSONResponse(
        status_code=exc.status_code, content={"detail": {"code": exc.code, "message": exc.message}},
    )


app.include_router(markets.router, prefix="/api/markets", tags=["markets"],
                   dependencies=[Depends(require_management_session)])
app.include_router(onboarding.router, prefix="/api/onboarding", tags=["onboarding"], dependencies=protected)
app.include_router(
    stocks.router, prefix="/api/stocks", tags=["stocks"], dependencies=protected
)
# fork: A 股全市场行情表（分析页的表格）。数据来自本机 MySQL（stock 库），
# 全市场列表一个外网请求都不发；路径 /api/stocks/market-table。
app.include_router(
    fork_market.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: 条件选股（分析页「条件选股」按钮的后端）。同样只读本机 MySQL，
# 路径 /api/stocks/screen；业务逻辑在 src/modules/market/fork_screen/。
app.include_router(
    fork_screen.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: 条件探索（分析页「条件探索」按钮 → /explore 新窗口）。一条任务：开始搜索 /
# 停止搜索；搜索进程是独立进程（scripts/explore_worker.py），状态与历史落 MySQL。
# 路径 /api/stocks/screen/explore/*，业务逻辑在 src/modules/market/fork_screen/explore.py。
app.include_router(
    fork_explore.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: 数据分析（条件在历史上的准确率）。逐日复用 run_screen，结果落
# data/analysis_runs/<条件>/<任务id>/，路径 /api/stocks/analysis/*。
app.include_router(
    fork_analysis.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: 条件推理（在基础条件上自动搜索更优条件）。路径 /api/stocks/infer/*，
# 逻辑在 src/modules/market/fork_infer/，接口在 api/fork_infer.py。
app.include_router(
    fork_infer.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: DSA 风格决策报告（分析页「深度分析2」新窗口）。数据=本机 MySQL + 东财公开
# 接口，模型=库里已配置的 AI service；路径 /api/stocks/dsa/*。
# 业务逻辑在 src/modules/market/fork_dsa/。
app.include_router(
    fork_dsa.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: 每日个股预测（分析页「模型预测」按钮 / 列表 / 详情）。只读 MySQL 的
# stock_predict_daily（由 A 股管道每日 17:00 同步后写入）；路径 /api/stocks/predict/*。
app.include_router(
    fork_predict.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: 大盘复盘（分析页「大盘复盘」按钮 → /review 新窗口）。数据=本机 MySQL + 东财
# 板块公开接口，叙述=库里已配置的 AI service；路径 /api/stocks/review/*。
# 业务逻辑在 src/modules/market/fork_review/。
app.include_router(
    fork_review.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: 历史曲线对照（分析页操作列 → /analog/:symbol 新窗口）。把一只票最近
# N 个交易日的形态写成一条条件，去历史里找同类窗口回放打分，可存成正式条件。
# 路径 /api/stocks/analog/*，业务逻辑在 src/modules/market/fork_analog/。
app.include_router(
    fork_analog.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: 股票推荐（分析页「股票推荐」按钮 → /pick 新窗口）。每天盘后由定时作业
# 生成一份「合格条件 ∩ 模型前 10%」的清单并逐只回放打分，结果只增不删（MySQL）。
# 路径 /api/stocks/pick/*，业务逻辑在 src/modules/market/fork_pick/。
app.include_router(
    fork_pick.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: 回踩买点（分析页「回踩买点」按钮 → /pullback 新窗口）。与股票推荐同一个
# 每日定时链（先推荐、后回踩，串行），规则与价位见 src/modules/market/fork_pullback/。
app.include_router(
    fork_pullback.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork: 回避股票（选股三页之后的第四个 tab → /avoid）。按历史回放里失败概率高的
# 条件取并集，每天盘后跟在「股票推荐 → 回踩买点」之后跑（同一条链）。
# 路径 /api/stocks/avoid/*，业务逻辑在 src/modules/market/fork_avoid/。
app.include_router(
    fork_avoid.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork：大涨数据（分析页「大涨数据」按钮 → /rally 新窗口）。只读 panwatch.rally_event，
# 写库由 scripts/rally_scan.py / rally_score.py 负责，服务进程不写这张表。
# 路径 /api/stocks/rally/*，业务逻辑在 src/modules/market/fork_rally/。
app.include_router(
    fork_rally.router, prefix="/api/stocks", tags=["fork"], dependencies=protected
)
# fork（深度分析2）：队列消费线程随服务启动拉起 —— 否则重启前排队的任务要等到
# 下一次有人点「分析」才会被认领。ensure_started 幂等，重复注册无副作用。
# 用 on_event 而不是 add_event_handler：FastAPI 0.143 已移除后者；告警已在本地屏蔽，
# 免得每次启动往 stderr 打一条 DeprecationWarning。
from src.modules.market.fork_dsa import queue as _fork_dsa2_queue  # noqa: E402
from src.modules.market.fork_review import service as _fork_review_service  # noqa: E402
from src.modules.market.fork_screen import explore as _fork_explore  # noqa: E402

with _warnings.catch_warnings():
    _warnings.simplefilter("ignore", DeprecationWarning)
    app.on_event("startup")(_fork_dsa2_queue.ensure_started)
    # fork（大盘复盘）：把上个进程遗留的 running 标为中断，否则它会一直挡住新的生成
    app.on_event("startup")(_fork_review_service.ensure_started)
    # fork（条件探索）：服务重启后接着上一次没跑完的搜索继续（用户 2026-12-03 第 3 条）。
    # 起一个每分钟巡检的线程；worker 死了（发布、OOM、机器重启）就按日志断点续跑。
    app.on_event("startup")(_fork_explore.ensure_started)
app.include_router(
    quotes.router, prefix="/api/quotes", tags=["quotes"], dependencies=protected
)
app.include_router(
    klines.router, prefix="/api/klines", tags=["klines"], dependencies=protected
)
app.include_router(
    insights.router, prefix="/api/insights", tags=["insights"], dependencies=protected
)
app.include_router(
    accounts.router, prefix="/api", tags=["accounts"], dependencies=protected
)
app.include_router(accounts.private_router, prefix="/api", tags=["accounts"],
                   dependencies=[Depends(require_management_session)])
app.include_router(
    source_imports.create_router(get_current_user=get_current_user, get_jwt_secret=auth.get_jwt_secret),
    prefix="/api/source-imports",
    tags=["source-imports"],
)
app.include_router(
    agents.router, prefix="/api/agents", tags=["agents"], dependencies=protected
)
app.include_router(
    providers.router,
    prefix="/api/providers",
    tags=["providers"],
    dependencies=protected,
)
app.include_router(
    channels.router, prefix="/api/channels", tags=["channels"], dependencies=protected
)
app.include_router(
    datasources.router,
    prefix="/api/datasources",
    tags=["datasources"],
    dependencies=protected,
)
app.include_router(
    settings.router, prefix="/api/settings", tags=["settings"], dependencies=protected
)
app.include_router(
    logs.router, prefix="/api/logs", tags=["logs"], dependencies=protected
)
app.include_router(
    history.router, prefix="/api", tags=["history"], dependencies=protected
)
app.include_router(
    context.router, prefix="/api", tags=["context"], dependencies=protected
)
app.include_router(
    evaluations.router,
    prefix="/api/evaluations",
    tags=["evaluations"],
    dependencies=protected,
)
app.include_router(
    news.router, prefix="/api/news", tags=["news"], dependencies=protected
)
app.include_router(
    suggestions.router,
    prefix="/api/suggestions",
    tags=["suggestions"],
    dependencies=protected,
)
app.include_router(
    templates.router,
    prefix="/api/templates",
    tags=["templates"],
    dependencies=protected,
)

app.include_router(
    discovery.router,
    prefix="/api/discovery",
    tags=["discovery"],
    dependencies=protected,
)
app.include_router(
    price_alerts.router,
    prefix="/api/price-alerts",
    tags=["price-alerts"],
    dependencies=protected,
)
app.include_router(
    recommendations.router,
    prefix="/api/recommendations",
    tags=["recommendations"],
    dependencies=protected,
)
app.include_router(
    dashboard.router,
    prefix="/api/dashboard",
    tags=["dashboard"],
    dependencies=protected,
)
app.include_router(
    factors.router,
    prefix="/api/factors",
    tags=["factors"],
    dependencies=protected,
)
app.include_router(
    health.router,
    prefix="/api/health",
    tags=["health"],
    dependencies=protected,
)
app.include_router(
    paper_trading.router,
    prefix="/api/paper-trading",
    tags=["paper-trading"],
    dependencies=protected,
)
app.include_router(
    assistant_api.router,
    prefix="/api/assistant",
    tags=["assistant"],
    dependencies=protected,
)


app.include_router(notifications_api.router, prefix="/api/notifications", tags=["notifications"], dependencies=protected)

app.router.on_startup.append(assistant_task_runner.recover_pending)
app.router.on_startup.append(context_export_runner.recover_pending)
app.router.on_shutdown.append(context_export_runner.shutdown)
# PAT 管理(需登录):创建/列出/吊销 MCP 用的个人访问令牌
app.include_router(
    pats.router, prefix="/api/pats", tags=["pats"], dependencies=protected
)
# MCP Server:挂在顶层 /mcp(不在 /api/ 下,绕开响应包装中间件保证 JSON-RPC 原样),
# 自带 PAT 鉴权,不走登录 JWT
app.include_router(mcp.router, prefix="/mcp", tags=["mcp"])


@app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
@app.get(
    "/.well-known/oauth-protected-resource/{_resource_path:path}",
    include_in_schema=False,
)
def oauth_protected_resource_metadata(request: Request, _resource_path: str = ""):
    """RFC 9728 元数据:MCP 客户端握手前会探测此端点决定鉴权方式。

    PanWatch 用静态 PAT(无 OAuth server),返回 authorization_servers=[] +
    bearer_methods_supported=["header"],告诉客户端直接用 Authorization Bearer。
    即便不用 OAuth 此端点也必须存在,否则客户端拿到 404 会因 schema 不匹配报错。
    """
    base = str(request.base_url).rstrip("/")
    return {
        "resource": f"{base}/mcp",
        "authorization_servers": [],
        "bearer_methods_supported": ["header"],
    }


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/version")
async def version():
    """获取应用版本号（公开接口）"""
    return {"version": get_app_version()}


# Capture the native context at the assembly root. The server entrypoint can
# be imported as __mp_main__ and server in one reload worker; capturing the
# mutable router context there would nest two complete server startups.
application_lifespan = app.router.lifespan_context
