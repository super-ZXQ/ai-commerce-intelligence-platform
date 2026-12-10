import logging

import pytest
from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError

from agent_core.sql_safety import SQLValidationError, validate_and_limit_sql
from backend.service_app import create_app
from backend.utils.shared_limits import SharedLimits


def test_domain_routes_and_gateway_documentation():
    expected = {
        "identity": "/api/auth/login",
        "commerce": "/api/bi/sales-dashboard",
        "ai": "/api/ai/stream",
    }
    portal = create_app("portal").openapi()["paths"]
    for role, entrypoint in expected.items():
        paths = create_app(role).openapi()["paths"]
        assert entrypoint in portal
        assert entrypoint in paths
        assert not paths.keys() & (set(expected.values()) - {entrypoint})
        assert not any(path.startswith("/internal/") for path in paths)


def test_anonymous_order_query_keeps_distinct_customer_semantics():
    statement = validate_and_limit_sql(
        "SELECT COUNT(DISTINCT user_name) AS customers FROM orders",
        orders_projection=("order_seq_id", "order_status"), exclude_cancelled_orders=True,
    )
    assert "COUNT(DISTINCT user_name)" in statement
    assert "SHA2(CONCAT(:bi_pii_pepper, user_name), 256) AS user_name" in statement
    assert "order_status <> 'CANCELLED'" in statement
    assert statement.endswith("LIMIT 500")


def test_anonymous_order_query_rejects_input_placeholders():
    with pytest.raises(SQLValidationError, match="不支持外部绑定参数"):
        validate_and_limit_sql(
            "SELECT * FROM orders WHERE user_name = :owner",
            orders_projection=("order_seq_id",),
        )


class _BrokenRedis:
    """模拟 Redis 不可用：任何命令都抛 RedisError。"""

    async def eval(self, *args, **kwargs):
        raise RedisConnectionError("connection reset by peer")

    async def ttl(self, *args, **kwargs):
        raise RedisConnectionError("connection reset by peer")

    async def delete(self, *args, **kwargs):
        raise RedisConnectionError("connection reset by peer")


@pytest.mark.asyncio
async def test_shared_limits_fail_closed_rejection_leaves_trace(caplog):
    """Redis 不可用时必须拒绝而不是放开配额，且拒绝要在服务端留痕。

    这类拒绝在网关只表现为一个 503，服务端若不记录限流键与异常类型，
    运维就无法区分 Redis 抖动、连接问题和脚本错误，只能反复靠猜。
    """
    shared = SharedLimits(_BrokenRedis())

    with caplog.at_level(logging.WARNING, logger="backend.utils.shared_limits"):
        with pytest.raises(HTTPException) as window_error:
            await shared._window("commerce:ip:api:10.0.0.1", 6000, 60)
        assert window_error.value.status_code == 503
        assert "commerce:ip:api:10.0.0.1" in caplog.text
        assert "ConnectionError" in caplog.text

        with pytest.raises(HTTPException) as login_error:
            await shared.check_login("alice", "10.0.0.1")
        assert login_error.value.status_code == 503

        with pytest.raises(HTTPException) as record_error:
            await shared.record_login("alice", "10.0.0.1", success=False)
        assert record_error.value.status_code == 503

    # 登录键是摘要，日志里不能出现明文用户名，否则等于把凭据写进日志。
    assert "alice" not in caplog.text
    assert caplog.text.count("WARNING") == 3
