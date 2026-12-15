"""OpenAI 兼容供应商：模型发现、流式对话与非流式补全。"""
import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.adapters.base import (
    OpenAICompatibleAdapter,
    UpstreamError,
    upstream_error_from_response,
)

# F2-09：429 过载时最多尝试 3 次（1 次初始 + 2 次退避重试）。
STREAM_MAX_ATTEMPTS = 3
STREAM_BACKOFF_BASE = 1.0  # 秒，指数退避 1s / 2s


class OpenAICompatibleProvider(OpenAICompatibleAdapter):
    """通用 OpenAI 兼容供应商实现。"""
    async def list_models(self) -> list[dict[str, Any]]:
        """拉取模型列表并归一化为 {model_name}。"""
        async with self.build_client() as client:
            resp = await client.get(self.models_path)
            resp.raise_for_status()
            payload = resp.json()
        models = payload.get("data", []) if isinstance(payload, dict) else payload
        return [
            {"model_name": item["id"]} for item in models if isinstance(item, dict) and item.get("id")
        ]


async def discover_models(base_url: str, api_key: str | None = None) -> list[dict[str, Any]]:
    """发现指定供应商的可用模型。"""
    return await OpenAICompatibleProvider(base_url, api_key).list_models()


async def stream_chat(
    base_url: str,
    api_key: str | None,
    payload: dict[str, Any],
) -> AsyncIterator[dict[str, Any]]:
    """流式对话：逐行解析上游 SSE，产出 delta / reasoning / usage 事件。

    只透传文本内容与用量，不把上游原始字节暴露给前端。
    """
    provider = OpenAICompatibleProvider(base_url, api_key)
    async with provider.build_client(timeout=300) as client:
        # F2-09：重试只在首 token 之前发生；一旦开始 yield 就不再重试，
        # 避免重复内容。
        resp = await _send_stream_request(client, provider.chat_path, payload)
        try:
            if resp.status_code >= 400:
                # F2-07：4xx 常是参数不合规，保留上游 message；5xx 统一文案避免泄漏。
                if 400 <= resp.status_code < 500:
                    # F2-11：stream=True 的响应体未读取，直接 json() 会抛
                    # ResponseNotRead（RuntimeError 子类），逃逸后变通用文案。
                    await resp.aread()
                    raise upstream_error_from_response(resp)
                raise UpstreamError(f"模型服务返回 {resp.status_code}", resp.status_code)
            async for line in resp.aiter_lines():
                if line.strip() == "data: [DONE]":
                    break
                for item in _parse_sse_line(line):
                    yield item
        finally:
            # F2-10：httpx 0.28 的 Response 不支持 async with，
            # 必须显式关闭流式连接，否则连接泄漏且生成器抛 TypeError。
            await resp.aclose()


async def _send_stream_request(
    client: httpx.AsyncClient, path: str, payload: dict[str, Any]
) -> httpx.Response:
    """发流式请求；429 时指数退避重试，返回非 429 响应。

    在首个 token 产出前调用，天然不会造成重复内容。
    """
    for attempt in range(STREAM_MAX_ATTEMPTS):
        try:
            request = client.build_request("POST", path, json=payload)
            resp = await client.send(request, stream=True)
        except Exception as exc:  # noqa: BLE001 网络层异常不带响应体
            raise UpstreamError(f"上游连接失败：{type(exc).__name__}") from exc
        if resp.status_code != 429:
            return resp
        await resp.aclose()
        if attempt < STREAM_MAX_ATTEMPTS - 1:
            await asyncio.sleep(STREAM_BACKOFF_BASE * (2 ** attempt))
    # 全部尝试都是 429。
    raise UpstreamError("模型服务繁忙（429），已重试仍过载，请稍后再试", 429)


def _parse_sse_line(line: str) -> list[dict[str, Any]]:
    """解析一行上游 SSE，返回零到多个事件；[DONE] 由调用方识别。"""
    if not line.startswith("data: "):
        return []
    raw = line[6:].strip()
    if raw == "[DONE]":
        return []
    try:
        chunk = json.loads(raw)
    except json.JSONDecodeError:
        return []
    choices = chunk.get("choices") or []
    if not choices:
        return [{"type": "usage", "usage": chunk["usage"]}] if chunk.get("usage") else []
    delta = choices[0].get("delta") or {}
    items: list[dict[str, Any]] = []
    if delta.get("content"):
        items.append({"type": "delta", "content": delta["content"]})
    # Qwen3 的思考内容放在 reasoning_content 中。
    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
    if reasoning:
        items.append({"type": "reasoning", "content": reasoning})
    finish_reason = choices[0].get("finish_reason")
    if finish_reason:
        items.append({"type": "finish", "reason": finish_reason})
    return items


async def complete(
    base_url: str,
    api_key: str | None,
    payload: dict[str, Any],
) -> tuple[str, dict | None]:
    """非流式补全，返回（文本, 用量）；供 compact 摘要调用。"""
    provider = OpenAICompatibleProvider(base_url, api_key)
    async with provider.build_client(timeout=60) as client:
        resp = await client.post(provider.chat_path, json=payload)
        resp.raise_for_status()
        data = resp.json()
    choices = data.get("choices") or []
    content = choices[0].get("message", {}).get("content", "") if choices else ""
    return content, data.get("usage")
