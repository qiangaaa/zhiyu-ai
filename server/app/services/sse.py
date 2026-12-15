"""SSE 事件封装：统一事件格式，便于前端解析。"""
import json
from collections.abc import AsyncIterator

from app.adapters.openai_compatible import stream_chat
from app.core.model_params import ModelParams, build_upstream_payload


def event(name: str, data: dict) -> str:
    """构造一个 text/event-stream 事件帧。"""
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def upstream_payload(
    model_name: str, messages: list[dict], params: ModelParams
) -> dict:
    """构造上游请求体，显式带 stream=true。"""
    return build_upstream_payload(model_name, messages, params, stream=True)


async def iter_upstream(
    base_url: str,
    api_key: str | None,
    payload: dict,
) -> AsyncIterator[tuple[str, dict]]:
    """把上游流式事件转成 (事件名, 数据) 对，供端点直接发 SSE。"""
    async for item in stream_chat(base_url, api_key, payload):
        if item["type"] == "delta":
            yield "delta", {"content": item["content"]}
        elif item["type"] == "reasoning":
            yield "reasoning", {"content": item["content"]}
        elif item["type"] == "usage":
            yield "usage", {"usage": item["usage"]}
