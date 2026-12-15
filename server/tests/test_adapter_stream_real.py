"""真实适配器路径回归：不再 stub stream_chat，直接跑 httpx 流式链路。

F2-10 教训：117 项测试全绿却漏掉「Response 不支持 async with」，
因为所有测试都把上游 stub 掉了。本文件用 MockTransport 驱动真实实现。
"""
import asyncio
import json

import httpx
import pytest

from app.adapters import openai_compatible as adapter
from app.adapters.base import UpstreamError

# 当前用例的 handler；由 monkeypatch 替换 build_client 时闭包捕获。
_current_handler: dict = {"handler": None}


def _sse_body(chunks: list[dict], usage: dict | None = None) -> str:
    """构造 OpenAI 兼容流式响应体。"""
    lines = [f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks]
    if usage:
        lines.append(f"data: {json.dumps({'usage': usage})}\n\n")
    lines.append("data: [DONE]\n\n")
    return "".join(lines)


def _delta(content: str, reasoning: str | None = None) -> dict:
    """构造一个 delta chunk。"""
    inner: dict = {"content": content}
    if reasoning:
        inner["reasoning_content"] = reasoning
    return {"choices": [{"delta": inner}]}


@pytest.fixture(autouse=True)
def patched_client(monkeypatch):
    """把 build_client 换成带 MockTransport 的客户端，驱动真实适配器实现。"""
    def build(self, timeout: int = 30) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url, headers={"Authorization": "Bearer test"},
            timeout=timeout, transport=httpx.MockTransport(_current_handler["handler"]),
        )

    monkeypatch.setattr(adapter.OpenAICompatibleProvider, "build_client", build)
    monkeypatch.setattr(adapter, "STREAM_BACKOFF_BASE", 0.01)
    _current_handler["handler"] = None
    yield
    _current_handler["handler"] = None


def _track_close(monkeypatch):
    """记录 Response.aclose 调用次数，验证流式连接被关闭。"""
    closed = {"n": 0}
    original = httpx.Response.aclose

    async def tracking(self):
        closed["n"] += 1
        await original(self)

    monkeypatch.setattr(httpx.Response, "aclose", tracking)
    return closed


async def _collect() -> list[dict]:
    """跑一次真实 stream_chat，收集所有事件。"""
    return [
        item
        async for item in adapter.stream_chat(
            "http://127.0.0.1:1/v1", "test", {"model": "m", "messages": []}
        )
    ]


def test_real_stream_forwards_delta_reasoning_usage(monkeypatch):
    """真实路径：delta / reasoning / usage 逐帧透传，连接正常关闭。"""
    body = _sse_body(
        [_delta("第一部分", reasoning="思考中"), _delta("第二部分")],
        usage={"prompt_tokens": 10, "completion_tokens": 5},
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body, request=request,
                              headers={"Content-Type": "text/event-stream"})

    _current_handler["handler"] = handler
    closed = _track_close(monkeypatch)

    events = asyncio.run(_collect())
    types = [e["type"] for e in events]
    assert types == ["delta", "reasoning", "delta", "usage"]
    assert events[0]["content"] == "第一部分"
    assert events[1]["content"] == "思考中"
    assert events[3]["usage"]["prompt_tokens"] == 10
    assert closed["n"] == 1, "流式连接未关闭"


def test_real_stream_closes_connection_on_upstream_error(monkeypatch):
    """真实路径：上游 4xx 抛 UpstreamError 且连接仍关闭。"""
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "invalid temperature"}},
                              request=request)

    _current_handler["handler"] = handler
    closed = _track_close(monkeypatch)

    with pytest.raises(UpstreamError) as exc_info:
        asyncio.run(_collect())
    assert "invalid temperature" in str(exc_info.value)
    assert closed["n"] == 1, "错误路径未关闭连接"


def test_parse_finish_reason():
    """finish_reason=length 需要透传，供上层处理“只有思考、没有正文”。"""
    chunk = {"choices": [{"delta": {}, "finish_reason": "length"}]}
    items = adapter._parse_sse_line(f"data: {json.dumps(chunk)}")
    assert items == [{"type": "finish", "reason": "length"}]


def test_real_stream_retries_429_then_succeeds(monkeypatch):
    """真实路径：429 退避后成功，最终返回正文。"""
    calls = {"n": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, json={"error": {"message": "overloaded"}}, request=request)
        return httpx.Response(200, text=_sse_body([_delta("重试成功")]), request=request)

    _current_handler["handler"] = handler

    events = asyncio.run(_collect())
    assert calls["n"] == 3
    assert events == [{"type": "delta", "content": "重试成功"}]


def test_real_stream_400_streaming_body_extracts_message(monkeypatch):
    """F2-11：真实流式 400（响应体未读）必须提取上游 message，不能变通用文案。"""
    async def handler(request: httpx.Request) -> httpx.Response:
        # stream=ByteStream 让响应体保持未读，复现 ResponseNotRead 场景。
        body = b'{"error":{"message":"invalid temperature: only 1 is allowed"}}'
        return httpx.Response(
            400, stream=httpx.ByteStream(body), request=request,
            headers={"Content-Type": "application/json"},
        )

    _current_handler["handler"] = handler

    with pytest.raises(UpstreamError) as exc_info:
        asyncio.run(_collect())
    assert "invalid temperature" in str(exc_info.value)
    assert "only 1 is allowed" in str(exc_info.value)


def test_real_stream_429_streaming_body_retries(monkeypatch):
    """F2-09 补验：真实流式 429（未读响应体）退避后成功。"""
    calls = {"n": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(
                429, stream=httpx.ByteStream(b'{"error":{"message":"overloaded"}}'),
                request=request,
            )
        return httpx.Response(
            200, stream=httpx.ByteStream(_sse_body([_delta("重试成功")]).encode()),
            request=request, headers={"Content-Type": "text/event-stream"},
        )

    _current_handler["handler"] = handler

    events = asyncio.run(_collect())
    assert calls["n"] == 3
    assert events == [{"type": "delta", "content": "重试成功"}]
