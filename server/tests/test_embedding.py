"""嵌入客户端：鉴权头、批次上限、index 排序与状态码提示（不连外网）。

用 asyncio.run 驱动协程，避免依赖 pytest-asyncio（本机环境未装）。
"""
import asyncio

import pytest

from app.core.config import settings
from app.services import embedding as embedding_module
from app.services.embedding import EmbeddingError, embed_texts


class _FakeResponse:
    """最小响应替身：只暴露嵌入客户端会用到的接口。"""

    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {"data": []}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError("业务错误应在 raise_for_status 之前处理")

    def json(self):
        return self._payload


class _FakeClient:
    """按顺序返回预置响应，并记录请求体。"""

    def __init__(self, responses, record):
        self._responses = list(responses)
        self.record = record

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def post(self, path, json):
        self.record.append({"path": path, "json": json})
        return self._responses.pop(0)


def _install(monkeypatch, responses, record):
    """替换 httpx.AsyncClient，并打开真实嵌入分支。"""
    monkeypatch.setattr(settings, "embedding_fallback", False)
    monkeypatch.setattr(settings, "embedding_base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1")
    monkeypatch.setattr(settings, "embedding_api_key", "sk-test")
    monkeypatch.setattr(settings, "embed_batch", 2)
    monkeypatch.setattr(settings, "embedding_dim", 3)
    monkeypatch.setattr(settings, "model_host_allowlist", "dashscope.aliyuncs.com")

    captured = {}

    def factory(**kwargs):
        captured.update(kwargs)
        return _FakeClient(responses, record)

    monkeypatch.setattr(embedding_module.httpx, "AsyncClient", factory)
    return captured


def test_sends_bearer_token_and_splits_batches(monkeypatch):
    """鉴权头必须带 Bearer；3 条文本按 EMBED_BATCH=2 拆成 2 批。"""
    record = []
    captured = _install(
        monkeypatch,
        [
            _FakeResponse(200, {"data": [
                {"index": 1, "embedding": [0.0, 1.0, 0.0]},
                {"index": 0, "embedding": [1.0, 0.0, 0.0]},
            ]}),
            _FakeResponse(200, {"data": [{"index": 0, "embedding": [0.0, 0.0, 1.0]}]}),
        ],
        record,
    )
    vectors = asyncio.run(embed_texts(["a", "b", "c"]))

    assert captured["headers"]["Authorization"] == "Bearer sk-test"
    assert [len(call["json"]["input"]) for call in record] == [2, 1]
    # index 乱序返回时应按 index 重排（第 1 批：a 在前、b 在后）。
    assert vectors == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


def test_auth_failure_has_actionable_message(monkeypatch):
    """401 要提示检查 EMBEDDING_API_KEY，而不是笼统的"嵌入服务不可用"。"""
    _install(monkeypatch, [_FakeResponse(401, {})], [])
    with pytest.raises(EmbeddingError, match="EMBEDDING_API_KEY"):
        asyncio.run(embed_texts(["a"]))


def test_rate_limit_hint(monkeypatch):
    """429 提示调小批次，便于按提示处理。"""
    _install(monkeypatch, [_FakeResponse(429, {})], [])
    with pytest.raises(EmbeddingError, match="EMBED_BATCH"):
        asyncio.run(embed_texts(["a"]))


def test_dimension_mismatch_reports_config_key(monkeypatch):
    """维度不匹配时告诉用户改 EMBEDDING_DIM，而不是让解析流程报"文件损坏"。"""
    _install(
        monkeypatch,
        [_FakeResponse(200, {"data": [{"index": 0, "embedding": [1.0, 0.0]}]})],
        [],
    )
    with pytest.raises(EmbeddingError, match="EMBEDDING_DIM"):
        asyncio.run(embed_texts(["a"]))


def test_single_query_is_cached(monkeypatch):
    """R3：同一 query 第二次不再打 API（消除远程浮点微差导致的评测抖动）。"""
    embedding_module.clear_query_cache()
    record = []
    _install(
        monkeypatch,
        [_FakeResponse(200, {"data": [{"index": 0, "embedding": [1.0, 0.0, 0.0]}]})],
        record,
    )
    first = asyncio.run(embed_texts(["同一个问题"]))
    second = asyncio.run(embed_texts(["同一个问题"]))
    assert first == second
    assert len(record) == 1, "第二次应命中缓存，不再请求上游"


def test_batch_requests_are_not_cached(monkeypatch):
    """文档入库的批量请求不进缓存（量大且唯一，避免内存浪费）。"""
    embedding_module.clear_query_cache()
    record = []
    _install(
        monkeypatch,
        [
            _FakeResponse(200, {"data": [
                {"index": 0, "embedding": [1.0, 0.0, 0.0]},
                {"index": 1, "embedding": [0.0, 1.0, 0.0]},
            ]}),
            _FakeResponse(200, {"data": [
                {"index": 0, "embedding": [1.0, 0.0, 0.0]},
                {"index": 1, "embedding": [0.0, 1.0, 0.0]},
            ]}),
        ],
        record,
    )
    asyncio.run(embed_texts(["a", "b"]))
    asyncio.run(embed_texts(["a", "b"]))
    assert len(record) == 2, "批量请求不应缓存"


def test_clear_query_cache_forces_refetch(monkeypatch):
    """clear_query_cache 后重新打上游（评测测裸 API 抖动时用）。"""
    embedding_module.clear_query_cache()
    record = []
    _install(
        monkeypatch,
        [
            _FakeResponse(200, {"data": [{"index": 0, "embedding": [1.0, 0.0, 0.0]}]}),
            _FakeResponse(200, {"data": [{"index": 0, "embedding": [0.0, 1.0, 0.0]}]}),
        ],
        record,
    )
    asyncio.run(embed_texts(["q"]))
    assert len(embedding_module._QUERY_CACHE) == 1
    embedding_module.clear_query_cache()
    assert len(embedding_module._QUERY_CACHE) == 0
    asyncio.run(embed_texts(["q"]))
    assert len(record) == 2, "清缓存后应重新请求上游"
