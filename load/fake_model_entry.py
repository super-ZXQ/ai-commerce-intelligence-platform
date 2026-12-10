"""只挂载到隔离验收容器的固定延迟模型，保留真实 Agent、SQL 和流式路由。"""

import asyncio
from functools import lru_cache

from agent_core.models import ModelResponse
from agent_core.streaming import emit_token
from backend.services import ai_service
from backend.service_app import app


class FixtureAdapter:
    async def generate_sql(self, *args) -> ModelResponse:
        await asyncio.sleep(0.25)
        return ModelResponse("SELECT COUNT(*) AS order_count FROM orders", total_tokens=5)

    async def choose_refund_analysis(self, *args) -> ModelResponse:
        return ModelResponse("finish")

    async def astream_answer(self, *args) -> ModelResponse:
        await asyncio.sleep(0.5)
        emit_token("已完成")
        await asyncio.sleep(2)
        emit_token("订单查询")
        return ModelResponse("已完成订单查询", total_tokens=8)


@lru_cache
def runtime():
    return ai_service._build_runtime(FixtureAdapter())


ai_service._get_default_runtime = runtime

__all__ = ["app"]
