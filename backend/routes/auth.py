import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.database import get_auth_db
from backend.models.database_models import AuthUser
from backend.utils.auth import (
    SCOPE_AI_QUERY,
    SCOPE_DATA_READ,
    Principal,
    TokenResponse,
    UserCredentials,
    authenticate_user,
    client_ip,
    create_access_token,
    effective_scopes,
    get_principal,
    record_auth_audit,
)
from backend.utils.rate_limiter import (
    check_login_lock,
    clear_login_failures,
    record_login_failure,
)

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/api/auth", tags=["认证"])


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token,
        max_age=settings.jwt_expire_minutes * 60,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    """删除会话 Cookie 必须带齐签发时的属性，否则 SameSite=None 下浏览器不会真的移除。"""
    response.delete_cookie(
        settings.auth_cookie_name,
        path="/",
        secure=settings.auth_cookie_secure,
        httponly=True,
        samesite=settings.auth_cookie_samesite,
    )


async def revoke_session(request: Request, auth_db: AsyncSession) -> str | None:
    """吊销当前会话已签发的全部 Token 并记录审计，返回被吊销的用户名（无会话时 None）。

    JWT 是无状态凭据，只删 Cookie 无法阻止已泄露的 Bearer Token 继续使用；递增
    token_version 后 load_principal_from_token 会在下一次请求时立即拒绝。
    两条登出通道（POST /api/auth/logout 与页面 GET /logout）必须共用这一段，
    分头实现正是页面登出漏掉吊销的原因。
    """
    try:
        principal = await get_principal(request, auth_db)
    except HTTPException:
        principal = None
    if principal is None:
        return None

    if principal.principal_type == "user":
        await auth_db.execute(
            update(AuthUser)
            .where(AuthUser.username == principal.name)
            .values(token_version=AuthUser.token_version + 1)
        )
        await auth_db.commit()

    await record_auth_audit(
        auth_db,
        principal_type=principal.principal_type,
        principal_name=principal.name,
        action="logout",
        outcome="success",
        client=client_ip(request),
    )
    return principal.name


@router.post("/login", response_model=TokenResponse, summary="用户登录")
async def login(
    credentials: UserCredentials,
    request: Request,
    response: Response,
    auth_db: AsyncSession = Depends(get_auth_db),
) -> TokenResponse:
    """校验数据库身份并同时下发 HttpOnly 会话 Cookie。

    浏览器统一使用 Cookie（Nginx auth_request 保护 /ai/、/BI/ 与 WebSocket）；
    API 客户端仍可使用返回的 Bearer Token。两者身份来源相同。
    """
    # 同账号+同 IP 连续失败会进入 5 分钟锁定，成功登录后清零。
    ip = client_ip(request)
    shared = getattr(request.app.state, "shared_limits", None)
    if shared is None:
        check_login_lock(credentials.username, ip)
    else:
        await shared.check_login(credentials.username, ip)
    user = await authenticate_user(auth_db, credentials.username, credentials.password)
    if user is None:
        if shared is None:
            record_login_failure(credentials.username, ip)
        else:
            await shared.record_login(credentials.username, ip, success=False)
        await record_auth_audit(
            auth_db,
            principal_type="user",
            principal_name=credentials.username,
            action="login",
            outcome="denied",
            client=ip,
            detail="用户名或密码错误",
        )
        logger.warning("登录失败: 用户 %s", credentials.username)
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    if shared is None:
        clear_login_failures(credentials.username, ip)
    else:
        await shared.record_login(credentials.username, ip, success=True)
    access_token = create_access_token(
        user.username,
        role=user.role,
        # JWT 只用于标识会话；鉴权每次读库，角色默认权限与显式权限取并集。
        scopes=sorted(effective_scopes(user.role, user.scopes)),
        token_version=int(user.token_version),
    )
    _set_session_cookie(response, access_token)
    response.headers["Cache-Control"] = "no-store"
    await record_auth_audit(
        auth_db,
        principal_type="user",
        principal_name=user.username,
        action="login",
        outcome="success",
        client=ip,
    )
    logger.info("登录成功: %s", user.username)
    return TokenResponse(
        access_token=access_token,
        expires_in=settings.jwt_expire_minutes * 60,
    )


@router.post("/logout", summary="退出登录")
async def logout(
    request: Request,
    response: Response,
    auth_db: AsyncSession = Depends(get_auth_db),
) -> dict:
    """清除浏览器会话 Cookie，并吊销该用户已签发的全部 Token。"""
    await revoke_session(request, auth_db)
    clear_session_cookie(response)
    return {"status": "ok"}


@router.get("/verify", summary="Nginx auth_request 会话校验")
async def verify(
    response: Response,
    principal: Principal = Depends(get_principal),
    required_scope: str | None = Header(None, alias="X-Required-Scope"),
    original_uri: str | None = Header(None, alias="X-Original-URI"),
) -> dict:
    """供 Nginx auth_request 与前端状态检查使用；不返回任何凭据。

    页面壳按原始 URI 推导所需权限：/BI/ 只需要只读，/ai/ 需要 AI 查询权限，
    避免 ingest 或 viewer 虽然"已登录"却能打开实际无权使用的页面。
    """
    if required_scope is None and original_uri:
        if original_uri.startswith("/ai/"):
            required_scope = SCOPE_AI_QUERY
        elif original_uri.startswith("/BI/"):
            required_scope = SCOPE_DATA_READ
    if required_scope and not principal.has_scope(required_scope):
        raise HTTPException(status_code=403, detail=f"缺少权限：{required_scope}")
    response.headers["X-Auth-User"] = principal.name
    response.headers["X-Auth-Role"] = principal.role or principal.principal_type
    response.headers["X-Auth-Scopes"] = ",".join(sorted(principal.scopes))
    response.headers["Cache-Control"] = "no-store"
    return {
        "authenticated": True,
        "username": principal.name,
        "role": principal.role,
        "scopes": sorted(principal.scopes),
        "principal_type": principal.principal_type,
    }


@router.post("/refresh", response_model=TokenResponse, summary="刷新令牌")
async def refresh_token(
    response: Response,
    principal: Principal = Depends(get_principal),
    auth_db: AsyncSession = Depends(get_auth_db),
) -> TokenResponse:
    if principal.principal_type != "user":
        raise HTTPException(status_code=400, detail="服务凭据不能刷新会话")
    user = (
        await auth_db.execute(select(AuthUser).where(AuthUser.username == principal.name))
    ).scalar_one_or_none()
    if user is None or not bool(user.is_active):
        raise HTTPException(status_code=401, detail="账号不可用")
    new_token = create_access_token(
        user.username,
        role=user.role,
        scopes=sorted(effective_scopes(user.role, user.scopes)),
        token_version=int(user.token_version),
    )
    _set_session_cookie(response, new_token)
    return TokenResponse(
        access_token=new_token,
        expires_in=settings.jwt_expire_minutes * 60,
    )


@router.get("/me", summary="获取当前用户信息")
async def get_me(principal: Principal = Depends(get_principal)) -> dict:
    return {
        "username": principal.name,
        "role": principal.role,
        "scopes": sorted(principal.scopes),
        "principal_type": principal.principal_type,
        "authenticated": True,
    }
