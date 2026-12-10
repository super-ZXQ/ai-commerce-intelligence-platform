"""多副本共享的登录保护与滚动窗口限流。"""

import hashlib
import logging
import math
import time
from collections import deque
from uuid import uuid4

from fastapi import HTTPException, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from backend.utils.rate_limiter import PRINCIPAL_RATE_LIMITS, _get_client_id, _login_key

logger = logging.getLogger(__name__)

# 共享限流降级期间的进程内滚动窗口。键是限流键，值是该窗口内的请求时刻。
_local_windows: dict[str, deque[float]] = {}
# 登录保护的进程内降级状态，口径与 Lua 脚本一致：5 次 / 5 分钟 → 锁定 5 分钟。
_local_failures: dict[str, list[float]] = {}
_local_locks: dict[str, float] = {}
_LOCAL_LOGIN_WINDOW = 300.0
_LOCAL_LOGIN_LIMIT = 5
_LOCAL_LOCK_SECONDS = 300.0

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
            # Redis 不可用时降级到进程内限流，而不是拒绝全部流量。
            #
            # 这里曾经直接抛 503：Redis 一宕，连纯数据库读取的 /api/orders
            # 都不可用，可用性被一个可选组件拖垮。但完全放行同样不行——
            # 那等于 Redis 一挂就解除限流。折中是退回单进程计数：多副本下
            # 各副本独立计数，实际额度会被放大到「副本数 × 限额」，这是
            # 降级期间可接受的代价，好过整站不可用。
            logger.warning(
                "共享限流不可用，降级为进程内限流 key=%s scope=%s error=%s: %s",
                key, scope, type(exc).__name__, exc,
            )
            return self._local_fallback(key, limit, seconds, scope)
        if not allowed:
            raise HTTPException(
                status_code=429, detail="请求过于频繁，请稍后重试",
                headers={"Retry-After": str(retry), "X-RateLimit-Limit": str(limit), "X-RateLimit-Scope": scope},
            )
        return {"limit": limit, "remaining": remaining, "reset": reset}

    @staticmethod
    def _local_fallback(key: str, limit: int, seconds: int, scope: str) -> dict:
        """降级期的进程内滚动窗口，语义与 Lua 脚本保持一致。"""
        now = time.monotonic()
        window_start = now - seconds
        bucket = _local_windows.setdefault(key, deque())
        # 原地压缩，避免降级期间键无限累积。
        while bucket and bucket[0] <= window_start:
            bucket.popleft()
        if len(bucket) >= limit:
            retry = max(1, math.ceil(bucket[0] + seconds - now))
            raise HTTPException(
                status_code=429, detail="请求过于频繁，请稍后重试",
                headers={"Retry-After": str(retry), "X-RateLimit-Limit": str(limit),
                         "X-RateLimit-Scope": f"{scope}:degraded"},
            )
        bucket.append(now)
        return {"limit": limit, "remaining": limit - len(bucket),
                "reset": math.ceil(now + seconds), "degraded": True}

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
            # 锁定状态查不到时退回进程内记录，而不是放行或拒绝所有人。
            # 放行会让 Redis 一挂就等于解除暴力破解防护；拒绝所有人则会
            # 因为一个可选依赖把登录整条链路打死。
            logger.warning(
                "登录锁定检查不可用，降级为进程内判定 key=%s error=%s: %s",
                keys[1], type(exc).__name__, exc,
            )
            remaining = self._local_lock_remaining(keys[1])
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
                _local_failures.pop(keys[0], None)
                _local_locks.pop(keys[1], None)
            else:
                await self.client.eval(_LOGIN_FAILURE, len(keys), *keys, uuid4().hex)
        except RedisError as exc:
            # 降级期同样要记账，否则锁定窗口内的失败次数直接丢失。
            logger.warning(
                "登录失败计数写入失败，降级为进程内记账 key=%s success=%s error=%s: %s",
                keys[0], success, type(exc).__name__, exc,
            )
            self._local_record_login(keys, success=success)

    @staticmethod
    def _local_lock_remaining(lock_key: str) -> int:
        """返回降级期锁定的剩余秒数；未锁定返回 -1，与 Redis TTL 语义一致。"""
        expires_at = _local_locks.get(lock_key)
        if expires_at is None:
            return -1
        remaining = expires_at - time.monotonic()
        if remaining <= 0:
            _local_locks.pop(lock_key, None)
            return -1
        return math.ceil(remaining)

    @staticmethod
    def _local_record_login(keys: tuple[str, str], *, success: bool) -> None:
        """进程内复刻「5 次/5 分钟 → 锁定 5 分钟」的口径。"""
        failure_key, lock_key = keys
        now = time.monotonic()
        if success:
            _local_failures.pop(failure_key, None)
            return
        window = [t for t in _local_failures.get(failure_key, []) if t > now - _LOCAL_LOGIN_WINDOW]
        window.append(now)
        if len(window) >= _LOCAL_LOGIN_LIMIT:
            _local_locks[lock_key] = now + _LOCAL_LOCK_SECONDS
            _local_failures.pop(failure_key, None)
        else:
            _local_failures[failure_key] = window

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
