import asyncio
import builtins
import hashlib
import inspect
import json
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from functools import wraps
from typing import Any

from pydantic import BaseModel, TypeAdapter

from backend.utils.text_cleaner import sanitize_error

logger = logging.getLogger(__name__)

DEFAULT_TTL = 300
_MEMORY_CACHE_MAX_SIZE = 1000

_memory_cache: dict[str, dict] = {}
# redis.asyncio.Redis 实例；同步客户端在 async 路径里会把事件循环阻塞到
# socket_timeout（Redis 抖动时全站卡死），因此全链路统一使用异步客户端。
_redis_client = None
_redis_available = False


class _RefLock:
    """带持有者计数的防击穿锁。

    仅用 lock.locked() 判断"空闲"是不够的：协程可能已从 _cache_locks 取到锁、
    但还在 await 队列中等待（此时 locked() 为 False）。若后台清理任务在这时
    回收锁对象，后续请求会创建一把新锁并同时进入计算，single-flight 失效。
    因此用 refs 计数覆盖"已取用未释放"的全生命周期。
    """

    __slots__ = ("lock", "refs")

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.refs = 0


_cache_locks: dict[str, _RefLock] = {}
# 标签到缓存键的反向索引。订单事件只清理 analytics/rfm 标签，绝不 FLUSHDB。
_cache_tag_keys: dict[str, set[str]] = defaultdict(set)
_cache_key_tags: dict[str, set[str]] = {}
_cache_tag_key_expiry: dict[str, float] = {}
_cache_metrics = {"hits": 0, "rebuilds": 0}
_cache_tag_generated_at: dict[str, float] = {}


def _release_lock_if_idle(key: str) -> None:
    """无人取用（refs==0）且未上锁时才回收锁对象。"""
    lock = _cache_locks.get(key)
    if lock is not None and lock.refs == 0 and not lock.lock.locked():
        _cache_locks.pop(key, None)


async def init_redis(redis_url: str) -> bool:
    global _redis_client, _redis_available
    try:
        from redis.asyncio import from_url

        _redis_client = from_url(
            redis_url, decode_responses=True, socket_connect_timeout=3, socket_timeout=3,
            # 看板缓存在 BI 接口的必经路径上。redis-py 默认池上限只有 100，
            # 低于峰值在途并发；打满后每次读取都要等连接归还，延迟会被放大。
            max_connections=256,
        )
        await _redis_client.ping()
        _redis_available = True
        logger.info("✅ Redis 缓存已连接（asyncio 客户端）")
        return True
    except Exception as e:
        _redis_available = False
        _redis_client = None
        logger.warning(f"⚠️ Redis 连接失败，降级为内存缓存: {e}")
        return False


async def close_redis() -> None:
    """关闭异步客户端连接池（lifespan shutdown 时调用，避免悬挂连接）。"""
    global _redis_client, _redis_available
    if _redis_client is not None:
        try:
            await _redis_client.aclose()
        except Exception:
            pass
    _redis_client = None
    _redis_available = False


async def check_redis_health() -> dict:
    if not _redis_available or _redis_client is None:
        return {"status": "disabled", "backend": "memory"}
    try:
        await _redis_client.ping()
        info = await _redis_client.info("memory")
        return {
            "status": "ok",
            "backend": "redis",
            "used_memory_human": info.get("used_memory_human", "N/A"),
            "keys": await _redis_client.dbsize(),
        }
    except Exception as exc:  # noqa: BLE001 - 健康检查需要吞掉所有 Redis 异常
        # Redis 客户端异常可能包含连接串，日志也必须脱敏。
        logger.warning("Redis 健康检查失败: %s", sanitize_error(exc))
        return {"status": "error", "backend": "redis_fallback_memory"}


def _make_key(*args, **kwargs) -> str:
    raw = json.dumps({"a": args, "k": kwargs}, sort_keys=True, default=str)
    return hashlib.md5(raw.encode()).hexdigest()


async def _read_session_data_version(session: Any) -> int | None:
    """读取与本次查询同一会话的数据版本。

    读版本必须发生在业务查询之前：MySQL REPEATABLE READ 会在本会话第一次
    一致性读时建立快照，版本号与随后的查询共享同一快照。若读取失败（旧库
    未迁移、测试桩、连接异常），返回 None 并回退到纯 TTL 语义，不让缓存层
    阻断主查询链路。
    """
    if session is None:
        return None
    try:
        from sqlalchemy import text

        value = await session.scalar(text("SELECT data_version FROM data_state WHERE id = 1"))
        return int(value) if value is not None else None
    except Exception as exc:
        logger.warning("读取 data_state.data_version 失败，缓存键回退到 TTL 语义: %s", exc)
        return None


def _to_jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {k: _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(v) for v in value]
    return value


def _evict_memory_entry(key: str) -> None:
    """从内存缓存删除条目并尝试回收对应的防击穿锁。"""
    _memory_cache.pop(key, None)
    _remove_key_from_tags(key)
    _release_lock_if_idle(key)


def _remove_key_from_tags(key: str) -> None:
    """删除本地标签反向索引，防止已过期缓存键无限累积。"""
    for tag in _cache_key_tags.pop(key, builtins.set()):
        keys = _cache_tag_keys.get(tag)
        if keys is not None:
            keys.discard(key)
            if not keys:
                _cache_tag_keys.pop(tag, None)
                _cache_tag_generated_at.pop(tag, None)
    _cache_tag_key_expiry.pop(key, None)


def _prune_tag_indices() -> None:
    """缓存 TTL 到期后同步剔除本地标签索引。"""
    now = time.time()
    for key, expires_at in list(_cache_tag_key_expiry.items()):
        if expires_at <= now:
            _remove_key_from_tags(key)


async def _cache_contains(key: str) -> bool:
    """判断缓存键是否已存在且未过期。

    get() 返回 None 可能是「未缓存」也可能是「缓存的值为 None」，
    single-flight 锁内二次检查必须能区分这两种情况，否则
    缓存值为 None 的函数会反复执行（防击穿失效）。
    """
    if _redis_available and _redis_client:
        try:
            return await _redis_client.get(key) is not None
        except Exception:
            return False
    entry = _memory_cache.get(key)
    if entry is None:
        return False
    if entry["expires_at"] < time.time():
        _evict_memory_entry(key)
        return False
    return True


async def get(key: str) -> Any | None:
    if _redis_available and _redis_client:
        try:
            raw = await _redis_client.get(key)
            if raw is not None:
                _cache_metrics["hits"] += 1
                return json.loads(raw)
            return None
        except Exception as e:
            logger.warning(f"Redis GET 失败，降级内存: {e}")
    entry = _memory_cache.get(key)
    if entry is None:
        return None
    if entry["expires_at"] < time.time():
        _evict_memory_entry(key)
        return None
    _cache_metrics["hits"] += 1
    return entry["data"]


async def set(key: str, value: Any, ttl: int = DEFAULT_TTL) -> None:
    if _redis_available and _redis_client:
        try:
            await _redis_client.setex(key, ttl, json.dumps(_to_jsonable(value), default=str))
            return
        except Exception as e:
            logger.warning(f"Redis SET 失败，降级内存: {e}")
    if len(_memory_cache) >= _MEMORY_CACHE_MAX_SIZE:
        now = time.time()
        expired = [k for k, v in _memory_cache.items() if v["expires_at"] < now]
        for k in expired:
            _evict_memory_entry(k)
        if len(_memory_cache) >= _MEMORY_CACHE_MAX_SIZE:
            oldest_key = next(iter(_memory_cache))
            _evict_memory_entry(oldest_key)
    _memory_cache[key] = {"data": value, "expires_at": time.time() + ttl}


async def clear() -> None:
    """清空全部缓存（含防击穿锁）。仅限启动期调用：此时不可能有协程
    正持有锁等待计算，运行期清锁会让 single-flight 短暂失效。"""
    if _redis_available and _redis_client:
        try:
            await _redis_client.flushdb()
        except Exception:
            pass
    _memory_cache.clear()
    _cache_locks.clear()
    _cache_tag_keys.clear()
    _cache_key_tags.clear()
    _cache_tag_key_expiry.clear()
    _cache_tag_generated_at.clear()
    _cache_metrics["hits"] = 0
    _cache_metrics["rebuilds"] = 0


async def stats() -> dict:
    if _redis_available and _redis_client:
        try:
            await _redis_client.ping()
            info = await _redis_client.info("memory")
            return {
                "status": "ok",
                "backend": "redis",
                "keys": await _redis_client.dbsize(),
                "memory_human": info.get("used_memory_human", "N/A"),
                "hits": _cache_metrics["hits"],
                "rebuilds": _cache_metrics["rebuilds"],
                "rebuild_inflight": sum(1 for lock in _cache_locks.values() if lock.lock.locked()),
            }
        except Exception:
            return {
                "status": "degraded",
                "backend": "redis_fallback_memory",
                "keys": len(_memory_cache),
                "hits": _cache_metrics["hits"],
                "rebuilds": _cache_metrics["rebuilds"],
                "rebuild_inflight": sum(1 for lock in _cache_locks.values() if lock.lock.locked()),
            }
    return {
        "status": "ok",
        "backend": "memory",
        "keys": len(_memory_cache),
        "hits": _cache_metrics["hits"],
        "rebuilds": _cache_metrics["rebuilds"],
        "rebuild_inflight": sum(1 for lock in _cache_locks.values() if lock.lock.locked()),
    }


async def _register_tags(cache_key: str, tags: Iterable[str], ttl: int) -> None:
    """记录标签反向索引；Redis 可用时索引也写入 Redis，支持多进程精准失效。"""
    _prune_tag_indices()
    tag_list = tuple(dict.fromkeys(tag for tag in tags if tag))
    expires_at = time.time() + ttl
    for tag in tag_list:
        _cache_tag_keys[tag].add(cache_key)
        _cache_tag_generated_at[tag] = time.time()
    if tag_list:
        _cache_key_tags[cache_key] = builtins.set(tag_list)
        _cache_tag_key_expiry[cache_key] = expires_at
    if _redis_available and _redis_client and tag_list:
        try:
            for tag in tag_list:
                tag_key = f"_cache_tag:{tag}"
                # score 是缓存键到期时间，避免常驻标签集合积累无效键。
                await _redis_client.zadd(tag_key, {cache_key: expires_at})
                await _redis_client.zremrangebyscore(tag_key, "-inf", time.time())
                await _redis_client.expire(tag_key, ttl)
        except Exception as exc:
            logger.warning("Redis 缓存标签登记失败，使用进程内索引: %s", exc)


async def invalidate_tags(*tags: str) -> int:
    """按业务标签失效缓存，而不是清空无界 Redis 数据库。"""
    _prune_tag_indices()
    normalized = tuple(dict.fromkeys(tag for tag in tags if tag))
    keys: set[str] = builtins.set()
    for tag in normalized:
        keys.update(_cache_tag_keys.pop(tag, builtins.set()))
        _cache_tag_generated_at.pop(tag, None)

    if _redis_available and _redis_client and normalized:
        try:
            for tag in normalized:
                tag_key = f"_cache_tag:{tag}"
                await _redis_client.zremrangebyscore(tag_key, "-inf", time.time())
                keys.update(await _redis_client.zrangebyscore(tag_key, time.time(), "+inf"))
                await _redis_client.delete(tag_key)
            if keys:
                await _redis_client.delete(*keys)
        except Exception as exc:
            logger.warning("Redis 标签失效失败，继续清理进程内缓存: %s", exc)

    for key in keys:
        _evict_memory_entry(key)
    return len(keys)


def operational_snapshot() -> dict[str, Any]:
    """无需 I/O 的指标快照，供同步 Prometheus 渲染与 freshness API 使用。"""
    return {
        "hits": _cache_metrics["hits"],
        "rebuilds": _cache_metrics["rebuilds"],
        "rebuild_inflight": sum(1 for lock in _cache_locks.values() if lock.lock.locked()),
        "tag_generated_at": dict(_cache_tag_generated_at),
    }


def cached(ttl: int = DEFAULT_TTL, *, tags: tuple[str, ...] = (), versioned: bool = False):
    """缓存装饰器：自动识别并跳过 SQLAlchemy Session 等不可哈希参数。

    约定：被装饰函数的形参名以 "_" 开头的（如 db / session / conn）会被排除在
    缓存 key 之外，避免每次新建 session 都会 cache miss。

    versioned=True 时把 data_state.data_version 纳入 key：事件或导入提交后
    版本单调递增，新请求自然切换到新 key，不依赖标签失效是否成功。版本读取
    失败则回退 TTL 语义，允许的陈旧窗口等于 ttl。
    """
    def decorator(func: Callable[..., Awaitable[Any]]):
        sig = inspect.signature(func)
        return_annotation = sig.return_annotation
        return_adapter = (
            None
            if return_annotation in (inspect.Signature.empty, Any)
            else TypeAdapter(return_annotation)
        )
        param_names = list(sig.parameters.keys())

        def _cache_key_args(args: tuple, kwargs: dict) -> tuple:
            bound = sig.bind_partial(*args, **kwargs)
            bound.apply_defaults()
            cache_args = []
            cache_kwargs = {}
            for name, value in bound.arguments.items():
                if name.startswith("_") or name in ("db", "session", "conn"):
                    continue
                if name in param_names[: len(args)]:
                    cache_args.append(value)
                else:
                    cache_kwargs[name] = value
            return tuple(cache_args), cache_kwargs

        def _session_arg(args: tuple, kwargs: dict) -> Any:
            try:
                bound = sig.bind_partial(*args, **kwargs)
            except TypeError:
                return None
            for name in ("db", "session", "conn"):
                if name in bound.arguments:
                    return bound.arguments[name]
            return None

        @wraps(func)
        async def wrapper(*args, **kwargs):
            cache_args, cache_kwargs = _cache_key_args(args, kwargs)
            version_suffix = ""
            if versioned:
                data_version = await _read_session_data_version(_session_arg(args, kwargs))
                if data_version is not None:
                    version_suffix = f":v{data_version}"
            cache_key = (
                f"{func.__module__}.{func.__name__}:"
                f"{_make_key(*cache_args, **cache_kwargs)}{version_suffix}"
            )
            cached_result = await get(cache_key)
            if cached_result is not None:
                logger.debug(f"缓存命中: {cache_key}")
                return (
                    return_adapter.validate_python(cached_result)
                    if return_adapter
                    else cached_result
                )
            key_lock = _cache_locks.get(cache_key)
            if key_lock is None:
                key_lock = _cache_locks.setdefault(cache_key, _RefLock())
            key_lock.refs += 1
            try:
                async with key_lock.lock:
                    # 用存在性判断而非 get() is not None：
                    # 缓存值本身可能为 None，误判会导致 single-flight 失效。
                    # 但存在性检查与 get() 是两次独立的 Redis 往返，键可能在
                    # 中间过期：contains 为真、get() 却拿到 None。此时把 None
                    # 交给 Pydantic 会抛 ValidationError 变成 500（60 RPS 峰值
                    # 下的 sales-trend/sales-overview 即由此触发）。对带返回注解
                    # 的函数，None 不是合法业务值，一律按未命中重算；无注解的
                    # 函数保留「缓存 None」语义，避免重复执行。
                    if await _cache_contains(cache_key):
                        cached_result = await get(cache_key)
                        if cached_result is not None or return_adapter is None:
                            return (
                                return_adapter.validate_python(cached_result)
                                if return_adapter
                                else cached_result
                            )
                        logger.debug(f"缓存键在读取期间过期，重新计算: {cache_key}")
                    result = await func(*args, **kwargs)
                    _cache_metrics["rebuilds"] += 1
                    await set(cache_key, result, ttl=ttl)
                    await _register_tags(cache_key, tags, ttl)
                    logger.debug(f"已缓存: {cache_key} (TTL={ttl}s)")
                    return result
            finally:
                key_lock.refs -= 1
        return wrapper
    return decorator


def cleanup_memory_cache() -> int:
    """清理过期内存条目与孤立锁（纯内存操作，后台任务同步调用即可）。"""
    now = time.time()
    _prune_tag_indices()
    expired = [k for k, v in _memory_cache.items() if v["expires_at"] < now]
    for k in expired:
        _evict_memory_entry(k)

    # Redis 模式没有本地缓存条目，但每个唯一请求仍会创建一次防击穿锁。
    # 仅清理无人取用且未持有的孤立锁，避免高基数请求导致锁字典持续增长。
    orphan_locks = [
        key for key, lock in _cache_locks.items()
        if key not in _memory_cache and lock.refs == 0 and not lock.lock.locked()
    ]
    for key in orphan_locks:
        _cache_locks.pop(key, None)
    return len(expired)


def dashboard_cache(func: Callable[..., Awaitable[dict]]):
    """在经营服务内复用最近的聚合快照，后台刷新与分页订单接口互不阻塞。"""
    import os

    signature = inspect.signature(func)
    refreshing: dict[str, asyncio.Task] = {}

    @wraps(func)
    async def wrapper(db, *args, **kwargs):
        if os.environ.get("COMMERCE_SERVICE_ROLE") != "commerce":
            return await func(db, *args, **kwargs)

        bound = signature.bind(db, *args, **kwargs)
        bound.apply_defaults()
        parameters = {name: value for name, value in bound.arguments.items() if name != "db"}
        key = f"dashboard:{func.__name__}:{_make_key(**parameters)}"

        async def load(session):
            started = time.time()
            result = await func(session, **parameters)
            await set(key, {"data": result, "started": started}, ttl=15)
            return result

        async def refresh():
            # 刷新拥有自己的会话，当前请求可以立即释放其资源。
            from backend.database import async_session_factory

            client = _redis_client if _redis_available else None
            lock_key = f"{key}:refresh"
            try:
                if client is not None and not await client.set(lock_key, "1", nx=True, ex=8):
                    return
                async with async_session_factory() as session:
                    await load(session)
            except Exception:  # noqa: BLE001 - 后台任务故障结束后由下一次请求再刷新
                logger.warning("看板后台刷新失败", exc_info=True)
            finally:
                refreshing.pop(key, None)

        cached_snapshot = await get(key)
        if not isinstance(cached_snapshot, dict) or time.time() - cached_snapshot.get("started", 0) >= 15:
            return await load(db)
        if time.time() - cached_snapshot["started"] >= 5 and key not in refreshing and len(refreshing) < 4:
            refreshing[key] = asyncio.create_task(refresh())
        return cached_snapshot["data"]

    return wrapper
