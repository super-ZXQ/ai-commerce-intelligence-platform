"""验证 20 路跨副本流式问答，通过 stdin 提供分析员测试令牌。"""

import asyncio
import json
import sys
import time

import httpx


async def main(tokens: list[str]) -> None:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18089"
    limits = httpx.Limits(max_connections=24)
    async with httpx.AsyncClient(base_url=base, limits=limits, timeout=20, trust_env=False) as client:
        opened = 0
        all_open = asyncio.Event()

        async def ask(token: str):
            nonlocal opened
            started = time.monotonic()
            first_token = None
            result = None
            async with client.stream(
                "POST", "/api/ai/stream", headers={"Authorization": f"Bearer {token}"},
                json={"query": "查询总订单数"},
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    event = json.loads(line)
                    if event["type"] == "start":
                        opened += 1
                        if opened == 20:
                            all_open.set()
                    if event["type"] == "token" and first_token is None:
                        first_token = time.monotonic() - started
                    if event["type"] == "final":
                        result = event["response"]
            if first_token is None or not result or not result["result"] or result["result"][0]["order_count"] <= 0:
                raise RuntimeError(f"流式结果未通过校验：{result and result.get('sql_error')}")
            return first_token

        tasks = [asyncio.create_task(ask(token)) for token in tokens[:20]]
        await asyncio.wait_for(all_open.wait(), timeout=10)
        duplicate = await client.post(
            "/api/ai/stream", headers={"Authorization": f"Bearer {tokens[0]}"},
            json={"query": "查询订单数"},
        )
        if duplicate.status_code != 429:
            raise RuntimeError(f"重复 AI 请求返回 {duplicate.status_code}，预期 429")
        samples = sorted(await asyncio.gather(*tasks))
        await ask(tokens[0])
        print(json.dumps({"completed_streams": len(samples), "first_token_p95_s": round(samples[18], 3),
                          "same_user_quota": duplicate.status_code, "slot_reused": True}))


if __name__ == "__main__":
    tokens = [line.strip() for line in sys.stdin if line.strip()]
    if len(tokens) < 20:
        raise SystemExit("需要至少 20 个分析员测试令牌")
    asyncio.run(main(tokens))
