"""多副本共享的登录保护与滚动窗口限流。"""

import hashlib
import logging
from uuid import uuid4

from fastapi import HTTPException, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from backend.utils.rate_limiter import PRINCIPAL_RATE_LIMITS, _get_client_id, _login_key

logger = logging.getLogger(__name__)

_WINDOW = """
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
local window = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ms - window)
local count = redis.call('ZCARD', KEYS[1])
local allowed = 0
if count < limit then
    redis.call('ZADD', KEYS[1], ms, ARGV[3])
    redis.call('PEXPIRE', KEYS[1], window)
    count = count + 1
    allowed = 1
end
local first = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
return {allowed, limit - count, math.ceil((tonumber(first[2]) + window) / 1000),
    math.max(1, math.ceil((tonumber(first[2]) + window - ms) / 1000))}
"""

_LOGIN_FAILURE = """
if redis.call('EXISTS', KEYS[2]) == 1 then return 0 end
local current = redis.call('TIME')
local ms = current[1] * 1000 + math.floor(current[2] / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ms - 300000)
redis.call('ZADD', KEYS[1], ms, ARGV[1])
redis.call('PEXPIRE', KEYS[1], 300000)
if redis.call('ZCARD', KEYS[1]) >= 5 then
    redis.call('SET', KEYS[2], '1', 'EX', 300)
    redis.call('DEL', KEYS[1])
end
return 1
"""


class SharedLimits:
    def __init__(self, client: Redis):
        self.client = client

    async def _window(self, key: str, limit: int, seconds: int, scope: str = "ip") -> dict:
        try:
            allowed, remaining, reset, retry = await self.client.eval(
                _WINDOW, 1, key, seconds * 1000, limit, uuid4().hex,
            )
        except RedisError as exc:
            # 限流是 fail-closed：Redis 不可用时宁可拒绝，也不能放开配额。
            # 这类拒绝在网关只会看到一个 503，服务端若不留痕就无从排查，
            # 因此这里记录限流键与异常类型，便于区分抖动、连接问题和脚本错误。
            logger.warning(
                "共享限流不可用，拒绝请求 key=%s scope=%s error=%s: %s",
                key, scope, type(exc).__name__, exc,
            )
            raise HTTPException(status_code=503, detail="请求保护服务暂不可用") from exc
        if not allowed:
            raise HTTPException(
                status_code=429, detail="请求过于频繁，请稍后重试",
                headers={"Retry-After": str(retry), "X-RateLimit-Limit": str(limit), "X-RateLimit-Scope": scope},
            )
        return {"limit": limit, "remaining": remaining, "reset": reset}

    async def ip(self, request: Request, trust_proxy: bool) -> dict:
        client = _get_client_id(request, trust_proxy)
        if request.url.path == "/api/auth/login":
            return await self._window(f"commerce:ip:login:{client}", 120, 60)
        return await self._window(f"commerce:ip:api:{client}", 6000, 60)

    async def principal(self, request: Request, principal: str) -> None:
        for bucket, config in PRINCIPAL_RATE_LIMITS.items():
            if request.url.path.startswith(config["prefixes"]):
                await self._window(
                    f"commerce:principal:{bucket}:{principal}", config["requests"], config["window"], "principal",
                )
                return

    @staticmethod
    def _login_keys(username: str, client_id: str) -> tuple[str, str]:
        digest = hashlib.sha256(_login_key(username, client_id).encode()).hexdigest()
        return f"commerce:login:{digest}:failures", f"commerce:login:{digest}:locked"

    async def check_login(self, username: str, client_id: str) -> None:
        keys = self._login_keys(username, client_id)
        try:
            remaining = await self.client.ttl(keys[1])
        except RedisError as exc:
            # 锁定状态查不到就必须拒绝登录，否则 Redis 抖动会让暴力破解畅通无阻。
            logger.warning(
                "登录锁定检查不可用，拒绝登录 key=%s error=%s: %s",
                keys[1], type(exc).__name__, exc,
            )
            raise HTTPException(status_code=503, detail="登录保护服务暂不可用") from exc
        if remaining >= 0:
            raise HTTPException(
                status_code=429, detail="登录失败次数过多，请稍后重试",
                headers={"Retry-After": str(max(1, remaining)), "X-RateLimit-Scope": "login"},
            )

    async def record_login(self, username: str, client_id: str, *, success: bool) -> None:
        keys = self._login_keys(username, client_id)
        try:
            if success:
                await self.client.delete(*keys)
            else:
                await self.client.eval(_LOGIN_FAILURE, len(keys), *keys, uuid4().hex)
        except RedisError as exc:
            # 失败次数写不进去会让锁定失效，同样按 fail-closed 拒绝。
            logger.warning(
                "登录失败计数写入失败 key=%s success=%s error=%s: %s",
                keys[0], success, type(exc).__name__, exc,
            )
            raise HTTPException(status_code=503, detail="登录保护服务暂不可用") from exc

# 同一 Lua 脚本验证个人、全局运行和全局等待三项限制。过期租约由下一次请求回收。
_AI_ADMIT = """
local now = redis.call('TIME')
local ms = now[1] * 1000 + math.floor(now[2] / 1000)
for i = 1, 3 do redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', ms) end
local member = ARGV[1]
if redis.call('ZSCORE', KEYS[1], member) == false then
    if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then return -1 end
    if redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[3]) and
       redis.call('ZCARD', KEYS[3]) >= tonumber(ARGV[4]) then return -2 end
    redis.call('ZADD', KEYS[1], ms + tonumber(ARGV[5]), member)
    redis.call('PEXPIRE', KEYS[1], ARGV[5])
end
if redis.call('ZCARD', KEYS[2]) < tonumber(ARGV[3]) then
    redis.call('ZREM', KEYS[3], member)
    redis.call('ZADD', KEYS[2], ms + tonumber(ARGV[5]), member)
    redis.call('PEXPIRE', KEYS[2], ARGV[5])
    return 1
end
redis.call('ZADD', KEYS[3], ms + tonumber(ARGV[5]), member)
redis.call('PEXPIRE', KEYS[3], ARGV[5])
return 0
"""
