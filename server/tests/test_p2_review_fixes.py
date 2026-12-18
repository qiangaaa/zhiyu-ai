"""P2 审查意见回归：覆盖 3 必修 + 3 应修的验证用例。"""
import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.database import get_db
from app.models import (
    Assistant,
    Conversation,
    ConversationSummary,
    KnowledgeBase,
    Message,
    MessageReference,
)
from app.models.base import new_id
from app.services import compact_service


def _login(client, username, password):
    """登录并返回带令牌的请求头。"""
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


@pytest.fixture
def app_with_model(client, seeded_admin):
    """建已发布应用 + 模型，返回 (assistant_id, headers)。"""
    h = _login(client, "admin", seeded_admin["password"])
    p = client.post("/api/v1/model-providers", json={
        "name": "审查测试供应商", "base_url": "http://127.0.0.1:1/v1",
    }, headers=h).json()["data"]["id"]
    mid = client.post("/api/v1/models", json={
        "provider_id": p, "model_name": "review-chat", "capability": "LLM",
    }, headers=h).json()["data"]["id"]
    aid = client.post("/api/v1/assistants", json={
        "name": "审查助手", "model_id": mid, "system_prompt": "你是测试助手",
    }, headers=h).json()["data"]["id"]
    client.post(f"/api/v1/assistants/{aid}/publish", headers=h)
    return aid, h, mid


def _session(client, aid, h):
    """开一个会话，返回 session_id。"""
    r = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["data"]["id"]


def test_s2_upstream_error_keeps_user_message(client, app_with_model, monkeypatch):
    """用例1：上游 500 → error 事件，消息数 +1（只留用户消息）。"""
    aid, h, _mid = app_with_model
    sid = _session(client, aid, h)

    async def broken_stream(*_args):
        raise RuntimeError("模拟上游 500")
        yield  # pragma: no cover

    monkeypatch.setattr("app.services.chat_service.stream_chat", broken_stream)
    with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                       json={"content": "问题1"}, headers=h) as resp:
        body = resp.read().decode("utf-8")
    assert "event: error" in body

    messages = client.get(f"/api/v1/sessions/{sid}/messages", headers=h).json()["data"]
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    assert messages[0]["content"] == "问题1"


def test_s3_disabled_model_returns_400(client, app_with_model):
    """用例2：模型 disabled → HTTP 400 中文提示，不是断流。"""
    aid, h, mid = app_with_model
    sid = _session(client, aid, h)
    client.patch(f"/api/v1/models/{mid}", json={"enabled": False}, headers=h)
    r = client.post(f"/api/v1/sessions/{sid}/chat", json={"content": "问题"}, headers=h)
    assert r.status_code == 400
    assert "停用" in r.json()["message"]


def test_s2_client_abort_keeps_partial_answer(client, app_with_model, monkeypatch):
    """用例3：客户端中断 → 已产出前缀与用户消息都保留。"""
    aid, h, _mid = app_with_model
    sid = _session(client, aid, h)

    async def slow_stream(*_args):
        """先产出一段文本再阻塞，模拟中途停止。"""
        yield {"type": "delta", "content": "部分回答"}
        await asyncio.sleep(10)

    monkeypatch.setattr("app.services.chat_service.stream_chat", slow_stream)
    # 用 TestClient 的 stream，读取首帧后关闭连接触发取消。
    with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                       json={"content": "问题"}, headers=h) as resp:
        chunk = next(resp.iter_text())
        assert "部分回答" in chunk

    messages = client.get(f"/api/v1/sessions/{sid}/messages", headers=h).json()["data"]
    assert len(messages) == 2
    assert messages[0]["content"] == "问题"
    assert messages[1]["content"] == "部分回答"


def test_b3_concurrent_compact_only_one_summary(client, app_with_model, monkeypatch, fake_redis):
    """用例4：并发 compact 只生成 1 条摘要，版本只 +1。"""
    aid, h, _mid = app_with_model
    sid = _session(client, aid, h)

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        base = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)
        for i in range(12):
            db.add(Message(
                id=new_id(), conversation_id=sid,
                role="user" if i % 2 == 0 else "assistant",
                content=f"消息{i}", created_at=base + timedelta(seconds=i),
            ))
        db.commit()
    finally:
        db.close()

    async def fake_complete(*_args):
        await asyncio.sleep(0.05)
        return "摘要内容", {"prompt": 1, "completion": 1}

    monkeypatch.setattr("app.services.compact_service.complete", fake_complete)

    results = []

    async def run_one():
        """用独立 Session 模拟并发触发。"""
        gen = client.app.dependency_overrides[get_db]()
        session = next(gen)
        try:
            return await compact_service.maybe_compact(session, sid, fake_redis)
        finally:
            session.close()

    async def both():
        """两次调用同时发起，锁应只放行一次。"""
        return await asyncio.gather(run_one(), run_one())

    results = asyncio.run(both())
    assert sum(bool(r) for r in results) == 1

    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        conv = db.get(Conversation, sid)
        assert conv.summary_version == 1
        count = db.execute(
            select(func.count(ConversationSummary.id)).where(
                ConversationSummary.conversation_id == sid
            )
        ).scalar_one()
        assert count == 1
    finally:
        db.close()


def test_b4_multiple_kb_reference_index_continuous(client, app_with_model, monkeypatch):
    """用例5：双库绑定时引用编号 1..N 连续不重复（走真实 _retrieve_context 重排）。"""
    aid, h, _mid = app_with_model
    sid = _session(client, aid, h)

    # 建两个知识库并绑定，让 _bound_kb_ids 返回两个 ID。
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        from app.models import AssistantKbBinding

        owner_id = db.execute(
            select(Assistant.owner_id).where(Assistant.id == aid)
        ).scalar_one()
        # R3：stale 校验按 settings 快照比对，测试里也用当前配置避免误判过期。
        from app.core.config import settings
        for i in range(2):
            kb = KnowledgeBase(
                id=new_id(), owner_id=owner_id, name=f"库{i}",
                embedding_model=settings.embedding_model_name,
                embedding_dim=settings.embedding_dim,
            )
            db.add(kb)
            db.flush()
            db.add(AssistantKbBinding(assistant_id=aid, kb_id=kb.id))
        db.commit()
    finally:
        db.close()

    calls = {"n": 0}

    async def fake_search_kb(_db, _user, _kb_id, _query, top_k=4, history_queries=None):
        """每个库返回 2 条命中，index 从 1 开始（模拟 hits_to_refs）。

        history_queries 只为对齐真实签名（D2 多轮改写），本用例不关心。
        """
        calls["n"] += 1
        base = (calls["n"] - 1) * 2
        from app.services.vector_store import SearchHit

        return [
            SearchHit(
                chunk_id=f"c{base + j}", document_id=f"d{base + j}",
                content=f"内容{base + j}", page_no=j + 1, score=0.9 - j * 0.1,
            )
            for j in range(2)
        ]

    async def fake_stream(*_args):
        yield {"type": "delta", "content": "回答"}

    monkeypatch.setattr("app.services.retrieval_service.search_kb", fake_search_kb)
    monkeypatch.setattr("app.services.chat_service.stream_chat", fake_stream)
    with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                       json={"content": "问题"}, headers=h) as resp:
        body = resp.read().decode("utf-8")

    import json
    indices = sorted(
        json.loads(line[6:])["index"]
        for line in body.splitlines()
        if line.startswith("data: ") and '"index"' in line
    )
    assert indices == [1, 2, 3, 4]


def test_b4b_exact_reference_stays_first_when_hybrid_rrf_spans_multiple_kbs(
    client, app_with_model, monkeypatch
):
    """R9：hybrid=True 时多库合并，exact 不能因 RRF 分数量纲更高被挤出 top4。"""
    from app.core.config import settings
    from app.models import AssistantKbBinding, KnowledgeBase
    from app.services.vector_store import SearchHit

    aid, h, _mid = app_with_model
    sid = _session(client, aid, h)
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        owner_id = db.execute(
            select(Assistant.owner_id).where(Assistant.id == aid)
        ).scalar_one()
        kb_ids = []
        for index in range(2):
            kb = KnowledgeBase(
                id=new_id(), owner_id=owner_id, name=f"混合精确排序库{index}",
                embedding_model=settings.embedding_model_name,
                embedding_dim=settings.embedding_dim,
            )
            db.add(kb)
            db.flush()
            db.add(AssistantKbBinding(assistant_id=aid, kb_id=kb.id))
            kb_ids.append(kb.id)
        db.commit()
    finally:
        db.close()
        db_gen.close()

    async def fake_search_kb(_db, _user, kb_id, _query, top_k=4, history_queries=None):
        """模拟一个库返回 exact 条文、另一个库返回高分 RRF 候选。"""
        if kb_id == kb_ids[0]:
            return [SearchHit(
                "exact-heading", "doc-exact", "第五百七十七条 当事人可以解除合同。",
                1, 0.95, "exact", None,
            )]
        return [
            SearchHit(
                f"rrf-{i}", "doc-rrf", f"RRF 普通片段 {i}", i + 1,
                50.0 - i, "rrf", 0.8,
            )
            for i in range(4)
        ]

    async def fake_stream(*_args):
        """模拟流式回答，只用于观察引用顺序。"""
        yield {"type": "delta", "content": "回答"}

    monkeypatch.setattr(settings, "hybrid_enabled", True)
    monkeypatch.setattr("app.services.retrieval_service.search_kb", fake_search_kb)
    monkeypatch.setattr("app.services.chat_service.stream_chat", fake_stream)
    with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                       json={"content": "问题"}, headers=h) as resp:
        body = resp.read().decode("utf-8")
    import json
    references = []
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        try:
            data = json.loads(line[6:])
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict) and "index" in data and "chunk_id" in data:
            references.append(data)
    references.sort(key=lambda item: item["index"])
    assert references and references[0]["chunk_id"] == "exact-heading"
    assert references[0]["score_kind"] == "exact"


def test_b1_delete_session_cleans_children(client, app_with_model):
    """用例6：删会话后 messages / references / summaries 全部为 0。"""
    aid, h, _mid = app_with_model
    sid = _session(client, aid, h)

    async def fake_stream(*_args):
        yield {"type": "delta", "content": "回答"}

    import app.services.chat_service as chat_service
    original = chat_service.stream_chat
    chat_service.stream_chat = fake_stream
    try:
        with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                           json={"content": "问题"}, headers=h) as resp:
            resp.read()
    finally:
        chat_service.stream_chat = original

    assert client.delete(f"/api/v1/sessions/{sid}", headers=h).status_code == 200

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        for model, column in (
            (Message, Message.conversation_id),
            (ConversationSummary, ConversationSummary.conversation_id),
            (MessageReference, MessageReference.id),
        ):
            if model is MessageReference:
                count = db.execute(select(func.count(MessageReference.id))).scalar_one()
            else:
                count = db.execute(
                    select(func.count()).select_from(model).where(column == sid)
                ).scalar_one()
            assert count == 0, f"{model.__name__} 残留 {count} 行"
    finally:
        db.close()


def test_b2_idle_compact_timeout_does_not_block_first_token(client, app_with_model, monkeypatch):
    """B2：空闲压缩超过 10 秒被跳过，首字不被阻塞。"""
    import time

    aid, h, _mid = app_with_model
    sid = _session(client, aid, h)

    # 把会话标记为"长时间未活动"，触发空闲补压缩。
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        conv = db.get(Conversation, sid)
        conv.last_active_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
        # 塞够触发压缩的消息数。
        for i in range(12):
            db.add(Message(
                id=new_id(), conversation_id=sid,
                role="user" if i % 2 == 0 else "assistant", content=f"旧消息{i}",
                created_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=3),
            ))
        db.commit()
    finally:
        db.close()

    async def slow_compact(*_args):
        await asyncio.sleep(15)
        return True

    async def fake_stream(*_args):
        yield {"type": "delta", "content": "首字"}

    monkeypatch.setattr("app.api.v1.sessions.compact_service.maybe_compact", slow_compact)
    monkeypatch.setattr("app.services.chat_service.stream_chat", fake_stream)
    # 后台压缩任务不能也走 slow_compact，否则 TestClient 退出时
    # 会额外等它 15 秒，干扰首字计时。
    monkeypatch.setattr("app.api.v1.sessions._run_compact", lambda *_args: None)

    started = time.monotonic()
    with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                       json={"content": "问题"}, headers=h) as resp:
        first = next(resp.iter_text())
        elapsed = time.monotonic() - started
    assert "首字" in first
    assert elapsed < 13, f"首字等待 {elapsed:.1f}s，超过 10s 上限容差"




def test_upstream_defensive_assertion_returns_bizerror(client, app_with_model):
    """_upstream 的零查询断言：调用方漏校验时抛 400 而不是 AttributeError 500。"""
    from app.core.responses import BizError
    from app.models import Assistant
    from app.services.chat_service import _upstream

    aid, _h, _mid = app_with_model
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        assistant = db.get(Assistant, aid)
        # 模拟 P3 新增调用方忘了前置校验：模型 ID 指向不存在的记录。
        assistant.model_id = "missing-model-id"
        with pytest.raises(BizError) as exc_info:
            _upstream(db, assistant)
        assert exc_info.value.status_code == 400
        assert "模型" in exc_info.value.message
    finally:
        db.close()


def test_f28_compact_uses_session_params(client, app_with_model, monkeypatch, fake_redis):
    """F2-08：compact 复用模型实际参数，参数受限模型（temp=1/top_p=0.95）也能压缩。"""
    aid, h, mid = app_with_model
    sid = _session(client, aid, h)

    # 给模型设置受限参数（模拟 Kimi K3.1 Pro）。
    client.patch(f"/api/v1/models/{mid}", json={
        "params": {"temperature": 1.0, "top_p": 0.95},
    }, headers=h)

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        base = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)
        for i in range(12):
            db.add(Message(
                id=new_id(), conversation_id=sid,
                role="user" if i % 2 == 0 else "assistant", content=f"消息{i}",
                created_at=base + timedelta(seconds=i),
            ))
        db.commit()
    finally:
        db.close()

    seen = {}

    async def checking_complete(_base_url, _api_key, payload):
        """断言 compact 用的是会话参数而非 general_chat_params。"""
        seen["temperature"] = payload.get("temperature")
        seen["top_p"] = payload.get("top_p")
        return "受限参数下生成的摘要", {"prompt": 10, "completion": 5}

    monkeypatch.setattr("app.services.compact_service.complete", checking_complete)
    gen = client.app.dependency_overrides[get_db]()
    session = next(gen)
    try:
        result = asyncio.run(compact_service.maybe_compact(session, sid, fake_redis))
        assert result is True
    finally:
        session.close()

    assert seen["temperature"] == 1.0
    assert seen["top_p"] == 0.95


def test_f27_upstream_4xx_message_passed_through(client, app_with_model, monkeypatch):
    """F2-07：上游参数不合规的 message 透传到 SSE error，不再吞成通用文案。"""
    from app.adapters.base import UpstreamError

    aid, h, _mid = app_with_model
    sid = _session(client, aid, h)

    async def bad_params(*_args):
        raise UpstreamError("invalid temperature: must be 1", status_code=400)
        yield  # pragma: no cover

    monkeypatch.setattr("app.services.chat_service.stream_chat", bad_params)
    with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                       json={"content": "问题"}, headers=h) as resp:
        body = resp.read().decode("utf-8")

    assert "event: error" in body
    assert "invalid temperature: must be 1" in body
    assert "模型服务暂时不可用" not in body


def test_f27_upstream_error_sanitizes_host(client):
    """F2-07：错误文案去敏，不回显模型地址。"""
    import httpx

    from app.adapters.base import upstream_error_from_response

    request = httpx.Request("POST", "http://secret.internal.example.com/v1/chat/completions")
    response = httpx.Response(
        400,
        json={"error": {"message": "invalid top_p at secret.internal.example.com"}},
        request=request,
    )
    error = upstream_error_from_response(response)
    assert "secret.internal.example.com" not in str(error)
    assert "[模型地址]" in str(error)
    assert len(str(error)) <= 200




def test_f29_retry_on_429(monkeypatch):
    """F2-09：429 指数退避重试，第三次成功；仅首 token 前重试。"""
    import httpx

    import app.adapters.openai_compatible as adapter

    monkeypatch.setattr(adapter, "STREAM_BACKOFF_BASE", 0.01)
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, json={"error": {"message": "engine overloaded"}})
        return httpx.Response(200, text="data: {\"choices\":[{\"delta\":{\"content\":\"成功\"}}]}\n\ndata: [DONE]\n\n")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://mock.local") as client:
            resp = await adapter._send_stream_request(client, "/chat", {})
            return resp.status_code

    assert asyncio.run(run()) == 200
    assert calls["n"] == 3


def test_f29_exhausted_retries_raise_upstream_error(monkeypatch):
    """F2-09：持续 429 达到上限后抛 UpstreamError，不再无限重试。"""
    import httpx

    from app.adapters.base import UpstreamError
    import app.adapters.openai_compatible as adapter

    monkeypatch.setattr(adapter, "STREAM_BACKOFF_BASE", 0.01)
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        return httpx.Response(429, json={"error": {"message": "overloaded"}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://mock.local") as client:
            await adapter._send_stream_request(client, "/chat", {})

    with pytest.raises(UpstreamError) as exc_info:
        asyncio.run(run())
    assert exc_info.value.status_code == 429
    assert calls["n"] == adapter.STREAM_MAX_ATTEMPTS


def test_f24_idle_compact_recovers_after_restart(client, app_with_model, monkeypatch, fake_redis):
    """F2-04：模拟进程重启丢失后台压缩后，旧会话首轮对话触发空闲补压缩。"""
    aid, h, _mid = app_with_model
    sid = _session(client, aid, h)

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        conv = db.get(Conversation, sid)
        conv.last_active_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
        # 12 条未压缩消息：后台任务"重启丢失"时没有摘要。
        base = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=3)
        for i in range(12):
            db.add(Message(
                id=new_id(), conversation_id=sid,
                role="user" if i % 2 == 0 else "assistant", content=f"旧消息{i}",
                created_at=base + timedelta(seconds=i),
            ))
        assert conv.summary is None
        db.commit()
    finally:
        db.close()

    async def fake_complete(*_args):
        return "重启后补做的摘要", {"prompt": 1, "completion": 1}

    async def fake_stream(*_args):
        yield {"type": "delta", "content": "回答"}

    monkeypatch.setattr("app.services.compact_service.complete", fake_complete)
    monkeypatch.setattr("app.services.chat_service.stream_chat", fake_stream)
    monkeypatch.setattr("app.api.v1.sessions._run_compact", lambda *_args: None)

    with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                       json={"content": "继续上次的讨论"}, headers=h) as resp:
        assert "event: delta" in resp.read().decode("utf-8")

    gen = client.app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        conv = db.get(Conversation, sid)
        assert conv.summary_version == 1
        assert "重启后补做" in conv.summary
    finally:
        db.close()


def test_f211_streaming_400_reaches_sse_error(client, app_with_model, monkeypatch):
    """F2-11 端到端：上游流式 400 的具体 message 要出现在 SSE error 事件里。"""
    import httpx

    from app.adapters import openai_compatible as adapter

    aid, h, _mid = app_with_model
    sid = _session(client, aid, h)

    async def handler(request: httpx.Request) -> httpx.Response:
        body = b'{"error":{"message":"invalid temperature: only 1 is allowed"}}'
        return httpx.Response(400, stream=httpx.ByteStream(body), request=request)

    def build(self, timeout=30):
        return httpx.AsyncClient(
            base_url=self.base_url, timeout=timeout,
            transport=httpx.MockTransport(handler),
        )

    monkeypatch.setattr(adapter.OpenAICompatibleProvider, "build_client", build)
    monkeypatch.setattr(adapter, "STREAM_BACKOFF_BASE", 0.01)

    with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                       json={"content": "问题"}, headers=h) as resp:
        body = resp.read().decode("utf-8")

    assert "event: error" in body
    assert "invalid temperature" in body
    assert "模型服务暂时不可用" not in body
