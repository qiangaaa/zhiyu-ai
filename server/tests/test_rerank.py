"""S1 rerank 适配器自检：成功重排 + 失败降级不阻塞。"""
import asyncio

from app.adapters import rerank
from app.core.config import settings
from app.services.vector_store import SearchHit


def _hit(cid: str) -> SearchHit:
    return SearchHit(cid, "doc", f"内容 {cid}", None, 0.5)


def test_rerank_disabled_returns_original(monkeypatch):
    monkeypatch.setattr(settings, "rerank_enabled", False)
    hits = [_hit("a"), _hit("b")]
    assert [h.chunk_id for h in asyncio.run(rerank.rerank_hits("q", hits, 2))] == ["a", "b"]


def test_rerank_reorders_by_score(monkeypatch):
    """成功响应按 relevance_score 重排。"""
    monkeypatch.setattr(settings, "rerank_enabled", True)

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [
                {"index": 0, "relevance_score": 0.9},
                {"index": 1, "relevance_score": 0.2},
            ]}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, *a, **kw):
            return _Resp()

    monkeypatch.setattr(rerank.httpx, "AsyncClient", lambda **kw: _Client())
    hits = [_hit("a"), _hit("b")]
    out = asyncio.run(rerank.rerank_hits("q", hits, 2))
    assert [h.chunk_id for h in out] == ["a", "b"]  # 本来就是 a 分高，顺序不变
    assert out[0].score == 0.9


def test_rerank_reorders_when_second_scores_higher(monkeypatch):
    monkeypatch.setattr(settings, "rerank_enabled", True)

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [
                {"index": 0, "relevance_score": 0.1},
                {"index": 1, "relevance_score": 0.95},
            ]}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, *a, **kw):
            return _Resp()

    monkeypatch.setattr(rerank.httpx, "AsyncClient", lambda **kw: _Client())
    hits = [_hit("a"), _hit("b")]
    out = asyncio.run(rerank.rerank_hits("q", hits, 1))
    assert [h.chunk_id for h in out] == ["b"]


def test_rerank_failure_degrades_to_original(monkeypatch):
    """服务不可用/超时时回退原顺序，不抛异常。"""
    monkeypatch.setattr(settings, "rerank_enabled", True)

    class _BadClient:
        async def __aenter__(self):
            raise TimeoutError("rerank timeout")

        async def __aexit__(self, *a):
            return None

    monkeypatch.setattr(rerank.httpx, "AsyncClient", lambda **kw: _BadClient())
    hits = [_hit("a"), _hit("b")]
    out = asyncio.run(rerank.rerank_hits("q", hits, 2))
    assert [h.chunk_id for h in out] == ["a", "b"]
