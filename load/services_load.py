"""固定到达率的 BI 压测。通过 stdin 读取隔离环境中的测试令牌，每行一个。"""

import argparse
import asyncio
import json
import math
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from collections import Counter, defaultdict
from urllib.parse import urlsplit

import httpx

PATHS = (
    "/api/bi/sales-dashboard",
    "/api/analytics/sales-trend",
    "/api/orders?page_size=20",
    "/api/bi/sales-dashboard",
    "/api/rfm/overview",
    "/api/bi/sales-dashboard",
    "/api/bi/rfm-dashboard?reference_date=2025-12-31",
    "/api/analytics/sales-overview",
    "/api/bi/sales-dashboard",
    "/api/orders?page_size=20",
)

# 流式问答与事件写入的耗时由模型延迟和写入链路决定，不属于看板/订单 SLO。
LATENCY_EXEMPT = frozenset({"/api/ai/stream", "/api/order-events"})
MAX_ERROR_RATE = 0.01


def acceptance_passed(error_rate: float, p95: dict[str, float], *, gate_latency: bool = True) -> bool:
    """判定一档压测是否通过。

    失败率是可用性信号，任何环境都必须守。延迟门槛只在独占机器上有意义：
    共享 runner 上压测进程与全栈同机争抢 CPU，同一份代码会稳定超出 SLO
    （实测 3–10 倍），因此 CI 只报告 P95 而不据此判定。
    """
    if error_rate >= MAX_ERROR_RATE:
        return False
    if not gate_latency:
        return True
    return all(
        value <= (2000 if "/rfm" in path else 500)
        for path, value in p95.items()
        if path not in LATENCY_EXEMPT
    )


async def run(
    url: str, duration: int, rps: int, tokens: list[str],
    ai_tokens: list[str], writer_tokens: list[str], *, gate_latency: bool = True,
) -> bool:
    outcomes = Counter()
    latencies = defaultdict(list)
    pending = set()
    max_inflight = asyncio.Semaphore(200)

    async with httpx.AsyncClient(
        base_url=url, timeout=8, limits=httpx.Limits(max_connections=200), trust_env=False,
    ) as client:
        async def request(idx: int) -> None:
            path = PATHS[idx % len(PATHS)]
            token = tokens[(idx + idx // len(tokens)) % len(tokens)]
            before = time.monotonic()
            mix_slot = idx % 100
            try:
                async with max_inflight:
                    if ai_tokens and mix_slot in {24, 57, 89}:
                        path = "/api/ai/stream"
                        token = ai_tokens[(idx // 100 * 3 + {24: 0, 57: 1, 89: 2}[mix_slot]) % len(ai_tokens)]
                        response = await client.post(
                            path, headers={"Authorization": f"Bearer {token}"}, json={"query": "查询总订单数"},
                        )
                        status = str(response.status_code)
                        if response.is_success and not any(
                            json.loads(line).get("type") == "final" for line in response.text.splitlines()
                        ):
                            status = "stream_error"
                    elif writer_tokens and mix_slot == 99:
                        path = "/api/order-events"
                        token = writer_tokens[idx // 100 % len(writer_tokens)]
                        order_id = f"LOAD-{uuid4().hex}"
                        response = await client.post(
                            path, headers={"Authorization": f"Bearer {token}"},
                            json={
                                "event_id": str(uuid4()), "order_id": order_id, "event_type": "ORDER_CREATED",
                                "occurred_at": datetime.now(UTC).isoformat(), "version": 1, "source": "load-only",
                                "payload": {
                                    "user_name": "load-only", "product_id": "LOAD-ONLY", "order_amount": "12",
                                    "payment_amount": "12", "platform_type": "APP",
                                },
                            },
                        )
                        status = str(response.status_code)
                        if response.is_success and "PROCESSED" not in response.text.upper():
                            status = "write_rejected"
                    else:
                        response = await client.get(path, headers={"Authorization": f"Bearer {token}"})
                        status = str(response.status_code)
            except httpx.HTTPError:
                status = "client_error"
            outcomes[status] += 1
            if status == "200":
                latencies[path.split("?")[0]].append((time.monotonic() - before) * 1000)

        started = time.monotonic()
        for index in range(rps * duration):
            await asyncio.sleep(max(0, started + index / rps - time.monotonic()))
            task = asyncio.create_task(request(index))
            pending.add(task)
            task.add_done_callback(pending.discard)
        await asyncio.gather(*pending)

    attempted = sum(outcomes.values())
    error_rate = 1 - outcomes["200"] / attempted
    p95 = {path: sorted(items)[math.ceil(len(items) * 0.95) - 1] for path, items in latencies.items()}
    print(json.dumps({
        "accounts": len(tokens) + len(ai_tokens) + len(writer_tokens), "duration_seconds": duration, "target_rps": rps,
        "achieved_rps": round(attempted / (time.monotonic() - started), 2),
        "status_counts": outcomes, "error_rate": round(error_rate, 5),
        "p95_ms": {key: round(value, 1) for key, value in p95.items()},
    }, ensure_ascii=False))
    return acceptance_passed(error_rate, p95, gate_latency=gate_latency)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:18089")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--rps", type=int, default=30)
    parser.add_argument("--ai-tokens", type=Path)
    parser.add_argument("--writer-tokens", type=Path)
    parser.add_argument(
        "--skip-latency-gate", action="store_true",
        help="只报告 P95 而不据此判定失败，用于共享 runner；失败率门槛仍然生效",
    )
    args = parser.parse_args()
    if urlsplit(args.url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("仅支持本地隔离验收环境")
    tokens = [line.strip() for line in sys.stdin if line.strip()]
    if not tokens or args.seconds < 1 or not 1 <= args.rps <= 100:
        parser.error("需要测试令牌，且时长和速率必须在允许范围内")
    ai_tokens = args.ai_tokens.read_text().splitlines() if args.ai_tokens else []
    writer_tokens = args.writer_tokens.read_text().splitlines() if args.writer_tokens else []
    passed = asyncio.run(run(
        args.url, args.seconds, args.rps, tokens, ai_tokens, writer_tokens,
        gate_latency=not args.skip_latency_gate,
    ))
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
