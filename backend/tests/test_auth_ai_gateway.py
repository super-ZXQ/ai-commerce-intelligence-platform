"""统一认证、权限边界与后端 AI 网关回归测试。

覆盖：
- 登录写入 HttpOnly Cookie，/api/auth/verify 支持 Cookie；
- 角色权限与账号停用、token_version 吊销；
- 服务凭据认证与权限交集；
- /api/ai/config 返回后端状态；NDJSON 流事件与审计只存哈希；
- 额度、单用户并发与排队超时；
- Nginx 对 /ai/、/BI/ 与 WebSocket 的统一鉴权配置；
- 认证库连接串、Redis 会话库与 Cookie 配置校验。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update

from backend.config import Settings
from backend.database import auth_session_factory
from backend.main import app
from backend.models.database_models import AIQueryAudit, AuthAuditLog, AuthUser, ServiceClient
from backend.models.schemas import AgentUsage, AIQueryResponse
from backend.scripts.manage_auth import _parse_scopes
from backend.services import ai_limits, ai_service
from backend.utils.auth import (
    ROLE_SCOPES,
    SCOPE_DATA_PII,
    decode_token,
    effective_scopes,
    hash_password,
    hash_service_key,
)
from backend.utils.pii import mask_user_name


@pytest.fixture
def event_loop():
    import asyncio

    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _login(client: AsyncClient, username: str, password: str) -> str:
    response = await client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


@pytest_asyncio.fixture
async def temp_admin():
    """临时管理员，避免测试依赖开发库中已有账号的口令。"""
    username = "admin_" + uuid.uuid4().hex[:8]
    password = "admin-pass-123456"
    async with auth_session_factory() as session:
        session.add(
            AuthUser(
                username=username,
                password_hash=hash_password(password),
                role="admin",
                scopes="",
                is_active=True,
                token_version=1,
            )
        )
        await session.commit()
    try:
        yield {"username": username, "password": password}
    finally:
        async with auth_session_factory() as session:
            await session.execute(delete(AuthUser).where(AuthUser.username == username))
            await session.commit()


@pytest_asyncio.fixture
async def admin_client(client: AsyncClient, temp_admin: dict):
    token = await _login(client, temp_admin["username"], temp_admin["password"])
    client.headers["Authorization"] = f"Bearer {token}"
    yield client


@pytest_asyncio.fixture
async def temp_identity():
    """创建临时用户/服务凭据，测试结束后清理。"""
    suffix = uuid.uuid4().hex[:8]
    created_users = ["ingest_" + suffix, "viewer_" + suffix]
    created_clients = ["svc_" + suffix]
    async with auth_session_factory() as session:
        session.add_all(
            [
                AuthUser(
                    username=created_users[0],
                    password_hash=hash_password("ingest-pass-123"),
                    role="ingest",
                    scopes="",
                    is_active=True,
                    token_version=1,
                ),
                AuthUser(
                    username=created_users[1],
                    password_hash=hash_password("viewer-pass-123"),
                    role="viewer",
                    scopes="",
                    is_active=True,
                    token_version=1,
                ),
                ServiceClient(
                    name=created_clients[0],
                    key_prefix="ci-service-k",
                    key_hash=hash_service_key("ci-service-secret-123"),
                    scopes="data:read",
                    is_active=True,
                ),
            ]
        )
        await session.commit()
    try:
        yield {
            "ingest": created_users[0],
            "viewer": created_users[1],
            "service": created_clients[0],
            "service_key": "ci-service-secret-123",
        }
    finally:
        async with auth_session_factory() as session:
            await session.execute(
                delete(AuthUser).where(AuthUser.username.in_(created_users))
            )
            await session.execute(
                delete(ServiceClient).where(ServiceClient.name.in_(created_clients))
            )
            await session.commit()


class TestSessionCookie:
    @pytest.mark.asyncio
    async def test_login_sets_httponly_cookie_and_verify_accepts_it(
        self, client: AsyncClient, temp_admin: dict
    ):
        response = await client.post(
            "/api/auth/login",
            json={"username": temp_admin["username"], "password": temp_admin["password"]},
        )
        assert response.status_code == 200
        cookie = response.headers.get("set-cookie", "")
        assert "ea_session=" in cookie
        assert "HttpOnly" in cookie
        assert "Path=/" in cookie

        verify = await client.get("/api/auth/verify")
        assert verify.status_code == 200
        assert verify.json()["username"] == temp_admin["username"]
        assert verify.json()["authenticated"] is True

        token = response.json()["access_token"]
        token_data = decode_token(token)
        assert token_data is not None
        # JWT 携带角色默认权限与显式权限的并集，便于客户端展示与排查。
        assert {"data:read", "ai:query", "admin:manage"} <= set(token_data.scopes)

    @pytest.mark.asyncio
    async def test_verify_without_session_is_401(self, client: AsyncClient):
        response = await client.get("/api/auth/verify")
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_verify_enforces_page_scope(
        self, client: AsyncClient, temp_identity: dict
    ):
        """Nginx 通过 X-Required-Scope 声明页面权限，viewer 不能打开 AI 页面壳。"""
        token = await _login(client, temp_identity["viewer"], "viewer-pass-123")
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Required-Scope": "ai:query",
        }
        assert (await client.get("/api/auth/verify", headers=headers)).status_code == 403
        allowed = {
            "Authorization": f"Bearer {token}",
            "X-Required-Scope": "data:read",
        }
        assert (await client.get("/api/auth/verify", headers=allowed)).status_code == 200

        # Nginx 实际传的是原始 URI；/ai/ 页面需要 ai:query，viewer 应被 403。
        ai_page = {
            "Authorization": f"Bearer {token}",
            "X-Original-URI": "/ai/",
        }
        assert (await client.get("/api/auth/verify", headers=ai_page)).status_code == 403
        bi_page = {
            "Authorization": f"Bearer {token}",
            "X-Original-URI": "/BI/",
        }
        assert (await client.get("/api/auth/verify", headers=bi_page)).status_code == 200

    @pytest.mark.asyncio
    async def test_login_lockout_after_repeated_failures(
        self, client: AsyncClient, temp_admin: dict, monkeypatch
    ):
        """连续失败后同账号+同 IP 进入锁定，正确密码也不能立即绕过。"""
        from backend.utils.rate_limiter import RATE_LIMITS

        # 放宽 IP 桶，确保第 6 次请求能到达路由层，验证的是账号+IP 锁定。
        monkeypatch.setitem(RATE_LIMITS["/api/auth/login"], "requests", 100)
        wrong = {"username": temp_admin["username"], "password": "wrong-password"}
        for _ in range(5):
            response = await client.post("/api/auth/login", json=wrong)
            assert response.status_code == 401

        locked = await client.post("/api/auth/login", json=wrong)
        assert locked.status_code == 429
        assert "登录失败次数过多" in locked.text

        correct = {
            "username": temp_admin["username"],
            "password": temp_admin["password"],
        }
        assert (await client.post("/api/auth/login", json=correct)).status_code == 429

    @pytest.mark.asyncio
    async def test_logout_clears_cookie(self, client: AsyncClient, temp_admin: dict):
        await client.post(
            "/api/auth/login",
            json={"username": temp_admin["username"], "password": temp_admin["password"]},
        )
        logout = await client.post("/api/auth/logout")
        assert logout.status_code == 200
        assert (await client.get("/api/auth/verify")).status_code == 401

    @pytest.mark.asyncio
    async def test_logout_revokes_bearer_token(self, client: AsyncClient, temp_identity: dict):
        """只删 Cookie 不足以吊销无状态 JWT；登出必须递增 token_version。"""
        token = await _login(client, temp_identity["viewer"], "viewer-pass-123")
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/api/orders", headers=headers)).status_code == 200

        assert (
            await client.post("/api/auth/logout", headers=headers)
        ).status_code == 200

        # 同一个 Bearer Token 在登出后必须立即失效。
        assert (await client.get("/api/orders", headers=headers)).status_code == 401

    @pytest.mark.asyncio
    async def test_page_logout_also_revokes_bearer_token(
        self, client: AsyncClient, temp_identity: dict
    ):
        """GET /logout 是 AI 助手与浏览器实际使用的退出入口，不能只删 Cookie。

        两条登出通道若分头实现，页面通道会漏掉 token_version 递增，
        已泄露的 Bearer Token 仍可用到 jwt_expire_minutes 到期。
        """
        token = await _login(client, temp_identity["viewer"], "viewer-pass-123")
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/api/orders", headers=headers)).status_code == 200

        logout = await client.get("/logout")
        assert logout.status_code == 303

        assert (await client.get("/api/orders", headers=headers)).status_code == 401
        assert (await client.get("/api/auth/verify")).status_code == 401


class TestRoleAndAccountState:
    @pytest.mark.asyncio
    async def test_ingest_role_cannot_read_business_data_or_ai(
        self, client: AsyncClient, temp_identity: dict
    ):
        token = await _login(client, temp_identity["ingest"], "ingest-pass-123")
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/api/orders", headers=headers)).status_code == 403
        assert (await client.get("/api/ai/config", headers=headers)).status_code == 403

    @pytest.mark.asyncio
    async def test_inactive_account_is_rejected(self, client: AsyncClient, temp_identity: dict):
        token = await _login(client, temp_identity["viewer"], "viewer-pass-123")
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/api/orders", headers=headers)).status_code == 200
        assert (
            await client.get("/api/bi/orders?page_size=1", headers=headers)
        ).status_code == 200

        async with auth_session_factory() as session:
            await session.execute(
                update(AuthUser)
                .where(AuthUser.username == temp_identity["viewer"])
                .values(is_active=False)
            )
            await session.commit()

        assert (await client.get("/api/orders", headers=headers)).status_code == 401
        # BI 数据入口同样按请求重新校验账号状态，不只依赖入口认证。
        assert (
            await client.get("/api/bi/orders?page_size=1", headers=headers)
        ).status_code == 401

    @pytest.mark.asyncio
    async def test_token_version_revokes_old_tokens(self, client: AsyncClient, temp_identity: dict):
        token = await _login(client, temp_identity["viewer"], "viewer-pass-123")
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/api/orders", headers=headers)).status_code == 200

        async with auth_session_factory() as session:
            await session.execute(
                update(AuthUser)
                .where(AuthUser.username == temp_identity["viewer"])
                .values(token_version=AuthUser.token_version + 1)
            )
            await session.commit()

        response = await client.get("/api/orders", headers=headers)
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_service_key_uses_its_own_scopes(self, client: AsyncClient, temp_identity: dict):
        headers = {"X-API-Key": temp_identity["service_key"]}
        assert (await client.get("/api/analytics/sales-overview", headers=headers)).status_code == 200
        assert (await client.get("/api/ai/config", headers=headers)).status_code == 403
        assert (
            await client.get("/api/orders", headers={"X-API-Key": "wrong-key"})
        ).status_code == 401


class TestBIAuthorization:
    @pytest.mark.asyncio
    async def test_viewer_reads_bi_but_cannot_export(self, client: AsyncClient, temp_identity: dict):
        token = await _login(client, temp_identity["viewer"], "viewer-pass-123")
        headers = {"Authorization": f"Bearer {token}"}

        assert (
            await client.get("/api/bi/orders?page_size=1", headers=headers)
        ).status_code == 200
        # 导出必须在后端按 data:export 拒绝，而不是靠页面隐藏按钮。
        denied = await client.get(
            "/api/export/rfm-segment",
            params={"segment": "重要价值客户"},
            headers=headers,
        )
        assert denied.status_code == 403
        assert "data:export" in denied.text

    @pytest.mark.asyncio
    async def test_viewer_sees_masked_user_names(self, client: AsyncClient, temp_identity: dict):
        """viewer 没有 data:pii，订单与排名接口只返回脱敏后的用户名。"""
        token = await _login(client, temp_identity["viewer"], "viewer-pass-123")
        headers = {"Authorization": f"Bearer {token}"}

        bi = await client.get("/api/bi/orders?page_size=1", headers=headers)
        assert bi.status_code == 200
        if bi.json()["items"] and bi.json()["items"][0]["user_name"]:
            assert "*" in bi.json()["items"][0]["user_name"]

        orders = await client.get("/api/orders?page_size=1", headers=headers)
        assert orders.status_code == 200
        items = orders.json()["items"]
        if items and items[0]["user_name"]:
            assert "*" in items[0]["user_name"]
            detail = await client.get(f"/api/orders/{items[0]['id']}", headers=headers)
            assert detail.status_code == 200
            assert "*" in detail.json()["user_name"]

        users = await client.get("/api/users?limit=1", headers=headers)
        assert users.status_code == 200
        if users.json() and users.json()[0]["user_name"]:
            assert "*" in users.json()[0]["user_name"]

        top = await client.get("/api/rfm/top-users?limit=1", headers=headers)
        assert top.status_code == 200
        if top.json()["top_users"] and top.json()["top_users"][0]["user_name"]:
            assert "*" in top.json()["top_users"][0]["user_name"]

    @pytest.mark.asyncio
    async def test_admin_sees_full_name_and_rfm_cache_is_not_poisoned(
        self, client: AsyncClient, temp_identity: dict, temp_admin: dict
    ):
        viewer_token = await _login(client, temp_identity["viewer"], "viewer-pass-123")
        viewer = await client.get(
            "/api/rfm/top-users?limit=1",
            headers={"Authorization": f"Bearer {viewer_token}"},
        )
        assert viewer.status_code == 200
        if not viewer.json()["top_users"]:
            pytest.skip("测试库没有 RFM 数据")
        masked = viewer.json()["top_users"][0]["user_name"]

        admin_token = await _login(client, temp_admin["username"], temp_admin["password"])
        admin = await client.get(
            "/api/rfm/top-users?limit=1",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert admin.status_code == 200
        full = admin.json()["top_users"][0]["user_name"]
        if not full:
            pytest.skip("TOP 用户没有用户名")
        # 若路由直接修改缓存 dict，admin 会拿到 viewer 脱敏后的值。
        assert full != masked
        assert "*" not in full

    @pytest.mark.asyncio
    async def test_ingest_role_cannot_read_bi(self, client: AsyncClient, temp_identity: dict):
        token = await _login(client, temp_identity["ingest"], "ingest-pass-123")
        headers = {"Authorization": f"Bearer {token}"}
        assert (
            await client.get("/api/bi/orders?page_size=1", headers=headers)
        ).status_code == 403
        assert (
            await client.get(
                "/api/export/rfm-segment",
                params={"segment": "重要价值客户"},
                headers=headers,
            )
        ).status_code == 403

    @pytest.mark.asyncio
    async def test_service_key_scopes_apply_to_bi(self, client: AsyncClient, temp_identity: dict):
        headers = {"X-API-Key": temp_identity["service_key"]}
        assert (
            await client.get("/api/bi/orders?page_size=1", headers=headers)
        ).status_code == 200
        assert (
            await client.get(
                "/api/export/rfm-segment",
                params={"segment": "重要价值客户"},
                headers=headers,
            )
        ).status_code == 403


class TestBackendAIConfig:
    @pytest.mark.asyncio
    async def test_config_reports_backend_state(
        self, admin_client: AsyncClient, temp_admin: dict
    ):
        response = await admin_client.get("/api/ai/config")
        assert response.status_code == 200
        data = response.json()
        assert data["mode"] in {"managed", "byok"}
        assert "rag" in data and "database" in data
        assert set(data["limits"]) == {
            "daily_request_limit",
            "max_inflight_per_user",
            "max_concurrency",
            "query_timeout_seconds",
        }
        assert data["principal"]["name"] == temp_admin["username"]
        assert "api_key" not in data


class TestAIStreamGateway:
    @pytest.mark.asyncio
    async def test_stream_emits_ndjson_events_and_audits_hash_only(
        self, admin_client: AsyncClient, temp_admin: dict, monkeypatch: pytest.MonkeyPatch
    ):
        query = "统计最近七天销售额"
        request_id = f"test-{uuid.uuid4().hex[:12]}"

        monkeypatch.setattr(ai_service, "resolve_model_config", lambda **_kwargs: None)

        async def fake_stream(query_text, thread_id, *, owner, config, on_step, on_token):
            assert owner == temp_admin["username"]
            on_step({"name": "route", "status": "success", "duration_ms": 1, "summary": "data"})
            on_token("部分")
            on_token("回答")
            return AIQueryResponse(
                answer="最终回答",
                request_id=request_id,
                thread_id=thread_id,
                intent="data",
                sources=[],
                steps=[
                    {"name": "route", "status": "success", "duration_ms": 1, "summary": "data"}
                ],
                usage=AgentUsage(input_tokens=3, output_tokens=2, total_tokens=5, latency_ms=12),
            )

        monkeypatch.setattr(ai_service, "stream_natural_language_query", fake_stream)

        response = await admin_client.post(
            "/api/ai/stream", json={"query": query, "thread_id": "stream-test"}
        )
        assert response.status_code == 200
        events = [json.loads(line) for line in response.text.splitlines() if line.strip()]
        types = [event["type"] for event in events]
        assert types[0] == "start"
        assert "step" in types and "token" in types
        assert types[-1] == "final"
        assert events[-1]["response"]["answer"] == "最终回答"
        assert "".join(e["delta"] for e in events if e["type"] == "token") == "部分回答"

        async with auth_session_factory() as session:
            row = (
                await session.execute(
                    select(AIQueryAudit).where(AIQueryAudit.request_id == request_id)
                )
            ).scalar_one()
            assert row.query_sha256 == hashlib.sha256(query.encode()).hexdigest()
            assert row.query_length == len(query)
            assert not hasattr(row, "query")
            await session.execute(delete(AIQueryAudit).where(AIQueryAudit.request_id == request_id))
            await session.commit()

    @pytest.mark.asyncio
    async def test_pop_last_turn_endpoint(
        self, admin_client: AsyncClient, temp_admin: dict, monkeypatch
    ):
        async def fake_pop(owner, thread_id, question=None):
            assert owner == temp_admin["username"]
            assert thread_id == "thread-1"
            assert question == "旧问题"
            return True

        monkeypatch.setattr(ai_service, "pop_last_conversation_turn", fake_pop)
        response = await admin_client.post(
            "/api/ai/pop-last-turn", json={"thread_id": "thread-1", "question": "旧问题"}
        )
        assert response.status_code == 200
        assert response.json() == {"removed": True}

    @pytest.mark.asyncio
    async def test_list_memories_is_scoped_to_the_authenticated_user(
        self, admin_client: AsyncClient, temp_admin: dict, monkeypatch
    ):
        from datetime import datetime

        from backend.services import memory_service

        async def fake_list(owner):
            assert owner == temp_admin["username"]
            return [
                memory_service.MemoryRecord(
                    key="default_metric",
                    value="订单量",
                    confidence=0.95,
                    source_thread_id="thread-1",
                    expires_at=None,
                    updated_at=datetime(2026, 11, 2, 10, 0),
                )
            ]

        monkeypatch.setattr(memory_service, "list_memories", fake_list)
        response = await admin_client.get("/api/ai/memories")
        assert response.status_code == 200
        assert response.json()["items"] == [
            {
                "key": "default_metric",
                "value": "订单量",
                "confidence": 0.95,
                "source_thread_id": "thread-1",
                "expires_at": None,
                "updated_at": "2026-11-02T10:00:00",
            }
        ]

    @pytest.mark.asyncio
    async def test_delete_memory_uses_authenticated_owner_and_validates_key(
        self, admin_client: AsyncClient, temp_admin: dict, monkeypatch
    ):
        from backend.services import memory_service

        calls: list[tuple[str, str]] = []

        async def fake_delete(owner, key):
            memory_service.normalize_memory_key(key)
            calls.append((owner, key))
            return key == "default_metric"

        monkeypatch.setattr(memory_service, "delete_memory", fake_delete)

        missing = await admin_client.delete("/api/ai/memories/default_platform")
        assert missing.status_code == 404
        assert missing.json()["detail"]["error_code"] == "MEMORY_NOT_FOUND"

        invalid = await admin_client.delete("/api/ai/memories/password")
        assert invalid.status_code == 400
        assert invalid.json()["detail"]["error_code"] == "MEMORY_KEY_INVALID"

        deleted = await admin_client.delete("/api/ai/memories/default_metric")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "key": "default_metric"}
        assert all(owner == temp_admin["username"] for owner, _ in calls)
        assert (temp_admin["username"], "default_metric") in calls

    @pytest.mark.asyncio
    async def test_list_and_delete_episodes_are_scoped_to_the_authenticated_user(
        self, admin_client: AsyncClient, temp_admin: dict, monkeypatch
    ):
        from datetime import datetime

        from backend.services import episode_memory_service

        async def fake_list(owner):
            assert owner == temp_admin["username"]
            return [
                episode_memory_service.EpisodeRecord(
                    id=7,
                    summary="问题：退款分析\n结论：13.6%",
                    created_at=datetime(2026, 10, 1, 10, 0),
                    expires_at=None,
                    has_vector=True,
                )
            ]

        calls: list[tuple[str, int]] = []

        async def fake_delete(owner, episode_id):
            calls.append((owner, episode_id))
            return episode_id == 7

        monkeypatch.setattr(episode_memory_service, "list_episodes", fake_list)
        monkeypatch.setattr(episode_memory_service, "delete_episode", fake_delete)

        response = await admin_client.get("/api/ai/episodes")
        assert response.status_code == 200
        assert response.json()["items"][0]["id"] == 7
        assert response.json()["items"][0]["summary"] == "问题：退款分析\n结论：13.6%"

        missing = await admin_client.delete("/api/ai/episodes/8")
        assert missing.status_code == 404
        assert missing.json()["detail"]["error_code"] == "EPISODE_NOT_FOUND"

        deleted = await admin_client.delete("/api/ai/episodes/7")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "id": 7}
        assert calls[-1] == (temp_admin["username"], 7)


class TestAIModelConnectionTest:
    """连接测试入口必须与 AI 查询共用额度、并发和审计。"""

    @staticmethod
    def _fake_config():
        return SimpleNamespace(mode="managed", model="test-model", api_key="test-key")

    @staticmethod
    async def _cleanup(principal: str) -> None:
        async with auth_session_factory() as session:
            await session.execute(
                delete(AIQueryAudit).where(AIQueryAudit.principal_name == principal)
            )
            await session.execute(
                delete(AuthAuditLog).where(AuthAuditLog.principal_name == principal)
            )
            await session.commit()

    @pytest.mark.asyncio
    async def test_acquires_slot_releases_and_writes_usage_audit(
        self, admin_client: AsyncClient, temp_admin: dict, monkeypatch: pytest.MonkeyPatch
    ):
        from backend.routes import ai as ai_routes

        acquired: list[str] = []

        class FakeSlot:
            released = False

            def release(self):
                self.released = True

        slot = FakeSlot()

        async def fake_acquire(principal_name, _auth_db):
            acquired.append(principal_name)
            return slot

        async def fake_test(_config):
            return True

        monkeypatch.setattr(ai_routes, "acquire_ai_slot", fake_acquire)
        monkeypatch.setattr(
            ai_service, "resolve_model_config", lambda **_kwargs: self._fake_config()
        )
        monkeypatch.setattr(ai_service, "test_model_connection", fake_test)

        try:
            response = await admin_client.post("/api/ai/test")
            assert response.status_code == 200, response.text
            assert response.json() == {
                "ok": True,
                "mode": "managed",
                "model": "test-model",
            }
            assert acquired == [temp_admin["username"]]
            assert slot.released is True

            async with auth_session_factory() as session:
                row = (
                    await session.execute(
                        select(AIQueryAudit).where(
                            AIQueryAudit.principal_name == temp_admin["username"],
                            AIQueryAudit.query_sha256
                            == hashlib.sha256(ai_routes._TEST_QUERY.encode()).hexdigest(),
                        )
                    )
                ).scalar_one()
                assert row.outcome == "success"
                assert row.model_mode == "managed"
                assert row.query_length == len(ai_routes._TEST_QUERY)
        finally:
            await self._cleanup(temp_admin["username"])

    @pytest.mark.asyncio
    async def test_quota_denied_prevents_model_call_and_audits_denial(
        self, admin_client: AsyncClient, temp_admin: dict, monkeypatch: pytest.MonkeyPatch
    ):
        from backend.routes import ai as ai_routes

        model_calls: list[str] = []

        async def fake_test(_config):
            model_calls.append("called")
            return True

        monkeypatch.setattr(
            ai_limits,
            "settings",
            SimpleNamespace(
                ai_daily_request_limit=0,
                ai_max_concurrency=1,
                ai_max_inflight_per_user=1,
                ai_queue_timeout_seconds=0.05,
            ),
        )
        monkeypatch.setattr(
            ai_service, "resolve_model_config", lambda **_kwargs: self._fake_config()
        )
        monkeypatch.setattr(ai_service, "test_model_connection", fake_test)

        try:
            response = await admin_client.post("/api/ai/test")
            assert response.status_code == 429
            assert response.json()["detail"]["error_code"] == "AI_DAILY_QUOTA_EXCEEDED"
            assert model_calls == []

            async with auth_session_factory() as session:
                row = (
                    await session.execute(
                        select(AIQueryAudit).where(
                            AIQueryAudit.principal_name == temp_admin["username"]
                        )
                    )
                ).scalar_one()
                assert row.outcome == "denied"
                assert row.error_category == "AI_DAILY_QUOTA_EXCEEDED"
                assert row.query_sha256 == hashlib.sha256(
                    ai_routes._TEST_QUERY.encode()
                ).hexdigest()

                audit = (
                    await session.execute(
                        select(AuthAuditLog).where(
                            AuthAuditLog.principal_name == temp_admin["username"],
                            AuthAuditLog.action == "ai.test",
                        )
                    )
                ).scalar_one()
                assert audit.outcome == "denied"
        finally:
            await self._cleanup(temp_admin["username"])


class TestAILimits:
    @pytest.mark.asyncio
    async def test_daily_quota_exceeded(self, monkeypatch: pytest.MonkeyPatch):
        principal = f"quota-{uuid.uuid4().hex[:8]}"
        async with auth_session_factory() as session:
            session.add(
                AIQueryAudit(
                    request_id=f"r-{uuid.uuid4().hex[:8]}",
                    principal_name=principal,
                    thread_id="",
                    model_mode="managed",
                    intent="data",
                    outcome="success",
                    query_sha256="0" * 64,
                    query_length=1,
                    created_at=datetime.now(UTC),
                )
            )
            await session.commit()

        monkeypatch.setattr(
            ai_limits, "settings", SimpleNamespace(ai_daily_request_limit=1)
        )
        async with auth_session_factory() as session:
            with pytest.raises(ai_limits.AIDailyQuotaExceeded):
                await ai_limits.ensure_quota(session, principal)
            await session.execute(
                delete(AIQueryAudit).where(AIQueryAudit.principal_name == principal)
            )
            await session.commit()

    @pytest.mark.asyncio
    async def test_inflight_and_queue_timeout(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(
            ai_limits,
            "settings",
            SimpleNamespace(
                ai_daily_request_limit=100,
                ai_max_concurrency=1,
                ai_max_inflight_per_user=1,
                ai_queue_timeout_seconds=0.05,
            ),
        )
        ai_limits._semaphores.clear()
        ai_limits._user_inflight.clear()

        class FakeDB:
            async def scalar(self, _stmt):
                return 0

        try:
            first = await ai_limits.acquire_ai_slot("alice", FakeDB())
            with pytest.raises(ai_limits.AIInflightExceeded):
                await ai_limits.acquire_ai_slot("alice", FakeDB())

            # bob 没有超单用户并发，但全局并发已被 alice 占满，排队超时。
            with pytest.raises(ai_limits.AIQueueTimeout):
                await ai_limits.acquire_ai_slot("bob", FakeDB())
            first.release()
        finally:
            ai_limits._semaphores.clear()
            ai_limits._user_inflight.clear()


class TestNginxAuthClosure:
    def test_ai_and_bi_require_auth_request_including_websocket(self):
        source = (
            __import__("pathlib").Path(__file__).resolve().parents[2]
            / "deploy"
            / "nginx.conf"
        ).read_text(encoding="utf-8")
        assert "location = /_auth" in source
        for block_name in ("location /ai/ {", "location /BI/ {"):
            block = source.split(block_name, 1)[1].split("\n        }", 1)[0]
            assert "auth_request /_auth;" in block
            assert "Upgrade $http_upgrade" in block
            assert "error_page 401 = @login_redirect;" in block
        stream_block = source.split("location = /api/ai/stream {", 1)[1].split("\n        }", 1)[0]
        assert "proxy_buffering off;" in stream_block
        login_block = source.split("location = /login {", 1)[1].split("\n        }", 1)[0]
        assert "auth_request" not in login_block


class TestFrontendBoundaries:
    @staticmethod
    def _source(relative: str) -> str:
        root = __import__("pathlib").Path(__file__).resolve().parents[2]
        return (root / relative).read_text(encoding="utf-8")

    def test_ai_page_has_no_business_answer_cache(self):
        source = self._source("ai-ecommerce-assistant/app.py")
        for forbidden in (
            "query_cache",
            "get_cache_key",
            "_cache_lookup",
            "_cache_store",
            "QUERY_CACHE_TTL_SECONDS",
            "model_fingerprint",
        ):
            assert forbidden not in source
        # 回答必须由后端实时生成，同一页面内不按问题文本复用旧结果。
        assert 'key_prefix=f"live_' in source

    def test_bi_page_reads_and_exports_only_through_backend(self):
        source = self._source("streamlit_app.py")
        for forbidden in (
            "pymysql",
            "sqlalchemy",
            "create_async_engine",
            "BI_DATA_SOURCE",
            "_load_orders_from_db",
        ):
            assert forbidden not in source
        assert "BiApiClient" in source
        # 看板改为服务端聚合后，页面只调用聚合接口，不再自行拉取订单分页。
        assert "fetch_sales_dashboard" in source
        assert "fetch_rfm_dashboard" in source
        assert "fetch_rfm_export" in source
        assert "data:export" in source
        # 导出必须由显式按钮触发，浏览分群/切换参数不得调用导出接口。
        export_block = source.split("# ── 导出CSV", 1)[1]
        assert 'if st.button("生成导出文件"' in export_block
        assert export_block.index("load_rfm_export(") > export_block.index(
            'if st.button("生成导出文件"'
        )
        assert "rfm_export" in export_block


class TestManageAuthScopes:
    def test_role_defaults_are_not_persisted_into_user_scopes(self):
        # 回归：把角色默认权限写进 scopes 列会让「收紧角色」对已有账号失效——
        # effective_scopes 取角色默认与显式权限的并集，旧值会被重新加回来。
        assert _parse_scopes(None) == set()
        assert _parse_scopes("") == set()

    def test_explicit_scopes_are_additive_only(self):
        assert _parse_scopes("ai:query") == {"ai:query"}
        # viewer 默认只有 data:read；显式追加后在鉴权时生效
        assert effective_scopes("viewer", "ai:query") == {"data:read", "ai:query"}
        assert effective_scopes("viewer", "") == {"data:read"}

    def test_unknown_explicit_scope_is_rejected(self):
        with pytest.raises(SystemExit, match="未知权限"):
            _parse_scopes("data:read,root:everything")

    def test_pii_scope_only_granted_to_analyst_and_admin(self):
        assert SCOPE_DATA_PII in ROLE_SCOPES["admin"]
        assert SCOPE_DATA_PII in ROLE_SCOPES["analyst"]
        assert SCOPE_DATA_PII not in ROLE_SCOPES["viewer"]
        assert SCOPE_DATA_PII not in ROLE_SCOPES["ingest"]

    def test_mask_user_name_keeps_short_identifiable_prefix(self):
        assert mask_user_name("张三") == "张*"
        assert mask_user_name("张三丰") == "张**"
        assert mask_user_name("Alice") == "Al***"
        assert mask_user_name("李") == "*"
        assert mask_user_name(None) is None
        assert mask_user_name("  ") == "  "


class TestAuthConfigValidation:
    def _settings(self, **overrides) -> Settings:
        values = dict(
            debug=True,
            jwt_secret="test-secret-not-for-production-use-only",
            admin_password="admin123",
            db_user="ea_app",
            db_password="app-p@ss",
            db_name="ea_test",
        )
        values.update(overrides)
        return Settings(**values)

    def test_auth_database_url_uses_least_privilege_account(self):
        settings = self._settings(auth_db_user="ea_auth", auth_db_password="auth:pw")
        assert "ea_auth" in settings.auth_async_database_url
        assert "auth%3Apw" in settings.auth_async_database_url
        assert "ea_app" not in settings.auth_async_database_url

    def test_auth_db_user_requires_password(self):
        with pytest.raises(ValueError, match="AUTH_DB_PASSWORD"):
            self._settings(auth_db_user="ea_auth")

    def test_session_redis_db_must_differ_from_cache_db(self):
        with pytest.raises(ValueError, match="REDIS_SESSION_DB"):
            self._settings(redis_db=0, redis_session_db=0)

    def test_session_redis_url_uses_session_db(self):
        settings = self._settings(redis_db=0, redis_session_db=2, redis_password="r:pass")
        assert settings.redis_session_url.endswith("/2")
        assert settings.redis_url.endswith("/0")

    def test_cookie_samesite_none_requires_secure(self):
        with pytest.raises(ValueError, match="AUTH_COOKIE_SECURE"):
            self._settings(auth_cookie_samesite="none", auth_cookie_secure=False)

    def test_cookie_name_is_validated(self):
        with pytest.raises(ValueError, match="AUTH_COOKIE_NAME"):
            self._settings(auth_cookie_name="bad cookie;name")

    def test_ai_limit_values_must_be_positive(self):
        with pytest.raises(ValueError, match="AI_MAX_CONCURRENCY"):
            self._settings(ai_max_concurrency=0)

    def test_production_rejects_truncated_bcrypt_hash(self):
        # Docker Compose 未转义 $ 时会把哈希吞成 "$2b$12$"，必须在启动时拒绝。
        with pytest.raises(ValueError, match="ADMIN_PASSWORD"):
            Settings(
                _env_file=None,
                debug=False,
                jwt_secret="a" * 40,
                admin_password="$2b$12$",
            )


class TestWorkspacePage:
    """新工作台的浏览器会话边界与静态资源回归。"""

    @pytest.mark.asyncio
    async def test_anonymous_workspace_redirects_to_safe_login(self, client: AsyncClient):
        response = await client.get("/workspace")
        assert response.status_code in (302, 303, 307)
        assert response.headers["location"].endswith("/login?next=/workspace")

    @pytest.mark.asyncio
    async def test_viewer_with_cookie_can_open_workspace(self, client: AsyncClient, temp_identity: dict):
        login = await client.post(
            "/api/auth/login",
            json={"username": temp_identity["viewer"], "password": "viewer-pass-123"},
        )
        assert login.status_code == 200
        page = await client.get("/workspace")
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert "经营工作台" in page.text
        assert "/static/css/workspace.css" in page.text
        assert "/static/js/workspace.js" in page.text
        assert page.headers["cache-control"] == "no-store"

    @pytest.mark.asyncio
    async def test_role_without_data_read_is_rejected(self, client: AsyncClient, temp_identity: dict):
        login = await client.post(
            "/api/auth/login",
            json={"username": temp_identity["ingest"], "password": "ingest-pass-123"},
        )
        assert login.status_code == 200
        response = await client.get("/workspace")
        assert response.status_code == 403
        assert "data:read" in response.json()["detail"]

    @pytest.mark.asyncio
    async def test_viewer_without_import_scope_gets_403(self, client: AsyncClient, temp_identity: dict):
        login = await client.post(
            "/api/auth/login",
            json={"username": temp_identity["viewer"], "password": "viewer-pass-123"},
        )
        assert login.status_code == 200
        # 导入页必须由服务端校验 data:import，不能只靠前端隐藏入口。
        response = await client.get("/workspace/import")
        assert response.status_code == 403
        assert "data:import" in response.json()["detail"]

    @pytest.mark.asyncio
    async def test_login_page_is_not_cached_and_keeps_role_scene(self, client: AsyncClient):
        response = await client.get("/login")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        # 旧版登录页没有角色区；缓存旧页面会让密码隐私态交互整体失效。
        assert 'id="char-scene"' in response.text
        assert "/static/css/login.css" in response.text
        assert "/static/js/login.js" in response.text

    @pytest.mark.asyncio
    async def test_workspace_assets_are_served_and_never_store_tokens(self, client: AsyncClient):
        assets = (
            "/static/css/workspace.css",
            "/static/js/workspace.js",
            "/static/js/workspace-api.js",
            "/static/js/workspace-charts.js",
            "/static/css/login.css",
            "/static/js/login.js",
            "/static/css/import.css",
            "/static/js/import.js",
        )
        for path in assets:
            response = await client.get(path)
            assert response.status_code == 200, f"{path} 未被静态服务返回"
        workspace_js = (await client.get("/static/js/workspace.js")).text
        login_js = (await client.get("/static/js/login.js")).text
        # 浏览器只依赖 HttpOnly Cookie，令牌不得写入 localStorage/sessionStorage。
        for source in (workspace_js, login_js):
            assert "localStorage" not in source
            assert "sessionStorage" not in source
        assert "credentials: 'same-origin'" in (await client.get("/static/js/workspace-api.js")).text
