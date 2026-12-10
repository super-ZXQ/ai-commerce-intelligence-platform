import pytest

from agent_core.sql_safety import SQLValidationError, validate_and_limit_sql
from backend.service_app import create_app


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
