"""六维质量规范要求：三类故障注入，验证降级路径不崩、不泄漏内部细节。"""
import asyncio

import httpx
import pytest

from app.services import embedding


# ---------- 1. 嵌入服务故障：超时 / 500 ----------

def test_embedding_timeout_raises_embedding_error(monkeypatch):
    """嵌入服务超时必须抛 EmbeddingError，不能静默返回空向量。"""
    settings = embedding.settings
    monkeypatch.setattr(settings, "embedding_fallback", False)
    monkeypatch.setattr(settings, "embedding_base_url", "http://127.0.0.1:1/v1")

    class TimeoutClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, *_args, **_kwargs):
            raise httpx.TimeoutException("模拟嵌入服务超时")

    monkeypatch.setattr(embedding.httpx, "AsyncClient", TimeoutClient)
    with pytest.raises(embedding.EmbeddingError):
        asyncio.run(embedding.embed_texts(["测试文本"]))


def test_embedding_http_500_raises_embedding_error(monkeypatch):
    """嵌入服务返回 500 必须抛 EmbeddingError，不能把错误响应当向量用。"""
    settings = embedding.settings
    monkeypatch.setattr(settings, "embedding_fallback", False)
    monkeypatch.setattr(settings, "embedding_base_url", "http://127.0.0.1:1/v1")

    class ErrorClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, *_args, **_kwargs):
            request = httpx.Request("POST", "http://127.0.0.1:1/v1/embeddings")
            return httpx.Response(500, text="模拟上游故障", request=request)

    monkeypatch.setattr(embedding.httpx, "AsyncClient", ErrorClient)
    with pytest.raises(embedding.EmbeddingError):
        asyncio.run(embedding.embed_texts(["测试文本"]))


# ---------- 2. 达梦驱动缺失 / 数据库断连 ----------

def test_dm_driver_missing_gives_chinese_message(monkeypatch):
    """达梦驱动未装时，引擎初始化必须给出可操作的中文提示。"""
    from app.core import database
    from sqlalchemy.exc import NoSuchModuleError

    class NonSqliteSettings:
        is_sqlite = False
        is_postgres = False
        database_url = "dm://fake@localhost:5236"
        db_schema = "AIASSISTANT"

    monkeypatch.setattr(database, "_engine", None)
    monkeypatch.setattr(database, "settings", NonSqliteSettings())
    monkeypatch.setattr(
        database,
        "create_engine",
        lambda *_a, **_kw: (_ for _ in ()).throw(NoSuchModuleError("模拟达梦驱动缺失")),
    )
    with pytest.raises(RuntimeError, match="达梦驱动未安装"):
        database.get_engine()
    monkeypatch.setattr(database, "_engine", None)


def test_health_degraded_when_db_down(client, monkeypatch):
    """数据库断连时 /health 返回 503 且标记 db=down，不是 500。"""
    import app.main as main_mod

    class BrokenSession:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def execute(self, *_a):
            raise RuntimeError("模拟数据库断连")

    monkeypatch.setattr(main_mod, "get_session_factory", lambda: lambda: BrokenSession())
    resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json()["data"]["db"] == "down"
    assert "Traceback" not in resp.text


# ---------- 3. Redis 故障 ----------

def test_health_degraded_when_redis_down(client, monkeypatch):
    """Redis 挂掉时 /health 返回 503 且标记 redis=down，不泄漏异常堆栈。"""
    import app.main as main_mod

    class BrokenRedis:
        def ping(self):
            raise ConnectionError("模拟 Redis 断连")

    # /health 直接读模块级 redis_client，不经过 DI。
    monkeypatch.setattr(main_mod, "redis_client", BrokenRedis())
    resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json()["data"]["redis"] == "down"
    assert "模拟 Redis 断连" not in resp.text


def test_login_lockdown_fails_closed_when_redis_down(fake_redis, monkeypatch):
    """Redis 挂掉时登录限流不能静默放行（安全关键：fail-closed）。"""
    from app.services import auth_service

    def broken_exists(*_args, **_kwargs):
        raise ConnectionError("模拟 Redis 断连")

    monkeypatch.setattr(fake_redis, "exists", broken_exists)
    # 不吞异常：让调用方/全局处理器决定响应，绝不能默默放行）。
    with pytest.raises(ConnectionError):
        auth_service.check_login_allowed(fake_redis, "127.0.0.1", "faultuser")
