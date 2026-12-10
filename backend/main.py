import asyncio
import logging
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from backend.config import get_settings
from backend.database import (
    auth_engine,
    auth_session_factory,
    check_auth_db_connection,
    check_db_connection,
    check_event_db_connection,
    db_clock_offset_seconds,
    engine,
    event_engine,
)
from backend.routes import (
    ai,
    analytics,
    auth,
    bi,
    data_import,
    export,
    monitor,
    order_events,
    orders,
    products,
    rfm,
)
from backend.routes.monitor import (
    _load_rag_stats,
    detailed_health,
    record_request,
    render_backend_prometheus,
    render_rag_prometheus,
)
from backend.services.rfm_service import RfmDataUnavailableError
from backend.utils.auth import (
    SCOPE_ADMIN_MANAGE,
    SCOPE_DATA_IMPORT,
    SCOPE_DATA_READ,
    Principal,
    ensure_bootstrap_users,
    load_principal_from_token,
    require_scope,
)
from backend.utils.cache import (
    check_redis_health,
    cleanup_memory_cache,
    close_redis,
    init_redis,
)
from backend.utils.cache import clear as clear_cache
from backend.utils.rate_limiter import check_rate_limit
from backend.utils.event_metrics import render_prometheus
from backend.utils.logging_config import reset_request_id, set_request_id, setup_logging

settings = get_settings()
setup_logging(settings.log_format)
logger = logging.getLogger(__name__)


_CACHE_CLEANUP_INTERVAL = 300

# 常见进程管理器暴露 worker 数量的环境变量；uvicorn 还可能直接出现在 argv。
_WORKER_ENV_VARS = ("WEB_CONCURRENCY", "GUNICORN_WORKERS", "UVICORN_WORKERS")


def _positive_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    try:
        value = int(raw.strip())
    except ValueError:
        return None
    return value if value > 0 else None


def _detect_worker_count() -> int:
    """尽力检测多 worker 启动；不同进程管理器的暴露方式并不统一。"""
    counts: list[int] = []
    for name in _WORKER_ENV_VARS:
        value = _positive_int(os.environ.get(name))
        if value is not None:
            counts.append(value)
    for index, arg in enumerate(sys.argv):
        if arg == "--workers" and index + 1 < len(sys.argv):
            value = _positive_int(sys.argv[index + 1])
        elif arg.startswith("--workers="):
            value = _positive_int(arg.partition("=")[2])
        else:
            continue
        if value is not None:
            counts.append(value)
    return max(counts, default=1)


def _enforce_single_worker() -> None:
    """多 worker 会让进程内限流/AI 并发按倍数放大，默认拒绝启动。"""
    workers = _detect_worker_count()
    if workers <= 1:
        logger.info("✅ 单 worker 模式：限流与 AI 并发为进程内计数")
        return
    if not settings.allow_multi_worker:
        raise RuntimeError(
            f"检测到 {workers} 个 worker：限流、AI 并发与每日额度均为进程内计数，"
            "多 worker 会按 worker 数量放大配额。"
            "如确认要这样部署，请设置 ALLOW_MULTI_WORKER=true 并自行承担配额放大。"
        )
    logger.warning(
        "⚠️ 多 worker 模式（%d workers）：进程内限流/并发会按 worker 放大，"
        "已通过 ALLOW_MULTI_WORKER=true 显式放行",
        workers,
    )


def _enforce_ai_db_account() -> None:
    """AI SQL 只读账号必须在 API 启动时存在。

    放在 API lifespan 而不是全局 Settings：Alembic/db-migrate、导入脚本只需要
    迁移/主库账号，不应被 AI 配置缺失阻断；而 API 一旦回落主库账号执行 LLM SQL，
    三层 SQL 防护就退化为纯字符串层。
    """
    if not settings.debug and not settings.ai_db_user:
        raise RuntimeError(
            "生产环境必须配置 AI_DB_USER（仅 SELECT 的只读账号），"
            "禁止回落主库账号执行 AI 生成的 SQL"
        )


async def _cache_cleanup_task():
    while True:
        await asyncio.sleep(_CACHE_CLEANUP_INTERVAL)
        try:
            removed = cleanup_memory_cache()
            if removed > 0:
                logger.info(f"🧹 内存缓存清理: 移除 {removed} 个过期键")
        except Exception:
            logger.exception("缓存清理循环发生未预期异常")


@asynccontextmanager
async def lifespan(app: FastAPI):
    _enforce_single_worker()
    _enforce_ai_db_account()
    logger.info("🚀 AI Commerce Intelligence Platform v%s 启动中...", settings.app_version)
    if not await check_db_connection():
        # 生产 API 不应以“表面存活、业务接口全部失败”的状态继续运行。
        raise RuntimeError("数据库连接失败，终止后端启动")
    clock_offset = await db_clock_offset_seconds()
    if clock_offset:
        # 应用写 UTC-naive，MySQL 的 CURRENT_TIMESTAMP 默认值却按会话时区；
        # 非 0 偏移会让 memory/episode 等依赖 server_default 的列混用两套时间。
        logger.warning(
            "⚠️ MySQL 会话时区相对 UTC 偏移 %s 秒；请设置 --default-time-zone=+00:00",
            clock_offset,
        )
    logger.info("✅ 数据库连接检查完成")
    if not await check_event_db_connection():
        raise RuntimeError("事件数据库连接失败，终止后端启动")
    if not await check_auth_db_connection():
        raise RuntimeError("认证数据库连接失败，终止后端启动")
    async with auth_session_factory() as auth_db:
        await ensure_bootstrap_users(auth_db)

    if settings.redis_enabled:
        redis_ok = await init_redis(settings.redis_url)
        if redis_ok:
            await clear_cache()
            logger.info("✅ Redis 缓存已清空，避免数据版本切换后命中旧值")
            logger.info("✅ Redis 缓存已启用")
        else:
            logger.warning("⚠️ Redis 连接失败，使用内存缓存降级模式")
    else:
        logger.info("ℹ️ Redis 未启用，使用内存缓存")

    cleanup_task = asyncio.create_task(_cache_cleanup_task())

    yield

    cleanup_task.cancel()
    try:
        await cleanup_task
    except asyncio.CancelledError:
        pass
    await close_redis()
    await engine.dispose()
    await event_engine.dispose()
    await auth_engine.dispose()
    logger.info("👋 数据库连接池已关闭")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="""
## AI Commerce Intelligence Platform API v1.0.3

基于10万+电商订单数据，提供数据查询、分析、AI智能查询和数据导出功能。

### 功能模块
- **认证系统**：JWT Token 认证，保护敏感接口
- **订单查询**：订单列表、详情、条件筛选
- **商品与用户**：商品销售排名、用户消费排名
- **数据分析**：销售总览、趋势、热销商品、用户行为、平台分析
- **AI助手**：自然语言查询（Text-to-SQL）
- **数据导出**：CSV/Excel格式导出
- **监控**：实时指标、详细健康检查
- **RFM用户画像**：RFM模型分群、用户价值评估、流失预警

### 安全特性
- JWT Bearer Token 认证
- API 请求频率限制（Rate Limiting）
- SQL 注入防护（LIKE 转义）
- 敏感数据过滤（AI 查询脱敏）
- 响应缓存（热门查询加速）

### 技术栈
FastAPI + SQLAlchemy (async) + MySQL + LangChain + DeepSeek + Pydantic v2
    """,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_SKIP_RATE_LIMIT_PATHS = (
    "/docs", "/redoc", "/health", "/health-panel", "/livez", "/readyz", "/",
    "/demo", "/openapi.json", "/monitor", "/metrics", "/login", "/logout",
    # Nginx auth_request 会为每个静态资源/WebSocket 握手发起子请求，
    # 若计入限流桶会让正常浏览快速触发 429。
    "/api/auth/verify",
)


def _set_security_headers(response) -> None:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"


_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def _request_id_from(request: Request) -> str:
    value = request.headers.get("X-Request-ID", "").strip()
    return value if _REQUEST_ID_RE.fullmatch(value) else uuid4().hex


@app.middleware("http")
async def logging_and_rate_limit_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable],
):
    request_id = _request_id_from(request)
    request.state.request_id = request_id
    token = set_request_id(request_id)
    try:
        return await _handle_request(request, call_next, request_id)
    finally:
        reset_request_id(token)


async def _handle_request(
    request: Request,
    call_next: Callable[[Request], Awaitable],
    request_id: str,
):
    start = time.time()

    # CORS 预检请求不占用限流配额，避免浏览器每次跨域调用都被计数
    if (
        request.method == "OPTIONS" or request.url.path in _SKIP_RATE_LIMIT_PATHS
        or request.url.path.startswith("/internal/")
    ):
        response = await call_next(request)
        duration = (time.time() - start) * 1000
        response.headers["X-Request-ID"] = request_id
        _set_security_headers(response)
        logger.info(f"{request.method} {request.url.path} - {response.status_code} - {duration:.1f}ms")
        return response

    try:
        shared = getattr(request.app.state, "shared_limits", None)
        if shared is None:
            limit_info = check_rate_limit(request, trust_proxy_headers=settings.trust_proxy_headers)
        else:
            limit_info = await shared.ip(request, settings.trust_proxy_headers)
    except HTTPException as exc:
        response = JSONResponse(
            status_code=exc.status_code,
            content={
                "error_code": "RATE_LIMITED" if exc.status_code == 429 else "RATE_LIMIT_UNAVAILABLE",
                "message": str(exc.detail),
            },
            headers=exc.headers,
        )
        response.headers["X-Request-ID"] = request_id
        _set_security_headers(response)
        return response

    response = await call_next(request)
    duration = (time.time() - start) * 1000

    response.headers["X-RateLimit-Limit"] = str(limit_info["limit"])
    response.headers["X-RateLimit-Remaining"] = str(limit_info["remaining"])
    response.headers["X-RateLimit-Reset"] = str(limit_info["reset"])
    response.headers["X-Response-Time"] = f"{duration:.1f}ms"
    response.headers["X-Request-ID"] = request_id
    _set_security_headers(response)

    record_request(request.url.path, response.status_code, duration)

    log_level = logging.WARNING if response.status_code >= 400 else logging.INFO
    logger.log(log_level, f"{request.method} {request.url.path} - {response.status_code} - {duration:.1f}ms")
    return response


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception(f"未处理异常: {request.method} {request.url.path}")
    response = JSONResponse(
        status_code=500,
        content={
            "error_code": "INTERNAL_ERROR",
            "message": "服务器内部错误",
            "detail": str(exc) if settings.debug else None,
        },
    )
    response.headers["X-Request-ID"] = getattr(request.state, "request_id", "-")
    _set_security_headers(response)
    return response


@app.exception_handler(RfmDataUnavailableError)
async def rfm_unavailable_handler(request: Request, exc: RfmDataUnavailableError):
    """数据库暂无订单数据时返回 503 而非 500，避免错误结果被缓存固化。"""
    logger.info(f"RFM 数据不可用: {exc}")
    return JSONResponse(
        status_code=503,
        content={
            "error_code": "RFM_DATA_UNAVAILABLE",
            "message": str(exc),
        },
    )


app.include_router(auth.router)
app.include_router(orders.router)
app.include_router(order_events.router)
app.include_router(data_import.router)
app.include_router(products.router)
app.include_router(analytics.router)
app.include_router(bi.router)
app.include_router(ai.router)
app.include_router(export.router)
app.include_router(monitor.router)
app.include_router(rfm.router)


_DEMO_DIR = os.path.dirname(os.path.abspath(__file__))
_STATIC_DIR = os.path.join(_DEMO_DIR, "static")
_FAVICON_PATH = os.path.join(_STATIC_DIR, "favicon.svg")

# 挂载静态资源目录：图标与首页所需的数据快照（如 data/agent-trace-snapshot.json）由此提供。
app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")


@app.get("/", tags=["系统"])
async def root() -> FileResponse:
    return FileResponse(os.path.join(_STATIC_DIR, "index.html"))


@app.get("/login", include_in_schema=False)
async def login_page() -> FileResponse:
    """统一登录页：写入 HttpOnly Cookie，供 /ai/ 与 /BI/ 的 auth_request 使用。

    页面本身包含认证交互，必须禁用缓存，避免升级后浏览器继续使用旧版表单。
    """
    response = FileResponse(os.path.join(_STATIC_DIR, "login.html"))
    response.headers["Cache-Control"] = "no-store"
    return response


async def _scoped_page(
    request: Request,
    *,
    next_path: str,
    scope: str,
    filename: str,
) -> FileResponse | RedirectResponse:
    """服务端校验页面会话与权限，避免只靠前端按钮隐藏入口。"""
    token = request.cookies.get(settings.auth_cookie_name, "").strip()
    principal = None
    if token:
        delegate = getattr(request.app.state, "page_principal", None)
        if delegate is None:
            async with auth_session_factory() as auth_db:
                principal = await load_principal_from_token(auth_db, token)
        else:
            try:
                principal = await delegate(request)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
    if principal is None:
        return RedirectResponse(f"/login?next={next_path}", status_code=303)
    if not principal.has_scope(scope):
        raise HTTPException(status_code=403, detail=f"缺少权限：{scope}")
    response = FileResponse(os.path.join(_STATIC_DIR, filename))
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/workspace", include_in_schema=False, response_model=None)
async def workspace_page(request: Request) -> FileResponse | RedirectResponse:
    """经营工作台在服务端校验浏览器会话，未登录时返回安全登录回跳。"""
    return await _scoped_page(
        request,
        next_path="/workspace",
        scope=SCOPE_DATA_READ,
        filename="workspace.html",
    )


@app.get("/workspace/import", include_in_schema=False, response_model=None)
async def workspace_import_page(request: Request) -> FileResponse | RedirectResponse:
    """数据导入页：服务端强制校验 data:import，无权限直接 403。"""
    return await _scoped_page(
        request,
        next_path="/workspace/import",
        scope=SCOPE_DATA_IMPORT,
        filename="import.html",
    )


@app.get("/logout", include_in_schema=False)
async def logout_page(request: Request) -> RedirectResponse:
    """页面与 AI 助手共用退出入口：必须吊销 Token，而不只是删 Cookie。

    只删 Cookie 会让已泄露的 Bearer Token 在 jwt_expire_minutes 内继续可用，
    违反「登出必须吊销 Token」；与 POST /api/auth/logout 复用同一段吊销逻辑。
    """
    async with auth_session_factory() as auth_db:
        await auth.revoke_session(request, auth_db)
    redirect = RedirectResponse("/login", status_code=303)
    auth.clear_session_cookie(redirect)
    redirect.headers["Cache-Control"] = "no-store"
    return redirect


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> FileResponse:
    """返回真实站点图标。

    早期实现在此返回 204：状态码不再是 404，但浏览器依旧拿不到任何图标，
    属于「隐藏问题」而非修复。现在两个路径都返回真实 SVG 图标内容。
    """
    return FileResponse(_FAVICON_PATH, media_type="image/svg+xml")


@app.get("/favicon.svg", include_in_schema=False)
async def favicon_svg() -> FileResponse:
    """现代浏览器使用的矢量图标，同时在 index.html 中显式声明。"""
    return FileResponse(_FAVICON_PATH, media_type="image/svg+xml")


@app.get("/health", tags=["系统"])
async def health_check() -> dict:
    db_ok = await check_db_connection()
    return {"status": "healthy" if db_ok else "degraded", "database": "connected" if db_ok else "disconnected"}


@app.get("/livez", tags=["系统"])
async def liveness_check() -> dict:
    """存活性探针：不访问任何依赖。

    数据库抖动时不应触发容器重启；依赖不可用由 /readyz 表达。
    """
    return {"status": "alive"}


async def _redis_ready() -> bool:
    """Redis 是会话与缓存的强依赖；启用状态下 ping 失败即视为未就绪。"""
    if not settings.redis_enabled:
        return True
    try:
        return (await check_redis_health()).get("status") == "ok"
    except Exception:
        return False


async def _readiness_checks() -> dict[str, bool]:
    """四个依赖分别探测，避免只看主库而掩盖认证/事件库/Redis 故障。"""
    results = await asyncio.gather(
        check_db_connection(),
        check_event_db_connection(),
        check_auth_db_connection(),
        _redis_ready(),
        return_exceptions=True,
    )
    names = ("database", "event_database", "auth_database", "redis")
    return {
        name: result is True
        for name, result in zip(names, results, strict=True)
    }


@app.get("/readyz", tags=["系统"])
async def readiness_check() -> JSONResponse:
    """就绪性探针：业务库、事件库、认证库、Redis 全部可用才返回 200。

    只返回布尔值，不回显驱动异常或连接串，可安全暴露给负载均衡器。
    """
    checks = await _readiness_checks()
    ready = all(checks.values())
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "not_ready",
            "checks": checks,
        },
    )


@app.get("/health/detailed", tags=["系统"])
async def detailed_health_alias(
    _principal: Principal = Depends(require_scope(SCOPE_ADMIN_MANAGE)),
) -> dict:
    """详细健康检查包含内部依赖信息，仅管理员可读。"""
    return await detailed_health()


@app.get("/metrics", response_class=PlainTextResponse, tags=["系统"])
async def metrics_alias() -> PlainTextResponse:
    """公开的 Prometheus 指标路径。"""
    return PlainTextResponse(
        content=(
            render_backend_prometheus()
            + render_prometheus()
            + render_rag_prometheus(_load_rag_stats() or {})
        ),
        media_type="text/plain; version=0.0.4",
    )


@app.get("/demo", tags=["体验"])
async def demo_page() -> FileResponse:
    return FileResponse(os.path.join(_DEMO_DIR, "demo.html"))


@app.get("/monitor", tags=["监控"], response_model=None)
async def monitor_page(request: Request) -> FileResponse | RedirectResponse:
    """监控页与 API 使用同一权限点，避免出现匿名可读的页面壳。"""
    return await _scoped_page(
        request,
        next_path="/monitor",
        scope=SCOPE_ADMIN_MANAGE,
        filename="monitor.html",
    )


@app.get("/health-panel", tags=["监控"], response_model=None)
async def health_panel_page(request: Request) -> FileResponse | RedirectResponse:
    return await _scoped_page(
        request,
        next_path="/health-panel",
        scope=SCOPE_ADMIN_MANAGE,
        filename="health.html",
    )
