import asyncio
import sqlite3
from decimal import Decimal
from inspect import Signature, signature
from types import SimpleNamespace

import pytest

from backend.config import Settings
from backend.models.schemas import SalesOverviewResponse
from backend.services import ai_service, rfm_service
from backend.services.rfm_service import (
    _score_users,
    _summary_from_snapshot,
    get_rfm_top_users,
)
from backend.utils import cache
from fastapi import HTTPException

from backend.utils import rate_limiter
from backend.utils.rate_limiter import (
    PRINCIPAL_RATE_LIMITS,
    _get_client_id,
    check_principal_rate_limit,
)
from backend.utils.rfm_scoring import assign_segment, quantile_scores
from backend.utils.sql_guard import is_read_only_sql
from agent_core.sql_safety import SQLValidationError, validate_and_limit_sql
from backend.routes.monitor import render_rag_prometheus


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "WITH totals AS (SELECT 1 AS n) SELECT n FROM totals",
    "SHOW TABLES",
    "DESCRIBE orders",
    "SELECT /*+ MAX_EXECUTION_TIME(10000) */ SUM(payment_amount) FROM orders LIMIT 500",
    "SELECT ';' AS value",
    "SELECT '-- not a comment' AS value",
    # SQLAlchemy Inspector 在 MySQL 上反射表结构的只读语句，必须放行
    "SHOW CREATE TABLE orders",
    "SHOW CREATE TABLE `orders`",
    "SHOW CREATE VIEW order_summary",
    "(SELECT 1) UNION (SELECT 2)",
])
def test_read_only_sql_accepts_queries(sql):
    assert is_read_only_sql(sql)


@pytest.mark.parametrize("sql", [
    "DELETE\nFROM orders",
    "WITH x AS (SELECT 1) DELETE FROM orders",
    "SELECT * FROM orders INTO OUTFILE '/tmp/orders.csv'",
    "CALL dangerous_proc()",
    "SET @x = 1",
    "SELECT 1; DROP TABLE orders",
    "SELECT '--'; DROP TABLE orders",
    "SELECT '/*'; DELETE FROM orders",
    "SELECT SLEEP(10)",
    # 反射语句放行不等于放宽黑名单：多语句与其他 CREATE 变体依然拦截
    "SHOW CREATE TABLE orders; DROP TABLE orders",
    "SHOW CREATE PROCEDURE calc_revenue",
])
def test_read_only_sql_blocks_mutation_and_side_effects(sql):
    assert not is_read_only_sql(sql)


@pytest.mark.parametrize("sql", [
    # 这些写法曾绕过"仅整数字面量才收敛"的 LIMIT 检查。
    "SELECT * FROM orders LIMIT (1000000)",
    "SELECT * FROM orders LIMIT 100000+900000",
    "SELECT * FROM orders LIMIT NULL",
    "SELECT * FROM orders LIMIT 1e5",
    "SELECT * FROM orders LIMIT 1000.5",
])
def test_limit_is_rewritten_to_hard_cap(sql):
    result = validate_and_limit_sql(sql, max_rows=500)
    assert "LIMIT 500" in result.upper()


def test_qualified_table_is_rejected():
    with pytest.raises(SQLValidationError, match="库名"):
        validate_and_limit_sql("SELECT * FROM otherdb.orders LIMIT 500")


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(DISTINCT orders.order_id) FROM orders",
    "WITH t AS (SELECT o.order_id FROM orders AS o) SELECT COUNT(DISTINCT order_id) FROM t",
    "SELECT COUNT(DISTINCT o.order_id) FROM orders o JOIN orders p ON p.order_id = o.order_id",
    "SELECT COUNT(DISTINCT order_id) FROM (SELECT order_id FROM orders UNION SELECT order_id FROM orders) t",
])
def test_ai_business_sql_excludes_cancelled_orders_at_every_source(sql):
    query = validate_and_limit_sql(sql, exclude_cancelled_orders=True)
    assert is_read_only_sql(query)
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE orders (order_id TEXT, order_status TEXT)")
        db.executemany("INSERT INTO orders VALUES (?, ?)", [("a", "ACTIVE"), ("b", "CANCELLED"), ("c", "REFUNDED")])
        assert db.execute(query).fetchone() == (2,)
    finally:
        db.close()


@pytest.mark.parametrize("sql", [
    # 优化器提示会原样下发到数据库，却能反向拆掉本层防线：SET_VAR 关掉服务端
    # 超时/放大缓冲区，JOIN_ORDER 改写执行计划；apply_execution_guard 只重写第一个
    # SELECT 的提示，UNION 右臂里的会漏过，因此必须在 AST 层整体清除。
    "SELECT /*+ SET_VAR(max_execution_time=0) */ id FROM orders",
    "SELECT id FROM orders UNION SELECT /*+ SET_VAR(join_buffer_size=100000000) */ id FROM orders",
    "SELECT /*+ JOIN_ORDER(orders) */ id FROM orders",
    "SELECT /*+ MAX_EXECUTION_TIME(0) */ id FROM orders",
])
def test_optimizer_hints_are_stripped(sql):
    assert "/*+" not in validate_and_limit_sql(sql, max_rows=500)


@pytest.mark.parametrize(("sql", "reason"), [
    # CTE 与授权表重名会被白名单当作"已知 CTE 别名"剔除，从而用模型自造的行冒充真实结果。
    ("WITH orders AS (SELECT 'fake' AS x) SELECT * FROM orders", "重名"),
    # 子查询 LIMIT 只裁中间结果，根节点收敛到 500 并不能阻止 99 万行先被物化。
    ("SELECT * FROM (SELECT * FROM orders LIMIT 999999) t", "子查询"),
    ("SELECT id FROM orders LIMIT 999999 UNION SELECT id FROM orders", "子查询"),
    # 咨询锁不返回业务数据，却能长时间占住连接池里的连接。
    ("SELECT GET_LOCK('a', 60) FROM orders", "不允许的数据库函数"),
    ("SELECT RELEASE_LOCK('a') FROM orders", "不允许的数据库函数"),
])
def test_ast_layer_rejects_resource_abuse(sql, reason):
    with pytest.raises(SQLValidationError, match=reason):
        validate_and_limit_sql(sql, max_rows=500)


@pytest.mark.parametrize("sql", [
    # 收紧不能误伤正常分析口径：小的子查询 LIMIT 与 OFFSET 分页必须照常放行，
    # 否则模型会被迫改写成语义不同的 SQL。
    "SELECT id FROM (SELECT id FROM orders LIMIT 50) t",
    "SELECT id FROM orders LIMIT 100 OFFSET 200",
    "WITH totals AS (SELECT payment_amount AS n FROM orders) SELECT SUM(n) FROM totals",
])
def test_legitimate_limits_are_preserved(sql):
    result = validate_and_limit_sql(sql, max_rows=500)
    assert "LIMIT 50" in result or "LIMIT 100" in result or "LIMIT 500" in result


@pytest.mark.parametrize("sql", [
    "SELECT REPLACE(platform_type, 'APP', '应用') FROM orders LIMIT 100",
    "SELECT TRUNCATE(payment_amount, 0) FROM orders LIMIT 100",
])
def test_string_functions_are_not_mistaken_for_writes(sql):
    assert is_read_only_sql(sql)


@pytest.mark.parametrize("sql", [
    "SHOW GRANTS",
    "SHOW VARIABLES",
    "SHOW FULL PROCESSLIST",
])
def test_sensitive_show_statements_are_blocked(sql):
    assert not is_read_only_sql(sql)


def test_prometheus_label_injection_is_escaped():
    stats = {
        "retriever": {
            "score_buckets": {
                "[0.4,0.6)": 5,
                'x"\nmetrics_hacked 1': 1,
            }
        }
    }
    text = render_rag_prometheus(stats)
    # 正常分桶标签必须保留；带换行的标签必须整行丢弃，不能注入新指标。
    assert 'rag_score_bucket{range="[0.4,0.6)"} 5' in text
    assert "metrics_hacked" not in text


def test_rfm_recent_user_gets_lower_r_score():
    users = [
        {"user_name": "recent", "recency_days": 1, "frequency": 3, "monetary": 3000},
        {"user_name": "middle", "recency_days": 30, "frequency": 2, "monetary": 1000},
        {"user_name": "old", "recency_days": 180, "frequency": 1, "monetary": 100},
    ]
    scored = _score_users(users, n_bins=3)
    by_name = {u["user_name"]: u for u in scored}
    assert by_name["recent"]["r_score"] < by_name["old"]["r_score"]
    assert by_name["recent"]["segment"].startswith("重要")
    assert by_name["old"]["segment"].startswith("一般")


def test_quantile_scores_handle_duplicate_boundaries():
    values = [1] * 80 + [2] * 15 + [3] * 5
    scores = quantile_scores(values, n_bins=5)

    assert set(scores[:80]) == {1}
    assert set(scores[80:95]) == {5}
    assert set(scores[95:]) == {5}


def test_shared_segment_semantics():
    assert assign_segment(1, 5, 5, 3, 3, 3) == "重要价值客户"
    assert assign_segment(5, 1, 1, 3, 3, 3) == "一般挽留客户"


def test_rfm_redis_summary_excludes_full_user_lists():
    snapshot = {
        "reference_date": "2024-01-01",
        "total_users": 1,
        "n_bins": 5,
        "score_threshold": 3,
        "averages": {"recency_days": 1, "frequency": 2, "monetary": 100},
        "segments": [],
        "users": [{"user_name": "u1"}],
        "sorted_users": [{"user_name": "u1"}],
    }

    summary = _summary_from_snapshot(snapshot)

    assert "users" not in summary
    assert "sorted_users" not in summary
    assert summary["total_users"] == 1


def test_ai_query_uses_database_column_aliases(monkeypatch):
    class FakeMappings:
        @staticmethod
        def _rows():
            return [{
                "refund_rate": Decimal("13.18"),
                "avg_order_value": Decimal("994.81"),
            }]

        def __iter__(self):
            return iter(self._rows())

        @classmethod
        def all(cls):
            return cls._rows()

    class FakeResult:
        @staticmethod
        def mappings():
            return FakeMappings()

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        @staticmethod
        def execution_options(**_kwargs):
            return FakeConnection()

        @staticmethod
        def execute(_statement):
            return FakeResult()

    class FakeEngine:
        @staticmethod
        def connect():
            return FakeConnection()

    monkeypatch.setattr(
        ai_service,
        "_get_sync_engine",
        FakeEngine,
    )
    result = ai_service._execute_query_with_columns(
        "SELECT ROUND(1, 2) AS refund_rate, ROUND(3, 2) AS avg_order_value"
    )

    assert result == [{"refund_rate": 13.18, "avg_order_value": 994.81}]


@pytest.mark.asyncio
async def test_rfm_snapshot_prevents_concurrent_recalculation(monkeypatch):
    rfm_service.clear_rfm_snapshot_cache()
    calls = 0

    async def fake_build(_db, reference_date=None, n_bins=5):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return {"reference_date": "2024-01-01", "total_users": 0}

    monkeypatch.setattr(rfm_service, "_build_rfm_snapshot", fake_build)
    results = await asyncio.gather(
        *[rfm_service._get_rfm_snapshot(object()) for _ in range(5)]
    )

    assert calls == 1
    assert len(results) == 5
    rfm_service.clear_rfm_snapshot_cache()


@pytest.mark.asyncio
async def test_rfm_snapshot_is_scoped_to_data_version(monkeypatch):
    """另一进程（导入 CLI / 事件摄入）递增 data_version 后，陈旧快照不能被复用。

    键里缺版本号时，下一次请求会以 ":v{新版本}" 为键调用 @cached(versioned=True)，
    把旧快照当成新数据写入 Redis，版本化保证被击穿且固化 600 秒。
    """
    rfm_service.clear_rfm_snapshot_cache()
    calls = 0
    version = {"value": 7}

    class _VersionSession:
        async def scalar(self, _statement):
            return version["value"]

    async def fake_build(_db, reference_date=None, n_bins=5):
        nonlocal calls
        calls += 1
        return {"reference_date": "2024-01-01", "total_users": calls}

    monkeypatch.setattr(rfm_service, "_build_rfm_snapshot", fake_build)

    assert (await rfm_service._get_rfm_snapshot(_VersionSession()))["total_users"] == 1
    assert (await rfm_service._get_rfm_snapshot(_VersionSession()))["total_users"] == 1
    assert calls == 1

    version["value"] = 8
    assert (await rfm_service._get_rfm_snapshot(_VersionSession()))["total_users"] == 2
    assert calls == 2
    rfm_service.clear_rfm_snapshot_cache()


@pytest.mark.asyncio
async def test_clear_rfm_snapshot_cache_keeps_inflight_lock(monkeypatch):
    """数据变更随时可能触发清空；不能回收正在被等待的锁，也不能撑爆锁字典。"""
    rfm_service.clear_rfm_snapshot_cache()
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def slow_build(_db, reference_date=None, n_bins=5):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return {"reference_date": "2024-01-01", "total_users": 0}

    monkeypatch.setattr(rfm_service, "_build_rfm_snapshot", slow_build)
    tasks = [asyncio.create_task(rfm_service._get_rfm_snapshot(object())) for _ in range(3)]
    await asyncio.wait_for(entered.wait(), 1)

    rfm_service.clear_rfm_snapshot_cache()
    release.set()
    await asyncio.gather(*tasks)

    # 清空把锁一并清掉会让 3 个并发请求各自重算，且残留计数键无人回收。
    assert calls == 1
    assert len(rfm_service._snapshot_locks) <= 1
    rfm_service.clear_rfm_snapshot_cache()


@pytest.mark.asyncio
async def test_rfm_top_users_honors_requested_limit(monkeypatch):
    users = [{"user_name": f"u{i}"} for i in range(100)]

    async def fake_snapshot(_db, reference_date=None, n_bins=5):
        return {
            "reference_date": "2024-01-01",
            "total_users": 100,
            "sorted_users": users,
        }

    monkeypatch.setattr(rfm_service, "_get_rfm_snapshot", fake_snapshot)
    result = await get_rfm_top_users.__wrapped__(object(), limit=100)

    assert len(result["top_users"]) == 100


class _FakeRedis:
    """与 redis.asyncio 客户端同构的 fake：方法可 await。"""

    def __init__(self):
        self.data = {}

    async def setex(self, key, _ttl, value):
        self.data[key] = value

    async def get(self, key):
        return self.data.get(key)


@pytest.mark.asyncio
async def test_cached_pydantic_model_round_trips_through_redis(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(cache, "_redis_client", fake)
    monkeypatch.setattr(cache, "_redis_available", True)

    calls = 0

    @cache.cached(ttl=60)
    async def get_overview() -> SalesOverviewResponse:
        nonlocal calls
        calls += 1
        return SalesOverviewResponse(
            total_sales=100,
            total_orders=2,
            avg_order_value=50,
            total_users=2,
            refund_rate=0,
            total_refund_amount=0,
        )

    first = await get_overview()
    second = await get_overview()

    assert calls == 1
    assert isinstance(first, SalesOverviewResponse)
    assert isinstance(second, SalesOverviewResponse)
    assert second.total_sales == 100


@pytest.mark.asyncio
async def test_cached_function_without_return_annotation(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(cache, "_redis_client", fake)
    monkeypatch.setattr(cache, "_redis_available", True)

    calls = 0

    @cache.cached(ttl=60)
    async def get_data():
        nonlocal calls
        calls += 1
        return {"ok": True}

    assert signature(get_data).return_annotation is Signature.empty
    assert await get_data() == {"ok": True}
    assert await get_data() == {"ok": True}
    assert calls == 1


class _ExpiringRedis(_FakeRedis):
    """按调用顺序模拟键在「存在性检查」与「实际取值」之间过期。

    真实的读取顺序（与 60 RPS 峰值日志一致）：
      1) 装饰器外层 get()      -> None（未命中，进入防击穿锁）
      2) _cache_contains()     -> 看到键仍然存在
      3) 锁内 get()            -> None（恰好在此刻过期）
    修复前三步之后把 None 交给 Pydantic，抛 ValidationError 变成 500。
    """

    def __init__(self):
        super().__init__()
        self.sequence = [None, '{"stale": true}', None]
        self.cursor = 0

    async def get(self, key):
        value = self.sequence[min(self.cursor, len(self.sequence) - 1)]
        self.cursor += 1
        return value


@pytest.mark.asyncio
async def test_cache_none_between_check_and_read_recomputes(monkeypatch):
    fake = _ExpiringRedis()
    monkeypatch.setattr(cache, "_redis_client", fake)
    monkeypatch.setattr(cache, "_redis_available", True)
    cache._memory_cache.clear()

    calls = 0

    @cache.cached(ttl=60)
    async def get_overview() -> SalesOverviewResponse:
        nonlocal calls
        calls += 1
        return SalesOverviewResponse(
            total_sales=100,
            total_orders=2,
            avg_order_value=50,
            total_users=2,
            refund_rate=0,
            total_refund_amount=0,
        )

    result = await get_overview()

    # 键在检查与读取之间失效时必须重新计算，而不是把 None 送进 Pydantic。
    assert calls == 1
    assert isinstance(result, SalesOverviewResponse)
    assert result.total_sales == 100
    assert fake.cursor == 3  # 外层 get / 存在性检查 / 锁内 get


@pytest.mark.asyncio
async def test_cached_none_still_single_flights_for_unannotated(monkeypatch):
    """无返回注解的函数缓存 None 仍应命中，不能退化成每次都重算。"""
    fake = _FakeRedis()
    monkeypatch.setattr(cache, "_redis_client", fake)
    monkeypatch.setattr(cache, "_redis_available", True)
    cache._memory_cache.clear()

    calls = 0

    @cache.cached(ttl=60)
    async def lookup():
        nonlocal calls
        calls += 1
        return None

    assert await lookup() is None
    assert await lookup() is None
    assert calls == 1


class _FakeVersionSession:
    def __init__(self, version: int | None):
        self.version = version

    async def scalar(self, _statement):
        if self.version is None:
            raise RuntimeError("data_state 不可用")
        return self.version


@pytest.mark.asyncio
async def test_versioned_cache_switches_key_after_version_bump(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(cache, "_redis_client", fake)
    monkeypatch.setattr(cache, "_redis_available", True)
    calls = 0

    @cache.cached(ttl=60, versioned=True)
    async def load_versioned(db):
        nonlocal calls
        calls += 1
        return {"call": calls}

    session = _FakeVersionSession(7)
    assert await load_versioned(session) == {"call": 1}
    assert await load_versioned(session) == {"call": 1}

    session.version = 8
    assert await load_versioned(session) == {"call": 2}
    assert calls == 2


@pytest.mark.asyncio
async def test_versioned_cache_falls_back_to_ttl_when_version_unavailable(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(cache, "_redis_client", fake)
    monkeypatch.setattr(cache, "_redis_available", True)
    calls = 0

    @cache.cached(ttl=60, versioned=True)
    async def load_without_version(db):
        nonlocal calls
        calls += 1
        return {"call": calls}

    session = _FakeVersionSession(None)
    assert await load_without_version(session) == {"call": 1}
    assert await load_without_version(session) == {"call": 1}
    assert calls == 1


@pytest.mark.asyncio
async def test_cache_cleanup_removes_idle_redis_locks(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(cache, "_redis_client", fake)
    monkeypatch.setattr(cache, "_redis_available", True)
    cache._memory_cache.clear()
    cache._cache_locks.clear()

    @cache.cached(ttl=60)
    async def get_data():
        return {"ok": True}

    await get_data()
    assert len(cache._cache_locks) == 1
    assert cache.cleanup_memory_cache() == 0
    assert not cache._cache_locks


@pytest.mark.asyncio
async def test_tagged_invalidation_removes_only_affected_cache_entries(monkeypatch):
    monkeypatch.setattr(cache, "_redis_client", None)
    monkeypatch.setattr(cache, "_redis_available", False)
    await cache.clear()
    calls = {"analytics": 0, "other": 0}

    @cache.cached(ttl=60, tags=("analytics",))
    async def analytics_value():
        calls["analytics"] += 1
        return calls["analytics"]

    @cache.cached(ttl=60, tags=("other",))
    async def other_value():
        calls["other"] += 1
        return calls["other"]

    assert await analytics_value() == 1
    assert await other_value() == 1
    assert await cache.invalidate_tags("analytics") == 1
    assert await analytics_value() == 2
    assert await other_value() == 1


def test_principal_rate_limit_is_isolated_per_account(monkeypatch):
    monkeypatch.setitem(PRINCIPAL_RATE_LIMITS["ai"], "requests", 2)
    request = SimpleNamespace(url=SimpleNamespace(path="/api/ai/stream"))

    assert check_principal_rate_limit(request, "alice")["remaining"] == 1
    assert check_principal_rate_limit(request, "alice")["remaining"] == 0
    # bob 不受 alice 的额度影响；同一账号再请求才触发 429。
    assert check_principal_rate_limit(request, "bob")["remaining"] == 1
    with pytest.raises(HTTPException) as exc:
        check_principal_rate_limit(request, "alice")
    assert exc.value.status_code == 429
    assert exc.value.headers["X-RateLimit-Scope"] == "principal"


def test_principal_rate_limit_covers_stream_and_non_stream_bucket():
    request = SimpleNamespace(url=SimpleNamespace(path="/api/ai/query"))
    assert check_principal_rate_limit(request, "carol") is not None
    # 非 AI 查询路由不受主体桶影响。
    other = SimpleNamespace(url=SimpleNamespace(path="/api/orders"))
    assert check_principal_rate_limit(other, "carol") is None


def test_login_lockout_is_scoped_to_account_and_ip(monkeypatch):
    """锁定不能按账号全局生效，否则攻击者可锁死 admin；必须带客户端 IP。"""
    monkeypatch.setattr(rate_limiter, "LOGIN_FAILURE_LIMIT", 3)

    for _ in range(3):
        rate_limiter.record_login_failure("alice", "10.0.0.1")

    with pytest.raises(HTTPException) as exc:
        rate_limiter.check_login_lock("alice", "10.0.0.1")
    assert exc.value.status_code == 429
    assert exc.value.headers["X-RateLimit-Scope"] == "login"

    # 同账号其他 IP、同 IP 其他账号都不受影响。
    rate_limiter.check_login_lock("alice", "10.0.0.2")
    rate_limiter.check_login_lock("bob", "10.0.0.1")

    rate_limiter.clear_login_failures("alice", "10.0.0.1")
    rate_limiter.check_login_lock("alice", "10.0.0.1")


def test_business_order_count_uses_distinct_order_no():
    """订单表可能同一订单多行；所有经营指标必须按 DISTINCT 订单号统计。"""
    from sqlalchemy import select
    from sqlalchemy.dialects import mysql

    from backend.services.analytics_service import _ORDER_COUNT, _REFUND_ORDER_COUNT
    from backend.services.order_service import _ORDER_COUNT as order_rank_count

    for expression in (_ORDER_COUNT, order_rank_count):
        sql = str(select(expression).compile(dialect=mysql.dialect())).lower()
        assert "count(distinct" in sql
        assert "order_id" in sql

    refund_sql = str(
        select(_REFUND_ORDER_COUNT).compile(dialect=mysql.dialect())
    ).lower()
    assert "count(distinct" in refund_sql
    assert "case" in refund_sql


def test_proxy_headers_are_ignored_by_default():
    request = SimpleNamespace(
        headers={"x-real-ip": "203.0.113.9"},
        client=SimpleNamespace(host="127.0.0.1"),
    )
    assert _get_client_id(request) == "127.0.0.1"
    assert _get_client_id(request, trust_proxy_headers=True) == "203.0.113.9"


@pytest.mark.parametrize(
    ("jwt_secret", "admin_password"),
    [
        ("change-this-secret-in-production", "a-secure-admin-password"),
        ("short", "a-secure-admin-password"),
        ("a" * 32, "admin123"),
    ],
)
def test_production_rejects_insecure_credentials(jwt_secret, admin_password):
    with pytest.raises(ValueError):
        Settings(
            _env_file=None,
            debug=False,
            jwt_secret=jwt_secret,
            admin_password=admin_password,
        )


def test_order_sync_entrypoint_fails_closed():
    from backend.scripts import sync_orders as legacy_sync

    with pytest.raises(RuntimeError, match="启动时订单同步已停用"):
        legacy_sync.sync_orders()
