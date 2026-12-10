"""验证 Streamlit 的真实 WebSocket 首屏，stdin 每行一个独立会话令牌。"""

import argparse
import asyncio
import json
import math
import sys
import time

from streamlit.proto.BackMsg_pb2 import BackMsg
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
from websockets import connect


async def check(tokens: list[str], url: str, opens_per_second: int) -> None:
    ready = asyncio.Event()
    initial_times = []
    errors = []
    finished = 0

    async def session(index: int, token: str) -> None:
        nonlocal finished
        await asyncio.sleep(index / opens_per_second)
        started = time.monotonic()
        async with connect(
            url, subprotocols=["streamlit"], additional_headers={"Cookie": f"ea_session={token}"},
            open_timeout=12, max_size=16 * 1024 * 1024, proxy=None,
        ) as ws:
            msg = BackMsg()
            msg.rerun_script.SetInParent()
            await ws.send(msg.SerializeToString())
            graph_count = 0
            async with asyncio.timeout(20):
                while True:
                    frame = ForwardMsg.FromString(await ws.recv())
                    if frame.HasField("delta") and frame.delta.HasField("new_element"):
                        new = frame.delta.new_element
                        if new.HasField("exception"):
                            raise RuntimeError(new.exception.message)
                        if new.HasField("alert") and new.alert.format == 1:
                            raise RuntimeError("Streamlit 首屏显示错误提示")
                        if new.HasField("plotly_chart"):
                            graph_count += 1
                    if frame.HasField("script_finished"):
                        if frame.script_finished != 0:
                            raise RuntimeError(f"Streamlit 首屏执行失败：{frame.script_finished}")
                        break
            if "/BI/" in url and not graph_count:
                raise RuntimeError("BI 首屏缺少统计图")
            initial_times.append(time.monotonic() - started)
            finished += 1
            if finished == len(tokens):
                ready.set()
            await ready.wait()

    async def record(index: int, token: str) -> None:
        nonlocal finished
        try:
            await session(index, token)
        except Exception as exc:  # noqa: BLE001 - 逐会话记录失败以便对照分布
            errors.append(type(exc).__name__)
            finished += 1
            if finished >= len(tokens):
                ready.set()

    await asyncio.gather(*(record(i, token) for i, token in enumerate(tokens)))
    ordered = sorted(initial_times)
    p95 = ordered[math.ceil(len(ordered) * 0.95) - 1] if ordered else None
    print(json.dumps({
        "attempted": len(tokens), "first_render_complete": len(ordered), "error_types": errors,
        "render_p95_s": round(p95, 3) if p95 is not None else None,
    }))
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="ws://127.0.0.1:18089/BI/_stcore/stream")
    parser.add_argument("--opens-per-second", type=int, default=5)
    args = parser.parse_args()
    tokens = [line.strip() for line in sys.stdin if line.strip()]
    if not tokens or args.opens_per_second <= 0:
        parser.error("需要会话令牌与有效的开连速度")
    asyncio.run(check(tokens, args.url, args.opens_per_second))
