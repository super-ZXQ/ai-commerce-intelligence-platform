"""微服务入口。旧入口保留给本地工具和迁移回归。"""

import asyncio
import os
import socket
from contextlib import asynccontextmanager
from contextvars import ContextVar
from hmac import digest
from secrets import compare_digest
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, StringConstraints
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import JSONResponse, PlainTextResponse

from agent_core.sql_safety import SQLValidationError, apply_execution_guard, validate_and_limit_sql
from backend import main
from backend.database import (
    auth_engine,
    auth_session_factory,
    engine,
    event_engine,
    import_engine,
    check_auth_db_connection,
    check_db_connection,
    check_event_db_connection,
    check_import_db_connection,
)
from backend.models.database_models import Order
from backend.routes import ai, analytics, auth, bi, data_import, export, order_events, orders, products, rfm
from backend.services import ai_service
from backend.services.ai_limits import ai_control
from backend.utils.auth import (
    Principal, SCOPE_AI_QUERY, SCOPE_ADMIN_MANAGE, SCOPE_DATA_PII, get_principal, require_scope,
)
from backend.routes import monitor
from backend.utils.cache import close_redis, init_redis
from backend.utils.shared_limits import SharedLimits
from backend.utils.rate_limiter import check_principal_rate_limit

_credential_headers = ContextVar("service_credentials", default=None)


def _check_internal_key(request: Request, env_name: str) -> None:
    expected = os.environ.get(env_name)
    supplied = request.headers.get("X-Internal-Key", "")
    if not expected or not compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="内部服务认证失败")


def _credentials(request: Request) -> dict[str, str]:
    headers = {
        name: request.headers[name]
        for name in ("authorization", "x-api-key")
        if name in request.headers
    }
    cookie_name = main.settings.auth_cookie_name
    cookie = request.cookies.get(cookie_name)
    if cookie:
        headers["cookie"] = f"{cookie_name}={cookie}"
    headers["X-Request-ID"] = main._request_id_from(request)
    return headers


async def remote_principal(request: Request) -> Principal:
    headers = _credentials(request)
    client = request.app.state.identity_client
    try:
        response = await client.post(
            "/internal/v1/auth/introspect",
            headers={**headers, "X-Internal-Key": os.environ["IDENTITY_CLIENT_KEY"]},
        )
        if response.status_code == 401:
            raise HTTPException(
                status_code=401, detail=response.json()["detail"],
                headers={"WWW-Authenticate": "Bearer"},
            )
        response.raise_for_status()
        principal = Principal.model_validate(response.json())
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(status_code=503, detail="认证服务暂不可用") from exc
    if not request.url.path.startswith("/internal/"):
        shared = getattr(request.app.state, "shared_limits", None)
        if shared is None:
            check_principal_rate_limit(request, principal.name)
        else:
            await shared.principal(request, principal.name)
    return principal


async def order_data_request(method: str, operation: str, **kwargs):
    context = _credential_headers.get()
    if context is None:
        raise RuntimeError("缺少 AI 查询身份")
    client, credentials = context
    response = await client.request(
        method, f"/internal/v1/ai/orders/{operation}",
        headers={**credentials, "X-Internal-Key": os.environ["ORDER_QUERY_KEY"]},
        **kwargs,
    )
    response.raise_for_status()
    return response.json()


class OrderQuery(BaseModel):
    sql: Annotated[str, StringConstraints(min_length=1, max_length=16000)]


def create_app(role: str) -> FastAPI:
    # 角色拼错时在导入期就失败，但必须给出可读信息：容器只会打印一行
    # 裸 KeyError，运维很难联想到是 COMMERCE_SERVICE_ROLE 配错了。
    readiness_checks = {
        "identity": (check_auth_db_connection,),
        "commerce": (check_db_connection, check_event_db_connection, check_import_db_connection),
        "ai": (check_auth_db_connection,),
        "portal": (),
    }
    if role not in readiness_checks:
        raise ValueError(
            f"未知的 COMMERCE_SERVICE_ROLE={role!r}，"
            f"可选值：{', '.join(sorted(readiness_checks))}"
        )
    checks = readiness_checks[role]

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        main._enforce_single_worker()
        if role == "commerce":
            main._enforce_ai_db_account()
        if role == "commerce" and main.settings.redis_enabled:
            await init_redis(main.settings.redis_url)
        async with httpx.AsyncClient(
            base_url=os.environ.get("IDENTITY_URL", "http://identity-api:8000"),
            timeout=httpx.Timeout(2, connect=0.5),
            trust_env=False,
        ) as identity_client, httpx.AsyncClient(
            base_url=os.environ.get("COMMERCE_URL", "http://commerce-api:8000"),
            timeout=httpx.Timeout(10.5, connect=0.5),
            trust_env=False,
        ) as commerce_client:
            control_host = os.environ.get("CONTROL_REDIS_HOST")
            control = Redis(
                host=control_host, password=main.settings.redis_password,
                socket_connect_timeout=0.5, socket_timeout=1,
                # 限流在每个已认证请求的必经路径上。redis-py 默认池上限只有 100，
                # 低于峰值在途并发（压测允许 200 路）；一旦打满就抛
                # MaxConnectionsError，并按 fail-closed 把整站请求转成 503。
                # 实测在算力受限的环境里这会把一次抖动放大成全站不可用。
                max_connections=256,
            ) if control_host else None
            if control is not None:
                app.state.shared_limits = SharedLimits(control)
            app.state.identity_client = identity_client
            app.state.commerce_client = commerce_client
            app.state.ai_control = control if role == "ai" else None
            app.state.control = control
            if role == "identity":
                async with auth_session_factory() as session:
                    await main.ensure_bootstrap_users(session)
            try:
                yield
            finally:
                if control is not None:
                    await control.aclose()
                if role == "commerce":
                    await close_redis()
                for pool in (auth_engine, engine, event_engine, import_engine):
                    await pool.dispose()

    app = FastAPI(title=f"{main.settings.app_name} · {role}", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware, allow_origins=main.settings.cors_origins,
        allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
    )
    app.add_exception_handler(Exception, main.global_exception_handler)
    app.add_exception_handler(main.RfmDataUnavailableError, main.rfm_unavailable_handler)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        token = _credential_headers.set(None)
        control_token = ai_control.set(getattr(request.app.state, "ai_control", None))
        try:
            return await main.logging_and_rate_limit_middleware(request, call_next)
        finally:
            _credential_headers.reset(token)
            ai_control.reset(control_token)

    async def delegated_principal(request: Request) -> Principal:
        principal = await remote_principal(request)
        _credential_headers.set((request.app.state.commerce_client, _credentials(request)))
        return principal

    if role != "identity":
        app.dependency_overrides[get_principal] = delegated_principal
        app.state.page_principal = delegated_principal

    @app.get("/livez")
    async def live():
        return {"status": "alive"}

    @app.get("/readyz")
    async def ready():
        if role == "portal":
            services = await probe_services()
            ok = all(services[service]["status"] == "ok" for service in ("identity", "commerce"))
            return JSONResponse({"status": "ready" if ok else "not_ready", "services": services},
                                status_code=200 if ok else 503)
        control = getattr(app.state, "control", None)
        results = await asyncio.gather(*(check() for check in checks), return_exceptions=True)
        redis_ready = True
        if control is not None:
            try:
                redis_ready = bool(await control.ping())
            except RedisError:
                redis_ready = False
        ok = all(item is True for item in results) and redis_ready
        return JSONResponse({"status": "ready" if ok else "not_ready"}, status_code=200 if ok else 503)

    if role == "identity":
        app.include_router(auth.router)
        app.add_api_route("/logout", main.logout_page, include_in_schema=False, methods=["GET"])

        async def check_identity_caller(request: Request) -> None:
            _check_internal_key(request, "IDENTITY_CLIENT_KEY")

        @app.post(
            "/internal/v1/auth/introspect", include_in_schema=False,
            dependencies=[Depends(check_identity_caller)],
        )
        async def introspect(principal: Annotated[Principal, Depends(get_principal)]):
            return principal

    if role == "commerce":
        for router in (orders, order_events, data_import, products, analytics, bi, export, rfm):
            app.include_router(router.router)

        async def query_principal(request: Request) -> Principal:
            _check_internal_key(request, "ORDER_QUERY_KEY")
            principal = await remote_principal(request)
            if not principal.has_scope(SCOPE_AI_QUERY):
                raise HTTPException(status_code=403, detail="缺少 AI 查询权限")
            return principal

        @app.get("/internal/v1/ai/orders/schema", include_in_schema=False)
        async def order_schema(_principal: Annotated[Principal, Depends(query_principal)]):
            return {"schema": await ai_service._runtime_schema(), "dialect": "mysql"}

        @app.post("/internal/v1/ai/orders/query", include_in_schema=False)
        async def order_query(payload: OrderQuery, principal: Annotated[Principal, Depends(query_principal)]):
            try:
                # 无个人信息权限时在执行前限制数据源，防止通过别名或表达式取出用户名。
                anonymous = not principal.has_scope(SCOPE_DATA_PII)
                sql = validate_and_limit_sql(
                    payload.sql, exclude_cancelled_orders=True,
                    orders_projection=(
                        tuple(column.name for column in Order.__table__.columns if column.name != "user_name")
                        if anonymous else None
                    ),
                )
                sql = apply_execution_guard(sql, 10_000)
                params = None
                if anonymous and ":bi_pii_pepper" in sql:
                    params = {"bi_pii_pepper": digest(
                        os.environ["ORDER_QUERY_KEY"].encode(), b"orders-display-pseudonym", "sha256",
                    ).hex()}
                return {"rows": await ai_service._runtime_execute(sql, params)}
            except SQLValidationError as exc:
                raise HTTPException(status_code=422, detail="订单查询未通过只读校验") from exc
            except SQLAlchemyError as exc:
                raise HTTPException(status_code=503, detail="订单查询暂不可用") from exc

    if role == "ai":
        app.include_router(ai.router)

    if role != "portal":
        @app.get("/internal/v1/ops/metrics", include_in_schema=False)
        async def internal_metrics(request: Request):
            _check_internal_key(request, "IDENTITY_CLIENT_KEY")
            return await monitor.get_metrics()

    if role == "portal":
        urls = {
            "identity": os.environ.get("IDENTITY_URL", "http://identity-api:8000"),
            "commerce": os.environ.get("COMMERCE_URL", "http://commerce-api:8000"),
            "ai": os.environ.get("AI_SERVICE_URL", "http://ai-api:8000"),
        }

        async def probe_services():

            async def probe(url: str) -> dict:
                try:
                    response = await app.state.identity_client.get(url + "/readyz")
                    return {"status": "ok" if response.is_success else "error", "code": response.status_code}
                except httpx.HTTPError:
                    return {"status": "error"}

            results = await asyncio.gather(*(probe(url) for url in urls.values()))
            return dict(zip(urls, results, strict=True))

        @app.get("/health")
        async def health():
            services = await probe_services()
            database = services["commerce"]["status"] == "ok"
            return {
                "status": "healthy" if database else "degraded",
                "database": "connected" if database else "disconnected",
            }

        admin = [Depends(require_scope(SCOPE_ADMIN_MANAGE))]

        @app.get("/api/monitor/services-status", dependencies=admin)
        async def services_status():
            services, frontends = await asyncio.gather(probe_services(), monitor.get_services_status())
            return {**frontends, **services}

        @app.get("/health/detailed", dependencies=admin)
        @app.get("/api/monitor/health/detailed", dependencies=admin)
        async def health_details():
            services = await probe_services()
            healthy = all(result["status"] == "ok" for result in services.values())
            return {"status": "healthy" if healthy else "degraded", "checks": services}

        async def instance_metrics() -> dict[str, list[dict]]:
            async def fetch(ip: str, port: int):
                try:
                    result = await app.state.identity_client.get(
                        f"http://{ip}:{port}/internal/v1/ops/metrics",
                        headers={"X-Internal-Key": os.environ["IDENTITY_CLIENT_KEY"]},
                    )
                    result.raise_for_status()
                    return result.json()
                except (httpx.HTTPError, ValueError):
                    return None

            async def collect(url: str):
                address = urlsplit(url)
                port = address.port or 8000
                try:
                    hosts = await asyncio.get_running_loop().getaddrinfo(
                        address.hostname, port, family=socket.AF_INET, type=socket.SOCK_STREAM,
                    )
                except OSError:
                    return []
                ips = sorted({record[4][0] for record in hosts})[:8]
                snapshots = await asyncio.gather(*(fetch(ip, port) for ip in ips))
                return [dict(item, instance=ip) for ip, item in zip(ips, snapshots, strict=True) if item]

            results = await asyncio.gather(*(collect(url) for url in urls.values()))
            return dict(zip(urls, results, strict=True))

        @app.get("/metrics", response_class=PlainTextResponse)
        async def metrics():
            snapshots = await instance_metrics()
            lines = []
            for name, instances in snapshots.items():
                lines.append(f'commerce_service_up{{service="{name}"}} {int(bool(instances))}\n')
                for item in instances:
                    labels = f'service="{name}",instance="{item["instance"]}"'
                    lines.append(f'commerce_http_requests_total{{{labels}}} {item["requests"]["total"]}\n')
            return main.render_backend_prometheus() + "".join(lines)

        @app.get("/api/monitor/metrics", dependencies=admin)
        async def monitor_metrics():
            result, snapshots = await asyncio.gather(monitor.get_metrics(), instance_metrics())
            for instances in snapshots.values():
                for item in instances:
                    for key in ("total", "success", "error"):
                        result["requests"][key] += item["requests"][key]
            requests = result["requests"]
            requests["error_rate"] = round(100 * requests["error"] / max(1, requests["total"]), 2)
            return {**result, "services": snapshots}

        app.add_api_route("/api/monitor/rag-stats", monitor.get_rag_stats, dependencies=admin)
        app.add_api_route("/api/monitor/rag-stats.prom", monitor.get_rag_stats_prom, dependencies=admin)

        # 沿用静态页与文档接口。聚合文档从原有 API 契约生成。
        for route in main.app.routes:
            path = getattr(route, "path", "")
            if path in {"/", "/workspace", "/workspace/import", "/login", "/demo", "/monitor",
                        "/health-panel", "/favicon.ico", "/favicon.svg", "/static"}:
                app.router.routes.append(route)
        app.openapi = main.app.openapi

    return app


app = create_app(os.environ.get("COMMERCE_SERVICE_ROLE", "portal"))
