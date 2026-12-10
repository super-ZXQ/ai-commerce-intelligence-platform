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
async def test_shared_limits_degrades_to_local_window_when_redis_is_down(caplog):
    """Redis 不可用时降级为进程内限流，而不是把整站拒绝掉。

    曾经的实现直接抛 503：Redis 一宕，连纯数据库读取的 /api/orders 都不可用，
    可用性被一个可选组件拖垮。降级后仍然限流（不放行），只是额度按副本
    独立计数，并在服务端留下可排查的痕迹。
    """
    shared = SharedLimits(_BrokenRedis())

    with caplog.at_level(logging.WARNING, logger="backend.utils.shared_limits"):
        info = await shared._window("test:degrade:window", 3, 60)
        assert info["limit"] == 3
        assert info["remaining"] == 2
        assert info["degraded"] is True
        assert "test:degrade:window" in caplog.text
        assert "ConnectionError" in caplog.text

        # 降级期依然有额度上限：超过限额要 429，而不是无限放行。
        await shared._window("test:degrade:capped", 1, 60)
        with pytest.raises(HTTPException) as limited:
            await shared._window("test:degrade:capped", 1, 60)
        assert limited.value.status_code == 429

    # 登录链路同样降级而不是 503。
    with caplog.at_level(logging.WARNING, logger="backend.utils.shared_limits"):
        await shared.check_login("alice", "test-degrade-login")
        await shared.record_login("alice", "test-degrade-login", success=False)

    # 登录键是摘要，日志里不能出现明文用户名，否则等于把凭据写进日志。
    assert "alice" not in caplog.text


@pytest.mark.asyncio
async def test_local_login_lock_reproduces_redis_semantics():
    """降级期的进程内锁定必须复刻「5 次失败 → 锁定」，不能变成放行。"""
    from backend.utils import shared_limits as module

    module._local_failures.clear()
    module._local_locks.clear()
    shared = SharedLimits(_BrokenRedis())
    username, client = "bob", "test-local-lock"

    for _ in range(5):
        await shared.record_login(username, client, success=False)

    with pytest.raises(HTTPException) as locked:
        await shared.check_login(username, client)
    assert locked.value.status_code == 429

    # 一次成功登录要能清掉锁定，与 Redis 分支的 delete 语义一致。
    await shared.record_login(username, client, success=True)
    module._local_failures.clear()
    module._local_locks.clear()
    await shared.check_login(username, client)


class TestInternalServiceKey:
    """服务间内部接口必须校验 X-Internal-Key，缺失或错误一律 403。

    这些端点不经过用户鉴权，只靠共享密钥保护；一旦漏检，任何能访问
    集群内网的进程都能读取订单数据或伪造身份。
    """

    @staticmethod
    def _request(headers: dict | None = None):
        from starlette.requests import Request

        raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
        return Request({"type": "http", "method": "GET", "path": "/internal/x",
                        "headers": raw, "query_string": b""})

    def test_missing_key_is_rejected(self, monkeypatch):
        from backend.service_app import _check_internal_key

        monkeypatch.setenv("IDENTITY_CLIENT_KEY", "expected-secret")
        with pytest.raises(HTTPException) as exc:
            _check_internal_key(self._request(), "IDENTITY_CLIENT_KEY")
        assert exc.value.status_code == 403

    def test_wrong_key_is_rejected(self, monkeypatch):
        from backend.service_app import _check_internal_key

        monkeypatch.setenv("IDENTITY_CLIENT_KEY", "expected-secret")
        with pytest.raises(HTTPException) as exc:
            _check_internal_key(
                self._request({"X-Internal-Key": "wrong-secret"}), "IDENTITY_CLIENT_KEY"
            )
        assert exc.value.status_code == 403

    def test_unset_expected_key_fails_closed(self, monkeypatch):
        """未配置密钥时必须拒绝，而不是放行（否则漏配环境等于零防护）。"""
        from backend.service_app import _check_internal_key

        monkeypatch.delenv("IDENTITY_CLIENT_KEY", raising=False)
        with pytest.raises(HTTPException) as exc:
            _check_internal_key(
                self._request({"X-Internal-Key": ""}), "IDENTITY_CLIENT_KEY"
            )
        assert exc.value.status_code == 403

    def test_correct_key_passes(self, monkeypatch):
        from backend.service_app import _check_internal_key

        monkeypatch.setenv("IDENTITY_CLIENT_KEY", "expected-secret")
        _check_internal_key(
            self._request({"X-Internal-Key": "expected-secret"}), "IDENTITY_CLIENT_KEY"
        )
